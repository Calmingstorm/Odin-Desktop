"""Odin 4.41.0's tests/test_agent_parent_activity.py:
the cases his 4.37.0 to 4.41.0 changed or added.
"""

import pytest

from src.agents.manager import AgentManager, AgentState
from tests.test_agent_transcript_contract import agent


def registry():
    manager = AgentManager()
    parent = agent()
    manager._agents[parent.id] = parent
    return manager, parent


@pytest.mark.parametrize("state", [AgentState.FAILED, AgentState.KILLED, AgentState.TIMEOUT])
def test_a_message_to_an_ended_agent_names_its_status_and_the_next_step(state):
    manager, parent = registry()
    parent.transition(state)
    parent.ended_at = None  # the end time is not known
    refusal = manager.send(parent.id, "too late")
    assert f"({parent.label}) ended (status: {parent.status})." in refusal
    assert "get_agent_results" in refusal and "spawn_agent" in refusal
    assert parent._inbox.empty()


def test_a_message_to_a_label_says_that_ids_are_needed():
    """#771: running agents were addressed by their label and only "not found" came back."""
    manager, parent = registry()
    parent.label = "reviewer"
    assert manager.send(parent.label, "hello") == (
        f"Error: Agent '{parent.label}' not found. Use the agent ID returned by spawn_agent or "
        "shown by list_agents; labels are not accepted. Ended agents normally leave the live "
        "registry after about five minutes. If you have a previously valid ID, try "
        "get_agent_results for its retained result."
    )
    assert parent._inbox.empty()
