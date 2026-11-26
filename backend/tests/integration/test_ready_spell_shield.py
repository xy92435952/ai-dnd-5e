"""A readied spell pauses movement before damage and resumes the same release."""
import asyncio
from copy import deepcopy
from unittest.mock import AsyncMock, Mock
from uuid import uuid4

import pytest
from tests.ready_trigger_helpers import post_with_ready_release

from services.combat_move_continuation_service import PENDING_MOVE
from services.combat_ready_spell_hit_service import FRAME
from tests.integration.test_authoritative_combat_spells import spell_battle  # noqa: F401
from tests.integration.test_spell_hit_shield import shield_battle, choice  # noqa: F401

pytestmark = pytest.mark.integration


async def prepare(client, db, battle, turn_intent, *, caster_kind='character', missile=False):
    session, caster, combat, headers, _, ward = battle
    spell_name, level = ('魔法飞弹', 1) if missile else ('火焰射线', 0)
    caster.known_spells = ['Shield', 'Magic Missile']
    combat.entity_positions = {**combat.entity_positions, ward.id: {'x': 8, 'y': 5}}
    await db.commit()
    url = f'/game/combat/{session.id}'
    if caster_kind == 'character':
        response = await client.post(url + '/ready-action', headers=headers, json={
            'entity_id': caster.id, 'action_type': 'spell', 'target_id': ward.id,
            'trigger': 'target_moves', 'spell_name': spell_name, 'spell_level': level,
            'expected_turn_token': f'1:0:{caster.id}'})
        assert response.status_code == 200, response.text
        response = await client.post(url + '/end-turn', headers=headers, json=await turn_intent(session.id))
        assert response.status_code == 200, response.text
        source = caster.id
    else:
        from services.combat_ready_action_service import build_ready_spell_payload
        from services.combat_ready_spell_concentration_service import build_ready_spell_concentration_name
        enemy = {'id': 'target', 'name': 'Prepared mage', 'hp_current': 100, 'level': 5,
            'known_spells': [spell_name], 'spell_slots': {'1st': 2},
            'derived': {'hp_max': 100, 'ac': 10, 'spell_attack_bonus': 6, 'spell_save_dc': 14},
            'conditions': [], 'concentration': build_ready_spell_concentration_name(spell_name)}
        ready = build_ready_spell_payload(actor_id='target', actor_name=enemy['name'], target_id=ward.id,
            target_name=ward.name, spell_name=spell_name, spell_level=level,
            slot_already_consumed=missile, slot_key='1st' if missile else None,
            slots_remaining=2 if missile else None)
        ready['character_level'] = 5
        session.game_state = {**session.game_state, 'enemies': [enemy]}
        combat.current_turn_index = 1
        combat.turn_states = {**(combat.turn_states or {}), 'target': {'action_used': True, 'ready_action': ready}}
        await db.commit()
        source = 'target'
    return url, {'entity_id': ward.id, 'to_x': 7, 'to_y': 5, 'combat_id': combat.id,
        'expected_turn_token': f'1:1:{ward.id}', 'request_id': str(uuid4())}, source


