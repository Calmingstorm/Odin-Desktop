"""Odin 4.32.0's resume notes on Desktop's own seams.

- #786: the history note a capacity outage leaves names the resume paths that exist, under the
  resume settings the runner was attached with (Desktop records it in EngineServices.record_result).
- 4.33.0: restoring audio for a resumed turn consults live policy before touching a clip. Odin's
  check reads Discord's allowed users and channels; Desktop has no Discord intake, so its intake
  policy is the preserved request's own owner and conversation check, and an empty allowlist reads
  as Odin's empty allowlist.
"""
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from src.config.schema import Config
from src.desktop.services import EngineServices
from src.discord import turn_resume
from src.discord.turn_resume import TurnResumeManager
from tests.test_desktop_carry_4300_reply_storage import Recorder, Sessions, message


def suspended_engine(resume_settings):
    sessions = Sessions()
    store = SimpleNamespace(turn_status_sync=lambda _key: "SUSPENDED")
    deps = SimpleNamespace(
        sessions=sessions, turn_store=store, housekeeping=SimpleNamespace(maybe_cleanup=Mock()),
        channel_state=SimpleNamespace(last_op_details={}), turn_recorder=Recorder())
    runner = SimpleNamespace()
    if resume_settings is not None:
        runner._resume_settings = resume_settings
    services = EngineServices(deps, runner)
    services.requests = SimpleNamespace(assert_request=lambda *_a, **_k: None,
                                        context_is_current=lambda _message: True)
    return services, sessions


def preserved(message_):
    return SimpleNamespace(**{**vars(message_), "turn_key": ("conversation", "c", "r")})


AUTO = "it auto-resumes when capacity returns, or the user can say 'resume'."
MANUAL = "automatic resume is off, so the user can say 'resume' to continue it."


@pytest.mark.asyncio
@pytest.mark.parametrize(("settings", "expected"), [
    (lambda: (True, 1800.0), AUTO),
    (lambda: (False, 1800.0), MANUAL),
    # A runner attached without settings keeps the long-standing text.
    (None, AUTO),
])
async def test_a_preserved_turn_names_the_resume_paths_that_exist(settings, expected):
    services, sessions = suspended_engine(settings)
    await services.record_result(preserved(message()), ("", False, True, ["run_command"], False))
    ((_, role, note),) = sessions.added
    assert role == "assistant"
    assert note.startswith("[Previous request was interrupted by a model-capacity outage after "
                           "using tools (run_command). Its work is PRESERVED and resumable")
    assert note.endswith(expected + "]")


def manager(*, enabled=True, tools=("analyze_audio",), tools_enabled=True):
    instance = TurnResumeManager.__new__(TurnResumeManager)
    config = Config()
    config.tools.enabled = tools_enabled
    instance._get_config = lambda: config
    instance._llm_gateway = SimpleNamespace(active_client=object())
    instance._permissions = SimpleNamespace(filter_tools=lambda _user, defs: defs)
    instance._tool_catalog = SimpleNamespace(
        merged_definitions=lambda: [{"name": name} for name in tools])
    return instance


@pytest.mark.parametrize("enabled", [True, False])
def test_audio_resume_follows_the_audio_route_without_discord_settings(monkeypatch, enabled):
    monkeypatch.setattr(turn_resume, "audio_enabled", lambda _client: enabled)
    monkeypatch.setattr(turn_resume, "tool_scope_allows", lambda _tool: True)
    assert not hasattr(Config(), "discord")
    assert manager()._audio_resume_allowed("owner", "conversation", None) is enabled
    assert manager()._audio_resume_allowed("owner", "conversation", "analyze_audio") is enabled


def test_audio_resume_still_follows_the_live_tool_policy(monkeypatch):
    monkeypatch.setattr(turn_resume, "audio_enabled", lambda _client: True)
    monkeypatch.setattr(turn_resume, "tool_scope_allows", lambda _tool: True)
    assert manager(tools=())._audio_resume_allowed("owner", "c", "analyze_audio") is False
    disabled = manager(tools_enabled=False)
    assert disabled._audio_resume_allowed("owner", "c", "analyze_audio") is False
    monkeypatch.setattr(turn_resume, "tool_scope_allows", lambda _tool: False)
    assert manager()._audio_resume_allowed("owner", "c", "analyze_audio") is False


def test_an_odin_style_allowlist_still_binds_when_a_config_carries_one(monkeypatch):
    monkeypatch.setattr(turn_resume, "audio_enabled", lambda _client: True)
    instance = manager()
    discord = SimpleNamespace(allowed_users=["someone-else"], channels=[])
    instance._get_config = lambda: SimpleNamespace(discord=discord, tools=Config().tools)
    assert instance._audio_resume_allowed("owner", "c", None) is False
    discord.allowed_users, discord.channels = [], ["another-channel"]
    assert instance._audio_resume_allowed("owner", "c", None) is False
    discord.channels = ["c"]
    assert instance._audio_resume_allowed("owner", "c", None) is True
