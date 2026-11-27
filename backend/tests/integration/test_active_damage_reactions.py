"""Active weapon damage waits for its defender, keeping original dice and ownership."""
import asyncio
from copy import deepcopy
from unittest.mock import AsyncMock, Mock
from uuid import uuid4

import pytest

from tests.absorb_elements_helpers import prime_absorb_rider
from services.combat_active_damage_service import FRAME
from services.dnd_rules import calc_derived
from tests.integration.test_active_hit_confirmation import hit_battle, attack  # noqa: F401
from tests.integration.test_active_protection import active_battle, protection_battle, incoming_battle, choice  # noqa: F401

pytestmark = pytest.mark.integration


@pytest.fixture
async def damage_battle(db_session, hit_battle, monkeypatch):
    session, _, _, _, ward, _, _ = hit_battle
    from services.character_control_service import set_character_control
    set_character_control(session, ward, user_id=session.user_id)
    ward.char_class, ward.subclass, ward.level = 'Fighter', 'Battle Master', 10
    ward.derived = {**calc_derived('Fighter', 10, ward.ability_scores, 'Battle Master'), 'ac': 14, 'hp_max': 30,
        'resistances': ['slashing']}
    ward.known_spells, ward.prepared_spells = [], []
    ward.class_resources = {'superiority_dice_remaining': 4, 'maneuvers_known': ['parry']}
    import api.combat.reactions as endpoint
    monkeypatch.setattr(endpoint, 'narrate_action', AsyncMock(return_value=None))
    await db_session.commit()
    return hit_battle


async def roll_damage(client, battle):
    session, _, _, headers, _, _, _ = battle
    first = await attack(client, battle)
    assert first['hit'] and not first['pending_defense'] and not first['pending_maneuver']
    request = {'pending_attack_id': first['pending_attack_id']}
    response = await client.post(f'/game/combat/{session.id}/damage-roll', headers=headers, json=request)
    assert response.status_code == 200, response.text
    return response.json(), request


