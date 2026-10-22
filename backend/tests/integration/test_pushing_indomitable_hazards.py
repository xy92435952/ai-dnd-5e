"""A paid pushing hit waits at each entered hazard without repeating damage."""
import asyncio
from copy import deepcopy
from uuid import uuid4
from unittest.mock import AsyncMock

import pytest

from models import Character
from services.character_control_service import set_character_control
from services.combat_turn_state_service import DEFAULT_TURN_STATE
from services.dnd_rules import calc_derived
from tests.integration.test_battle_master_trip import trip_battle, battle  # noqa: F401
from tests.integration.test_indomitable_hazards import choice

pytestmark = pytest.mark.integration

HAZARD = {'type': 'hazard', 'label': 'Fire jet', 'damage_dice': '1d6', 'damage_type': 'fire',
    'save_dc': 12, 'save_ability': 'dex', 'half_on_save': True}


@pytest.fixture
async def pushing_battle(db_session, trip_battle, monkeypatch):
    session, combat, hero, headers, body, _ = trip_battle
    scores = dict(str=10, dex=10, con=14, int=10, wis=10, cha=10)
    ward = Character(id=str(uuid4()), session_id=session.id, user_id=hero.user_id,
        name='Pushed fighter', race='Human', char_class='Fighter', subclass='Champion', level=13,
        ability_scores=scores, derived={**calc_derived('Fighter', 13, scores, 'Champion'), 'ac': 10},
        hp_current=100, class_resources={'indomitable_remaining': 2}, is_player=False)
    db_session.add(ward)
    hero.class_resources = {**hero.class_resources, 'maneuvers_known': ['pushing']}
    session.game_state = {**session.game_state, 'companion_ids': [ward.id]}
    set_character_control(session, ward, user_id=hero.user_id)
    combat.turn_order = [*combat.turn_order, {'character_id': ward.id, 'is_player': False}]
    combat.entity_positions = {**combat.entity_positions, ward.id: {'x': 5, 'y': 6}}
    combat.turn_states = {**combat.turn_states, ward.id: {**DEFAULT_TURN_STATE,
        'movement_used': 3, 'bonus_action_used': True}}
    combat.grid_data = {'5_7': deepcopy(HAZARD)}
    await db_session.commit()
    monkeypatch.setattr('api.combat._shared._resolve_opportunity_attacks',
        AsyncMock(side_effect=AssertionError('forced movement cannot provoke')))
    return session, combat, hero, ward, headers, f'/game/combat/{session.id}', {**body, 'target_id': ward.id}


async def prepare_hit(client, fixture, dice, target_headers=None):
    _, combat, hero, ward, headers, url, body = fixture
    dice(d20=[19], damage=[3])
    first = await client.post(url + '/attack-roll', headers=headers, json=body)
    assert first.status_code == 200 and first.json()['pending_maneuver'], first.text
    dice(d20=[1], damage=[3])
    selected = await client.post(url + '/reaction', headers=headers, json={
        'character_id': hero.id, 'combat_id': combat.id, 'reaction_type': 'pushing_attack',
        'target_id': ward.id, 'maneuver_distance_ft': 15,
        'pending_reaction_id': first.json()['reaction_prompt']['pending_reaction_id']})
    assert selected.status_code == 200 and selected.json()['pending_save'], selected.text
    prompt = (await client.get(url, headers=target_headers or headers)).json()['turn_states'][ward.id]['pending_indomitable']
    passed = await client.post(url + '/reaction', headers=target_headers or headers, json=choice(ward, combat, prompt, 'decline'))
    assert passed.status_code == 200 and not passed.json()['pending_save'], passed.text
    return {'pending_attack_id': first.json()['pending_attack_id']}


@pytest.mark.parametrize('kind,reroll,damage,remaining', [
    ('indomitable', 18, 2, 1), ('indomitable', 1, 5, 1), ('decline', 18, 5, 2)])
