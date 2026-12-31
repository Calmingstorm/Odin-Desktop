"""Root surface strip and upstream safety-byte preservation."""

import ast
import hashlib
from pathlib import Path

import pytest

from scripts.maintenance.inventory import baseline_blobs, upstream_carried

ROOT = Path(__file__).resolve().parents[1]


def baseline(path):
    return baseline_blobs(ROOT)[path].decode()


def functions(text):
    return {
        node.name: ast.get_source_segment(text, node)
        for node in ast.parse(text).body
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))
    }


def test_containment_finalizers_are_source_identical():
    old = functions(baseline("src/__main__.py"))
    new = functions((ROOT / "src/__main__.py").read_text())
    for name in (
        "_enable_process_containment", "_safe_repr",
        "_FinalizeWatchdog", "_arm_finalize_watchdog", "_disarm_finalize_watchdog",
        "_finalize_and_exit", "_emergency_exit",
    ):
        assert new[name] == old[name], name
    # Exact Odin 4.46.1 function: drain audit observers and join DNS workers.
    assert hashlib.sha256(new["_finalize_loop"].encode()).hexdigest() == (
        "393a2e9806992566e87356700a4b21a06c8a9aaf0f6a3225d3049f7daaaba339")


def test_response_guard_only_approved_wording_changes():
    # Odin's own later hunks (the 4.30.0 frozen-wait fix), then the two approved swaps.
    path = "src/discord/response_guards.py"
    old = upstream_carried(path, baseline(path).encode()).decode()
    expected = old.replace(
        "# Additional patterns for scrubbing LLM responses before Discord delivery.",
        "# Additional patterns for scrubbing LLM responses before conversation delivery.",
    ).replace(
        "Scrub potential secrets from LLM responses before sending to Discord.",
        "Scrub potential secrets from LLM responses before sending to the conversation.",
    )
    assert (ROOT / "src/discord/response_guards.py").read_text() == expected


