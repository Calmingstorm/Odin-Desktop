"""Scheduler and digest callbacks (RFC-001 P10, RFC-002 P3).

The scheduled-task action router (reminder/check/workflow/digest),
workflow step execution with condition and on_failure semantics, the
scoped scheduled dispatch, the infrastructure digest and failure alert
projections. Admission and durable delivery await Phase 2, without emulated
messages. Narrow-deps since RFC-002 P3: live ``config`` comes as a provider
callables; the LLM surface comes in as the gateway (which owns the
swappable provider clients); cross-component calls (loop dispatch, agent
collection) take the components directly — construction order in
``wiring.build_components`` guarantees they exist.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from contextvars import ContextVar
from dataclasses import dataclass
from typing import TYPE_CHECKING

from ..llm.short_job import VisibleTokens
from ..odin_log import get_logger
from ..scheduler.scheduler import (
    FailureNotReplayedError,
    NonRetryableScheduleError,
    UncertainOrderError,
)
from ..tools import ToolResult
from ..tools.execution_outcome import order_evidence
from ..tools.nested_payload import validate_nested_payload
from ..tools.output_authorization import tool_scope_allows
from ..tools.output_delivery import TOOL_OUTPUT_MAX_CHARS, DeliveredOutput
from ..tools.runtime_delivery import complete_output_text
from ..tools.windows_host import runs_windows
from .background_task import _check_condition, _is_error_output
from .mcp_dispatch import ToolSources, bind_sources, loop_sources
from .mcp_dispatch import uncertain_outcome as mcp_uncertain_outcome
from .response_guards import scrub_response_secrets

if TYPE_CHECKING:
    from ..audit.logger import AuditLogger
    from ..tools.executor import ToolExecutor
    from ..tools.hosts import HostRegistry
    from .llm_gateway import LLMGateway
    from .native_tools.agents_tasks import AgentTaskTools
    from .scheduled_report import ScheduledReportPaginationService
    from .tool_loop import ToolLoopRunner

log = get_logger("scheduled_events")
_scheduled_execution = ContextVar("desktop_scheduled_execution", default=None)


def _require_phase2() -> None:
    if _scheduled_execution.get() is not None:
        return
    raise NonRetryableScheduleError(
        "Scheduled execution requires Phase 2 durable admission, "
        "conversation authority and delivery."
    )


async def _publish_notice(conversation_id: str, text: str) -> None:
    active = _scheduled_execution.get()
    if active is not None:
        handler, message = active
        if message.conversation_id != conversation_id:
            raise NonRetryableScheduleError("Foreign scheduled destination")
        # Live delivery failures retain the owner's configured retry policy.
        # Interrupted-run recovery, not publication, owns the no-replay rule.
        await handler._publish_notice(message, text)
        return
    raise NonRetryableScheduleError(
        "Conversation publication is unavailable until Phase 2; do not replay the producer."
    )

# Tools whose failures this release reports for the first time (#764, #805, #808,
# #809). A failed one ends its scheduled run without a replay by the schedule's
# retries, as before, when these failures read as successes: a search engine's
# refusal does not clear within a retry delay, and a browser action, list change,
# skill change or knowledge import may already have taken effect. The schedule
# runs again at its next regular time.
FAILURES_NOT_REPLAYED = frozenset({
    "web_search", "browser_click", "browser_fill", "browser_evaluate", "manage_list",
    "create_skill", "edit_skill", "delete_skill", "enable_skill", "disable_skill",
    "export_skill", "skill_status", "bulk_ingest_knowledge",
})

# Disk and memory probe for the infrastructure digest, by the target's declared
# OS. Stock macOS df has no --exclude-type and macOS has no `free`. Its df -I
# drops the inode columns so the volume list fits the digest's section. The
# memory probe fails when any part fails: top's own exit status is checked
# before its output is filtered (a pipeline reports only grep's), and a
# missing PhysMem line or a failed sysctl fails it too.
_DIGEST_PROBES = {
    "linux": ("df -h --exclude-type=tmpfs --exclude-type=devtmpfs", "free -h"),
    "macos": (
        "df -h -I -l -T nodevfs,autofs",
        "t=$(top -l 1 -n 0) && printf '%s\\n' \"$t\" | grep '^PhysMem' && sysctl vm.swapusage",
    ),
    "windows": (
        "Get-CimInstance Win32_LogicalDisk -Filter 'DriveType=3' -ErrorAction Stop | "
        "ForEach-Object { '{0} {1:N0} GB, {2:N0} GB free' -f "
        "$_.DeviceID, ($_.Size / 1GB), ($_.FreeSpace / 1GB) }",
        "$o = Get-CimInstance Win32_OperatingSystem -ErrorAction Stop; "
        "'Memory {0:N1} GB, {1:N1} GB free' -f "
        "($o.TotalVisibleMemorySize / 1MB), ($o.FreePhysicalMemory / 1MB)",
    ),
}


def _digest_probes(host_os: object) -> tuple[str, str]:
    """(disk, memory) commands for a target; unknown or missing OS -> Linux."""
    if isinstance(host_os, str) and host_os in _DIGEST_PROBES:
        return _DIGEST_PROBES[host_os]
    return _DIGEST_PROBES["linux"]


def _notice_output(result: ToolResult, *, preview: int) -> str:
    """Show inline output without a Discord cut. Keep retained envelopes short;
    only a condition or a stored report should fetch the full producer output.
    """
    text = result.output
    retained = isinstance(text, DeliveredOutput) and (text.retained_text_id or text.truncated)
    limit = preview if retained or result.truncated else TOOL_OUTPUT_MAX_CHARS
    return text if len(text) <= limit else text[:limit] + "\n… (truncated)"


@dataclass(frozen=True)
class ScheduledEventsDeps:
    """The true dependency surface of the scheduled-events handlers."""

    get_config: Callable  # live root — replaced by config hot-reload
    tool_executor: ToolExecutor
    audit: AuditLogger
    llm_gateway: LLMGateway  # owns the swappable provider clients
    tool_loop: ToolLoopRunner  # shared dispatch path
    agent_task_tools: AgentTaskTools  # agent result collection in workflows
    scheduled_reports: ScheduledReportPaginationService | None = None
    host_registry: HostRegistry | None = None
    admit_schedule: Callable | None = None  # asynccontextmanager -> sealed EngineRequest
    publish_notice: Callable | None = None  # (message, text) -> durable publication
    dispatch_tool: Callable | None = None  # (message, tool_name, tool_input)
    publish_report: Callable | None = None  # (message, format, output, tool_name)
    admit_notice: Callable | None = None  # distinct delivery-only identity after failure


class ScheduledEventHandlers:
    def __init__(self, deps: ScheduledEventsDeps) -> None:
        self._get_config = deps.get_config
        self._tool_executor = deps.tool_executor
        self._host_registry = deps.host_registry
        self._audit = deps.audit
        self._llm_gateway = deps.llm_gateway
        self._tool_loop = deps.tool_loop
        self._agent_task_tools = deps.agent_task_tools
        self._scheduled_reports = deps.scheduled_reports
        self._admit_schedule = deps.admit_schedule
        self._publish_notice = deps.publish_notice
        self._dispatch_tool = deps.dispatch_tool
        self._publish_report = deps.publish_report
        self._admit_notice = deps.admit_notice

    async def _on_scheduled_digest(self, schedule: dict) -> None:
        """Run the daily infrastructure digest and post results."""
        _require_phase2()
        channel_id = schedule.get("conversation_id")
        if not channel_id:
            raise RuntimeError(f"Digest {schedule['id']} has no conversation_id")
        channel = channel_id

        log.info("Running daily digest for channel %s", channel_id)
        try:
            raw, failed, total = await self._format_digest_raw(schedule, channel)
        except Exception as e:
            log.error("Digest data collection failed: %s", e)
            try:
                await _publish_notice(channel,
                    scrub_response_secrets(
                        f"**Daily Infrastructure Digest**\n\nFailed to collect data: {e}"
                    )
                )
            except Exception as send_error:
                raise RuntimeError(
                    f"Digest data collection failed ({e}); failure notice delivery failed: "
                    f"{send_error}"
                ) from send_error
            raise RuntimeError(f"Digest data collection failed: {e}") from e

        if total and len(failed) == total:
            await _publish_notice(channel,
                scrub_response_secrets(
                    "**Daily Infrastructure Digest**\n\n"
                    f"Collection failed for every check ({total} of {total}).\n\n{raw[:1500]}"
                )
            )
            raise RuntimeError(f"Digest collected no data: all {total} checks failed")

        # Summarize the digest — prefer Codex (free), fall back to raw truncation
        digest_messages = [
            {
                "role": "user",
                "content": f"Summarize this infrastructure status report concisely. Highlight any issues, warnings, or anomalies. If everything looks healthy, say so briefly.\n\n{raw}",  # noqa: E501
            }
        ]
        digest_system = "You are a concise infrastructure report summarizer. Output a short summary with key findings."  # noqa: E501
        try:
            if self._llm_gateway.active_client:
                summary = await self._llm_gateway.active_client.chat(
                    messages=digest_messages,
                    system=digest_system,
                    max_tokens=VisibleTokens(500),
                )
            else:
                log.warning("No Codex client for digest summary, using raw")
                summary = raw[:3000]
        except Exception as e:
            log.warning("Digest summary failed, using raw: %s", e)
            summary = raw[:3000]

        if failed:
            labels = ", ".join(failed[:10])
            if len(failed) > 10:
                labels += ", …"
            summary += f"\n\nCollection failed for {len(failed)} of {total} checks: {labels}"

        notice = scrub_response_secrets(f"**Daily Infrastructure Digest**\n\n{summary}")
        await _publish_notice(channel, notice)

        # Audit log the digest
        try:
            await self._audit.log_execution(
                user_id="system",
                user_name="scheduler",
                channel_id=channel_id,
                tool_name="digest",
                tool_input={"schedule_id": schedule.get("id")},
                approved=True,
                result_summary=summary,
                execution_time_ms=0,
            )
        except Exception:
            # Publication already succeeded. Raising here would make the
            # scheduler retry and deliver the same digest a second time.
            log.exception("Failed to audit delivered scheduled digest")

    async def _format_digest_raw(
        self, schedule: dict, channel: str
    ) -> tuple[str, list[str], int]:
        """Collect raw infrastructure data for the digest."""
        sections = []
        failed = []
        req_id = schedule.get("requester_id") or None
        req_name = schedule.get("requester") or schedule.get("created_by") or "scheduler"

        # Disk + memory checks on all hosts via run_command
        aliases = (
            self._host_registry.active_aliases()
            if self._host_registry is not None
            else self._get_config().tools.hosts
        )
        for host_alias in aliases:
            probes = _digest_probes(self._declared_os(host_alias, aliases))
            for kind, command in zip(("Disk", "Memory"), probes, strict=True):
                label = f"{kind} ({host_alias})"
                # Desktop binds dispatch to the admitted task itself. Children
                # created by gather inherit its context but not its authority.
                try:
                    result = await self._execute_scheduled_tool(
                        "run_command", {"host": host_alias, "command": command},
                        channel, req_id, req_name,
                    )
                except Exception as exc:
                    result = exc
                if isinstance(result, Exception) or (
                    isinstance(result, ToolResult) and not result.ok
                ):
                    failed.append(label)
                    sections.append(f"### {label}\nCollection failed: {str(result)[:300]}")
                else:
                    sections.append(f"### {label}\n{str(result)[:800]}")

        if not sections:
            raise RuntimeError("No configured hosts available for digest checks")
        return "\n\n".join(sections), failed, len(sections)

    def _declared_os(self, alias: str, legacy_hosts) -> object:
        """The target's declared OS: the registry when there is one, otherwise
        the legacy hosts config. None when it cannot be read."""
        if self._host_registry is not None:
            get = getattr(self._host_registry, "get", None)
            target = get(alias) if callable(get) else None
        else:
            target = legacy_hosts.get(alias) if isinstance(legacy_hosts, dict) else None
        host_os = getattr(target, "os", None)
        if host_os == "windows" and not runs_windows(target):
            # runs_windows deliberately means Windows *over SSH*. Desktop
            # itself can also be running on Windows, with local PowerShell.
            from ..desktop.platform import current_platform

            return "windows" if current_platform().name == "windows" else None
        return host_os

    async def _execute_scheduled_tool(
        self,
        tool_name: str,
        tool_input: dict,
        channel: str,
        requester_id: str | None,
        requester_name: str = "scheduler",
    ) -> ToolResult:
        """Unified dispatch for scheduled task tool execution.

        Routes through the same client-level dispatch as live messages and
        autonomous loops, so scheduled tasks have full tool parity.
        """
        # Pre-check scope so we can return a structured failure — the dispatch
        # also checks, but returns a plain denial string we'd have to guess at.
        _require_phase2()
        execution_id = requester_id or "scheduler"
        from .scheduled_context import scheduled_dispatch

        scheduled_token = scheduled_dispatch.set(tool_name == "spawn_agent")
        try:
            denial = self._tool_executor.check_permission(tool_name, execution_id)
            if not tool_scope_allows(tool_name):
                denial = "Permission denied: restricted tool authority."
            if isinstance(denial, str) and denial:
                return ToolResult(
                    output=denial, ok=False, error="permission_denied", tool_name=tool_name
                )
            result = await self._dispatch_scheduled_tool(
                tool_name,
                tool_input,
                channel,
                execution_id,
            )
            if isinstance(result, ToolResult) and result.audit_metadata:
                try:
                    await self._audit.log_event(
                        event_type="scheduled_tool",
                        action=tool_name,
                        actor=requester_id or "scheduler",
                        channel_id=channel,
                        metadata=dict(result.audit_metadata),
                    )
                except Exception:
                    log.warning("Failed to audit scheduled MCP tool %s", tool_name)
        except NonRetryableScheduleError:
            raise
        except Exception as e:
            return ToolResult(
                output=f"Error executing {tool_name}: {e}",
                ok=False,
                error="execution_error",
                tool_name=tool_name,
            )
        finally:
            scheduled_dispatch.reset(scheduled_token)

        if isinstance(result, ToolResult):
            from dataclasses import replace

            from ..audio.delivery import text_only

            delivered = result.output
            result = text_only(result)
            if result.image_blocks:
                # Typed media keeps its status and metadata; the text-only post
                # says its images were left out.
                from ..tools.media_result import omission_note

                note = omission_note(len(result.image_blocks))
                result = replace(result, output=f"{result.output}\n{note}")
            if isinstance(delivered, DeliveredOutput) and result.output is not delivered:
                # An omission note changes only the preview, not the retained body.
                annotated = DeliveredOutput(
                    result.output, evidence_digest=delivered.evidence_digest,
                )
                annotated.retained_text_id = delivered.retained_text_id
                annotated.truncated = delivered.truncated
                result = replace(result, output=annotated)
            return result
        from ..tools.media_result import media_safe_text

        # A scheduled post is text only: an image result reads as an omission
        # note, never as its base64 pixels.
        output = result if isinstance(result, DeliveredOutput) else media_safe_text(result)
        failed = _is_error_output(output)
        return ToolResult(
            output=output, ok=not failed,
            error="tool_reported_failure" if failed else None, tool_name=tool_name,
        )

    async def _dispatch_scheduled_tool(
        self, tool_name: str, tool_input: dict, conversation_id: str, execution_id: str
    ) -> ToolResult:
        """No dispatch via synthetic messages; Phase 2 supplies a real context."""
        _require_phase2()
        active = _scheduled_execution.get()
        if active is None or active[0] is not self or self._dispatch_tool is None:
            raise NonRetryableScheduleError("Admitted scheduled tool dispatch unavailable")
        message = active[1]
        if message.conversation_id != conversation_id or message.owner_id != execution_id:
            raise NonRetryableScheduleError("Foreign scheduled tool binding")
        return await self._dispatch_tool(message, tool_name, tool_input)

    def _scheduled_output_text(
        self, result: str | ToolResult, conversation_id: str, requester_id: str | None,
    ) -> str | None:
        """Read in the same requester/conversation scope as scheduled dispatch."""
        return complete_output_text(
            self._tool_executor, result, user_id=requester_id or "scheduler",
            channel_id=conversation_id,
        )

    async def _run_scheduled_workflow(
        self,
        channel: str,
        schedule: dict,
    ) -> bool:
        """Execute a multi-step workflow from a scheduled task.

        Returns True if all steps succeeded, False if any step failed.
        """
        steps = schedule.get("steps", [])
        sources = loop_sources.get() or self._schedule_sources(schedule)
        desc = schedule.get("description", "Workflow")
        results: list[str] = []
        condition_source: str | ToolResult = ""
        workflow_ok = True
        not_replayed = ""
        nested_validated = bool(schedule.get("_nested_payload_validated"))
        catalog = self._tool_loop._tool_catalog.merged_definitions() if nested_validated else []
        # Scheduled work runs under the identity of whoever created the schedule, so
        # tool/host scope applies; missing identity is not owner authorization.
        req_id = schedule.get("requester_id") or None

        def _summary() -> str:
            return f"**Workflow: {desc}**\n" + "\n".join(results)

        for i, step in enumerate(steps):
            tool_name = step["tool_name"]
            tool_input = step.get("tool_input", {})
            if nested_validated:
                try:
                    validate_nested_payload(
                        "delegate_task",
                        {"steps": [{**step, "tool_input": tool_input}]},
                        catalog,
                        allow_placeholders=False,
                    )
                except ValueError as exc:
                    results.append(
                        f"**Step {i + 1}** (`{step.get('description', tool_name)}`): "
                        f"invalid payload: {exc}"
                    )
                    workflow_ok = False
                    break
                denial = self._tool_executor.check_permission(tool_name, req_id)
                if isinstance(denial, str) and denial:
                    results.append(f"**Step {i + 1}**: {denial}")
                    workflow_ok = False
                    break
                if tool_name == "invoke_skill":
                    target = tool_input.get("name")
                    if not isinstance(target, str) or not target:
                        results.append(f"**Step {i + 1}**: invoke_skill requires a skill name")
                        workflow_ok = False
                        break
                    denial = self._tool_executor.check_permission(target, req_id)
                    if isinstance(denial, str) and denial:
                        results.append(f"**Step {i + 1}**: {denial}")
                        workflow_ok = False
                        break
            condition = step.get("condition")
            step_desc = str(step.get("description") or tool_name)

            # Evaluate condition against previous step's output
            if condition:
                previous = self._scheduled_output_text(condition_source, channel, req_id)
                if previous is None:
                    results.append(
                        f"**Step {i + 1}**: FAILED to evaluate condition: "
                        "previous step's full output unavailable."
                    )
                    if step.get("on_failure", "abort") == "abort":
                        workflow_ok = False
                        results.append("Workflow aborted due to step failure.")
                        break
                    continue
                if not _check_condition(condition, previous):
                    reason = "met" if condition.startswith("!") else "not met"
                    results.append(
                        f"**Step {i + 1}** (`{step_desc}`): skipped (condition `{condition}` "
                        f"{reason})"
                    )
                    continue

            try:
                req_name = schedule.get("requester") or schedule.get("created_by") or "scheduler"
                run = order_evidence.get()
                orders_directly = tool_name == "generate_audio" or (
                    tool_name == "audio_library" and tool_input.get("action") == "save_voice"
                )
                if run and run.mark_retry and not orders_directly:
                    # A prior refusal may have disarmed this retry. Restore its
                    # guard before another step can act, even with on_failure=continue.
                    run.other_step_started = True
                    if run.refused:
                        await run.mark_retry(run)
                with bind_sources(sources):
                    result = await self._execute_scheduled_tool(
                        tool_name, tool_input, channel, req_id, req_name,
                    )

                # Auto-collect agent results for spawn_agent steps in scheduled workflows.
                # Extract agent_id from spawn confirmation and wait for completion so the
                # workflow reports what the agent did, not just that it was spawned.
                render_markdown = False
                agent_condition_text = None
                if tool_name == "spawn_agent" and isinstance(result, ToolResult) and result.ok:
                    result_str = str(result)
                    id_match = re.search(r"\(ID:\s*`([^`]+)`\)", result_str)
                    if id_match:
                        agent_id = id_match.group(1)
                        # No explicit step timeout → the collector resolves the
                        # agent's snapshotted lifetime + 60s; an explicit value
                        # is honored as-is (the lifetime deadline guarantees
                        # the underlying wait terminates either way).
                        step_timeout = step.get("timeout")
                        agent_text, agent_data = await self._agent_task_tools._collect_agent_result(
                            agent_id,
                            timeout=float(step_timeout) if step_timeout is not None else None,
                        )
                        agent_ok = agent_data["status"] == "completed"
                        agent_condition_text = agent_data.get("condition_text")
                        result = ToolResult(output=agent_text, ok=agent_ok, tool_name="spawn_agent")
                        if agent_ok and agent_data["empty_result"]:
                            result = ToolResult(
                                output=agent_text + "\n\n⚠️ Agent completed but produced no output.",  # noqa: E501
                                ok=True,
                                tool_name="spawn_agent",
                            )
                        render_markdown = True

                condition_source = (
                    agent_condition_text if agent_condition_text is not None else result
                )
                output = _notice_output(result, preview=1600)

                if isinstance(result, ToolResult) and (
                    mcp_uncertain_outcome(result) or result.uncertain_outcome
                ):
                    kind = "MCP step" if mcp_uncertain_outcome(result) else "step"
                    try:
                        # Best effort, all of it: building or posting the report can
                        # never make this run replayable.
                        results.append(
                            f"**Step {i + 1}** (`{step_desc}`): OUTCOME UNKNOWN\n```\n"
                            f"{output}\n```"
                        )
                        results.append(
                            f"**Step {i + 1}** (`{step_desc[:200]}`): OUTCOME UNKNOWN. "
                            "Workflow stopped: this step may have taken effect, so it is not "
                            "replayed. Check its result before running the workflow again."
                        )
                        await _publish_notice(channel, scrub_response_secrets(_summary()))
                    except Exception:
                        log.warning("Failed to post the unknown-outcome workflow report")
                    if (tool_name in {"generate_audio", "audio_library"}
                            and run and run.orders and not mcp_uncertain_outcome(result)):
                        raise UncertainOrderError(
                            f"Scheduled {tool_name} order has an unknown outcome; check the "
                            "order before repeating it. Future scheduled runs are unchanged."
                        )
                    raise NonRetryableScheduleError(
                        f"Scheduled {kind} {tool_name} has an unknown outcome; "
                        "manual resolution is required"
                    )

                if isinstance(result, ToolResult) and not result.ok:
                    results.append(
                        f"**Step {i + 1}** (`{step_desc}`): FAILED\n```\n{output}\n```"
                    )
                    on_failure = step.get("on_failure", "abort")
                    if on_failure == "abort":
                        workflow_ok = False
                        if tool_name in FAILURES_NOT_REPLAYED:
                            not_replayed = tool_name
                        results.append("Workflow aborted due to step failure.")
                        break
                elif render_markdown:
                    results.append(f"**Step {i + 1}** (`{step_desc}`): OK\n\n{output}")
                else:
                    results.append(
                        f"**Step {i + 1}** (`{step_desc}`): OK\n```\n{output}\n```"
                    )
            except NonRetryableScheduleError:
                raise
            except Exception as e:
                results.append(f"**Step {i + 1}** (`{step_desc}`): FAILED — {e}")
                on_failure = step.get("on_failure", "abort")
                if on_failure == "abort":
                    workflow_ok = False
                    results.append("Workflow aborted due to step failure.")
                    break

        text = _summary()
        try:
            await _publish_notice(channel, scrub_response_secrets(text))
        except NonRetryableScheduleError:
            raise
        except Exception as e:
            if not_replayed:
                raise FailureNotReplayedError(
                    f"Scheduled workflow step {not_replayed} failed and is not replayed; "
                    f"posting the results also failed: {e}"
                ) from e
            raise RuntimeError(f"Failed to post workflow results: {e}") from e

        if not_replayed:
            raise FailureNotReplayedError(
                f"Scheduled workflow step {not_replayed} failed; it is not replayed "
                "automatically and runs again at the schedule's next time"
            )
        return workflow_ok

    async def _on_schedule_failure(self, schedule: dict, consecutive: int) -> None:
        if self._admit_notice is None or self._publish_notice is None:
            return
        async with self._admit_notice(schedule, consecutive) as message:
            token = _scheduled_execution.set((self, message))
            try:
                await self._on_schedule_failure_inner({**schedule,
                    "conversation_id": message.conversation_id}, consecutive)
            finally:
                _scheduled_execution.reset(token)

    async def _on_schedule_failure_inner(self, schedule: dict, consecutive: int) -> None:
        """Alert callback fired when a schedule crosses the consecutive-failure
        threshold. Previously never wired, so the alerting path was dead."""
        channel_id = schedule.get("conversation_id")
        last_error = schedule.get("last_error", "unknown error")
        text = (
            f"⚠️ **Scheduled task failing:** {schedule.get('description', schedule.get('id', '?'))}\n"  # noqa: E501
            f"{consecutive} consecutive failures. Last error:\n"
            f"```\n{str(last_error)[:1000]}\n```"
        )
        try:
            if channel_id:
                await _publish_notice(channel_id, scrub_response_secrets(text))
            else:
                log.warning(
                    "Schedule %s failed %d times but conversation %s is unavailable for alert",
                    schedule.get("id"),
                    consecutive,
                    channel_id,
                )
        except Exception as e:
            log.warning("Failed to send schedule failure alert for %s: %s", schedule.get("id"), e)

    def _schedule_sources(self, schedule: dict) -> ToolSources:
        names: list[str] = []
        calls = [schedule, *(schedule.get("steps") or ())]
        for call in (c for c in calls if isinstance(c, dict)):
            name = call.get("tool_name") or ""
            names.append(name)
            payload = call.get("tool_input")
            if name == "delegate_task" and isinstance(payload, dict):
                names.extend(step.get("tool_name") or "" for step in payload.get("steps") or ()
                             if isinstance(step, dict))
        return ToolSources.capture(self._tool_loop, names, "this run started")

    async def _on_scheduled_task(self, schedule: dict) -> None:
        # Capture before admission can yield, never when saving the schedule.
        with bind_sources(self._schedule_sources(schedule)):
            await self._admit_scheduled_task(schedule)

    async def _admit_scheduled_task(self, schedule: dict) -> None:
        if self._admit_schedule is None or self._publish_notice is None:
            _require_phase2()
        # Admission hook verifies Scheduler.assert_run_binding and constructs
        # a sealed request in the existing RequestService, never a proxy.
        async with self._admit_schedule(schedule) as message:
            token = _scheduled_execution.set((self, message))
            try:
                await self._on_scheduled_task_inner({**schedule,
                    "conversation_id": message.conversation_id})
            finally:
                _scheduled_execution.reset(token)

    async def _on_scheduled_task_inner(self, schedule: dict) -> None:
        """Callback fired by the scheduler when a task is due."""
        # Fence before audit, lookup, validation or producer effects. No retry
        # can turn unavailable delivery into duplicate command execution.
        _require_phase2()
        try:
            await self._audit.log_event(
                event_type="schedule_execution",
                action=schedule.get("action", "unknown"),
                actor="scheduler",
                detail=f"Schedule {schedule.get('id', '?')}: {schedule.get('description', '')[:100]}",  # noqa: E501
                channel_id=schedule.get("conversation_id", ""),
                metadata={"schedule_id": schedule.get("id"), "action": schedule.get("action")},
            )
        except Exception:
            pass
        channel_id = schedule.get("conversation_id")
        if not channel_id:
            raise RuntimeError(f"Scheduled task {schedule['id']} has no conversation_id")
        channel = channel_id

        if schedule["action"] == "digest":
            await self._on_scheduled_digest(schedule)
            return

        if schedule["action"] == "reminder":
            msg = schedule.get("message", schedule["description"])
            missed = schedule.get("missed_run")
            if missed and missed.get("policy") == "coalesced":
                msg = (f"{msg}\nDue: {missed['due_at']}; late by {missed['lateness_seconds']}s. "
                       f"Omitted slots: {missed['omitted_count']}"
                       + (" or more" if missed.get("count_truncated") else ""))
            try:
                await _publish_notice(
                    channel, scrub_response_secrets(f"**Scheduled reminder:** {msg}")
                )
            except NonRetryableScheduleError:
                raise
            except Exception as e:
                raise RuntimeError(f"Failed to send scheduled reminder: {e}") from e

        elif schedule["action"] == "check":
            tool_name = schedule.get("tool_name")
            tool_input = schedule.get("tool_input", {})
            req_id = schedule.get("requester_id") or None
            req_name = schedule.get("requester") or schedule.get("created_by") or "scheduler"
            if schedule.get("_nested_payload_validated"):
                # The selected tool may have changed since the request was
                # admitted. Recheck the persisted canonical input at fire time.
                try:
                    validate_nested_payload(
                        "schedule_task",
                        {"action": "check", "tool_name": tool_name, "tool_input": tool_input},
                        self._tool_loop._tool_catalog.merged_definitions(),
                        allow_placeholders=False,
                    )
                except ValueError as exc:
                    raise ValueError(f"Invalid scheduled check payload: {exc}") from exc
            try:
                result = await self._execute_scheduled_tool(
                    tool_name,  # type: ignore[arg-type]  # creation-time validation guarantees tool_name
                    tool_input,
                    channel,
                    req_id,
                    req_name,
                )
                if isinstance(result, ToolResult) and (
                    mcp_uncertain_outcome(result) or result.uncertain_outcome
                ):
                    text = (f"**Scheduled check outcome unknown:** {schedule['description']}\n"
                            f"```\n{_notice_output(result, preview=1800)}\n```")
                    try:
                        await _publish_notice(channel, scrub_response_secrets(text))
                    except Exception:
                        pass
                    raise NonRetryableScheduleError(
                        "Scheduled check has an unknown outcome; manual resolution is required"
                    )
                if isinstance(result, ToolResult) and not result.ok:
                    text = (f"**Scheduled check failed:** {schedule['description']}\n"
                            f"```\n{_notice_output(result, preview=1800)}\n```")
                    try:
                        await _publish_notice(channel, scrub_response_secrets(text))
                    except Exception:
                        pass
                    raise RuntimeError(f"Scheduled check failed: {str(result)[:200]}")
                else:
                    report_format = schedule.get("report_format")
                    if report_format:
                        active = _scheduled_execution.get()
                        if self._publish_report is None or active is None:
                            raise NonRetryableScheduleError("Stored report publication unavailable")
                        try:
                            # The delivery envelope is not the producer's JSON. The
                            # pagination service parses the complete output first and
                            # scrubs only validated strings that can reach presentation.
                            raw = self._scheduled_output_text(result, channel, req_id)
                            if raw is None:
                                raise ValueError("Scheduled report full output unavailable.")
                            await self._publish_report(active[1], report_format, raw, tool_name)
                        except (NotImplementedError, NonRetryableScheduleError) as e:
                            raise NonRetryableScheduleError(
                                "Scheduled report publication unavailable; "
                                "preserve producer output and recover delivery "
                                "without rerunning the check"
                            ) from e
                        except Exception as e:
                            text = (
                                f"**Scheduled report failed:** {schedule['description']}\n"
                                f"Error: {e}"
                            )
                            try:
                                await _publish_notice(channel, scrub_response_secrets(text))
                            except Exception:
                                pass
                            raise NonRetryableScheduleError(
                                f"Failed to render scheduled report {report_format}: {e}"
                            ) from e
                    else:
                        text = (
                            f"**Scheduled: {schedule['description']}**\n```\n"
                            f"{_notice_output(result, preview=1800)}\n```"
                        )
                        await _publish_notice(channel, scrub_response_secrets(text))
            except NonRetryableScheduleError:
                raise
            except RuntimeError:
                raise
            except Exception as e:
                log.error("Scheduled task error: %s", e, exc_info=True)
                try:
                    await _publish_notice(channel,
                        scrub_response_secrets(
                            f"**Scheduled task failed:** {schedule['description']}\nError: {e}"
                        )
                    )
                except Exception:
                    pass
                raise

        elif schedule["action"] == "workflow":
            ok = await self._run_scheduled_workflow(channel, schedule)
            if not ok:
                raise RuntimeError(
                    f"Scheduled workflow failed: {schedule.get('description', '')[:200]}"
                )

        else:
            raise RuntimeError(
                f"Unknown scheduled action type: {schedule['action']} "
                f"(schedule {schedule.get('id')})"
            )