async def test_push_waits_after_entering_hazard_and_replays_settled_damage(client, db_session, pushing_battle,
        combat_server_dice, monkeypatch, kind, reroll, damage, remaining):
    _, combat, hero, ward, headers, url, _ = pushing_battle
    body = await prepare_hit(client, pushing_battle, combat_server_dice)
    narrator = AsyncMock(return_value=None)
    monkeypatch.setattr('api.combat.attack_rolls.narrate_action', narrator)
    combat_server_dice(d20=[1], damage=[5])
    first = await client.post(url + '/damage-roll', headers=headers, json=body)
    assert first.status_code == 200, first.text
    pending = first.json()
    assert pending['pending_save'] and pending['pending_movement'] and not pending['pending_concentration']
    effect = pending['maneuver_effect']
    assert effect['to'] == {'x': 5, 'y': 7} and effect['distance_ft'] == 5 and not effect['hazards']
    assert 'pending_active_aftermath' not in str(pending) and 'pushing_progress' not in str(pending)
    await db_session.refresh(ward)
    await db_session.refresh(hero)
    after_weapon = ward.hp_current
    assert after_weapon == 100 - pending['total_damage']
    assert hero.class_resources['superiority_dice_remaining'] == 2
    assert (await client.post(url + '/damage-roll', headers=headers, json=body)).json() == pending
    snapshot = (await client.get(url, headers=headers)).json()
    assert snapshot['entity_positions'][ward.id] == {'x': 5, 'y': 7}
    prompt = snapshot['turn_states'][ward.id]['pending_indomitable']
    assert 'continuation' not in prompt
    decision = choice(ward, combat, prompt, kind)
    combat_server_dice(d20=[reroll], damage=[1])
    a, b = await asyncio.gather(*(client.post(url + '/reaction', headers=headers, json=decision) for _ in range(2)))
    assert a.status_code == b.status_code == 200, (a.text, b.text)
    assert a.json() == b.json() and not a.json()['pending_save'] and not a.json()['pending_movement']
    final = (await client.post(url + '/damage-roll', headers=headers, json=body)).json()
    assert not final['pending_save'] and not final['pending_movement']
    assert final['maneuver_effect']['distance_ft'] == 15
    assert final['target_state']['position'] == {'x': 5, 'y': 9}
    assert a.json()['target_state']['position'] == {'x': 5, 'y': 9}
    assert len(final['maneuver_effect']['hazards']) == 1
    assert final['maneuver_effect']['hazards'][0]['rolled_damage'] == 5
    assert final['maneuver_effect']['hazards'][0]['damage'] == damage
    assert final['damage_roll'] == pending['damage_roll'] and final['total_damage'] == pending['total_damage']
    await db_session.refresh(ward)
    await db_session.refresh(combat)
    assert ward.hp_current == after_weapon - damage and ward.class_resources['indomitable_remaining'] == remaining
    state = combat.turn_states[ward.id]
    assert state['movement_used'] == 3 and state['bonus_action_used'] and not state['reaction_used']
    assert combat.turn_states[hero.id]['attacks_made'] == 1
    narrator.assert_awaited_once()
    assert '推离15尺' in a.json()['narration']


async def test_two_hazards_keep_first_child_and_weapon_receipts_current(client, db_session, pushing_battle, combat_server_dice):
    _, combat, _, ward, headers, url, _ = pushing_battle
    combat.grid_data = {'5_7': deepcopy(HAZARD), '5_8': deepcopy(HAZARD)}
    await db_session.commit()
    body = await prepare_hit(client, pushing_battle, combat_server_dice)
    combat_server_dice(d20=[1], damage=[5])
    pending = (await client.post(url + '/damage-roll', headers=headers, json=body)).json()
    first_choice = choice(ward, combat, pending['reaction_prompt'])
    combat_server_dice(d20=[18, 1], damage=[4])
    middle = await client.post(url + '/reaction', headers=headers, json=first_choice)
    assert middle.status_code == 200 and middle.json()['pending_save'], middle.text
    assert middle.json()['entity_positions'][ward.id] == {'x': 5, 'y': 8}
    assert len(middle.json()['maneuver_effect']['hazards']) == 1
    assert (await client.post(url + '/reaction', headers=headers, json=first_choice)).json() == middle.json()
    combat_server_dice(d20=[18], damage=[1])
    last = await client.post(url + '/reaction', headers=headers, json=choice(ward, combat, middle.json()['reaction_prompt']))
    assert last.status_code == 200 and not last.json()['pending_save'], last.text
    root = (await client.post(url + '/damage-roll', headers=headers, json=body)).json()
    old = (await client.post(url + '/reaction', headers=headers, json=first_choice)).json()
    assert old['maneuver_effect'] == root['maneuver_effect'] == last.json()['maneuver_effect']
    assert old['entity_positions'][ward.id] == {'x': 5, 'y': 9} and not old['pending_movement']
    assert [h['damage'] for h in root['maneuver_effect']['hazards']] == [2, 2]
    await db_session.refresh(ward)
    assert ward.hp_current == 100 - root['total_damage'] - 4
    assert ward.class_resources['indomitable_remaining'] == 0


