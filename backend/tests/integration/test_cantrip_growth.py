from copy import deepcopy
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from tests.ready_trigger_helpers import post_with_ready_release

from models import Character
from services.dnd_rules import calc_derived
from tests.integration.test_authoritative_combat_spells import spell_battle  # noqa: F401

pytestmark = pytest.mark.integration


@pytest.fixture
async def cantrip_battle(db_session, spell_battle, monkeypatch):
    session, caster, combat, headers, body = spell_battle
    caster.char_class, caster.subclass = 'Fighter', 'Eldritch Knight'
    caster.cantrips = ['Shocking Grasp', 'Fire Bolt', 'Poison Spray']
    body.update(spell_name='电击抓握', spell_level=0)
    import api.combat.spell_rolls as endpoint
    monkeypatch.setattr(endpoint, 'narrate_action', AsyncMock(return_value=None))
    await db_session.commit()
    return spell_battle


@pytest.mark.parametrize('level,count', [(3, 1), (4, 1), (5, 2), (10, 2), (11, 3), (16, 3), (17, 4), (20, 4)])
@pytest.mark.parametrize('critical', [False, True])
async def test_eldritch_knight_preview_rolls_and_replay_match_growth(client, db_session, cantrip_battle,
        combat_server_dice, level, count, critical):
    session, caster, combat, headers, body = cantrip_battle
    caster.level = level
    caster.derived = calc_derived('Fighter', level, caster.ability_scores, 'Eldritch Knight')
    await db_session.commit()
    url = f'/game/combat/{session.id}'
    combat_server_dice(d20=[20 if critical else 15], damage=[3])
    prepared = await client.post(url + '/spell-roll', headers=headers, json=body)
    assert prepared.status_code == 200, prepared.text
    assert prepared.json()['damage_dice'] == f'{count}d8'
    snapshot = (await client.get(url, headers=headers)).json()
    assert snapshot['entities'][caster.id]['level'] == level
    pending = snapshot['turn_states'][caster.id]['pending_spell']
    assert pending['character_level'] == level
    request = {'pending_spell_id': pending['pending_spell_id']}
    done = await client.post(url + '/spell-confirm', headers=headers, json=request)
    assert done.status_code == 200, done.text
    result = done.json()
    assert result['damage'] == count * 3 * (2 if critical else 1)
    assert result['target_new_hp'] == 100 - result['damage']
    assert result['dice_detail']['base_roll']['rolls'] == [3] * count
    if critical: assert result['dice_detail']['crit_rolls'][0]['rolls'] == [3] * count
    assert (await client.post(url + '/spell-confirm', headers=headers, json=request)).json() == result
    await db_session.refresh(caster)
    assert caster.spell_slots == {'1st': 3}


async def test_prepared_cantrip_keeps_cast_level_even_if_live_sheet_changes(client, db_session,
        cantrip_battle, combat_server_dice):
    session, caster, _, headers, body = cantrip_battle
    caster.level = 5
    await db_session.commit()
    url = f'/game/combat/{session.id}'
    prepared = await client.post(url + '/spell-roll', headers=headers, json=body)
    assert prepared.status_code == 200, prepared.text
    await db_session.refresh(caster)
    caster.level = 17  # Simulate a changed sheet; do not rewrite a paid/pending cast.
    await db_session.commit()
    combat_server_dice(d20=[15], damage=[3])
    done = await client.post(url + '/spell-confirm', headers=headers,
        json={'pending_spell_id': prepared.json()['pending_spell_id']})
    assert done.status_code == 200 and done.json()['damage'] == 6, done.text
    assert done.json()['dice_detail']['character_level'] == 5


async def test_legacy_pending_without_level_recovers_from_authoritative_character(client, db_session,
        cantrip_battle, combat_server_dice):
    session, caster, combat, headers, body = cantrip_battle
    caster.level = 11
    await db_session.commit()
    url = f'/game/combat/{session.id}'
    prepared = await client.post(url + '/spell-roll', headers=headers, json=body)
    assert prepared.status_code == 200, prepared.text
    await db_session.refresh(combat)
    states = deepcopy(combat.turn_states)
    states[caster.id]['pending_spell'].pop('character_level')
    combat.turn_states = states
    await db_session.commit()
    combat_server_dice(d20=[15], damage=[3])
    request = {'pending_spell_id': prepared.json()['pending_spell_id']}
    done = await client.post(url + '/spell-confirm', headers=headers, json=request)
    assert done.status_code == 200 and done.json()['damage'] == 9, done.text
    assert done.json()['dice_detail']['character_level'] == 11
    assert (await client.post(url + '/spell-confirm', headers=headers, json=request)).json() == done.json()


