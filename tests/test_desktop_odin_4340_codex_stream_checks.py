"""Odin 4.32.0 (PR #823, #800 review) on Desktop: the Codex stream's fail-closed checks.

Odin proves these rules through his chat, agent and loop harnesses
(tests/test_model_agnostic_failures.py), whose cases build his Discord bot and run elsewhere in
Desktop only in part. These pin the same rules at the helpers themselves: a line that is not UTF-8
counts as malformed and can never carry a call; an index must be a non-negative integer; a call's
done item must be final with text arguments and its own identity; a completion's output must
account for every streamed call; and only a final, well-formed completion releases calls.
"""
from src.llm.openai_codex import (
    _call_done_ok,
    _completion_settles_calls,
    _item_frame_ok,
    _output_index,
    _SSEDataDecoder,
    _streamed_calls_match,
    _text_block_ok,
)

CALL = {"type": "function_call", "call_id": "c1", "name": "run_command", "arguments": "{}",
        "status": "completed"}


def test_a_line_that_is_not_utf8_is_malformed_and_reads_with_replacements():
    sse = _SSEDataDecoder()
    assert sse.feed(b'data: {"type": "response.output_text.delta", "delta": "\xff"}\n') == {
        "type": "response.output_text.delta", "delta": "�"}
    assert sse.malformed == 1
    # A clean line after it is read as before and adds nothing.
    assert sse.feed(b'data: {"type": "ok"}\n') == {"type": "ok"}
    assert sse.malformed == 1


def test_an_output_index_is_an_integer_or_nothing():
    assert _output_index({}) == 0
    assert _output_index({"output_index": 2}) == 2
    assert _output_index({"output_index": True}) is None
    assert _output_index({"output_index": "1"}) is None


def test_a_done_call_item_must_be_final_text_and_its_own_call():
    assert not _call_done_ok({**CALL, "status": "in_progress"}, None)
    assert not _call_done_ok({**CALL, "arguments": {"cmd": "ls"}}, None)
    assert _call_done_ok(CALL, None)
    assert not _call_done_ok({"status": "completed"}, None)  # no open call, no identity
    pending = {"call_id": "c1", "name": "run_command"}
    assert _call_done_ok({"arguments": "{}"}, pending)
    assert not _call_done_ok({"call_id": "c2", "arguments": "{}"}, pending)


def test_an_item_frame_needs_a_usable_index_and_readable_content():
    assert not _item_frame_ok({"output_index": -1}, {"type": "message"})
    assert not _item_frame_ok({"output_index": 0}, {"type": "message", "content": "text"})
    assert _item_frame_ok({"output_index": 0}, {"type": "message",
                                                "content": [{"type": "output_text", "text": "ok"}]})
    assert not _text_block_ok("text") and not _text_block_ok({"type": "output_text", "text": 1})


def test_the_final_output_accounts_for_every_streamed_call():
    streamed = {"c1": (0, "run_command", "{}")}
    assert _streamed_calls_match({"output": [CALL]}, streamed)
    assert _streamed_calls_match({}, streamed)  # no list: the streamed calls stand
    assert not _streamed_calls_match({"output": [{**CALL, "arguments": None}]}, streamed)
    assert not _streamed_calls_match({"output": [CALL, CALL]}, streamed)  # one call id each
    assert not _streamed_calls_match({"output": [{**CALL, "call_id": "c2"}]}, streamed)
    assert not _streamed_calls_match({"output": [{**CALL, "name": "other"}]}, streamed)
    assert not _streamed_calls_match({"output": [{**CALL, "arguments": '{"x": 1}'}]}, streamed)


def test_only_a_final_well_formed_completion_releases_calls():
    assert _completion_settles_calls({"output": [CALL]})
    assert not _completion_settles_calls({"status": "incomplete", "output": [CALL]})
    assert not _completion_settles_calls({"output": ["not an item"]})
    assert not _completion_settles_calls({"output": [{"type": "message", "content": [1]}]})
    assert not _completion_settles_calls({"output": [{**CALL, "call_id": " "}]})
