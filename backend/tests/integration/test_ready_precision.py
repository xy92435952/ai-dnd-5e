"""Ready declaration -> trigger -> precision -> defensive choice, with durable receipts."""
import asyncio
from copy import deepcopy
from uuid import uuid4

import pytest

from models import Character
from services.character_control_service import set_character_control
from services.dnd_rules import calc_derived
from tests.integration.test_ready_incoming_reactions import incoming_battle, prepare_ready  # noqa: F401
from tests.integration.test_protection_style import protection_battle  # noqa: F401

pytestmark = pytest.mark.integration


async def setup_ready(db, battle, *, level=10, ranged=False, human=False):
    session, hero, combat, headers, _ = battle
    move = await prepare_ready(db, battle)
    hero.derived = {**hero.derived, 'ac': 20, 'hp_max': 50}
    hero.hp_current = 50
    hero.class_resources = {}
    actor = Character(id=str(uuid4()), user_id=hero.user_id, session_id=session.id, name='Precision sentry',
        char_class='Fighter', subclass='Battle Master', race='Human', level=level, hp_current=30,
        ability_scores={'str': 16, 'dex': 16, 'con': 14, 'int': 10, 'wis': 10, 'cha': 10},
        derived={}, is_player=False, conditions=[], condition_durations={},
        equipment={'weapons': [{'name': 'Javelin' if ranged else 'Longsword', 'equipped': True}]},
        class_resources={'maneuvers_known': ['precision'], 'superiority_dice_remaining': 3})
    actor.derived = calc_derived('Fighter', level, actor.ability_scores, 'Battle Master')
    db.add(actor)
    await db.flush()
    session.game_state = {**session.game_state, 'companion_ids': [actor.id]}
    # This suite exercises automatic attack math. Human trigger decisions have
    # their own full HTTP suite, using this fixture with human=True.
    set_character_control(session, actor, user_id=session.user_id if human else None)
    combat.turn_order = [*combat.turn_order, {'character_id': actor.id, 'name': actor.name, 'is_enemy': False}]
    combat.entity_positions = {**combat.entity_positions, actor.id: {'x': 5, 'y': 4}}
    combat.turn_states = {**combat.turn_states, 'enemy': {}, actor.id: {}}
    combat.current_turn_index = 2
    await db.commit()
    declaration = {'entity_id': actor.id, 'target_id': hero.id, 'action_type': 'attack',
        'is_ranged': ranged, 'attack_maneuver': 'precision', 'combat_id': combat.id,
        'expected_turn_token': f'1:2:{actor.id}', 'request_id': str(uuid4())}
    return actor, declaration, move


async def declare(client, battle, body):
    session, _, _, headers, _ = battle
    response = await client.post(f'/game/combat/{session.id}/ready-action', headers=headers, json=body)
    assert response.status_code == 200, response.text
    return response.json()


@pytest.mark.parametrize('level,die', [(3, '1d8'), (10, '1d10'), (18, '1d12')])
@pytest.mark.parametrize('ranged', [False, True])
async def test_ready_precision_spends_at_trigger_and_replay_never_repeats(client, db_session,
        incoming_battle, combat_server_dice, level, die, ranged):
    session, hero, combat, headers, _ = incoming_battle
    actor, body, move = await setup_ready(db_session, incoming_battle, level=level, ranged=ranged)
    first = await declare(client, incoming_battle, body)
    await db_session.refresh(actor)
    await db_session.refresh(combat)
    assert actor.class_resources['superiority_dice_remaining'] == 3
    assert first['ready_action']['attack_maneuver'] == 'precision'
    assert not combat.turn_states[actor.id].get('reaction_used')
    assert await declare(client, incoming_battle, body) == first
    combat.current_turn_index = 1
    await db_session.commit()
    combat_server_dice(d20=[10], damage=[6, 3])
    url = f'/game/combat/{session.id}/move'
    response = await client.post(url, headers=headers, json=move)
    assert response.status_code == 200, response.text
    result = response.json()['ready_action_results'][0]
    roll = result['attack_result']
    precision = roll['precision_attack']
    assert precision['die'] == die and precision['roll'] == 6
    assert roll['hit'] and precision['original_total'] < roll['target_ac'] <= roll['attack_total']
    assert roll['attack_total'] == precision['original_total'] + 6
    assert result['raw_damage'] == 6  # 3 weapon + 3 STR/DEX; precision never adds damage.
    await db_session.refresh(actor)
    await db_session.refresh(hero)
    await db_session.refresh(combat)
    assert actor.class_resources['superiority_dice_remaining'] == 2 and hero.hp_current == 44
    assert result['actor_state']['class_resources']['superiority_dice_remaining'] == 2
    assert combat.turn_states[actor.id]['reaction_used']
    assert not combat.turn_states[actor.id].get('attacks_made')
    saved = deepcopy((actor.equipment, actor.class_resources, hero.hp_current, combat.turn_states))
    assert (await client.post(url, headers=headers, json=move)).json() == response.json()
    assert await declare(client, incoming_battle, body) == first
    await db_session.refresh(actor)
    await db_session.refresh(hero)
    await db_session.refresh(combat)
    assert (actor.equipment, actor.class_resources, hero.hp_current, combat.turn_states) == saved


