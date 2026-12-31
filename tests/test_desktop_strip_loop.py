"""Phase 1 pins: neutral imports, hard wiring gates, unchanged safety logic."""

import ast
import hashlib
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from scripts.maintenance.inventory import baseline_blobs

ROOT = Path(__file__).resolve().parents[1]


def _baseline(path):
    return baseline_blobs(ROOT)[path].decode()


def _methods(source, class_name):
    cls = next(node for node in ast.parse(source).body
               if isinstance(node, ast.ClassDef) and node.name == class_name)
    return {node.name: ast.get_source_segment(source, node) for node in cls.body
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))}


# Odin 4.17's own edit to the loop audit (agent vision): the method stays the
# baseline body with exactly these replacements.
ODIN_417_LOOP_AUDIT = (
    ("from ..tools.media_result import image_result_parts\n",
     "from ..tools.media_result import image_result_parts, media_safe_text\n"),
    ("image_parts = image_result_parts(result)\n",
     "image_parts = image_result_parts(result)\n"
     "            # A marker image_result_parts cannot read must not be str()-ed:\n"
     "            # the audit detail would carry its pixels as text.\n"),
    ("else str(result)\n", "else media_safe_text(result)\n"),
)


# Odin 4.18/4.18.1's own edit (prompt-cache affinity): every chat turn runs under
# the cache ID it started with, and a resume passes the ID it resolved once; the
# method is the baseline with exactly these replacements.
ODIN_418_RUN_WITH_GUARDS = (
    ("async def _run_with_guards(self, st: _ChatTurn) -> "
     "tuple[str, bool, bool, list[str], bool]:\n",
     "async def _run_with_guards(\n"
     "        self, st: _ChatTurn, cache_session_id: str | None = None\n"
     "    ) -> tuple[str, bool, bool, list[str], bool]:\n"),
    ("            result = await self._run_chat_iterations(st)\n",
     "            # One cache conversation per channel session: every request of\n"
     "            # this turn (and the next turns) carries the same session ID. A\n"
     "            # turn keeps the ID it started with, also when resumed.\n"
     "            with bind_session(\n"
     "                cache_session_id or turn_session_id(str(st._ch_id), str(st._req_id))\n"
     "            ):\n"
     "                result = await self._run_chat_iterations(st)\n"),
)


# Odin 4.19's own edits (agents report up): the loop head drains reports with the
# one WI-5 checkpoint, and a stop or a suspension closes the turn's reports first.
ODIN_419_LOOP_HEAD = (
    ("            if st.drain_inbox():\n"
     "                await st.durability.on_guard_injection(st)\n",
     "            # The one place reports drain on their own (elsewhere they only ride\n"
     "            # ahead of consumed steering); one WI-5 checkpoint for both.\n"
     "            reported = st.drain_reports()\n"
     "            if st.drain_inbox() or reported:\n"
     "                await st.durability.on_guard_injection(st)\n"),
)
ODIN_419_CLOSED_REPORTS = {"_stopped": "stopped", "_suspend_turn": "suspended"}


# Odin 4.21's own edits (silent loops accept a quiet reply, PR #672): the loop's
# provider call carries the opt-in, and a silent loop's empty final is its answer.
ODIN_421_LOOP_EDITS = {
    "_call_loop_llm": (
        ('                pin_kwargs["reasoning_effort"] = serving_identity.reasoning_effort\n'
         "\n"
         "        async def _attempt():\n",
         '                pin_kwargs["reasoning_effort"] = serving_identity.reasoning_effort\n'
         '        if getattr(st, "allow_empty_reply", False):\n'
         '            pin_kwargs["allow_empty_reply"] = True\n'
         "\n"
         "        async def _attempt():\n"),
    ),
    "_record_loop_iteration": (
        ("        if response.text:\n"
         "            st.final_text = response.text\n",
         "        if response.text:\n"
         "            st.final_text = response.text\n"
         "        elif (\n"
         '            getattr(st, "allow_empty_reply", False)\n'
         "            and not response.tool_calls\n"
         '            and getattr(response, "stop_reason", None) != "incomplete"\n'
         "        ):\n"
         "            # A silent loop's empty final is the answer. Earlier pre-tool text\n"
         "            # (even a [NOTIFY]) stays in the trajectory, never in the result.\n"
         '            st.final_text = ""\n'),
    ),
}


# Odin 4.22's own edit (#723): a failing tool batch settles every sibling call
# before the turn fails; the method is the baseline with exactly these replacements.
ODIN_422_LOOP_EDITS = {
    "_execute_tool_calls": (
        ("            tool_results = await asyncio.gather(\n"
         "                *[self._run_one_tool_with_timeout(st, b) for b in tool_calls],\n"
         "            )\n",
         "            outcomes = await asyncio.gather(\n"
         "                *[self._run_one_tool_with_timeout(st, b) for b in tool_calls],\n"
         "                return_exceptions=True,\n"
         "            )\n"),
        ('        st.messages.append({"role": "user", "content": list(tool_results)})\n'
         "        return tool_results",
         "        # A member re-raises on purpose (a ledger settlement failure fails the\n"
         "        # turn closed). Raise only once every sibling has settled: until then\n"
         "        # the turn keeps its stop/steer ownership and ACTIVE state, so no tool\n"
         "        # of this batch is still running unobserved after the turn has ended.\n"
         "        settled: list[dict] = []\n"
         "        for outcome in outcomes:\n"
         "            if isinstance(outcome, BaseException):\n"
         "                raise outcome\n"
         "            settled.append(outcome)\n"
         '        st.messages.append({"role": "user", "content": list(settled)})\n'
         "        return settled"),
    ),
}



