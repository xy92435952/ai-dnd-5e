"""Absent Ready/OA participants end saved choices without rolling or new costs."""
import asyncio
from copy import deepcopy

import pytest

from tests.integration.test_ready_precision import incoming_battle  # noqa: F401
from tests.integration.test_authoritative_combat_spells import spell_battle  # noqa: F401
from tests.integration.test_spell_hit_shield import shield_battle  # noqa: F401
from tests.integration.test_ready_postroll_precision import prepare as ready, trigger
from tests.integration.test_opportunity_precision import prepare as opportunity, choice
from tests.integration.test_weapon_dice_choice import equip
from tests.integration.test_banishment_defense_recovery import mark_absent
from tests.integration.test_banishment_hit_protection_recovery import remove_position, forbid_roll

pytestmark = pytest.mark.integration
CASES = [('active', False), ('return_pending', True), ('departed', True)]


async def ready_case(client, db, battle, dice, phase):
    session, target, combat, headers, _ = battle
    actor, move, url, headers = await ready(client, db, battle)
    target.known_spells, target.class_resources = [], {}
    if phase in {'gwf', 'paid_gwf'}: equip(actor)
    elif phase == 'hit': actor.class_resources = {**actor.class_resources, 'maneuvers_known': ['distracting']}
    if phase == 'paid_gwf': paid_master(actor)
    await db.commit()
    dice(d20=[10 if phase == 'precision' else 20], damage=[1, 2, 3, 1])
    waiting, launch = await trigger(client, url, headers, actor, combat, move)
    if phase == 'paid_gwf':
        waiting, paid = await pay_hit(client, url, headers, actor, combat, waiting, dice)
        launch = [launch, paid]
    return session, actor, target, combat, headers, url, move, launch, waiting['reaction_prompt']


async def opportunity_case(client, db, battle, intent, dice, monkeypatch, phase):
    session, actor, combat, headers, url, origin, decision = await opportunity(client, db, battle, intent, monkeypatch)
    if phase in {'gwf', 'paid_gwf'}: equip(actor)
    elif phase == 'hit': actor.class_resources = {**actor.class_resources, 'maneuvers_known': ['distracting']}
    if phase == 'paid_gwf': paid_master(actor)
    await db.commit()
    first = await client.post(url+'/ai-turn', headers=headers, json=origin)
    assert first.status_code == 200, first.text
    dice(d20=[10 if phase == 'precision' else 20], damage=[1, 2, 3, 1])
    launch = choice(actor, combat, first.json()['reaction_prompt'], 'opportunity_attack')
    response = await client.post(url+'/reaction', headers=headers, json=launch)
    assert response.status_code == 200 and response.json()['pending_movement'], response.text
    waiting = response.json()
    if phase == 'paid_gwf':
        waiting, paid = await pay_hit(client, url, headers, actor, combat, waiting, dice)
        launch = [launch, paid]
    return session, actor, None, combat, headers, url, origin, launch, waiting['reaction_prompt']


def paid_master(actor):
    from services.dnd_rules import calc_derived
    actor.subclass = 'Battle Master'
    actor.derived = calc_derived('Fighter', actor.level, actor.ability_scores, actor.subclass,
        fighting_style=actor.fighting_style)
    actor.class_resources = {'superiority_dice_remaining': 3, 'maneuvers_known': ['distracting']}


async def pay_hit(client, url, headers, actor, combat, waiting, dice):
    dice(d20=[1], damage=[5])
    body = choice(actor, combat, waiting['reaction_prompt'], 'distracting_attack')
    reply = await client.post(url+'/reaction', headers=headers, json=body)
    assert reply.status_code == 200, reply.text
    waiting = reply.json()
    assert waiting['reaction_prompt']['trigger'] == 'weapon_damage_dice'
    return waiting, body


def command(actor, combat, prompt, phase, decline=False):
    kind = 'decline' if decline else {'precision': 'precision_attack', 'hit': 'distracting_attack', 'gwf': 'gwf_reroll'}[phase]
    body = choice(actor, combat, prompt, kind)
    if phase == 'gwf' and not decline: body['gwf_dice'] = [0, 1, 3]
    return body


async def absent_case(db, case, source, who, status, removed):
    session, actor, target, combat, *_ = case
    await mark_absent(db, session, combat, actor if who == 'source' else target if source == 'ready' else 'enemy', status)
    if removed:
        await remove_position(db, combat, actor.id if who == 'source' else target.id if source == 'ready' else 'target')


