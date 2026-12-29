"""Desktop shows one request's wait, without a per-second stream of events."""

import asyncio
import time
from types import SimpleNamespace

import pytest

from src.agents.manager import AgentState
from src.discord.tool_loop import ToolLoopRunner
from src.llm.codex_throttle import current_route
from src.llm.progress import GenerationProgress
from src.llm.recovery import RecoveryPolicy, generate_with_recovery
from tests import test_desktop_requests, test_desktop_work

service = test_desktop_requests.service
work = test_desktop_work.work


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


@pytest.mark.parametrize("end", ["retry", "throttle_end", "killed"])
def test_work_agent_transitions_not_ticks(work, end):
    service, message, _ = work
    item = test_desktop_work.agent(service, message)
    service.register("agent", item.id, message)
    item.observe_generation_progress(GenerationProgress("throttle", "codex", wait_seconds=60))
    card, = service.list()["items"]
    assert 55 < card["detail"]["retry_at"] - time.time() <= 60
    assert service.list()["items"] == [card]
    if end == "killed":
        item.transition(AgentState.KILLED)
    else:
        item.observe_generation_progress(GenerationProgress(end, "codex"))
    events = [e["payload"] for e in service.events.between(0) if e["type"] == "work.updated"]
    assert len(events) == 3 and events[1] == card
    assert "retry_at" not in events[-1]["detail"]
