"""Identity reconciliation through real controller/store, without desktop input."""

from dataclasses import replace

import pytest

from tests.test_computer_sequences_r19 import plan, rig


def field(handle="original"):
    return {
        "handle": handle,
        "parent": "parent-" + handle,
        "node_identity": "native-widget",
        "root_identity": "native-window",
        "ancestor_identity": "native-lineage",
        "role": "text",
        "name": "Colour",
        "text": "#ffffff",
        "focused": True,
        "text_readable": True,
        "text_complete": True,
        "bounds": {"x": 100, "y": 60, "width": 80, "height": 20},
        "bounds_space": "source",
        "states": [1, 2, 3],
        "capabilities": ["focus", "set_text", "replace_field"],
    }


def replacement(target="original"):
    return {
        "action_id": "replace",
        "operation": "replace_field",
        "target": target,
        "text": "#123456",
        "expect": {"type": "field_text_equals", "target": target, "text": "#123456"},
    }


async def deliver_fields(c, b, ctx, binding):
    capture = b.observe
    state = {"nodes": [field()], "serial": 0}

    async def observe(**kwargs):
        state["serial"] += 1
        nodes = tuple(
            node
            | {"handle": f"handle-{state['serial']}-{i}", "parent": f"parent-{state['serial']}"}
            for i, node in enumerate(state["nodes"])
        )
        return replace(await capture(**kwargs), accessibility=nodes)

    b.observe = observe
    result = await c.observe(ctx, {"session_id": binding["session_id"], "generation": 1})
    obs = c._live[binding["session_id"]].observations[result["observation_id"]]
    await c.validate_observation_delivery(ctx, obs.frame_metadata, obs.image_sha256)
    binding["observation_id"] = obs.observation_id
    return state, result["accessible_targets"][0]["handle"]


def no_adoption(payload):
    return {"status": "executed", "injected": True, "released": True}


@pytest.mark.parametrize("sequence", [False, True])
async def test_exact_source_lifecycle_gate_precedes_identity_dispatch(
    tmp_path, monkeypatch, sequence
):
    async with rig(tmp_path, monkeypatch) as (c, b, ctx, binding, pixels):
        _, target = await deliver_fields(c, b, ctx, binding)
        b.source = replace(b.source, source_revision=2)
        request = plan(binding, replacement(target)) if sequence else binding | replacement(target)
        result = await c.act(ctx, request)
        assert result["reason"] == (
            "sequence_target_changed" if sequence else "x11_recovery_view_required"
        )
        assert b.calls == []
        if not sequence:
            assert result["next_observation"]["source"]["source_revision"] == 2
            assert result["execution"]["injected"] is False


