"""Absent movement participants close uncommitted hazards and saved concentration."""
import asyncio
from copy import deepcopy

import pytest

from tests.integration.test_indomitable_hazards import hazard_battle, choice  # noqa: F401
from tests.integration.test_battle_master_trip import battle, trip_battle  # noqa: F401
from tests.integration.test_battle_master_maneuvering import maneuver_battle  # noqa: F401
from tests.integration.test_pushing_indomitable_hazards import pushing_battle  # noqa: F401
from tests.integration.test_hazard_concentration_choices import prepare_family, hazard_from_root
from tests.integration.test_banishment_defense_recovery import mark_absent
from tests.integration.test_banishment_hit_protection_recovery import remove_position, forbid_roll
from tests.ready_trigger_helpers import post_with_ready_release
from tests.integration.test_ready_hit_maneuvers import incoming_battle  # noqa: F401

pytestmark = pytest.mark.integration


@pytest.fixture(params=['ordinary', 'maneuver', 'ready', 'pushing'])
def moving_family(request):
    fixture = request.getfixturevalue({'ordinary': 'hazard_battle', 'maneuver': 'maneuver_battle',
        'ready': 'maneuver_battle', 'pushing': 'pushing_battle'}[request.param])
    return request.param, fixture


async def start(client, db, family, dice, phase):
    case = await prepare_family(client, db, family, dice, environment_save=phase == 'hazard')
    session, actor, combat, headers, url, endpoint, command = case
    if phase == 'hazard':
        actor.concentration = None
        await db.commit()
    dice(d20=[18, 1] if family[0] == 'pushing' and phase != 'hazard' else [1], damage=[5])
    reply = await post_with_ready_release(client, url, endpoint, headers=headers, json=command)
    assert reply.status_code == 200 and reply.json()['pending_save'], reply.text
    await db.refresh(actor)
    await db.refresh(combat)
    continuation = combat.turn_states[actor.id]['pending_indomitable']['continuation']
    assert bool(continuation.get('hazard_concentration')) is (phase != 'hazard')
    return case, reply.json()['reaction_prompt']


async def absent(db, case, phase, removed=True):
    session, actor, combat, *_ = case
    await mark_absent(db, session, combat, actor, 'return_pending' if removed else 'active')
    if phase == 'ended':
        actor.concentration = None
        await db.commit()
    if removed:
        await remove_position(db, combat, actor.id)


async def finish(client, case, body):
    session, actor, combat, headers, url, endpoint, command = case
    replies = await asyncio.gather(*(client.post(url+'/reaction', headers=headers, json=body) for _ in range(2)))
    assert all(r.status_code == 200 for r in replies), [r.text for r in replies]
    result = replies[0].json()
    assert result == replies[1].json() and not result['pending_save'] and not result['pending_movement']
    root = await client.post(url+endpoint, headers=headers, json=command)
    assert root.status_code == 200 and not root.json()['pending_movement'] and not root.json()['pending_save'], root.text
    assert (await client.post(url+'/reaction', headers=headers, json=body)).json() == result
    return result, root.json()


