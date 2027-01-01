"""Integrated profile-local owners for the retained runner, not a replacement tool loop.

RequestService owns locks, durable admission and guarded publication. Session
accounting is deliberately separate and runs only after that publication.
"""
# ruff: noqa: E501
from __future__ import annotations

import asyncio
import os
import time
import uuid
from collections.abc import Mapping
from contextvars import ContextVar
from copy import deepcopy
from pathlib import Path
from types import SimpleNamespace

from ..async_utils import fire_and_forget, to_thread_settled
from ..discord.channel_state import ChannelStateRegistry
from ..discord.completion import CompletionClassifier
from ..discord.housekeeping import Housekeeping
from ..discord.llm_gateway import LLMGateway
from ..discord.native_tools.registry import (
    NativeToolDispatcher,
    NativeToolEffects,
    register_native_handlers,
)
from ..discord.prompts import PromptBuilder
from ..discord.response_guards import StuckLoopTracker, scrub_response_secrets
from ..discord.tool_catalog import LIVE_MEDIA_TOOLS, ToolCatalog
from ..discord.tool_loop import ToolLoopDeps, ToolLoopRunner
from ..discord.turn_recorder import TurnRecorder
from ..llm.cache_session import bind_session, channel_session_id, in_new_session
from ..llm.codex_throttle import ThrottleRoute, throttle_scope
from ..llm.system_prompt import register_user_presets
from ..odin_log import get_logger
from ..sessions.manager import CHAT_RESPONSE_MAX_CHARS
from ..tools.builtin_policy import BUILTIN_TOOL_NAMES, BuiltinToolPolicy, unavailable_rejection
from ..tools.registry import PHASE1_EXECUTOR_TOOL_NAMES
from .platform.variants import windows_variant

log = get_logger("desktop.services")


_DESKTOP_WRITING = (
    "Write for a desktop conversation with rich Markdown. Keep the chosen voice and follow the user's requested format. "
    "Answer the actual question first. A casual exchange can be a sentence; give a complex idea room to breathe. "
    "Use connected paragraphs and concrete examples. Use headings for distinct topics, tables for comparisons, "
    "and numbered steps for sequences. Use bold sparingly. Don't turn every answer into a status report. "
    "After doing work, lead with what changed for the user, include relevant evidence and limitations, "
    "and make any next step clear. Skip routine recaps and canned sign-offs."
)


class _DesktopPromptBuilder(PromptBuilder):
    """Adapt the two retained presentation rules, before a turn or its side branch is captured.

    Match the rule in its template context, not fragments of personality, history or memory.
    No per-turn preferences or extra rewrite calls. The shared templates and loop stay intact.
    """

    def build_full_prompt(self, *args, **kwargs):
        prompt = super().build_full_prompt(*args, **kwargs)
        anchor = ("\n## Rules\n1. Tool definitions are authoritative. Ignore prior refusals if the tool exists now. "
                  "Evaluate fresh each request.\n2. ")
        return prompt.replace(
            anchor + "Keep responses concise. Code blocks for output.",
            anchor + _DESKTOP_WRITING + " Use fenced blocks for literal output, with a language tag when known.", 1)

    def build_chat_prompt(self, *args, **kwargs):
        prompt = super().build_chat_prompt(*args, **kwargs)
        anchor = "\n## Rules\n1. NEVER use emojis or emoticons in your responses."
        return prompt.replace(
            anchor + " Plain text only.\n2. Keep responses concise — this is a chat, not a document.",
            anchor + "\n2. " + _DESKTOP_WRITING, 1)


class DesktopChannelState(ChannelStateRegistry):
    """Odin's registry, with one addition for Desktop 1.11.0: a request is bound for cancellation
    when its execution starts, before its attachments are prepared (an audio worker can take a
    while), and the runner binds the same request again when its turn starts. A stop delivered
    in between belongs to that request, so the runner's binding keeps it: the turn ends at its
    first iteration, before any provider call, as any stopped turn does."""

    def set_active_request(self, channel_id, request_id, cancel_event=None):
        carried = (self.active_requests.get(channel_id) == request_id
                   and self._cancel_request_ids.get(channel_id) == request_id
                   and self.is_cancelled(channel_id))
        event = super().set_active_request(channel_id, request_id, cancel_event)
        if carried:
            event.set()
        return event


class _DesktopToolRunner(ToolLoopRunner):
    """Lend the desktop detail reader this call's inputs only for its lifetime.

    The runner's actual post-permission tool_start event enables the read.
    Admission, cancellation, dispatch and settlement all remain in Odin.
    """

    side_chats = None

    def side_chat_prompt(self, cid, owner):
        """No live request to branch from: assemble only the discussion surface."""
        prompt = self._prompt_builder.build_chat_prompt(conversation_id=cid, user_id=owner)
        tools = self._scoped_tools_for_request(user_id=owner, api_allowed=['read_conversation'],
                                                cache_result=False)
        return prompt, tools or []

    def _request_system_provider(self, st):
        resolve = super()._request_system_provider(st)

        def capture():
            system = resolve()
            if self.side_chats is not None:
                try:
                    self.side_chats.capture(st, system)
                except Exception:
                    # A non-copyable input must never break the main turn.
                    self.side_chats.latest.pop(getattr(st.message, 'conversation_id', None), None)
            return system

        return capture

    async def _finalize_or_retry(self, st, llm_resp):
        kind, result = await super()._finalize_or_retry(st, llm_resp)
        if self.side_chats is not None and kind == 'done' and not result[2]:
            self.side_chats.finished(st.message, result[0])
        return kind, result

    async def _run_one_tool(self, st, block):
        details = getattr(self._delivery, "tool_details", None)
        context = getattr(getattr(st, "message", None), "request_context", None)
        if (details is None or context is None or not isinstance(block.id, str)
                or not block.id or getattr(block, "parse_error", None)):
            return await super()._run_one_tool(st, block)
        with details.track(context, block):
            return await super()._run_one_tool(st, block)


class _ReadyPolicy(BuiltinToolPolicy):
    """Use actual owners and the same live switches at offer and dispatch."""

    def __init__(self, *args, mcp=None, media_hidden=None, **kwargs):
        super().__init__(*args, **kwargs)
        self._mcp = mcp
        self._media_hidden = media_hidden

    def is_available(self, name):
        if self.is_disabled(name):
            return False
        try:
            # An already-offered call must not survive logout. Consult the same
            # live gate as the offer, without probing audio for unrelated calls.
            if (name in LIVE_MEDIA_TOOLS and self._media_hidden is not None
                    and name in self._media_hidden()):
                return False
            if self._get_readiness().get(name) is True:
                return True
            # An MCP tool is ready while the manager requests and agents
            # dispatch to still publishes it. Built-in names are never MCP's.
            return (self._mcp is not None and name not in BUILTIN_TOOL_NAMES
                    and self._mcp.has_tool(name) is True)
        except Exception:
            return False


