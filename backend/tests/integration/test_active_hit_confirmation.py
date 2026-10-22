"""A two-step attack pauses before hit riders; a defender cannot submit its damage."""
from unittest.mock import AsyncMock, Mock
from uuid import uuid4

import pytest

from services.combat_active_hit_service import FRAME, STAGE
from services.dnd_rules import calc_derived
from tests.integration.test_active_protection import active_battle, protection_battle, incoming_battle, choice  # noqa: F401

pytestmark = pytest.mark.integration


@pytest.fixture
async def hit_battle(db_session, active_battle):
    session, guard, combat, headers, ward, actor, body = active_battle
    guard.fighting_style = 'Defense'
    ward.known_spells, ward.spell_slots = ['Shield'], {'1st': 3}
    actor.level, actor.subclass = 10, 'Eldritch Knight'
    actor.derived = {**calc_derived('Fighter', 10, actor.ability_scores, actor.subclass), 'hp_max': 30}
    await db_session.commit()
    return active_battle


async def attack(client, battle):
    session, _, _, headers, _, _, body = battle
    response = await client.post(f'/game/combat/{session.id}/attack-roll', headers=headers, json=body)
    assert response.status_code == 200, response.text
    return response.json()


@pytest.mark.parametrize('mode', ['block', 'ranged', 'decline', 'still_hit', 'critical', 'resources_lost', 'reaction_lost'])
async def test_shield_precedes_eldritch_strike_and_damage_and_replays(client, db_session,
        hit_battle, combat_server_dice, monkeypatch, mode):
    session, _, combat, headers, ward, actor, body = hit_battle
    if mode == 'ranged':
        actor.equipment = {'weapons': [{'name': 'Longbow', 'equipped': True, 'ammo': 3}]}
        combat.entity_positions = {**combat.entity_positions, actor.id: {'x': 9, 'y': 5}}
        body['action_type'] = 'ranged'
        await db_session.commit()
    import services.combat_attack_damage_service as damage_service
    damage_dice = Mock(wraps=damage_service.roll_pending_damage)
    monkeypatch.setattr(damage_service, 'roll_pending_damage', damage_dice)
    combat_server_dice(d20=[20 if mode == 'critical' else 19 if mode == 'still_hit' else 10], damage=[3])
    first = await attack(client, hit_battle)
    url = f'/game/combat/{session.id}'
    assert first['hit'] and first['pending_defense'] and first['pending_save']
    assert first['reaction_prompt']['resolution_stage'] == STAGE
    assert [o['type'] for o in first['reaction_prompt']['options']] == ['shield']
    assert not first['pending_maneuver'] and FRAME not in str(first)
    await db_session.refresh(actor)
    assert 'eldritch_strike_targets' not in (actor.condition_durations or {})
    assert damage_dice.call_count == 0
    damage_body = {'pending_attack_id': first['pending_attack_id']}
    assert (await client.post(url + '/damage-roll', headers=headers, json=damage_body)).status_code == 409
    assert (await client.post(url + '/attack-roll', headers=headers, json=body)).json() == first
    snapshot = (await client.get(url, headers=headers)).json()
    assert snapshot['turn_states'][actor.id]['pending_attack']['pending_defense']
    assert FRAME not in str(snapshot)
    prompt = snapshot['turn_states'][ward.id]['pending_attack_reaction']
    assert prompt['resolution_stage'] == STAGE
    assert prompt['is_ranged'] == (mode == 'ranged')
    await db_session.refresh(combat)
    if mode == 'resources_lost': ward.spell_slots = {'1st': 0}
    if mode == 'reaction_lost':
        combat.turn_states = {**combat.turn_states, ward.id: {**combat.turn_states[ward.id], 'reaction_used': True}}
    await db_session.commit()
    request = choice(ward, combat, prompt, 'decline' if mode in {'decline', 'resources_lost', 'reaction_lost'} else 'shield')
    if mode in {'resources_lost', 'reaction_lost'}:
        refused = await client.post(url + '/reaction', headers=headers, json={**request, 'reaction_type': 'shield'})
        assert refused.status_code == 409
        fallback = (await client.get(url, headers=headers)).json()['turn_states'][ward.id]['pending_attack_reaction']
        assert fallback['can_react'] and not fallback['options']
    done = await client.post(url + '/reaction', headers=headers, json=request)
    assert done.status_code == 200, done.text
    done = done.json()
    assert done['attack_roll_resumed'] and damage_dice.call_count == 0
    await db_session.refresh(ward)
    await db_session.refresh(actor)
    await db_session.refresh(combat)
    assert ward.hp_current == 30 and FRAME not in combat.turn_states[actor.id]
    assert ward.spell_slots['1st'] == (0 if mode == 'resources_lost' else 3 if mode in {'decline', 'reaction_lost'} else 2)
    assert ('shield_spell' in ward.conditions) == (mode in {'block', 'ranged', 'still_hit', 'critical'})
    assert (await client.post(url + '/reaction', headers=headers, json=request)).json() == done
    root = (await client.post(url + '/attack-roll', headers=headers, json=body)).json()
    assert not root['pending_save'] and not root['pending_defense'] and FRAME not in str(root)
    if mode in {'block', 'ranged'}:
        assert not root['hit'] and 'pending_attack' not in combat.turn_states[actor.id]
        assert 'eldritch_strike_targets' not in (actor.condition_durations or {})
        assert (await client.post(url + '/damage-roll', headers=headers, json=damage_body)).status_code == 404
    else:
        assert root['hit'] and root['is_crit'] == (mode == 'critical')
        assert actor.condition_durations['eldritch_strike_targets']['targets'][ward.id] == 2
        damage = await client.post(url + '/damage-roll', headers=headers, json=damage_body)
        assert damage.status_code == 200, damage.text
        assert damage.json()['total_damage'] > 0 and damage_dice.call_count > 0