async def verify_cancel(client, db, monkeypatch, case, source, phase, who, decline):
    session, actor, target, combat, headers, url, origin, launch, prompt = case
    await db.refresh(actor)
    resources = deepcopy(actor.class_resources)
    snapshot = (await client.get(url, headers=headers)).json()
    projected = snapshot['turn_states'][actor.id]['pending_movement_maneuver']
    assert projected['options'] == [] and projected['cancellation_reason'] == 'participant_absent'
    assert 'movement_attack_continuation' not in str(snapshot)
    monkeypatch.setattr('services.dnd_dice.random.randint', forbid_roll)
    body = command(actor, combat, prompt, phase, decline)
    replies = await asyncio.gather(*(client.post(url+'/reaction', headers=headers, json=body) for _ in range(2)))
    assert all(reply.status_code == 200 for reply in replies), [reply.text for reply in replies]
    result = replies[0].json()
    assert result == replies[1].json() and result['reaction_effect']['cancelled']
    assert not result['pending_movement'] and not result['reaction_prompt']
    final = result['movement_result']
    attack, = final['ready_action_results'] if source == 'ready' else final['opportunity_attacks']
    assert attack['cancelled'] and not attack['awaiting_attack'] and attack['damage'] == 0
    assert attack['attack_result']['d20'] == (10 if phase == 'precision' else 20)
    assert not attack['attack_result']['hit']
    if phase == 'gwf':
        original = result['reaction_effect']['original_damage_roll']
        assert original['rolls'] == [1, 2] and original['critical_rolls'] == [3, 1]
    await db.refresh(actor)
    await db.refresh(combat)
    await db.refresh(session)
    assert actor.class_resources == resources
    state = combat.turn_states[actor.id]
    assert state['reaction_used']
    assert not any(state.get(key) for key in ('movement_attack_continuation', 'pending_movement_maneuver',
        'ready_action', 'ready_trigger_decision', 'opportunity_trigger_decision'))
    if source == 'ready':
        await db.refresh(target)
        assert target.hp_current == 50 and 'distracted' not in (target.conditions or [])
    else:
        enemy = session.game_state['enemies'][0]
        assert enemy['hp_current'] == 100 and 'distracted' not in enemy.get('conditions', [])
    if who == 'target':
        assert final['movement_stop']['reason'] == 'banished'
        assert (target.id if target else 'target') not in combat.entity_positions
    releases = launch if isinstance(launch, list) else [launch]
    replays = [('/move' if source == 'ready' else '/ai-turn', origin),
        *[('/reaction', release) for release in releases], ('/reaction', body)]
    for path, payload in replays:
        reply = await client.post(url+path, headers=headers, json=payload)
        assert reply.status_code == 200 and not reply.json().get('pending_movement'), reply.text
        if path == '/reaction': assert reply.json()['movement_result'] == final


@pytest.mark.parametrize('phase', ['precision', 'hit', 'gwf'])
@pytest.mark.parametrize('who', ['source', 'target'])
@pytest.mark.parametrize('status,removed', CASES)
@pytest.mark.parametrize('decline', [False, True])
async def test_ready_saved_choice_cancels(client, db_session, incoming_battle, combat_server_dice,
        monkeypatch, phase, who, status, removed, decline):
    case = await ready_case(client, db_session, incoming_battle, combat_server_dice, phase)
    await absent_case(db_session, case, 'ready', who, status, removed)
    await verify_cancel(client, db_session, monkeypatch, case, 'ready', phase, who, decline)


@pytest.mark.parametrize('phase', ['precision', 'hit', 'gwf'])
@pytest.mark.parametrize('who', ['source', 'target'])
@pytest.mark.parametrize('status,removed', CASES)
@pytest.mark.parametrize('decline', [False, True])
async def test_opportunity_saved_choice_cancels(client, db_session, shield_battle, combat_turn_intent,
        combat_server_dice, monkeypatch, phase, who, status, removed, decline):
    case = await opportunity_case(client, db_session, shield_battle, combat_turn_intent, combat_server_dice, monkeypatch, phase)
    await absent_case(db_session, case, 'opportunity', who, status, removed)
    await verify_cancel(client, db_session, monkeypatch, case, 'opportunity', phase, who, decline)


@pytest.mark.parametrize('who', ['source', 'target'])
async def test_ready_gwf_cancellation_keeps_previously_paid_hit_maneuver(client, db_session,
        incoming_battle, combat_server_dice, monkeypatch, who):
    case = await ready_case(client, db_session, incoming_battle, combat_server_dice, 'paid_gwf')
    await db_session.refresh(case[1])
    assert case[1].class_resources['superiority_dice_remaining'] == 2
    await absent_case(db_session, case, 'ready', who, 'active', True)
    await verify_cancel(client, db_session, monkeypatch, case, 'ready', 'gwf', who, False)


