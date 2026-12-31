#!/usr/bin/env python3
"""Offline Phase 2 suite accounting. No engine or inherited test is imported.

This checks immutable membership, bytes, classifications and executable whole-
suite associations. It is not runtime passing evidence or feature qualification.
"""

from __future__ import annotations

import argparse
import ast
import hashlib
import io
import json
import subprocess
import tarfile
from collections import Counter
from pathlib import Path, PurePosixPath

ROOT = Path(__file__).resolve().parents[2]
BASELINE = "cd7530906e9cfa10a0fa900247d7ce2a8bb33e25"
SOURCE_MAIN = "7d919f0c32402e28179e019dee948be8ed3f5407"
ARCHIVE_SHA256 = "845d783bd4ee46cd44e63d56532512fd9cef10d08b1432e45047d155c6b348d0"
POPULATION_SHA256 = "a4bcf41b3ee1660c991df903cccbda1583497c2ec01cea6bb2be6425ba43888f"
HISTORICAL_PLAN_SHA256 = "75a862f004d6780baa11fd85c509b0ef5ddfa7a5c9ad3d9f734df4c1abe2ff9f"
HISTORICAL_QUALIFICATION_SHA256 = "0e45810c0574b26a79d23842a65fe02f0d1ec0ca6d8c9691ece0680536baff02"
MERGED_MAIN = "566b7954911154ed36d9e5e751c2db9029e262e2"
MERGED_QUALIFICATION_SHA256 = "89094765dc426da5fa6844efb8d54273d94d1b79dd54e62e0207d315bfc79956"
RETIREMENT_REVIEWER = "Claude, review of #26"
RETIRABLE_SUITES = {
    "tests/test_client.py", "tests/test_command_reconciliation.py",
    "tests/test_gateway_transition_regressions.py", "tests/test_rate_limiter.py",
    "tests/test_websocket_production_stack.py",
}
RETIREMENT_REASONS = {
    "tests/test_client.py": (
        "Retired: Odin's Discord client (class name, intents, prefix, reaction extension). "
        "Report paging is step 6's reports.py, with its own tests."),
    "tests/test_command_reconciliation.py": "Retired: Discord slash-command publication.",
    "tests/test_gateway_transition_regressions.py": (
        "Retired: Discord gateway ready/resume/disconnect races."),
    "tests/test_rate_limiter.py": (
        "Retired: it covers only Odin's /api/ routes (src/health/server.py:721-753), "
        "and the desktop has no management listener. Odin's incoming webhooks (/webhook/*) "
        "aren't rate-limited, so step 7's listener inherits nothing here."),
    "tests/test_websocket_production_stack.py": (
        "Retired: the WebSocket stack. The IPC transport has no URL to carry a credential, "
        "and step 1's tests prove its handshake authenticates before any method runs."),
}
WORK_ORDER = "docs/work/phase-2-desktop-engine.md"
REVIEW34_REVIEWER = "Claude, review of #34"
ROUND3_REVIEWER = "Claude, review of #34, round 3"
ROUND3_CASES = {
    "tests/test_health_endpoints.py": {
        "source_sha256": "51168456a9e6c2f36adc5d4d2a9eb46acedbba3611f8f88e066c511c86adcbda",
        "reviewer": ROUND3_REVIEWER,
        "reasons": {
            "TestContextWindowsAdminPolicy.test_context_surface_is_centrally_admin_only":
                "multi-user tiers removed",
            "TestContextWindowsAdminPolicy.test_get_and_post_reject_user_and_guest_but_allow_admin":
                "multi-user tiers removed",
            "TestBuiltinToolsAdminPolicy.test_builtin_tools_surface_is_centrally_admin_only":
                "multi-user tiers removed",
            "TestBuiltinToolsAdminPolicy.test_both_routes_reject_user_and_guest_but_allow_admin":
                "multi-user tiers removed",
        },
        "default_reason": "HTTP health endpoints removed with the listener",
    },
    "tests/test_campaign_startup_health.py": {
        "source_sha256": "41666712c09447ad5b362804478f7550a98329dda605db5c61c86b30e298f4ac",
        "reviewer": ROUND3_REVIEWER,
        "reasons": {
            "test_production_health_wiring_keeps_http_bootstrap_ready":
                "Discord and the HTTP listener removed",
        },
        "default_reason": None,
    },
}
# This is a separate authority, not an extension of #26's five dispositions.
# Exact path/reason pairs are the admission policy; no caller-supplied reason
# or reviewer string can retire another inherited surface.
REVIEW34_RETIREMENT_GROUPS = {
    ("Retired: multi-user API tokens, tiers and ACLs, and bearer and web sessions; "
     "these surfaces were removed by design from Desktop."): (
        "test_auth_config_integration_review", "test_auth_entry_preservation",
        "test_auth_snapshot_compatibility", "test_auth_snapshot_routes",
        "test_campaign_a_coverage_boundaries", "test_campaign_authorization_persistence",
        "test_campaign_private_persistence", "test_campaign_startup_auth",
        "test_pr356_static_recovery_identity", "test_pr356_storage_compatibility",
        "test_pr356_tokenless_upgrade", "test_startup_auth_middleware_review",
        "test_web_api_security_helpers_coverage", "test_web_api_security_routes",
        "test_web_campaign_policy_races", "test_web_campaign_truth",
        "test_web_persisted_sessions", "test_web_api_codex_admin",
    ),
    ("Retired: the HTTP management listener and its bind or consent policy; "
     "Desktop has no management listener."): (
        "test_bootstrap_bind_policy", "test_bootstrap_runtime_bind",
        "test_health_shutdown", "test_listener_consent",
    ),
    ("Retired: Discord configuration, setup and diagnostics; "
     "these surfaces were removed by design from Desktop."): (
        "test_config", "test_config_campaign_v410", "test_onboarding_campaign",
        "test_onboarding_partial_publication", "test_setup_helpers",
        "test_startup_diagnostics", "test_startup_onboarding_context",
    ),
    "Retired: credential files with .bak copies; Desktop replaces these files with the keyring.": (
        "test_listener_credential_provenance", "test_independent_credential_review",
    ),
    "Retired: the WebSocket; Desktop uses its authenticated IPC transport instead.": (
        "test_web_websocket", "test_websocket_bootstrap_auth", "test_websocket_handler",
    ),
    "Retired: per-user host preferences, removed by D17.": (
        "test_host_access_removal_audit_v412",
    ),
    ("Retired: Desktop never imports an old Odin config, "
     "so there is no legacy timeout to migrate."): (
        "test_compatible_timeout_migration",
    ),
}
REVIEW34_RETIREMENT_REASONS = {
    f"tests/{stem}.py": reason
    for reason, stems in REVIEW34_RETIREMENT_GROUPS.items() for stem in stems
}
REVIEW34_RETIRABLE_SUITES = frozenset(REVIEW34_RETIREMENT_REASONS)
if len(REVIEW34_RETIRABLE_SUITES) != 36 or REVIEW34_RETIRABLE_SUITES & RETIRABLE_SUITES:
    raise RuntimeError("review #34 must admit exactly 36 new, disjoint retirements")
PR35_REVIEWER = "Claude, review of #35"
PR35_ROUND2_REVIEWER = "Claude, review of #35, round 2"
PR35_ROUND2_CASE_REASONS = {
    "tests/characterization/test_executor_dispatch_parity.py": {
        "TestMiddlewarePins.test_contextvar_isolation_concurrent":
        "multi-user caller identities removed; one canonical owner",
        "TestPatchSeam.test_memory_manage_receives_user_id_kwarg":
        "multi-user caller identities removed; one canonical owner",
    },
    "tests/test_campaign_cli_coverage.py": {
        "test_piped_prompt_and_environment_build_real_authenticated_request":
        "HTTP API client replaced by the authenticated local IPC client",
        "test_transport_failure_is_nonzero_even_in_json_mode":
        "HTTP API client replaced by the authenticated local IPC client",
    },
    "tests/test_chat_steering_parity.py": {
        "test_unsteered_native_batch_protocol_permissions_and_resume_parity":
        "Tier-denial prose removed: both fresh and run-resumed-rebind goldens "
        "require Permission denied: blocked for the canonical owner; desktop "
        "has no per-tool tier ACL. Retire this case, not individual assertions.",
    },
}
# Deliberately separate from #26: neither review grants blanket retirement.
PR35_RETIREMENTS = {
    "tests/characterization/test_delivery.py": (
        3, "Discord chunked reply, file transport and retry delivery"),
    "tests/characterization/test_intake_gating.py": (
        3, "Discord guild/channel intake, allowlists and multi-bot origin gating"),
    "tests/characterization/test_pipeline_persistence.py": (
        4, "Discord pipeline routing, thread inheritance and reply/file handoff"),
    "tests/test_campaign_attachment_intake_coverage.py": (3, "Discord attachment intake"),
    "tests/test_campaign_discord_attachments.py": (3, "Discord attachment intake and delivery"),
    "tests/test_campaign_discord_intake.py": (3, "Discord message intake"),
    "tests/test_campaign_discord_resume.py": (4, "Discord resume intake"),
    "tests/test_channel_privacy_campaign.py": (3, "Discord channel privacy and allowlists"),
    "tests/test_channel_logger.py": (2, "Discord guild/DM channel logging"),
    "tests/test_chat_session.py": (3, "HTTP chat session and web/API identities"),
    "tests/test_chat_steering_admission.py": (4, "Discord steering admission"),
    "tests/test_chat_steering_notifications.py": (4, "Discord steering notifications"),
    "tests/test_delivery_file_retries.py": (3, "Discord file delivery retries"),
    "tests/test_delivery_status.py": (3, "Discord delivery and typing status"),
    "tests/test_execute_api.py": (3, "HTTP execute API routes and identities"),
    "tests/test_intake_pipeline.py": (3, "Discord message intake pipeline"),
    "tests/test_native_channel_ops.py": (3, "Discord channel operations"),
    "tests/test_sessions_review_regressions.py": (
        3, "Discord/web session identities and allowlists"),
    "tests/test_stop_command.py": (4, "Discord slash-command stop intake"),
    "tests/test_typing_resilience.py": (3, "Discord typing and presence"),
    "tests/test_web_chat.py": (3, "HTTP web chat routes and sessions"),
}
PR35_RETIREMENT_REASONS = {
    path: f"Retired: {surface}; removed by Desktop design (group A, review of #35)."
    for path, (_, surface) in PR35_RETIREMENTS.items()
}
PR35_CASE_REASONS = {
    "tests/test_resume_admission.py": {
        "TestExplicitResume.test_fetch_permission_failure_is_truthful_and_keeps_turn_resumable":
        "Removed Discord fetch-permission denial surface: injects Discord Forbidden 50013 "
        "and asserts Discord denial prose. Desktop transcript lookup has no Discord permission "
        "layer; retained fetch-outage cases preserve the checkpoint and calibration lease.",
        "TestExplicitResume.test_wrong_author_gets_notice":
        "Removed Discord multi-author resume intake and wrong-author notice. Desktop has one "
        "authenticated canonical profile owner; authentication and original-author provenance "
        "rejection remain supported and tested.",
        "TestMentionAnchoredResumeTrigger.test_foreign_mention_is_not_stripped":
        "Removed Discord foreign-mention stripping at resume intake; desktop bare resume "
        "and non-trigger pass-through remain supported and tested.",
        "TestMentionAnchoredResumeTrigger.test_leading_mention_resume_triggers":
        "Removed Discord leading bot-mention resume intake; desktop bare resume remains "
        "supported and tested.",
        "TestMentionAnchoredResumeTrigger.test_mention_plus_sentence_is_not_a_command":
        "Removed Discord mention-plus-sentence command intake; desktop bare resume and "
        "non-trigger pass-through remain supported and tested.",
        "TestMentionAnchoredResumeTrigger.test_mention_recognized_trigger_still_fails_closed":
        "Removed Discord mention-recognized resume intake; desktop bare resume rejection "
        "and fail-closed checkpoint admission remain supported and tested.",
        "TestMentionAnchoredResumeTrigger.test_nickname_mention_form_triggers":
        "Removed Discord nickname bot-mention resume intake; desktop bare resume remains "
        "supported and tested.",
        "TestMentionAnchoredResumeTrigger.test_trailing_mention_is_not_a_command":
        "Removed Discord trailing-mention command intake; desktop bare resume and "
        "non-trigger pass-through remain supported and tested.",
    },
    "tests/test_chat_steering_runtime.py": {
        "test_tool_batch_pairs_checkpoint_before_replan_no_stale_judgment_or_handoff":
        "Removed Discord admin/multi-requester steering: this case admits user 999999 as admin "
        "and asserts a distinct numeric Discord requester retains tool authority; desktop has "
        "exactly one authenticated canonical profile owner.",
    },
    "tests/test_session_search.py": {
        "TestSessionSearchAPI.test_search_with_user_filter":
        "Removed API identity surface: REST selects Bob from Alice/Bob messages; desktop one "
        "canonical installation owner, no multi-user participant/API identity metadata; "
        "fabricating seed identities as authority does not preserve meaning; copied engine "
        "user-provenance cases remain restored.",
    },
    "tests/characterization/test_executor_dispatch_parity.py": {
        "TestMiddlewarePins.test_rbac_denial_shape_and_metrics":
        "Guest-tier RBAC is removed by Desktop D17; Claude, review of #35 retires only this "
        "guest denial/metrics case.",
    },
    "tests/test_tool_loop_helpers.py": {
        case: (
            "Multi-bot origin handling (from_another_bot=True) is removed by Desktop; "
            "Claude, review of #35 retires only bot-origin cases.")
        for case in ("TestBuildRequestPreamble.test_bot_message_block",
                     "TestBuildRequestPreamble.test_no_history_bot_turn_keeps_bot_origin_note")
    },
}
PR35_CASE_SOURCE_SHA256 = {
    "tests/test_codex_replay_matrix.py":
        "eed93185f30efd619bafbfb1fd0f2d7bcac1eda96879b50214cfc1f8f5585256",
    "tests/test_campaign_cli_coverage.py":
        "fe47a4c99af2c48f8bf397a0634830b82c5afa50e74ab53eb0fb26864a434d0b",
    "tests/test_chat_steering_parity.py":
        "48cf45bcceed1be223a2cf8428af0a9eff3e57b695b1d147a3e6fe7a843233ec",
    "tests/test_resume_admission.py":
        "995d1fb1df090aeb4ed5f5983859ae712f56de87f7f86e6e58c72ae20a8a41ce",
    "tests/test_chat_steering_runtime.py":
        "b41818cc97a50a4794cac024b953f7199369b225e863e1c9b4c34b2e32cc3f2b",
    "tests/test_session_search.py":
        "38aa1cce39048336ef77697cade3d9d6f964e294fa8b9daed24a50600ab0c292",
    "tests/characterization/test_executor_dispatch_parity.py":
        "652656e3e628455a90975498315f7fe4fcc329cac940e0e5ff34ac60bea43a29",
    "tests/test_tool_loop_helpers.py":
        "a852e1e285166c02beaedc9c5c4ae113c77ffd1aec08641bcc19870b19ea5782",
}
KINDS = ("excluded", "phase2", "retained_adaptation_gated", "retained_support",
         "safe_pass_now", "safety_manual_gated", "retired")