@pytest.mark.parametrize('phase', ['hazard', 'ended', 'valid'])
@pytest.mark.parametrize('removed', [False, True])
@pytest.mark.parametrize('kind', ['indomitable', 'decline'])
async def test_moving_hazard_absence_preserves_paid_step_and_damage(client, db_session, moving_family,
        combat_server_dice, monkeypatch, phase, removed, kind):
    case, prompt = await start(client, db_session, moving_family, combat_server_dice, phase)
    session, actor, combat, headers, url, *_ = case
    await absent(db_session, case, phase, removed)
    await db_session.refresh(actor)
    await db_session.refresh(combat)
    hp, resources, state = actor.hp_current, deepcopy(actor.class_resources), deepcopy(combat.turn_states[actor.id])
    public = (await client.get(url, headers=headers)).json()['turn_states'][actor.id]['pending_indomitable']
    assert 'continuation' not in public
    if phase != 'valid':
        assert public['cancellation_reason'] == 'participant_absent' and not public['options']
        assert public['cancelled_action'] == ('concentration' if phase == 'ended' else 'hazard')
    combat_server_dice(d20=[20], damage=[1])
    if phase != 'valid' or kind == 'decline':
        monkeypatch.setattr('services.dnd_dice.random.randint', forbid_roll)
    result, root = await finish(client, case, choice(actor, combat, prompt, kind))
    hazard = hazard_from_root(moving_family[0], root)
    assert hazard['rolled_damage'] == 5 and hazard['damage_roll']['rolls'] == [5]
    assert hazard['final_damage'] == (0 if phase == 'hazard' else 5)
    if phase == 'hazard':
        assert hazard['cancelled'] and not hazard['applied']
    if phase == 'ended':
        assert hazard['concentration_choice_cancelled'] and hazard['concentration_check']['cancelled']
    await db_session.refresh(actor)
    await db_session.refresh(combat)
    assert actor.hp_current == hp
    expected = deepcopy(resources)
    if phase == 'valid' and kind == 'indomitable': expected['indomitable_remaining'] -= 1
    actual = deepcopy(actor.class_resources)
    if phase == 'valid' and kind == 'decline':
        # Ending the saved concentration records a new tombstone, not a resource
        # spend. Keep all other private state and the original spell audit.
        ended = actual.pop('_concentration_instance')
        old = expected.pop('_concentration_instance')
        assert ended['id'] != old['id'] and ended['spell_name'] is None
        assert ended['ended_spell'] == {'spell_name': 'Bless'}
    assert actual == expected
    assert actor.concentration == ('Bless' if phase == 'valid' and kind == 'indomitable' else None)
    assert 'pending_indomitable' not in combat.turn_states[actor.id]
    assert 'pending_movement_continuation' not in str(combat.turn_states)
    assert actor.id not in combat.entity_positions
    for key in ('movement_used', 'reaction_used', 'bonus_action_used'):
        assert combat.turn_states[actor.id].get(key) == state.get(key)
    if moving_family[0] in {'maneuver', 'ready'}:
        movement = root['reaction_effect'] if moving_family[0] == 'maneuver' else root['ready_action_results'][0]
        reason = movement['stop_reason'] if moving_family[0] == 'maneuver' else movement['movement_stop']['reason']
        assert movement['cost_ft'] == 5 and movement['distance_ft'] == 5 and reason == 'banished'
    elif moving_family[0] == 'pushing':
        assert root['maneuver_effect']['distance_ft'] == 5 and root['maneuver_effect']['blocked_by'] == 'banished'
    else:
        assert root['movement_stop']['reason'] == 'banished'


@pytest.mark.parametrize('who', ['hero', 'actor'])
@pytest.mark.parametrize('phase', ['hazard', 'ended', 'valid'])
async def test_nested_ready_keeps_exact_parent_depth_when_one_leaves(client, db_session, maneuver_battle,
        combat_server_dice, monkeypatch, who, phase):
    from services.dnd_rules import calc_derived
    from tests.integration.test_reaction_move_indomitable_hazards import prepare_root, HAZARD
    from tests.integration.test_ready_move_defenses import arm_move
    session, combat, hero, actor, headers, _, _ = maneuver_battle
    url, endpoint, body, _ = await prepare_root(client, db_session, maneuver_battle, 'ready')
    hero.level, hero.hp_current = 13, 60
    hero.derived = calc_derived('Fighter', 13, hero.ability_scores, 'Battle Master')
    hero.class_resources = {**hero.class_resources, 'indomitable_remaining': 2}
    arm_move(combat, hero, actor, {'x': 5, 'y': 3})
    hazard = deepcopy(HAZARD)
    if phase != 'hazard':
        hazard.pop('save_dc')
        hero.concentration = 'Bless'
    combat.grid_data = {'5_3': hazard}
    await db_session.commit()
    combat_server_dice(d20=[1], damage=[5])
    first = await post_with_ready_release(client, url, endpoint, headers=headers, json=body)
    assert first.status_code == 200 and first.json()['pending_save'], first.text
    await db_session.refresh(combat)
    frame = combat.turn_states[hero.id]['pending_movement_continuation']
    assert frame['depth'] == 2 and frame['outer_frames'][0].get('depth', 0) == 0
    case = session, hero, combat, headers, url, endpoint, body
    gone = hero if who == 'hero' else actor
    await absent(db_session, (session, gone, combat), phase)
    monkeypatch.setattr('services.dnd_dice.random.randint', forbid_roll)
    _, root = await finish(client, case, choice(hero, combat, first.json()['reaction_prompt'], 'decline'))
    for entity in (hero, actor, combat): await db_session.refresh(entity)
    assert gone.id not in combat.entity_positions
    assert 'pending_movement_continuation' not in str(combat.turn_states)
    assert combat.turn_states[hero.id]['movement_used'] == 1
    assert hero.hp_current == (60 if who == 'hero' and phase == 'hazard' else 55)
    assert hero.class_resources['indomitable_remaining'] == 2
    nested = root['ready_action_results'][0]['ready_action_results'][0]
    assert len(nested['hazards']) == 1 and nested['hazards'][0]['rolled_damage'] == 5
    if who == 'hero': assert combat.entity_positions[actor.id] == {'x': 3, 'y': 6}
    else: assert combat.entity_positions[hero.id] == {'x': 5, 'y': 3}