@pytest.mark.parametrize('keep_concentration', [True, False])
async def test_weapon_concentration_precedes_push_and_environment_choice(client, db_session, pushing_battle,
        combat_server_dice, keep_concentration):
    _, combat, _, ward, headers, url, _ = pushing_battle
    ward.concentration = 'Bless'
    await db_session.commit()
    body = await prepare_hit(client, pushing_battle, combat_server_dice)
    combat_server_dice(d20=[1], damage=[5])
    first = await client.post(url + '/damage-roll', headers=headers, json=body)
    assert first.status_code == 200 and first.json()['pending_concentration'], first.text
    assert first.json()['maneuver_effect']['distance_ft'] == 0
    assert first.json()['target_state']['position'] == {'x': 5, 'y': 6}
    concentration = choice(ward, combat, first.json()['reaction_prompt'], 'indomitable' if keep_concentration else 'decline')
    combat_server_dice(d20=[18, 1] if keep_concentration else [1], damage=[5])
    pending = await client.post(url + '/reaction', headers=headers, json=concentration)
    assert pending.status_code == 200 and pending.json()['pending_save'], pending.text
    assert not pending.json()['pending_concentration']
    assert pending.json()['maneuver_effect']['to'] == {'x': 5, 'y': 7}
    combat_server_dice(d20=[18], damage=[1])
    done = await client.post(url + '/reaction', headers=headers, json=choice(ward, combat, pending.json()['reaction_prompt']))
    assert done.status_code == 200 and not done.json()['pending_movement'], done.text
    final = (await client.post(url + '/damage-roll', headers=headers, json=body)).json()
    assert final['target_new_hp'] == 100 - first.json()['total_damage'] - 2
    assert final['target_state']['position'] == {'x': 5, 'y': 9}
    previous = (await client.post(url + '/reaction', headers=headers, json=concentration)).json()
    assert previous['maneuver_effect'] == final['maneuver_effect'] and not previous['pending_save']


@pytest.mark.parametrize('phase', ['damage', 'save'])
@pytest.mark.parametrize('after_commit', [False, True])
async def test_pushing_hazard_recovers_commit_failure(client, db_session, pushing_battle,
        combat_server_dice, monkeypatch, phase, after_commit):
    from api.combat import attack_rolls
    from services import combat_pushing_hazard_service
    _, combat, hero, ward, headers, url, _ = pushing_battle
    damage_body = await prepare_hit(client, pushing_battle, combat_server_dice)
    combat_server_dice(d20=[1], damage=[5])
    command, endpoint, module = damage_body, '/damage-roll', attack_rolls
    if phase == 'save':
        initial = await client.post(url + endpoint, headers=headers, json=command)
        assert initial.status_code == 200, initial.text
        command = choice(ward, combat, initial.json()['reaction_prompt'])
        endpoint, module = '/reaction', combat_pushing_hazard_service
        combat_server_dice(d20=[18], damage=[1])
    commit = module.commit_revisioned
    async def fail(db, session, **kwargs):
        if after_commit: await commit(db, session, **kwargs)
        raise RuntimeError('pushing commit response lost')
    monkeypatch.setattr(module, 'commit_revisioned', fail)
    with pytest.raises(RuntimeError, match='pushing commit response lost'):
        await client.post(url + endpoint, headers=headers, json=command)
    monkeypatch.setattr(module, 'commit_revisioned', commit)
    combat_server_dice(d20=[18 if phase == 'save' else 1], damage=[1 if phase == 'save' else 5])
    recovered = await client.post(url + endpoint, headers=headers, json=command)
    assert recovered.status_code == 200, recovered.text
    if phase == 'damage':
        combat_server_dice(d20=[18], damage=[1])
        done = await client.post(url + '/reaction', headers=headers,
            json=choice(ward, combat, recovered.json()['reaction_prompt']))
        assert done.status_code == 200, done.text
    final = (await client.post(url + '/damage-roll', headers=headers, json=damage_body)).json()
    assert not final['pending_save'] and not final['pending_movement']
    assert final['maneuver_effect']['distance_ft'] == 15 and len(final['maneuver_effect']['hazards']) == 1
    await db_session.refresh(hero)
    await db_session.refresh(ward)
    await db_session.refresh(combat)
    assert ward.hp_current == 100 - final['total_damage'] - 2
    assert ward.class_resources['indomitable_remaining'] == 1
    assert hero.class_resources['superiority_dice_remaining'] == 2 and combat.turn_states[hero.id]['attacks_made'] == 1