# Odin 4.27.0's own edits (#749): the turn's outcome reaches the computer finalizer, so a
# completed turn pauses an X11 task and a cancelled or failed one stops it.
ODIN_427_LOOP_EDITS = {
    "_stop_computer_turn": (
        ("async def _stop_computer_turn(self, st):\n",
         "async def _stop_computer_turn(self, st, *, completed: bool = True):\n"),
        ("                await computer.finish_turn(st)\n",
         "                if completed:\n"
         "                    await computer.finish_turn(st)\n"
         "                else:\n"
         "                    await computer.finish_turn(st, completed=False)\n"),
    ),
}
# Odin 4.31.0-4.34.0's own edits, carried in Desktop 1.11.0: audio in the loop's budget and
# results (#835), the model-agnostic failure text and terminal refusals (#800, #803), the
# suspension notice that follows the resume settings (#786) and the incomplete-response note.
# Each method is the earlier expected method with exactly these replacements.
ODIN_431_434_LOOP_EDITS = {
    '_attempt_facts': (
        ('            estimated = estimate_request_tokens(chars, images, density_milli=density)\n'
         '            return RejectedAttemptFacts(\n',
         '            estimated = estimate_request_tokens(chars, images, density_milli=density)\n'
         '            estimated += audio_tokens(messages)\n'
         '            return RejectedAttemptFacts(\n'),
    ),
    '_believed_within_effective_budget': (
        ('            return estimated <= effective\n',
         '            return estimated + audio_tokens(messages) <= effective\n'),
    ),
    '_call_loop_llm': (
        ('            return await serving_identity.client.chat_with_tools(\n'
         '                messages=st.messages,\n'
         '                system=st.system_prompt,\n'
         '                tools=st.tools or [],\n'
         '                **pin_kwargs,\n'
         '            )\n',
         '            with audio_budget(_snapshot):\n'
         '                return await serving_identity.client.chat_with_tools(\n'
         '                    messages=st.messages,\n'
         '                    system=st.system_prompt,\n'
         '                    tools=st.tools or [],\n'
         '                    **pin_kwargs,\n'
         '                )\n'),
        ('                attempt_chars, attempt_images = self._measure_payload(st.messages)\n'
         '                attempt_facts = self._attempt_facts(\n',
         '                attempt_chars, attempt_images = self._measure_payload(st.messages)\n'
         '                has_audio = bool(audio_tokens(st.messages))\n'
         '                attempt_facts = self._attempt_facts(\n'),
        ('                try:\n'
         '                    preflight_incompatible_effort(\n',
         '                try:\n'
         '                    if serving_identity.client is None:\n'
         '                        # Removed between generations: a setup failure, decided\n'
         '                        # before any breaker admits (or waits on) a request.\n'
         '                        raise LLMNotConfiguredError("No LLM provider configured")\n'
         '                    preflight_incompatible_effort(\n'),
        ('                    self._record_density(\n'
         '                        st, response, attempt_chars, attempt_images, serving_identity\n'
         '                    )\n',
         '                    if not has_audio:\n'
         '                        self._record_density(\n'
         '                            st, response, attempt_chars, attempt_images, servin'
         'g_identity\n'
         '                        )\n'),
        ('                    f"LLM call failed: {err_msg}",\n',
         '                    user_facing_llm_failure(e),\n'),
        ('                    failure_class="provider",\n',
         '                    # A refusal is terminal for the loop: resubmitting the same\n'
         '                    # goal only collects more refusals (#800).\n'
         '                    failure_class="refused" if is_content_refusal(e) else "provider",\n'),
    ),
    '_llm_error_done': (
        ('        return (f"LLM API error: {err_msg}", False, True, st.tools_used_in_loop, False)',
         '        # The user sees a neutral, model-agnostic sentence; the detail above\n'
         "        # stays in the journal and the operator's trace.\n"
         '        return (user_facing_llm_failure(api_err), False, True, st.tools_used_in'
         '_loop, False)'),
    ),
    '_run_one_loop_tool': (
        ('        _audit_meta = None\n'
         '        if isinstance(raw, ToolResult):\n',
         '        _audit_meta = None\n'
         '        audio = raw.audio_blocks if isinstance(raw, ToolResult) else ()\n'
         '        if isinstance(raw, ToolResult):\n'),
        ('            "content": result,\n'
         '        }',
         '            "content": result,\n'
         '            **({"audio_blocks": audio} if audio else {}),\n'
         '        }'),
    ),
    '_suspend_turn': (
        ('        model = cap_err.model or "The model"\n',
         ''),
        ('        text = (\n'
         '            f"{model} is out of capacity — I retried for ~{minutes} minute(s) "\n'
         '            f"without getting through. I\'ve preserved everything done so far "\n'
         '            f"({n_tools} tool call(s)) and will pick this up automatically when "\n'
         '            "capacity returns, as long as nothing else happens in this channel. "\n'
         '            "You can also reply `resume` within 24h to continue manually."\n',
         '        settings = self._resume_settings\n'
         '        auto_resume, waiter_hours = (\n'
         '            settings() if settings is not None else _DEFAULT_RESUME_SETTINGS\n'
         '        )\n'
         '        text = _suspension_notice(\n'
         '            minutes, n_tools, auto_resume, self._resume_retention_hours(), '
         'waiter_hours\n'),
    ),
    '_finalize_or_retry': (
        ('            final = (llm_resp.text or "") + "\\n\\n[Provider marked this response'
         ' incomplete.]"\n',
         '            final = (llm_resp.text or "") + "\\n\\n" + INCOMPLETE_RESPONSE_NOTE\n'),
    ),
}
# Methods those releases added (#786): sha256 of each method's source, as in Odin v4.34.0.
ODIN_431_434_LOOP_ADDED = {
    'attach_turn_resume':
        '9e24c0ef023296dd4479060e1c9cbddc0ff30aab1f0e7b9d2f494a32466566e8',
    '_resume_retention_hours':
        '9aa46def61dd2e77c8f26d5d473761315cd58dd8e2ffce9ea33dffbd4f33db41',
}
# The same releases' resume edits: a tool-using resumed answer is stored whole (#821) and an
# interrupted audio result keeps its receipt (#835).
ODIN_431_434_RESUME_EDITS = {
    '_append_session': (
        ('            body = (text or "")[:_SESSION_RESPONSE_CAP]\n',
         '            # Same rule as the intake path (#768): a reply from a tool-using\n'
         '            # turn is stored whole; only a no-tool reply keeps the cap.\n'
         '            body = (text or "") if tools_used else '
         '(text or "")[:_SESSION_RESPONSE_CAP]\n'),
    ),
    '_repair_unmatched_tool_use': (
        ('        open_uses: list[tuple[int, str]] = []\n',
         '        open_uses: list[tuple[int, str, str]] = []\n'),
        ('                    open_uses.append((message_index, block["id"]))\n',
         '                    open_uses.append((message_index, block["id"], block.get("na'
         'me", "")))\n'),
        ('                    for position, (_index, cid) in enumerate(open_uses):\n',
         '                    for position, (_index, cid, _name) in enumerate(open_uses):\n'),
        ('        if any(index != len(messages) - 1 for index, _cid in open_uses):\n',
         '        if any(index != len(messages) - 1 for index, _cid, _name in open_uses):\n'),
        ('        for _index, cid in open_uses:\n',
         '        for _index, cid, name in open_uses:\n'),
        ('            if matched_op is not None and matched_op["state"] in (\n',
         '            if name == "analyze_audio":\n'
         '                content = (\n'
         '                    "[Audio gap: no audio result survived the interruption. "\n'
         '                    "Do not rerun the original read automatically; ask for reat'
         'tachment if needed.]"\n'
         '                )\n'
         '            elif matched_op is not None and matched_op["state"] in (\n'),
    ),
}