@pytest.mark.parametrize('kind', ['parry', 'decline', 'zero', 'lost_resource', 'uncanny_dodge', 'cutting_words_damage'])
async def test_raw_damage_waits_and_defense_applies_before_resistance_once(client, db_session,
        damage_battle, combat_server_dice, monkeypatch, kind):
    session, _, combat, headers, ward, actor, _ = damage_battle
    if kind == 'uncanny_dodge':
        ward.char_class, ward.subclass, ward.level = 'Rogue', 'Thief', 5
        ward.derived = {**calc_derived('Rogue', 5, ward.ability_scores, 'Thief'), 'ac': 14, 'hp_max': 30,
            'resistances': ['slashing']}
    if kind == 'cutting_words_damage':
        ward.char_class, ward.subclass, ward.level = 'Bard', 'Lore', 10
        ward.derived = {**calc_derived('Bard', 10, ward.ability_scores, 'Lore'), 'ac': 14, 'hp_max': 30,
            'resistances': ['slashing']}
        ward.class_resources = {'bardic_inspiration_remaining': 4}
    await db_session.commit()
    import services.combat_attack_damage_service as damage_service
    rolled = Mock(wraps=damage_service.roll_pending_damage)
    monkeypatch.setattr(damage_service, 'roll_pending_damage', rolled)
    combat_server_dice(d20=[10], damage=[8])
    waiting, request = await roll_damage(client, damage_battle)
    raw = waiting['raw_damage']
    url = f'/game/combat/{session.id}'
    assert waiting['pending_damage'] and waiting['pending_save'] and raw > 0
    assert waiting.get('total_damage') is None and FRAME not in str(waiting)
    assert rolled.call_count == 1
    await db_session.refresh(ward)
    assert ward.hp_current == 30
    snapshot = (await client.get(url, headers=headers)).json()
    assert snapshot['turn_states'][actor.id]['pending_attack']['pending_damage'] and FRAME not in str(snapshot)
    prompt = snapshot['turn_states'][ward.id]['pending_attack_reaction']
    options = [item['type'] for item in prompt['options']]
    assert not {'shield', 'cutting_words', 'hellish_rebuke'}.intersection(options)
    replay = await client.post(url + '/damage-roll', headers=headers, json=request)
    assert replay.json() == waiting and rolled.call_count == 1
    if kind == 'lost_resource':
        ward.class_resources = {**ward.class_resources, 'superiority_dice_remaining': 0}
        await db_session.commit()
        denied = await client.post(url + '/reaction', headers=headers, json=choice(ward, combat, prompt, 'parry'))
        assert denied.status_code == 409
        prompt = (await client.get(url, headers=headers)).json()['turn_states'][ward.id]['pending_attack_reaction']
        assert prompt['can_react'] and not prompt['options']
    selected = 'decline' if kind in {'decline', 'lost_resource'} else 'parry' if kind == 'zero' else kind
    answer = choice(ward, combat, prompt, selected)
    combat_server_dice(d20=[20], damage=[10 if kind == 'zero' else 4])
    results = await asyncio.gather(*(client.post(url + '/reaction', headers=headers, json=answer) for _ in range(2)))
    assert all(result.status_code == 200 for result in results), [r.text for r in results]
    assert results[0].json() == results[1].json()
    done = results[0].json()
    assert done['attack_roll_resumed'] and not done['pending_save'] and FRAME not in str(done)
    assert done['combat_revision'] == waiting['combat_revision'] + 1
    root = (await client.post(url + '/damage-roll', headers=headers, json=request)).json()
    assert not root['pending_damage'] and not root['pending_save']
    assert rolled.call_count == 1 and root['damage_rolls'] == waiting['damage_rolls']
    assert root['raw_damage'] == raw
    if selected == 'parry':
        reduction = done['reaction_effect']['parry']['reduction']
        expected = max(0, raw - reduction) // 2
    elif selected == 'uncanny_dodge': expected = (raw // 2) // 2
    elif selected == 'cutting_words_damage': expected = max(0, raw - 4) // 2
    else: expected = raw // 2
    assert root['total_damage'] == expected
    await db_session.refresh(ward)
    await db_session.refresh(combat)
    assert ward.hp_current == 30 - expected and FRAME not in str(combat.turn_states)
    await db_session.refresh(actor)
    assert actor.condition_durations['eldritch_strike_targets']['targets'][ward.id] == 2
    assert bool(combat.turn_states[ward.id].get('reaction_used')) == (selected != 'decline')
    assert 'pending_attack' not in combat.turn_states[actor.id]
    if selected == 'parry': assert ward.class_resources['superiority_dice_remaining'] == 3
    assert root['damage_resolution_components'][0]['damage_after_resistance'] == expected


@pytest.mark.parametrize('resistant', [False, True])
async def test_absorb_elements_uses_elemental_rider_without_halving_weapon_damage(client, db_session,
        damage_battle, combat_server_dice, resistant):
    session, _, combat, headers, ward, actor, _ = damage_battle
    ward.char_class, ward.subclass, ward.level = 'Wizard', None, 5
    ward.known_spells = ['Absorb Elements']
    ward.spell_slots = {'1st': 0, '2nd': 2}
    ward.class_resources = {}
    ward.derived = {**ward.derived, 'resistances': ['fire'] if resistant else []}
    prime_absorb_rider(actor, combat)
    await db_session.commit()
    combat_server_dice(d20=[10], damage=[5])
    waiting, request = await roll_damage(client, damage_battle)
    prompt = waiting['reaction_prompt']
    absorb_choice = next(item for item in prompt['available_reactions'] if item['type'] == 'absorb_elements')
    assert absorb_choice['type'] == 'absorb_elements'
    answer = choice(ward, combat, prompt, 'absorb_elements')
    url = f'/game/combat/{session.id}'
    done = await client.post(url + '/reaction', headers=headers, json=answer)
    assert done.status_code == 200, done.text
    root = (await client.post(url + '/damage-roll', headers=headers, json=request)).json()
    parts = root['damage_resolution_components']
    fire = next(item for item in parts if item['damage_type'] == 'fire')
    physical = next(item for item in parts if item['damage_type'] == 'slashing')
    assert fire['damage_after_resistance'] == fire['damage_before_resistance'] // 2
    assert physical['damage_after_resistance'] == physical['damage_before_resistance']
    fire_before = fire['damage_before_resistance'] // (2 if resistant else 1)
    actual_fire = fire['damage_after_resistance']
    reduced = fire_before - actual_fire
    assert absorb_choice['damage_prevented'] == reduced
    assert absorb_choice['damage_after_reaction'] == root['total_damage']
    effect = done.json()['reaction_effect']
    assert (effect['original_damage'], effect['reduced_damage'], effect['damage_prevented']) == (
        fire_before, actual_fire, reduced)
    await db_session.refresh(ward)
    await db_session.refresh(actor)
    assert ward.spell_slots == {'1st': 0, '2nd': 1}
    assert ward.class_resources['absorb_elements']['damage_dice'] == '2d6'
    assert 'absorb_elements' not in actor.class_resources
    assert (await client.post(url + '/reaction', headers=headers, json=answer)).json() == done.json()


@pytest.mark.parametrize('phase,stage', [('roll', 'before'), ('roll', 'after'), ('choice', 'before'), ('choice', 'after')])
async def test_commit_failure_restores_roll_or_decision_without_double_payment(client, db_session,
        damage_battle, combat_server_dice, monkeypatch, phase, stage):
    import services.combat_active_damage_service as service
    session, _, combat, headers, ward, actor, _ = damage_battle
    prime_absorb_rider(actor, combat)
    await db_session.commit()
    combat_server_dice(d20=[10], damage=[5])
    if phase == 'roll':
        first = await attack(client, damage_battle)
        request, suffix = {'pending_attack_id': first['pending_attack_id']}, '/damage-roll'
    else:
        waiting, _ = await roll_damage(client, damage_battle)
        request, suffix = choice(ward, combat, waiting['reaction_prompt'], 'parry'), '/reaction'
    original = service.commit_revisioned
    async def fail(db, session, **kwargs):
        if stage == 'after': await original(db, session, **kwargs)
        raise RuntimeError('active damage commit fault')
    monkeypatch.setattr(service, 'commit_revisioned', fail)
    url = f'/game/combat/{session.id}'
    with pytest.raises(RuntimeError, match='active damage commit fault'):
        await client.post(url + suffix, headers=headers, json=request)
    monkeypatch.setattr(service, 'commit_revisioned', original)
    result = await client.post(url + suffix, headers=headers, json=request)
    assert result.status_code == 200, result.text
    await db_session.refresh(ward)
    assert ward.class_resources['superiority_dice_remaining'] == (4 if phase == 'roll' else 3)
    await db_session.refresh(combat)
    assert combat.turn_states[actor.id]['attacks_made'] == 1
    await db_session.refresh(actor)
    assert 'absorb_elements' not in actor.class_resources
    assert (await client.post(url + suffix, headers=headers, json=request)).json() == result.json()


async def test_declined_shield_can_parry_but_shield_cannot_be_used_after_damage_roll(client, db_session,
        damage_battle, combat_server_dice):
    session, _, combat, headers, ward, _, _ = damage_battle
    ward.known_spells, ward.spell_slots = ['Shield'], {'1st': 3}
    await db_session.commit()
    combat_server_dice(d20=[10], damage=[8])
    first = await attack(client, damage_battle)
    assert first['pending_defense']
    url = f'/game/combat/{session.id}'
    declined = await client.post(url + '/reaction', headers=headers, json=choice(ward, combat, first['reaction_prompt'], 'decline'))
    assert declined.status_code == 200, declined.text
    request = {'pending_attack_id': first['pending_attack_id']}
    waiting = (await client.post(url + '/damage-roll', headers=headers, json=request)).json()
    assert waiting['pending_damage']
    prompt = waiting['reaction_prompt']
    assert [item['type'] for item in prompt['options']] == ['parry']
    assert (await client.post(url + '/reaction', headers=headers, json=choice(ward, combat, prompt, 'shield'))).status_code == 409
    done = await client.post(url + '/reaction', headers=headers, json=choice(ward, combat, prompt, 'parry'))
    assert done.status_code == 200, done.text
    await db_session.refresh(ward)
    assert ward.spell_slots == {'1st': 3} and ward.class_resources['superiority_dice_remaining'] == 3


async def test_parry_to_zero_preserves_hit_maneuver_and_paid_attack(client, db_session, damage_battle, combat_server_dice):
    session, _, combat, headers, ward, actor, body = damage_battle
    actor.subclass = 'Battle Master'
    actor.derived = calc_derived('Fighter', 10, actor.ability_scores, actor.subclass)
    actor.class_resources = {'superiority_dice_remaining': 4, 'maneuvers_known': ['trip']}
    ward.class_resources = {**ward.class_resources, 'indomitable_remaining': 0}
    await db_session.commit()
    combat_server_dice(d20=[10], damage=[1])
    first = await attack(client, damage_battle)
    assert first['pending_maneuver']
    url = f'/game/combat/{session.id}'
    combat_server_dice(d20=[1], damage=[1])
    selected = await client.post(url + '/reaction', headers=headers, json={
        'character_id': actor.id, 'combat_id': combat.id, 'reaction_type': 'trip_attack',
        'target_id': ward.id, 'pending_reaction_id': first['reaction_prompt']['pending_reaction_id']})
    assert selected.status_code == 200, selected.text
    request = {'pending_attack_id': first['pending_attack_id']}
    waiting = (await client.post(url + '/damage-roll', headers=headers, json=request)).json()
    assert waiting['pending_damage']
    await db_session.refresh(ward)
    assert 'prone' not in ward.conditions  # Wait until the damage is applied.
    combat_server_dice(d20=[20], damage=[10])
    done = await client.post(url + '/reaction', headers=headers, json=choice(ward, combat, waiting['reaction_prompt'], 'parry'))
    assert done.status_code == 200, done.text
    root = (await client.post(url + '/damage-roll', headers=headers, json=request)).json()
    assert root['total_damage'] == 0 and root['maneuver_effect']['name'] == 'trip'
    await db_session.refresh(ward)
    await db_session.refresh(actor)
    assert ward.hp_current == 30 and 'prone' in ward.conditions
    assert actor.class_resources['superiority_dice_remaining'] == 3
    assert ward.class_resources['superiority_dice_remaining'] == 3
    assert (await client.post(url + '/attack-roll', headers=headers, json=body)).json()['hit']


async def test_confirmed_sneak_and_absorb_rider_are_consumed_once_even_if_parried_to_zero(client, db_session,
        damage_battle, combat_server_dice):
    session, _, combat, headers, ward, actor, _ = damage_battle
    actor.char_class, actor.subclass, actor.level = 'Rogue', 'Thief', 5
    actor.derived = calc_derived('Rogue', 5, actor.ability_scores, actor.subclass)
    actor.equipment = {'weapons': [{'name': 'Shortsword', 'equipped': True}]}
    prime_absorb_rider(actor, combat)
    ward.conditions = ['restrained']
    await db_session.commit()
    combat_server_dice(d20=[15], damage=[1])
    waiting, request = await roll_damage(client, damage_battle)
    await db_session.refresh(actor)
    marker = deepcopy(actor.class_resources['sneak_attack_turn'])
    assert 'absorb_elements' not in actor.class_resources
    combat_server_dice(d20=[20], damage=[10])
    url = f'/game/combat/{session.id}'
    done = await client.post(url + '/reaction', headers=headers, json=choice(ward, combat, waiting['reaction_prompt'], 'parry'))
    assert done.status_code == 200, done.text
    root = (await client.post(url + '/damage-roll', headers=headers, json=request)).json()
    assert root['total_damage'] == 0 and root['sneak_attack_damage'] > 0
    await db_session.refresh(actor)
    assert actor.class_resources['sneak_attack_turn'] == marker and 'absorb_elements' not in actor.class_resources


async def test_two_controllers_recover_the_same_damage_after_control_transfer(client, db_session,
        damage_battle, sample_user, combat_server_dice, monkeypatch):
    from datetime import datetime
    from api.auth import create_token
    from models import User, SessionMember
    from services.character_control_service import set_character_control
    from services.ws_manager import ws_manager
    session, guard, combat, host, ward, actor, body = damage_battle
    guest = User(id=str(uuid4()), username='damage-choice-guest', password_hash='not-a-login')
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
    combat_server_dice(d20=[10], damage=[8])
    url = f'/game/combat/{session.id}'
    first = await client.post(url + '/attack-roll', headers=guest_headers, json=body)
    assert first.status_code == 200, first.text
    request = {'pending_attack_id': first.json()['pending_attack_id']}
    waiting = await client.post(url + '/damage-roll', headers=guest_headers, json=request)
    assert waiting.status_code == 200, waiting.text
    assert waiting.json()['pending_damage'] and waiting.json()['reaction_prompt'] is None
    snapshot = (await client.get(url, headers=host)).json()
    prompt = snapshot['turn_states'][ward.id]['pending_attack_reaction']
    answer = choice(ward, combat, prompt, 'parry')
    assert (await client.post(url + '/reaction', headers=guest_headers, json=answer)).status_code == 403
    assert (await client.post(url + '/damage-roll', headers=host, json=request)).status_code == 403
    events = [(call.args[1], call.args[2]) for call in sent.await_args_list]
    assert events and all(FRAME not in str(data) for _, data in events)
    assert all('pending_attack_reaction' not in str(data) for uid, data in events if uid == guest.id)
    await db_session.refresh(session)
    set_character_control(session, ward, user_id=guest.id)
    set_character_control(session, actor, user_id=sample_user.id)
    await db_session.commit()
    assert (await client.post(url + '/reaction', headers=host, json=answer)).status_code == 403
    combat_server_dice(d20=[20], damage=[4])
    done = await client.post(url + '/reaction', headers=guest_headers, json=answer)
    assert done.status_code == 200, done.text
    assert (await client.post(url + '/damage-roll', headers=guest_headers, json=request)).status_code == 403
    root = (await client.post(url + '/damage-roll', headers=host, json=request)).json()
    assert not root['pending_damage'] and root['damage_rolls'] == waiting.json()['damage_rolls']
    events = [(call.args[1], call.args[2]) for call in sent.await_args_list]
    assert all(FRAME not in str(data) for _, data in events)
    settled = [data for _, data in events if data.get('action') == 'attack' and data.get('total_damage') is not None]
    assert settled and all(data['total_damage'] == root['total_damage'] for data in settled)
    for data in settled:
        assert data['target_new_hp'] == root['target_new_hp']
        assert data['damage_type'] == root['damage_type']
        assert data['damage_roll'] == root['damage_roll']
        assert data['damage_resolution_components'] == root['damage_resolution_components']
        assert data['attack_result']['attack_total'] == first.json()['attack_total']
    assert (await client.post(url + '/reaction', headers=guest_headers, json=answer)).json() == done.json()


@pytest.mark.parametrize('kind', ['ranged', 'immune_element'])
async def test_ineligible_defense_does_not_create_a_waiting_frame(client, db_session,
        damage_battle, combat_server_dice, kind):
    session, _, combat, headers, ward, actor, body = damage_battle
    if kind == 'ranged':
        actor.equipment = {'weapons': [{'name': 'Longbow', 'equipped': True, 'ammo': 3}]}
        combat.entity_positions = {**combat.entity_positions, actor.id: {'x': 9, 'y': 5}}
        body['action_type'] = 'ranged'
    else:
        ward.char_class, ward.subclass, ward.level = 'Wizard', None, 5
        ward.known_spells, ward.spell_slots = ['Absorb Elements'], {'1st': 2}
        ward.class_resources = {}
        ward.derived = {**ward.derived, 'immunities': ['fire']}
        prime_absorb_rider(actor, combat)
    await db_session.commit()
    combat_server_dice(d20=[15], damage=[5])
    result, _ = await roll_damage(client, damage_battle)
    assert not result['pending_damage'] and result['total_damage'] > 0
    await db_session.refresh(combat)
    assert FRAME not in str(combat.turn_states) and 'pending_attack_reaction' not in str(combat.turn_states)
    await db_session.refresh(ward)
    if kind == 'immune_element': assert ward.spell_slots['1st'] == 2


@pytest.mark.parametrize('change', ['combat_id', 'pending_reaction_id', 'target_id', 'reaction_type'])
async def test_tampering_cannot_change_damage_or_pay_defense(client, db_session,
        damage_battle, combat_server_dice, change):
    session, _, combat, headers, ward, actor, _ = damage_battle
    combat_server_dice(d20=[10], damage=[8])
    waiting, _ = await roll_damage(client, damage_battle)
    request = choice(ward, combat, waiting['reaction_prompt'], 'parry')
    request[change] = 'shield' if change == 'reaction_type' else str(uuid4())
    refused = await client.post(f'/game/combat/{session.id}/reaction', headers=headers, json=request)
    assert refused.status_code == 409, refused.text
    await db_session.refresh(ward)
    await db_session.refresh(combat)
    assert ward.hp_current == 30 and ward.class_resources['superiority_dice_remaining'] == 4
    assert FRAME in combat.turn_states[actor.id]