MAP_PATH = "maintenance/phase2-suite-map.json"
PLAN_PATH = "maintenance/test-plan.json"
QUALIFICATION_PATH = "maintenance/qualification-plan.json"
PART4_REVIEWER = "Claude, review of step 8 part 4"
PART4_PATH = "maintenance/phase2-step8-part4-lane8-dispositions.json"
# Replaced with the exact parent-audited artifact digest before qualification.
PART4_SHA256 = "641c1e827e1662e4cc09da2ac9364b834d33d7c6f137e6215777bf2894b80c20"
PART4_GROUPS = {
    "phase2-step6a-tools-restored-corpus": {
        "tests/test_desktop_step8_6a_tools_corpus.py",
    },
    "phase2-step6a-computer-restored-corpus": {
        "tests/test_desktop_step8_6a_computer_corpus.py",
    },
    "phase2-step6a-hyprland-restored-corpus": {
        "tests/test_desktop_step8_6a_hyprland_corpus.py",
        "tests/test_desktop_step8_6a_hyprland_support.py",
    },
    "phase2-step6a-campaigns-restored-corpus": {
        "tests/test_tool_parity.py",
        "tests/test_desktop_tool_parity_adaptation.py",
        "tests/test_desktop_tool_parity_accounting.py",
        "tests/test_desktop_d17_parity_visibility.py",
        "tests/test_desktop_step8_6a_campaigns_corpus.py",
        "tests/test_desktop_step8_6a_characterization_corpus.py",
        "tests/test_desktop_step8_6a_characterization_provenance.py",
        "tests/test_desktop_step8_6a_characterization_wiring.py",
        "tests/test_desktop_step8_6a_empty_fields_corpus.py",
    },
}
RESTORATION_GROUPS = {
    1: "phase2-core-transport",
    2: "phase2-step2-restored-corpus",
    3: "phase2-step3-restored-corpus",
    4: "phase2-step4-restored-corpus",
    5: "phase2-step5-profile-management",
}

# Reviewed PR28 additions only. These are byte-pinned full original imports,
# not the generic frozen-adapter protocol used by Phase 2 restorations.
STEP6A_GROUP = "phase2-step6a-qualified-local-services"
STEP6A_FILES = frozenset({
    "tests/test_desktop_skills.py", "tests/test_desktop_mcp.py",
    "tests/test_desktop_browser_runtime.py", "tests/test_desktop_computer_binding.py",
    "tests/test_desktop_dependency_resolver.py", "tests/test_desktop_service_catalog.py",
    "tests/test_desktop_services_core.py", "tests/test_desktop_workspace_diagnostics.py",
})
STEP6A_REASON = (
    "Step 6A real skill lifecycle/schema/dependency installation, supervised configured MCP, "
    "bundled Chromium startup, bounded local workspace diagnostics and authentic computer "
    "management/recovery. Pip, keyring, network, browser and native backends stubbed; benign "
    "disposable git only. No foreground/delivery/work/schedule implementation or native "
    "qualification claim. Immutable GI original cases run in the direct group through the "
    "worker-only resolver adapter without assertion edits. All engine suites remain isolated "
    "PID namespace with throwaway HOME."
)
# Odin 4.14 (#640) rewrote exactly these two retained cases of this direct group for bounded
# numeric saves: a zero token budget and a string profile size now load only at startup.
# Their 4.14 forms run in tests/test_desktop_numeric_bounds.py. Only this exact expression is
# admitted beside the group's reviewed adapter; any other deselection still fails closed.
# Desktop 1.3.3 carries Odin 4.19.2 (PR #670): the foreground wrapper passes its late-ACK
# opt-in to SupervisedShell by keyword, which one frozen wrapper case's positional-only test
# double cannot take. A separate authority for that one case; its 4.19.2 version runs in
# tests/test_desktop_foreground_late_ack.py.
ODIN_4192_REVIEWER = "Claude, Odin Desktop 1.3.3 carry of Odin 4.19.2 (PR #670)"
ODIN_4192_CASE_SOURCE_SHA256 = {
    "tests/test_local_supervisor_wrapper_r10.py":
        "d8cf0282d36589fb4bb13780d0acaa74ba46be3b9e650d575e85c6d815e2b629",
}
ODIN_4192_CASE_REASONS = {
    "tests/test_local_supervisor_wrapper_r10.py": {
        "test_started_shell_cleanup_failure_preserves_launch_error": (
            "Odin 4.19.2 passes the foreground late-ACK opt-in to SupervisedShell by keyword; "
            "the frozen positional test double cannot take it, and the case's 4.19.2 version "
            "runs in tests/test_desktop_foreground_late_ack.py"),
    },
}

# Desktop 1.4.0 carries Odin 4.20.0 (PR #671), which superseded exactly five restored cases:
# its search_audit handler reads calls from the audit stream, so a `search` double no longer
# reaches it, and a preview that delivered every retained byte offers no continuation cursor.
# A separate authority for exactly these cases; their 4.20.0 versions run in
# tests/test_desktop_odin_4200_cases.py and tests/test_desktop_odin_4200_tail_cases.py.
ODIN_4200_REVIEWER = "Claude, Odin Desktop 1.4.0 carry of Odin 4.20.0 (PR #671)"
ODIN_4200_CASE_SOURCE_SHA256 = {
    "tests/test_native_knowledge.py":
        "418046d5ffe538ac586ccc89fa17b2430347fca1838c3dcbb5b404e556c25bac",
    "tests/test_process_tail_correctness.py":
        "1fa6fdfcfb7281790748fe5b6ace0cedae94f7c5e36eb9da97ba95413b37f880",
}
_ODIN_4200_AUDIT_REASON = (
    "Odin 4.20.0 reads search_audit calls from the audit stream, so this case's search double "
    "never reaches the handler; its 4.20.0 version runs in tests/test_desktop_odin_4200_cases.py")
_ODIN_4200_TAIL_REASON = (
    "Odin 4.20.0 offers no continuation cursor once a preview delivered every retained byte; "
    "this case with Odin's exact edit runs in tests/test_desktop_odin_4200_tail_cases.py")
ODIN_4200_CASE_REASONS = {
    "tests/test_native_knowledge.py": {
        "TestSearchAudit.test_formats_entries": _ODIN_4200_AUDIT_REASON,
        "TestSearchAudit.test_renders_agent_attribution_and_tool_input": _ODIN_4200_AUDIT_REASON,
        "TestSearchAudit.test_renders_audit_metadata": _ODIN_4200_AUDIT_REASON,
    },
    "tests/test_process_tail_correctness.py": {
        "test_partial_quota_records_loss_and_uses_complete_memory_tail": _ODIN_4200_TAIL_REASON,
        "test_remote_incomplete_spool_uses_complete_tail_or_withholds": _ODIN_4200_TAIL_REASON,
    },
}

# Desktop 1.6.0 carries Odin 4.22.0 (PR #729), whose branch freshness asks git for the
# branch's own upstream (#699): Odin rewrote eight frozen cases for that query. A separate
# authority for exactly these cases; the suite's earlier retirements keep their own (see
# _case_retirements). Their 4.22.0 versions run in tests/test_desktop_odin_4220_cases.py.
ODIN_4220_REVIEWER = "Claude, Odin Desktop 1.6.0 carry of Odin 4.22.0 (PR #729)"
ODIN_4220_CASE_SOURCE_SHA256 = {
    "tests/test_branch_freshness.py":
        "42fcad58f0474c381db61d12829fa351b18df2dc7a054c25ead3017feb313871",
}
_ODIN_4220_UPSTREAM_REASON = (
    "Odin 4.22.0 asks git for the branch's own upstream before fetching, so this case's "
    "answers no longer match the questions; Odin's 4.22.0 version runs in "
    "tests/test_desktop_odin_4220_cases.py")
ODIN_4220_CASE_REASONS = {
    "tests/test_branch_freshness.py": {
        case: _ODIN_4220_UPSTREAM_REASON for case in (
            "TestCheckBranchFreshness.test_fetch_exception_still_checks",
            "TestCheckBranchFreshness.test_fetch_failure_still_checks",
            "TestCheckBranchFreshness.test_fresh_branch",
            "TestCheckBranchFreshness.test_rev_list_bad_output",
            "TestCheckBranchFreshness.test_rev_list_failure",
            "TestCheckBranchFreshness.test_stale_branch",
            "TestEdgeCases.test_freshness_check_empty_rev_list_output",
            "TestEdgeCases.test_freshness_check_with_branch_name_spaces",
        )
    },
}

# Desktop 1.10.0 carries Odin 4.27.0-4.27.4 (PRs #749-#754): Odin rewrote one case in each of
# two restored computer suites for the new X11 recovery and frame rules. A separate authority
# for exactly these cases; each suite's other retirements keep their own (see
# _case_retirements). Their 4.30.0 versions run in tests/test_desktop_odin_4300_*.py.
ODIN_4300_REVIEWER = "Claude, Odin Desktop 1.10.0 carry of Odin 4.27.0 (PR #749)"
ODIN_4300_CASE_SOURCE_SHA256 = {
    "tests/test_computer_identity_sequences_r21.py":
        "3ce2e7d22070ce4c670b3ba58a8f17871b4fbfffd355273cd9a9dad62055ed7b",
    "tests/test_computer_native_vision_r5.py":
        "41fd36c3afe06c24f1221d9a809fba96efddd4f77d12878080f6a4984b6681c7",
}
ODIN_4300_CASE_REASONS = {
    "tests/test_computer_identity_sequences_r21.py": {
        "test_exact_source_lifecycle_gate_precedes_identity_dispatch": (
            "Odin 4.27.0 recovers an exact X11 target before a sequence's identity dispatch, so t"
            "his case's lifecycle gate order changed; Odin's 4.30.0 version runs in tests/test_de"
            "sktop_odin_4300_computer_identity_sequences_r21.py"),
    },
    "tests/test_computer_native_vision_r5.py": {
        "test_real_aiohttp_serialized_request_preserves_pixels_and_correlation": (
            "Odin 4.27.1 keeps ten recent frames in view, so this case's two-frame trim no longer"
            " happens unforced; Odin's 4.30.0 version (it sets the limit to two) runs in tests/te"
            "st_desktop_odin_4300_computer_native_vision_r5.py"),
    },
}

# Desktop 1.11.0 carries Odin 4.31.0-4.34.0 (PRs #796-#837): Odin 4.33.0 (PR #835) routes
# analyze_audio through the executor, after the restored dispatch corpus's frozen routed set,
# so that corpus's handler-table case retires under a separate authority, as 1.10.0's cases
# did; the suite's other retirements keep their own (see _case_retirements).
ODIN_4340_REVIEWER = "Claude, Odin Desktop 1.11.0 carry of Odin 4.31.0-4.34.0 (PR #835)"
ODIN_4340_CASE_SOURCE_SHA256 = {
    "tests/characterization/test_executor_dispatch_parity.py":
        "652656e3e628455a90975498315f7fe4fcc329cac940e0e5ff34ac60bea43a29",
}
ODIN_4340_CASE_REASONS = {
    "tests/characterization/test_executor_dispatch_parity.py": {
        "TestDispatchTable.test_table_keys_match_executor_routed": (
            "Odin 4.33.0 (PR #835) routes analyze_audio through the executor, after the frozen "
            "routed set; this case's Desktop form, with analyze_audio, runs in "
            "tests/test_desktop_odin_4340_executor_dispatch.py"),
    },
}

