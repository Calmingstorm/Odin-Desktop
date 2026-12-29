"""A shared disk write must not share conversation delivery authority."""

import asyncio

from tests import test_desktop_engine_services

graph = test_desktop_engine_services.graph


async def test_shared_append_projects_both_requests_to_their_own_outboxes(graph, monkeypatch):
    requests, engine, _, _, first = graph
    other = requests.conversations.create()["conversation"]["id"]
    requests.delivery.assert_context = requests.assert_delivery_context
    audit = engine.deps.audit
    batches = []
    write = audit._write_batch

    def record(items):
        batches.append(len(items))
        return write(items)

    monkeypatch.setattr(audit, "_write_batch", record)

    async def report(cid):
        message = requests._register_background("task", cid, "report", cid,
                                                requests.authority.owner_id)
        async with requests.background_execution(message):
            for kind in ("tool_start", "tool_end"):
                await audit.log_event(event_type=kind, action="parse_time", channel_id=cid,
                                      metadata={"turn_id": message.request_id, "call_id": cid})
        return message.request_id

    ids = await asyncio.gather(report(first), report(other))
    assert batches == [2, 2]
    for cid, rid in zip((first, other), ids, strict=True):
        tools = requests._snapshot_tools(cid, {"desktop_delivery_outbox"})
        assert list(tools) == [rid]
        assert tools[rid][0]["invocation_id"] == cid
        assert tools[rid][0]["outcome"] == "success"
