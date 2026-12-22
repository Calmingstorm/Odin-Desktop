"""Desktop's setup for Odin 4.37.0 to 4.41.0's cases: admission and readiness, nothing else.

Odin's modules build bare owners. Desktop's dispatch a built-in only through a readiness
policy, start background work only for an admitted request, and keep schedules for the
profile's owner. Every assertion stays in the module that uses these.
"""
from __future__ import annotations

from contextlib import asynccontextmanager
from functools import partial
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

from src.computer.models import RequestContext
from src.desktop.services import _ReadyPolicy
from src.discord.background_task import BackgroundTask
from src.discord.native_tools.scheduling import SchedulingTools
from src.discord.scheduled_events import ScheduledEventHandlers, ScheduledEventsDeps
from tests.test_desktop_agent_reports import _Admission
from tests.test_native_agents_tasks import _tools

OWNER = "owner"
CONVERSATION = "conv-1"


def owned(executor):
    """The same executor for an authenticated owner, who also makes the calls that name nobody."""
    executor._permission_manager = SimpleNamespace(
        is_owner=lambda _user: True, allowed_tool_names=lambda _user: None)
    executor.set_user_context(OWNER)
    executor.execute = partial(executor.execute, user_id=OWNER)
    return executor


def ready(executor, *names):
    """The same executor for an owner, with exactly these built-ins ready to dispatch."""
    executor.set_builtin_policy(_ReadyPolicy(
        lambda: SimpleNamespace(tools=executor.config), lambda: dict.fromkeys(names, True)))
    return owned(executor)


def request():
    """An admitted request, as far as the native tools read one."""
    person = SimpleNamespace(id=OWNER, name=OWNER)
    return SimpleNamespace(
        id="req-1", request_id="req-1", conversation_id=CONVERSATION, owner_id=OWNER,
        owner_name=OWNER, channel=SimpleNamespace(id=CONVERSATION), author=person)


def agent_tools(**deps):
    """Odin's agent and loop tools with Desktop's background admission."""
    tools = _tools(**deps)
    tools._background_admission = _Admission()
    tools._work_service = MagicMock()
    tools._publish_background = AsyncMock()
    return tools


def schedule_tools(graph):
    """Scheduling tools for the owner of test_desktop_schedule_recovery's `graph`."""
    scheduler, service, owner, conversation = graph
    service.assert_request = lambda _request: None
    admitted = SimpleNamespace(owner_id=owner.owner_id, conversation_id=conversation)
    return SchedulingTools(scheduler=scheduler, service_provider=lambda: service,
                           request_provider=lambda _message=None: admitted)


def scheduled_events(dispatch, publish, **deps):
    """Due schedules, admitted for their own owner and conversation."""
    @asynccontextmanager
    async def admit(schedule):
        conversation = schedule["channel_id"]
        yield SimpleNamespace(owner_id=schedule.get("requester_id") or "scheduler",
                              conversation_id=conversation,
                              channel=SimpleNamespace(id=conversation))

    fields = dict(
        get_config=lambda: None, tool_executor=SimpleNamespace(check_permission=lambda *_: None),
        audit=SimpleNamespace(log_event=AsyncMock()), llm_gateway=None, tool_loop=None,
        agent_task_tools=None, admit_schedule=admit, publish_notice=publish,
        dispatch_tool=dispatch)
    return ScheduledEventHandlers(ScheduledEventsDeps(**{**fields, **deps}))


def background_task(steps, description="failure visibility test"):
    """A background task and the list its publisher fills with (kind, text)."""
    task = BackgroundTask("t1", description, steps, CONVERSATION, "tester", OWNER)
    published = []

    async def publish(kind, text):
        published.append((kind, text))

    task.publish = publish
    return task, published


def admit_computer(service, monkeypatch):
    """Stand in for Desktop's computer binding, which alone admits a computer request."""
    monkeypatch.setattr(service, "_context", lambda st: RequestContext(
        str(st.user_id), str(st.message.channel.id), str(st._req_id), "localhost"))
    monkeypatch.setattr(service, "_authorize", lambda _context: True)