@pytest.mark.parametrize('caster_kind', ['character', 'enemy'])
@pytest.mark.parametrize('missile', [False, True])
@pytest.mark.parametrize('mode', ['shield', 'decline', 'critical', 'slot_lost'])
async def test_ready_spell_pauses_and_resumes_original_move(client, db_session, shield_battle,
        combat_server_dice, combat_turn_intent, monkeypatch, caster_kind, missile, mode):
    session, caster, combat, headers, _, ward = shield_battle
    url, body, source = await prepare(client, db_session, shield_battle, combat_turn_intent,
        caster_kind=caster_kind, missile=missile)
    import importlib
    damage_module = 'services.dnd_rules' if missile or caster_kind == 'character' else 'services.spell_service'
    damage_service = importlib.import_module(damage_module)
    damage_roll = Mock(wraps=damage_service.roll_dice)
    monkeypatch.setattr(damage_service, 'roll_dice', damage_roll)
    combat_server_dice(d20=[20 if mode == 'critical' else 10], damage=[3])
    response = await post_with_ready_release(client, url, '/move', headers=headers, json=body)
    assert response.status_code == 200, response.text
    waiting = response.json()
    assert waiting['pending_movement'] and waiting['x'] == 7 and waiting['movement_used'] == 1
    assert damage_roll.call_count == 0 and FRAME not in str(waiting)
    assert (await client.post(url + '/move', headers=headers, json=body)).json() == waiting
    snapshot = (await client.get(url, headers=headers)).json()
    assert FRAME not in str(snapshot)
    prompt = snapshot['turn_states'][ward.id]['pending_attack_reaction']
    assert [o['type'] for o in prompt['options']] == ['shield']
    assert 'pending_spell_id' not in prompt
    await db_session.refresh(combat)
    frame = combat.turn_states[source][FRAME]
    assert combat.turn_states[source]['reaction_used'] and 'ready_action' not in combat.turn_states[source]
    original_roll = frame['context']['pending'].get('attack_roll') if caster_kind == 'character' else frame['context'].get('attack_roll')
    await db_session.refresh(ward)
    assert ward.hp_current == 100
    if mode == 'slot_lost':
        ward.spell_slots = {'1st': 0}
        await db_session.commit()
        invalid = await client.post(url + '/reaction', headers=headers, json=choice(ward, combat, prompt))
        assert invalid.status_code == 409, invalid.text
        prompt = (await client.get(url, headers=headers)).json()['turn_states'][ward.id]['pending_attack_reaction']
        assert prompt['can_react'] and not prompt['options']
    request = choice(ward, combat, prompt, 'decline' if mode in {'decline', 'slot_lost'} else 'shield')
    a, b = await asyncio.gather(*(client.post(url + '/reaction', headers=headers, json=request) for _ in range(2)))
    assert a.status_code == b.status_code == 200, (a.text, b.text)
    assert a.json() == b.json()
    result = a.json()
    assert not result['pending_movement'] and not result['pending_defense']
    moved = result['movement_result']
    assert (await client.post(url + '/move', headers=headers, json=body)).json() == moved
    assert moved['movement_used'] == 1 and moved['entity_positions'][ward.id] == {'x': 7, 'y': 5}
    assert len(moved['ready_action_results']) == 1
    spell_result = moved['ready_action_results'][0]
    blocked = mode == 'shield' or (missile and mode == 'critical')
    expected_damage = 0 if blocked else 12 if missile or mode == 'critical' else 6
    assert spell_result['damage'] == result['damage'] == expected_damage
    assert not spell_result['awaiting_damage'] and not spell_result['pending_defense']
    assert bool(damage_roll.call_count) == (not blocked)
    if not missile:
        assert spell_result['attack_result']['d20'] == original_roll['d20']
        assert spell_result['attack_result']['hit'] == (not blocked)
    await db_session.refresh(ward)
    await db_session.refresh(caster)
    await db_session.refresh(session)
    await db_session.refresh(combat)
    assert ward.hp_current == 100 - expected_damage
    assert ward.spell_slots == {'1st': 0 if mode == 'slot_lost' else 3 if mode == 'decline' else 2}
    assert FRAME not in combat.turn_states[source] and PENDING_MOVE not in combat.turn_states[ward.id]
    assert not combat.turn_states[source].get('war_magic_ready')
    if caster_kind == 'character':
        assert caster.spell_slots == {'1st': 2 if missile else 3} and caster.concentration is None
    else:
        assert session.game_state['enemies'][0]['spell_slots'] == {'1st': 2}
        assert session.game_state['enemies'][0]['concentration'] is None


@pytest.mark.parametrize('caster_kind', ['character', 'enemy'])
@pytest.mark.parametrize('kind', ['shield', 'decline'])
@pytest.mark.parametrize('after_commit', [False, True])
async def test_ready_spell_commit_fault_keeps_one_release(client, db_session, shield_battle,
        combat_server_dice, combat_turn_intent, monkeypatch, caster_kind, kind, after_commit):
    session, caster, combat, headers, _, ward = shield_battle
    url, body, source = await prepare(client, db_session, shield_battle, combat_turn_intent,
        caster_kind=caster_kind, missile=True)
    combat_server_dice(damage=[3])
    waiting = await post_with_ready_release(client, url, '/move', headers=headers, json=body)
    assert waiting.status_code == 200, waiting.text
    answer = choice(ward, combat, waiting.json()['reaction_prompt'], kind)
    from services import state_revision_service
    commit = state_revision_service.commit_revisioned
    async def fail(db, session, **kwargs):
        if after_commit: await commit(db, session, **kwargs)
        raise RuntimeError('ready spell choice commit fault')
    monkeypatch.setattr(state_revision_service, 'commit_revisioned', fail)
    with pytest.raises(RuntimeError, match='ready spell choice'):
        await client.post(url + '/reaction', headers=headers, json=answer)
    monkeypatch.setattr(state_revision_service, 'commit_revisioned', commit)
    done = await client.post(url + '/reaction', headers=headers, json=answer)
    assert done.status_code == 200, done.text
    assert (await client.post(url + '/reaction', headers=headers, json=answer)).json() == done.json()
    assert (await client.post(url + '/move', headers=headers, json=body)).json() == done.json()['movement_result']
    await db_session.refresh(ward)
    await db_session.refresh(caster)
    await db_session.refresh(combat)
    await db_session.refresh(session)
    assert ward.spell_slots == {'1st': 2 if kind == 'shield' else 3}
    assert ward.hp_current == (100 if kind == 'shield' else 88)
    assert combat.turn_states[ward.id]['movement_used'] == 1
    assert FRAME not in combat.turn_states[source] and PENDING_MOVE not in combat.turn_states[ward.id]
    assert (caster.spell_slots if caster_kind == 'character' else session.game_state['enemies'][0]['spell_slots']) == {'1st': 2}