@pytest.fixture(params=['ordinary', 'maneuver', 'ready'])
def passenger_family(request):
    return request.param, request.getfixturevalue('hazard_battle' if request.param == 'ordinary' else 'maneuver_battle')


@pytest.mark.parametrize('who', ['carrier', 'passenger'])
@pytest.mark.parametrize('phase', ['hazard', 'ended', 'valid'])
async def test_dragged_hazard_does_not_revive_absent_passenger_or_carrier(client, db_session, passenger_family,
        combat_server_dice, monkeypatch, who, phase):
    from tests.integration.test_indomitable_hazards import add_passenger as add_ordinary
    from tests.integration.test_reaction_move_indomitable_hazards import add_passenger, prepare_root
    family, fixture = passenger_family
    if family == 'ordinary':
        session, carrier, combat, headers, body = fixture
        passenger = await add_ordinary(db_session, fixture)
        url, endpoint = f'/game/combat/{session.id}', '/move'
    else:
        session, combat, _, carrier, headers, _, _ = fixture
        url, endpoint, body, _ = await prepare_root(client, db_session, fixture, family)
        passenger = await add_passenger(db_session, fixture)
    if phase != 'hazard': passenger.concentration = 'Bless'
    await db_session.commit()
    combat_server_dice(d20=[1], damage=[5])
    first = await post_with_ready_release(client, url, endpoint, headers=headers, json=body)
    assert first.status_code == 200, first.text
    # The carrier's save is resolved first; the passenger remains a separate injury.
    second = await client.post(url+'/reaction', headers=headers,
        json=choice(carrier, combat, first.json()['reaction_prompt'], 'decline'))
    assert second.status_code == 200 and second.json()['reaction_prompt']['reactor_character_id'] == passenger.id, second.text
    previous = None
    if phase != 'hazard':
        previous = choice(passenger, combat, second.json()['reaction_prompt'], 'decline')
        second = await client.post(url+'/reaction', headers=headers, json=previous)
        assert second.status_code == 200 and second.json()['pending_save'], second.text
    gone = carrier if who == 'carrier' else passenger
    await absent(db_session, (session, gone, combat), phase)
    monkeypatch.setattr('services.dnd_dice.random.randint', forbid_roll)
    await finish(client, (session, passenger, combat, headers, url, endpoint, body),
        choice(passenger, combat, second.json()['reaction_prompt'], 'decline'))
    for entity in (carrier, passenger, combat): await db_session.refresh(entity)
    assert gone.id not in combat.entity_positions
    assert carrier.hp_current == 55
    assert passenger.hp_current == (60 if who == 'passenger' and phase == 'hazard' else 55)
    assert passenger.class_resources['indomitable_remaining'] == 2
    assert 'pending_movement_continuation' not in str(combat.turn_states)
    if who == 'passenger':
        assert combat.entity_positions[carrier.id] == ({'x': 3, 'y': 1} if family == 'ordinary' else {'x': 3, 'y': 6})
    if previous:
        replay = await client.post(url+'/reaction', headers=headers, json=previous)
        assert replay.status_code == 200 and not replay.json()['pending_save'], replay.text