# Desktop 1.13.0 carries Odin 4.36.1-4.41.0 (PRs #849-#918): 4.41.0 keeps an attachment that is
# over its limit as a saved file, and lets an MCP server that refuses the probe be initialized.
# The six restored cases that say otherwise retire under a separate authority, as the earlier
# carries' did; each suite's other retirements keep their own (see _case_retirements).
ODIN_4410_REVIEWER = "Claude, Odin Desktop 1.13.0 carry of Odin 4.36.1-4.41.0 (PR #918)"
ODIN_4410_CASE_SOURCE_SHA256 = {
    "tests/test_attachments.py":
        "fd45c95e1c4ea5c2d0bca39bf8809b1912194695523973ebf0d8370bc58743f6",
    "tests/test_mcp_client_eras.py":
        "62c51bc82631c0554f09138ceccf7461c069e7231da58377ca55751a8cdc73a8",
}
ODIN_4410_CASE_REASONS = {
    "tests/test_attachments.py": {
        "TestArchiveExtended.test_archive_size_limit": (
            "Odin 4.41.0 (PR #918) keeps a file over its limit as a saved file instead of "
            "dropping it, and says so in other words; Odin's version runs in "
            "tests/test_desktop_odin_4410_attachments.py"),
        "TestImageHandler.test_jpg_alias": (
            "Odin 4.41.0 (PR #918) gives the image handler the message's ids, so it can keep "
            "an image; Odin's version, the same assertions, runs in "
            "tests/test_desktop_odin_4410_attachments.py"),
        "TestImageHandler.test_read_failure": (
            "Odin 4.41.0 (PR #918) gives the image handler the message's ids, so it can keep "
            "an image; Odin's version, the same assertions, runs in "
            "tests/test_desktop_odin_4410_attachments.py"),
        "TestImageHandler.test_size_limit": (
            "Odin 4.41.0 (PR #918) keeps a file over its limit as a saved file instead of "
            "dropping it, and says so in other words; Odin's version runs in "
            "tests/test_desktop_odin_4410_attachments.py"),
        "TestPdfHandler.test_size_limit": (
            "Odin 4.41.0 (PR #918) keeps a file over its limit as a saved file instead of "
            "dropping it, and says so in other words; Odin's version runs in "
            "tests/test_desktop_odin_4410_attachments.py"),
    },
    "tests/test_mcp_client_eras.py": {
        "TestHttpStrictEraEvidence.test_non_evidence_never_initializes": (
            "Odin 4.41.0 (PR #918) initializes a server that refuses the probe with an "
            "unrecognized 4xx, which this case's probe-404-empty row forbids; Odin's versions "
            "of its rows run in tests/test_desktop_odin_4410_mcp_client_eras.py"),
    },
}

# Keep the older HTTP negotiation retirement separate from the stdio deadline changes.
ODIN_4461_REVIEWER = "Odin Desktop 1.14.0 carry of Odin 4.46.1"
ODIN_4461_CASE_SOURCE_SHA256 = {
    "tests/test_mcp_client_eras.py":
        "62c51bc82631c0554f09138ceccf7461c069e7231da58377ca55751a8cdc73a8",
    "tests/test_output_executor_fences.py":
        "04d20c34d86cce820027cfcd64490adf39d53d2e4084eef9a2c922ada1699c86",
}
ODIN_4461_CASE_REASONS = {
    "tests/test_mcp_client_eras.py": {
        "TestStdioEraDetection.test_silent_server_times_out_through_both_phases": (
            "Odin #913 gives stdio one startup deadline. The silent server now runs against "
            "a shortened deadline in tests/test_desktop_odin_4461_mcp_client_eras.py"),
        "TestStdioProbeCasualtyRespawn.test_exit_status_is_sampled_only_after_shutdown": (
            "Odin #913 passes the startup deadline to initialization. The exit status check "
            "uses that signature in tests/test_desktop_odin_4461_mcp_client_eras.py"),
        "TestStdioProbeCasualtyRespawn.test_phase_one_reply_tasks_finish_before_shutdown": (
            "Odin #913 passes the startup deadline to initialization. The reply cleanup check "
            "uses that signature in tests/test_desktop_odin_4461_mcp_client_eras.py"),
        "TestStdioProbeCasualtyRespawn.test_respawn_does_not_wrap_process_control_exceptions": (
            "Odin #913 passes the startup deadline to initialization. The process control "
            "checks use that signature in tests/test_desktop_odin_4461_mcp_client_eras.py"),
    },
    "tests/test_output_executor_fences.py": {
        "test_remote_transport_uses_exact_target_without_reresolving_alias": (
            "Odin #919 requests a machine reply on the exact SSH target. Both requirements "
            "run in tests/test_desktop_odin_4461_output_executor_fences.py"),
    },
}

REVIEWED_DIRECT_EXCLUSIONS = {
    "direct-shared-stores-providers-tools": (
        "(TestSessionsConfigTokenBudget and test_zero_budget) or "
        "(TestCompatibleProfiles and "
        "test_compatible_profile_legacy_shape_and_openrouter_catalogue_fallback) or "
        "(test_output_delivery_retention and "
        "(test_quota_failure_never_promises_missing_cursor or "
        "test_concurrent_quota_admission_is_atomic))"
        # Odin 4.25.0 (PR #743) adds gpt-6.1-terra to the input-budget registry; the
        # superseded exact-registry case's 4.25.0 version runs in
        # tests/test_desktop_odin_4250_cases.py.
        " or (test_context_budget and test_floors_match_probe_evidence)"
        # Odin 4.31.0-4.34.0, Desktop 1.11.0: his new files' cases that build the Discord bot,
        # web chat, a bare tool loop or loop start, or an executor or catalog with no readiness
        # (and four that would pass for that wrong reason).
        " or (test_analyze_audio_tool and "
        "(test_catalog_live_gate_and_reservation_even_with_warm_cache or "
        "test_filled_strict_arguments_reach_handler or "
        "test_host_uses_requester_lease_and_live_host_scope or "
        "test_https_returns_receipt_and_typed_evidence or "
        "test_invalid_arguments_fail_before_io or "
        "test_omitted_extract_audio_ignores_filled_track or "
        "test_scoped_clip_and_retained_reads or test_scoped_errors_and_live_gate_after_read "
        "or test_stale_or_unauthorized_dispatch_fails_before_io or test_url_bad_response or "
        "test_url_safe_errors_do_not_echo_source)) or (test_audio_capability and "
        "test_same_gate_drives_startup_catalogue_and_discord_voice) or "
        "(test_audio_checkpoint and "
        "test_real_resume_reauthorizes_before_reading_scoped_original) or "
        "(test_audio_delivery and "
        "(test_concurrent_mcp_results_pair_with_calls_and_keep_private or "
        "test_gateway_rejects_stale_client_and_retention_is_optional or "
        "(test_native_result_survives_tool_cycle_only_within_its_run and loop))) or "
        "(test_config_yaml11_quoting and "
        "test_mcp_env_strings_survive_a_save_and_a_startup_load) or "
        "(test_model_agnostic_failures and "
        "(test_a_bad_index_on_any_item_never_settles_silence or "
        "test_a_completion_with_a_malformed_item_releases_no_call or "
        "test_a_decoder_refused_event_releases_no_buffered_call or "
        "test_a_dropped_or_unroutable_fragment_releases_no_call or "
        "test_a_final_output_that_replaces_a_call_with_a_refusal_refuses or "
        "test_a_late_arguments_copy_after_a_refusal_still_refuses or "
        "test_a_late_arguments_copy_never_reopens_a_closed_item or "
        "test_a_loop_whose_answer_refuses_beside_a_bad_item_id_stops_refused or "
        "test_a_malformed_completion_never_releases_calls_for_execution or "
        "test_a_null_frame_never_settles_an_empty_reply or "
        "test_a_null_item_id_on_a_frame_is_unbound or "
        "test_a_populated_call_beside_a_refusal_still_runs or "
        "test_a_refusal_beside_its_matching_call_still_runs_the_call or "
        "test_a_string_fragment_still_assembles_the_whole_command or "
        "test_an_object_without_a_type_never_settles_an_empty_reply or "
        "test_arguments_with_a_gap_never_run or test_compatible_shapes_still_run_once or "
        "test_disagreeing_or_unfinished_evidence_runs_nothing or "
        "test_each_close_state_rule_rejects_on_its_own or "
        "test_each_new_check_rejects_on_its_own or test_lossy_decoding_never_reaches_a_call "
        "or test_malformed_items_in_any_representation_release_no_call or "
        "test_matching_calls_without_every_copy_still_run_once or "
        "test_one_call_runs_at_most_once_and_never_with_a_bad_id or "
        "test_one_output_item_has_one_identity or "
        "test_only_a_final_well_formed_completion_releases_calls or "
        "test_orphan_call_frames_never_settle_silence or "
        "test_streamed_calls_must_match_the_final_output or "
        "test_the_final_copy_still_supplies_a_closed_calls_text or "
        "test_two_distinct_calls_with_the_same_command_both_run)) or "
        "(test_neutral_failure_paths and "
        "(test_a_client_removed_between_loop_generations_reads_as_setup or "
        "test_a_client_removed_mid_chat_is_setup_even_with_an_open_breaker or "
        "test_a_refused_generation_ends_a_real_loop_after_one_attempt or "
        "test_a_subsystem_marked_unavailable_reads_as_unavailable or "
        "test_an_intake_timeout_never_shows_exception_text or "
        "test_auto_resume_scrubs_the_reply_before_delivery_and_history or "
        "test_background_summaries_keep_the_first_output_column or "
        "test_chat_shows_the_neutral_sentence_while_the_log_keeps_the_detail or "
        "test_guest_chat_failure_record_keeps_the_traceback or "
        "test_guest_chat_refusal_reads_as_a_refusal or "
        "test_handoff_and_loop_timeout_records_keep_their_tracebacks or "
        "test_web_chat_preflight_rejection_reads_as_configuration)) or "
        "(test_suspension_notice and "
        "(test_runtime_notice_bounds_the_attempt_by_the_running_waiter or "
        "test_runtime_notice_follows_the_managers_auto_resume_setting or "
        "test_runtime_notice_states_the_retention_the_sweep_enforces or "
        "test_runtime_notice_with_default_settings_is_unchanged))"
        # Odin 4.32.0 (PR #823), Desktop 1.11.0: two agent vision cases superseded by the neutral
        # failure text; their 4.34.0 versions run in tests/test_desktop_odin_4340_*.py.
        " or (test_agent_native_vision and "
        "(test_a_refusal_the_manager_cannot_act_on_fails_instead_of_resending or "
        "test_a_request_that_cannot_fit_is_never_sent))"
        # Odin 4.37.0-4.41.0 (PRs #850-#918), Desktop 1.13.0: four superseded cases (an unknown
        # generation of a known process is a cursor error, a table cell holds one line, a failed
        # web search answers as an error); their versions run in
        # tests/test_desktop_odin_4410_*.py.
        " or (test_process_output_retention and "
        "test_local_escape_heavy_reconstruction_secret_boundary_and_unicode)"
        " or (test_source_output_capture and test_browser_sources_preserve_middle and table)"
        " or (test_web_tools and TestWebSearch and (test_network_and_generic_errors or "
        "test_non_200))"
        # Odin 4.46.1: HTML mail is rendered as text; an edge 429 is not account quota.
        " or (test_email_client_paths and (test_extract_body_multipart_html_only or "
        "test_html_only_body_with_text_attachment_returns_html))"
        " or (test_edge_error_recovery and (test_html_429_keeps_quota_semantics_clean_text "
        "or (test_no_raised_message_contains_markup and 429-)))"
        " or (test_pr341_b6_audit_history and "
        "test_unreadable_tail_degrades_without_inventing_append_intent)"
        # The 4463 carrier checks all three modes with the Linux child hook.
        " or (test_local_supervisor_worker_r10 and test_run_state_machine)"
    ),
    # Odin 4.27.0-4.27.4 (PRs #749-#754), Desktop 1.10.0: the superseded frozen computer
    # cases (their 4.30.0 versions run in tests/test_desktop_odin_4300_*.py), the three
    # Odin deleted, and his new cases that build the WebUI operator or ComputerIntegration.
    "direct-shared-computer": (
        "(test_computer_action_boundaries_r19 and "
        "test_hints_survive_but_never_authorize_even_after_delivery) or "
        "(test_computer_actions_r4 and test_environment_counts_and_deadlines) or "
        "(test_computer_audit_reason_codes and "
        "(test_all_fixed_computer_boundary_codes_are_audited_or_documented_internal or "
        "test_approved_audit_vocabulary_is_not_silently_shrunk)) or "
        "(test_computer_keyboard_grounding_r6 and "
        "(test_hyprland_predispatch_focus_recovery_registers_fresh_binding_never_dispatches "
        "or test_hyprland_recovery_rechecks_pending_receipt_before_fresh_binding_or_input or "
        "test_pause_cancels_inflight_hyprland_recovery_before_backend_pause_waits or "
        "test_x11_predispatch_binding_failure_does_not_call_hyprland_recovery or "
        "test_changed_native_scope_rejects_before_injection)) or "
        "(test_computer_lifecycle_races_r21 and "
        "test_resume_failure_after_native_resume_stops_backend) or "
        "(test_computer_round14_grounding and "
        "(test_changed_target_and_focus_are_not_authorized or "
        "test_stroke_still_refuses_changed_start_or_native_target_before_press)) or "
        "(test_computer_stop_store_failure_r23 and "
        "test_failed_stop_cannot_resume_stored_paused_grant) or (test_computer_store_r19 and "
        "(test_invalid_sequence_does_not_spend_budget_or_reserve_ids or "
        "test_recovery_rollback_does_not_publish_partial_unknown_receipts or "
        "test_reserved_step_and_envelope_conflicts_cannot_alias_input or "
        "test_sequence_admission_is_atomic or "
        "test_sequence_reservation_survives_reopen_without_replaying or "
        "test_two_connections_reserve_shared_step_once)) or "
        "(test_computer_task_ownership_r19 and "
        "(test_firing_watchdog_does_not_join_its_own_stop or "
        "test_stop_without_live_adapter_still_drains_watchdog)) or "
        "(test_computer_tool_schema_r5 and "
        "test_computer_schema_uses_closed_strict_wrapper_without_changing_canonical_contract) "
        "or (test_computer_x11_coverage_r11 and "
        "(test_raw_event_filter_mapping_and_text_state or "
        "test_raw_event_loss_permanently_invalidates_endpoint)) or "
        "(test_computer_x11_lifecycle_coverage_r11 and "
        "test_watch_topology_emits_only_state_changes_then_closes) or "
        "(test_computer_r19_effects and "
        "test_repeated_short_path_not_eligible_for_continuation) or "
        "(test_computer_x11_lifecycle_fixes_r21 and "
        "(test_native_focus_settles_only_outside_sequences_and_modals or "
        "test_native_focus_settling_has_a_bounded_capture_budget)) or "
        "(test_computer_seamless_coverage and "
        "(test_operator_authority_check_only_from_the_bound_operator_task or "
        "test_operator_boundaries_refuse_before_any_cleanup or "
        "test_reconcile_after_local_close_without_a_fence_refuses or "
        "test_reconcile_refuses_a_cancelled_session)) or (test_computer_x11_turn_continuity "
        "and (test_visual_tool_resumes_with_pixels_without_forwarding_old_plan or "
        "(test_auto_resume_requires_exact_owner_channel_host_surface_and_new_turn and "
        "change3))) or (test_computer_x11_key_overlap_release and "
        "test_controller_keeps_session_and_integration_never_replays)"
        # Odin 4.38.0 (PR #851), Desktop 1.13.0: ten superseded cases (a drag is judged by the
        # pixels it painted; a capture names its raster and comes from the persistent reader; an
        # unreadable title no longer hides a window; the guidance after a clean interruption reads
        # differently); their versions run in tests/test_desktop_odin_4410_*.py.
        " or (test_computer_capture_settling_r5 and "
        "test_capture_discards_raced_pixels_without_weakening_binding)"
        " or (test_computer_clean_interruption_recovery and "
        "test_normalized_clean_interruption_requests_fresh_observation)"
        " or (test_computer_keyboard_grounding_r6 and "
        "test_changed_pixels_keyboard_only_and_no_replay and drag)"
        " or (test_computer_profile_hooks_r7 and "
        "test_controller_ignores_historical_profile_for_ordinary_actions and drag)"
        " or (test_computer_r19_effect_controller and "
        "test_stroke_never_durably_settles_as_semantically_verified and drag)"
        " or (test_computer_region_truthfulness_r21 and "
        "test_native_app_mismatch_is_not_verified_by_controller_recapture)"
        " or (test_computer_round14_grounding and "
        "test_stroke_checks_start_once_and_allows_its_own_canvas_changes and drag)"
        " or (test_computer_x11_attached_r10_extra and test_capture_protocol_and_reaping)"
        " or (test_computer_x11_guardian_r10_extra and "
        "test_execute_revalidates_application_and_always_closes and popup)"
        " or (test_computer_x11_lifecycle_fixes_r21 and "
        "test_title_encoding_is_not_guessed_or_lossily_decoded)"
    ),
    # Odin 4.20.0 (PR #671): the registry owns a start's lease from the start call on, so this
    # shared case's handler-release assertion is superseded; its 4.20.0 version runs in
    # tests/test_desktop_odin_4200_cases.py. Odin 4.22.0 (PR #729) rewrote two more cases for
    # the webhook destination policy (#724) and the scheduling lanes (#708); their 4.22.0
    # versions run in tests/test_desktop_odin_4220_scheduling.py. Odin 4.23.0 (PR #735) asks the
    # pool for the master it acquired, which five pooled cases' inert stand-in pool lacks; their
    # 4.23.0 versions run in tests/test_desktop_odin_4230_cases.py.
    # Odin 4.38.0 (PR #851), Desktop 1.13.0: three superseded cases (the first capture asks for
    # the window map; the guidance after an unknown effect says to start a fresh session); their
    # versions run in tests/test_desktop_odin_4410_hyprland_*.py.
    "direct-shared-hyprland": (
        "(test_hyprland_released_effect_guidance and "
        "test_confirmed_release_unknown_effect_reconciles_without_replay)"
        " or (test_hyprland_start_error_preservation and "
        "(test_classified_capture_retains_active_without_observations or "
        "test_revoked_transient_does_not_retain_attachment))"
    ),
    "direct-shared-engine": (
        "(test_campaign_system_coverage_restore and "
        "test_local_start_refusal_releases_unowned_lease)"
        " or (test_campaign_coverage_core_scheduler and "
        "test_webhook_serialization_bounded_response_and_session_cleanup)"
        " or (test_campaign_scheduler_admission and test_queued_obsolete_schedule_never_starts)"
        " or (test_campaign_process_final_coverage and ("
        "test_pooled_timeout_retry_reaps_before_next_dispatch_and_releases"
        " or test_pooled_cancel_releases_only_acquired_lease_and_reaps_child"
        " or test_pooled_registration_error_reaps_client_and_releases_without_retry"
        " or test_pooled_exhausted_timeout_registers_legacy_master_and_releases"
        " or test_pooled_backoff_cancel_prevents_another_dispatch_and_releases))"
        # Odin 4.32.0 (PR #823), Desktop 1.11.0: seven agent cases superseded by the neutral
        # failure text and refusals that are never resent (one deleted by Odin); their 4.34.0
        # versions run in tests/test_desktop_odin_4340_*.py.
        " or (test_agent_context_overflow and "
        "(test_second_overflow_uses_aggressive_target_then_existing_failure or "
        "test_three_argument_callback_is_explicitly_unsupported)) or (test_agent_lifecycle "
        "and (test_empty_message_exception_keeps_type_name or "
        "test_recovery_terminal_error_sanitized or test_exception_fails_fast_no_second_call "
        "or test_empty_string_exception_stores_readable_error or "
        "test_timeout_stores_readable_error))"
        # Odin 4.46.1: the Codex throttle cases now distinguish quota from overload.
        " or (test_codex_quota and test_headers_recorded_before_status_handling_on_429)"
        " or (test_codex_reliability and (test_terminal_429_records_single_breaker_failure "
        "or test_retried_429_then_success_counts_once_and_resets))"
        # #951: the settled audit worker and its sized reads replace the old sync seams.
        " or (test_audit_persist_concurrency and (test_lock_is_load_bearing or "
        "test_rotation_first_entry_still_verifies))"
        " or (test_audit_reverse_reader and (test_stops_reading_at_the_limit or "
        "test_rotation_between_generation_reads_neither_duplicates_nor_omits or "
        "test_collect_logs_snapshot_read_error_and_closes_handle))"
        " or (test_campaign_audit_durability and (test_failed_open_never_advances_signer or "
        "test_uncertain_append_is_preserved_and_quarantined or "
        "test_cancelled_append_retains_lock_until_worker_settles))"
    ),
}