# Odin 4.31.0-4.34.0's own edits, carried in Desktop 1.11.0 (PR #835, audio input): the clip
# store's expiry sweep, the serving provider's listening route in the gateway and catalog,
# and an MCP audio result's private handle. Applied after each module's substitutions.
ODIN_431_434_MODULE_EDITS = {
    'housekeeping': (
        ('            self.maybe_cleanup()\n'
         '\n',
         '            self.maybe_cleanup()\n'
         '            from ..audio.store import sweep_audio_store\n'
         '\n'
         '            try:\n'
         '                await asyncio.to_thread(sweep_audio_store)\n'
         '            except ValueError:\n'
         '                # An unavailable optional store must not stop other cleanup.\n'
         '                log.debug("Audio store unavailable during expiry sweep")\n'
         '\n'),
    ),
    'llm_gateway': (
        ('from ..llm.errors import LLMCapacityError, LLMRequestError\n',
         'from ..llm.errors import (\n'
         '    LLMCapacityError,\n'
         '    LLMNotConfiguredError,\n'
         '    LLMRequestError,\n'
         '    LLMUnavailableError,\n'
         ')\n'),
        ('        """Attach LLM-backed compaction and reflection callbacks using the acti'
         've provider."""\n'
         '        if self.auxiliary_llm_client is not None:\n',
         '        """Attach LLM-backed compaction and reflection callbacks using the acti'
         've provider."""\n'
         '        codex = self.codex_client\n'
         '        if codex is not None and hasattr(codex, "audio_enabled"):\n'
         '            # A pinned generation can outlive a provider switch or pool swap.\n'
         '            codex.audio_enabled = lambda: self.active_client is codex\n'
         '            # The listener records a separate request under audio_listener,\n'
         '            # not a second charge attributed to the primary model.\n'
         '            codex.listener_usage = self.cost_tracker\n'
         '        if self.auxiliary_llm_client is not None:\n'),
        ('        if serving.client is None:\n'
         '            raise RuntimeError("No LLM provider configured")\n'
         '        kwargs = {"max_tokens": max_tokens}\n',
         '        if serving.client is None:\n'
         '            raise LLMNotConfiguredError("No LLM provider configured")\n'
         '        kwargs = {"max_tokens": max_tokens}\n'),
        ('                raise RuntimeError("LLM provider switch in progress — retry shortly")\n',
         '                raise LLMUnavailableError("LLM provider switch in progress — re'
         'try shortly")\n'),
        ('                raise RuntimeError("No LLM provider configured")\n',
         '                raise LLMNotConfiguredError("No LLM provider configured")\n'),
        ('                raise RuntimeError(f"LLM subsystem unavailable: {err}")\n',
         '                raise LLMUnavailableError(f"LLM subsystem unavailable: {err}")\n'),
    ),
    'mcp_dispatch': (
        ('        attachments=outcome.attachments,\n'
         '    )\n',
         '        attachments=outcome.attachments,\n'
         '        audio_sources=outcome.audio_sources,\n'
         '    )\n'),
    ),
    'tool_catalog': (
        ('        get_builtin_definitions: Callable | None = None,\n'
         '    ) -> None:\n',
         '        get_builtin_definitions: Callable | None = None,\n'
         '        get_audio_provider: Callable[[], str | None] | None = None,\n'
         '    ) -> None:\n'),
        ('        self.get_builtin_definitions = get_builtin_definitions\n'
         '        # Published MCP tool definitions (MCP campaign P3). None keeps the\n',
         '        self.get_builtin_definitions = get_builtin_definitions\n'
         '        self.get_audio_provider = get_audio_provider\n'
         '        # Published MCP tool definitions (MCP campaign P3). None keeps the\n'),
        ('            return apply_shell_contracts(self.cached, config.tools.command_shell)\n',
         '            tools = self._audio_filter(self.cached)\n'
         '            return apply_shell_contracts(tools, config.tools.command_shell)\n'),
        ('        hidden = self.backend_hidden_names(config)\n'
         '        if hidden:\n',
         '        hidden = self.backend_hidden_names(config)\n'
         '        # Audio routing is live and also consumer-specific. Do not cache\n'
         '        # that decision in the shared main/agent/loop catalog.\n'
         '        hidden.discard("analyze_audio")\n'
         '        if hidden:\n'),
        ('        return apply_shell_contracts(merged, config.tools.command_shell)\n',
         '        return apply_shell_contracts(self._audio_filter(merged), config.tools.c'
         'ommand_shell)\n'
         '\n'
         '    def audio_available(self) -> bool:\n'
         '        from ..audio import enabled\n'
         '\n'
         '        return enabled(self.get_audio_provider() if self.get_audio_provider is '
         'not None else None)\n'
         '\n'
         '    def _audio_filter(self, definitions: list[dict]) -> list[dict]:\n'
         '        if self.audio_available():\n'
         '            return definitions\n'
         '        return [tool for tool in definitions if tool["name"] != "analyze_audio"]\n'),
        ('        hidden: set[str] = set()\n'
         '        email = self.get_email_config() if self.get_email_config else getattr(c'
         'onfig, "email", None)\n',
         '        hidden: set[str] = set()\n'
         '        if not self.audio_available():\n'
         '            hidden.add("analyze_audio")\n'
         '        email = self.get_email_config() if self.get_email_config else getattr(c'
         'onfig, "email", None)\n'),
    ),
}
# Odin 4.37.0's own edit (#785), carried in Desktop 1.13.0: the direct-text lane sends a reasoning
# effort the owner chose to an OpenAI-compatible provider.
ODIN_437_441_MODULE_EDITS = {
    'llm_gateway': (
        ('        """Direct-text lane with the same canonical selection as tool dispatch."""\n'
         '        serving = self.capture_serving_identity()\n',
         '        """Direct-text lane with the same canonical selection as tool dispatch."""\n'
         '        config = self.get_config()\n'
         '        serving = self.capture_serving_identity(config)\n'),
        ('            kwargs["model"] = serving.model\n',
         '            kwargs["model"] = serving.model\n'
         '        if serving.provider in {"compat", "kimi"} and serving.reasoning_effort is no'
         't None:\n'
         "            # An omitted setting leaves the direct preset's wire default alone.\n"
         '            # An explicit medium is a real choice, even though it is also the\n'
         '            # schema default. Legacy in-memory adapters have no field tracking.\n'
         '            fields = getattr(config.openai_compatible, "model_fields_set", None)\n'
         '            if fields is None or "reasoning_effort" in fields:\n'
         '                kwargs["reasoning_effort"] = serving.reasoning_effort\n'),
    ),
}

