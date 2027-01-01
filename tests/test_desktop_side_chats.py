"""Exercise the Desktop hook, the real Codex serializer and isolated branch lifecycle."""
import asyncio
import json
from copy import deepcopy
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest

from src.desktop.conversations import ConversationError
from src.desktop.core import CoreService
from src.desktop.services import _DesktopToolRunner
from src.desktop.side_chats import SideChats
from src.discord.llm_gateway import LLMGateway, LLMServingIdentity
from src.llm.cache_session import bind_session, current_session_id
from src.llm.openai_codex import CodexChatClient
from src.llm.types import LLMResponse, ToolCall
from tests.test_desktop_engine_services import graph as graph
from tests.test_desktop_transcript import graph as journal


@pytest.fixture
def rig():
    client = CodexChatClient(None, 'gpt-5.4', reasoning_effort='high')
    client._stream_tool_request = AsyncMock(return_value=LLMResponse(
        text='A short answer', server_input_tokens=5500, cached_tokens=5120, server_output_tokens=45))
    serving = LLMServingIdentity('codex', client, 'gpt-5.4', 'high')
    gateway = NS(provider_lock=asyncio.Lock(), switching=False, inflight_requests=0,
                 subsystem_guard=None, cost_tracker=None, serving=serving)
    gateway.capture_serving_identity = lambda: gateway.serving
    gateway.call_with_tools = LLMGateway.call_with_tools.__get__(gateway)
    side = SideChats(gateway, owner='owner', authorized=lambda owner: owner == 'owner',
                     current=lambda _: True, refresh_prompt=lambda prompt, _: prompt)
    runner = object.__new__(_DesktopToolRunner)
    runner.side_chats = side
    runner._prompt_builder = NS(refresh_learned_context=lambda prompt, **kw: prompt + ' + live')
    st = NS(message=NS(_odin_source='conversation', conversation_id='c', owner_id='owner',
                       request_id='r'), _computer_serving=serving, user_id='owner',
            messages=[{'role': 'user', 'content': 'private main input'},
                      {'role': 'assistant', 'content': [{'type': 'tool_use', 'id': 'a',
                          'name': 'demo', 'input': {}}]},
                      {'role': 'user', 'content': [{'type': 'tool_result', 'tool_use_id': 'a',
                          'content': 'private tool output'}]}],
            tools=[{'name': 'demo', 'description': 'Test tool', 'input_schema': {
                'type': 'object', 'properties': {}}}], system_prompt='private system')

    def call(action='list', thread=None, cid='c', command=None, **kw):
        if thread:
            kw.update(id=thread['id'], revision=thread['revision'])
        return side.handle(command or str(uuid4()), dict(conversation_id=cid, action=action, **kw),
                           lambda _: None)

    return NS(side=side, st=st, client=client, gateway=gateway, runner=runner, call=call,
              capture=runner._request_system_provider(st))


async def settle(r):
    await asyncio.gather(*r.side.jobs, return_exceptions=False)
    return r.call()['threads'][0]


@pytest.mark.asyncio
async def test_real_codex_request_prefix_including_tools_session_overlay_and_followup(rig):
    r = rig
    with bind_session('main-session'):
        await r.gateway.call_with_tools(messages=r.st.messages, tools=r.st.tools,
            system=r.st.system_prompt, system_provider=r.capture, reasoning_effort='high')
    main = deepcopy(r.client._stream_tool_request.call_args.args[0])
    assert main['instructions'] == 'private system + live' and main['tools']
    assert main['prompt_cache_key'] == 'main-session'
    r.st.messages[-1]['content'][0]['content'] = 'edited later'
    r.st.tools.clear()
    before = deepcopy(r.st.messages)
    with bind_session('unrelated'):
        ack = r.call('ask', text='Explain that log')
        assert ack['threads'][0]['running']
        t = await settle(r)
        assert current_session_id() == 'unrelated'
    branch = r.client._stream_tool_request.call_args.args[0]
    assert dict(branch, input=branch['input'][:len(main['input'])]) == main
    assert branch['input'][-1]['content'][0]['text'] == 'Explain that log'
    assert 'private' not in json.dumps(t) and t['error'] is None
    assert t['messages'][-1]['usage'] == dict(input=5500, cached=5120, output=45)
    r.call('ask', t, text='Why?')
    t = await settle(r)
    follow = r.client._stream_tool_request.call_args.args[0]
    assert dict(follow, input=follow['input'][:-2]) == branch
    assert r.st.messages == before
    assert len(t['messages']) == 4
    assert len({m['id'] for m in t['messages']}) == 4
    assert all(m['created_at'] for m in t['messages'])
    for action in ('summarize', 'refresh'):
        with pytest.raises(ConversationError):
            r.call(action, t)
    await r.side.close()