MERGED_SELECTOR_ADAPTERS = {
    "direct-shared-stores-providers-tools": (
        "tests/test_gi_support_loading.py", "tests/test_desktop_gi_loading_adaptation.py",
        "18488dd73087297c17291811744e770730d866d338f563cd3490a411f1e24b8b",
    ),
    "direct-shared-computer": (
        "tests/test_computer_runtime_coverage_r10.py",
        "tests/test_desktop_accessibility_gi_adaptation.py",
        "01f8d63a5d5c6f6fa596209fc29623a7a9f344e9475e134a86974bb4d3192955",
    ),
}


def _digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _matches_inherited_test(path: str, original: str, actual: str) -> bool:
    # 1.14.0: the shared fixture discards only audit observers whose event loop
    # has already closed. Pin both versions; do not admit any other fixture edit.
    return actual == original or (
        path == "tests/conftest.py"
        and original == "a41c89a1621930745babc30d81c4f2802b5da1742d3f89895e57379b9e1fecc9"
        and actual == "ad35a1b5179e7f5c386b325152aaf1ce5efa760496d5ddeb2d2639833e2b57c1"
    )


def _json(data: str | bytes):
    def unique(pairs):
        result = {}
        for key, value in pairs:
            if key in result:
                raise ValueError(f"duplicate JSON key: {key}")
            result[key] = value
        return result
    return json.loads(data, object_pairs_hook=unique)


def _git_blob(root: Path, revision: str, path: str) -> bytes:
    result = subprocess.run(
        ["git", "-C", str(root), "show", f"{revision}:{path}"],
        check=False, capture_output=True, timeout=30,
    )
    if result.returncode:
        raise ValueError(f"cannot read pinned historical object {revision}:{path}")
    return result.stdout


def _path(value, *, python=True) -> bool:
    return (isinstance(value, str) and value.startswith("tests/")
            and (not python or value.endswith(".py")) and "::" not in value
            and not PurePosixPath(value).is_absolute()
            and ".." not in PurePosixPath(value).parts
            and str(PurePosixPath(value)) == value)


def _regular(root: Path, path: str) -> Path:
    target = root / path
    current = root
    for part in PurePosixPath(path).parts:
        current = current / part
        if current.is_symlink():
            raise ValueError(f"symlink test path: {path}")
    if not target.is_file():
        raise ValueError(f"missing regular file: {path}")
    return target


def _strings(value, label: str, errors: list[str], *, empty=False) -> list[str]:
    if (not isinstance(value, list) or (not value and not empty)
            or any(not isinstance(item, str) or not item.strip() for item in value)):
        errors.append(f"{label}: expected {'possibly empty ' if empty else ''}string list")
        return []
    if len(value) != len(set(value)):
        errors.append(f"{label}: duplicate values")
    return value


def _indexed(rows, label: str, errors: list[str]) -> dict:
    if not isinstance(rows, list):
        errors.append(f"{label}: expected row list")
        return {}
    result = {}
    for row in rows:
        if not isinstance(row, dict) or not _path(row.get("path"), python=False):
            errors.append(f"{label}: malformed/noncanonical path row")
            continue
        path = row["path"]
        if path in result:
            errors.append(f"{label}: duplicate path {path}")
        result[path] = row
    return result


def _adapter_modules(root: Path, selector: str) -> list[ast.Module]:
    """Read only test-local static import closure; never import these modules."""
    todo, seen, trees = [selector], set(), []
    while todo:
        path = todo.pop()
        if path in seen:
            continue
        seen.add(path)
        tree = ast.parse(_regular(root, path).read_bytes(), filename=path)
        trees.append(tree)
        for node in ast.walk(tree):
            names = ([node.module] if isinstance(node, ast.ImportFrom)
                     and node.level == 0 and node.module else
                     [a.name for a in node.names] if isinstance(node, ast.Import) else [])
            if isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
                names.extend(f"{node.module}.{alias.name}" for alias in node.names
                             if alias.name != "*")
            for name in names:
                candidate = name.replace(".", "/") + ".py"
                if candidate.startswith("tests/") and (root / candidate).is_file():
                    todo.append(candidate)
            # Follow a named import of a test-local submodule, too.
            if isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
                for alias in node.names:
                    candidate = (node.module + "." + alias.name).replace(".", "/") + ".py"
                    if candidate.startswith("tests/") and (root / candidate).is_file():
                        todo.append(candidate)
    return trees


def _part4_dispositions(root: Path) -> dict:
    """Part 4's dispositions; none where its audited artifact is wholly absent.

    Offline fixtures carry no part-4 artifact. A present but changed, unreadable or
    non-regular artifact still fails closed.
    """
    artifact = root / PART4_PATH
    if not (artifact.exists() or artifact.is_symlink()):
        return {}
    data = _regular(root, PART4_PATH).read_bytes()
    if _digest(data) != PART4_SHA256:
        raise ValueError("part4 exact audited dispositions artifact hash changed")
    result = _json(data)
    if result.get("reviewer") != PART4_REVIEWER:
        raise ValueError("part4 work-order retirement authority changed")
    return _indexed(result.get("dispositions"), "part4 dispositions", [])


def _part4_case_retirements(root: Path, path: str, inherited_hash: str, rows) -> bool:
    """Step 8 part 4's audited lane-8 case dispositions, exactly as recorded."""
    if rows == []:
        return True
    if not isinstance(rows, list):
        return False
    approved = _part4_dispositions(root).get(path, {})
    if (approved.get("inherited_sha256") != inherited_hash
            or rows != approved.get("retired_cases")):
        return False
    source = _regular(root, path).read_bytes()
    if _digest(source) != inherited_hash:
        return False
    tree = ast.parse(source)
    cases = set()
    for node in tree.body:
        if (isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
                and node.name.startswith("test_")):
            cases.add(node.name)
        elif isinstance(node, ast.ClassDef):
            cases.update(f"{node.name}.{child.name}" for child in node.body
                         if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef))
                         and child.name.startswith("test_"))
    names = []
    for row in rows:
        if (not isinstance(row, dict) or set(row) != {
                "case", "reviewer", "reason", "source_path", "source_sha256"}
                or row.get("case") not in cases or row.get("reviewer") != PART4_REVIEWER
                or row.get("source_path") != path or row.get("source_sha256") != inherited_hash
                or not isinstance(row.get("reason"), str) or not row["reason"].strip()):
            return False
        names.append(row["case"])
    return names == sorted(set(names))


def _round3_case_retirements(root: Path, path: str, inherited_hash: str, value) -> bool:
    """Validate round-three case dispositions against exact frozen source identities."""
    if not isinstance(value, list):
        return False
    if not value:
        policy = ROUND3_CASES.get(path)
        return policy is None or not policy["reasons"]
    policy = ROUND3_CASES.get(path)
    if policy is None or inherited_hash != policy["source_sha256"]:
        return False
    source = _regular(root, path).read_bytes()
    if _digest(source) != inherited_hash:
        return False
    tree = ast.parse(source, filename=path)
    cases = set()
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            cases.add(node.name)
        elif isinstance(node, ast.ClassDef):
            cases.update(f"{node.name}.{child.name}" for child in node.body
                         if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef)))
    names = []
    for row in value:
        if not isinstance(row, dict) or set(row) != {
            "case", "reviewer", "reason", "source_path", "source_sha256"
        }:
            return False
        case = row["case"]
        reason = policy["reasons"].get(case, policy["default_reason"])
        if (case not in cases or reason is None or row["reviewer"] != policy["reviewer"]
                or row["reason"] != reason or row["source_path"] != path
                or row["source_sha256"] != inherited_hash):
            return False
        names.append(case)
    return names == sorted(set(names))


