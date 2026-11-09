"""C2-08 Poison Spray boundaries, not complete E01-A3 spell acceptance."""
from copy import deepcopy
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest

from models import Character
from services.dnd_rules import calc_derived
from tests.integration.test_authoritative_combat_spells import spell_battle  # noqa: F401
from tests.ready_trigger_helpers import post_with_ready_release

pytestmark = pytest.mark.integration


@pytest.fixture
async def poison_battle(db_session, spell_battle, monkeypatch):
    session, caster, combat, headers, body = spell_battle
    caster.cantrips = ['Poison Spray']
    caster.level = 5
    caster.derived = calc_derived('Wizard', 5, caster.ability_scores)
    body.update(spell_name='毒液喷射', spell_level=0)
    import api.combat.spell_rolls as endpoint
    monkeypatch.setattr(endpoint, 'narrate_action', AsyncMock(return_value=None))
    await db_session.commit()
    return spell_battle


@pytest.mark.parametrize('route', ['spell', 'spell-roll'])
@pytest.mark.parametrize('distance', [2, 3])
async def test_poison_initial_ten_foot_boundary(client, db_session, poison_battle, route, distance):
    session, caster, combat, headers, body = poison_battle
    combat.entity_positions = {caster.id: {'x': 5, 'y': 5}, 'target': {'x': 5 + distance, 'y': 5}}
    await db_session.commit()
    response = await client.post(f'/game/combat/{session.id}/{route}', headers=headers, json=body)
    assert response.status_code == (200 if distance == 2 else 400), response.text
    await db_session.refresh(caster)
    await db_session.refresh(combat)
    assert caster.spell_slots == {'1st': 3}
    if distance == 3:
        assert '射程' in response.text
        assert not (combat.turn_states or {}).get(caster.id, {}).get('action_used')
        assert not (combat.turn_states or {}).get(caster.id, {}).get('pending_spell')


@pytest.mark.parametrize('route', ['spell', 'spell-roll'])
@pytest.mark.parametrize('target_ids', [[], ['world-object'], ['target', 'target']])
async def test_poison_requires_one_explicit_creature(client, db_session, poison_battle, route, target_ids):
    session, caster, combat, headers, body = poison_battle
    response = await client.post(f'/game/combat/{session.id}/{route}', headers=headers,
                                json={**body, 'target_ids': target_ids})
    assert response.status_code == 400, response.text
    await db_session.refresh(combat)
    await db_session.refresh(caster)
    assert not (combat.turn_states or {}).get(caster.id, {}).get('action_used')
    assert caster.spell_slots == {'1st': 3}


@pytest.mark.parametrize('route', ['spell', 'spell-roll'])
@pytest.mark.parametrize('d20,protection,damage', [
    (20, None, 0), (1, None, 10), (1, 'resistances', 5), (1, 'immunities', 0),
])
async def test_poison_con_success_zero_and_damage_type(client, db_session, poison_battle,
        combat_server_dice, route, d20, protection, damage):
    session, caster, _, headers, body = poison_battle
    enemies = deepcopy(session.game_state['enemies'])
    # DEX strongly favors success; CON remains neutral. This detects wrong save stat.
    enemies[0]['derived']['ability_modifiers'] = {'con': 0, 'dex': 30}
    if protection:
        enemies[0][protection] = ['poison']
    session.game_state = {**session.game_state, 'enemies': enemies}
    await db_session.commit()
    combat_server_dice(d20=[d20], damage=[5])
    url = f'/game/combat/{session.id}'
    first = await client.post(url + '/' + route, headers=headers, json=body)
    assert first.status_code == 200, first.text
    request, result_route = body, route
    if route == 'spell-roll':
        request, result_route = {'pending_spell_id': first.json()['pending_spell_id']}, 'spell-confirm'
        first = await client.post(url + '/' + result_route, headers=headers, json=request)
    assert first.status_code == 200, first.text
    assert first.json()['damage'] == damage, first.text
    assert (await client.post(url + '/' + result_route, headers=headers, json=request)).json() == first.json()
    await db_session.refresh(session)
    await db_session.refresh(caster)
    assert session.game_state['enemies'][0]['hp_current'] == 100 - damage
    assert caster.spell_slots == {'1st': 3}