@pytest.mark.asyncio
async def test_independent_tasks_and_stale_stop(rig):
    r = rig
    r.capture()
    started, release = asyncio.Event(), asyncio.Event()

    async def wait(body):
        started.set()
        await release.wait()
        return LLMResponse(text='done')

    r.client._stream_tool_request.side_effect = wait
    t = r.call('ask', text='first', command='one')['threads'][0]
    await asyncio.wait_for(started.wait(), 2)
    with pytest.raises(ConversationError, match='Already handled'):
        r.call('ask', text='first', command='one')
    with pytest.raises(ConversationError, match='changed'):
        r.call('stop', t, cid='different')
    with pytest.raises(ConversationError, match='Wait'):
        r.call('ask', t, text='overlap')
    r.call('ask', text='second')
    r.call('stop', t)
    with pytest.raises(ConversationError, match='changed'):
        r.call('stop', t)
    release.set()
    await asyncio.gather(*r.side.jobs, return_exceptions=True)
    b, a = r.call()['threads']
    assert a['error'] == 'Stopped.' and len(a['messages']) == 1
    assert b['messages'][-1]['text'] == 'done'
    assert all(v is None for v in b['messages'][-1]['usage'].values())
    assert 'first' not in json.dumps(b) and not r.gateway.inflight_requests
    r.call('dismiss', a)
    r.side.forget('c')
    assert r.call() == dict(available=False, threads=[])


@pytest.mark.asyncio
async def test_no_tool_execution_no_retry_no_leak_on_failure(rig):
    r = rig
    r.capture()
    r.client._stream_tool_request.return_value = LLMResponse(text='unexecuted',
        tool_calls=[ToolCall('b', 'demo', {})], stop_reason='tool_use')
    r.call('ask', text='Try this')
    t = await settle(r)
    assert 'blocked' in t['error'] and 'unexecuted' not in json.dumps(t)
    assert r.client._stream_tool_request.await_count == 1
    r.client._stream_tool_request.side_effect = RuntimeError('private provider details')
    r.call('ask', t, text='Try text instead')
    t = await settle(r)
    assert t['error'] and 'private' not in json.dumps(t)
    await r.side.close()


@pytest.mark.asyncio
async def test_pinned_branch_without_replacement_or_fallback(rig):
    r = rig
    with pytest.raises(ConversationError):
        r.call('ask', text='cold')
    r.capture()
    r.call('ask', text='Question')
    t = await settle(r)
    r.side.finished(r.st.message, 'New main answer')
    r.call('ask', t, text='Another question')
    t = await settle(r)
    assert 'New main answer' not in str(r.client._stream_tool_request.call_args)
    r.call('ask', text='A new branch')
    new = await settle(r)
    assert 'New main answer' in str(r.client._stream_tool_request.call_args)
    assert new['id'] != t['id'] and len(t['messages']) == 4
    r.gateway.serving = r.gateway.serving._replace(model='another')
    with pytest.raises(ConversationError):
        r.call('ask', t, text='No model switching')
    assert not r.call()['available']
    r.gateway.serving = r.st._computer_serving
    r.side.refresh_prompt = lambda *_: 'disabled learned content'
    r.call('ask', t, text='test')
    await asyncio.gather(*r.side.jobs)
    assert 'changed' in next(row for row in r.call()['threads'] if row['id'] == t['id'])['error']
    assert r.client._stream_tool_request.await_count == 3