@pytest.mark.parametrize('who', ['source', 'target'])
async def test_opportunity_gwf_cancellation_keeps_previously_paid_hit_maneuver(client, db_session,
        shield_battle, combat_turn_intent, combat_server_dice, monkeypatch, who):
    case = await opportunity_case(client, db_session, shield_battle, combat_turn_intent, combat_server_dice, monkeypatch, 'paid_gwf')
    await db_session.refresh(case[1])
    assert case[1].class_resources['superiority_dice_remaining'] == 2
    await absent_case(db_session, case, 'opportunity', who, 'active', True)
    await verify_cancel(client, db_session, monkeypatch, case, 'opportunity', 'gwf', who, False)


@pytest.mark.parametrize('phase', ['precision', 'hit', 'gwf'])
@pytest.mark.parametrize('change', ['identity', 'target', 'turn', 'position', 'depth'])
async def test_absence_preserves_original_choice_binding(client, db_session, incoming_battle,
        combat_server_dice, phase, change):
    case = await ready_case(client, db_session, incoming_battle, combat_server_dice, phase)
    session, actor, target, combat, headers, url, _, _, prompt = case
    await absent_case(db_session, case, 'ready', 'source', 'active', False)
    body = command(actor, combat, prompt, phase)
    await db_session.refresh(combat)
    if change == 'identity': body['pending_reaction_id'] = 'wrong'
    elif change == 'target': body['target_id'] = 'wrong'
    elif change == 'turn': combat.round_number += 1
    elif change == 'position': combat.entity_positions = {**combat.entity_positions, actor.id: {'x': 9, 'y': 9}}
    else:
        states = deepcopy(combat.turn_states)
        states[actor.id]['movement_attack_continuation']['movement_depth'] = 99
        combat.turn_states = states
    await db_session.commit()
    response = await client.post(url+'/reaction', headers=headers, json=body)
    assert response.status_code == 409, response.text
    await db_session.refresh(combat)
    assert combat.turn_states[actor.id]['pending_movement_maneuver']


@pytest.mark.parametrize('indices', [[0, 0], [2], [99]])
async def test_absent_gwf_rejects_invalid_selection_without_losing_saved_choice(client, db_session,
        incoming_battle, combat_server_dice, indices):
    case = await ready_case(client, db_session, incoming_battle, combat_server_dice, 'gwf')
    session, actor, target, combat, headers, url, _, _, prompt = case
    await absent_case(db_session, case, 'ready', 'target', 'active', True)
    body = {**command(actor, combat, prompt, 'gwf'), 'gwf_dice': indices}
    response = await client.post(url+'/reaction', headers=headers, json=body)
    assert response.status_code == 409, response.text
    response = await client.post(url+'/reaction', headers=headers, json=command(actor, combat, prompt, 'gwf', True))
    assert response.status_code == 200 and not response.json()['pending_movement'], response.text


async def fault_case(client, db, monkeypatch, case, phase, after):
    from services import state_revision_service
    session, actor, _, combat, headers, url, _, _, prompt = case
    body = command(actor, combat, prompt, phase)
    original = state_revision_service.commit_revisioned
    async def fault(db, session, **kwargs):
        if db.sync_session.info.get(state_revision_service.COMBAT_BATCH_KEY):
            return await original(db, session, **kwargs)
        if after: await original(db, session, **kwargs)
        raise RuntimeError('lost movement choice cancellation')
    monkeypatch.setattr(state_revision_service, 'commit_revisioned', fault)
    with pytest.raises(RuntimeError, match='lost movement choice cancellation'):
        await client.post(url+'/reaction', headers=headers, json=body)
    monkeypatch.setattr(state_revision_service, 'commit_revisioned', original)
    await db.refresh(combat)
    assert bool(combat.turn_states[actor.id].get('pending_movement_maneuver')) == (not after)
    response = await client.post(url+'/reaction', headers=headers, json=body)
    assert response.status_code == 200 and not response.json()['pending_movement'], response.text
    assert (await client.post(url+'/reaction', headers=headers, json=body)).json() == response.json()


@pytest.mark.parametrize('phase', ['precision', 'hit', 'gwf'])
@pytest.mark.parametrize('after', [False, True])
async def test_ready_cancel_commit_failure(client, db_session, incoming_battle, combat_server_dice,
        monkeypatch, phase, after):
    case = await ready_case(client, db_session, incoming_battle, combat_server_dice, phase)
    await absent_case(db_session, case, 'ready', 'target', 'active', True)
    await fault_case(client, db_session, monkeypatch, case, phase, after)


@pytest.mark.parametrize('phase', ['precision', 'hit', 'gwf'])
@pytest.mark.parametrize('after', [False, True])
async def test_opportunity_cancel_commit_failure(client, db_session, shield_battle, combat_turn_intent,
        combat_server_dice, monkeypatch, phase, after):
    case = await opportunity_case(client, db_session, shield_battle, combat_turn_intent, combat_server_dice, monkeypatch, phase)
    await absent_case(db_session, case, 'opportunity', 'target', 'active', True)
    await fault_case(client, db_session, monkeypatch, case, phase, after)