@pytest.mark.parametrize('spell_name', ['电击抓握', '毒液喷射'])
async def test_readied_cantrip_uses_saved_level_when_target_moves(client, db_session, cantrip_battle,
        combat_server_dice, combat_turn_intent, spell_name):
    session, caster, combat, headers, _ = cantrip_battle
    caster.level = 17
    caster.derived = calc_derived('Fighter', 17, caster.ability_scores, 'Eldritch Knight')
    target = Character(id=str(uuid4()), session_id=session.id, user_id=caster.user_id, is_player=False,
        name='Ready target', char_class='Fighter', race='Human', level=1, hp_current=100,
        ability_scores=deepcopy(caster.ability_scores), derived={'hp_max': 100, 'ac': 10, 'speed': 30},
        conditions=[], condition_durations={}, class_resources={}, equipment={})
    db_session.add(target)
    session.game_state = {**session.game_state, 'companion_ids': [target.id]}
    combat.turn_order = [combat.turn_order[0], {'character_id': target.id, 'name': target.name}, combat.turn_order[1]]
    combat.entity_positions = {**combat.entity_positions, target.id: {'x': 8, 'y': 5}, 'target': {'x': 1, 'y': 1}}
    await db_session.commit()
    url = f'/game/combat/{session.id}'
    ready = await client.post(url + '/ready-action', headers=headers, json={
        'entity_id': caster.id, 'action_type': 'spell', 'target_id': target.id,
        'trigger': 'target_moves', 'trigger_match': 'enters_reach', 'spell_name': spell_name, 'spell_level': 0,
        'expected_turn_token': f'1:0:{caster.id}'})
    assert ready.status_code == 200, ready.text
    assert ready.json()['ready_action']['character_level'] == 17
    await db_session.refresh(caster)
    caster.level = 5
    await db_session.commit()
    ended = await client.post(url + '/end-turn', headers=headers, json=await combat_turn_intent(session.id))
    assert ended.status_code == 200, ended.text
    combat_server_dice(d20=[15 if spell_name == '电击抓握' else 1], damage=[3])
    body = {'entity_id': target.id, 'to_x': 6, 'to_y': 5, 'combat_id': combat.id,
        'expected_turn_token': f'1:1:{target.id}', 'request_id': str(uuid4())}
    moved = await post_with_ready_release(client, url, '/move', headers=headers, json=body)
    assert moved.status_code == 200, moved.text
    assert moved.json()['ready_action_results'][0].get('damage') == 12, moved.text
    assert (await client.post(url + '/move', headers=headers, json=body)).json() == moved.json()
    await db_session.refresh(target)
    assert target.hp_current == 88


async def test_ai_save_wait_keeps_cantrip_level_and_reuses_original_decision(client, db_session,
        cantrip_battle, combat_server_dice, monkeypatch):
    from services import ai_combat_agent
    session, defender, combat, headers, _ = cantrip_battle
    defender.level, defender.hp_current = 9, 50
    defender.derived = calc_derived('Fighter', 9, defender.ability_scores, 'Eldritch Knight')
    defender.class_resources = {'indomitable_remaining': 1}
    enemy = {'id': 'target', 'name': 'Poison mage', 'hp_current': 100, 'spellcaster_level': 17,
        'known_spells': ['毒液喷射'], 'derived': {'hp_max': 100, 'ac': 10, 'spell_save_dc': 20},
        'conditions': [], 'spell_slots': {}}
    session.game_state = {**session.game_state, 'enemies': [enemy]}
    combat.turn_order = [combat.turn_order[1], combat.turn_order[0]]
    await db_session.commit()
    decision = AsyncMock(return_value={'action_type': 'spell', 'action_name': '毒液喷射',
        'target_id': defender.id, 'reason': 'saved cantrip', '_planned': True})
    monkeypatch.setattr(ai_combat_agent, 'get_ai_decision', decision)
    monkeypatch.setattr(ai_combat_agent, 'calc_difficulty', lambda _: 'normal')
    combat_server_dice(d20=[1], damage=[3])
    url = f'/game/combat/{session.id}'
    first = await client.post(url + '/ai-turn', headers=headers, json={'expected_turn_token': '1:0:target'})
    assert first.status_code == 200 and first.json()['pending_save'], first.text
    await db_session.refresh(session)
    enemies = deepcopy(session.game_state['enemies'])
    enemies[0]['spellcaster_level'] = 1
    session.game_state = {**session.game_state, 'enemies': enemies}
    await db_session.commit()
    snapshot = (await client.get(url, headers=headers)).json()
    prompt = snapshot['turn_states'][defender.id]['pending_indomitable']
    answer = {'character_id': defender.id, 'combat_id': combat.id, 'reaction_type': 'decline',
        'pending_reaction_id': prompt['pending_reaction_id']}
    done = await client.post(url + '/reaction', headers=headers, json=answer)
    assert done.status_code == 200 and not done.json()['pending_save'], done.text
    await db_session.refresh(defender)
    assert defender.hp_current == 38
    assert (await client.post(url + '/reaction', headers=headers, json=answer)).json() == done.json()
    assert decision.await_count == 1