@pytest.mark.parametrize("path", [
    "completion", "housekeeping", "llm_gateway", "mcp_dispatch", "turn_recorder",
    "steer_notifications", "scheduled_context", "tool_catalog",
])
def test_retained_neutral_modules_byte_identical(path):
    source = f"src/discord/{path}.py"
    expected = baseline(source)
    if path == "tool_catalog":
        # Readiness-filtered publication cannot reserve the complete static
        # namespace. Decision F also removes only the PDF dependency gate:
        # resolution happens on first use. Every merge/cache byte stays exact.
        substitutions = (
            ("import importlib.util\n", ""),
            (
                '        get_email_config: Callable | None = None,\n',
                '        get_email_config: Callable | None = None,\n'
                '        get_builtin_definitions: Callable | None = None,\n',
            ),
            (
                '        self.get_email_config = get_email_config\n',
                '        self.get_email_config = get_email_config\n'
                '        # The desktop composition supplies the existing readiness-gated\n'
                '        # registry, never the static documentation catalog.\n'
                '        self.get_builtin_definitions = get_builtin_definitions\n',
            ),
            (
                '        builtin = get_tool_definitions(command_shell=None)\n',
                '        builtin = (self.get_builtin_definitions() '
                'if self.get_builtin_definitions is not None\n'
                '                   else get_tool_definitions(command_shell=None))\n',
            ),
            (
                '        static_names = {t["name"] for t in builtin}\n'
                '        if computer_cfg is not None and computer_cfg.enabled:\n'
                '            static_names.update({"computer_session", "computer_observe", '
                '"computer_act"})\n',
                '        from ..tools.builtin_policy import BUILTIN_TOOL_NAMES\n\n'
                '        static_names = set(BUILTIN_TOOL_NAMES)\n',
            ),
            (
                '        # analyze_pdf: PyMuPDF lives in the optional `pdf` extra, and no\n'
                '        # install path used to install extras — so the tool was advertised on\n'
                '        # every install while its dependency was present on none of them, and\n'
                '        # calls died with "No module named \'fitz\'". Structural availability\n'
                '        # only; the handler still converts a load failure '
                'into a clean result,\n'
                '        # because find_spec proves the module is importable, not that the\n'
                '        # native library loads.\n'
                '        if importlib.util.find_spec("fitz") is None:\n'
                '            hidden.add("analyze_pdf")\n'
                '            log.info(\n'
                '                "analyze_pdf hidden from the tool catalog: PyMuPDF is not "\n'
                '                "installed. Install the \'pdf\' extra to enable it "\n'
                '                "(pip install \'.[pdf]\')."\n'
                '            )\n',
                '        # PDF is always offered: its optional dependency resolves on first use.\n',
            ),
            # Odin 4.27.0's own edit (#749): the definitions narrow themselves for the
            # configured backend, so the inline inventory-target removal moved there.
            (
                '            computer_defs = computer_definitions()\n'
                '            # Target inventory is a Hyprland capability, not a generic\n'
                '            # operation merely because another backend can explain refusal.\n'
                '            if not (\n'
                '                computer_cfg.platform == "wayland"\n'
                '                and computer_cfg.environment == "existing_session"\n'
                '                and computer_cfg.wayland_backend == "hyprland"\n'
                '            ):\n'
                '                session_schema = computer_defs[0]["input_schema"]\n'
                '                operations = session_schema["properties"]["operation"]["enum"]\n'
                '                operations.remove("inventory_targets")\n'
                '                session_schema["properties"].pop("target_id", None)\n'
                '                session_schema["properties"].pop("output_id", None)\n'
                '                session_schema["properties"].pop("candidate_epoch", None)\n',
                '            computer_defs = computer_definitions(computer_cfg)\n',
            ),
            # Desktop 1.10.0: the definitions describe the session computer use runs in
            # (the binding's runtime settings: Desktop always attaches to the user's X11
            # session), so a saved "isolated" environment never asks the model for an app.
            (
                '        computer_available: Callable | None = None,\n',
                '        computer_available: Callable | None = None,\n'
                '        computer_settings: Callable | None = None,\n',
            ),
            (
                '        self.computer_available = computer_available\n',
                '        self.computer_available = computer_available\n'
                "        # Desktop: the settings of the session computer use actually runs "
                "in (its\n"
                "        # binding's runtime settings); None falls back to the saved "
                "configuration.\n"
                '        self.computer_settings = computer_settings\n',
            ),
            (
                '            computer_defs = computer_definitions(computer_cfg)\n',
                '            # The tools describe the session they drive: Desktop attaches to the\n'
                "            # user's running X11 session whatever the saved environment says.\n"
                '            runtime = self.computer_settings() '
                'if self.computer_settings is not None else None\n'
                '            computer_defs = computer_definitions('
                'runtime if runtime is not None else computer_cfg)\n',
            ),
        )
        for before, after in substitutions:
            assert expected.count(before) == 1
            expected = expected.replace(before, after, 1)
    if path == "housekeeping":
        # Odin 4.22's own edit (#715): the throttled pass is also checked on a
        # timer that the application starts and stops. Exactly these additions.
        substitutions = (
            ("session prune.\n", "session prune, and checked on a timer started with the "
             "application.\n"),
            ("import time\n", "import asyncio\nimport sqlite3\nimport time\n"),
            ("from collections.abc import Callable\n",
             "from collections.abc import Callable\nfrom pathlib import Path\n"),
            ("        window_observer=None,\n",
             "        window_observer=None,\n        sound_dir: Path | None = None,\n"),
            ("        self._window_observer = window_observer\n",
             "        self._window_observer = window_observer\n"
             "        self._sound_dir = sound_dir\n"
             "        self._timer: asyncio.Task | None = None\n"),
            ("    def maybe_cleanup(self) -> None:\n",
             "    def start(self, tick_seconds: float = 60.0) -> None:\n"
             '        """Also run the throttled pass on a timer.\n'
             "\n"
             "        A delivered reply is otherwise the only trigger, so a quiet app skipped\n"
             "        these sweeps for as long as it was quiet. The pass and its\n"
             "        cleanup_interval throttle are unchanged; the timer only checks it.\n"
             '        """\n'
             "        if self._timer is None or self._timer.done():\n"
             "            self._timer = asyncio.create_task(self._run_timer(tick_seconds), "
             'name="housekeeping")\n'
             "\n"
             "    async def stop(self) -> None:\n"
             "        task, self._timer = self._timer, None\n"
             "        if task is not None:\n"
             "            task.cancel()\n"
             "            await asyncio.gather(task, return_exceptions=True)\n"
             "\n"
             "    async def _run_timer(self, tick_seconds: float) -> None:\n"
             "        while True:\n"
             "            await asyncio.sleep(tick_seconds)\n"
             "            self.maybe_cleanup()\n"
             "\n"
             "    def maybe_cleanup(self) -> None:\n"),
        )
        for before, after in substitutions:
            assert expected.count(before) == 1, before
            expected = expected.replace(before, after, 1)
    if path == "turn_recorder":
        # Odin 4.18's own edit: loop reflection runs under its own prompt-cache
        # ID. Exactly the import and the in_new_session wrapper change.
        substitutions = (
            ("from ..llm.secret_scrubber import scrub_output_secrets\n",
             "from ..llm.cache_session import in_new_session\n"
             "from ..llm.secret_scrubber import scrub_output_secrets\n"),
            (
                '            fire_and_forget(\n'
                '                self._reflector.reflect_on_operation(\n'
                '                    user_request=f"[autonomous loop {loop_id}] {prompt[:300]}",\n'
                '                    tools_used=[d["tool"] for d in tool_details][:20],\n'
                '                    tool_details=tool_details,\n'
                '                    final_response=outcome,\n'
                '                    is_error=is_error,\n'
                '                    user_id=user_id,\n'
                '                ),\n'
                '                name="loop_reflection",\n'
                '            )\n',
                '            fire_and_forget(\n'
                '                in_new_session(\n'
                '                    self._reflector.reflect_on_operation(\n'
                '                        user_request='
                'f"[autonomous loop {loop_id}] {prompt[:300]}",\n'
                '                        tools_used=[d["tool"] for d in tool_details][:20],\n'
                '                        tool_details=tool_details,\n'
                '                        final_response=outcome,\n'
                '                        is_error=is_error,\n'
                '                        user_id=user_id,\n'
                '                    )\n'
                '                ),\n'
                '                name="loop_reflection",\n'
                '            )\n',
            ),
        )
        for before, after in substitutions:
            assert expected.count(before) == 1
            expected = expected.replace(before, after, 1)
    for edits in (ODIN_431_434_MODULE_EDITS, ODIN_437_441_MODULE_EDITS):
        for before, after in edits.get(path, ()):
            assert expected.count(before) == 1, (path, before)
            expected = expected.replace(before, after, 1)
    if path == "housekeeping":
        # Sound expiry is always bound to the profile, never the current directory.
        after_audio = '                log.debug("Audio store unavailable during expiry sweep")\n'
        assert expected.count(after_audio) == 1
        expected = expected.replace(after_audio, after_audio + '''\
            # Never fall back to a library relative to the launch directory.
            if self._sound_dir is None:
                continue
            from ..tools.sound import sweep_clips

            try:
                await asyncio.to_thread(sweep_clips, self._sound_dir)
            except (OSError, sqlite3.Error) as error:
                log.debug("Sound clip cleanup failed: %s", type(error).__name__)
''')
    # Keep both sides of the reviewed 4.46 carry pinned. The gateway now shares
    # the recovery budget with auxiliary clients; the catalog consults login
    # state live, including for Sound. Preserve the older replay above too.
    # 4.46.3: date context, short-job budgets and per-request tool sources.
    # The first hash is the result of the earlier replay, the second the carry.
    media_edits = {
        "completion": (
            "4d72ac09da1593769a1e100da815a7208f9a3150c52ffdc283e3ae6a1e7a6d06",
            "40ac04daa127ab8ac5f5e721b4424a27c2b8f665ccebf48899b5a120d63a2f41",
        ),
        "mcp_dispatch": (
            "f185507062516fb5183cbb6d2e861472d897eadce5a5d0b361b9fc96d1e2df88",
            "e4a1d2e08a07d07454a1a5781c562c1f9dcf0a2723a46f5ee2380cee1cd319fc",
        ),
        "llm_gateway": (
            "28ee769fc742557c10bb075f05ef2bfd85181597bf70a074777810706968fa2c",
            "8e8138424050418b47b44ab1b7524532952487f01b9f3a2fd881c46fcf102bba",
        ),
        "tool_catalog": (
            "5222ecf2ae7a1bd9e6d4021035795c7b3e508797bacde59455911c6acafc418c",
            "eaab613ec4742b6196db1211370f62b103925096a8638b691977164173541df5",
        ),
    }
    actual = (ROOT / source).read_text()
    if path in media_edits:
        assert tuple(hashlib.sha256(text.encode()).hexdigest()
                     for text in (expected, actual)) == media_edits[path]
    else:
        assert actual == expected