async def test_poison_unpaid_confirm_rechecks_range_and_cancels_without_cost(client, db_session,
        poison_battle, combat_server_dice):
    session, caster, combat, headers, body = poison_battle
    url = f'/game/combat/{session.id}'
    first = await client.post(url + '/spell-roll', headers=headers, json=body)
    assert first.status_code == 200, first.text
    await db_session.refresh(combat)
    combat.entity_positions = {**combat.entity_positions, 'target': {'x': 8, 'y': 5}}
    await db_session.commit()
    combat_server_dice(d20=[1], damage=[5])
    request = {'pending_spell_id': first.json()['pending_spell_id']}
    result = await client.post(url + '/spell-confirm', headers=headers, json=request)
    assert result.status_code == 200 and result.json().get('cancelled'), result.text
    assert '射程' in result.json()['narration']
    assert (await client.post(url + '/spell-confirm', headers=headers, json=request)).json() == result.json()
    await db_session.refresh(session)
    await db_session.refresh(combat)
    await db_session.refresh(caster)
    assert session.game_state['enemies'][0]['hp_current'] == 100
    assert not combat.turn_states[caster.id].get('pending_spell')
    assert not combat.turn_states[caster.id].get('action_used')
    assert caster.spell_slots == {'1st': 3}


async def test_poison_confirm_keeps_saved_cantrip_level(client, db_session, poison_battle, combat_server_dice):
    session, caster, _, headers, body = poison_battle
    url = f'/game/combat/{session.id}'
    prepared = await client.post(url + '/spell-roll', headers=headers, json=body)
    assert prepared.status_code == 200, prepared.text
    await db_session.refresh(caster)
    caster.level = 17
    await db_session.commit()
    combat_server_dice(d20=[1], damage=[5])
    result = await client.post(url + '/spell-confirm', headers=headers,
        json={'pending_spell_id': prepared.json()['pending_spell_id']})
    assert result.status_code == 200 and result.json()['damage'] == 10, result.text
    assert result.json()['dice_detail']['character_level'] == 5


@pytest.mark.parametrize('route', ['spell', 'spell-roll'])
@pytest.mark.parametrize('obstruction', ['blinded', 'invisible', 'wall'])
async def test_poison_new_cast_requires_visible_creature(client, db_session, poison_battle,
        combat_server_dice, route, obstruction):
    session, caster, combat, headers, body = poison_battle
    combat.entity_positions = {caster.id: {'x': 5, 'y': 5}, 'target': {'x': 7, 'y': 5}}
    if obstruction == 'blinded':
        caster.conditions = ['blinded']
    elif obstruction == 'wall':
        combat.grid_data = {'6_5': 'wall'}
    else:
        enemies = deepcopy(session.game_state['enemies'])
        enemies[0]['conditions'] = ['invisible']
        session.game_state = {**session.game_state, 'enemies': enemies}
    await db_session.commit()
    combat_server_dice(d20=[1], damage=[5])
    result = await client.post(f'/game/combat/{session.id}/{route}', headers=headers, json=body)
    assert result.status_code == 400, result.text
    await db_session.refresh(caster)
    await db_session.refresh(combat)
    await db_session.refresh(session)
    assert not (combat.turn_states or {}).get(caster.id, {}).get('action_used')
    assert not (combat.turn_states or {}).get(caster.id, {}).get('pending_spell')
    assert session.game_state['enemies'][0]['hp_current'] == 100
    assert caster.spell_slots == {'1st': 3}


async def test_poison_unpaid_confirmation_rechecks_new_blindness(client, db_session, poison_battle):
    session, caster, combat, headers, body = poison_battle
    url = f'/game/combat/{session.id}'
    prepared = await client.post(url + '/spell-roll', headers=headers, json=body)
    assert prepared.status_code == 200, prepared.text
    await db_session.refresh(caster)
    caster.conditions = ['blinded']
    await db_session.commit()
    request = {'pending_spell_id': prepared.json()['pending_spell_id']}
    result = await client.post(url + '/spell-confirm', headers=headers, json=request)
    assert result.status_code == 200 and result.json().get('cancelled'), result.text
    assert (await client.post(url + '/spell-confirm', headers=headers, json=request)).json() == result.json()
    await db_session.refresh(combat)
    await db_session.refresh(session)
    assert not combat.turn_states[caster.id].get('action_used')
    assert not combat.turn_states[caster.id].get('pending_spell')
    assert session.game_state['enemies'][0]['hp_current'] == 100