@pytest.mark.parametrize('kind', ['attack', 'move'])
async def test_hazard_finishes_before_ready_and_next_push_step(client, db_session, pushing_battle,
        combat_server_dice, monkeypatch, kind):
    session, combat, _, ward, headers, url, _ = pushing_battle
    enemy = {'id': 'archer', 'name': 'Ready archer', 'hp_current': 30,
        'derived': {'ac': 12, 'hp_max': 30, 'attack_bonus': 5, 'damage_dice': '1d6', 'damage_modifier': 0},
        'actions': [{'name': 'Bow', 'damage': '1d6', 'attack_bonus': 5, 'range': 60}]}
    session.game_state = {**session.game_state, 'enemies': [*session.game_state['enemies'], enemy]}
    combat.entity_positions = {**combat.entity_positions, 'archer': {'x': 6, 'y': 8}}
    combat.turn_order = [*combat.turn_order, {'character_id': 'archer', 'is_enemy': True}]
    combat.turn_states = {**combat.turn_states, 'archer': {'movement_max': 6, 'ready_action': {
        'action_type': kind, 'trigger': 'target_moves', 'target_id': ward.id, 'is_ranged': True,
        **({'move_to': {'x': 5, 'y': 8}} if kind == 'move' else {})}}}
    await db_session.commit()
    oa = AsyncMock(return_value=[])
    monkeypatch.setattr('api.combat._shared._resolve_opportunity_attacks', oa)
    body = await prepare_hit(client, pushing_battle, combat_server_dice)
    combat_server_dice(d20=[1], damage=[5])
    waiting = await client.post(url + '/damage-roll', headers=headers, json=body)
    assert waiting.status_code == 200, waiting.text
    await db_session.refresh(combat)
    assert combat.turn_states['archer'].get('ready_action') and not combat.turn_states['archer'].get('reaction_used')
    combat_server_dice(d20=[18, 15], damage=[1])
    done = await client.post(url + '/reaction', headers=headers, json=choice(ward, combat, waiting.json()['reaction_prompt']))
    assert done.status_code == 200 and not done.json()['pending_save'], done.text
    final = (await client.post(url + '/damage-roll', headers=headers, json=body)).json()
    effect = final['maneuver_effect']
    assert len(effect['ready_action_results']) == 1 and len(effect['hazards']) == 1
    await db_session.refresh(combat)
    assert combat.turn_states['archer']['reaction_used']
    if kind == 'move':
        assert effect['distance_ft'] == 5 and effect['blocked_by'] == 'occupied'
        assert combat.entity_positions[ward.id] == {'x': 5, 'y': 7}
        assert effect['ready_action_results'][0]['distance_ft'] == 5
        assert combat.entity_positions['archer'] == {'x': 5, 'y': 8}
        oa.assert_not_called()  # The archer stays within the ward's reach.
    else:
        assert effect['distance_ft'] == 15
        oa.assert_not_called()
        await db_session.refresh(ward)
        assert ward.hp_current == 100 - final['total_damage'] - 2 - effect['ready_action_results'][0]['damage']