def bind_reader(r, journal):
    _, _, _, transcript, cid = journal
    r.side.transcript = transcript
    r.st.message.conversation_id = cid
    r.st.tools.append({'name': 'read_conversation', 'description': 'Read current chat',
                       'input_schema': {'type': 'object', 'properties': {'limit': {'type': 'integer'}}}})
    with bind_session('pinned'):
        r.capture()
    return cid


@pytest.mark.asyncio
async def test_reopened_side_uses_only_saved_current_text_and_never_rebinds(rig, journal):
    db, _, chats, transcript, cid = journal
    rig.side.transcript = transcript
    prompts = []

    def restore(parent, owner):
        prompts.append((parent, owner))
        return 'Discuss', []

    rig.side.restore_prompt = restore
    transcript.commit(cid, 'user', 'before reset')
    with db.transaction() as conn:
        conn.execute('INSERT INTO desktop_request_context VALUES (?,?,0)', ('old', cid))
    chats.reset_context(cid, chats.get(cid)['rev'])
    transcript.commit(cid, 'assistant', 'late answer', request_id='old')
    transcript.commit(cid, 'user', 'not started', request_id='queued')
    transcript.commit(chats.create()['conversation']['id'], 'user', 'other chat')
    assert not rig.call(cid=cid)['available']
    with pytest.raises(ConversationError, match='no main messages'):
        rig.call('ask', cid=cid, text='Not yet')
    assert not rig.side.threads and not rig.side.jobs
    transcript.commit(cid, 'user', 'Pick a colour', attachments=[{'name': 'attachment secret'}])
    transcript.commit(cid, 'assistant', 'Blue.')
    assert rig.call(cid=cid)['available'] and not prompts
    assert not rig.client._stream_tool_request.await_count
    before = transcript.read_conversation(cid)
    ack = rig.call('ask', cid=cid, text='Why that colour?')
    assert ack['threads'][0]['messages'][0]['text'] == 'Why that colour?'
    await asyncio.gather(*rig.side.jobs)
    assert transcript.read_conversation(cid) == before
    t = rig.call(cid=cid)['threads'][0]
    assert t['available'] and not t['error'] and prompts == [(cid, 'owner')]
    assert not rig.side.latest
    body = rig.client._stream_tool_request.call_args.args[0]
    assert [m['content'][0]['text'] for m in body['input'][:2]] == ['Pick a colour', 'Blue.']
    assert len(body['input']) == 4 and body['input'][-1]['content'][0]['text'] == 'Why that colour?'
    assert 'attachment secret' not in str(body) and 'Blue.' not in str(t)
    transcript.commit(cid, 'assistant', 'New information')
    rig.call('ask', t, cid=cid, text='Another question')
    await asyncio.gather(*rig.side.jobs)
    follow = rig.client._stream_tool_request.call_args.args[0]
    assert dict(follow, input=follow['input'][:-2]) == body and body['prompt_cache_key']
    assert 'New information' not in str(follow)
    rig.gateway.serving = rig.gateway.serving._replace(model='different')
    state = rig.call(cid=cid)
    assert state['available'] and not state['threads'][0]['available']
    with pytest.raises(ConversationError, match='model changed'):
        rig.call('ask', state['threads'][0], cid=cid, text='Do not reroute')
    assert rig.client._stream_tool_request.await_count == 2
    await rig.side.close()


@pytest.mark.asyncio
async def test_frozen_parent_history_and_live_prefix_take_precedence(rig, journal):
    _, _, chats, transcript, parent = journal
    rig.side.transcript = transcript
    rig.side.restore_prompt = lambda *_: ('Discuss', [])
    transcript.commit(parent, 'user', 'Inherited text')
    cid = chats.create(parent_id=parent)['conversation']['id']
    transcript.commit(parent, 'assistant', 'Later sibling text')
    rig.call('ask', cid=cid, text='First')
    await asyncio.gather(*rig.side.jobs)
    body = rig.client._stream_tool_request.call_args.args[0]
    assert 'Inherited text' in str(body) and 'Later sibling text' not in str(body)
    rig.st.message.conversation_id = cid
    with bind_session('warm'):
        rig.capture()
    rig.call('ask', cid=cid, text='Second')
    await asyncio.gather(*rig.side.jobs)
    body = rig.client._stream_tool_request.call_args.args[0]
    assert body['prompt_cache_key'] == 'warm' and 'private tool output' in str(body)
    rig.side.forget(cid)
    chats.reset_context(cid, chats.get(cid)['rev'])
    assert not rig.call(cid=cid)['available']
    await rig.side.close()