def _case_retirements(root: Path, path: str, inherited_hash: str, value) -> bool:
    """Exact review dispositions, canonical source case identities, no globs/params."""
    if path in ODIN_4461_CASE_SOURCE_SHA256 and isinstance(value, list):
        carried = [row for row in value
                   if isinstance(row, dict) and row.get("reviewer") == ODIN_4461_REVIEWER]
        earlier = [row for row in value if not any(row is mine for mine in carried)]
        names = [row.get("case") for row in value if isinstance(row, dict)]
        return (len(names) == len(value) == len(set(names))
                and _carry_case_retirements(root, path, inherited_hash, carried,
                                            ODIN_4461_REVIEWER, ODIN_4461_CASE_SOURCE_SHA256,
                                            ODIN_4461_CASE_REASONS)
                and _case_retirements_before_4461(root, path, inherited_hash, earlier))
    return _case_retirements_before_4461(root, path, inherited_hash, value)


def _case_retirements_before_4461(root: Path, path: str, inherited_hash: str, value) -> bool:
    if path in ODIN_4410_CASE_SOURCE_SHA256 and isinstance(value, list):
        # The Odin 4.36.1-4.41.0 carry (Desktop 1.13.0) is a separate authority for its cases,
        # as the earlier carries are below: each row is held to its own, none retired twice.
        carried = [row for row in value
                   if isinstance(row, dict) and row.get("reviewer") == ODIN_4410_REVIEWER]
        earlier = [row for row in value if not any(row is mine for mine in carried)]
        names = [row.get("case") for row in value if isinstance(row, dict)]
        return (len(names) == len(value) == len(set(names))
                and _carry_case_retirements(root, path, inherited_hash, carried,
                                            ODIN_4410_REVIEWER, ODIN_4410_CASE_SOURCE_SHA256,
                                            ODIN_4410_CASE_REASONS)
                and _case_retirements_before_4410(root, path, inherited_hash, earlier))
    return _case_retirements_before_4410(root, path, inherited_hash, value)


def _case_retirements_before_4410(root: Path, path: str, inherited_hash: str, value) -> bool:
    if path in ODIN_4340_CASE_SOURCE_SHA256 and isinstance(value, list):
        # The Odin 4.31.0-4.34.0 carry (Desktop 1.11.0) is a separate authority for its cases,
        # as the earlier carries are below: each row is held to its own, none retired twice.
        carried = [row for row in value
                   if isinstance(row, dict) and row.get("reviewer") == ODIN_4340_REVIEWER]
        earlier = [row for row in value if not any(row is mine for mine in carried)]
        names = [row.get("case") for row in value if isinstance(row, dict)]
        return (len(names) == len(value) == len(set(names))
                and _carry_case_retirements(root, path, inherited_hash, carried,
                                            ODIN_4340_REVIEWER, ODIN_4340_CASE_SOURCE_SHA256,
                                            ODIN_4340_CASE_REASONS)
                and _case_retirements_before_4340(root, path, inherited_hash, earlier))
    return _case_retirements_before_4340(root, path, inherited_hash, value)


def _case_retirements_before_4340(root: Path, path: str, inherited_hash: str, value) -> bool:
    if path in ODIN_4300_CASE_SOURCE_SHA256 and isinstance(value, list):
        # The Odin 4.27.0 carry (Desktop 1.10.0) is a separate authority for its cases, as
        # the Odin 4.22.0 carry is below: each row is held to its own, none retired twice.
        carried = [row for row in value
                   if isinstance(row, dict) and row.get("reviewer") == ODIN_4300_REVIEWER]
        earlier = [row for row in value if not any(row is mine for mine in carried)]
        names = [row.get("case") for row in value if isinstance(row, dict)]
        return (len(names) == len(value) == len(set(names))
                and _odin_4300_case_retirements(root, path, inherited_hash, carried)
                and _authority_case_retirements(root, path, inherited_hash, earlier))
    if path in ODIN_4220_CASE_SOURCE_SHA256 and isinstance(value, list):
        # The Odin 4.22.0 carry (Desktop 1.6.0) is a separate authority for its cases of a
        # suite whose other retirements keep the authority that made them: each row is held
        # to its own, and no case is retired twice.
        carried = [row for row in value
                   if isinstance(row, dict) and row.get("reviewer") == ODIN_4220_REVIEWER]
        earlier = [row for row in value if not any(row is mine for mine in carried)]
        names = [row.get("case") for row in value if isinstance(row, dict)]
        return (len(names) == len(value) == len(set(names))
                and _odin_4220_case_retirements(root, path, inherited_hash, carried)
                and _authority_case_retirements(root, path, inherited_hash, earlier))
    return _authority_case_retirements(root, path, inherited_hash, value)


def _authority_case_retirements(root: Path, path: str, inherited_hash: str, value) -> bool:
    if path in ROUND3_CASES:
        # Review of #34, round 3, is a separate authority for its two suites.
        return _round3_case_retirements(root, path, inherited_hash, value)
    if path in _part4_dispositions(root):
        # Step 8 part 4's audited lane-8 dispositions are a separate authority.
        return _part4_case_retirements(root, path, inherited_hash, value)
    if path in ODIN_4192_CASE_SOURCE_SHA256:
        # The Odin 4.19.2 carry (Desktop 1.3.3) is a separate authority for its one case.
        return _odin_4192_case_retirements(root, path, inherited_hash, value)
    if path in ODIN_4200_CASE_SOURCE_SHA256:
        # The Odin 4.20.0 carry (Desktop 1.4.0) is a separate authority for its five cases.
        return _odin_4200_case_retirements(root, path, inherited_hash, value)
    if not isinstance(value, list):
        return False
    if not value:
        return True
    if inherited_hash != PR35_CASE_SOURCE_SHA256.get(path):
        return False
    source = _regular(root, path).read_bytes()
    if _digest(source) != inherited_hash:
        return False
    tree = ast.parse(source, filename=path)
    cases = set()
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            cases.add(node.name)
        elif isinstance(node, ast.ClassDef):
            cases.update(f"{node.name}.{child.name}" for child in node.body
                         if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef)))
    names = []
    for row in value:
        if (not isinstance(row, dict) or set(row) != {
                "case", "reviewer", "reason", "source_path", "source_sha256"}):
            return False
        case = row["case"]
        round2_reason = PR35_ROUND2_CASE_REASONS.get(path, {}).get(case)
        expected_reviewer = PR35_ROUND2_REVIEWER if round2_reason else PR35_REVIEWER
        expected_reason = round2_reason or PR35_CASE_REASONS.get(path, {}).get(case)
        if (not isinstance(case, str) or case not in cases
                or row["reviewer"] != expected_reviewer
                or row["source_path"] != path or row["source_sha256"] != inherited_hash
                or expected_reason is None or row["reason"] != expected_reason):
            return False
        names.append(case)
    return names == sorted(set(names))


def _odin_4192_case_retirements(root: Path, path: str, inherited_hash: str, value) -> bool:
    """The Odin 4.19.2 carry's exact dispositions against the immutable source."""
    if not isinstance(value, list):
        return False
    if not value:
        return True
    if inherited_hash != ODIN_4192_CASE_SOURCE_SHA256.get(path):
        return False
    source = _regular(root, path).read_bytes()
    if _digest(source) != inherited_hash:
        return False
    cases = {node.name for node in ast.parse(source, filename=path).body
             if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))}
    names = []
    for row in value:
        if (not isinstance(row, dict) or set(row) != {
                "case", "reviewer", "reason", "source_path", "source_sha256"}):
            return False
        case = row["case"]
        expected_reason = ODIN_4192_CASE_REASONS.get(path, {}).get(case)
        if (not isinstance(case, str) or case not in cases
                or row["reviewer"] != ODIN_4192_REVIEWER
                or row["source_path"] != path or row["source_sha256"] != inherited_hash
                or expected_reason is None or row["reason"] != expected_reason):
            return False
        names.append(case)
    return names == sorted(set(names))


def _odin_4200_case_retirements(root: Path, path: str, inherited_hash: str, value) -> bool:
    """The Odin 4.20.0 carry's exact dispositions against the immutable source."""
    if not isinstance(value, list):
        return False
    if not value:
        return True
    if inherited_hash != ODIN_4200_CASE_SOURCE_SHA256.get(path):
        return False
    source = _regular(root, path).read_bytes()
    if _digest(source) != inherited_hash:
        return False
    cases = set()
    for node in ast.parse(source, filename=path).body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            cases.add(node.name)
        elif isinstance(node, ast.ClassDef):
            cases.update(f"{node.name}.{child.name}" for child in node.body
                         if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef)))
    names = []
    for row in value:
        if (not isinstance(row, dict) or set(row) != {
                "case", "reviewer", "reason", "source_path", "source_sha256"}):
            return False
        case = row["case"]
        expected_reason = ODIN_4200_CASE_REASONS.get(path, {}).get(case)
        if (not isinstance(case, str) or case not in cases
                or row["reviewer"] != ODIN_4200_REVIEWER
                or row["source_path"] != path or row["source_sha256"] != inherited_hash
                or expected_reason is None or row["reason"] != expected_reason):
            return False
        names.append(case)
    return names == sorted(set(names))


def _odin_4220_case_retirements(root: Path, path: str, inherited_hash: str, value) -> bool:
    """The Odin 4.22.0 carry's exact dispositions against the immutable source."""
    if not isinstance(value, list):
        return False
    if not value:
        return True
    if inherited_hash != ODIN_4220_CASE_SOURCE_SHA256.get(path):
        return False
    source = _regular(root, path).read_bytes()
    if _digest(source) != inherited_hash:
        return False
    cases = set()
    for node in ast.parse(source, filename=path).body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            cases.add(node.name)
        elif isinstance(node, ast.ClassDef):
            cases.update(f"{node.name}.{child.name}" for child in node.body
                         if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef)))
    names = []
    for row in value:
        if (not isinstance(row, dict) or set(row) != {
                "case", "reviewer", "reason", "source_path", "source_sha256"}):
            return False
        case = row["case"]
        expected_reason = ODIN_4220_CASE_REASONS.get(path, {}).get(case)
        if (not isinstance(case, str) or case not in cases
                or row["reviewer"] != ODIN_4220_REVIEWER
                or row["source_path"] != path or row["source_sha256"] != inherited_hash
                or expected_reason is None or row["reason"] != expected_reason):
            return False
        names.append(case)
    return names == sorted(set(names))


def _odin_4300_case_retirements(root: Path, path: str, inherited_hash: str, value) -> bool:
    """The Odin 4.27.0 carry's exact dispositions against the immutable source."""
    return _carry_case_retirements(root, path, inherited_hash, value, ODIN_4300_REVIEWER,
                                   ODIN_4300_CASE_SOURCE_SHA256, ODIN_4300_CASE_REASONS)


def _carry_case_retirements(root: Path, path: str, inherited_hash: str, value, reviewer: str,
                            sources: dict, reasons: dict) -> bool:
    """One carry's exact dispositions against the immutable source: its reviewer and reasons."""
    if not isinstance(value, list):
        return False
    if not value:
        return True
    if inherited_hash != sources.get(path):
        return False
    source = _regular(root, path).read_bytes()
    if _digest(source) != inherited_hash:
        return False
    cases = set()
    for node in ast.parse(source, filename=path).body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            cases.add(node.name)
        elif isinstance(node, ast.ClassDef):
            cases.update(f"{node.name}.{child.name}" for child in node.body
                         if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef)))
    names = []
    for row in value:
        if (not isinstance(row, dict) or set(row) != {
                "case", "reviewer", "reason", "source_path", "source_sha256"}):
            return False
        case = row["case"]
        expected_reason = reasons.get(path, {}).get(case)
        if (not isinstance(case, str) or case not in cases
                or row["reviewer"] != reviewer
                or row["source_path"] != path or row["source_sha256"] != inherited_hash
                or expected_reason is None or row["reason"] != expected_reason):
            return False
        names.append(case)
    return names == sorted(set(names))


def _branch_retirements(root: Path, path: str, inherited_hash: str, value) -> bool:
    if value == []:
        return True
    if path != "tests/test_tool_loop_helpers.py" or inherited_hash != PR35_CASE_SOURCE_SHA256[path]:
        return False
    expected = {
        "case": "TestBehaviorPreservedByRefactor.test_all_combinations_match_reference",
        "reviewer": PR35_REVIEWER,
        "reason": PR35_CASE_REASONS[path]["TestBuildRequestPreamble.test_bot_message_block"],
        "source_path": path, "source_sha256": inherited_hash,
        "line": 170, "column": 36,
        "node_sha256": "dca8f82ad2c13093e18831c63d876733f70de16f7f9f34083e01bc131bb8218e",
        "before_source": "(True, False)", "after_source": "(False,)",
    }
    if (not isinstance(value, list) or value != [expected]
            or type(value[0].get("line")) is not int
            or type(value[0].get("column")) is not int):
        return False
    source = _regular(root, path).read_bytes()
    if _digest(source) != inherited_hash:
        return False
    matches = [node for node in ast.walk(ast.parse(source))
               if getattr(node, "lineno", None) == 170 and getattr(node, "col_offset", None) == 36
               and _digest(ast.dump(node, include_attributes=False).encode())
               == expected["node_sha256"]]
    return len(matches) == 1


def _reviewed_exclusion_expression(node: ast.expr) -> bool:
    """Only the documented metadata-to-case projection, not arbitrary selection."""
    for variable in ("stem", "name"):
        expected = ast.parse(
            f"[item['case'] for item in CORPUS_EXCLUSIONS.get({variable}, ())]",
            mode="eval").body
        if ast.dump(node) == ast.dump(expected):
            return True
    return False