ODIN_427_RUN_WITH_GUARDS = (
    ("        async def observe_cancel():\n"
     "            await st._cancel.wait()\n"
     "            await self._stop_computer_turn(st)\n",
     "        completed = False\n"
     "\n"
     "        async def observe_cancel():\n"
     "            await st._cancel.wait()\n"
     "            await self._stop_computer_turn(st, completed=False)\n"),
    ("                    result = (stop_result, *result[1:])\n"
     "            return result\n",
     "                    result = (stop_result, *result[1:])\n"
     "            completed = not cancelled and not bool(result[2]) and bool(terminal_confirmed)\n"
     "            return result\n"),
    ("            await self._stop_computer_turn(st)\n"
     "            if computer_stop_observer is not None:\n",
     "            await self._stop_computer_turn(st, completed=completed"
     " and not st._cancel.is_set())\n"
     "            if computer_stop_observer is not None:\n"),
)

# Odin 4.35.0 (PR #840) live updates in _run_with_guards: close note admission after the
# iterations (an ordinary finish waits only for a started send), on cancellation, on an
# escaping error, and finally summarize.
ODIN_435_RUN_WITH_GUARDS = (
    ("                result = await self._run_chat_iterations(st)\n",
     "                result = await self._run_chat_iterations(st)\n"
     "            updates = _live_updates_of(st)\n"
     "            if updates is not None:\n"
     "                # Close note admission before any terminal await. Only an\n"
     "                # ordinary finish waits, and only for the one send already\n"
     "                # started, so no note lands after the final reply.\n"
     "                ordinary = not (\n"
     "                    st._cancel.is_set()\n"
     "                    or getattr(st.durability, \"cancelled\", False)\n"
     "                    or getattr(st.durability, \"suspended\", False)\n"
     "                    or bool(result[2])\n"
     "                )\n"
     "                await updates.finish(\n"
     "                    wait_for_started_send=ordinary,"
     " reason=\"end\" if ordinary else \"interrupted\"\n"
     "                )\n"),
    ("            # stays prompt.\n"
     "            self._clear_active(st)\n",
     "            # stays prompt.\n"
     "            updates = _live_updates_of(st)\n"
     "            if updates is not None:\n"
     "                updates.close(\"cancelled\")\n"
     "            self._clear_active(st)\n"),
    ("            # is intake_pipeline's job, not ours.\n"
     "            self._channel_state.close_steer_inbox(st._ch_id, st._req_id)\n",
     "            # is intake_pipeline's job, not ours.\n"
     "            updates = _live_updates_of(st)\n"
     "            if updates is not None:\n"
     "                updates.close(\"error\")\n"
     "            self._channel_state.close_steer_inbox(st._ch_id, st._req_id)\n"),
    ("        finally:\n"
     "            # A suspended durable turn still owns its lineage and may resume.\n",
     "        finally:\n"
     "            updates = _live_updates_of(st)\n"
     "            if updates is not None:\n"
     "                updates.close(\"end\")\n"
     "                updates.summarize()\n"
     "            # A suspended durable turn still owns its lineage and may resume.\n"),
)