@pytest.mark.parametrize('name', ['trip', 'goading', 'menacing', 'disarm', 'pushing', 'sweeping', 'maneuvering'])
@pytest.mark.parametrize('who', ['source', 'target'])
async def test_other_hit_choices_cancel_before_secondary_target_item_or_save_cost(client, db_session,
        incoming_battle, combat_server_dice, monkeypatch, name, who):
    from tests.integration.test_reaction_sweeping import add_secondary
    session, target, combat, headers, _ = incoming_battle
    actor, move, url, headers = await ready(client, db_session, incoming_battle)
    actor.class_resources = {**actor.class_resources, 'maneuvers_known': [name]}
    target.known_spells, target.class_resources = [], {}
    if name == 'disarm': target.equipment = {'weapons': [{'name': 'Dagger', 'equipped': True}]}
    secondary = await add_secondary(db_session, session, combat, actor, {'x': 6, 'y': 4}) if name in {'sweeping', 'maneuvering'} else None
    await db_session.commit()
    combat_server_dice(d20=[17], damage=[3])
    waiting, launch = await trigger(client, url, headers, actor, combat, move)
    prompt = waiting['reaction_prompt']
    option = next(opt for opt in prompt['options'] if opt['type'] == name+'_attack')
    body = {**choice(actor, combat, prompt, option['type']), 'target_id': option['target_id']}
    for key in ('maneuver_item_key', 'maneuver_distance_ft'):
        if option.get(key) is not None: body[key] = option[key]
    await mark_absent(db_session, session, combat, actor if who == 'source' else target)
    monkeypatch.setattr('services.dnd_dice.random.randint', forbid_roll)
    response = await client.post(url+'/reaction', headers=headers, json=body)
    assert response.status_code == 200 and not response.json()['pending_movement'], response.text
    assert response.json()['reaction_effect']['cancelled']
    await db_session.refresh(actor)
    await db_session.refresh(target)
    assert actor.class_resources['superiority_dice_remaining'] == 3 and target.hp_current == 50
    if name == 'disarm': assert target.equipment['weapons'][0]['name'] == 'Dagger'
    if secondary:
        await db_session.refresh(secondary)
        assert secondary.hp_current == 50
    assert (await client.post(url+'/reaction', headers=headers, json=launch)).json()['movement_result'] == response.json()['movement_result']


@pytest.mark.parametrize('phase', ['precision', 'hit', 'gwf'])
async def test_cancel_obeys_current_controller_and_replay_permission(client, db_session,
        incoming_battle, combat_server_dice, sample_user, phase):
    from datetime import datetime
    from uuid import uuid4
    from api.auth import create_token
    from models import User, SessionMember
    from services.character_control_service import set_character_control
    case = await ready_case(client, db_session, incoming_battle, combat_server_dice, phase)
    session, actor, target, combat, host, url, _, _, prompt = case
    await absent_case(db_session, case, 'ready', 'source', 'active', True)
    await db_session.refresh(session)
    guest = User(id=str(uuid4()), username='absent-maneuver-guest', password_hash='unused')
    db_session.add(guest)
    await db_session.flush()
    session.is_multiplayer, session.host_user_id = True, sample_user.id
    set_character_control(session, actor, user_id=guest.id)
    db_session.add_all([SessionMember(session_id=session.id, user_id=sample_user.id, role='host', last_seen_at=datetime.utcnow()),
        SessionMember(session_id=session.id, user_id=guest.id, character_id=actor.id, role='player', last_seen_at=datetime.utcnow())])
    await db_session.commit()
    guest_headers = {'Authorization': f'Bearer {create_token(guest.id, guest.username)}'}
    body = command(actor, combat, prompt, phase)
    host_view = (await client.get(url, headers=host)).json()
    guest_view = (await client.get(url, headers=guest_headers)).json()
    assert not host_view['turn_states'][actor.id].get('pending_movement_maneuver')
    assert not guest_view['turn_states'][actor.id]['pending_movement_maneuver']['options']
    assert (await client.post(url+'/reaction', headers=host, json=body)).status_code == 403
    response = await client.post(url+'/reaction', headers=guest_headers, json=body)
    assert response.status_code == 200 and not response.json()['pending_movement'], response.text
    await db_session.refresh(session)
    set_character_control(session, actor, user_id=sample_user.id)
    await db_session.commit()
    assert (await client.post(url+'/reaction', headers=guest_headers, json=body)).status_code == 403
    assert (await client.post(url+'/reaction', headers=host, json=body)).json() == response.json()