def _parameter_retirements(root: Path, path: str, inherited_hash: str, value) -> bool:
    """Exactly five reviewed Codex matrix rows, both original replay paths."""
    if value == {}:
        return True
    expected = {
        "test_emitted_replayed_matrix": [
            "builtin-add_reaction", "builtin-create_poll", "builtin-purge_messages",
            "builtin-read_channel", "builtin-set_permission",
        ],
    }
    if (path != "tests/test_codex_replay_matrix.py" or value != expected
            or inherited_hash != PR35_CASE_SOURCE_SHA256[path]):
        return False
    source = _regular(root, path).read_bytes()
    if _digest(source) != inherited_hash:
        return False
    tree = ast.parse(source)
    matrix = [node for node in tree.body if isinstance(node, ast.Assign)
              and any(isinstance(target, ast.Name) and target.id == "BUILTIN_INPUTS"
                      for target in node.targets)]
    if (len(matrix) != 1 or _digest(ast.dump(matrix[0], include_attributes=False).encode())
            != "96af24f8e2b4f7d499fa0c8c7f0b8fa77600552871bc1109b85169e8ae736c43"):
        return False
    names = {ast.literal_eval(key) for key in matrix[0].value.keys}
    retired_names = {
        label.removeprefix("builtin-") for label in expected["test_emitted_replayed_matrix"]
    }
    return retired_names <= names


def _full_adapter(root: Path, selector: str, path: str, inherited_hash: str,
                  case_retirements=None, branch_retirements=None,
                  parameter_retirements=None) -> bool:
    """Fail-closed static full-export association for frozen corpus loaders.

    A literal admission alone is insufficient: the reachable loader must read
    frozen bytes, pin their digest, guard corpus AST identity and export the
    complete module. Runtime qualification remains the named group's job.
    """
    # PR48 review 1 explicitly permits eight Desktop assertion bindings, not
    # blanket corpus equality waivers; Decision F adds the analyze_pdf gate
    # (offered while its pinned first-use download can start). Pin the exact
    # reversible adapter, full export and independent proof, while retaining
    # the immutable source hash.
    if selector == "tests/test_tool_parity.py":
        source_hash = "41aa806975873b2dd35cb0bc8f0c4763350f9a509c2f3c85b63f267be3f0a6c2"
        if (path != "tests/characterization/test_tool_parity.py"
                or inherited_hash != source_hash
                or case_retirements not in (None, [])):
            return False
        pins = {
            "tests/test_tool_parity.py":
                "e734b9f088569c37109de900f8bbecf48d6d76885d29c23def4fadd8bf4b3849",
            "tests/desktop_adapters/tool_parity.py":
                "9d66004c4f508d2ee42854caac194eb6fd38e456b10c72ad27fd245ac4804ac6",
            "tests/test_desktop_tool_parity_adaptation.py":
                "d89560790631ac9fd8f98f6f89f618872e3bc5301bda0136adddd343f8d61f2d",
        }
        return (_digest(_regular(root, path).read_bytes()) == inherited_hash
                and all(_digest(_regular(root, name).read_bytes()) == digest
                        for name, digest in pins.items()))
    trees = _adapter_modules(root, selector)
    reviewed = [] if case_retirements is None else case_retirements
    if not _case_retirements(root, path, inherited_hash, reviewed):
        return False
    declared = None
    reviewed_branches = [] if branch_retirements is None else branch_retirements
    if not _branch_retirements(root, path, inherited_hash, reviewed_branches):
        return False
    declared_branches = None
    reviewed_parameters = {} if parameter_retirements is None else parameter_retirements
    if not _parameter_retirements(root, path, inherited_hash, reviewed_parameters):
        return False
    declared_parameters = None
    exclusion_export = False
    admitted = False
    pinned = False
    frozen = False
    export = False
    exclusion_export = False
    corpus_guard = False
    hash_guard = False
    compile_frozen = False
    invokes_loader = False
    stem = PurePosixPath(path).stem
    aliases = {stem, path.removeprefix("tests/").removesuffix(".py")}
    for tree in trees:
        constants = {}
        for node in tree.body:
            if isinstance(node, ast.Assign):
                try:
                    value = ast.literal_eval(node.value)
                except (ValueError, TypeError):
                    if any(isinstance(target, ast.Name) and target.id in {
                        "CORPUS_EXCLUSIONS", "CORPUS_SELECTIONS", "CORPUS_BRANCH_RETIREMENTS",
                        "PARAMETER_RETIREMENTS"}
                           for target in node.targets):
                        return False
                    continue
                for target in node.targets:
                    if isinstance(target, ast.Name):
                        constants[target.id] = value
        selections = constants.get("CORPUS_SELECTIONS", {})
        matching_keys = aliases & set(selections) if isinstance(selections, dict) else set()
        for key in matching_keys:
            if selections[key] is not None:
                return False
            admitted = True
        exclusions = constants.get("CORPUS_EXCLUSIONS", {})
        if not isinstance(exclusions, dict):
            return False
        for excluded_stem, dispositions in exclusions.items():
            if not isinstance(dispositions, list):
                return False
            if not dispositions:
                continue
            # Older shared loaders keep name-list exclusions for other selected
            # corpora (Phase 1 suites included). Only a declared reviewed case
            # projection uses provenance records: this suite's own exclusions
            # must still equal its reviewed retirements (declared == reviewed).
            if not isinstance(dispositions[0], dict):
                if (excluded_stem not in selections
                        or any(not isinstance(item, str) for item in dispositions)):
                    return False
                continue
            source_path = dispositions[0].get("source_path")
            sha = dispositions[0].get("source_sha256")
            if (not _path(source_path) or excluded_stem not in {
                    PurePosixPath(source_path).stem,
                    source_path.removeprefix("tests/").removesuffix(".py")}
                    or not _case_retirements(root, source_path, sha, dispositions)):
                return False
        branches = constants.get("CORPUS_BRANCH_RETIREMENTS", {})
        if not isinstance(branches, dict):
            return False
        for key, dispositions in branches.items():
            if (not isinstance(dispositions, list) or not dispositions
                    or not isinstance(dispositions[0], dict)):
                return False
            source_path = dispositions[0].get("source_path")
            sha = dispositions[0].get("source_sha256")
            if (not _path(source_path) or key != PurePosixPath(source_path).stem
                    or not _branch_retirements(root, source_path, sha, dispositions)):
                return False
        parameters = constants.get("PARAMETER_RETIREMENTS", {})
        if not isinstance(parameters, dict):
            return False
        for key, dispositions in parameters.items():
            source_path = f"tests/{key}.py"
            if (key != "test_codex_replay_matrix" or not dispositions
                    or not _parameter_retirements(root, source_path,
                                                  PR35_CASE_SOURCE_SHA256[source_path],
                                                  dispositions)
                    or constants.get("REVIEW_AUTHORITY") != PR35_ROUND2_REVIEWER):
                return False
        for key in matching_keys:
            current = exclusions.get(key, [])
            if declared is not None and declared != current:
                return False
            declared = current
            current_branches = branches.get(key, [])
            if declared_branches is not None and declared_branches != current_branches:
                return False
            declared_branches = current_branches
            current_parameters = parameters.get(key, {})
            if declared_parameters is not None and declared_parameters != current_parameters:
                return False
            declared_parameters = current_parameters
        if any(key in exclusions for key in matching_keys) and not declared:
            return False
        if ((constants.get("SOURCE_PATH") == path or constants.get("PATH") == path)
                and constants.get("SOURCE_SHA256") == inherited_hash):
            pinned = True
        suites = constants.get("SUITES", {})
        if isinstance(suites, dict) and any(suites.get(key) == inherited_hash for key in aliases):
            pinned = True
        sources = constants.get("SOURCES", {})
        if isinstance(sources, dict) and any(
                value in ([path, inherited_hash], (path, inherited_hash))
                for value in sources.values()):
            pinned = True
        for node in ast.walk(tree):
            # Literal metadata is authority, not mutable executable policy.
            if isinstance(node, (ast.AnnAssign, ast.AugAssign, ast.NamedExpr)):
                target = node.target
                if isinstance(target, ast.Name) and target.id in {
                    "CORPUS_EXCLUSIONS", "CORPUS_SELECTIONS", "CORPUS_BRANCH_RETIREMENTS",
                    "PARAMETER_RETIREMENTS"}:
                    return False
            if isinstance(node, ast.Assign):
                for target in node.targets:
                    if isinstance(target, ast.Subscript) and isinstance(target.value, ast.Name) \
                            and target.value.id in {
                                "CORPUS_EXCLUSIONS", "CORPUS_SELECTIONS",
                                "CORPUS_BRANCH_RETIREMENTS", "PARAMETER_RETIREMENTS"}:
                        return False
            if isinstance(node, ast.Call):
                name = (node.func.id if isinstance(node.func, ast.Name)
                        else node.func.attr if isinstance(node.func, ast.Attribute) else "")
                frozen |= name == "frozen_source"
                export |= name == "register_module"
                compile_frozen |= name == "compile" and len(node.args) >= 3 and any(
                    isinstance(arg, ast.Constant) and arg.value == "exec" for arg in node.args)
                invokes_loader |= name == "load" and any(
                    isinstance(arg, ast.Call) and isinstance(arg.func, ast.Name)
                    and arg.func.id == "globals" for arg in node.args)
                if name == "register_module":
                    for kw in node.keywords:
                        if kw.arg in {None, "selected"}:
                            return False
                        if kw.arg == "excluded":
                            if not _reviewed_exclusion_expression(kw.value):
                                return False
                            exclusion_export = True
                if isinstance(node.func, ast.Attribute) and isinstance(node.func.value, ast.Name):
                    if node.func.value.id in {
                            "CORPUS_EXCLUSIONS", "CORPUS_SELECTIONS",
                            "CORPUS_BRANCH_RETIREMENTS", "PARAMETER_RETIREMENTS"} \
                            and node.func.attr not in {"get", "items", "values"}:
                        return False
            if isinstance(node, (ast.If, ast.Assert)):
                condition = node.test
                calls = [n for n in ast.walk(condition) if isinstance(n, ast.Call)
                         and isinstance(n.func, ast.Name) and n.func.id == "corpus"]
                guards = (isinstance(node, ast.Assert) or any(
                    isinstance(n, ast.Raise) for child in node.body for n in ast.walk(child)))
                comparisons = [n for n in ast.walk(condition) if isinstance(n, ast.Compare)]
                equality = ast.Eq if isinstance(node, ast.Assert) else ast.NotEq
                correct_operator = any(any(isinstance(op, equality) for op in n.ops)
                                       for n in comparisons)
                if len(calls) >= 2 and guards and correct_operator:
                    corpus_guard = True
                hash_calls = [n for n in ast.walk(condition) if isinstance(n, ast.Call)
                              and isinstance(n.func, ast.Attribute)
                              and n.func.attr in {"sha256", "hexdigest"}]
                digest_calls = [n for n in ast.walk(condition) if isinstance(n, ast.Call)
                                and isinstance(n.func, ast.Name) and n.func.id == "digest"]
                exact_digest = ast.parse(
                    "def digest(data):\n    return hashlib.sha256(data).hexdigest()\n").body[0]
                if digest_calls and any(
                        isinstance(n, ast.FunctionDef) and ast.dump(n) == ast.dump(exact_digest)
                        for n in tree.body):
                    hash_calls.extend(digest_calls)
                hash_guard |= bool(hash_calls and guards and correct_operator)
    return (admitted and pinned and frozen and export and corpus_guard and hash_guard
            and compile_frozen and invokes_loader and declared == reviewed
            and declared_branches == reviewed_branches
            and declared_parameters == reviewed_parameters
            and (not reviewed or exclusion_export))


