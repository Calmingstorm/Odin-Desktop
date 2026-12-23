"""Operation-specific fields must not become mandatory dummy action arguments."""


from src.llm.openai_codex import CodexChatClient
from src.tools.defs.computer import computer_definitions


def test_computer_schema_uses_closed_strict_wrapper_without_changing_canonical_contract():
    tools = computer_definitions()
    converted = CodexChatClient._convert_tools(tools)
    assert len(converted) == 3
    assert all(tool["strict"] is True for tool in converted)
    action = next(tool for tool in converted if tool["name"] == "computer_act")
    assert "anyOf" not in action["parameters"]
    assert action["parameters"]["additionalProperties"] is False
    branches = action["parameters"]["properties"]["payload"]["anyOf"]
    assert len(branches) == 20
    for operation, target in (("activate_window", "window_choice"), ("open_app", "desktop_id")):
        branch, = (b for b in branches if b["properties"]["operation"]["const"] == operation)
        assert branch["additionalProperties"] is False
        assert set(branch["required"]) == set(branch["properties"]) == {
            "session_id", "action_id", "observation_id", "operation", "generation",
            "consent_generation", "source_id", "source_revision", "expect", target,
        }
    assert tools == computer_definitions()  # request-local lowering only


