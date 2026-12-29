"""Desktop shows one request's wait, without a per-second stream of events."""

import asyncio
import time
from types import SimpleNamespace

import pytest

from src.agents.manager import AgentState
from src.desktop.services import EngineServices
from src.discord.tool_loop import ToolLoopRunner
from src.llm.auxiliary import AuxiliaryLLMClient
from src.llm.cache_session import in_new_session
from src.llm.codex_throttle import ThrottleRoute, current_route, throttle_scope
from src.llm.errors import CodexThrottleError
from src.llm.progress import GenerationProgress
from src.llm.recovery import RecoveryPolicy, generate_with_recovery
from tests import test_desktop_requests, test_desktop_work

service = test_desktop_requests.service
work = test_desktop_work.work


@pytest.mark.asyncio
async def test_detached_reflection_has_no_foreground_wait_or_stop():
    async def reflect():
        return current_route.get()

    parent = ThrottleRoute(60, cancel_event=asyncio.Event())
    with throttle_scope(parent):
        assert await asyncio.create_task(in_new_session(reflect())) is None
        assert current_route.get() is parent


@pytest.mark.asyncio
async def test_parallel_images_reveal_the_next_deadline(service):
    requests, cid, engine, _delivery, _store = service
    runner = object.__new__(ToolLoopRunner)
    runner._record_throttle = requests.record_throttle
    snapshots = []

    async def run(message, **_kwargs):
        short, long = [runner._chat_throttle_observer(SimpleNamespace(message=message))
                       for _ in range(2)]
        short(GenerationProgress("throttle", "codex", wait_seconds=10))
        long(GenerationProgress("throttle", "codex", wait_seconds=90))
        snapshots.append(requests.snapshot(cid)["running"]["retry_at"])
        short(GenerationProgress("throttle_end", "codex"))
        snapshots.append(requests.snapshot(cid)["running"]["retry_at"])
        long(GenerationProgress("throttle_end", "codex"))
        return "done", False, False, [], False

    engine.run = run
    requests.submit(test_desktop_requests.params(cid))
    await requests.after_commit()
    await asyncio.gather(*requests._tasks)
    assert 79 < snapshots[1] - snapshots[0] < 81
    assert [e["payload"]["retry_at"] for e in requests.events.between(0)
            if e["type"] == "request.throttle"] == [*snapshots, None]


@pytest.mark.asyncio
@pytest.mark.parametrize("handoff", [False, True])
async def test_stop_interrupts_direct_reply_and_auxiliary_compaction(service, handoff):
    requests, cid, engine, _delivery, _store = service
    state = engine.deps.channel_state
    entered = asyncio.Event()
    calls = []

    async def refused(*args, **kwargs):
        entered.set()
        calls.append(current_route.get())
        await calls[-1].reroute(object(), 0, 90, 1)

    client = SimpleNamespace(chat=refused, recovery_policy=RecoveryPolicy)
    auxiliary = AuxiliaryLLMClient(client, client)

    async def history(*args, **kwargs):
        with pytest.raises(CodexThrottleError):
            await auxiliary.chat([], "", task="compaction")
        return []

    async def stopped(*args, **kwargs):
        return "stopped", False, False, [], False

    engine.deps.llm_gateway = client
    engine.deps.turn_recorder = SimpleNamespace(_new_context_trace=lambda: None)
    engine.deps.prompt_builder = SimpleNamespace(build_full_prompt=lambda **kw: "",
                                                 build_chat_prompt=lambda **kw: "")
    services = EngineServices(engine.deps, SimpleNamespace(run=stopped))
    services.bind_requests(requests)

    async def run(message, **_kwargs):
        engine.deps.sessions = SimpleNamespace(get_history=lambda _: [], get_task_history=history)
        if handoff:
            state.clear_active_request(cid, message.request_id)
            text, sent, error = await services._handoff(message, "", "skill output")
            return text, sent, error, [], True
        return await services._run_turn(message, "", [])

    engine.run = run
    requests.submit(test_desktop_requests.params(cid))
    await requests.after_commit()
    tasks = list(requests._tasks)
    try:
        await asyncio.wait_for(entered.wait(), 2)
        assert requests.snapshot(cid)["running"]["retry_at"] > time.time() + 80
    finally:
        state.request_stop(cid)
        await asyncio.wait_for(asyncio.gather(*tasks), 2)
    assert len(calls) == 1 and not requests._retry_at
    assert requests.snapshot(cid)["recent"][-1]["outcome"] == "completed"