# Odin 4.35.0 (PR #840) live updates, per method: each change is exactly Odin's v4.34.0 -> v4.35.0
# change to that method (checked line by line when carried). _run_with_guards is pinned above;
# run, run_resumed, _call_llm and _run_one_tool_captured are adapted.
ODIN_435_LOOP_EDITS = {
    '_check_stuck_and_record': (
        (
            '                log.warning("Stuck loop confirmed after warning — terminating tool'
            ' loop")\n'
            '                self._channel_state.close_steer_inbox(st._ch_id, st._req_id)\n',
            '                log.warning("Stuck loop confirmed after warning — terminating tool'
            ' loop")\n'
            '                self._close_turn_admission(st)\n'
        ),
    ),
    '_clear_active': (
        (
            'def _clear_active(self, st: _ChatTurn) -> None:\n',
            'def _clear_active(self, st: _ChatTurn) -> None:\n'
            '        # Cap exits and handoff clear ownership without a separate fence.\n'
            '        updates = _live_updates_of(st)\n'
            '        if updates is not None:\n'
            '            updates.close("end")\n'
        ),
    ),
    '_execute_tool_calls': (
        (
            '        except LedgerIntentError as intent_err:\n',
            '        except LedgerIntentError as intent_err:\n'
            '            updates = _live_updates_of(st)\n'
            '            if updates is not None:\n'
            '                updates.discard("rejected_batch")\n'
        ),
        (
            '            return tool_results\n'
            '\n',
            '            return tool_results\n'
            '\n'
            '        updates = _live_updates_of(st)\n'
            '        if updates is not None:\n'
            '            updates.arm()\n'
        ),
        (
            '            )\n',
            '            )\n'
            '        updates = _live_updates_of(st)\n'
            '        if updates is not None:\n'
            '            updates.disarm()\n'
        ),
    ),
    '_finalize_or_retry': (
        (
            '            final = (llm_resp.text or "") + "\\n\\n" + INCOMPLETE_RESPONSE_NOTE\n'
            '            self._channel_state.close_steer_inbox(st._ch_id, st._req_id)\n',
            '            final = (llm_resp.text or "") + "\\n\\n" + INCOMPLETE_RESPONSE_NOTE\n'
            '            self._close_turn_admission(st)\n'
        ),
        (
            '        # the existing /stop and active-request cleanup timing unchanged.\n'
            '        self._channel_state.close_steer_inbox(st._ch_id, st._req_id)\n',
            '        # the existing /stop and active-request cleanup timing unchanged.\n'
            '        self._close_turn_admission(st)\n'
        ),
    ),
    '_judge_entry_stuck': (
        (
            '            log.warning("Restored tracker already confirmed-stuck — terminating'
            ' before generation")\n'
            '            self._channel_state.close_steer_inbox(st._ch_id, st._req_id)\n',
            '            log.warning("Restored tracker already confirmed-stuck — terminating'
            ' before generation")\n'
            '            self._close_turn_admission(st)\n'
        ),
    ),
    '_judge_wait_stuck': (
        (
            '            log.warning("Frozen wait repetition confirmed after warning —'
            ' terminating tool loop")\n'
            '            self._channel_state.close_steer_inbox(st._ch_id, st._req_id)\n',
            '            log.warning("Frozen wait repetition confirmed after warning —'
            ' terminating tool loop")\n'
            '            self._close_turn_admission(st)\n'
        ),
    ),
    '_llm_error_done': (
        (
            '        log.error("LLM API call failed: %s", err_msg, exc_info=api_err)\n'
            '        self._channel_state.close_steer_inbox(st._ch_id, st._req_id)\n',
            '        log.error("LLM API call failed: %s", err_msg, exc_info=api_err)\n'
            '        self._close_turn_admission(st)\n'
        ),
    ),
    '_run_chat_iterations': (
        (
            '            st.messages.append({"role": "assistant", "content":'
            ' build_assistant_content(llm_resp)})\n',
            '            st.messages.append({"role": "assistant", "content":'
            ' build_assistant_content(llm_resp)})\n'
            '            updates = _live_updates_of(st)\n'
            '            if updates is not None:\n'
            '                updates.stage(llm_resp.text, steer_mark=st.last_consumed_sequence)\n'
        ),
    ),
    '_stopped': (
        (
            '        self._channel_state.close_reports(st._ch_id, st._req_id, "stopped")\n'
            '        self._channel_state.close_steer_inbox(st._ch_id, st._req_id)\n',
            '        self._channel_state.close_reports(st._ch_id, st._req_id, "stopped")\n'
            '        self._close_turn_admission(st)\n'
        ),
    ),
    '_suspend_turn': (
        (
            '        self._channel_state.close_reports(st._ch_id, st._req_id, "suspended")\n'
            '        self._channel_state.close_steer_inbox(st._ch_id, st._req_id)\n',
            '        self._channel_state.close_reports(st._ch_id, st._req_id, "suspended")\n'
            '        self._close_turn_admission(st)\n'
        ),
    ),
}
# New methods. _close_turn_admission and _request_system_provider are byte-identical to Odin's;
# the three live_updates_* helpers are Desktop's (the global setting and the request context).
ODIN_435_LOOP_ADDED = {
    '_close_turn_admission':
        'debdecdbc212c3d72be3af4ce517b6e634597ea31d18a0e7cd039a0e994666b4',
    '_request_system_provider':
        '25a0e25fd6362029e39529a39496603e87f91281ec9fc272d15b1d2f8fcbb39d',
    'live_updates_enabled_for':
        '52a713461e371b255db0d9569d54edef0ae9994e090319dd12f79d5c272162bd',
    'live_updates_generation':
        'b3cbbbf4bdfceaf24fdf72cd5af24410ddf8a5c797f530dc9c30b9a12da04e38',
    'open_live_updates':
        '0288787556d2112b6bc64a498374e9677d3875863307dde75d8b21e38128a995',
}

