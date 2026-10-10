import asyncio
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from services.graphs import module_parser as parser
from services.graphs.module_parser_helpers import _merge_module_partials
from services.module_art_plan import plan_assets


@pytest.mark.asyncio
@pytest.mark.parametrize('raw', ['{}', '[]', '{"name":"Empty"}', '{"scenes":["Invalid"]}', '{"scenes": ['])
async def test_invalid_extraction_never_becomes_success(raw, monkeypatch):
    monkeypatch.setattr(parser, '_call_extract_llm', AsyncMock(return_value=raw))
    chunks = AsyncMock()
    monkeypatch.setattr(parser, '_call_chunks_llm', chunks)
    with pytest.raises(ValueError, match='模组解析失败'):
        await parser.run_module_parser('A submitted module')
    chunks.assert_not_awaited()


@pytest.mark.asyncio
async def test_truncated_completion_is_rejected(monkeypatch):
    llm = SimpleNamespace(ainvoke=AsyncMock(return_value=SimpleNamespace(
        content='{"scenes":[', response_metadata={'finish_reason':'length'})))
    monkeypatch.setattr(parser, 'get_llm', lambda **kwargs: llm)
    with pytest.raises(ValueError, match='截断'):
        await parser._call_extract_llm('A large module')


@pytest.mark.asyncio
async def test_homebrew_monster_without_cr_preserves_explicit_stats():
    monster = {'name':'Unrated undead', 'cr':None, 'hp':58, 'xp':1100, 'ac':15,
        'ability_scores':{'str':11,'dex':13,'con':16,'int':18,'wis':15,'cha':16},
        'actions':[{'name':'Touch','type':'melee_attack','attack_bonus':6,'damage_dice':'3d6+4'}]}
    result = await parser.validate_and_fill({'llm_extract_output':json.dumps({'monsters':[monster]})})
    assert result['error'] == ''
    stored = result['module_data']['monsters'][0]
    for field in ('cr','hp','xp','ac','ability_scores','actions'):
        assert stored[field] == monster[field]


@pytest.mark.asyncio
@pytest.mark.parametrize('scores', [None, {'str': None}, {'str': None, 'dex': 13, 'int': 18}])
async def test_missing_ability_values_can_supply_legacy_default_actions(scores):
    source = {'name': 'Unrated creature', 'cr': None, 'hp': None, 'ability_scores': scores, 'actions': None}
    result = await parser.validate_and_fill({'llm_extract_output': json.dumps({'monsters': [source]})})
    assert result['error'] == ''
    stored = result['module_data']['monsters'][0]
    assert stored['cr'] is None and stored['hp'] is None
    assert stored['actions'][0]['attack_bonus'] == 2
    assert all(isinstance(stored['ability_scores'][key], int) for key in ('str', 'dex', 'con', 'int', 'wis', 'cha'))
    for key, value in (scores or {}).items():
        if value is not None:
            assert stored['ability_scores'][key] == value


@pytest.mark.asyncio
async def test_visual_descriptions_survive_parser_and_exclude_plot_from_image_brief(monkeypatch):
    data = {'name': 'Test mine', 'scenes': [{'name':'Mine', 'description':'A hidden trap and its solution',
        'art_description':'Wet rock, decayed wooden supports and dim light'}],
        'npcs': [{'name':'Oren', 'role':'secret villain', 'appearance':'Silver-haired man in his sixties',
                  'gender':'male', 'race':'human'}], 'monsters': []}
    monkeypatch.setattr(parser, '_call_extract_llm', AsyncMock(return_value=json.dumps(data)))
    monkeypatch.setattr(parser, '_call_chunks_llm', AsyncMock(return_value=[]))
    parsed, _ = await parser.run_module_parser('A submitted module')
    plans = plan_assets(parsed, 6)
    assert 'Wet rock' in plans[0]['prompt']
    assert 'hidden trap' not in plans[0]['prompt']
    assert 'Silver-haired man in his sixties' in plans[1]['prompt']
    assert 'secret villain' not in plans[1]['prompt']
    assert parsed['npcs'][0]['appearance'] == data['npcs'][0]['appearance']