def _check(root: Path, documents: dict | None = None) -> tuple[list[str], dict]:
    errors: list[str] = []
    report = {"original_population": 0, "mapped": 0, "restored": 0,
              "deferred": 0, "retired": 0, "by_step": {}, "classifications": {}}
    try:
        documents = documents or {}
        mapping, plan, qualification = (
            documents[path] if path in documents else _json((root / path).read_bytes())
            for path in (MAP_PATH, PLAN_PATH, QUALIFICATION_PATH)
        )
        historical_bytes = _git_blob(root, SOURCE_MAIN, PLAN_PATH)
        qualification_bytes = _git_blob(root, SOURCE_MAIN, QUALIFICATION_PATH)
        merged_bytes = _git_blob(root, MERGED_MAIN, QUALIFICATION_PATH)
        if (_digest(historical_bytes) != HISTORICAL_PLAN_SHA256
                or _digest(qualification_bytes) != HISTORICAL_QUALIFICATION_SHA256):
            raise ValueError("pinned historical accounting object hash changed")
        if _digest(merged_bytes) != MERGED_QUALIFICATION_SHA256:
            raise ValueError("pinned merged qualification object hash changed")
        merged_qualification = _json(merged_bytes)
        historical = _json(historical_bytes)
        historical_qualification = _json(qualification_bytes)
        if not all(isinstance(item, dict) for item in
                   (mapping, plan, qualification, historical, historical_qualification,
                    merged_qualification)):
            raise ValueError("mapping/plan/qualification must be JSON objects")
        archive_bytes = (root / "maintenance/odin-v4.13.0.tar.gz").read_bytes()
        if _digest(archive_bytes) != ARCHIVE_SHA256:
            raise ValueError("immutable original archive hash changed")
        originals = {}
        with tarfile.open(fileobj=io.BytesIO(archive_bytes), mode="r:gz") as archive:
            for member in archive:
                if not member.name.startswith("tests/") or not member.isfile():
                    continue
                if not _path(member.name, python=False) or member.name in originals:
                    raise ValueError("duplicate/noncanonical original archive test path")
                stream = archive.extractfile(member)
                if stream is None:
                    raise ValueError("unreadable original archive member")
                originals[member.name] = stream.read()
    except (OSError, ValueError, TypeError, KeyError, tarfile.TarError,
            subprocess.SubprocessError) as exc:
        return [f"input: {exc}"], report

    if type(mapping.get("schema_version")) is not int or mapping["schema_version"] != 1:
        errors.append("mapping: unsupported schema_version")
    for key, value in (("baseline", BASELINE), ("source_main", SOURCE_MAIN),
                       ("work_order", WORK_ORDER)):
        if mapping.get(key) != value:
            errors.append(f"mapping: {key} differs from pinned authority")
    population = _strings(historical.get("phase2"), "historical phase2", errors)
    expected = set(population)
    digest = _digest(("\n".join(sorted(expected)) + "\n").encode())
    if len(population) != 326 or len(expected) != 326 or digest != POPULATION_SHA256:
        errors.append("historical Phase 2 membership/hash is not the original 326")
    report["original_population"] = len(expected)
    if mapping.get("original_population") != {"count": 326, "sha256": POPULATION_SHA256}:
        errors.append("mapping: original_population count/hash mismatch")
    original_entries = _indexed(historical.get("entries"), "historical plan", errors)
    entries = _indexed(plan.get("entries"), "current test-plan", errors)
    if (
        len(originals) != 869
        or set(entries) != set(originals)
        or set(original_entries) != set(originals)
    ):
        errors.append("test-plan: exact original 869-path membership required")
    if plan.get("schema_version") != 1 or plan.get("baseline") != historical.get("baseline"):
        errors.append("test-plan: schema/baseline mismatch")
    classified = {kind: set() for kind in KINDS}
    for path, entry in entries.items():
        kind = entry.get("classification")
        if kind not in classified:
            errors.append(f"test-plan: unknown classification for {path}")
            continue
        classified[kind].add(path)
        if path not in originals:
            continue
        sha = _digest(originals[path])
        if entry.get("sha256") != sha or original_entries.get(path, {}).get("sha256") != sha:
            errors.append(f"test-plan: immutable inherited_sha256 mismatch {path}")
        if kind != "excluded" or (root / path).exists() or (root / path).is_symlink():
            try:
                actual_sha = _digest(_regular(root, path).read_bytes())
                if not _matches_inherited_test(path, sha, actual_sha):
                    errors.append(f"original bytes changed: {path}")
            except (OSError, ValueError) as exc:
                errors.append(str(exc))
    counts = plan.get("counts", {})
    if not isinstance(counts, dict):
        errors.append("test-plan: counts must be an object")
        counts = {}
    for kind, paths in classified.items():
        array = _strings(plan.get(kind), f"test-plan {kind}", errors, empty=True)
        if set(array) != paths:
            errors.append(f"test-plan: {kind} array differs from entry classifications")
        if type(counts.get(kind)) is not int or counts[kind] != len(paths):
            errors.append(f"test-plan: stale {kind} count")
    report["classifications"] = {kind: len(paths) for kind, paths in classified.items()}
    restored_array = _strings(plan.get("phase2_restored", []), "test-plan phase2_restored",
                              errors, empty=True)
    restored_paths = set(restored_array)
    retired_paths = set(_strings(plan.get("phase2_retired", []),
                                 "test-plan phase2_retired", errors, empty=True))
    if (classified["phase2"] & restored_paths or classified["phase2"] & retired_paths
            or restored_paths & retired_paths
            or classified["phase2"] | restored_paths | retired_paths != expected):
        errors.append("test-plan: phase2/restored/retired must preserve exact historical 326")
    if retired_paths != classified["retired"]:
        errors.append("test-plan: phase2_retired must match retired classification")
    if not restored_paths <= classified["safe_pass_now"]:
        errors.append("test-plan: every phase2_restored suite must be safe_pass_now")
    if "phase2_restored" in counts and (
        type(counts["phase2_restored"]) is not int
        or counts["phase2_restored"] != len(restored_paths)
    ):
        errors.append("test-plan: stale phase2_restored count")
    if "phase2_retired" in counts and (
        type(counts["phase2_retired"]) is not int
        or counts["phase2_retired"] != len(retired_paths)
    ):
        errors.append("test-plan: stale phase2_retired count")
    if set(counts) - set(KINDS) - {"phase2_restored", "phase2_retired"}:
        errors.append("test-plan: unknown classification count")

    groups = qualification.get("groups")
    old_groups = historical_qualification.get("groups", [])
    if not isinstance(groups, list):
        errors.append("qualification: groups must be a list")
        groups = []
    named = {}
    for group in groups:
        if not isinstance(group, dict) or not isinstance(group.get("name"), str):
            errors.append("qualification: malformed group")
            continue
        name = group["name"]
        if name in named:
            errors.append(f"qualification: duplicate group {name}")
        named[name] = group
        _strings(group.get("files"), f"qualification {name} files", errors)
    old_names = {group["name"] for group in old_groups}
    merged_groups = merged_qualification["groups"]
    merged_names = {group["name"] for group in merged_groups}
    restoration_names = set(RESTORATION_GROUPS.values()) - {"phase2-core-transport"}
    additions = set(named) - merged_names
    if (not old_names <= merged_names or not merged_names <= set(named)
            or additions - restoration_names - {STEP6A_GROUP, *PART4_GROUPS}):
        errors.append("qualification: preserve all historical and merged main named groups")
    for name, selectors in PART4_GROUPS.items():
        if name in named:
            group = named[name]
            if (set(group) != {"name", "files", "reason"}
                    or set(group.get("files", [])) != selectors
                    or not isinstance(group.get("reason"), str) or not group["reason"].strip()):
                errors.append(f"qualification: exact part4 selector required for {name}")
    if STEP6A_GROUP in named:
        group = named[STEP6A_GROUP]
        if (set(group) != {"name", "files", "reason"}
                or set(group.get("files", [])) != STEP6A_FILES
                or group.get("reason") != STEP6A_REASON):
            errors.append(f"qualification: exact reviewed files/reason required for {STEP6A_GROUP}")
        for selector in STEP6A_FILES:
            try:
                _regular(root, selector)
            except (OSError, ValueError) as exc:
                errors.append(str(exc))
    # A direct shared group may deselect only its reviewed exclusion, exactly.
    for name, group in named.items():
        exclusion = group.get("exclude_expression")
        if (name.startswith("direct-") and exclusion
                and exclusion != REVIEWED_DIRECT_EXCLUSIONS.get(name)):
            errors.append(f"qualification: unreviewed direct exclusion in {name}")
    replacements = {}
    for name, (original, adapter, sha) in MERGED_SELECTOR_ADAPTERS.items():
        selected_by = {group_name for group_name, group in named.items()
                       if adapter in group.get("files", [])}
        if not selected_by:
            continue
        group = named.get(name, {})
        exclusion = group.get("exclude_expression")
        if (selected_by != {name} or original in group.get("files", [])
                or (exclusion and exclusion != REVIEWED_DIRECT_EXCLUSIONS.get(name))
                or any(group.get(key) for key in (
                    "include_expression", "args", "pytest_args", "exclusions"))):
            errors.append(
                f"qualification: exact full-suite adapter association required for {adapter}")
            continue
        try:
            if _digest(_regular(root, adapter).read_bytes()) != sha:
                raise ValueError(f"reviewed adapter bytes changed: {adapter}")
            if _regular(root, original).read_bytes() != originals[original]:
                raise ValueError(f"adapter original bytes changed: {original}")
        except (OSError, ValueError, KeyError) as exc:
            errors.append(str(exc))
            continue
        replacements[name] = (original, adapter)
    for group in merged_groups:
        required = set(group["files"])
        if group["name"] in replacements:
            original, adapter = replacements[group["name"]]
            required.remove(original)
            required.add(adapter)
        current_files = set(named.get(group["name"], {}).get("files", []))
        missing = required - current_files
        # One explicit transition replaces the old guard subset with the entire
        # frozen corpus. No other inherited selector can disappear on rebase.
        if (group["name"] == "neutral-subsystem-guard"
                and missing == {"tests/test_subsystem_guard.py"}
                and "tests/test_desktop_phase2_runtime_guard.py" in current_files):
            guard = next((row for row in mapping.get("entries", [])
                          if row.get("path") == "tests/test_subsystem_guard.py"), {})
            neutral = named[group["name"]]
            if (guard.get("status") == "restored" and guard.get("step") == 5
                    and guard.get("restoration", {}).get("mode") == "frozen-adapter"
                    and guard.get("restoration", {}).get("selectors")
                    == ["tests/test_desktop_phase2_runtime_guard.py"]
                    and not any(neutral.get(key) for key in (
                        "exclude_expression", "include_expression", "args",
                        "pytest_args", "exclusions"))
                    and _full_adapter(root, "tests/test_desktop_phase2_runtime_guard.py",
                                      "tests/test_subsystem_guard.py",
                                      original_entries["tests/test_subsystem_guard.py"]["sha256"])):
                missing.clear()
        if missing:
            errors.append(f"qualification: lost merged main selectors in {group['name']}")
    if "phase2-core-transport" not in named:
        errors.append("qualification: phase2-core-transport group missing")

    rows = mapping.get("entries")
    mapped = _indexed(rows, "mapping", errors)
    if set(mapped) != expected:
        missing, orphan = sorted(expected - set(mapped)), sorted(set(mapped) - expected)
        errors.append(f"mapping: historical membership mismatch missing={missing} orphan={orphan}")
    if isinstance(rows, list) and all(
        isinstance(row, dict) and _path(row.get("path")) for row in rows
    ):
        if [row["path"] for row in rows] != sorted(row["path"] for row in rows):
            errors.append("mapping: entries must be sorted by path")
    report["mapped"] = len(mapped)
    by_step = {str(step): {"total": 0, "restored": 0, "deferred": 0, "retired": 0}
               for step in (*range(1, 8), "Phase 3")}
    status_counts = Counter()
    mapped_restored = set()
    mapped_retired = set()
    for path, row in mapped.items():
        step, status = row.get("step"), row.get("status")
        if not (type(step) is int and 1 <= step <= 7 or step == "Phase 3"):
            errors.append(f"mapping: invalid step for {path}")
        else:
            by_step[str(step)]["total"] += 1
            if status in {"restored", "deferred", "retired"}:
                by_step[str(step)][status] += 1
        if status not in {"restored", "deferred", "retired"}:
            errors.append(f"mapping: invalid status for {path}")
            continue
        status_counts[status] += 1
        if row.get("inherited_sha256") != original_entries.get(path, {}).get("sha256"):
            errors.append(f"mapping: inherited_sha256 mismatch for {path}")
        for field in ("reason", "qualification_group"):
            if not isinstance(row.get(field), str) or not row[field].strip():
                errors.append(f"mapping: missing {field} for {path}")
        _strings(row.get("surfaces"), f"mapping {path} surfaces", errors)
        if row.get("historical_classification", "phase2") != "phase2":
            errors.append(f"mapping: historical classification changed for {path}")
        if status == "retired":
            mapped_retired.add(path)
            retirement = row.get("retirement", {})
            part4 = (_part4_dispositions(root).get(path, {}) if step == 6 else {})
            part4_retired = part4.get("status") == "retired"
            legacy = path in RETIRABLE_SUITES
            round3_retired = path == "tests/test_health_endpoints.py"
            if part4_retired:
                # Step 8 part 4's audited lane-8 dispositions own step-6 retirements.
                expected_reviewer = (part4.get("retirement") or {}).get("reviewer")
                expected_reason = (part4.get("retirement") or {}).get("reason")
                expected_step = 6
                if (part4.get("inherited_sha256") != row.get("inherited_sha256")
                        or not _case_retirements(root, path, row.get("inherited_sha256"),
                                                 part4.get("retired_cases"))):
                    expected_reason = None
            elif legacy:
                expected_reviewer, expected_step = RETIREMENT_REVIEWER, 1
                expected_reason = RETIREMENT_REASONS.get(path)
            elif round3_retired:
                expected_reviewer, expected_step = ROUND3_REVIEWER, 5
                expected_reason = ("HTTP health endpoints removed with the listener; "
                                   "multi-user tiers removed")
            elif path in REVIEW34_RETIREMENT_REASONS:
                expected_reviewer, expected_step = REVIEW34_REVIEWER, 5
                expected_reason = REVIEW34_RETIREMENT_REASONS[path]
            else:
                expected_reviewer = PR35_REVIEWER
                expected_reason = PR35_RETIREMENT_REASONS.get(path)
                expected_step = PR35_RETIREMENTS.get(path, (None,))[0]
            if (expected_reason is None or type(step) is not int or step != expected_step
                    or not isinstance(retirement, dict)
                    or retirement != {"reviewer": expected_reviewer, "reason": expected_reason}
                    # Step 8 part 4 keeps each suite's own reason; its audited
                    # retirement record carries the disposition.
                    or (not part4_retired and (
                        row.get("reason") != expected_reason
                        or entries.get(path, {}).get("reason") != expected_reason))):
                errors.append(f"mapping: retired suite needs exact reviewed disposition: {path}")
            if path == "tests/test_health_endpoints.py":
                try:
                    valid_retirements = _case_retirements(
                        root, path, row.get("inherited_sha256", ""), row.get("case_retirements")
                    )
                except (OSError, ValueError, TypeError, SyntaxError):
                    valid_retirements = False
                if not valid_retirements or len(row.get("case_retirements", [])) != 22:
                    errors.append(
                        f"mapping: health endpoint retirement requires all exact cases: {path}")
            if path not in retired_paths or path not in classified["retired"]:
                errors.append(f"mapping: retired suite must be retired in test-plan: {path}")
            if entries.get(path, {}).get("retirement") != retirement:
                errors.append(f"mapping: retired review differs from test-plan: {path}")
            if (row.get("blocked_on", "missing") is not None or "restoration" in row
                    or row.get("qualification_group") != "not-applicable-retired"):
                errors.append(
                    f"mapping: retired suite cannot claim restoration/qualification: {path}")
            if any(any(selector == path or selector.startswith(path + "::")
                       for selector in group.get("files", [])) for group in groups):
                errors.append(f"mapping: retired suite cannot be selected as passing: {path}")
            continue
        if status == "deferred":
            if path not in classified["phase2"] or path in restored_paths:
                errors.append(f"mapping: deferred suite no longer classified phase2: {path}")
            if not isinstance(row.get("blocked_on"), str) or not row["blocked_on"].strip():
                errors.append(f"mapping: deferred suite needs clear blocker: {path}")
            if "restoration" in row:
                errors.append(f"mapping: deferred suite carries restoration: {path}")
            continue
        mapped_restored.add(path)
        part4 = (_part4_dispositions(root).get(path, {}) if step == 6 else {})
        part4_restored = (part4.get("status") == "restored"
                          and part4.get("inherited_sha256") == row.get("inherited_sha256"))
        if type(step) is not int or (step not in RESTORATION_GROUPS and not part4_restored):
            errors.append("mapping: restored suite must belong to qualified steps 1 to 5 "
                          f"or step 8 part 4: {path}")
        elif (step in RESTORATION_GROUPS
              and row.get("qualification_group") != RESTORATION_GROUPS[step]):
            errors.append(f"mapping: restored suite must use its owning step group: {path}")
        elif part4_restored and row.get("qualification_group") not in PART4_GROUPS:
            errors.append(f"mapping: step 6 restored suite must use a part 4 group: {path}")
        if row.get("blocked_on", "missing") is not None:
            errors.append(f"mapping: restored suite must have blocked_on null: {path}")
        if path not in classified["safe_pass_now"] or path not in restored_paths:
            errors.append(
                f"mapping: restored suite must be safe_pass_now and phase2_restored: {path}"
            )
        group = named.get(row.get("qualification_group"))
        if group is None:
            errors.append(f"mapping: restored suite names nonexistent qualification group: {path}")
            continue
        if any(group.get(key) for key in ("exclude_expression", "include_expression", "args",
                                           "pytest_args", "exclusions")):
            errors.append(
                f"mapping: restored suite group cuts assertions with selection/exclusions: {path}"
            )
        restoration = row.get("restoration", {"mode": "direct-original", "selectors": [path],
                                               "reason": row.get("reason")})
        if not isinstance(restoration, dict):
            errors.append(f"mapping: malformed restoration: {path}")
            continue
        mode = restoration.get("mode")
        # Step 8 part 4 records its case dispositions as retired_cases.
        case_retirements = restoration.get("case_retirements",
                                           restoration.get("retired_cases", []))
        branch_retirements = restoration.get("branch_retirements", [])
        parameter_retirements = restoration.get("parameter_retirements", {})
        try:
            valid_cases = _case_retirements(root, path, row.get("inherited_sha256", ""),
                                           case_retirements)
            valid_branches = _branch_retirements(root, path, row.get("inherited_sha256", ""),
                                                branch_retirements)
        except (OSError, ValueError, TypeError, SyntaxError):
            valid_cases = False
            valid_branches = False
        if not valid_cases or (case_retirements and mode != "frozen-adapter"):
            errors.append(f"mapping: invalid reviewed case retirements: {path}")
        if path == "tests/test_campaign_startup_health.py" and len(case_retirements) != 1:
            errors.append(
                f"mapping: startup health must retire exactly the reviewed obsolete case: {path}")
        if (not _parameter_retirements(root, path, row.get("inherited_sha256", ""),
                                      parameter_retirements)
                or (parameter_retirements and mode != "frozen-adapter")):
            errors.append(f"mapping: invalid reviewed parameter retirements: {path}")
        if not valid_branches or (branch_retirements and mode != "frozen-adapter"):
            errors.append(f"mapping: invalid reviewed branch retirements: {path}")
        selectors = _strings(restoration.get("selectors"), f"restoration {path} selectors", errors)
        if not isinstance(restoration.get("reason"), str) or not restoration["reason"].strip():
            errors.append(f"mapping: restoration needs reason: {path}")
        if mode not in {"direct-original", "frozen-adapter"}:
            errors.append(f"mapping: unknown restoration mode: {path}")
        for selector in selectors:
            if not _path(selector) or selector not in group.get("files", []):
                errors.append(
                    f"mapping: whole suite selector not selected in named group: {path}: {selector}"
                )
                continue
            try:
                _regular(root, selector)
                if mode == "direct-original" and selectors != [path]:
                    errors.append(
                        f"mapping: direct-original must select entire original suite: {path}"
                    )
                if mode == "frozen-adapter" and not _full_adapter(
                    root, selector, path, row.get("inherited_sha256", ""), case_retirements,
                    branch_retirements, parameter_retirements
                ):
                    errors.append(
                        f"mapping: adapter lacks immutable full-suite corpus association: {path}"
                    )
            except (OSError, ValueError, SyntaxError, TypeError) as exc:
                errors.append(f"mapping: invalid executable association {path}: {exc}")
        for neutral in plan.get("safe_neutral_case_selections", []):
            if (
                isinstance(neutral, dict)
                and neutral.get("path") == path
                and neutral.get("exclude_expression")
            ):
                errors.append(
                    f"mapping: restored suite still has partial neutral exclusion: {path}"
                )
    if mapped_restored != restored_paths:
        errors.append("mapping: restored rows differ from phase2_restored historical marker")
    if mapped_retired != retired_paths:
        errors.append("mapping: retired rows differ from phase2_retired historical marker")
    report.update({"restored": status_counts["restored"], "deferred": status_counts["deferred"],
                   "retired": status_counts["retired"], "by_step": by_step})
    if "counts" in mapping:
        expected_counts = {"total": len(mapped), "restored": report["restored"],
                           "deferred": report["deferred"], "retired": report["retired"],
                           "by_step": by_step}
        if mapping["counts"] != expected_counts:
            errors.append("mapping: stale recomputed counts")
    case_manifest = root / "maintenance/phase2-step8-part5-cases.json"
    if case_manifest.exists() or mapping.get("case_dispositions"):
        try:
            from scripts.maintenance import phase2_part5
        except ModuleNotFoundError:
            import phase2_part5
        case_errors, case_report = phase2_part5.validate(root)
        errors.extend(f"part5 cases: {error}" for error in case_errors)
        report["part5_case_dispositions"] = case_report
    return errors, report


