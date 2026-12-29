"""A later chunk cannot release a call from a refused or failed completion."""

import pytest

from src.llm.errors import LLMRequestError, LLMTransportError, is_content_refusal
from src.llm.openai_compatible import OpenAICompatibleClient
from tests.test_compatible_streaming import Response, event, install, sse

CALL = {"index": 0, "id": "c1", "function": {"name": "lookup", "arguments": "{}"}}
START = event({"tool_calls": [CALL]}, finish="tool_calls")


def client_for(response):
    client = OpenAICompatibleClient("test", "model", max_retries=1)
    client.retry_base_delay = client.retry_max_delay = 0
    return client, install(client, [response, response])


@pytest.mark.parametrize("terminal,code", [
    (event(finish="content_filter"), "content_filter"),
    (event({"refusal": "No."}), "refusal"),
    (event({"refusal": "No.", "tool_calls": [CALL]}, finish="tool_calls"), "refusal"),
    ({"code": "content_policy_violation", "message": "No.", "choices": []},
     "content_policy_violation"),
    ({"type": "refusal", "choices": []}, "refusal"),
    ({"type": "response.refusal.delta", "delta": "No"}, "refusal"),
    ({"type": "response.refusal.done", "refusal": "No"}, "refusal"),
    (event(finish="refusal"), "refusal"),
])
async def test_refusal_outlives_an_apparent_success(terminal, code):
    client, sent = client_for(Response(sse([START, terminal, event(finish="stop")])))
    with pytest.raises(LLMRequestError) as error:
        await client.chat_with_tools([], "", [], allow_empty_reply=True)
    assert is_content_refusal(error.value) and error.value.code == code
    assert len(sent) == 1 and client.breaker.state == "closed"


@pytest.mark.parametrize("frame", [
    b'event: response.refusal.done\ndata: {"refusal":"No"}\n\n',
    b'event: response.refusal.delta\ndata: {"delta":"No"}\n\n',
])
async def test_named_refusal_needs_no_redundant_json_type(frame):
    client, sent = client_for(Response(sse([START], done=False) + frame + sse([])))
    with pytest.raises(LLMRequestError) as error:
        await client.chat_with_tools([], "", [])
    assert is_content_refusal(error.value) and len(sent) == 1


@pytest.mark.parametrize("terminal", [
    {"type": "response.failed", "response": {"error": {"code": "server_error"}}},
    {"type": "error", "code": "server_error", "choices": []},
    {"response": {"status": "failed"}},
    {"response": {"error": {"code": "server_error"}}},
    {"status": "failed", "choices": []},
    {"type": "failed", "choices": []},
    {"code": "server_error", "choices": []},
    {"code": "rate_limit_exceeded", "message": "Too many requests", "choices": []},
    {"code": "vendor_unavailable", "message": "Not ready", "choices": []},
    event(finish="failed"),
])
async def test_failure_discards_the_call_on_each_attempt(terminal):
    client, sent = client_for(Response(sse([START, terminal, event(finish="stop")])))
    with pytest.raises(LLMTransportError, match="discarded_tool_argument_chars=2"):
        await client.chat_with_tools([], "", [])
    assert len(sent) == 2


@pytest.mark.parametrize("terminal,code", [
    (event({"refusal": "No."}), "refusal"),
    (event(finish="content_filter"), "content_filter"),
])
@pytest.mark.parametrize("ending", ["eof", "disconnect", "broken_frame"])
async def test_refusal_needs_no_done_marker(terminal, code, ending):
    wire = sse([START, terminal], done=False)
    if ending == "broken_frame":
        wire += b"data: {\n\n"
    failure = TimeoutError() if ending == "disconnect" else None
    client, sent = client_for(Response(wire, failure=failure))
    with pytest.raises(LLMRequestError) as error:
        await client.chat_with_tools([], "", [])
    assert error.value.code == code and len(sent) == 1


@pytest.mark.parametrize("ending", ["done", "disconnect", "broken_frame"])
async def test_filter_freezes_partial_text_but_keeps_accounting(ending):
    stream = [START, event({"content": "partial"}, finish="content_filter"),
              event({"content": "late"}, finish="stop"), START,
              {"choices": [], "usage": {"prompt_tokens": 80, "completion_tokens": 7}}]
    wire = sse(stream, done=ending == "done")
    if ending == "broken_frame":
        wire += b"data: {\n\n"
    failure = TimeoutError() if ending == "disconnect" else None
    client, sent = client_for(Response(wire, failure=failure))
    reply = await client.chat_with_tools([], "", [])
    assert (reply.stop_reason, reply.text, reply.tool_calls) == ("incomplete", "partial", [])
    assert (reply.server_input_tokens, reply.server_output_tokens) == (80, 7)
    assert len(sent) == 1


async def test_only_selected_choice_can_refuse_and_usage_is_not_an_error():
    other = {"index": 1, "delta": {"refusal": "No."}, "finish_reason": "content_filter"}
    client, sent = client_for(Response(sse([
        START, {"choices": [other]}, {"choices": [], "usage": {"completion_tokens": 7}},
    ])))
    reply = await client.chat_with_tools([], "", [])
    assert [call.name for call in reply.tool_calls] == ["lookup"]
    assert reply.server_output_tokens == 7 and len(sent) == 1