@pytest.mark.asyncio
async def test_schedule_borrows_but_loop_image_observes_stop():
    from tests.test_codex_reliability import _mem_pool

    runner = object.__new__(ToolLoopRunner)
    runner._llm_gateway = SimpleNamespace(recovery_policy=RecoveryPolicy)
    runner._outer_tool_timeout = lambda *_: 120
    pool = _mem_pool(2)
    with runner._image_throttle_scope("generate_image", {}):
        route = current_route.get()
        assert not route.wait_first
        assert (await asyncio.wait_for(route.reroute(pool, 0, 90, 1), 2))[2] == 1
    stop = asyncio.Event()
    with runner._image_throttle_scope("generate_image", {}, autonomous=True, loop_cancel=stop):
        route = current_route.get()
        assert route.wait_first
        asyncio.get_running_loop().call_soon(stop.set)
        with pytest.raises(CodexThrottleError, match="Stopped"):
            await asyncio.wait_for(route.reroute(pool, 0, 90, 1), 2)


@pytest.mark.asyncio
@pytest.mark.parametrize("image", [False, True])
async def test_chat_stop_clears_wait_and_snapshot(service, image):
    requests, cid, engine, _delivery, _store = service
    runner = object.__new__(ToolLoopRunner)
    runner._record_throttle = requests.record_throttle
    runner._llm_gateway = SimpleNamespace(recovery_policy=RecoveryPolicy)
    cancel = asyncio.Event()
    waiting = asyncio.Event()

    async def attempt(*args):
        route = current_route.get()
        waiting.set()
        await route.reroute(object(), 0, 90, 1)
        pytest.fail("Stop must prevent replay")

    async def run(message, **_kwargs):
        st = SimpleNamespace(message=message, _cancel=cancel)
        if image:
            runner._run_one_tool = attempt
            block = SimpleNamespace(name="generate_image", input={})
            await runner._run_one_tool_with_timeout(st, block, 120)
        else:
            await generate_with_recovery(
                attempt, policy=RecoveryPolicy(), cancel_event=cancel,
                throttle_observer=runner._chat_throttle_observer(st),
            )

    engine.run = run
    requests.submit(test_desktop_requests.params(cid))
    await requests.after_commit()
    tasks = list(requests._tasks)
    try:
        await asyncio.wait_for(waiting.wait(), 2)
        running = requests.snapshot(cid)["running"]
        assert 85 < running["retry_at"] - time.time() <= 93
        assert requests.snapshot(cid)["running"] == running
    finally:
        cancel.set()
        await asyncio.wait_for(asyncio.gather(*tasks, return_exceptions=True), 2)
    events = [e["payload"] for e in requests.events.between(0) if e["type"] == "request.throttle"]
    assert events == [dict(conversation_id=cid, request_id=running["request_id"],
                           generation=running["generation"], retry_at=when)
                      for when in (running["retry_at"], None)]
    assert not requests._retry_at


@pytest.mark.parametrize("end", ["retry", "throttle_end", "killed", "evicted"])
def test_work_agent_transitions_not_ticks(work, end):
    service, message, _ = work
    item = test_desktop_work.agent(service, message)
    service.register("agent", item.id, message)
    item.observe_generation_progress(GenerationProgress("throttle", "codex", wait_seconds=60))
    card, = service.list()["items"]
    assert 55 < card["detail"]["retry_at"] - time.time() <= 60
    assert service.list()["items"] == [card]
    if end == "evicted":
        del service.agents._agents[item.id]
        ended, = service.list()["items"]
        assert ended["state"] == "interrupted" and "retry_at" not in ended["detail"]
    elif end == "killed":
        item.transition(AgentState.KILLED)
    else:
        item.observe_generation_progress(GenerationProgress(end, "codex"))
    events = [e["payload"] for e in service.events.between(0) if e["type"] == "work.updated"]
    assert len(events) == 3 and events[1] == card
    assert "retry_at" not in events[-1]["detail"]