@pytest.mark.parametrize('handoff', [False, True])
async def test_pushed_player_owns_private_hazard_choice(client, db_session, pushing_battle,
        combat_server_dice, monkeypatch, handoff):
    from datetime import datetime
    from api.auth import create_token
    from models import User, SessionMember
    from services.ws_manager import ws_manager
    session, combat, hero, ward, host, url, _ = pushing_battle
    guest = User(id=str(uuid4()), username='pushing-guest', password_hash='unused')
    db_session.add(guest)
    await db_session.flush()
    session.is_multiplayer, session.host_user_id = True, hero.user_id
    ward.user_id, ward.is_player = guest.id, True
    set_character_control(session, ward, user_id=guest.id)
    db_session.add_all([SessionMember(session_id=session.id, user_id=hero.user_id, character_id=hero.id,
        role='host', last_seen_at=datetime.utcnow()), SessionMember(session_id=session.id, user_id=guest.id,
        character_id=ward.id, role='player', last_seen_at=datetime.utcnow())])
    await db_session.commit()
    guest_auth = {'Authorization': f'Bearer {create_token(guest.id, guest.username)}'}
    body = await prepare_hit(client, pushing_battle, combat_server_dice, guest_auth)
    sent = AsyncMock()
    monkeypatch.setattr(ws_manager, 'send_to_user', sent)
    monkeypatch.setattr(ws_manager, 'online_users', AsyncMock(return_value=[hero.user_id, guest.id]))
    combat_server_dice(d20=[1], damage=[5])
    first = await client.post(url + '/damage-roll', headers=host, json=body)
    assert first.status_code == 200 and first.json()['pending_pushing'], first.text
    assert first.json()['reaction_prompt'] is None
    events = [(call.args[1], call.args[2]) for call in sent.await_args_list]
    assert events and all('pushing_progress' not in str(data) and 'pending_active_aftermath' not in str(data) for _, data in events)
    assert all('pending_indomitable' not in str(data) for uid, data in events if uid == hero.user_id)
    prompt = (await client.get(url, headers=guest_auth)).json()['turn_states'][ward.id]['pending_indomitable']
    assert 'continuation' not in prompt
    decision = choice(ward, combat, prompt)
    assert (await client.post(url + '/reaction', headers=host, json=decision)).status_code == 403
    if handoff:
        await db_session.refresh(session)
        set_character_control(session, ward, user_id=hero.user_id)
        await db_session.commit()
        assert (await client.post(url + '/reaction', headers=guest_auth, json=decision)).status_code == 403
    combat_server_dice(d20=[18], damage=[1])
    done = await client.post(url + '/reaction', headers=host if handoff else guest_auth, json=decision)
    assert done.status_code == 200 and not done.json()['pending_save'], done.text
    final = (await client.post(url + '/damage-roll', headers=host, json=body)).json()
    assert final['target_state']['position'] == {'x': 5, 'y': 9} and not final['pending_pushing']
    await db_session.refresh(ward)
    assert ward.hp_current == 100 - final['total_damage'] - 2


@pytest.mark.parametrize('mode', ['resource_lost', 'displaced', 'wrong_target', 'down', 'grapple', 'success', 'no_resource', 'ai'])
async def test_pushing_hazard_state_boundaries(client, db_session, pushing_battle, combat_server_dice, mode):
    session, combat, _, ward, headers, url, _ = pushing_battle
    body = await prepare_hit(client, pushing_battle, combat_server_dice)
    await db_session.refresh(ward)
    await db_session.refresh(session)
    if mode == 'grapple':
        ward.conditions = ['grappled']
        ward.condition_durations = {'grappled': {'source_id': 'target'}}
    if mode == 'no_resource': ward.class_resources = {'indomitable_remaining': 0}
    if mode == 'ai': set_character_control(session, ward, user_id=None)
    await db_session.commit()
    combat_server_dice(d20=[18] if mode == 'success' else [1, 18] if mode == 'ai' else [1], damage=[5])
    first = await client.post(url + '/damage-roll', headers=headers, json=body)
    assert first.status_code == 200, first.text
    if mode in {'success', 'no_resource', 'ai'}:
        assert not first.json()['pending_save'] and not first.json()['pending_movement']
        effect = first.json()['maneuver_effect']
        assert effect['distance_ft'] == 15 and effect['hazards'][0]['damage'] == (5 if mode == 'no_resource' else 2)
        await db_session.refresh(ward)
        assert ward.class_resources['indomitable_remaining'] == (1 if mode == 'ai' else 2 if mode == 'success' else 0)
        return
    await db_session.refresh(ward)
    await db_session.refresh(combat)
    if mode == 'resource_lost': ward.class_resources = {**ward.class_resources, 'indomitable_remaining': 0}
    if mode == 'displaced': combat.entity_positions = {**combat.entity_positions, ward.id: {'x': 4, 'y': 7}}
    if mode == 'down': ward.hp_current = 1
    if mode == 'grapple': assert 'grappled' not in ward.conditions
    await db_session.commit()
    answer = choice(ward, combat, first.json()['reaction_prompt'], 'decline' if mode == 'down' else 'indomitable')
    if mode == 'wrong_target': answer['target_id'] = 'target'
    combat_server_dice(d20=[18], damage=[1])
    done = await client.post(url + '/reaction', headers=headers, json=answer)
    if mode in {'displaced', 'wrong_target'}:
        assert done.status_code == 409, done.text
        await db_session.refresh(ward)
        assert ward.class_resources['indomitable_remaining'] == 2
        return
    if mode == 'resource_lost':
        assert done.status_code == 400, done.text
        done = await client.post(url + '/reaction', headers=headers,
            json=choice(ward, combat, first.json()['reaction_prompt'], 'decline'))
    assert done.status_code == 200 and not done.json()['pending_movement'], done.text
    final = (await client.post(url + '/damage-roll', headers=headers, json=body)).json()
    assert final['target_state']['position'] == {'x': 5, 'y': 9}
    if mode == 'down':
        assert final['target_new_hp'] == 0 and not final['combat_over']
        assert 'unconscious' in final['target_state']['conditions']
    if mode == 'grapple': assert 'grappled' not in final['target_state']['conditions']