# Odin 4.37.0-4.41.0's own edits, carried in Desktop 1.13.0: a rescue never resends an unchanged
# payload, a loop's skill files are sent at once, and a suspended resumed turn keeps its marker.
ODIN_437_441_LOOP_EDITS = {
    '_call_loop_llm': (
        ('                    target = ladder[rescue_passes]\n'
         '                    rescue_passes += 1\n'
         '                    compressed, report = emergency_compress_for_window(\n'
         '                        st.messages,\n'
         '                        target_chars=target,\n'
         '                        boundary=st._boundary,\n'
         '                    )\n'
         '                    report["attempt"] = rescue_passes\n'
         '                    report["trigger"] = "overflow"\n'
         '                    st.context_recoveries.append(report)\n'
         '                    if not report.get("fits"):\n'
         '                        raise\n',
         '                    while True:\n'
         '                        target = ladder[rescue_passes]\n'
         '                        rescue_passes += 1\n'
         '                        compressed, report = emergency_compress_for_window(\n'
         '                            st.messages,\n'
         '                            target_chars=target,\n'
         '                            boundary=st._boundary,\n'
         '                        )\n'
         '                        report["attempt"] = rescue_passes\n'
         '                        report["trigger"] = "overflow"\n'
         '                        st.context_recoveries.append(report)\n'
         '                        if not report.get("fits"):\n'
         '                            raise\n'
         '                        if report["compressed_chars"] < report["original_chars"]:\n'
         '                            break\n'
         '                        # Unchanged payload (it already fits this rung): never\n'
         '                        # resend it; try the next rung, or fail with none left.\n'
         '                        report["unchanged"] = True\n'
         '                        if rescue_passes >= len(ladder):\n'
         '                            raise\n'),
    ),
    '_dispatch_loop_tool_captured': (
        ('                skill_file_delivery="stage",\n',
         '                skill_file_delivery="send",\n'),
    ),
}
ODIN_437_441_RESUME_EDITS = {
    '_append_session': (
        ('        self, channel_id: str, text: str, is_error: bool, tools_used: list\n',
         '        self, channel_id: str, text: str, is_error: bool, tools_used: list,\n'
         '        *, suspended: bool = False,\n'),
        ('            if is_error:\n',
         '            if suspended:\n'
         "                # A preserved turn also returns is_error, but it hasn't ended.\n"
         '                from .intake_pipeline import preserved_turn_marker\n'
         '\n'
         '                body = preserved_turn_marker(tools_used, self)\n'
         '            elif is_error:\n'),
    ),
}


# Keep the earlier edit chains for these two methods as well as the v4.46.1 pins below.
ODIN_4461_LOOP_EDITS = {
    "_call_loop_llm": (
        ("                        retry_circuit_open=False,\n",
         "                        retry_circuit_open=False,\n"
         "                        wait_on_throttle=True,\n"
         "                        cancel_event=cancel_event,\n"),
    ),
    "_run_one_loop_tool": (
        ("                audit_owned_by_caller=True,\n",
         "                audit_owned_by_caller=True,\n"
         '                **({"loop_cancel": st.cancel_event} '
         'if tool_name == "generate_image" else {}),\n'),
    ),
}

# SHA-256 of _methods on Odin v4.46.1:src/discord/tool_loop.py, not of the port.
ODIN_4461_LOOP_SHA256 = {
    "_finish_loop": "bda2656df0466b9079ee076447402c8e0b0c3917df07d1887a1da0e1c24b4431",
    "_call_loop_llm": "44e3e7cc82e50c9e23af46a7c52c26c8ae369affcec11844f71c443bb43e5cf9",
    "_run_one_loop_tool": "c4ed1b69bde3b7295ad78aacc952c29be378df9040de9eb27d8bc0f143af618b",
    "_run_one_tool_with_timeout":
        "dcd5540b649a872831a6e5b4628a8684713aadd5ab1714f553fed6f25701a5aa",
    "_finalize_cap_hit": "aa5d9719596189ec3b0b270ab532c0f56f55c99d8003016cab5545ddb5981c94",
    "_image_throttle_scope": "11df9796458be8909239a1549c34746820cd55bd363250b8c19f96b59147be3d",
    "dispatch_loop_tool": "65d693aecfb8b7b12820e491c14184de1b41aefe4b00598938ecbb52ba229dcc",
}

# Undo only these exact Desktop edits before hashing. Chat publishes wait events and
# has no Discord turn ID; loop cancellation travels directly, not via a Discord proxy.
DESKTOP_TO_ODIN_4461 = {
    "_run_one_tool_with_timeout": (
        ("cancel_event=st._cancel,\n"
         "                                  observer=self._chat_throttle_observer(st))",
         "cancel_event=st._cancel)"),
        ('                    attribution={"call_id": block.id, "iteration": st.iteration},\n',
         '                    attribution={\n'
         '                        "call_id": block.id, "iteration": st.iteration,\n'
         '                        "turn_id": str(getattr(st.message, "id", "")),\n'
         '                    },\n'),
    ),
    "_finalize_cap_hit": (
        ('            f"complete. Raise Chat tool iterations in Settings if this happens often."',
         '            f"complete. Raise `tools.max_tool_iterations_chat` in config "\n'
         '            f"(or via the web UI) if this happens often."'),
    ),
    "_run_one_loop_tool": (
        ('                **({"loop_cancel": st.cancel_event} '
         'if tool_name == "generate_image" else {}),\n',
         ''),
    ),
    "_image_throttle_scope": (
        ("tool_input, *, autonomous=False, loop_cancel=None):", "tool_input, msg_proxy):"),
        ("deadline_seconds,\n            wait_first=autonomous or dispatch is not None,",
         "deadline_seconds, wait_first=True,"),
        ("cancel_event=loop_cancel,",
         'cancel_event=getattr(msg_proxy, "cancel_event", None) if not dispatch else None,'),
    ),
    "dispatch_loop_tool": (
        ("        loop_cancel: asyncio.Event | None = None,\n", ""),
        ("            with ToolLoopRunner._image_throttle_scope(\n"
         "                self, tool_name, tool_input, autonomous=True, loop_cancel=loop_cancel,\n"
         "            ):",
         "            with ToolLoopRunner._image_throttle_scope("
         "self, tool_name, tool_input, msg_proxy):"),
        ("            with ToolLoopRunner._image_throttle_scope(self, tool_name, tool_input):",
         "            with ToolLoopRunner._image_throttle_scope("
         "self, tool_name, tool_input, msg_proxy):"),
    ),
}