@pytest.mark.parametrize('phase', ['hazard', 'ended', 'valid'])
@pytest.mark.parametrize('removed', [False, True])
async def test_reaction_push_hazard_returns_to_original_absent_mover(client, db_session, incoming_battle,
        combat_server_dice, monkeypatch, phase, removed):
    from tests.integration.test_ready_hit_maneuvers import stage
    from tests.integration.test_reaction_pushing import select
    from tests.integration.test_pushing_indomitable_hazards import HAZARD
    session, hero, combat, _, _ = incoming_battle
    hazard = deepcopy(HAZARD)
    if phase != 'hazard': hazard.pop('save_dc')
    combat.grid_data = {'7_6': hazard}
    await db_session.commit()
    session, hero, actor, combat, headers, url, move, release, prompt = await stage(client, db_session,
        incoming_battle, combat_server_dice, 'pushing', resources={'indomitable_remaining': 1})
    if phase != 'hazard':
        hero.concentration = 'Bless'
        await db_session.commit()
    command = select(actor, combat, prompt)
    combat_server_dice(d20=[1, 20, 1] if phase != 'hazard' else [1, 1], damage=[5, 4])
    first = await client.post(url+'/reaction', headers=headers, json=command)
    target_save = choice(hero, combat, first.json()['reaction_prompt'], 'decline')
    waiting = await client.post(url+'/reaction', headers=headers, json=target_save)
    assert waiting.status_code == 200 and waiting.json()['pending_save'], waiting.text
    await absent(db_session, (session, hero, combat), phase, removed)
    monkeypatch.setattr('services.dnd_dice.random.randint', forbid_roll)
    _, root = await finish(client, (session, hero, combat, headers, url, '/move', move),
        choice(hero, combat, waiting.json()['reaction_prompt'], 'decline'))
    for entity in (hero, actor, combat): await db_session.refresh(entity)
    effect = root['ready_action_results'][0]['maneuver_effect']
    assert effect['distance_ft'] == 5 and effect['blocked_by'] == 'banished'
    assert effect['hazards'][0]['final_damage'] == (0 if phase == 'hazard' else 4)
    assert hero.hp_current == (39 if phase == 'hazard' else 35)
    assert hero.class_resources['indomitable_remaining'] == 1
    assert actor.class_resources['superiority_dice_remaining'] == 2
    assert hero.id not in combat.entity_positions
    assert 'pending_movement_continuation' not in str(combat.turn_states)
    for body in (release, command, target_save):
        replay = await client.post(url+'/reaction', headers=headers, json=body)
        assert replay.status_code == 200 and not replay.json()['pending_save'] and not replay.json()['pending_movement'], replay.text


async def test_nested_push_hazard_closes_both_paid_pushes(client, db_session, pushing_battle,
        combat_server_dice, monkeypatch):
    from models import Character
    from tests.integration.test_pushing_indomitable_hazards import prepare_hit, HAZARD
    from tests.integration.test_ready_postroll_precision import postroll_sentry
    from tests.integration.test_reaction_pushing import select
    session, combat, hero, ward, headers, url, _ = pushing_battle
    body = await prepare_hit(client, pushing_battle, combat_server_dice)
    for entity in (session, combat, hero, ward): await db_session.refresh(entity)
    combat.grid_data = {'6_8': deepcopy(HAZARD)}
    actor = await postroll_sentry(db_session, session, combat, hero, ward)
    actor.class_resources = {**actor.class_resources, 'maneuvers_known': ['pushing']}
    ward.class_resources = {'indomitable_remaining': 1}
    await db_session.commit()
    first = response = await client.post(url+'/damage-roll', headers=headers, json=body)
    receipts = []
    for _ in range(8):
        assert response.status_code == 200, response.text
        prompt = response.json()['reaction_prompt']
        await db_session.refresh(combat)
        saved = (combat.turn_states[ward.id].get('pending_indomitable') or {}).get('continuation') or {}
        if saved.get('kind') == 'hazard_save': break
        reactor = await db_session.get(Character, prompt['reactor_character_id'])
        command = (select(reactor, combat, prompt) if prompt.get('maneuver_stage') == 'hit' else
            choice(reactor, combat, prompt, prompt['options'][0]['type'] if prompt.get('trigger', '').startswith('readied_') else 'decline'))
        combat_server_dice(d20=[17 if prompt.get('trigger') == 'readied_attack' else 1], damage=[5])
        response = await client.post(url+'/reaction', headers=headers, json=command)
        receipts.append(command)
    assert saved['source'] == 'pushing' and saved['movement_depth'] > 0
    await absent(db_session, (session, ward, combat), 'hazard')
    await db_session.refresh(ward)
    hp = ward.hp_current
    monkeypatch.setattr('services.dnd_dice.random.randint', forbid_roll)
    _, root = await finish(client, (session, ward, combat, headers, url, '/damage-roll', body),
        choice(ward, combat, prompt, 'indomitable'))
    await db_session.refresh(combat)
    await db_session.refresh(ward)
    assert ward.hp_current == hp and ward.class_resources['indomitable_remaining'] == 1
    assert ward.id not in combat.entity_positions
    assert 'pending_movement_continuation' not in str(combat.turn_states)
    assert root['damage_roll'] == first.json()['damage_roll'] and root['total_damage'] == first.json()['total_damage']
    assert root['maneuver_effect']['distance_ft'] == 5 and root['maneuver_effect']['blocked_by'] == 'banished'
    for command in receipts:
        replay = await client.post(url+'/reaction', headers=headers, json=command)
        assert replay.status_code == 200 and not replay.json()['pending_movement'], replay.text


