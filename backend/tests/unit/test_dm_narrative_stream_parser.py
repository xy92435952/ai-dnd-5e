import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from services.dm_narrative_stream_parser import NarrativeStreamParser
from services.graphs import dm_agent_nodes
from services.graphs.dm_agent_runtime import wrap_final_state


def test_reads_split_utf8_fence_keys_escapes_and_closing_quote():
    narrative = '“看！ ”「开门。」你看见\\和"。\n\t中字🗝末尾'
    text = ' \n```json\n' + json.dumps({
        'action_type': 'dialogue',
        'narrative': narrative,
        'skill_whispers': [{'content': 'HIDDEN。'}],
        'state_delta': {'narrative': 'ALSO HIDDEN。'},
    }, ensure_ascii=True) + '\n```'
    # Mix escaped UTF-16 and raw UTF-8. Every character/escape can cross chunks.
    text = text.replace('\\u770b', '看', 1)
    parser = NarrativeStreamParser()
    beats = [beat for byte in text.encode() for beat in parser.feed(bytes([byte]))]
    assert [beat.beat_index for beat in beats] == list(range(len(beats)))
    assert beats[-1].narrative_so_far == narrative
    assert ''.join(beat.delta_text for beat in beats) == narrative
    assert any(beat.delta_text.endswith('。」') for beat in beats)
    assert 'HIDDEN' not in beats[-1].narrative_so_far


def test_emits_a_complete_sentence_before_the_json_completes():
    parser = NarrativeStreamParser()
    first, = parser.feed('{"unrelated":{"narrative":"藏起来。"},"narrative":"你走近石门。')
    assert (first.beat_index, first.delta_text) == (0, '你走近石门。')
    assert parser.feed('很短，') == []
    second, = parser.feed('远处传来声音……')
    assert second.delta_text == '很短，远处传来声音……'
    third, = parser.feed('深' * 56 + '——')
    assert third.delta_text.endswith('——')
    last, = parser.feed('还有风声","note":"不应输出。"')
    assert last.delta_text == '还有风声'
    assert parser.feed('"}') == []


def test_english_sentence_stops_preserve_decimal_points():
    parser = NarrativeStreamParser()
    beats = parser.feed('{"narrative":"It is 2.5 feet away. The lock is intact."}')
    assert [beat.delta_text for beat in beats] == ['It is 2.5 feet away.', ' The lock is intact.']


@pytest.mark.parametrize('raw', [
    '不是 JSON {"narrative":"不能播。"}',
    '[{"narrative":"不能播。"}]',
    '{"x":not_json,"narrative":"不能播。"}',
    '{"narrative":{ "text":"不能播。" }}',
    '{"x":{"state_delta":{"narrative":"不能播。"}}}',
    r'{"narrative":"bad \u123X 不能播。"}',
])
def test_invalid_or_nested_text_is_not_published(raw):
    assert NarrativeStreamParser().feed(raw) == []


@pytest.mark.asyncio
@pytest.mark.parametrize('stream_supported', [True, False])
async def test_explore_dm_preserves_full_model_output_and_falls_back(monkeypatch, stream_supported):
    candidate = {'skill': 'perception', 'dc': 12, 'content': '隐藏线索'}
    raw = json.dumps({'action_type': 'dialogue', 'narrative': '你听见脚步。又近了一些。',
                      'skill_whispers': [candidate]}, ensure_ascii=False)
    callback = AsyncMock()
    fallback = AsyncMock(return_value=SimpleNamespace(content=raw))
    first_end = raw.index('。') + 1

    async def astream(_):
        yield SimpleNamespace(content=raw[:first_end])
        assert callback.await_count == 1
        yield SimpleNamespace(content=[{'type': 'text', 'text': raw[first_end:]}])

    model = SimpleNamespace(ainvoke=fallback)
    if stream_supported:
        model.astream = astream
    monkeypatch.setattr(dm_agent_nodes, 'get_llm', lambda **_: model)
    monkeypatch.setattr(dm_agent_nodes, 'build_explore_system', lambda _: 'system')
    monkeypatch.setattr(dm_agent_nodes, 'build_explore_user_content', lambda _: 'user')
    token = dm_agent_nodes.narrative_beat_callback.set(callback)
    try:
        assert await dm_agent_nodes.explore_dm({}) == {'llm_output': raw}
    finally:
        dm_agent_nodes.narrative_beat_callback.reset(token)
    assert fallback.await_count == (0 if stream_supported else 1)
    assert callback.await_count == (2 if stream_supported else 0)
    wrapped = wrap_final_state({'result': json.loads(raw)})
    assert json.loads(wrapped['result'])['skill_whispers'] == [candidate]


@pytest.mark.asyncio
async def test_stream_callback_reaches_the_real_graph_without_a_draft_checkpoint(monkeypatch):
    from langchain_core.messages import AIMessage

    from services import input_guard
    from services.graphs import dm_agent
    from services.langgraph_client import LangGraphClient

    callback = AsyncMock()
    checkpoint = AsyncMock(side_effect=AssertionError('A draft must not enter the durable checkpointer'))
    raw = '{"action_type":"investigation","narrative":"门仍然锁着。","needs_check":{"required":false},"state_delta":{}}'

    async def model(messages):
        assert '之前看见过这扇门。' in messages[-1].content
        yield SimpleNamespace(content=raw)

    monkeypatch.setattr(dm_agent, 'get_memory_saver', checkpoint)
    monkeypatch.setattr(input_guard, 'classify_player_input', AsyncMock(return_value={'verdict': 'ok', 'refusal': ''}))
    monkeypatch.setattr(dm_agent_nodes, 'get_llm', lambda **_: SimpleNamespace(astream=model))
    result = await LangGraphClient().call_dm_agent_stream(
        player_action='Inspect', game_state='{}', module_context='The door',
        on_narrative_beat=callback, committed_history=[AIMessage(content='之前看见过这扇门。')],
    )
    assert result['success'] and result['narrative'] == '门仍然锁着。'
    assert callback.await_args.args[0].delta_text == '门仍然锁着。'
    checkpoint.assert_not_awaited()