@pytest.mark.parametrize('distance', [2, 3])
async def test_poison_ai_validates_actual_range(client, db_session, poison_battle,
        combat_server_dice, monkeypatch, distance):
    from services import ai_combat_agent
    session, defender, combat, headers, _ = poison_battle
    defender.hp_current = 50
    enemy = {'id': 'target', 'name': 'Poison caster', 'hp_current': 100, 'spellcaster_level': 5,
        'known_spells': ['毒液喷射'], 'derived': {'hp_max': 100, 'ac': 10, 'spell_save_dc': 20},
        'conditions': [], 'spell_slots': {}}
    session.game_state = {**session.game_state, 'enemies': [enemy]}
    combat.turn_order = [combat.turn_order[1], combat.turn_order[0]]
    combat.entity_positions = {defender.id: {'x': 5, 'y': 5}, 'target': {'x': 5 + distance, 'y': 5}}
    await db_session.commit()
    decision = AsyncMock(return_value={'action_type': 'spell', 'action_name': '毒液喷射',
        'target_id': defender.id, 'reason': 'range fixture', '_planned': True})
    monkeypatch.setattr(ai_combat_agent, 'get_ai_decision', decision)
    monkeypatch.setattr(ai_combat_agent, 'calc_difficulty', lambda _: 'normal')
    combat_server_dice(d20=[1], damage=[5])
    result = await client.post(f'/game/combat/{session.id}/ai-turn', headers=headers,
        json={'expected_turn_token': '1:0:target'})
    assert result.status_code == 200, result.text
    await db_session.refresh(defender)
    assert defender.hp_current == (40 if distance == 2 else 50), result.text
    decision.assert_awaited_once()


@pytest.mark.parametrize('distance', [2, 3])
async def test_poison_ready_ten_foot_release_with_saved_level(client, db_session, poison_battle,
        combat_server_dice, combat_turn_intent, distance):
    session, caster, combat, headers, _ = poison_battle
    target = Character(id=str(uuid4()), session_id=session.id, user_id=caster.user_id, is_player=False,
        name='Ready poison target', char_class='Fighter', race='Human', level=1, hp_current=100,
        ability_scores=deepcopy(caster.ability_scores), derived={'hp_max': 100, 'ac': 10, 'speed': 30},
        conditions=[], condition_durations={}, class_resources={}, equipment={})
    db_session.add(target)
    session.game_state = {**session.game_state, 'companion_ids': [target.id]}
    combat.turn_order = [combat.turn_order[0], {'character_id': target.id, 'name': target.name}, combat.turn_order[1]]
    combat.entity_positions = {**combat.entity_positions, target.id: {'x': 6 + distance, 'y': 5}, 'target': {'x': 1, 'y': 1}}
    await db_session.commit()
    url = f'/game/combat/{session.id}'
    ready = await client.post(url + '/ready-action', headers=headers, json={
        'entity_id': caster.id, 'action_type': 'spell', 'target_id': target.id,
        'trigger': 'target_moves', 'trigger_match': 'any_movement', 'spell_name': '毒液喷射', 'spell_level': 0,
        'expected_turn_token': f'1:0:{caster.id}'})
    assert ready.status_code == 200, ready.text
    await db_session.refresh(caster)
    caster.level = 17
    await db_session.commit()
    ended = await client.post(url + '/end-turn', headers=headers, json=await combat_turn_intent(session.id))
    assert ended.status_code == 200, ended.text
    combat_server_dice(d20=[1], damage=[5])
    body = {'entity_id': target.id, 'to_x': 5 + distance, 'to_y': 5, 'combat_id': combat.id,
        'expected_turn_token': f'1:1:{target.id}', 'request_id': str(uuid4())}
    moved = await post_with_ready_release(client, url, '/move', headers=headers, json=body)
    assert moved.status_code == 200, moved.text
    outcome = moved.json()['ready_action_results'][0]
    if distance == 2:
        assert outcome['damage'] == 10, moved.text
    else:
        assert not outcome['applied'] and '射程' in outcome['reason'], moved.text
    assert (await client.post(url + '/move', headers=headers, json=body)).json() == moved.json()
    await db_session.refresh(target)
    await db_session.refresh(caster)
    assert target.hp_current == (90 if distance == 2 else 100)
    assert caster.spell_slots == {'1st': 3}
