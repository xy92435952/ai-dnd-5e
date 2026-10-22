from copy import deepcopy

import pytest

from services.character_control_service import set_character_control
from services.dnd_rules import get_effective_derived
from tests.integration.test_battle_master_riposte import prepare
from tests.integration.test_incoming_attack_timing import incoming_battle, ai_turn  # noqa: F401
from tests.integration.test_ai_battle_master import setup_ai, maneuver_battle, trip_battle, battle  # noqa: F401
from tests.integration.test_cross_character_ready import cross_ready  # noqa: F401

pytestmark = pytest.mark.integration


async def open_auto_riposte(client, db, fixture, dice, *, level=10):
    session, actor, combat, headers, _ = fixture
    await prepare(db, fixture, level)
    set_character_control(session, actor, user_id=None)
    await db.commit()
    dice(d20=[1], damage=[3])
    first = await ai_turn(client, fixture)
    prompt = first['reaction_prompt']
    assert prompt['automatic_reaction'] == 'riposte'
    return f'/game/combat/{session.id}', {'character_id': actor.id, 'combat_id': combat.id,
        'pending_reaction_id': prompt['pending_reaction_id'], 'reaction_type': 'riposte',
        'target_id': 'enemy', 'automatic_reaction': True}


@pytest.mark.parametrize('roll,level', [(15, 3), (15, 10), (15, 18), (20, 10), (1, 10)])
async def test_automatic_riposte_uses_saved_command_and_resumes_ai_attacks(client, db_session,
        incoming_battle, combat_server_dice, roll, level):
    session, actor, combat, headers, decision = incoming_battle
    url, command = await open_auto_riposte(client, db_session, incoming_battle, combat_server_dice, level=level)
    snapshot = (await client.get(url, headers=headers)).json()
    assert snapshot['turn_states'][actor.id]['pending_riposte']['automatic_reaction'] == 'riposte'
    combat_server_dice(d20=[roll], damage=[3])
    response = await client.post(url + '/reaction', headers=headers, json=command)
    assert response.status_code == 200, response.text
    assert (await client.post(url + '/reaction', headers=headers, json=command)).json() == response.json()
    await db_session.refresh(actor)
    assert actor.class_resources['superiority_dice_remaining'] == 2
    assert response.json()['reaction_effect']['attack']['hit'] == (roll != 1)
    if roll != 1:
        assert response.json()['reaction_effect']['riposte']['faces'] == (8 if level < 10 else 12 if level >= 18 else 10)
    combat_server_dice(d20=[1], damage=[3])
    finished = await client.post(url + '/ai-turn', headers=headers, json={'expected_turn_token': '1:0:enemy'})
    assert finished.status_code == 200 and not finished.json().get('reaction_prompt'), finished.text
    assert decision.await_count == 1


@pytest.mark.parametrize('change', ['takeover', 'empty', 'out_of_reach'])
async def test_automatic_riposte_revalidates_control_and_falls_back_to_decline(client, db_session,
        incoming_battle, combat_server_dice, change):
    session, actor, combat, headers, _ = incoming_battle
    url, command = await open_auto_riposte(client, db_session, incoming_battle, combat_server_dice)
    if change == 'takeover':
        set_character_control(session, actor, user_id=session.user_id)
    elif change == 'empty':
        actor.class_resources = {**actor.class_resources, 'superiority_dice_remaining': 0}
    else:
        combat.entity_positions = {**combat.entity_positions, 'enemy': {'x': 10, 'y': 5}}
    await db_session.commit()
    assert (await client.post(url + '/reaction', headers=headers, json=command)).status_code == 409
    snapshot = (await client.get(url, headers=headers)).json()
    prompt = snapshot['turn_states'][actor.id]['pending_riposte']
    assert prompt.get('automatic_reaction') == (None if change == 'takeover' else 'decline')
    command['reaction_type'] = 'decline'
    if change == 'takeover':
        command.pop('automatic_reaction')
    result = await client.post(url + '/reaction', headers=headers, json=command)
    assert result.status_code == 200, result.text
    await db_session.refresh(actor)
    assert actor.class_resources['superiority_dice_remaining'] == (0 if change == 'empty' else 3)