@pytest.mark.parametrize('mode', ['shield', 'decline', 'downed'])
async def test_ready_spell_then_remaining_path_and_hazard(client, db_session, shield_battle,
        combat_server_dice, combat_turn_intent, mode):
    session, _, combat, headers, _, ward = shield_battle
    url, body, _ = await prepare(client, db_session, shield_battle, combat_turn_intent, missile=True)
    await db_session.refresh(combat)
    combat.grid_data = {'6_5': {'type': 'hazard', 'damage_dice': '1d6', 'damage_type': 'fire'}}
    if mode == 'downed': ward.hp_current = 1
    await db_session.commit()
    body['to_x'] = 6
    combat_server_dice(damage=[3])
    waiting = await post_with_ready_release(client, url, '/move', headers=headers, json=body)
    assert waiting.status_code == 200 and waiting.json()['pending_movement'], waiting.text
    assert waiting.json()['x'] == 7
    done = await client.post(url + '/reaction', headers=headers,
        json=choice(ward, combat, waiting.json()['reaction_prompt'], 'shield' if mode == 'shield' else 'decline'))
    assert done.status_code == 200, done.text
    moved = done.json()['movement_result']
    assert not done.json()['pending_movement'] and len(moved['ready_action_results']) == 1
    assert moved['x'] == (7 if mode == 'downed' else 6)
    assert moved['movement_used'] == (1 if mode == 'downed' else 2)
    assert (await client.post(url + '/move', headers=headers, json=body)).json() == moved
    await db_session.refresh(ward)
    assert ward.hp_current == (0 if mode == 'downed' else 97 if mode == 'shield' else 85)


async def test_consecutive_ready_spells_share_one_move(client, db_session, shield_battle,
        combat_server_dice, combat_turn_intent):
    session, caster, combat, headers, _, ward = shield_battle
    url, body, _ = await prepare(client, db_session, shield_battle, combat_turn_intent)
    await db_session.refresh(combat)
    await db_session.refresh(session)
    from services.combat_ready_action_service import build_ready_spell_payload
    from services.combat_ready_spell_concentration_service import build_ready_spell_concentration_name
    enemy = deepcopy(session.game_state['enemies'][0])
    enemy.update(known_spells=['魔法飞弹'], spell_slots={'1st': 2},
        concentration=build_ready_spell_concentration_name('魔法飞弹'))
    ready = build_ready_spell_payload(actor_id='target', actor_name=enemy['name'], target_id=ward.id,
        target_name=ward.name, spell_name='魔法飞弹', spell_level=1, slot_already_consumed=True)
    session.game_state = {**session.game_state, 'enemies': [enemy]}
    combat.turn_states = {**combat.turn_states, 'target': {'ready_action': ready}}
    await db_session.commit()
    combat_server_dice(d20=[10], damage=[3])
    first = await post_with_ready_release(client, url, '/move', headers=headers, json=body)
    assert first.status_code == 200 and first.json()['pending_movement'], first.text
    second = await client.post(url + '/reaction', headers=headers,
        json=choice(ward, combat, first.json()['reaction_prompt'], 'decline'))
    assert second.status_code == 200 and second.json()['pending_movement'], second.text
    assert second.json()['reaction_prompt']['attacker_id'] == 'target'
    done = await client.post(url + '/reaction', headers=headers,
        json=choice(ward, combat, second.json()['reaction_prompt']))
    assert done.status_code == 200 and not done.json()['pending_movement'], done.text
    moved = done.json()['movement_result']
    assert len(moved['ready_action_results']) == 2
    assert [r['damage'] for r in moved['ready_action_results']] == [6, 0]
    assert moved['movement_used'] == 1
    await db_session.refresh(ward)
    await db_session.refresh(caster)
    assert ward.hp_current == 94 and ward.spell_slots == {'1st': 2}
    assert caster.concentration is None