@pytest.mark.parametrize('change', ['identity', 'target', 'spell', 'turn', 'position', 'die', 'missing_without_absence'])
async def test_absent_hazard_still_rejects_wrong_bindings(client, db_session, moving_family, combat_server_dice,
        monkeypatch, change):
    case, prompt = await start(client, db_session, moving_family, combat_server_dice, 'hazard')
    session, actor, combat, headers, url, *_ = case
    await absent(db_session, case, 'hazard')
    body = choice(actor, combat, prompt, 'indomitable' if change == 'die' else 'decline')
    await db_session.refresh(actor)
    await db_session.refresh(combat)
    if change == 'identity': body['pending_reaction_id'] += '-wrong'
    if change == 'target': body['target_id'] = 'another-actor'
    if change == 'spell': body['pending_spell_id'] = 'another-spell'
    if change == 'turn': combat.round_number += 1
    if change == 'position': combat.entity_positions = {**combat.entity_positions, actor.id: {'x': 18, 'y': 10}}
    if change == 'die': body['indomitable_die'] = 'other'
    if change == 'missing_without_absence': actor.class_resources = {k: v for k, v in actor.class_resources.items() if k != 'banishment'}
    await db_session.commit()
    state, resources, hp = deepcopy(combat.turn_states), deepcopy(actor.class_resources), actor.hp_current
    monkeypatch.setattr('services.dnd_dice.random.randint', forbid_roll)
    response = await client.post(url+'/reaction', headers=headers, json=body)
    assert response.status_code == (400 if change == 'die' else 409), response.text
    await db_session.refresh(actor)
    await db_session.refresh(combat)
    assert combat.turn_states == state and actor.class_resources == resources and actor.hp_current == hp


@pytest.mark.parametrize('phase', ['hazard', 'ended'])
@pytest.mark.parametrize('after_commit', [False, True])
async def test_absence_hazard_choice_and_root_receipt_commit_together(client, db_session, moving_family,
        combat_server_dice, monkeypatch, phase, after_commit):
    from importlib import import_module
    from services import state_revision_service
    case, prompt = await start(client, db_session, moving_family, combat_server_dice, phase)
    session, actor, combat, headers, url, *_ = case
    await absent(db_session, case, phase)
    await db_session.refresh(actor)
    hp, resources = actor.hp_current, deepcopy(actor.class_resources)
    body = choice(actor, combat, prompt, 'indomitable')
    monkeypatch.setattr('services.dnd_dice.random.randint', forbid_roll)
    module = import_module('services.' + {'ordinary': 'state_revision_service',
        'maneuver': 'combat_reaction_move_continuation_service', 'ready': 'combat_reaction_move_continuation_service',
        'pushing': 'combat_pushing_hazard_service'}[moving_family[0]])
    commit = module.commit_revisioned
    async def fault(db, session, **kwargs):
        if db.sync_session.info.get(state_revision_service.COMBAT_BATCH_KEY):
            return await commit(db, session, **kwargs)
        if after_commit: await commit(db, session, **kwargs)
        raise RuntimeError('hazard absence response lost')
    monkeypatch.setattr(module, 'commit_revisioned', fault)
    with pytest.raises(RuntimeError, match='hazard absence response lost'):
        await client.post(url+'/reaction', headers=headers, json=body)
    monkeypatch.setattr(module, 'commit_revisioned', commit)
    await db_session.refresh(combat)
    assert bool(combat.turn_states[actor.id].get('pending_indomitable')) is (not after_commit)
    await finish(client, case, body)
    await db_session.refresh(actor)
    assert actor.hp_current == hp and actor.class_resources == resources