def _later(name, text, edits=None):
    """Apply the ordered loop edits through v4.46.1, or just the explicit map."""
    stages = ((ODIN_431_434_LOOP_EDITS, ODIN_435_LOOP_EDITS, ODIN_437_441_LOOP_EDITS,
               ODIN_4461_LOOP_EDITS)
              if edits is None else (edits,))
    for stage in stages:
        for old, new in stage.get(name, ()):
            assert text.count(old) == 1, (name, old)
            text = text.replace(old, new, 1)
    return text


ODIN_433_AUDIO_SCRUB = """
if tool_name == "analyze_audio":
    public_keys = {"start_s", "end_s", "sample_rate_hz", "extract_audio", "track"}
    return {
        key: (value if key in public_keys and type(value) in (int, float, bool)
              else "[redacted]")
        for key, value in tool_input.items()
    }
"""


def test_all_unadapted_loop_phase_bodies_are_byte_identical():
    path = "src/discord/tool_loop.py"
    baseline = _methods(_baseline(path), "ToolLoopRunner")
    desktop = _methods((ROOT / path).read_text(), "ToolLoopRunner")
    # Undo exactly the 4.46.3 source bindings before replaying earlier carries.
    bindings = {
        "_call_loop_llm": (
            '            st.sources = ToolSources.capture(self, '
            '(t["name"] for t in st.tools or ()))\n',
            ""),
        "run_autonomous": (
            "            with bind_sources(st.sources):\n"
            "                await self._execute_loop_tools(st, response)",
            "            await self._execute_loop_tools(st, response)"),
        "_run_one_tool": (
            '            if block.name == "delegate_task":\n'
            '                with bind_sources(getattr(st, "sources", None)):\n'
            '                    return await self._run_one_tool_captured(st, block)\n', ""),
        "_dispatch_loop_tool_captured": (
            "        sources = loop_sources.get()\n"
            "        if sources and tool_name in sources.routes:\n"
            "            refusal = sources.refusal(tool_name, self._skill_manager, "
            "self._mcp_manager)\n"
            "            if refusal is not None:\n"
            "                return refusal\n", ""),
    }
    for name, (after, before) in bindings.items():
        assert desktop[name].count(after) == 1, name
        desktop[name] = desktop[name].replace(after, before, 1)
    carried = baseline["_audit_loop_tool_outcome"]
    for old, new in ODIN_417_LOOP_AUDIT:
        assert carried.count(old) == 1, old
        carried = carried.replace(old, new)
    assert desktop["_audit_loop_tool_outcome"] == carried
    guarded = baseline["_run_with_guards"]
    for old, new in (*ODIN_418_RUN_WITH_GUARDS, *ODIN_427_RUN_WITH_GUARDS,
                     *ODIN_435_RUN_WITH_GUARDS):
        assert guarded.count(old) == 1, old
        guarded = guarded.replace(old, new)
    assert desktop["_run_with_guards"] == guarded
    looped = baseline["_run_chat_iterations"]
    for old, new in (*ODIN_419_LOOP_HEAD, *ODIN_435_LOOP_EDITS["_run_chat_iterations"]):
        assert looped.count(old) == 1, old
        looped = looped.replace(old, new)
    assert desktop["_run_chat_iterations"] == looped
    close = "        self._channel_state.close_steer_inbox(st._ch_id, st._req_id)\n"
    for name, reason in ODIN_419_CLOSED_REPORTS.items():
        assert baseline[name].count(close) == 1, name
        reports = f'        self._channel_state.close_reports(st._ch_id, st._req_id, "{reason}")\n'
        assert desktop[name] == _later(name, baseline[name].replace(close, reports + close)), name
    for name, edits in (*ODIN_421_LOOP_EDITS.items(), *ODIN_422_LOOP_EDITS.items(),
                        *ODIN_427_LOOP_EDITS.items()):
        edited = baseline[name]
        for old, new in edits:
            assert edited.count(old) == 1, (name, old)
            edited = edited.replace(old, new)
        assert desktop[name] == _later(name, edited), name
    families = {*ODIN_419_CLOSED_REPORTS, *ODIN_421_LOOP_EDITS, *ODIN_422_LOOP_EDITS,
                *ODIN_427_LOOP_EDITS}
    for name in ODIN_431_434_LOOP_EDITS.keys() - families:
        assert desktop[name] == _later(name, baseline[name]), name
    for name in (ODIN_435_LOOP_EDITS.keys() - families - ODIN_431_434_LOOP_EDITS.keys()
                 - {"_run_chat_iterations"}):
        assert desktop[name] == _later(name, baseline[name]), name
    for name in (ODIN_437_441_LOOP_EDITS.keys() - families - ODIN_431_434_LOOP_EDITS.keys()
                 - ODIN_435_LOOP_EDITS.keys()):
        assert desktop[name] == _later(name, baseline[name]), name
    for name, digest in (*ODIN_431_434_LOOP_ADDED.items(), *ODIN_435_LOOP_ADDED.items()):
        assert hashlib.sha256(desktop[name].encode()).hexdigest() == digest, name
    for name, digest in ODIN_4461_LOOP_SHA256.items():
        upstream = _later(name, desktop[name], DESKTOP_TO_ODIN_4461)
        assert hashlib.sha256(upstream.encode()).hexdigest() == digest, name
    # Desktop alone has a per-call progress publisher (concurrent image waits).
    assert desktop["_chat_throttle_observer"] == (
        'def _chat_throttle_observer(self, st):\n'
        '        publish = getattr(self, "_record_throttle", None)\n'
        '        source = object()  # concurrent image calls can be waiting independently\n'
        '        return (lambda event: publish(st.message, event, source)) '
        'if publish is not None else None')
    adapted = {
        "run", "run_resumed", "_prepare_chat_turn", "_scoped_tools_for_request",
        "_call_llm", "run_autonomous", "_finalize_loop", "__init__",
        "_run_one_tool_captured", "_audit_tool_outcome",
        # Step 6B replaces only the proxy/removed prompt parameter and adds
        # admitted owner checks. Real execution is exercised by background_core.
        "_prepare_loop_turn", "dispatch_loop_tool_inner",
        # Exactly Odin 4.17's, 4.18's, 4.19's, 4.21's, 4.22's and 4.27's edits, pinned above.
        "_audit_loop_tool_outcome", "_run_with_guards",
        "_run_chat_iterations", "_stopped", "_suspend_turn",
        *ODIN_421_LOOP_EDITS, *ODIN_422_LOOP_EDITS, *ODIN_427_LOOP_EDITS,
        # Exactly Odin 4.31.0-4.34.0's, 4.35.0's and 4.37.0-4.41.0's edits, pinned above.
        *ODIN_431_434_LOOP_EDITS, *ODIN_435_LOOP_EDITS, *ODIN_437_441_LOOP_EDITS,
        *ODIN_4461_LOOP_SHA256,
    }
    assert (baseline.keys() | ODIN_431_434_LOOP_ADDED.keys() | ODIN_435_LOOP_ADDED.keys()
            | {"_image_throttle_scope", "_chat_throttle_observer"}
            == desktop.keys())
    for name in baseline.keys() - adapted:
        assert desktop[name] == baseline[name], name