def test_root_entrypoints_gate_before_operations(monkeypatch):
    from src import __main__, cli, restart, setup_wizard
    from src.discord.delivery import DeliveryService

    monkeypatch.setattr(__main__.sys, "argv", ["desktop"])
    with pytest.raises(SystemExit) as rejected:
        __main__.main()
    assert rejected.value.code == 2
    # The supported optional CLI is a function returning a failure status;
    # unlike the supervised core parser, empty prompt is help, not a daemon.
    import io
    from unittest.mock import Mock

    stdin = io.StringIO(" ")
    stdin.isatty = lambda: False
    monkeypatch.setattr(cli.sys, "stdin", stdin)
    transport = Mock(side_effect=AssertionError("empty prompt contacted the core"))
    monkeypatch.setattr(cli.local_client, "main", transport)
    assert cli.main() == 1
    transport.assert_not_called()
    for entry in (setup_wizard.is_setup_needed, DeliveryService):
        with pytest.raises(RuntimeError, match="Phase 2"):
            entry()
    restart.reset()
    restart.block_reexec("unverified descendants")
    with pytest.raises(RuntimeError, match="unproven teardown"):
        restart.reexec()
    restart.reset()


def test_error_formatter_neutral_total_and_bounded():
    from src.error_presentation import format_user_facing_error, sanitize_error_text

    class BadStringError(Exception):
        def __str__(self):
            raise ValueError("unreadable")

    assert format_user_facing_error(BadStringError()) == "BadStringError"
    assert format_user_facing_error(ValueError("<html>invalid</html>")) == "ValueError"
    assert len(format_user_facing_error(ValueError("x" * 1000))) == 200
    assert sanitize_error_text("clean\x01detail\nignored") == "cleandetail"