@pytest.mark.parametrize('mode', ['fumble', 'critical', 'no_dice', 'forgotten', 'parry', 'resistance'])
async def test_trigger_boundaries(client, db_session, incoming_battle, combat_server_dice, mode):
    session, hero, combat, headers, _ = incoming_battle
    actor, body, move = await setup_ready(db_session, incoming_battle)
    await declare(client, incoming_battle, body)
    await db_session.refresh(combat)
    combat.current_turn_index = 1
    if mode == 'no_dice': actor.class_resources = {**actor.class_resources, 'superiority_dice_remaining': 0}
    if mode == 'forgotten': actor.class_resources = {**actor.class_resources, 'maneuvers_known': ['trip']}
    if mode == 'parry': hero.class_resources = {'maneuvers_known': ['parry'], 'superiority_dice_remaining': 2}
    if mode == 'resistance': hero.derived = {**hero.derived, 'resistances': ['slashing']}
    await db_session.commit()
    combat_server_dice(d20=[1 if mode == 'fumble' else 20 if mode == 'critical' else 10], damage=[6, 3])
    base = f'/game/combat/{session.id}'
    response = await client.post(base + '/move', headers=headers, json=move)
    assert response.status_code == 200, response.text
    first = response.json()
    result = first['ready_action_results'][0]
    await db_session.refresh(actor)
    assert actor.class_resources['superiority_dice_remaining'] == (0 if mode == 'no_dice' else 3 if mode == 'forgotten' else 2)
    if mode in {'no_dice', 'forgotten'}:
        assert 'precision_attack' not in result['attack_result'] and result['precision_unavailable']
        assert not result['attack_result']['hit']
    elif mode == 'parry':
        assert first['pending_movement'] and result['awaiting_damage'] and result['damage'] == 0
        await db_session.refresh(hero)
        assert hero.hp_current == 50
        choice = {'character_id': hero.id, 'combat_id': combat.id, 'reaction_type': 'parry',
            'pending_reaction_id': first['reaction_prompt']['pending_reaction_id']}
        combat_server_dice(d20=[20], damage=[2])
        answers = await asyncio.gather(*(client.post(base + '/reaction', headers=headers, json=choice) for _ in range(2)))
        assert all(answer.status_code == 200 for answer in answers), [answer.text for answer in answers]
        assert answers[0].json() == answers[1].json()
        final = (await client.post(base + '/move', headers=headers, json=move)).json()
        assert not final['pending_movement'] and final['ready_action_results'][0]['damage'] == 2
        await db_session.refresh(actor)
        assert actor.class_resources['superiority_dice_remaining'] == 2
    else:
        assert result['damage'] == {'fumble': 0, 'critical': 9, 'resistance': 3}[mode]
        assert result['attack_result']['is_crit'] == (mode == 'critical')


@pytest.mark.parametrize('mode,status', [('no_dice', 400), ('unknown', 400), ('spell', 422),
    ('move', 422), ('lunging', 400), ('stale', 409), ('no_token', 422)])
async def test_rejects_invalid_declaration_without_paying_action(client, db_session, incoming_battle, mode, status):
    session, _, combat, headers, _ = incoming_battle
    actor, body, _ = await setup_ready(db_session, incoming_battle)
    if mode == 'no_dice': actor.class_resources = {**actor.class_resources, 'superiority_dice_remaining': 0}
    if mode == 'unknown': actor.class_resources = {**actor.class_resources, 'maneuvers_known': ['trip']}
    if mode in {'spell', 'move'}: body['action_type'] = mode
    if mode == 'lunging': body['attack_maneuver'] = 'lunging'
    if mode == 'stale': body['expected_turn_token'] = '2:2:stale'
    if mode == 'no_token': body.pop('expected_turn_token')
    await db_session.commit()
    answer = await client.post(f'/game/combat/{session.id}/ready-action', headers=headers, json=body)
    assert answer.status_code == status, answer.text
    await db_session.refresh(combat)
    assert not combat.turn_states[actor.id].get('action_used')