def test_resume_no_replay_revision_and_waiter_logic_is_byte_identical():
    path = "src/discord/turn_resume.py"
    baseline = _methods(_baseline(path), "TurnResumeManager")
    desktop = _methods((ROOT / path).read_text(), "TurnResumeManager")
    for name in (
        "_repair_unmatched_tool_use", "_unresolved_ops", "_auto_resume_waiter",
        "_session_revision", "_release_calibration", "_append_session",
    ):
        earlier = _later(name, baseline[name], ODIN_431_434_RESUME_EDITS)
        assert desktop[name] == _later(name, earlier, ODIN_437_441_RESUME_EDITS), name


def test_loop_policy_preserves_all_behavioral_asymmetries():
    path = "src/discord/tool_loop.py"
    before = ast.parse(_baseline(path))
    after = ast.parse((ROOT / path).read_text())
    for name in ("CHAT_POLICY", "AUTONOMOUS_POLICY"):
        old = next(node for node in before.body if isinstance(node, ast.Assign)
                   and any(isinstance(target, ast.Name) and target.id == name
                           for target in node.targets))
        new = next(node for node in after.body if isinstance(node, ast.Assign)
                   and any(isinstance(target, ast.Name) and target.id == name
                           for target in node.targets))
        if name == "CHAT_POLICY":
            next(keyword for keyword in old.value.keywords
                 if keyword.arg == "trajectory_source").value.value = "conversation"
        else:  # Odin 4.41.0: what a skill sends in a loop is posted at once.
            next(keyword for keyword in old.value.keywords
                 if keyword.arg == "skill_file_delivery").value.value = "send"
        assert ast.dump(new) == ast.dump(old), name


def test_storage_helper_extraction_is_structurally_identical():
    before = ast.parse(_baseline("src/discord/tool_loop_helpers.py"))
    after = ast.parse((ROOT / "src/storage_redaction.py").read_text())
    for name in ("_deep_scrub_strings", "_scrub_tool_input_for_storage"):
        old = next(node for node in before.body
                   if isinstance(node, ast.FunctionDef) and node.name == name)
        new = next(node for node in after.body
                   if isinstance(node, ast.FunctionDef) and node.name == name)
        for node in ast.walk(old):
            if isinstance(node, ast.ImportFrom) and node.level == 2:
                node.level = 1
        if name == "_scrub_tool_input_for_storage":
            # Odin 4.33.0 (PR #835), carried: analyze_audio keeps only its numeric options.
            old.body.insert(1, ast.parse(ODIN_433_AUDIO_SCRUB).body[0])
        assert ast.dump(new) == ast.dump(old), name


def test_neutral_import_tree_without_discord():
    # A clean interpreter is important: an already-imported fake transport
    # module must not conceal an operative dependency in this proof.
    code = '''
import importlib.abc, sys
class RejectTransport(importlib.abc.MetaPathFinder):
    def find_spec(self, fullname, path=None, target=None):
        if fullname == "discord" or fullname.startswith("discord."):
            raise AssertionError("operative transport import: " + fullname)
sys.meta_path.insert(0, RejectTransport())
import src.storage_redaction
import src.discord.tool_loop_helpers
import src.discord.tool_loop
import src.discord.turn_resume
assert "discord" not in sys.modules
'''
    result = subprocess.run([sys.executable, "-c", code], cwd=ROOT,
                            capture_output=True, text=True)
    assert result.returncode == 0, result.stderr