@pytest.mark.parametrize('mode', ['unknown', 'bonus_spell', 'wild_shape', 'unsupported'])
async def test_ready_admission_rejects_before_slot_or_concentration_cost(client, db_session, shield_battle, mode):
    from services.spell_service import SPELL_REGISTRY
    from services.rule_support_service import spell_admission_error
    session, caster, combat, headers, _, ward = shield_battle
    caster.known_spells = [] if mode == 'unknown' else ['Magic Missile']
    unsupported = next(name for name, spell in SPELL_REGISTRY.items() if spell.get('name_en') == 'Mage Hand')
    caster.cantrips = [*caster.cantrips, 'Mage Hand']
    caster.concentration = 'Bless'
    if mode == 'bonus_spell': combat.turn_states = {caster.id: {'bonus_spell_cast': True}}
    if mode == 'wild_shape': caster.class_resources = {'wild_shape_active': True}
    await db_session.commit()
    response = await client.post(f'/game/combat/{session.id}/ready-action', headers=headers, json={
        'entity_id': caster.id, 'action_type': 'spell', 'target_id': ward.id,
        'trigger': 'target_moves', 'spell_name': unsupported if mode == 'unsupported' else '魔法飞弹',
        'spell_level': 0 if mode == 'unsupported' else 1, 'expected_turn_token': f'1:0:{caster.id}'})
    assert response.status_code == 400, response.text
    if mode == 'unsupported':
        assert response.json()['detail'] == spell_admission_error(unsupported, SPELL_REGISTRY[unsupported])
    await db_session.refresh(caster)
    await db_session.refresh(combat)
    assert caster.spell_slots == {'1st': 3} and caster.concentration == 'Bless'
    assert not combat.turn_states.get(caster.id, {}).get('ready_action')
    assert not combat.turn_states.get(caster.id, {}).get('action_used')


async def test_ready_spell_choice_moves_with_current_multiplayer_operator(client, db_session, shield_battle,
        sample_user, combat_server_dice, combat_turn_intent, monkeypatch):
    from datetime import datetime
    from api.auth import create_token
    from models import User, SessionMember
    from services.character_control_service import set_character_control
    from services.ws_manager import ws_manager
    session, caster, combat, host, _, ward = shield_battle
    url, body, _ = await prepare(client, db_session, shield_battle, combat_turn_intent, missile=True)
    await db_session.refresh(session)
    guest = User(id=str(uuid4()), username='ready-shield-guest', password_hash='not-a-login')
    db_session.add(guest)
    await db_session.flush()
    session.is_multiplayer, session.host_user_id = True, sample_user.id
    ward.is_player, ward.user_id = True, guest.id
    set_character_control(session, ward, user_id=guest.id)
    db_session.add_all([SessionMember(session_id=session.id, user_id=sample_user.id, character_id=caster.id,
        role='host', last_seen_at=datetime.utcnow()), SessionMember(session_id=session.id, user_id=guest.id,
        character_id=ward.id, role='player', last_seen_at=datetime.utcnow())])
    await db_session.commit()
    guest_headers = {'Authorization': f'Bearer {create_token(guest.id, guest.username)}'}
    sent = AsyncMock()
    monkeypatch.setattr(ws_manager, 'send_to_user', sent)
    monkeypatch.setattr(ws_manager, 'online_users', AsyncMock(return_value=[sample_user.id, guest.id]))
    combat_server_dice(damage=[3])
    waiting = await post_with_ready_release(client, url, '/move', headers=guest_headers, ready_headers=host, json=body)
    assert waiting.status_code == 200, waiting.text
    assert FRAME not in str(waiting.json())
    answer = choice(ward, combat, waiting.json()['reaction_prompt'])
    assert (await client.post(url + '/reaction', headers=host, json=answer)).status_code == 403
    snapshot = (await client.get(url, headers=host)).json()
    assert FRAME not in str(snapshot) and PENDING_MOVE not in str(snapshot)
    assert 'pending_attack_reaction' not in str(snapshot)
    events = [(call.args[1], call.args[2]) for call in sent.await_args_list]
    assert events and all(FRAME not in str(data) and PENDING_MOVE not in str(data) for _, data in events)
    assert all('pending_attack_reaction' not in str(data) for uid, data in events if uid == sample_user.id)
    await db_session.refresh(session)
    set_character_control(session, ward, user_id=sample_user.id)
    await db_session.commit()
    assert (await client.post(url + '/reaction', headers=guest_headers, json=answer)).status_code == 403
    assert (await client.post(url + '/move', headers=guest_headers, json=body)).status_code == 403
    done = await client.post(url + '/reaction', headers=host, json=answer)
    assert done.status_code == 200 and not done.json()['pending_movement'], done.text
    assert (await client.post(url + '/reaction', headers=host, json=answer)).json() == done.json()
    assert (await client.post(url + '/move', headers=host, json=body)).json() == done.json()['movement_result']