async def test_departed_hazard_cannot_clear_replacement_concentration(client, db_session, moving_family,
        combat_server_dice, monkeypatch):
    case, prompt = await start(client, db_session, moving_family, combat_server_dice, 'ended')
    session, actor, combat, *_ = case
    await mark_absent(db_session, session, combat, actor, 'departed')
    await remove_position(db_session, combat, actor.id)
    actor.concentration = 'Shield of Faith'
    await db_session.commit()
    monkeypatch.setattr('services.dnd_dice.random.randint', forbid_roll)
    result, root = await finish(client, case, choice(actor, combat, prompt, 'indomitable'))
    hazard = hazard_from_root(moving_family[0], root)
    assert result['cancelled'] and hazard['final_damage'] == 5
    assert hazard['concentration_check']['spell_name'] == 'Bless' and hazard['concentration_check']['cancelled']
    await db_session.refresh(actor)
    assert actor.concentration == 'Shield of Faith' and actor.class_resources['indomitable_remaining'] == 2


async def test_absent_hazard_and_replay_follow_current_controller(client, db_session, moving_family,
        combat_server_dice, sample_user):
    from datetime import datetime
    from uuid import uuid4
    from api.auth import create_token
    from models import User, SessionMember
    from services.character_control_service import set_character_control
    case, prompt = await start(client, db_session, moving_family, combat_server_dice, 'hazard')
    session, actor, combat, host, url, *_ = case
    await absent(db_session, case, 'hazard')
    await db_session.refresh(actor)
    hp_before = actor.hp_current
    await db_session.refresh(session)
    guest = User(id=str(uuid4()), username='absent-hazard-guest', password_hash='unused')
    db_session.add(guest)
    await db_session.flush()
    session.is_multiplayer, session.host_user_id = True, sample_user.id
    set_character_control(session, actor, user_id=guest.id)
    db_session.add_all([SessionMember(session_id=session.id, user_id=sample_user.id, role='host', last_seen_at=datetime.utcnow()),
        SessionMember(session_id=session.id, user_id=guest.id, character_id=actor.id, role='player', last_seen_at=datetime.utcnow())])
    await db_session.commit()
    auth = {'Authorization': f'Bearer {create_token(guest.id, guest.username)}'}
    body = choice(actor, combat, prompt, 'decline')
    host_view = (await client.get(url, headers=host)).json()
    guest_view = (await client.get(url, headers=auth)).json()
    assert not host_view['turn_states'][actor.id].get('pending_indomitable')
    saved = guest_view['turn_states'][actor.id]['pending_indomitable']
    assert saved['cancelled_action'] == 'hazard' and not saved['options'] and 'continuation' not in saved
    assert (await client.post(url+'/reaction', headers=host, json=body)).status_code == 403
    result = await client.post(url+'/reaction', headers=auth, json=body)
    assert result.status_code == 200 and not result.json()['pending_movement'], result.text
    assert (await client.post(url+'/reaction', headers=auth, json=body)).json() == result.json()
    await db_session.refresh(session)
    set_character_control(session, actor, user_id=sample_user.id)
    await db_session.commit()
    assert (await client.post(url+'/reaction', headers=auth, json=body)).status_code == 403
    replay = await client.post(url+'/reaction', headers=host, json=body)
    assert replay.status_code == 200 and not replay.json()['pending_movement'], replay.text
    await db_session.refresh(actor)
    assert actor.hp_current == hp_before and actor.class_resources['indomitable_remaining'] == 2
