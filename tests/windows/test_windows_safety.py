"""Native Windows governor tests. Commands are classified, never executed."""

import sys

import pytest

from src.tools.executor import ToolExecutor
from tests.test_desktop_windows_safety import (  # noqa: F401
    _executor,
    test_direct_local_address_validation_route,
    test_lease_address_wins_registry,
    test_local_decision_matches_odin,
    test_local_route_retains_settings_stats_and_admin_warning,
    test_only_local_windows_uses_the_variant_reader,
    test_remote_target_alias_spelled_localhost_is_remote,
    test_remote_unknown_and_disabled_routes,
    test_windows_routes_share_odins_reader,
)
from tests.test_windows_host_safety import (  # noqa: F401
    test_a_command_inside_an_expression_is_found,
    test_a_command_is_found_wherever_it_can_stand,
    test_a_downloaded_script_that_is_not_run,
    test_a_downloaded_script_that_is_run,
    test_a_folder_below_a_root,
    test_a_here_string_is_text,
    test_a_here_string_without_an_end_cant_be_read,
    test_a_root_behind_other_launchers,
    test_a_script_in_another_language_is_rated_as_on_linux,
    test_an_unconditional_force_push_has_no_override,
    test_changing_an_account,
    test_cmd_gets_its_words_with_their_quotes,
    test_cmd_with_its_command_attached,
    test_commands_inside_other_text,
    test_credential_stores_by_registry_and_by_cmd,
    test_critical,
    test_download_and_launch_with_the_other_block_off,
    test_encoded_wrapper,
    test_exfiltration,
    test_forms_that_change_nothing,
    test_high,
    test_icm_is_invoke_command,
    test_medium,
    test_msiexec_options_with_a_dash,
    test_odin_desktops_own_secret_store,
    test_other_spellings_of_a_root,
    test_package_removal_by_its_other_names,
    test_paths_beside_that_store,
    test_safe_data,
    test_sensitive_folder_and_literal_data,
    test_services_accounts_and_packages,
    test_sql_text_is_rated_as_on_linux,
    test_starting_a_service,
    test_text_powershell_would_refuse_is_critical,
    test_the_block_settings_apply_as_everywhere,
    test_the_same_words_as_plain_text,
    test_the_same_words_where_they_do_nothing,
    test_typed_text_that_is_no_command_is_rated_as_on_linux,
    test_uploads_stay_refused_with_the_other_block_off,
    test_what_cant_be_read_is_critical,
    test_what_cmds_own_words_run,
    test_what_stands_behind_a_bracket_belongs_to_the_same_command,
)

pytestmark = pytest.mark.skipif(sys.platform != "win32", reason="native Windows routing")


def test_native_decorator_executes_local_variant_and_remote_original():
    assert ToolExecutor._govern_command.windows_target == (
        "src.desktop.platform.windows_safety:govern_command")
    executor = _executor()
    assert not executor._govern_command("Stop-Computer", "lab")[0]
    target = executor.host_registry.get("lab")
    target.address = "192.0.2.1"
    assert executor._govern_command("Stop-Computer", "lab") == (True, "", "")
    target.os = "windows"
    assert not executor._govern_command("Stop-Computer", "lab")[0]
    assert executor._govern_command("it's done", "lab", kind="input") == (True, "", "")
    assert executor._govern_command("Stop-Computer", "lab", kind="script") == (True, "", "")