@pytest.mark.asyncio
async def test_ask_before_first_main_request_on_reopen(graph):
    requests, engine, provider, transcript, cid = graph
    d = engine.deps
    side = SideChats(d.llm_gateway, owner=requests.authority.owner_id,
        transcript=transcript, restore_prompt=engine.runner.side_chat_prompt,
        authorized=d.permissions.is_owner, current=requests.context_is_current,
        refresh_prompt=engine.runner._refresh_learned_prompt)
    transcript.commit(cid, 'user', 'Pick a name')
    transcript.commit(cid, 'assistant', 'Huginn')
    requests.submit(dict(client_submission_id='later', conversation_id=cid, text='queued secret'))
    original = transcript.read_conversation(cid)
    state = side.handle('cold', dict(action='ask', conversation_id=cid, text='Which raven?'),
                        requests.conversations._row)
    assert state['available'] and state['threads'][0]['running']
    await asyncio.gather(*side.jobs)
    thread = next(iter(side.threads.values()))
    assert not thread.error and thread.messages[-1]['text'] == 'An actual guarded answer.'
    assert len(provider.calls) == 1 and not provider.judges
    call = provider.calls[0]
    assert [t['name'] for t in call['tools']] == ['read_conversation']
    assert 'Huginn' in str(call['messages']) and 'queued secret' not in str(call['messages'])
    assert call['messages'][-1]['content'] == 'Which raven?'
    assert transcript.read_conversation(cid) == original and not requests._tasks
    await side.close()


@pytest.mark.asyncio
async def test_bound_read_live_rows_preserves_cache_and_only_proposes_a_draft(rig, journal):
    r = rig
    _, _, chats, transcript, cid = journal
    other = chats.create()['conversation']['id']
    transcript.commit(other, 'user', 'sibling conversation')
    transcript.commit(cid, 'user', 'before reset')
    chats.reset_context(cid, chats.get(cid)['rev'])
    bind_reader(r, journal)
    transcript.commit(cid, 'assistant', 'arrived after capture')
    transcript.commit(cid, 'update', 'still checking')
    original = transcript.read_conversation(cid)
    responses = r.client._stream_tool_request
    responses.side_effect = [
        LLMResponse(tool_calls=[ToolCall('read1', 'read_conversation', {'limit': 10})], stop_reason='tool_use'),
        LLMResponse(text='<draft-to-main>\nCheck the backup next.\n</draft-to-main>'),
        LLMResponse(text='Follow up')]
    r.call('ask', cid=cid, text='Check the latest and tell main what to do next')
    await asyncio.gather(*r.side.jobs)
    t = r.call(cid=cid)['threads'][0]
    assert not t['error'], t
    first, second = [args.args[0] for args in responses.call_args_list]
    assert dict(second, input=second['input'][:len(first['input'])]) == first
    assert second['prompt_cache_key'] == 'pinned'
    output = second['input'][-1]
    assert output['type'] == 'function_call_output' and output['call_id'] == 'read1'
    assert 'arrived after capture' in str(output) and 'still checking' in str(output)
    for secret in ['before reset', 'sibling conversation', 'private tool output']:
        assert secret not in str(output)
    assert 'arrived after capture' not in str(t)
    assert t['messages'][-1]['draft_to_main'] and t['messages'][-1]['text'] == 'Check the backup next.'
    assert transcript.read_conversation(cid) == original
    r.call('ask', t, cid=cid, text='Other question')
    await asyncio.gather(*r.side.jobs)
    assert 'arrived after capture' not in str(responses.call_args)
    assert responses.await_count == 3
    await r.side.close()


@pytest.mark.asyncio
@pytest.mark.parametrize('bad', [
    [ToolCall('a', 'read_conversation', {'conversation_id': 'other'})],
    [ToolCall('a', 'read_conversation', {'limit': True})],
    [ToolCall('a', 'read_conversation', {'limit': 101})],
    [ToolCall('a', 'read_conversation', {}, parse_error='invalid')],
    [ToolCall('a', 'read_conversation', {}), ToolCall('b', 'demo', {})],
    [ToolCall('a', 'report_to_parent', {'message': 'send this'})]])