def test_empty_visual_description_does_not_fall_back_to_secret_scene_text():
    plans = plan_assets({'scenes':[{'name':'Hall', 'description':'Hidden pressure plate', 'art_description':''}]}, 1)
    assert 'Hidden pressure plate' not in plans[0]['prompt']


def test_environmental_brief_does_not_send_a_dm_only_trap_title():
    plans = plan_assets({'scenes': [{'name': 'Mine entrance and hidden pit trap',
        'art_description': 'Wet rock, rotting wooden supports, dim torches'}]}, 0)
    assert plans[0]['name'] == 'Mine entrance and hidden pit trap'
    assert 'hidden pit trap' not in plans[0]['prompt']
    assert 'Wet rock' in plans[0]['prompt']


def test_long_module_merge_preserves_appearance_from_later_section():
    parsed = _merge_module_partials([
        {'npcs':[{'name':'Oren','role':'Mayor'}]},
        {'npcs':[{'name':'Oren','role':'Mayor','appearance':'Silver hair, sixty years old','gender':'male'}]},
    ])
    assert parsed['npcs'][0]['appearance'] == 'Silver hair, sixty years old'
    assert parsed['npcs'][0]['gender'] == 'male'


@pytest.mark.asyncio
@pytest.mark.parametrize('mode', ['timeout', 'error', 'empty'])
async def test_retrieval_enrichment_failure_preserves_module_and_builds_source_chunks(mode, monkeypatch):
    data = {'name': 'Mine', 'scenes': [{'name': 'Chamber', 'description': 'Blue runes on stone walls'}],
            'npcs': [{'name': 'Oren', 'role': 'Mayor', 'appearance': 'Silver hair'}]}
    monkeypatch.setattr(parser, '_call_extract_llm', AsyncMock(return_value=json.dumps(data)))
    async def unavailable(*args, **kwargs):
        if mode == 'timeout':
            await asyncio.sleep(10)
        elif mode == 'error':
            raise RuntimeError('Unavailable')
        return []
    monkeypatch.setattr(parser, '_call_chunks_llm', unavailable)
    monkeypatch.setattr(parser, 'CHUNK_TIMEOUT_SECONDS', 0.01)
    parsed, chunks = await parser.run_module_parser('Original module text')
    assert parsed['scenes'] == data['scenes']
    assert all(parsed['npcs'][0][key] == value for key, value in data['npcs'][0].items())
    assert parsed['npcs'][0]['entity_id']
    assert any('Blue runes on stone walls' in c['content'] for c in chunks)
    assert any('Silver hair' in c['content'] for c in chunks)


def test_visual_identity_is_stable_and_does_not_share_disguises_or_ambiguous_people():
    from copy import deepcopy
    from services.module_visual_identity import prepare_visual_entities
    data = {'npcs': [{'name': 'Oren', 'appearance': 'Silver hair'}, {'name': 'Rek', 'entity_id': 'authored', 'appearance': 'Scar'}],
            'monsters': [{'name': 'Oren（贵族数据块）', 'appearance': 'Silver hair'},
                         {'name': 'Oren（真身）', 'appearance': 'Dragon'},
                         {'name': 'Rek', 'appearance': 'Scar', 'visual': {'requires_fact': 'reveal'}}]}
    prepared = prepare_visual_entities(deepcopy(data))
    assert prepare_visual_entities(deepcopy(data)) == prepared
    assert prepare_visual_entities(deepcopy(prepared)) == prepared
    assert prepared['npcs'][1]['entity_id'] == 'authored'
    assert prepared['npcs'][0]['art_subject_id'] == prepared['monsters'][0]['art_subject_id']
    assert 'art_subject_id' not in prepared['monsters'][1]
    assert 'art_subject_id' not in prepared['monsters'][2]
    ambiguous = prepare_visual_entities({'npcs': [{'name': 'Guard', 'appearance': 'Armor'}] * 2,
                                        'monsters': [{'name': 'Guard', 'appearance': 'Armor'}]})
    assert 'art_subject_id' not in ambiguous['monsters'][0]


def test_unlimited_plan_has_no_hidden_hundred_item_cap():
    rows = plan_assets({'scenes': [{'name': f'Scene {i}'} for i in range(105)]}, 0)
    assert len(rows) == 105 and all(row['status'] == 'queued' for row in rows)