@pytest.mark.asyncio
async def test_uncomposed_execution_entrypoints_fail_before_any_dependency_access():
    from src.discord.tool_loop import (
        Phase2WiringRequired,
        ToolLoopRunner,
        _best_effort_typing,
        _LoopMessageProxy,
    )
    from src.discord.turn_resume import TurnResumeManager

    runner = ToolLoopRunner.__new__(ToolLoopRunner)
    with pytest.raises(Phase2WiringRequired):
        ToolLoopRunner(None)
    for operation in (
        runner.run(None, []), runner.run_resumed(None),
        runner._prepare_chat_turn(None, [], None, None, None),
        runner.run_autonomous("", None, None, "owner"),
    ):
        with pytest.raises(Phase2WiringRequired):
            await operation
    # Desktop presence is not transport input and publishes no model candidate.
    async with _best_effort_typing(None):
        pass
    with pytest.raises(Phase2WiringRequired):
        _LoopMessageProxy(None, "owner")
    with pytest.raises(Phase2WiringRequired):
        TurnResumeManager(store=None, tool_loop=None, llm_gateway=None,
                          channel_state=None, sessions=None, delivery=None,
                          permissions=None, tool_catalog=None, get_config=None,
                          fetch_message=None)
    manager = TurnResumeManager.__new__(TurnResumeManager)
    with pytest.raises(Phase2WiringRequired):
        manager.on_turn_suspended(None, "generation")
    with pytest.raises(Phase2WiringRequired):
        await manager.try_explicit_resume(None)
    with pytest.raises(Phase2WiringRequired):
        await manager._run_auto_resume(None, {}, set())


@pytest.mark.asyncio
@pytest.mark.parametrize("condition,expected,rejected", [
    ("denied", "The conversation store currently denies access to the original message", False),
    ("unavailable", "The conversation store could not fetch the original message yet", False),
    ("missing", "the original message is gone", True),
    ("empty", "the original message could not be fetched yet", False),
    ("timeout", "the original message could not be fetched yet", False),
    ("other", "the original message could not be fetched yet", False),
    ("generic_permission", "the original message could not be fetched yet", False),
])
async def test_resume_receipts_match_actual_store_conditions(condition, expected, rejected):
    from src.discord.turn_resume import (
        ConversationAccessDenied,
        ConversationFetchUnavailable,
        ConversationMessageNotFound,
        TurnResumeManager,
    )
    from src.turn_state.store import TurnKey

    errors = {
        "denied": ConversationAccessDenied(),
        "unavailable": ConversationFetchUnavailable(),
        "missing": ConversationMessageNotFound(),
        "timeout": TimeoutError(), "other": RuntimeError(),
        "generic_permission": PermissionError(),
    }
    async def fetch(*args):
        if condition in errors:
            raise errors[condition]
        return None

    rejections = []
    manager = TurnResumeManager.__new__(TurnResumeManager)
    manager._fetch_message = fetch
    manager._store = SimpleNamespace(
        reject_resumable_sync=lambda *args: rejections.append(args),
    )
    manager._release_workload = None
    manager._tool_loop = None  # Odin 4.35.0: the rebuild reads it for live updates (none here)
    key = TurnKey(source="conversation", channel_id="c", message_id="m")
    assert await manager._validate_and_rebuild(key, {}) == (None, None, expected)
    assert bool(rejections) is rejected


@pytest.mark.asyncio
@pytest.mark.parametrize("changed,reason", [
    ("author", "the original author no longer matches"),
    ("content", "the original message was edited"),
])
async def test_resume_refuses_materially_changed_original_before_reconstruction(changed, reason):
    from src.discord.turn_resume import TurnResumeManager
    from src.turn_state.codec import compute_content_digest
    from src.turn_state.store import TurnKey

    original = SimpleNamespace(
        author=SimpleNamespace(id="other" if changed == "author" else "owner"),
        content="changed" if changed == "content" else "original",
    )
    async def fetch(*args):
        return original
    rejections = []
    manager = TurnResumeManager.__new__(TurnResumeManager)
    manager._fetch_message = fetch
    manager._store = SimpleNamespace(reject_resumable_sync=lambda *args: rejections.append(args))
    manager._release_workload = None
    manager._tool_loop = None  # Odin 4.35.0: the rebuild reads it for live updates (none here)
    key = TurnKey(source="conversation", channel_id="c", message_id="m")
    row = {"user_id": "owner", "content_digest": compute_content_digest("original")}
    assert await manager._validate_and_rebuild(key, row) == (None, None, reason)
    assert len(rejections) == 1


def test_request_preamble_keeps_history_no_replay_bytes_without_bot_origin_surface():
    from src.discord.tool_loop_helpers import build_request_preamble
    source = _baseline("src/discord/tool_loop_helpers.py")
    node = next(node for node in ast.parse(source).body
                if isinstance(node, ast.FunctionDef) and node.name == "build_request_preamble")
    namespace = {"Any": object}
    exec(ast.get_source_segment(source, node), namespace)
    values = dict(request_id="r", request_time="time", user_display="owner",
                  user_id="o", message_id="m", channel_description="Conversation: c")
    for has_history in (True, False):
        assert build_request_preamble(**values, has_history=has_history) == namespace[
            "build_request_preamble"](**values, has_history=has_history)
    with pytest.raises(TypeError):
        build_request_preamble(**values, has_history=True, from_another_bot=True)


def test_owner_filter_has_no_bypass_parameter_and_missing_authority_denies():
    from src.discord.tool_loop import ToolLoopRunner
    runner = ToolLoopRunner.__new__(ToolLoopRunner)
    runner._get_config = lambda: SimpleNamespace(tools=SimpleNamespace(enabled=True))
    runner._tool_catalog = SimpleNamespace(merged_definitions=lambda: [{"name": "read_file"}])
    runner._permissions = SimpleNamespace()
    assert runner._scoped_tools_for_request(user_id="owner") is None
    del runner._tool_catalog
    assert runner._scoped_tools_for_request(
        user_id="owner", current_tools=[{"name": "read_file"}],
    ) is None
    with pytest.raises(TypeError):
        runner._scoped_tools_for_request(user_id="owner", bypass_rbac=True)