async def test_no_arbitrary_dispatch_or_wrong_parent(rig, journal, bad):
    r = rig
    cid = bind_reader(r, journal)
    r.client._stream_tool_request.return_value = LLMResponse(tool_calls=bad, stop_reason='tool_use')
    r.call('ask', cid=cid, text='Read main')
    await asyncio.gather(*r.side.jobs)
    assert 'blocked' in r.call(cid=cid)['threads'][0]['error']
    assert r.client._stream_tool_request.await_count == 1
    await r.side.close()


@pytest.mark.asyncio
async def test_only_one_read_and_no_draft_from_normal_summary(rig, journal):
    r = rig
    cid = bind_reader(r, journal)
    read = LLMResponse(tool_calls=[ToolCall('a', 'read_conversation', {'limit': None})])
    r.client._stream_tool_request.side_effect = [read, read, LLMResponse(text='Summary only.')]
    r.call('ask', cid=cid, text='Catch up')
    await asyncio.gather(*r.side.jobs)
    t = r.call(cid=cid)['threads'][0]
    assert 'blocked' in t['error'] and r.client._stream_tool_request.await_count == 2
    r.call('ask', t, cid=cid, text='Just summarize')
    await asyncio.gather(*r.side.jobs)
    assert not r.call(cid=cid)['threads'][0]['messages'][-1].get('draft_to_main')
    await r.side.close()


@pytest.mark.parametrize('bad', [dict(action='invented'), dict(action='list', text='x'),
    dict(action='ask', text=' '), dict(action='ask', text='x' * 16001),
    dict(action='ask', text='x', system='replace prompt'), dict(action='stop'),
    dict(action='stop', id='abc', revision=True), dict(action='ask', text='x', revision=1)])
def test_invalid_requests(rig, bad):
    with pytest.raises(ConversationError):
        rig.call(**bad)
    assert not rig.side.jobs


@pytest.mark.asyncio
async def test_real_desktop_turn_and_dispatch_no_main_transcript_or_receipt(graph):
    requests, engine, provider, transcript, cid = graph
    d = engine.deps
    side = SideChats(d.llm_gateway, owner=requests.authority.owner_id,
        transcript=transcript,
        authorized=d.permissions.is_owner, current=requests.context_is_current,
        refresh_prompt=engine.runner._refresh_learned_prompt)
    engine.runner.side_chats = side
    requests.submit(dict(client_submission_id='main', conversation_id=cid, text='Say something brief'))
    await requests.after_commit()
    await asyncio.gather(*requests._tasks)
    original = transcript.read_conversation(cid)
    assert original[-1]['text'] == 'An actual guarded answer.'
    provider.responses.append(LLMResponse(text='An unrelated side answer.'))
    core = object.__new__(CoreService)
    core.side_chats, core.conversations = side, requests.conversations
    core.authority, core.permissions = requests.authority, d.permissions
    core.lifetime, core.management, core._serial = NS(admitting=True), None, asyncio.Lock()
    core.capabilities = ['side.chat']
    core.commands = NS(check=lambda *_: None)
    connection = NS(owner_context=d.permissions.get_request_owner())
    result = await core.dispatch(connection, dict(id='branch', method='side.chat',
        params=dict(action='ask', conversation_id=cid, text='Unrelated question')))
    assert result['ok'], result
    await asyncio.gather(*side.jobs)
    branch = next(iter(side.threads.values()))
    assert not branch.error and branch.messages[-1]['text'] == 'An unrelated side answer.'
    assert provider.calls[-1]['system'] == provider.calls[0]['system']
    assert provider.calls[-1]['tools'] == provider.calls[0]['tools']
    assert any(t['name'] == 'read_conversation' for t in provider.calls[-1]['tools'])
    assert provider.calls[-1]['messages'][-3]['content'] == original[-1]['text']
    assert transcript.read_conversation(cid) == original
    await core._after_command_commit('conversations.reset_context', {'id': cid}, {'ok': True})
    assert not side.latest and not side.threads
    await side.close()