@pytest.mark.parametrize('caster_kind', ['character', 'enemy'])
@pytest.mark.parametrize('mode', ['miss', 'no_slot', 'no_spell', 'reaction_used'])
async def test_unavailable_or_missed_ready_spell_does_not_pause(client, db_session, shield_battle,
        combat_server_dice, combat_turn_intent, caster_kind, mode):
    session, _, combat, headers, _, ward = shield_battle
    url, body, source = await prepare(client, db_session, shield_battle, combat_turn_intent, caster_kind=caster_kind)
    await db_session.refresh(combat)
    if mode == 'no_slot': ward.spell_slots = {'1st': 0}
    if mode == 'no_spell': ward.known_spells = []
    if mode == 'reaction_used':
        from services.combat_turn_state_service import DEFAULT_TURN_STATE
        combat.turn_states = {**combat.turn_states, ward.id: {**DEFAULT_TURN_STATE,
            **combat.turn_states.get(ward.id, {}), 'reaction_used': True}}
    await db_session.commit()
    combat_server_dice(d20=[1 if mode == 'miss' else 10], damage=[3])
    done = await post_with_ready_release(client, url, '/move', headers=headers, json=body)
    assert done.status_code == 200, done.text
    assert not done.json()['pending_movement'] and not done.json().get('reaction_prompt')
    assert done.json()['ready_action_results'][0]['damage'] == (0 if mode == 'miss' else 6)
    await db_session.refresh(combat)
    assert combat.turn_states[source]['reaction_used'] and not combat.turn_states[source].get('war_magic_ready')


@pytest.mark.parametrize('caster_kind', ['character', 'enemy'])
async def test_ready_spell_resumes_frozen_hit_and_growth(client, db_session, shield_battle,
        combat_server_dice, combat_turn_intent, monkeypatch, caster_kind):
    session, caster, combat, headers, _, ward = shield_battle
    url, body, _ = await prepare(client, db_session, shield_battle, combat_turn_intent, caster_kind=caster_kind)
    combat_server_dice(d20=[10], damage=[3])
    waiting = await post_with_ready_release(client, url, '/move', headers=headers, json=body)
    assert waiting.status_code == 200, waiting.text
    await db_session.refresh(session)
    await db_session.refresh(caster)
    if caster_kind == 'character':
        caster.level = 20
        caster.derived = {**caster.derived, 'spell_attack_bonus': 99}
    else:
        enemies = deepcopy(session.game_state['enemies'])
        enemies[0]['level'] = 20
        enemies[0]['derived']['spell_attack_bonus'] = 99
        session.game_state = {**session.game_state, 'enemies': enemies}
    await db_session.commit()
    import services.combat_ready_action_service as ready
    import services.combat_ai_spell_service as ai
    monkeypatch.setattr(ready, 'prepare_spell_roll', AsyncMock(side_effect=AssertionError('repeated ready attack roll')))
    monkeypatch.setattr(ai, '_roll_ai_spell_attack', AsyncMock(side_effect=AssertionError('repeated enemy ready attack roll')))
    done = await client.post(url + '/reaction', headers=headers,
        json=choice(ward, combat, waiting.json()['reaction_prompt'], 'decline'))
    assert done.status_code == 200, done.text
    spell_result = done.json()['movement_result']['ready_action_results'][0]
    assert spell_result['damage'] == 6 and spell_result['attack_result']['d20'] == 10
    assert spell_result['attack_result']['attack_total'] < 20