async def test_blocked_last_attack_releases_queued_action_surge(client, db_session, hit_battle, combat_server_dice):
    from services.combat_turn_state_service import DEFAULT_TURN_STATE
    session, _, combat, headers, ward, actor, body = hit_battle
    combat.turn_states = {actor.id: {**DEFAULT_TURN_STATE, 'attacks_made': 1, 'attacks_max': 2,
        'additional_actions_remaining': 1}}
    await db_session.commit()
    combat_server_dice(d20=[10], damage=[3])
    first = await attack(client, hit_battle)
    assert first['attacks_made'] == 2 and first['turn_state']['additional_actions_remaining'] == 1
    url = f'/game/combat/{session.id}'
    done = await client.post(url + '/reaction', headers=headers, json=choice(ward, combat, first['reaction_prompt'], 'shield'))
    assert done.status_code == 200, done.text
    root = (await client.post(url + '/attack-roll', headers=headers, json=body)).json()
    assert not root['hit'] and root['attacks_made'] == 0 and not root['turn_state']['action_used']
    assert root['turn_state']['additional_actions_remaining'] == 0


@pytest.mark.parametrize('kind', ['shield', 'decline'])
async def test_hit_maneuver_is_offered_only_after_defense(client, db_session, hit_battle, combat_server_dice, kind):
    session, _, combat, headers, ward, actor, body = hit_battle
    actor.subclass = 'Battle Master'
    actor.derived = calc_derived('Fighter', 10, actor.ability_scores, actor.subclass)
    actor.class_resources = {'superiority_dice_remaining': 4, 'maneuvers_known': ['trip']}
    await db_session.commit()
    combat_server_dice(d20=[10], damage=[3])
    first = await attack(client, hit_battle)
    url = f'/game/combat/{session.id}'
    await db_session.refresh(combat)
    assert 'maneuver_prompt' not in combat.turn_states[actor.id]['pending_attack']
    done = await client.post(url + '/reaction', headers=headers, json=choice(ward, combat, first['reaction_prompt'], kind))
    assert done.status_code == 200, done.text
    root = (await client.post(url + '/attack-roll', headers=headers, json=body)).json()
    await db_session.refresh(actor)
    assert actor.class_resources['superiority_dice_remaining'] == 4
    assert root['pending_maneuver'] == (kind == 'decline')
    if kind == 'decline':
        prompt = root['reaction_prompt']
        assert any(o['type'] == 'trip_attack' for o in prompt['options'])
        selected = await client.post(url + '/reaction', headers=headers, json={
            'character_id': actor.id, 'combat_id': combat.id, 'reaction_type': 'trip_attack',
            'target_id': ward.id, 'pending_reaction_id': prompt['pending_reaction_id']})
        assert selected.status_code == 200, selected.text
        await db_session.refresh(actor)
        assert actor.class_resources['superiority_dice_remaining'] == 3