async def test_same_request_cannot_change_intent_and_pending_actions_still_block_new_ready(client,
        db_session, incoming_battle):
    session, _, combat, headers, _ = incoming_battle
    actor, body, _ = await setup_ready(db_session, incoming_battle)
    first = await declare(client, incoming_battle, body)
    changed = {**body, 'attack_maneuver': None}
    url = f'/game/combat/{session.id}/ready-action'
    assert (await client.post(url, headers=headers, json=changed)).status_code == 409
    await db_session.refresh(combat)
    combat.turn_states = {**combat.turn_states, actor.id: {'pending_attack': {'hit': True}}}
    await db_session.commit()
    assert await declare(client, incoming_battle, body) == first  # Receipt bypasses new-action gates.
    assert (await client.post(url, headers=headers, json={**body, 'request_id': str(uuid4())})).status_code == 409


@pytest.mark.parametrize('after_commit', [False, True])
@pytest.mark.parametrize('phase', ['declaration', 'trigger'])
async def test_commit_failure_recovers_once(client, db_session, incoming_battle, combat_server_dice,
        monkeypatch, after_commit, phase):
    from api.combat import ready_actions, movement
    session, hero, combat, headers, _ = incoming_battle
    actor, body, move = await setup_ready(db_session, incoming_battle)
    if phase == 'trigger':
        await declare(client, incoming_battle, body)
        await db_session.refresh(combat)
        combat.current_turn_index = 1
        await db_session.commit()
    module = ready_actions if phase == 'declaration' else movement
    commit = module.commit_revisioned
    async def fault(db, session, **kwargs):
        if after_commit: await commit(db, session, **kwargs)
        raise RuntimeError('ready precision commit fault')
    monkeypatch.setattr(module, 'commit_revisioned', fault)
    url = f'/game/combat/{session.id}/' + ('ready-action' if phase == 'declaration' else 'move')
    command = body if phase == 'declaration' else move
    combat_server_dice(d20=[10], damage=[6, 3])
    with pytest.raises(RuntimeError, match='ready precision commit fault'):
        await client.post(url, headers=headers, json=command)
    monkeypatch.setattr(module, 'commit_revisioned', commit)
    combat_server_dice(d20=[10], damage=[6, 3])
    response = await client.post(url, headers=headers, json=command)
    assert response.status_code == 200, response.text
    await db_session.refresh(actor)
    await db_session.refresh(hero)
    assert actor.class_resources['superiority_dice_remaining'] == (3 if phase == 'declaration' else 2)
    assert hero.hp_current == (50 if phase == 'declaration' else 44)


async def test_precision_waits_for_protection_before_spending_or_rolling(client, db_session,
        protection_battle, combat_server_dice):
    from tests.integration.test_movement_protection import prepare, choice
    session, guard, combat, headers, _, _ = protection_battle
    move, actor_id, actor = await prepare(db_session, protection_battle, 'character_ready')
    actor.subclass = 'Battle Master'
    actor.class_resources = {'maneuvers_known': ['precision'], 'superiority_dice_remaining': 3}
    actor.derived = calc_derived('Fighter', actor.level, actor.ability_scores, actor.subclass)
    state = deepcopy(combat.turn_states)
    state[actor_id]['ready_action']['attack_maneuver'] = 'precision'
    combat.turn_states = state
    await db_session.commit()
    url = f'/game/combat/{session.id}'
    first = await client.post(url + '/move', headers=headers, json=move)
    assert first.status_code == 200 and first.json()['pending_movement'], first.text
    assert first.json()['reaction_prompt']['resolution_stage'] == 'before_attack'
    await db_session.refresh(actor)
    assert actor.class_resources['superiority_dice_remaining'] == 3
    combat_server_dice(d20=[10, 12], damage=[6, 3])
    response = await client.post(url + '/reaction', headers=headers,
        json=choice(guard, combat, first.json()['reaction_prompt']))
    assert response.status_code == 200, response.text
    final = (await client.post(url + '/move', headers=headers, json=move)).json()
    roll = final['ready_action_results'][0]['attack_result']
    assert roll['disadvantage'] and roll['precision_attack']['roll'] == 6
    await db_session.refresh(actor)
    assert actor.class_resources['superiority_dice_remaining'] == 2