@pytest.mark.parametrize('after_commit', [False, True])
async def test_automatic_riposte_commit_fault_replays_one_counterattack(client, db_session,
        incoming_battle, combat_server_dice, monkeypatch, after_commit):
    from services import combat_riposte_service
    session, actor, _, headers, _ = incoming_battle
    url, command = await open_auto_riposte(client, db_session, incoming_battle, combat_server_dice)
    commit = combat_riposte_service.commit_revisioned

    async def fail(db, session, **kwargs):
        if after_commit:
            await commit(db, session, **kwargs)
        raise RuntimeError('automatic response lost')

    monkeypatch.setattr(combat_riposte_service, 'commit_revisioned', fail)
    combat_server_dice(d20=[15], damage=[3])
    with pytest.raises(RuntimeError, match='automatic response lost'):
        await client.post(url + '/reaction', headers=headers, json=command)
    monkeypatch.setattr(combat_riposte_service, 'commit_revisioned', commit)
    await db_session.refresh(actor)
    assert actor.class_resources['superiority_dice_remaining'] == (2 if after_commit else 3)
    retried = await client.post(url + '/reaction', headers=headers, json=command)
    assert retried.status_code == 200, retried.text
    await db_session.refresh(actor)
    assert actor.class_resources['superiority_dice_remaining'] == 2


@pytest.mark.parametrize('mode,spent', [('attack', True), ('unknown', False), ('empty', False),
    ('disengage', False), ('sentinel', True), ('hidden', False), ('used', False), ('invalid', False)])
async def test_ai_evasive_uses_one_paid_window_only_on_valid_threatened_routes(client, db_session,
        maneuver_battle, combat_server_dice, monkeypatch, mode, spent):
    session, combat, hero, actor, headers, _, _ = maneuver_battle
    url, body, decision = await setup_ai(db_session, maneuver_battle, monkeypatch, 'evasive')
    action = 'disengage' if mode in {'disengage', 'sentinel', 'invalid'} else 'attack'
    decision.return_value.update(action_type=action, attack_maneuver=None,
        _destination={'x': 30 if mode == 'invalid' else 3, 'y': 6})
    if mode == 'unknown':
        actor.class_resources = {**actor.class_resources, 'maneuvers_known': []}
    if mode == 'empty':
        actor.class_resources = {**actor.class_resources, 'superiority_dice_remaining': 0}
    game = deepcopy(session.game_state)
    game['enemies'].append({'id': 'guard', 'name': 'Guard', 'hp_current': 30,
        'conditions': ['invisible'] if mode == 'hidden' else [],
        'traits': ['Sentinel'] if mode == 'sentinel' else [],
        'derived': {'hp_max': 30, 'ac': 10, 'attack_bonus': 5, 'damage_dice': '1d6+2'}})
    session.game_state = game
    combat.entity_positions = {hero.id: {'x': 0, 'y': 0}, actor.id: {'x': 5, 'y': 6},
        'target': {'x': 10, 'y': 6}, 'guard': {'x': 5, 'y': 5}}
    combat.turn_states = {**combat.turn_states, 'guard': {'reaction_used': mode == 'used'}}
    await db_session.commit()
    base_ac = get_effective_derived(actor)['ac']
    combat_server_dice(d20=[9, 15, 15], damage=[3])
    result = await client.post(url + '/ai-turn', headers=headers, json=body)
    assert result.status_code == 200, result.text
    await db_session.refresh(actor)
    assert actor.class_resources['superiority_dice_remaining'] == (0 if mode == 'empty' else 2 if spent else 3)
    assert get_effective_derived(actor)['ac'] == base_ac
    if spent:
        assert actor.hp_current == 30
    assert (await client.post(url + '/ai-turn', headers=headers, json=body)).status_code == 409