async def test_precision_changed_hit_has_its_own_defense_and_updated_receipt(client, db_session,
        hit_battle, combat_server_dice):
    session, _, combat, headers, ward, actor, body = hit_battle
    actor.subclass = 'Battle Master'
    actor.derived = calc_derived('Fighter', 10, actor.ability_scores, actor.subclass)
    actor.class_resources = {'superiority_dice_remaining': 4, 'maneuvers_known': ['precision', 'trip']}
    await db_session.commit()
    combat_server_dice(d20=[5], damage=[3])
    first = await attack(client, hit_battle)
    assert not first['hit'] and first['pending_maneuver']
    url = f'/game/combat/{session.id}'
    precision = {'character_id': actor.id, 'combat_id': combat.id, 'reaction_type': 'precision_attack',
        'target_id': ward.id, 'pending_reaction_id': first['reaction_prompt']['pending_reaction_id']}
    combat_server_dice(d20=[5], damage=[6])
    hit = await client.post(url + '/reaction', headers=headers, json=precision)
    assert hit.status_code == 200, hit.text
    hit = hit.json()
    assert hit['hit'] and hit['pending_defense'] and FRAME not in str(hit)
    done = await client.post(url + '/reaction', headers=headers, json=choice(ward, combat, hit['reaction_prompt'], 'shield'))
    assert done.status_code == 200, done.text
    for suffix, request in [('/attack-roll', body), ('/reaction', precision)]:
        root = (await client.post(url + suffix, headers=headers, json=request)).json()
        assert not root['hit'] and not root['pending_save'] and not root['pending_defense']
    await db_session.refresh(actor)
    assert actor.class_resources['superiority_dice_remaining'] == 3


@pytest.mark.parametrize('stage', ['before', 'after'])
async def test_defense_commit_failure_recovers_without_duplicate_cost(client, db_session,
        hit_battle, combat_server_dice, monkeypatch, stage):
    import services.combat_active_hit_service as service
    session, _, combat, headers, ward, actor, body = hit_battle
    combat_server_dice(d20=[10], damage=[3])
    first = await attack(client, hit_battle)
    request = choice(ward, combat, first['reaction_prompt'], 'shield')
    original = service.commit_revisioned
    async def fail(db, session, **kwargs):
        if stage == 'after': await original(db, session, **kwargs)
        raise RuntimeError('hit confirmation commit fault')
    monkeypatch.setattr(service, 'commit_revisioned', fail)
    url = f'/game/combat/{session.id}'
    with pytest.raises(RuntimeError, match='hit confirmation commit fault'):
        await client.post(url + '/reaction', headers=headers, json=request)
    monkeypatch.setattr(service, 'commit_revisioned', original)
    done = await client.post(url + '/reaction', headers=headers, json=request)
    assert done.status_code == 200, done.text
    await db_session.refresh(ward)
    await db_session.refresh(combat)
    assert ward.spell_slots['1st'] == 2 and combat.turn_states[actor.id]['attacks_made'] == 1
    assert not (await client.post(url + '/attack-roll', headers=headers, json=body)).json()['hit']


async def test_protection_then_shield_does_not_reuse_guards_reaction(client, db_session,
        hit_battle, combat_server_dice):
    session, guard, combat, headers, ward, actor, body = hit_battle
    guard.fighting_style = 'Protection'
    await db_session.commit()
    combat_server_dice(d20=[12, 10], damage=[3])
    first = await attack(client, hit_battle)
    assert first['awaiting_attack']
    url = f'/game/combat/{session.id}'
    guarded = await client.post(url + '/reaction', headers=headers, json=choice(guard, combat, first['reaction_prompt']))
    assert guarded.status_code == 200, guarded.text
    root = (await client.post(url + '/attack-roll', headers=headers, json=body)).json()
    assert root['pending_defense'] and root['d20_rolls'] == [12, 10]
    done = await client.post(url + '/reaction', headers=headers, json=choice(ward, combat, root['reaction_prompt'], 'shield'))
    assert done.status_code == 200, done.text
    await db_session.refresh(combat)
    assert combat.turn_states[guard.id]['reaction_used'] and combat.turn_states[ward.id]['reaction_used']
    assert not (await client.post(url + '/attack-roll', headers=headers, json=body)).json()['hit']