class _ReadyCatalog(ToolCatalog):
    def __init__(self, *, policy, **kwargs):
        super().__init__(**kwargs)
        self.policy = policy

    def merged_definitions(self, *, cache_result=True):
        from ..tools.agent_tool_policy import apply_agent_axis_policy, apply_agent_limits
        from ..tools.registry import get_documentation_tool_definitions

        existing = super().merged_definitions(cache_result=cache_result)
        cfg = self.get_config()
        hidden = self.backend_hidden_names(cfg)
        builtins = [tool for tool in get_documentation_tool_definitions(cfg.tools.command_shell)
                    if self.policy.is_available(tool["name"]) and tool["name"] not in hidden]
        builtins = apply_agent_limits(apply_agent_axis_policy(builtins, cfg), cfg)
        from ..tools.builtin_policy import BUILTIN_TOOL_NAMES

        taken = {tool["name"] for tool in builtins}
        # The retained merge may come from the cache: recheck it against the live
        # backend filter too, so a binding that is unpublished now (for example
        # mid re-enable) never leaves its tools advertised (Odin, PR #165 review).
        return builtins + [tool for tool in existing if tool["name"] not in taken
                           and tool["name"] not in hidden
                           and (tool["name"] not in BUILTIN_TOOL_NAMES
                                or self.policy.is_available(tool["name"]))]


class _ReadyDispatcher(NativeToolDispatcher):
    async def dispatch(self, tool_name, tool_input, **kwargs):
        from ..tools.builtin_policy import BUILTIN_TOOL_NAMES

        if tool_name in BUILTIN_TOOL_NAMES and not self.builtin_policy.is_available(tool_name):
            return unavailable_rejection(tool_name), NativeToolEffects()
        return await super().dispatch(tool_name, tool_input, **kwargs)