async def test_replay_follows_current_multiplayer_controller(client, db_session, incoming_battle):
    from datetime import datetime
    from api.auth import create_token
    from models import User, SessionMember
    session, hero, combat, headers, _ = incoming_battle
    actor, body, _ = await setup_ready(db_session, incoming_battle)
    guest = User(id=str(uuid4()), username='ready-precision-guest', password_hash='unused')
    db_session.add(guest)
    await db_session.flush()
    session.is_multiplayer, session.host_user_id = True, hero.user_id
    actor.user_id, actor.is_player = guest.id, True
    set_character_control(session, actor, user_id=guest.id)
    db_session.add_all([SessionMember(session_id=session.id, user_id=hero.user_id, character_id=hero.id,
        role='host', last_seen_at=datetime.utcnow()), SessionMember(session_id=session.id, user_id=guest.id,
        character_id=actor.id, role='player', last_seen_at=datetime.utcnow())])
    await db_session.commit()
    auth = {'Authorization': f'Bearer {create_token(guest.id, guest.username)}'}
    url = f'/game/combat/{session.id}/ready-action'
    assert (await client.post(url, headers=headers, json=body)).status_code == 403
    first = await client.post(url, headers=auth, json=body)
    assert first.status_code == 200, first.text
    assert (await client.post(url, headers=headers, json=body)).status_code == 403
    await db_session.refresh(session)
    set_character_control(session, actor, user_id=hero.user_id)
    await db_session.commit()
    assert (await client.post(url, headers=auth, json=body)).status_code == 403
    assert (await client.post(url, headers=headers, json=body)).json() == first.json()
    await db_session.refresh(session)
    await db_session.refresh(combat)
    saved_turns = deepcopy(combat.turn_states)
    set_character_control(session, actor, user_id=guest.id)
    await db_session.commit()
    assert (await client.post(url, headers=headers, json=body)).status_code == 403
    assert (await client.post(url, headers=auth, json=body)).json() == first.json()
    await db_session.refresh(combat)
    assert combat.turn_states == saved_turns


async def test_enemy_target_and_repeated_trigger_use_the_same_weapon_rules(client, db_session,
        incoming_battle, combat_server_dice):
    from services.combat_ready_action_service import resolve_ready_actions_for_movement
    from services.combat_service import CombatService
    session, _, combat, _, _ = incoming_battle
    actor, body, _ = await setup_ready(db_session, incoming_battle)
    body['target_id'] = 'enemy'
    await declare(client, incoming_battle, body)
    await db_session.refresh(session)
    await db_session.refresh(combat)
    enemy = deepcopy(session.game_state['enemies'][0])
    enemy['derived']['ac'] = 20
    session.game_state = {**session.game_state, 'enemies': [enemy]}
    combat.current_turn_index = 0
    combat.entity_positions = {**combat.entity_positions, 'enemy': {'x': 6, 'y': 5}}
    await db_session.commit()
    combat_server_dice(d20=[10], damage=[6, 3])
    args = dict(db=db_session, session=session, combat=combat, moving_id='enemy', old_pos={'x': 7, 'y': 5},
        new_pos={'x': 6, 'y': 5}, combat_service=CombatService(), has_ally_adjacent_to=lambda *args: False,
        allow_incoming_reactions=True)
    first = await resolve_ready_actions_for_movement(**args)
    assert len(first) == 1 and first[0]['attack_result']['hit'] and first[0]['damage'] == 6
    assert session.game_state['enemies'][0]['hp_current'] == 94
    assert actor.class_resources['superiority_dice_remaining'] == 2
    assert await resolve_ready_actions_for_movement(**args) == []


async def test_untriggered_ready_expires_without_spending_precision(client, db_session, incoming_battle):
    from services.combat_ready_action_service import build_ready_action_expiry, apply_ready_action_expiry_to_turn_state
    _, _, combat, _, _ = incoming_battle
    actor, body, _ = await setup_ready(db_session, incoming_battle)
    await declare(client, incoming_battle, body)
    await db_session.refresh(combat)
    await db_session.refresh(actor)
    expiry = build_ready_action_expiry(combat, actor.id)
    apply_ready_action_expiry_to_turn_state(combat, actor.id, expiry)
    assert 'ready_action' not in combat.turn_states[actor.id]
    assert actor.class_resources['superiority_dice_remaining'] == 3