async def test_two_controllers_transfer_private_choice_and_keep_damage_authority(client, db_session,
        hit_battle, sample_user, combat_server_dice, monkeypatch):
    from datetime import datetime
    from api.auth import create_token
    from models import User, SessionMember
    from services.character_control_service import set_character_control
    from services.ws_manager import ws_manager
    session, guard, combat, host, ward, actor, body = hit_battle
    guest = User(id=str(uuid4()), username='hit-confirm-guest', password_hash='not-a-login')
    db_session.add(guest)
    await db_session.flush()
    session.is_multiplayer, session.host_user_id = True, sample_user.id
    actor.is_player, actor.user_id = True, guest.id
    set_character_control(session, actor, user_id=guest.id)
    set_character_control(session, ward, user_id=sample_user.id)
    db_session.add_all([SessionMember(session_id=session.id, user_id=sample_user.id, character_id=guard.id,
        role='host', last_seen_at=datetime.utcnow()), SessionMember(session_id=session.id, user_id=guest.id,
        character_id=actor.id, role='player', last_seen_at=datetime.utcnow())])
    await db_session.commit()
    guest_headers = {'Authorization': f'Bearer {create_token(guest.id, guest.username)}'}
    sent = AsyncMock()
    monkeypatch.setattr(ws_manager, 'send_to_user', sent)
    monkeypatch.setattr(ws_manager, 'online_users', AsyncMock(return_value=[sample_user.id, guest.id]))
    combat_server_dice(d20=[10], damage=[3])
    url = f'/game/combat/{session.id}'
    first = await client.post(url + '/attack-roll', headers=guest_headers, json=body)
    assert first.status_code == 200, first.text
    assert first.json()['pending_defense'] and first.json()['reaction_prompt'] is None
    snapshot = (await client.get(url, headers=host)).json()
    assert 'pending_attack' not in snapshot['turn_states'][actor.id]
    prompt = snapshot['turn_states'][ward.id]['pending_attack_reaction']
    request = choice(ward, combat, prompt, 'decline')
    assert (await client.post(url + '/reaction', headers=guest_headers, json=request)).status_code == 403
    events = [(call.args[1], call.args[2]) for call in sent.await_args_list]
    assert events and all(FRAME not in str(data) for _, data in events)
    assert all('pending_attack_reaction' not in str(data) for uid, data in events if uid == guest.id)
    await db_session.refresh(session)
    set_character_control(session, ward, user_id=guest.id)
    set_character_control(session, actor, user_id=sample_user.id)
    await db_session.commit()
    assert (await client.post(url + '/reaction', headers=host, json=request)).status_code == 403
    done = await client.post(url + '/reaction', headers=guest_headers, json=request)
    assert done.status_code == 200, done.text
    assert (await client.post(url + '/attack-roll', headers=guest_headers, json=body)).status_code == 403
    root = (await client.post(url + '/attack-roll', headers=host, json=body)).json()
    damage_body = {'pending_attack_id': root['pending_attack_id']}
    assert (await client.post(url + '/damage-roll', headers=guest_headers, json=damage_body)).status_code == 403
    final = await client.post(url + '/damage-roll', headers=host, json=damage_body)
    assert final.status_code == 200, final.text
    assert (await client.post(url + '/reaction', headers=guest_headers, json=request)).json() == done.json()


@pytest.mark.parametrize('change', ['reaction_type', 'target_id', 'combat_id', 'pending_reaction_id'])
async def test_foreign_choice_cannot_change_saved_hit(client, db_session, hit_battle, combat_server_dice, change):
    session, _, combat, headers, ward, actor, _ = hit_battle
    combat_server_dice(d20=[10], damage=[3])
    first = await attack(client, hit_battle)
    request = choice(ward, combat, first['reaction_prompt'], 'shield')
    request[change] = 'uncanny_dodge' if change == 'reaction_type' else str(uuid4())
    refused = await client.post(f'/game/combat/{session.id}/reaction', headers=headers, json=request)
    assert refused.status_code == 409, refused.text
    await db_session.refresh(ward)
    await db_session.refresh(combat)
    assert ward.spell_slots['1st'] == 3 and ward.hp_current == 30
    assert FRAME in combat.turn_states[actor.id]


@pytest.mark.parametrize('event,conditions,blocked', [
    ({'attack_total': 15, 'target_ac': 14}, [], 1),
    ({'attack_total': 18, 'target_ac': 14, 'is_crit': True, 'selected_d20': 20}, [], 0),
    ({'attack_total': 18, 'target_ac': 14, 'is_crit': True, 'selected_d20': 19}, [], 0),
    ({'attack_total': 18, 'target_ac': 14, 'is_crit': True, 'forced_crit': 'assassinate', 'selected_d20': 18}, [], 1),
    ({'attack_total': 18, 'target_ac': 14, 'is_crit': True, 'forced_crit': 'assassinate', 'selected_d20': 20}, [], 0),
    ({'attack_total': 20, 'target_ac': 19}, ['shield_spell'], 0),
])
def test_shield_checks_original_critical_and_does_not_stack(event, conditions, blocked):
    from services.combat_reaction_service import build_pending_attack_reaction, calculate_shield_prevention
    pending = build_pending_attack_reaction(attacker_id='source', attacker_name='Source', target_id='ward',
        attack_events=[{**event, 'hit': True, 'damage': 4, 'conditions_before': conditions}])
    assert calculate_shield_prevention(pending) == {'blocked_attacks': blocked, 'damage_prevented': blocked * 4}