def test_environment_private_writer_shared_contract(tmp_path):
    from src.setup_wizard import write_env_file

    path = tmp_path / "environment"
    write_env_file(path, "LOCAL_SETTING=example\n")
    assert path.read_text() == "LOCAL_SETTING=example\n"
    assert path.stat().st_mode & 0o777 == 0o600


def test_workspace_preflight_failure_is_closed_without_live_provisioning(monkeypatch):
    from types import SimpleNamespace
    from unittest.mock import Mock

    from src import __main__
    from src.tools import workspace

    def unavailable(*args, **kwargs):
        raise workspace.WorkspaceError("isolated fixture unavailable")

    monkeypatch.setattr(workspace, "provision_startup_workspace", unavailable)
    monkeypatch.setattr(__main__, "_command_protected_roots", lambda config: [])
    config = SimpleNamespace(tools=SimpleNamespace(local_working_dir="fixture"))
    assert __main__._provision_command_workspace(config, Mock()) is None


def test_removed_transport_and_models_absent():
    for path in (
        "src/database/repository.py", "src/models/guild.py", "src/models/user.py",
        "src/models/infraction.py", "src/models/reminder.py", "src/discord/client.py",
        "src/discord/connection_supervisor.py", "src/discord/channel_config.py",
        "src/discord/discordpy_adapter.py", "src/discord/helpers/cooldowns.py",
        "src/discord/cogs/scheduled_report_pagination.py",
        "src/discord/views/confirm.py", "src/discord/views/role_select.py",
        "src/packaging/validate.py",
    ):
        assert not (ROOT / path).exists(), path


def test_prompt_recent_actions_use_explicit_conversation_not_transport_object():
    import inspect

    from src.discord.prompts import PromptBuilder

    for method in (PromptBuilder.build_full_prompt, PromptBuilder.build_chat_prompt):
        assert "conversation_id" in inspect.signature(method).parameters
        assert "channel" not in inspect.signature(method).parameters
    source = inspect.getsource(PromptBuilder.build_full_prompt)
    assert "recent_entries(conversation_id)" in source
    assert "channel.id" not in source