async def test_automatic_counterattack_waits_for_guest_protection_then_finishes_original_move(
        client, db_session, cross_ready, combat_server_dice):
    from tests.integration.test_riposte_protection import prepare as protected
    from tests.integration.test_movement_incoming_reactions import choice
    session, hero, target, combat, move_body, host, guest = cross_ready
    url, _, command, guard = await protected(client, db_session, cross_ready, combat_server_dice)
    set_character_control(session, hero, user_id=None)
    await db_session.commit()
    snapshot = (await client.get(url, headers=host)).json()
    assert snapshot['turn_states'][hero.id]['pending_riposte']['automatic_reaction'] == 'riposte'
    guest_snapshot = (await client.get(url, headers=guest)).json()
    assert 'pending_riposte' not in guest_snapshot['turn_states'][hero.id]
    command['automatic_reaction'] = True
    assert (await client.post(url + '/reaction', headers=guest, json=command)).status_code == 403
    combat_server_dice(d20=[18, 2], damage=[3])
    response = await client.post(url + '/reaction', headers=host, json=command)
    assert response.status_code == 200 and response.json()['awaiting_attack'], response.text
    await db_session.refresh(hero)
    remaining = hero.class_resources['superiority_dice_remaining']
    assert remaining == 3
    guest_snapshot = (await client.get(url, headers=guest)).json()
    prompt = guest_snapshot['turn_states'][guard.id]['pending_protection']
    assert not prompt.get('automatic_reaction')
    accepted = await client.post(url + '/reaction', headers=guest,
        json=choice(guard, combat, prompt, 'protection'))
    assert accepted.status_code == 200 and not accepted.json()['pending_movement'], accepted.text
    assert not accepted.json().get('awaiting_attack')
    replay = await client.post(url + '/reaction', headers=host, json=command)
    assert replay.status_code == 200 and not replay.json()['pending_movement'], replay.text
    await db_session.refresh(hero)
    assert hero.class_resources['superiority_dice_remaining'] == remaining
    restored_move = await client.post(url + '/move', headers=host, json=move_body)
    assert restored_move.status_code == 200 and not restored_move.json()['pending_movement'], restored_move.text


async def test_pending_automatic_riposte_can_follow_current_multiplayer_driver(client, db_session,
        incoming_battle, combat_server_dice):
    from datetime import datetime, timedelta
    from uuid import uuid4
    from api.auth import create_token
    from models import SessionMember, User
    session, actor, _, host, _ = incoming_battle
    url, command = await open_auto_riposte(client, db_session, incoming_battle, combat_server_dice)
    guest = User(id=str(uuid4()), username=f'auto-riposte-{uuid4()}', password_hash='unused')
    db_session.add(guest)
    session.is_multiplayer, session.host_user_id = True, session.user_id
    now = datetime.utcnow()
    db_session.add_all([SessionMember(session_id=session.id, user_id=session.user_id,
        character_id=actor.id, role='host', last_seen_at=now - timedelta(minutes=10)),
        SessionMember(session_id=session.id, user_id=guest.id, role='player', last_seen_at=now)])
    await db_session.commit()
    guest_headers = {'Authorization': f'Bearer {create_token(guest.id, guest.username)}'}
    assert (await client.post(url + '/reaction', headers=host, json=command)).status_code == 403
    prompt = (await client.get(url, headers=guest_headers)).json()['turn_states'][actor.id]['pending_riposte']
    assert prompt['automatic_reaction'] == 'riposte'
    combat_server_dice(d20=[15], damage=[3])
    result = await client.post(url + '/reaction', headers=guest_headers, json=command)
    assert result.status_code == 200, result.text
    assert (await client.post(url + '/reaction', headers=guest_headers, json=command)).json() == result.json()
    await db_session.refresh(actor)
    assert actor.class_resources['superiority_dice_remaining'] == 2