async def test_parry_then_push_hazard_updates_original_defense_receipt(client, db_session, pushing_battle, combat_server_dice):
    _, combat, _, ward, headers, url, _ = pushing_battle
    body = await prepare_hit(client, pushing_battle, combat_server_dice)
    await db_session.refresh(ward)
    ward.subclass = 'Battle Master'
    ward.derived = {**calc_derived('Fighter', 13, ward.ability_scores, ward.subclass), 'ac': 10}
    ward.class_resources = {**ward.class_resources, 'maneuvers_known': ['parry'], 'superiority_dice_remaining': 3}
    await db_session.commit()
    combat_server_dice(d20=[1], damage=[5])
    rolled = await client.post(url + '/damage-roll', headers=headers, json=body)
    assert rolled.status_code == 200 and rolled.json()['pending_damage'], rolled.text
    parry = choice(ward, combat, rolled.json()['reaction_prompt'], 'parry')
    combat_server_dice(d20=[1], damage=[1, 5])
    pending = await client.post(url + '/reaction', headers=headers, json=parry)
    assert pending.status_code == 200 and pending.json()['pending_pushing'], pending.text
    before = (await client.post(url + '/damage-roll', headers=headers, json=body)).json()
    combat_server_dice(d20=[18], damage=[1])
    done = await client.post(url + '/reaction', headers=headers, json=choice(ward, combat, pending.json()['reaction_prompt']))
    assert done.status_code == 200 and not done.json()['pending_save'], done.text
    final = (await client.post(url + '/damage-roll', headers=headers, json=body)).json()
    previous = (await client.post(url + '/reaction', headers=headers, json=parry)).json()
    assert final['damage_roll'] == before['damage_roll'] and final['total_damage'] == before['total_damage']
    assert previous['maneuver_effect'] == final['maneuver_effect'] and not previous['pending_pushing']
    assert previous['target_state']['position'] == {'x': 5, 'y': 9}
    await db_session.refresh(ward)
    assert ward.hp_current == 100 - final['total_damage'] - 2
    assert ward.class_resources['superiority_dice_remaining'] == 2 and ward.class_resources['indomitable_remaining'] == 1


@pytest.mark.parametrize('change', ['position', 'obstacle'])
async def test_delayed_push_rechecks_route_after_weapon_concentration(client, db_session, pushing_battle,
        combat_server_dice, change):
    _, combat, _, ward, headers, url, _ = pushing_battle
    ward.concentration = 'Bless'
    await db_session.commit()
    body = await prepare_hit(client, pushing_battle, combat_server_dice)
    combat_server_dice(d20=[1], damage=[5])
    waiting = await client.post(url + '/damage-roll', headers=headers, json=body)
    assert waiting.status_code == 200 and waiting.json()['pending_concentration'], waiting.text
    await db_session.refresh(combat)
    expected = {'x': 5, 'y': 10 if change == 'position' else 6}
    if change == 'position':
        combat.entity_positions = {**combat.entity_positions, ward.id: expected}
    else:
        combat.grid_data = {**combat.grid_data, '5_7': 'wall'}
    await db_session.commit()
    done = await client.post(url + '/reaction', headers=headers,
        json=choice(ward, combat, waiting.json()['reaction_prompt'], 'decline'))
    assert done.status_code == 200 and not done.json()['pending_save'], done.text
    final = (await client.post(url + '/damage-roll', headers=headers, json=body)).json()
    effect = final['maneuver_effect']
    assert not effect['hazards'] and effect['distance_ft'] == 0
    assert effect['blocked_by'] == ('interrupted' if change == 'position' else 'obstacle')
    assert final['target_state']['position'] == expected
    assert not final['pending_movement'] and not final['pending_pushing']
    await db_session.refresh(ward)
    assert ward.hp_current == 100 - final['total_damage'] and ward.class_resources['indomitable_remaining'] == 2