def _evaluate(root: Path, documents: dict | None = None) -> tuple[list[str], dict]:
    try:
        errors, report = _check(root, documents)
        if (root / "maintenance/phase2-step8-part6-cases.json").exists():
            import sys
            if str(ROOT) not in sys.path:
                sys.path.insert(0, str(ROOT))
            from scripts.maintenance.phase2_part6 import validate as validate_part6
            case_errors, counts = validate_part6(root)
            errors.extend(case_errors)
            report["step8_part6_cases"] = counts
        return errors, report
    except (OSError, ValueError, TypeError, KeyError, AttributeError, SyntaxError,
            subprocess.SubprocessError) as exc:
        return [f"malformed accounting input: {exc}"], {}


def validate(root: Path | str = ROOT, *, documents: dict | None = None) -> list[str]:
    """Check on-disk inputs or prospective documents against the same pinned files."""
    return _evaluate(Path(root), documents)[0]


def record_review_retirements(root: Path) -> None:
    """Record only the five explicit #26 dispositions; never run or rewrite suites."""
    mapping = _json((root / MAP_PATH).read_bytes())
    plan = _json((root / PLAN_PATH).read_bytes())
    rows = {row["path"]: row for row in mapping["entries"]}
    entries = {row["path"]: row for row in plan["entries"]}
    for path, reason in RETIREMENT_REASONS.items():
        row, entry = rows[path], entries[path]
        if (row["status"] not in {"deferred", "retired"} or row["step"] != 1
                or entry["classification"] not in {"phase2", "retired"}
                or _digest(_regular(root, path).read_bytes()) != row["inherited_sha256"]
                or entry["sha256"] != row["inherited_sha256"]):
            raise ValueError(f"retirement requires original held step-1 bytes: {path}")
    for path, reason in RETIREMENT_REASONS.items():
        row, entry = rows[path], entries[path]
        row.update(status="retired", reason=reason, blocked_on=None,
                   qualification_group="not-applicable-retired",
                   retirement={"reviewer": RETIREMENT_REVIEWER, "reason": reason})
        row.pop("pending_contract_disposition", None)
        entry.update(classification="retired", reason=reason,
                     retirement={"reviewer": RETIREMENT_REVIEWER, "reason": reason})
    plan["phase2"] = sorted(path for path in plan["phase2"] if path not in RETIRABLE_SUITES)
    plan["retired"] = plan["phase2_retired"] = sorted(RETIRABLE_SUITES)
    plan["counts"]["phase2"] = len(plan["phase2"])
    plan["counts"]["retired"] = len(plan["retired"])
    plan["execution_status"] = (
        "Historical eligibility inventory, not whole-product parity or acceptance. "
        "Nine whole inherited suites restored; five retired by Claude, review of #26, "
        "never passing. All 326 original paths remain in phase2 plus phase2_restored "
        "plus phase2_retired with original hashes. Merged main retains 30 qualification "
        "groups including phase2-step5-profile-management. Historical116/259 evidence unchanged."
    )
    # Preserve the compact one-row-per-suite map, rather than rewriting unrelated rows.
    text = (root / MAP_PATH).read_text()
    original = _json(text)
    for before, after in zip(original["entries"], mapping["entries"], strict=True):
        if before != after:
            compact = json.dumps(before, separators=(",", ":"))
            if compact in text:
                text = text.replace(compact, json.dumps(after, separators=(",", ":")), 1)
            else:
                text = text.replace(json.dumps(before), json.dumps(after), 1)
    if _json(text) != mapping:
        raise ValueError("suite map compact serialization changed; no data written")
    for path, content in ((MAP_PATH, text), (PLAN_PATH, json.dumps(plan, indent=2) + "\n")):
        target = root / path
        replacement = target.with_suffix(target.suffix + ".tmp")
        replacement.write_text(content)
        replacement.replace(target)


def record_pr35_review_retirements(root: Path) -> None:
    """Record precisely group A, preserving #26 and all original test bytes."""
    errors = validate(root)
    if errors:
        raise ValueError(f"retirement requires valid original accounting: {errors}")
    mapping = _json((root / MAP_PATH).read_bytes())
    plan = _json((root / PLAN_PATH).read_bytes())
    rows = {row["path"]: row for row in mapping["entries"]}
    entries = {entry["path"]: entry for entry in plan["entries"]}
    for path, (step, _) in PR35_RETIREMENTS.items():
        row, entry = rows[path], entries[path]
        if (row["status"] not in {"deferred", "retired"} or row["step"] != step
                or type(row["step"]) is not int
                or entry["classification"] not in {"phase2", "retired"}
                or _digest(_regular(root, path).read_bytes()) != row["inherited_sha256"]
                or entry["sha256"] != row["inherited_sha256"]):
            raise ValueError(f"retirement requires original held reviewed step bytes: {path}")
    for path, reason in PR35_RETIREMENT_REASONS.items():
        disposition = {"reviewer": PR35_REVIEWER, "reason": reason}
        rows[path].update(status="retired", reason=reason, blocked_on=None,
                          qualification_group="not-applicable-retired",
                          retirement=disposition.copy())
        rows[path].pop("pending_contract_disposition", None)
        entries[path].update(classification="retired", reason=reason,
                             retirement=disposition.copy())
    retired = set(plan.get("phase2_retired", [])) | set(PR35_RETIREMENTS)
    plan["phase2"] = sorted(set(plan["phase2"]) - set(PR35_RETIREMENTS))
    plan["phase2_retired"] = plan["retired"] = sorted(retired)
    plan["counts"]["phase2"] = len(plan["phase2"])
    plan["counts"]["retired"] = len(retired)
    if "phase2_retired" in plan["counts"]:
        plan["counts"]["phase2_retired"] = len(retired)
    mapping.pop("counts", None)
    plan["execution_status"] = (
        "Historical eligibility inventory, not whole-product parity or acceptance. "
        "Five whole suites retired by Claude, review of #26; exactly 21 additional "
        "group-A suites retired by Claude, review of #35, never passing. All 869 "
        "original test paths/bytes/hashes and historical 326 membership preserved. "
        "Case retirements in restored suites require exact review/source provenance."
    )
    # Keep the compact one-row-per-suite representation where present.
    before = (root / MAP_PATH).read_text()
    text = before
    original = _json(before)
    for old, new in zip(original["entries"], mapping["entries"], strict=True):
        if old != new:
            for separators in ((",", ":"), None):
                encoded = json.dumps(old, separators=separators)
                if encoded in text:
                    text = text.replace(encoded, json.dumps(new, separators=separators), 1)
                    break
    if _json(text) != mapping:
        text = json.dumps(mapping, indent=2) + "\n"
    for path, content in ((MAP_PATH, text), (PLAN_PATH, json.dumps(plan, indent=2) + "\n")):
        target = root / path
        replacement = target.with_suffix(target.suffix + ".tmp")
        replacement.write_text(content)
        replacement.replace(target)


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=("check", "report", "record-review-retirements",
                                            "record-pr35-review-retirements"),
                        nargs="?", default="check")
    parser.add_argument("--root", type=Path, default=ROOT)
    args = parser.parse_args(argv)
    if args.command == "record-review-retirements":
        record_review_retirements(args.root)
    elif args.command == "record-pr35-review-retirements":
        record_pr35_review_retirements(args.root)
    errors, counters = _evaluate(args.root)
    print(json.dumps({"command": args.command, "valid": not errors,
                      "errors": errors, "counts": counters}, indent=2, sort_keys=True))
    return int(bool(errors))


if __name__ == "__main__":
    raise SystemExit(main())