@pytest.mark.parametrize('fault', [None, 'before', 'after'])
async def test_ai_evasive_window_survives_automatic_riposte_and_turn_recovery(client, db_session,
        maneuver_battle, combat_server_dice, monkeypatch, fault):
    from api.combat import ai_turn as turn_api
    from services import combat_attack_service
    from services.combat_evasive_service import evasive_ac_bonus
    session, combat, hero, actor, headers, _, _ = maneuver_battle
    url, body, decision = await setup_ai(db_session, maneuver_battle, monkeypatch, 'evasive')
    actor.class_resources = {**actor.class_resources, 'maneuvers_known': ['evasive', 'riposte']}
    decision.return_value['attack_maneuver'] = None
    game = deepcopy(session.game_state)
    for index in (1, 2):
        game['enemies'].append({'id': f'guard{index}', 'name': f'Guard {index}', 'hp_current': 30,
            'derived': {'hp_max': 30, 'ac': 10, 'attack_bonus': 5, 'damage_dice': '1d6+2'}})
    session.game_state = game
    combat.entity_positions = {hero.id: {'x': 0, 'y': 0}, actor.id: {'x': 5, 'y': 6},
        'target': {'x': 10, 'y': 6}, 'guard1': {'x': 5, 'y': 5}, 'guard2': {'x': 7, 'y': 5}}
    await db_session.commit()
    base_ac = get_effective_derived(actor)['ac']
    rolls, roll = [], combat_attack_service.roll_attack

    def track(*args, **kwargs):
        result = roll(*args, **kwargs)
        rolls.append(result)
        return result

    monkeypatch.setattr(combat_attack_service, 'roll_attack', track)
    commit = turn_api.commit_revisioned
    if fault:
        async def fail(db, session, **kwargs):
            if fault == 'after':
                await commit(db, session, **kwargs)
            raise RuntimeError('evasive turn response lost')
        monkeypatch.setattr(turn_api, 'commit_revisioned', fail)
    combat_server_dice(d20=[9], damage=[3])
    if fault:
        with pytest.raises(RuntimeError, match='evasive turn response lost'):
            await client.post(url + '/ai-turn', headers=headers, json=body)
        monkeypatch.setattr(turn_api, 'commit_revisioned', commit)
        await db_session.refresh(actor)
        assert actor.class_resources['superiority_dice_remaining'] == (2 if fault == 'after' else 3)
        rolls.clear()
    waiting = await client.post(url + '/ai-turn', headers=headers, json=body)
    assert waiting.status_code == (409 if fault == 'after' else 200), waiting.text
    snapshot = (await client.get(url, headers=headers)).json()
    prompt = snapshot['turn_states'][actor.id]['pending_riposte']
    assert prompt['automatic_reaction'] == 'riposte'
    await db_session.refresh(actor)
    assert actor.class_resources['superiority_dice_remaining'] == 2 and evasive_ac_bonus(actor) == 0
    command = {'character_id': actor.id, 'combat_id': combat.id, 'pending_reaction_id': prompt['pending_reaction_id'],
        'reaction_type': 'riposte', 'target_id': 'guard1', 'automatic_reaction': True}
    combat_server_dice(d20=[15, 9], damage=[3])
    reacted = await client.post(url + '/reaction', headers=headers, json=command)
    assert reacted.status_code == 200 and not reacted.json()['pending_movement'], reacted.text
    assert (await client.post(url + '/reaction', headers=headers, json=command)).json() == reacted.json()
    await db_session.refresh(actor)
    assert actor.class_resources['superiority_dice_remaining'] == 1 and actor.hp_current == 30
    assert [result['target_ac'] for result in rolls if result['target_ac'] != 10] == [base_ac + 3] * (1 if fault == 'after' else 2)
    combat_server_dice(d20=[15], damage=[3])
    finished = await client.post(url + '/ai-turn', headers=headers, json=body)
    assert finished.status_code == 200 and finished.json()['damage'] == 18, finished.text
    await db_session.refresh(actor)
    assert actor.class_resources['superiority_dice_remaining'] == 1
    assert get_effective_derived(actor)['ac'] == base_ac and evasive_ac_bonus(actor) == 0
    assert decision.await_count == (2 if fault == 'before' else 1)