class EngineServices:
    """Real runner and upstream intake/handoff/accounting around it."""

    def __init__(self, deps, runner):
        self.deps, self.runner = deps, runner
        self.requests = None
        self._recorded = set()
        self._close_lock = asyncio.Lock()
        self._close_attempted = False
        self._cleanup_error = None
        self._execution_cleanup_results = None
        self._cleanup_outcome = {"state": "unknown", "reason": "engine_cleanup_not_complete"}
        self.producers_quiesced = False

    def bind_requests(self, requests):
        if self.requests is not None and self.requests is not requests:
            raise RuntimeError("Engine already belongs to another request service")
        self.requests = requests

    async def initialize_profile_provider(self):
        """Build startup Codex credentials off-loop after profile hydration."""
        from .management import MethodError
        from .secrets import SecretStoreError, secret_call

        gateway = self.deps.llm_gateway
        settings = getattr(gateway, "settings", None)
        if settings is None or gateway.codex_client is not None:
            return
        if not settings.config.openai_codex.enabled:
            return

        def build():
            # An empty or locked vault never becomes a cached empty auth pool.
            if not gateway.codex_accounts.vault.read():
                return None, None
            client = gateway._build("codex", settings.config)
            # The saved auxiliary comes up with its primary, as at Odin's boot;
            # otherwise it stayed off until its setting was saved again.
            startup_auxiliary = getattr(gateway, "startup_auxiliary", None)
            auxiliary = startup_auxiliary(client) if callable(startup_auxiliary) else None
            return client, auxiliary

        try:
            client, auxiliary = await secret_call(build)
        except (MethodError, SecretStoreError):
            log.warning("Desktop Codex provider unavailable at startup")
            return
        gateway.codex_client = client
        if auxiliary is not None:
            gateway.auxiliary_llm_client = auxiliary
        if gateway.active_client is not None:
            gateway.wire_callbacks()

    async def reconcile_knowledge_index(self):
        """Index stored knowledge chunks the full-text index lacks, as Odin's boot does.

        A backlog (a profile from before 1.0.5 has no full-text rows) is written in one
        transaction first; Odin's reconciliation then settles orphans and the rest.
        """
        store = getattr(self.deps, "knowledge_store", None)
        backfill = getattr(store, "backfill_fts_async", None)
        if backfill is None:
            return
        try:
            backlog = getattr(store, "backfill_fts_backlog_async", None)
            count = (await backlog() if backlog is not None else 0) + await backfill()
            if count:
                log.info("Backfilled %d knowledge chunks into FTS index", count)
        except Exception:
            log.exception("Knowledge FTS reconciliation failed")

    def diagnostics(self):
        """Public, credential-free runtime state for optional engine services."""
        d = self.deps
        ledger = d.turn_store
        if ledger is None:
            durability = {"state": "off", "reason": d.durability_reason,
                          "message": "Turn durability off; turns run without checkpoints."}
        elif not ledger.available:
            durability = {"state": "unavailable", "reason": "runtime_store_failure",
                          "message": "Turn ledger unavailable; fresh turn admission is refused."}
        else:
            durability = {"state": "on", "reason": None}
        return {"turn_durability": durability,
                "compatible_provider": {
                    "state": "skipped" if d.compatible_skipped else
                             "available" if d.llm_gateway.compatible_client is not None else "off",
                    "reason": "missing_api_key" if d.compatible_skipped else None}}

    @property
    def execution_cleanup_results(self):
        """First original-owner receipts, isolated from journal mutation."""
        return deepcopy(self._execution_cleanup_results)

    @property
    def cleanup_outcome(self):
        return deepcopy(self._cleanup_outcome)

    async def close(self):
        """Retain original barriers once, including failure and cancellation."""
        async with self._close_lock:
            if self._close_attempted:
                if self._cleanup_error is not None:
                    raise self._cleanup_error
                return
            self._close_attempted = True
            try:
                await self._close_once()
            except BaseException as error:
                self._cleanup_error = error
                self._cleanup_outcome["state"] = "unknown"
                self._cleanup_outcome.setdefault("failures", []).append({
                    "stage": "engine_close", "error_type": type(error).__name__,
                })
                raise
            else:
                self._closed = True
                self._cleanup_outcome = {"state": "released"}

    async def _close_once(self):
        from ..llm.client_lifecycle import shutdown_provider_clients
        from .resource_cleanup import ResourceCleanupError, close_execution_owners

        d = self.deps
        failures = []
        failure_evidence = []
        self._cleanup_outcome = {"state": "unknown", "failures": failure_evidence}
        # Odin 4.35.0 carry: no live-update note is admitted or sent once the engine
        # closes; a note commit already inside the delivery gets a bounded moment.
        live_updates = getattr(getattr(d, "channel_state", None), "live_updates", None)
        if live_updates is not None:
            live_updates.close_permanently()
            await live_updates.drain_sends(timeout=2.0)

        def failed(stage, error):
            failures.append(error)
            failure_evidence.append({"stage": stage, "error_type": type(error).__name__})

        async def release(owner, method, *, off_loop=False):
            if owner is None:
                return
            try:
                callback = getattr(owner, method)
                # off_loop: the owner's close may wait for a lock a worker thread
                # still holds (a cancelled reader's thread finishes on its own), so
                # wait in a settled worker, never on the event loop.
                result = await to_thread_settled(callback) if off_loop else callback()
                if hasattr(result, "__await__"):
                    await result
            except Exception as error:
                failed(method, error)
                log.exception("Desktop cleanup failed: %s", method)

        # Never close transports/storage beneath an unsettled admitted request.
        if self.requests is not None and (
            not getattr(self.requests, "_closed", False)
            or any(not task.done() for task in self.requests._tasks)
        ):
            raise RuntimeError("Desktop request producers have not quiesced")
        await release(d.channel_state, "shutdown_steering")
        await release(d.loop_manager, "shutdown")
        await release(d.scheduler, "stop")
        # Its stop clears the field: keep the task itself as settlement evidence.
        housekeeping = getattr(d, "housekeeping", None)
        housekeeping_timer = getattr(housekeeping, "_timer", None)
        await release(housekeeping, "stop")
        await release(getattr(d, "usage_rollup", None), "stop")
        mcp_service = getattr(d, "management_mcp_service", None)
        if mcp_service is not None:
            await release(mcp_service, "close")
        else:
            await release(getattr(d.runtime_context, "mcp_manager", None), "shutdown")
        active = [agent for agent in d.agent_manager._agents.values() if agent._sm.is_active]
        tasks = [agent._task for agent in d.agent_manager._agents.values()
                 if getattr(agent, "_task", None) is not None and not agent._task.done()]
        for agent in active:
            try:
                d.agent_manager.kill(agent.id, cascade=True)
            except Exception as error:
                failed("agent_kill", error)
        # A terminal state is not proof that the agent's task has settled.
        for task in tasks:
            task.cancel()
        if tasks:
            done, pending = await asyncio.wait(tasks, timeout=10.0)
            for task in done:
                if not task.cancelled():
                    task.exception()
            if pending:
                failed("agent_tasks", TimeoutError())
        await release(d.agent_manager, "cleanup")
        # Some retained APIs log timeouts rather than raise. Check actual tasks.
        producer_tasks = [getattr(d.scheduler, "_task", None), housekeeping_timer]
        # Fired schedule runs leave this set only once they have finished.
        producer_tasks += list(getattr(d.scheduler, "_dispatches", ()))
        producer_tasks += [getattr(loop, "_task", None)
                           for loop in getattr(d.loop_manager, "_loops", {}).values()]
        producer_tasks += tasks
        if any(task is not None and not task.done() for task in producer_tasks):
            failed("producer_tasks", RuntimeError("Engine producers are still settling"))
        if failures:
            raise RuntimeError("Desktop engine producers did not fully quiesce") from failures[0]
        self.producers_quiesced = True

        computer = getattr(getattr(d, "native_tools", None), "owners", {}).get("computer")
        # Retain completed rows even if cancellation interrupts a later barrier.
        self._execution_cleanup_results = {}
        await close_execution_owners(
            computer=computer, registry=getattr(d.tool_executor, "_process_registry", None),
            resources=self._execution_cleanup_results,
        )
        if any(row["state"] == "unknown" for row in self._execution_cleanup_results.values()):
            failed("execution_owners", ResourceCleanupError("Runtime resource cleanup is unverified"))
            # Unknown native input/process release can retain live execution.
            # Keep its shared transports and persistence until containment.
            raise RuntimeError("Desktop engine cleanup did not fully complete") from failures[0]
        await release(getattr(d.tool_executor, "ssh_pool", None), "close_all")
        if not getattr(d, "management_owned_browser", False):
            method = "close" if callable(getattr(d.browser_manager, "close", None)) else "shutdown"
            await release(d.browser_manager, method)
        try:
            close = getattr(d.llm_gateway, "close", None)
            if callable(close):
                await close()
            else:
                await shutdown_provider_clients(d.llm_gateway)
        except Exception as error:
            failed("providers", error)
        await release(getattr(d, "outbound_webhook_dispatcher",
                              getattr(d.runtime_context, "outbound_webhook_dispatcher", None)), "close")
        try:
            await asyncio.to_thread(d.sessions.save)
        except Exception as error:
            failed("sessions_save", error)
        await release(getattr(d, "image_backend", None), "close")
        sound = getattr(getattr(d, "native_tools", None), "owners", {}).get("sound")
        await release(getattr(sound, "studio", None), "close")
        knowledge = getattr(d, "knowledge_store", None)
        if knowledge is None:
            knowledge = getattr(d.runtime_context, "knowledge_store", None)
        await release(knowledge, "close", off_loop=True)
        await release(getattr(d, "knowledge_fts", None), "close")
        await release(d.turn_store, "close")
        if failures:
            raise RuntimeError("Desktop engine cleanup did not fully complete") from failures[0]

    def _assert_request(self, message):
        if self.requests is None:
            raise PermissionError("Durable request admission is not bound")
        self.requests.assert_request(message)

    async def _admit_turn(self, message, **kwargs):
        self._assert_request(message)
        return await self.requests.admit_turn(message, **kwargs)

    async def run(self, message, *, content=None, image_blocks=None):
        self._assert_request(message)
        d = self.deps
        cid, uid = message.conversation_id, message.owner_id
        if not d.permissions.is_owner(uid):
            raise PermissionError("Authenticated profile owner required")
        if d.llm_gateway.active_client is None:
            from .errors import NoLLMProviderError

            raise NoLLMProviderError("No selected LLM provider configured")
        content = message.content if content is None else content
        d.sessions.add_message(cid, "user", f"[{message.owner_name or uid}]: {content}", user_id=uid)
        try:
            # One cache conversation per conversation, around the whole turn:
            # history compaction, the tool loop and a skill hand-off reply.
            with bind_session(channel_session_id(cid)):
                return await self._run_turn(message, content, image_blocks)
        except BaseException:
            d.channel_state.pending_files.pop(cid, None)
            d.sessions.remove_last_message(cid, "user")
            raise
        finally:
            await d.delivery.set_status(None, task_end=True)

    def _direct_scope(self, message, cancel):
        # History compaction and the optional skill reply bypass ToolLoopRunner's
        # generation recovery. Each has its own budget, including auxiliary fallback.
        source = object()
        return throttle_scope(ThrottleRoute(
            self.deps.llm_gateway.recovery_policy().deadline_seconds,
            cancel_event=cancel,
            observer=lambda event: self.requests.record_throttle(message, event, source),
        ))

    async def _run_turn(self, message, content, image_blocks):
        d = self.deps
        cid, uid = message.conversation_id, message.owner_id
        # 1.11.0: a request stopped before its turn starts (while its attachments were prepared,
        # say) runs no model-backed history work (compaction): the runner ends it at its first
        # iteration, as any stopped turn, from the history as it stands.
        stopped = (d.channel_state.active_requests.get(cid) == message.request_id
                   and d.channel_state.is_cancelled(cid))
        trace = d.turn_recorder._new_context_trace()

        async def task_history(**kwargs):
            if stopped:
                return d.sessions.get_history(cid)[-1:]
            with self._direct_scope(message, d.channel_state.cancel_event(cid)):
                return await d.sessions.get_task_history(
                    cid, max_messages=160, current_query=content, **kwargs)

        if trace is None:
            prompt = d.prompt_builder.build_full_prompt(
                conversation_id=cid, user_id=uid, query=content)
            history = await task_history()
        else:
            with trace.phase("system_prompt"):
                prompt = d.prompt_builder.build_full_prompt(
                    conversation_id=cid, user_id=uid, query=content, trace=trace)
            with trace.phase("history"):
                history = await task_history(trace=trace)
        if image_blocks and history and history[-1]["role"] == "user":
            text = history[-1]["content"]
            history[-1] = {"role": "user", "content": list(image_blocks) + [
                {"type": "text", "text": text if isinstance(text, str) else str(text)}]}
        # Odin 4.35.0 carry: the capability is passed only while live updates are on,
        # so a turn with them off makes exactly the call it made before.
        live = getattr(self.runner, "live_updates_enabled_for", None)
        extra = {"live_updates": True} if callable(live) and live(None, cid) else {}
        response, sent, error, tools, handoff = await self.runner.run(
            message, history, system_prompt_override=prompt, trace=trace, **extra)
        if handoff and not error and d.llm_gateway.active_client:
            response, sent, error = await self._handoff(message, content, response)
        return scrub_response_secrets(response), sent, error, tools, handoff

    async def _handoff(self, message, content, response):
        d, cid, uid = self.deps, message.conversation_id, message.owner_id
        prompt = d.prompt_builder.build_chat_prompt(conversation_id=cid, user_id=uid, query=content)
        history = list(d.sessions.get_history(cid)) + [
            {"role": "assistant", "content": f"[Tool result: {response}]"},
            {"role": "user", "content": "Respond to the user based on the tool result above. "
             "Be conversational and helpful."}]
        accepted, error = None, False
        started = time.monotonic_ns()
        try:
            # The runner closed the skill's turn already. Keep Stop available for
            # this separate reply without reopening the completed tool operation.
            cancel = d.channel_state.set_active_request(cid, message.request_id)
            try:
                with self._direct_scope(message, cancel):
                    accepted = await d.llm_gateway.chat(messages=history, system=prompt)
            finally:
                # The original skill has already completed. Do not acknowledge
                # it as cancelled or alter its durable outcome.
                d.channel_state.clear_active_request(cid, message.request_id)
            response = accepted or response
        except Exception as exc:
            from ..llm.errors import LLMIncompleteResponseError

            if isinstance(exc, LLMIncompleteResponseError):
                accepted = exc.partial_text
                response = exc.partial_text + "\n\n[Provider marked this response incomplete.]"
                error = True
        if accepted is not None:
            await d.turn_recorder._save_direct_chat_trajectory(
                message_id=f"{message.request_id}:handoff", channel_id=cid,
                user_id=uid, user_name=message.owner_name, user_content=content,
                system_prompt=prompt, history=history, response=accepted,
                final_response=scrub_response_secrets(response), is_error=error,
                duration_ms=(time.monotonic_ns() - started) // 1_000_000)
        return response, False, error

    async def record_result(self, message, result):
        """RequestService calls this only after the guarded delivery commits."""
        if self.requests is None:
            raise PermissionError("Durable request admission is not bound")
        self.requests.assert_request(message, allow_terminal=True)
        identity = (message.request_id, message.generation)
        if identity in self._recorded:
            return
        response, _sent, error, tools, _handoff = result
        response = scrub_response_secrets(response)
        d, cid = self.deps, message.conversation_id
        if not error:
            # A tool-using turn's reply is stored as written, as in Odin 4.29.0
            # (#768): cut to its last paragraph, a follow-up lost what it said.
            saved = response if tools else response[:CHAT_RESPONSE_MAX_CHARS]
        elif (d.turn_store is not None
              and d.turn_store.turn_status_sync(message.turn_key) == "SUSPENDED"):
            # Odin 4.32.0 (#786): the note names the resume paths that exist under the
            # resume settings the runner was attached with.
            from types import SimpleNamespace

            from ..discord.intake_pipeline import preserved_turn_marker

            saved = preserved_turn_marker(list(tools), SimpleNamespace(
                resume_settings=getattr(self.runner, "_resume_settings", None)))
        elif tools:
            saved = (f"[Previous request used tools ({', '.join(tools[:5])}) "
                     "but encountered an error. The user may ask to retry.]")
        else:
            saved = "[Previous request encountered an error before tool execution.]"
        current_context = self.requests.context_is_current(message)
        if current_context:
            d.sessions.add_message(cid, "assistant", saved)
            d.sessions.prune()
        self._recorded.add(identity)
        if current_context:
            try:
                await asyncio.to_thread(d.sessions.save)
            except Exception as error:
                log.warning("Session save failed after committed delivery: %s", error)
        d.housekeeping.maybe_cleanup()
        if tools:
            details = d.channel_state.last_op_details.pop(cid, None)
            fire_and_forget(in_new_session(d.turn_recorder._operational_reflection(
                message.content, tools, response, error, message.owner_id, tool_details=details)),
                name="operational_reflection")


@windows_variant("src.desktop.platform.windows_engine:retain_generated_copy")
def retain_generated_copy(workspace, folder, name, data) -> str:
    """An owner-only copy of a posted image in the local workspace; its path.

    The folder must be a private directory this user owns, reached without following
    a link; otherwise no copy is kept (an OSError the caller absorbs).
    """
    directory = Path(workspace) / folder
    try:
        os.mkdir(directory, 0o700)
    except FileExistsError:
        pass
    fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        info = os.fstat(fd)
        if info.st_uid != os.geteuid() or info.st_mode & 0o077:
            raise PermissionError(f"{directory} is not a private directory")
        leaf = os.open(name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
                       0o600, dir_fd=fd)
        try:
            with os.fdopen(leaf, "wb") as handle:
                handle.write(data)
        except BaseException:
            os.unlink(name, dir_fd=fd)
            raise
    finally:
        os.close(fd)
    return str(directory / name)


def build_engine_services(config, paths, permissions, *, delivery, request_service=None,
                          codex_client=None, ollama_client=None, compatible_client=None,
                          codex_auth=None, runtime_context=None, readiness_gate=None,
                          session_manager=None, turn_store=None, channel_state=None,
                          native_owners=None, settings=None):
    """Compose explicit profile settings or injected runtime owners.

    readiness_gate is a live zero-argument Mapping[str, bool] provider. It may
    narrow real handler readiness, never invent absent owners. Credential
    resolution belongs to the profile runtime before this function is called.
    """
    from ..agents import AgentManager
    from ..agents.trajectory import AgentTrajectorySaver
    from ..audit import AuditLogger
    from ..context import ContextLoader
    from ..discord.native_tools.agents_tasks import AgentTaskDeps, AgentTaskTools
    from ..discord.native_tools.channel_ops import ChannelOpsTools
    from ..discord.native_tools.knowledge import KnowledgeTools
    from ..discord.native_tools.media import MediaTools
    from ..discord.native_tools.scheduling import SchedulingTools
    from ..discord.native_tools.sound import SoundTools
    from ..health.subsystem_guard import SubsystemGuard
    from ..knowledge.store import KnowledgeStore
    from ..learning import ConversationReflector
    from ..learning.loop_reflection import LoopReflectionGate
    from ..llm import CodexChatClient, OllamaClient, OpenAICompatibleClient
    from ..llm.codex_auth import CodexAuthPool
    from ..llm.context_compressor import CompressionStats
    from ..llm.cost_tracker import CostTracker
    from ..llm.model_breaker import ModelBreakerRegistry
    from ..llm.recovery import RecoveryPolicy
    from ..permissions.host_access import HostAccessManager
    from ..scheduler import Scheduler
    from ..search.bundled_models import bundled_model_roots
    from ..search.embedder import LocalEmbedder
    from ..search.fts import FullTextIndex
    from ..sessions import SessionManager
    from ..tools import SkillManager, ToolExecutor
    from ..tools.autonomous_loop import LoopManager
    from ..tools.hosts import HostRegistry
    from ..tools.sound import ClipLibrary, OpenAISoundBackend, SoundStudio
    from ..tools.time_parser import set_default_timezone
    from ..trajectories.saver import TrajectorySaver
    from ..turn_state import TurnStateStore
    from ..usage.rollup import UsageRollup
    from .integrations import ProfileOutboundWebhookDispatcher
    from .mcp import MCPDispatchBinding

    runtime = runtime_context or SimpleNamespace()
    get_config = (lambda: settings.config) if settings is not None else getattr(runtime, "get_config", lambda: config)
    cfg = get_config()
    outbound = getattr(runtime, "outbound_webhook_dispatcher", None)
    if outbound is None:
        outbound = ProfileOutboundWebhookDispatcher(
            get_config, secrets=settings.secrets if settings is not None else None)
    set_default_timezone(cfg.timezone)
    # Saved personality presets resolve through a registry that only a personality or settings save refreshed, so
    # after a restart a selected saved preset fell back to Odin. Publish the profile's presets before any prompt.
    register_user_presets({name: preset.model_dump()
                           for name, preset in cfg.personality.user_presets.items()})
    paths.create_private()
    state = channel_state or getattr(runtime, "channel_state", None) or DesktopChannelState()
    reflector = getattr(runtime, "reflector", None) or ConversationReflector(
        str(paths.data_dir / "learned.json"), max_entries=cfg.learning.max_entries,
        consolidation_target=cfg.learning.consolidation_target,
        injection_token_budget=cfg.learning.injection_token_budget,
        enabled=cfg.learning.enabled, enabled_provider=lambda: get_config().learning.enabled)
    context = getattr(runtime, "context_loader", None) or ContextLoader(cfg.context.directory)
    context.load()
    knowledge, embedder = getattr(runtime, "knowledge_store", None), getattr(runtime, "embedder", None)
    knowledge_fts = None
    if embedder is None and cfg.search.enabled:
        # As Odin's wiring: search on means an embedder. The package bundles its
        # model; loading is lazy, off the loop and never a download. A source
        # checkout has no bundle, so its search stays full-text only.
        roots = bundled_model_roots()
        if roots:
            embedder = LocalEmbedder(model_roots=roots)
    if knowledge is None:
        # Management and native/model tools must share one durable store. A
        # saved management document is not an absent request-side capability.
        # As Odin's, it ranks full-text and semantic matches together.
        if cfg.search.enabled:
            knowledge_fts = FullTextIndex(str(paths.data_dir / "fts.db"))
            if not knowledge_fts.available:
                knowledge_fts = None
        knowledge = KnowledgeStore(str(paths.data_dir / "knowledge.db"), fts_index=knowledge_fts)
    sessions = session_manager or getattr(runtime, "sessions", None)
    if sessions is None:
        sessions = SessionManager(max_history=cfg.sessions.max_history,
            max_age_hours=cfg.sessions.max_age_hours, persist_dir=str(paths.data_dir / "sessions"),
            reflector=reflector, vector_store=getattr(runtime, "vector_store", None), embedder=embedder,
            token_budget=cfg.sessions.token_budget, adaptive_compaction=cfg.sessions.adaptive_compaction,
            archive_max_bytes=cfg.sessions.archive_max_bytes, archive_max_files=cfg.sessions.archive_max_files,
            context_token_budget=cfg.sessions.context_token_budget,
            context_budget_overrides=cfg.sessions.context_budget_overrides)
        sessions.load()
    hosts = getattr(runtime, "host_registry", None) or HostRegistry(cfg.tools.hosts,
        profile_paths=paths, key_path=cfg.tools.ssh_key_path,
        legacy_known_hosts_path=cfg.tools.ssh_known_hosts_path, default_host=cfg.tools.default_host)
    access = getattr(runtime, "host_access_manager", None) or HostAccessManager(
        path=paths.config_dir / "host-preferences.json", available_hosts_provider=hosts.active_aliases,
        permission_manager=permissions)
    browser = getattr(runtime, "browser_manager", None)
    if browser is None and settings is not None:
        from .browser_runtime import BrowserRuntime

        browser = BrowserRuntime(settings, paths)
    elif browser is None and cfg.browser.enabled:
        from ..tools.browser import BrowserManager

        browser = BrowserManager(cdp_url=cfg.browser.cdp_url,
            default_timeout_ms=cfg.browser.default_timeout_ms,
            max_wait_timeout_seconds=cfg.browser.max_wait_timeout_seconds,
            viewport_width=cfg.browser.viewport_width, viewport_height=cfg.browser.viewport_height,
            allow_private_targets=cfg.browser.allow_private_targets)
    executor = getattr(runtime, "tool_executor", None) or ToolExecutor(cfg.tools,
        memory_path=str(paths.data_dir / "memory.json"), app_config=cfg, profile_paths=paths,
        browser_manager=browser if cfg.browser.enabled else None,
        host_registry=hosts, host_access_manager=access,
        permission_manager=permissions, email_config=cfg.email)
    executor._command_shell_config = lambda: get_config().tools.command_shell
    skill_config_store = None
    if settings is not None:
        from .skills import _ConfigStore

        skill_config_store = _ConfigStore(settings.secrets, paths.data_dir / "skills" / "config")
    skills = getattr(runtime, "skill_manager", None) or SkillManager(
        str(paths.data_dir / "skills"), tool_executor=executor,
        defer_load=settings is not None,
        memory_path=str(paths.data_dir / "memory.json"), tool_timeouts=cfg.tools.tool_timeouts,
        allowed_urls=tuple(cfg.tools.skill_allowed_urls), config_store=skill_config_store)
    scheduler = getattr(runtime, "scheduler", None) or Scheduler(
        str(paths.data_dir / "schedules.json"), desktop_recovery=True)
    audit = getattr(runtime, "audit", None) or AuditLogger(path=str(paths.data_dir / "audit.jsonl"),
        hmac_key=cfg.audit.hmac_key, classify_failures=cfg.observability.audit_failure_classification)
    agents = getattr(runtime, "agent_manager", None) or AgentManager(
        max_concurrent_agents_provider=lambda: get_config().agents.max_concurrent_agents)
    # Killing an agent stops the background jobs it started (fence first, then
    # cleanup owned by the process registry), as Odin's wiring does.
    agents.set_job_reaper(
        lambda agent_ids: executor._ensure_process_registry().reap_agent_jobs(agent_ids)
    )
    loops = getattr(runtime, "loop_manager", None) or LoopManager(agents_enabled=True)
    from ..audio.store import configure_audio_store

    try:
        # Odin 4.33.0: upload clips kept for re-listening (attachments.retention_hours, read
        # live), private to the profile, under its data directory.
        configure_audio_store(
            paths.data_dir, retention_seconds=cfg.attachments.retention_hours * 3600,
            live_retention=lambda: get_config().attachments.retention_hours * 3600,
        )
    except (ValueError, OSError):
        log.warning("Audio retention unavailable; uploads will be usable for one turn only")
    trajectories = getattr(runtime, "trajectory_saver", None) or TrajectorySaver(str(paths.data_dir / "trajectories"))
    agent_trajectories = getattr(runtime, "agent_trajectory_saver", None) or AgentTrajectorySaver(
        str(paths.data_dir / "agent_trajectories"))
    usage = getattr(runtime, "usage_rollup", None) or UsageRollup(
        str(paths.data_dir / "usage"), trajectory_directory=str(trajectories.directory),
        agent_trajectory_directory=str(agent_trajectories.directory), audit=audit)
    trajectories.set_usage_observer(usage)
    agent_trajectories.set_usage_observer(usage)
    window_observer = getattr(runtime, "window_observer", None)
    agents.set_calibration_observer(window_observer)
    if window_observer is not None:
        from ..llm.context_budget import WorkloadScope

        loops.set_calibration_releaser(lambda loop_id: window_observer.release_workload(
            WorkloadScope("loop", str(loop_id))))
    # D17: feature-off or failed-open is Odin's legacy, uncheckpointed run.
    # Keep a successfully opened owner attached: later failure must refuse
    # admission, not silently convert the runtime to legacy execution.
    ledger = None
    durability_reason = None
    if not cfg.turn_state.enabled:
        durability_reason = "disabled_by_config"
        log.info("Desktop turn durability off: disabled by configuration")
    else:
        ledger = turn_store if turn_store is not None else getattr(runtime, "turn_store", None)
        if ledger is None:
            try:
                ledger = TurnStateStore(paths.data_dir / "turn_state" / "turns.db")
            except Exception as error:
                log.warning("Desktop turn ledger failed to open: %s", type(error).__name__)
        if ledger is None or not ledger.available:
            ledger = None
            durability_reason = "store_open_failed"
            log.warning("Desktop turn durability off: ledger failed to open; running legacy turns")
    codex_client = codex_client or getattr(runtime, "codex_client", None)
    ollama_client = ollama_client or getattr(runtime, "ollama_client", None)
    compatible_client = compatible_client or getattr(runtime, "compatible_client", None)
    injected_gateway = getattr(runtime, "llm_gateway", None)
    if settings is not None and injected_gateway is not None:
        # Retain injected concrete generations and recovery owners while the
        # profile-owned gateway remains the single administrative boundary.
        codex_client = codex_client or injected_gateway.codex_client
        ollama_client = ollama_client or injected_gateway.ollama_client
        compatible_client = compatible_client or injected_gateway.compatible_client
    cc = cfg.openai_codex
    if codex_client is None and cc.enabled and settings is None:
        auth = codex_auth
        if auth is None:
            credential_path = Path(cc.credentials_path)
            if not credential_path.is_absolute():
                raise ValueError("Codex credentials require an explicit absolute profile path")
            auth = CodexAuthPool(str(credential_path))
        if auth.is_configured():
            codex_client = CodexChatClient(auth=auth, model=cc.model,
                reasoning_effort=cc.reasoning_effort, max_retries=cc.retry.max_retries,
                retry_base_delay=cc.retry.base_delay, retry_max_delay=cc.retry.max_delay,
                pool_max_connections=cc.connection_pool.max_connections,
                pool_keepalive_timeout=cc.connection_pool.keepalive_timeout,
                request_timeout=cc.request_timeout_seconds,
                stream_stall_timeout=cc.stream_stall_timeout_seconds)
    oc = cfg.ollama
    if ollama_client is None and oc.enabled:
        ollama_client = OllamaClient(base_url=oc.base_url, model=oc.model,
            max_tokens=oc.max_tokens, num_ctx=oc.num_ctx, timeout=oc.timeout, api_key=oc.api_key)
    pc = cfg.openai_compatible
    compatible_skipped = compatible_client is None and pc.enabled and not pc.api_key
    if compatible_skipped:
        log.warning("Desktop compatible provider skipped: enabled without an API key")
    if compatible_client is None and pc.enabled and pc.api_key:
        from ..llm.openai_compatible import KIMI_TOOL_ENFORCEMENT, preset_context_overflow_pattern
        from ..reasoning import compatible_reasoning_dialect

        quirks = ({"sanitize_schema": True, "reasoning_content_placeholder": True,
            "tool_enforcement": KIMI_TOOL_ENFORCEMENT, "force_temperature_model_substring": "k2.6",
            "temperature_range": (0.0, 1.0), "ignore_request_model": True} if pc.preset == "kimi" else {})
        compatible_client = OpenAICompatibleClient(api_key=pc.api_key, model=pc.model,
            base_url=pc.base_url, provider_name="compat", max_tokens=pc.max_tokens,
            request_timeout_seconds=pc.request_timeout_seconds,
            stream_stall_timeout_seconds=pc.stream_stall_timeout_seconds, tool_quirks=quirks,
            context_overflow_pattern=preset_context_overflow_pattern(pc.preset),
            reasoning_dialect=compatible_reasoning_dialect(pc), glm_clear_thinking=pc.glm_clear_thinking,
            reasoning_content_feedback_policy=pc.reasoning_content_feedback_policy,
            openrouter_routing=pc.openrouter if pc.preset == "openrouter" else None,
            model_profiles=pc.model_profiles)
    guard = getattr(runtime, "subsystem_guard", None)
    if guard is None:
        degradation = cfg.graceful_degradation
        guard = SubsystemGuard(
            degraded_threshold=degradation.degraded_threshold,
            unavailable_threshold=degradation.unavailable_threshold,
        )
    for name in ("llm_codex", "llm_ollama", "llm_compat", "codex", "ssh",
                 "knowledge", "browser"):
        guard.register(name)
    executor.subsystem_guard = guard
    lr = cfg.llm_recovery
    gateway_dependencies = dict(get_config=get_config,
        codex_client=codex_client, ollama_client=ollama_client, kimi_client=None,
        compatible_client=compatible_client, subsystem_guard=guard,
        auxiliary_llm_client=getattr(runtime, "auxiliary_llm_client", None),
        cost_tracker=getattr(runtime, "cost_tracker", None) or CostTracker(), sessions=sessions,
        reflector=reflector, model_breakers=ModelBreakerRegistry(
            generation_threshold=lr.breaker_generation_threshold,
            cooldown_base=lr.breaker_cooldown_base_seconds, cooldown_cap=lr.breaker_cooldown_cap_seconds),
        recovery_policy_source=lambda: RecoveryPolicy(
            deadline_seconds=get_config().llm_recovery.generation_deadline_seconds,
            backoff_cap=get_config().llm_recovery.backoff_cap_seconds))
    if settings is not None:
        from .codex_accounts import CodexAccountsService
        from .providers import ProviderOwner

        if injected_gateway is not None:
            for name in ("subsystem_guard", "auxiliary_llm_client", "cost_tracker",
                         "model_breakers"):
                gateway_dependencies[name] = getattr(injected_gateway, name)
            gateway_dependencies["recovery_policy_source"] = injected_gateway._recovery_policy_source
        codex = CodexAccountsService(settings)
        gateway = ProviderOwner(settings, codex, executor=executor, **gateway_dependencies)
        codex.providers = gateway
        # The async core initializes this vault-backed client off-loop after
        # composition, retaining one provider/account owner for request work.
    else:
        gateway = getattr(runtime, "llm_gateway", None) or LLMGateway(**gateway_dependencies)
    if gateway.active_client is not None:
        gateway.wire_callbacks()
    owners = dict(native_owners or getattr(runtime, "native_owners", {}) or {})

    async def publish_sound(message, data, filename, tool):
        artifact = make_artifact(message, data, filename, tool, mime="audio/wav")
        return await delivery.send(message.channel, "", files=[artifact], tool_output=True)

    # The clip index belongs to the profile, the WAVs to its local workspace.
    # Resolve the shared Codex pool on each call, including after a login change.
    sound_dir = paths.data_dir / "sound"
    sound_tools = owners.get("sound")
    if sound_tools is None:
        studio = SoundStudio(
            backend=OpenAISoundBackend(get_auth=lambda: getattr(gateway.codex_client, "auth", None)),
            library=ClipLibrary(sound_dir), get_config=get_config,
            get_workspace=executor._ensure_local_workspace)
        sound_tools = SoundTools(studio=studio, tool_executor=executor, publish=publish_sound)
        owners["sound"] = sound_tools

    def readiness():
        ready = {name: callable(executor._resolve_handler(name))
                 for name in PHASE1_EXECUTOR_TOOL_NAMES}
        # D17: registered native owners are capabilities too. The executor-only
        # Phase 1 set must not silently hide the retained Phase 2 catalog.
        from ..tools.builtin_policy import BUILTIN_TOOL_NAMES

        ready.update({name: dispatcher.handles(name) for name in BUILTIN_TOOL_NAMES
                      if name not in PHASE1_EXECUTOR_TOOL_NAMES})
        for name in ("browser_read_page", "browser_read_table", "browser_click", "browser_fill", "browser_evaluate"):
            available = getattr(browser, "available", None)
            ready[name] = (available() if callable(available)
                           else browser is not None and get_config().browser.enabled)
        for name in ("email_send", "email_search", "email_read", "email_list_recent"):
            ready[name] = bool(executor._email_config and executor._email_config.enabled)
        from ..runtime import pdf_resources

        # Decision F: PyMuPDF downloads on first use, so the tool stays offered
        # wherever that download can start, not only once it is installed.
        ready["analyze_pdf"] = pdf_resources.pdf_available()
        ready.update({"parse_time": True, "search_history": True, "search_audit": True,
                      "read_conversation": engine.requests is not None,
                      "generate_file": engine.requests is not None,
                      "post_file": engine.requests is not None,
                      "invoke_skill": engine.requests is not None,
                      "export_skill": engine.requests is not None})
        ready.update({skill["name"]: skills.has_skill(skill["name"])
                      for skill in skills.list_skills()})
        ready["browser_screenshot"] = ready["browser_read_page"] and engine.requests is not None
        for name in ("spawn_agent", "send_to_agent", "list_agents", "kill_agent", "get_agent_results",
                     "wait_for_agents", "delegate_task", "list_tasks", "cancel_task", "start_loop",
                     "stop_loop", "list_loops", "schedule_task", "list_schedules", "update_schedule",
                     "delete_schedule"):
            ready[name] = getattr(engine.deps, "background_work_ready", False)
        for name in ("search_knowledge", "ingest_document", "bulk_ingest_knowledge", "list_knowledge", "delete_knowledge"):
            ready[name] = (knowledge is not None and knowledge.available
                           and bool(get_config().search.enabled))
        extra = getattr(runtime, "native_readiness", None)
        if extra is not None:
            supplied = extra() if callable(extra) else extra
            if isinstance(supplied, Mapping):
                ready.update({name: value is True for name, value in supplied.items()
                              if dispatcher.handles(name)})
        # Publishing generated media needs a bound Desktop request. Login,
        # switches, serving route and worker checks belong to ToolCatalog.
        if engine.requests is None:
            ready.update(generate_image=False, generate_audio=False, audio_library=False)
        if readiness_gate is not None:
            try:
                supplied = readiness_gate()
            except Exception:
                return {}
            ready = {name: value and isinstance(supplied, Mapping) and supplied.get(name) is True
                     for name, value in ready.items()}
        return ready

    mcp = getattr(runtime, "mcp_manager", None)
    # Without a runtime manager (the packaged core), management binds this to its
    # MCP service's manager; until then requests and agents see no MCP tools.
    mcp_dispatch = mcp if mcp is not None else MCPDispatchBinding()
    policy = _ReadyPolicy(get_config, get_readiness=readiness, mcp=mcp_dispatch,
                          media_hidden=lambda: catalog._live_hidden_names(get_config()))
    executor.set_builtin_policy(policy)
    prompt = _DesktopPromptBuilder(get_config=get_config, context_loader=context, reflector=reflector,
        skill_manager=skills, tool_executor=executor, channel_state=state,
        get_codex_client=lambda: gateway.codex_client, host_registry=hosts, host_access_manager=access)
    def audio_provider() -> str | None:
        # The executor also uses this route in follow-up hints and after a read.
        serving = gateway.capture_serving_identity()
        return serving.provider if gateway.codex_logged_in() else None

    executor.audio_provider = audio_provider
    catalog = _ReadyCatalog(policy=policy, get_config=get_config, skill_manager=skills,
        get_audio_provider=audio_provider,
        codex_logged_in=gateway.codex_logged_in, sound_available=sound_tools.studio.available,
        get_mcp_definitions=mcp.get_tool_definitions if mcp else None,
        computer_available=lambda: bool(getattr(owners.get("computer"),
                                                "published_available", False)),
        computer_settings=lambda: getattr(owners.get("computer"), "published_settings", None),
        get_email_config=lambda: executor._email_config, get_usage_rollup=lambda: usage)
    if settings is not None:
        gateway.tool_catalog, gateway.prompt_builder = catalog, prompt
    gateway.on_provider_switch = catalog.invalidate
    if mcp is not None:
        mcp.set_on_catalog_changed(catalog.invalidate)
    recorder = TurnRecorder(get_config=get_config, trajectory_saver=trajectories,
        reflector=reflector, outbound_webhook_dispatcher=outbound,
        loop_reflection_gate=LoopReflectionGate(cooldown_hours=cfg.learning.loop_reflection_cooldown_hours,
            max_per_hour=cfg.learning.loop_reflection_max_per_hour))
    completion = CompletionClassifier(get_llm_client=lambda: gateway.active_client,
        get_auxiliary_llm_client=lambda: gateway.auxiliary_llm_client,
        get_timezone=lambda: get_config().timezone)
    agents.set_completion_classifier(completion)

    async def read_history(message, *, limit):
        engine.requests.assert_bound_request(message)
        rows = engine.requests.transcript.read_conversation(message.conversation_id, limit=limit)
        return [f"{row['role']}: {row['text']}" for row in rows]

    def current_conversation(message):
        engine.requests.assert_bound_request(message)
        return message.conversation_id

    class TranscriptHistoryTools:
        async def search_history(self, message, inp):
            from .search import TranscriptSearch

            search = TranscriptSearch(engine.requests.transcript, engine.requests.events,
                                      current_conversation=current_conversation)
            bound = KnowledgeTools(sessions=search.for_request(message),
                get_knowledge_store=lambda: knowledge, embedder=embedder, audit=audit)
            return await bound._handle_search_history(inp)

    owners.setdefault("channel_ops", ChannelOpsTools(read_visible_history=read_history))
    owners.setdefault("scheduling", SchedulingTools(scheduler=scheduler, tool_catalog=catalog))

    class SkillHistory:
        """Odin's skill history surface on the executing request's transcript."""

        async def search_history(self, query, limit=10):
            from .search import TranscriptSearch

            if engine.requests is None:
                raise PermissionError("Request admission unavailable")
            search = TranscriptSearch(engine.requests.transcript, engine.requests.events,
                                      current_conversation=current_conversation)
            history = search.for_request(engine.requests.current_bound_request())
            return await history.search_history(query, limit=limit)

    class SkillSchedules:
        """Odin's skill scheduler surface, admitted like the native schedule tools."""

        @staticmethod
        def _admitted():
            return owners["scheduling"]._admitted_service()

        async def add(self, description, action, channel_id, requester_id=None, **kwargs):
            # The authenticated owner is the requester; payload identity is not authority.
            service, message = self._admitted()
            values = {"description": description, "action": action,
                      "channel_id": channel_id, **kwargs}
            return await service.for_request(
                "schedules.save", {k: v for k, v in values.items() if v is not None}, message)

        def list_all(self):
            service, message = self._admitted()
            service.assert_request(message)
            return [s for s in scheduler.list_all() if s.get("requester_id") == message.owner_id]

        async def update(self, schedule_id, **kwargs):
            # As Scheduler.update: None leaves a field unchanged; a missing id is None.
            service, message = self._admitted()
            values = {k: v for k, v in kwargs.items() if v is not None}
            if "conversation_id" in values:
                values["channel_id"] = values.pop("conversation_id")
            return await service.for_request(
                "schedules.save", {"id": schedule_id, **values}, message)

        async def delete(self, schedule_id):
            service, message = self._admitted()
            return bool(await service.for_request(
                "schedules.delete", {"id": schedule_id}, message))

    skills.set_services(knowledge_store=knowledge, embedder=embedder,
                        session_manager=SkillHistory(), scheduler=SkillSchedules())
    owners.setdefault("knowledge", KnowledgeTools(sessions=sessions,
        get_knowledge_store=lambda: knowledge, embedder=embedder, audit=audit))
    publication_tool = ContextVar("desktop_media_publication_tool", default=None)

    def assert_skill_request(message):
        if engine.requests is None:
            raise PermissionError("Request admission unavailable")
        engine.requests.assert_bound_request(message)
        row = engine.requests.binding(message.conversation_id, message.request_id,
                                      message.generation)
        if row is None or row["state"] not in {"running", "stop_requested"}:
            raise PermissionError("Skill delivery requires an executing request")

    def make_artifact(message, data, filename, producer, *, mime=None):
        from ..tools.output_authorization import accessed_hosts
        from .delivery import ArtifactPost, posted_file_mime

        engine.requests.assert_bound_request(message)
        if not producer:
            raise PermissionError("No admitted artifact producer")
        mime = posted_file_mime(filename, mime)
        return ArtifactPost(data, filename, mime,
            "image" if mime.startswith("image/") else "file", producer,
            tuple(deepcopy(list((accessed_hosts.get() or {}).values()))))

    async def send_skill_message(message, text):
        assert_skill_request(message)
        return await delivery.send(message, text)

    async def post_skill_file(message, data, filename, caption, *, producer, mode):
        artifact = make_artifact(message, data, filename, producer)
        if mode == "stage":
            return delivery.stage_file(message, artifact)
        return await delivery.send(message.channel, caption, files=[artifact], tool_output=True)

    class DesktopMediaTools(MediaTools):
        """Adapt only the copied media handler's durable-publication seam."""

        def _delivery_available(self):
            return engine.requests is not None

        async def _publish_attachment(self, message, data, filename, caption="", *, mime=None):
            artifact = make_artifact(message, data, filename, publication_tool.get(), mime=mime)
            return await delivery.send(message.channel, caption, files=[artifact], tool_output=True)

        @staticmethod
        def _generated_image_name():
            return f"{time.strftime('%Y%m%d-%H%M%S')}-{uuid.uuid4().hex[:8]}.png"

        def _retain_generated_image(self, data, folder="generated-images"):
            # The conversation shows the posted artifact; this owner-only copy in
            # the local workspace is the one the model can open again.
            return retain_generated_copy(get_config().tools.local_working_dir, folder,
                                         self._generated_image_name(), data)

        async def _handle_generate_file(self, message, inp):
            token = publication_tool.set("generate_file")
            try:
                return await super()._handle_generate_file(message, inp)
            finally:
                publication_tool.reset(token)

        async def _handle_post_file(self, message, inp):
            token = publication_tool.set("post_file")
            try:
                return await super()._handle_post_file(message, inp)
            finally:
                publication_tool.reset(token)

        async def _handle_generate_image(self, message, inp):
            token = publication_tool.set("generate_image")
            try:
                return await super()._handle_generate_image(message, inp)
            finally:
                publication_tool.reset(token)

        async def _handle_browser_screenshot(self, message, inp):
            token = publication_tool.set("browser_screenshot")
            try:
                return await super()._handle_browser_screenshot(message, inp)
            finally:
                publication_tool.reset(token)

    from ..tools.image import ImageBackendSelector, OpenAIImageBackend

    image_backend = OpenAIImageBackend(
        get_auth=lambda: getattr(gateway.codex_client, "auth", None), get_config=get_config)
    owners.setdefault("media", DesktopMediaTools(
        get_config=get_config, browser_manager=browser, tool_executor=executor,
        image_selector=ImageBackendSelector(get_config=get_config, openai_backend=image_backend)))
    owners["transcript_history"] = TranscriptHistoryTools()
    dispatcher = _ReadyDispatcher(owners=owners, skill_manager=skills, tool_catalog=catalog,
        prompt_builder=prompt, channel_state=state, builtin_policy=policy,
        skill_delivery={"assert_request": assert_skill_request,
                        "send_message": send_skill_message, "post_file": post_skill_file})
    compression = getattr(runtime, "context_compressor", cc.context_compression if cc.context_compression.enabled else None)
    compression_stats = getattr(runtime, "compression_stats", None) or CompressionStats()
    d = SimpleNamespace(get_config=get_config, paths=paths, permissions=permissions,
        sessions=sessions, tool_executor=executor, channel_state=state, turn_store=ledger,
        durability_reason=durability_reason, compatible_skipped=compatible_skipped,
        llm_gateway=gateway, prompt_builder=prompt, tool_catalog=catalog, native_tools=dispatcher,
        delivery=delivery, turn_recorder=recorder, completion_classifier=completion,
        skill_manager=skills, audit=audit, agent_manager=agents, loop_manager=loops,
        host_registry=hosts, host_access_manager=access, scheduler=scheduler, reflector=reflector,
        context_loader=context, browser_manager=browser, readiness=readiness, runtime_context=runtime,
        usage_rollup=usage, trajectory_saver=trajectories,
        agent_trajectory_saver=agent_trajectories, window_observer=window_observer,
        knowledge_store=knowledge, knowledge_fts=knowledge_fts, image_backend=image_backend,
        embedder=embedder, mcp_dispatch=mcp_dispatch,
        compression_stats=compression_stats, outbound_webhook_dispatcher=outbound)
    d.native_owners = owners
    engine = EngineServices(d, None)
    runner = _DesktopToolRunner(ToolLoopDeps(get_config=get_config,
        get_default_system_prompt=lambda: prompt.default_prompt, get_context_compressor=lambda: compression,
        get_compression_stats=lambda: compression_stats,
        llm_gateway=gateway, prompt_builder=prompt, tool_catalog=catalog, channel_state=state,
        delivery=delivery, turn_recorder=recorder, completion_classifier=completion,
        native_tools=dispatcher, tool_executor=executor, permissions=permissions,
        skill_manager=skills, audit=audit, loop_manager=loops, stuck_loop_tracker_cls=StuckLoopTracker,
        turn_store=ledger, window_observer=window_observer, mcp_manager=mcp_dispatch,
        kill_agents_for_turn=agents.kill_for_turn, get_computer=lambda: owners.get("computer"),
        assert_request=engine._assert_request, request_admission=engine._admit_turn))
    engine.runner = runner
    # Odin 4.35.0 carry: live-update notes are committed as ``update`` messages of
    # their request through the durable delivery (no notification, never unread).
    live_updates = getattr(state, "live_updates", None)
    if live_updates is not None:
        async def send_live_update(segment, payload):
            await delivery.send_update(segment.context, payload)

        live_updates.bind_sender(send_live_update)
    owners.setdefault("agents", AgentTaskTools(AgentTaskDeps(get_config=get_config,
        llm_gateway=gateway, channel_state=state, tool_executor=executor, skill_manager=skills,
        get_knowledge_store=lambda: knowledge, embedder=embedder, audit=audit, agent_manager=agents,
        loop_manager=loops, agent_trajectory_saver=agent_trajectories,
        get_context_compressor=lambda: compression, tool_loop=runner, turn_recorder=recorder,
        prompt_builder=prompt, tool_catalog=catalog, mcp_manager=mcp_dispatch)))
    register_native_handlers(dispatcher)
    # Keep the upstream formatter but bind its sessions façade to this exact
    # admitted request's durable transcript, never compacted session history.
    dispatcher._handlers["search_history"] = ("transcript_history", "search_history", "msg_input")
    d.housekeeping = Housekeeping(get_config=get_config, sessions=sessions, channel_state=state,
        prompt_builder=prompt, agent_manager=agents, channel_logger=None, fts_index=None,
        turn_store=ledger, window_observer=window_observer, sound_dir=sound_dir)
    prompt.rebuild_default()
    if request_service is not None:
        engine.bind_requests(request_service)
    return engine
