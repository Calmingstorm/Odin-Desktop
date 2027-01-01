"""Owner-facing projection of an admitted agent, never another chat or model input.

Only accepted text blocks, tool exchanges and structurally identified corrections
belong here. Never serialize the manager, system reminders, replay metadata,
reasoning, image/audio blocks, or a provider's raw response.
"""
from __future__ import annotations

import json

from ..llm.secret_scrubber import scrub_output_secrets
from ..llm.tool_history import content_text
from ..storage_redaction import _deep_scrub_strings, _scrub_tool_input_for_storage
from .tool_activity import activity_label


def _text(value, limit=4000):
    if not isinstance(value, str):
        return ""
    # Scrub before shortening. Large untrusted blocks must not stall a Work read.
    if len(value) > 256_000:
        return "[Large block omitted]"
    value = scrub_output_secrets(str(value)).encode("utf-8", "replace").decode()
    return value if len(value) <= limit else value[:limit] + "… [shortened]"


def _inputs(tool, args):
    try:
        cleaned = _deep_scrub_strings(_scrub_tool_input_for_storage(tool, args))
        return _text(json.dumps(cleaned, ensure_ascii=False, indent=2), 3000)
    except (TypeError, ValueError, RecursionError):
        return "[Arguments unavailable]"


def _panel_steers(db, record):
    # Both send_to_agent and the operator use the same control path. Attribute
    # only accepted operator receipts for this exact work generation to 'You'.
    if not db.execute("SELECT 1 FROM sqlite_master WHERE name='desktop_controls'").fetchone():
        return {}
    rows = db.execute("""SELECT json_extract(response,'$.result.sequence'),
            json_extract(binding,'$[2].text'),created_at FROM desktop_controls
        WHERE kind='control' AND conversation_id=? AND request_id=? AND generation=?
          AND json_extract(binding,'$[2].id')=? AND json_extract(binding,'$[2].from_panel')=1
          AND json_extract(response,'$.result.disposition')='queued'
        ORDER BY created_at DESC LIMIT 120""", (record["conversation_id"], record["request_id"],
                                               record["generation"], record["id"]))
    return {seq: {"kind": "steer", "sequence": seq, "text": _text(text), "at": at}
            for seq, text, at in rows if type(seq) is int}


def agent_preview(item):
    """One short line for the list, generated only for a local owner read."""
    for value in (getattr(item, "error", None), getattr(item, "result", None)):
        if value:
            return _text(value, 180)
    for msg in reversed(getattr(item, "messages", [])[-8:]):
        if msg.get("role") != "assistant":
            continue
        blocks = msg.get("content")
        if isinstance(blocks, list):
            for block in reversed(blocks):
                if isinstance(block, dict) and block.get("type") == "tool_use":
                    args = block.get("input")
                    name = block.get("name")
                    if isinstance(args, dict) and isinstance(name, str):
                        if name == "report_to_parent":
                            return _text(args.get("message"), 180)
                        if getattr(item, "phase", "") == "executing_tool":
                            return _text(activity_label(name, args), 180)
        if text := content_text(blocks):
            return _text(text, 180)
        break
    return _text(getattr(item, "goal", ""), 180)


def agent_thread(db, record, item):
    """Read the most recent bounded window. No draining inboxes or re-dispatch."""
    steers = _panel_steers(db, record)
    messages = getattr(item, "messages", [])
    rows = []
    results = {}
    clipped = len(messages) > 160
    # Tool cycles settle a whole batch together. An unmatched call may still
    # be waiting for dispatch; never call it successful or even started.
    budget = 96_000
    sent_back = False
    for msg in reversed(messages[-160:]):
        role, blocks = msg.get("role"), msg.get("content")
        # Walking backwards, the check belongs to the immediately preceding answer.
        rejected = sent_back
        sent_back = role == "user" and msg.get("provenance") == "agent_completion_classifier"
        if sent_back:
            continue
        if role == "user" and msg.get("provenance") == "agent_parent":
            seq = msg.get("sequence")
            batch = [steers.pop(seq, None) or {"kind": "parent", "sequence": seq,
                     "text": _text(content_text(blocks).removeprefix("[Message from parent] "))}]
        elif role == "user" and isinstance(blocks, list):
            for block in blocks:
                if isinstance(block, dict) and block.get("type") == "tool_result":
                    results[block.get("tool_use_id")] = block
            continue
        elif role == "assistant":
            batch = []
            if text := content_text(blocks):
                batch.append({"kind": "update", "text": _text(text, 8000)})
                if rejected:
                    batch[-1]["sent_back"] = True
            if isinstance(blocks, list) and len(blocks) > 120:
                blocks = blocks[-120:]
                clipped = True
            for block in blocks if isinstance(blocks, list) else ():
                if not isinstance(block, dict) or block.get("type") != "tool_use":
                    continue
                name, args = block.get("name"), block.get("input")
                if not isinstance(name, str) or not isinstance(args, dict):
                    continue
                result = results.pop(block.get("id"), None)
                status = "pending"
                if result:
                    status = ("outcome_unknown" if result.get("uncertain_outcome") else
                              result.get("status") or
                              ("failed" if result.get("is_error") else "succeeded"))
                call = {"kind": "call", "id": _text(block.get("id"), 180),
                        "tool": _text(name, 180), "summary": _text(activity_label(name, args), 180),
                        "arguments": _inputs(name, args), "status": _text(status, 64),
                        "output": _text(result.get("content"), 6000) if result else ""}
                batch.append(call)
                if name == "report_to_parent" and status == "succeeded" and args.get("message"):
                    batch.append({"kind": "report", "text": _text(args["message"])})
        else:
            continue
        for row in reversed(batch):
            budget -= len(json.dumps(row))
            if budget < 0 or len(rows) >= 120:
                clipped = True
                break
            rows.append(row)
        if budget < 0 or len(rows) >= 120:
            clipped = True
            break
    rows.reverse()
    last = getattr(item, "last_consumed_sequence", 0)
    pending = []
    pending_budget = 48_000
    for seq in sorted(steers, reverse=True):
        pending_budget -= len(json.dumps(steers[seq]))
        if seq <= last or pending_budget < 0:
            clipped = True
            break
        pending.append(dict(steers[seq], queued=True))
    result = _text(getattr(item, "result", ""), 32000)
    if (result and rows and rows[-1]["kind"] == "update" and not rows[-1].get("sent_back")
            and rows[-1]["text"] == _text(item.result, 8000)):
        rows.pop()
    rows.extend(reversed(pending))
    if result:
        rows.append({"kind": "result", "text": result, "at": getattr(item, "ended_at", None)})
    if error := _text(getattr(item, "error", "")):
        rows.append({"kind": "error", "text": error})
    return {"goal": _text(getattr(item, "goal", ""), 16000), "rows": rows,
            "partial": clipped, "preview": agent_preview(item)}
