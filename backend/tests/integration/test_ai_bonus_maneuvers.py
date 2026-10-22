from copy import deepcopy

import pytest

from services.dnd_rules import calc_derived, get_temporary_hp
from tests.integration.test_ai_battle_master import setup_ai, maneuver_battle, trip_battle, battle  # noqa: F401
from tests.integration.test_incoming_attack_timing import incoming_battle  # noqa: F401

pytestmark = pytest.mark.integration


@pytest.mark.parametrize('level,rolls,damage', [(3, [15], 12), (10, [15], 21),
    (18, [15], 30), (10, [20, 20, 15], 30), (10, [1, 1, 15], 9)])
async def test_ai_feint_pays_bonus_before_only_one_attack(client, db_session, maneuver_battle,
        combat_server_dice, monkeypatch, level, rolls, damage):
    _, combat, _, actor, headers, _, _ = maneuver_battle
    url, body, _ = await setup_ai(db_session, maneuver_battle, monkeypatch, 'feinting', level=level)
    combat_server_dice(d20=rolls, damage=[3])
    response = await client.post(url + '/ai-turn', headers=headers, json=body)
    assert response.status_code == 200, response.text
    result = response.json()
    assert result['damage'] == damage, result
    assert result['attack_result']['advantage']
    assert result['attack_result']['feinting_attack']['name'] == 'feinting'
    assert len(result['maneuver_results']) == 1
    await db_session.refresh(actor)
    await db_session.refresh(combat)
    assert actor.class_resources['superiority_dice_remaining'] == 2
    assert combat.turn_states[actor.id]['bonus_action_used']
    assert not actor.condition_durations.get('feinting_attack')
    assert (await client.post(url + '/ai-turn', headers=headers, json=body)).status_code == 409


@pytest.mark.parametrize('action,pool', [('attack', 0), ('dodge', 0), ('disengage', 0), ('attack', 7)])
async def test_ai_rally_composes_with_action_and_preserves_higher_pool(client, db_session,
        maneuver_battle, combat_server_dice, monkeypatch, action, pool):
    _, combat, hero, actor, headers, _, _ = maneuver_battle
    url, body, decision = await setup_ai(db_session, maneuver_battle, monkeypatch, 'rally')
    hero.hp_current = 15
    hero.class_resources = {**hero.class_resources, 'temporary_hp': pool}
    decision.return_value.update(action_type=action, attack_maneuver=None,
        bonus_maneuver='rally', bonus_target_id=hero.id, _destination={'x': 4, 'y': 6})
    await db_session.commit()
    combat_server_dice(d20=[15], damage=[3])
    response = await client.post(url + '/ai-turn', headers=headers, json=body)
    assert response.status_code == 200, response.text
    result = response.json()
    assert result['bonus_maneuver_result']['maneuver'] == 'rally'
    assert result['damage'] == (18 if action == 'attack' else 0), result
    await db_session.refresh(actor)
    await db_session.refresh(hero)
    await db_session.refresh(combat)
    assert actor.class_resources['superiority_dice_remaining'] == 2
    assert combat.turn_states[actor.id]['bonus_action_used']
    assert get_temporary_hp(hero) == max(3, pool)
    assert next(state for state in result['target_results'] if state['target_id'] == hero.id)['temporary_hp'] == max(3, pool)
    assert (await client.post(url + '/ai-turn', headers=headers, json=body)).status_code == 409


@pytest.mark.parametrize('kind', ['normal', 'multi', 'resistance', 'empty', 'unknown', 'scratch', 'manual',
    'critical', 'temporary', 'spent', 'concentration', 'lethal', 'ranged', 'immune'])
async def test_ai_parry_policy_reuses_unapplied_damage_and_control(client, db_session,
        incoming_battle, combat_server_dice, kind):
    from services.character_control_service import set_character_control
    session, hero, combat, headers, _ = incoming_battle
    hero.char_class, hero.subclass, hero.level = 'Fighter', 'Battle Master', 10
    hero.ability_scores = {**hero.ability_scores, 'dex': 14}
    hero.derived = {**calc_derived('Fighter', 10, hero.ability_scores, hero.subclass), 'hp_max': 30, 'ac': 14}
    if kind == 'resistance':
        hero.derived = {**hero.derived, 'resistances': ['slashing']}
    if kind == 'immune':
        hero.derived = {**hero.derived, 'immunities': ['slashing']}
    hero.class_resources = {'maneuvers_known': [] if kind == 'unknown' else ['parry'],
        'superiority_dice_remaining': 0 if kind == 'empty' else 3}
    hero.known_spells, hero.prepared_spells, hero.concentration = [], [], None
    if kind == 'temporary':
        hero.class_resources['temporary_hp'] = 5
    if kind == 'concentration':
        hero.concentration = 'Bless'
    if kind == 'lethal':
        hero.hp_current = 3
    if kind == 'spent':
        combat.turn_states = {hero.id: {'reaction_used': True}}
    if kind != 'manual':
        set_character_control(session, hero, user_id=None)
    game = deepcopy(session.game_state)
    enemy = game['enemies'][0]
    enemy['multiattack'] = 2 if kind == 'multi' else 1
    enemy['derived']['damage_dice'] = '1d4' if kind in {'scratch', 'concentration', 'lethal'} else '2d6+3'
    if kind == 'ranged':
        enemy['actions'] = [{'name': 'Bolt', 'type': 'ranged_attack', 'attack_bonus': 5,
            'damage_dice': '2d6+3', 'damage_type': 'slashing'}]
    session.game_state = game
    await db_session.commit()
    combat_server_dice(d20=[20 if kind == 'critical' else 15], damage=[3])
    response = await client.post(f'/game/combat/{session.id}/ai-turn', headers=headers,
        json={'expected_turn_token': '1:0:enemy'})
    assert response.status_code == 200, response.text
    result = response.json()
    await db_session.refresh(hero)
    if kind == 'manual':
        assert any(option['type'] == 'parry' for option in result['reaction_prompt']['options'])
        assert hero.hp_current == 30 and hero.class_resources['superiority_dice_remaining'] == 3
    else:
        expected = {'normal': 4, 'multi': 13, 'resistance': 4, 'empty': 9, 'unknown': 9,
            'scratch': 3, 'critical': 10, 'temporary': 0, 'spent': 9, 'concentration': 0,
            'lethal': 0, 'ranged': 9, 'immune': 0}[kind]
        assert hero.hp_current == (3 if kind == 'lethal' else 30) - expected, result
        used = kind in {'normal', 'multi', 'critical', 'temporary', 'concentration', 'lethal'}
        assert hero.class_resources['superiority_dice_remaining'] == (0 if kind == 'empty' else 2 if used else 3)
        assert not result.get('reaction_prompt')
        if used:
            die = result['attack_result']['defender_reaction']['parry']
            assert die['faces'] == 10 and die['rolls'] == [3]
        if kind == 'temporary':
            assert get_temporary_hp(hero) == 1


@pytest.mark.parametrize('name', ['rally', 'feinting'])
async def test_real_context_plans_bonus_maneuvers_without_accepting_model_parameters(client,
        db_session, maneuver_battle, combat_server_dice, monkeypatch, name):
    from services.combat_ai_options import build_decision_options, select_decision
    _, _, hero, _, headers, _, _ = maneuver_battle
    url, body, decision = await setup_ai(db_session, maneuver_battle, monkeypatch, name)
    hero.hp_current = 15
    await db_session.commit()

    async def choose(**kwargs):
        options = build_decision_options(**{key: kwargs[key] for key in
            ('actor', 'actor_is_enemy', 'all_characters', 'all_enemies', 'positions', 'grid_data', 'battlefield')})
        field = 'bonus_maneuver' if name == 'rally' else 'attack_maneuver'
        option = next(option for option in options if option.get(field) == name and option['action_type'] == 'attack')
        assert len(options) <= 12
        result = select_decision(options, {'option_id': option['option_id'], 'bonus_target_id': 'forged',
            'attack_maneuver': 'lunging', '_bonus_maneuver_result': {'maneuver': 'forged'}})
        assert result.get('bonus_target_id') != 'forged' and not result.get('_bonus_maneuver_result')
        return result

    decision.side_effect = choose
    combat_server_dice(d20=[15], damage=[3])
    response = await client.post(url + '/ai-turn', headers=headers, json=body)
    assert response.status_code == 200, response.text
    assert response.json()['damage'] == (18 if name == 'rally' else 21)


@pytest.mark.parametrize('name', ['rally', 'feinting'])
async def test_bonus_plan_survives_readied_attack_and_driver_handoff(client, db_session,
        maneuver_battle, combat_server_dice, monkeypatch, name):
    from datetime import datetime, timedelta
    from uuid import uuid4
    from api.auth import create_token
    from models import User, SessionMember
    from services.combat_ready_action_service import build_ready_attack_payload
    session, combat, hero, actor, headers, _, _ = maneuver_battle
    url, body, decision = await setup_ai(db_session, maneuver_battle, monkeypatch, name)
    hero.hp_current = 15
    if name == 'rally':
        decision.return_value.update(attack_maneuver=None, bonus_maneuver='rally', bonus_target_id=hero.id)
    combat.entity_positions = {**combat.entity_positions, 'target': {'x': 10, 'y': 6}}
    hero.class_resources = {**hero.class_resources, 'maneuvers_known': []}
    states = deepcopy(combat.turn_states)
    states[hero.id].update(reaction_used=False, ready_action=build_ready_attack_payload(
        actor_id=hero.id, actor_name=hero.name, target_id=actor.id, target_name=actor.name))
    combat.turn_states = states
    guest = User(id=str(uuid4()), username=f'bonus-driver-{uuid4()}', password_hash='unused')
    db_session.add(guest)
    session.is_multiplayer, session.host_user_id = True, hero.user_id
    now = datetime.utcnow()
    host_member = SessionMember(session_id=session.id, user_id=hero.user_id, character_id=hero.id,
        role='host', last_seen_at=now)
    guest_member = SessionMember(session_id=session.id, user_id=guest.id, role='player', last_seen_at=now)
    db_session.add_all([host_member, guest_member])
    await db_session.commit()
    combat_server_dice(d20=[15], damage=[3])
    waiting = await client.post(url + '/ai-turn', headers=headers, json=body)
    assert waiting.status_code == 200 and waiting.json()['pending_movement'], waiting.text
    await db_session.refresh(actor)
    assert actor.class_resources['superiority_dice_remaining'] == (2 if name == 'rally' else 3)
    prompt = waiting.json()['reaction_prompt']
    command = {'character_id': hero.id, 'combat_id': combat.id, 'reaction_type': 'ready_attack',
        'pending_reaction_id': prompt['pending_reaction_id'], 'target_id': actor.id}
    released = await client.post(url + '/reaction', headers=headers, json=command)
    assert released.status_code == 200 and not released.json()['pending_movement'], released.text
    host_member.last_seen_at = now - timedelta(minutes=10)
    await db_session.commit()
    guest_headers = {'Authorization': f'Bearer {create_token(guest.id, guest.username)}'}
    assert (await client.post(url + '/ai-turn', headers=headers, json=body)).status_code == 403
    done = await client.post(url + '/ai-turn', headers=guest_headers, json=body)
    assert done.status_code == 200 and done.json()['damage'] == (18 if name == 'rally' else 21), done.text
    await db_session.refresh(actor)
    assert actor.class_resources['superiority_dice_remaining'] == 2
    assert decision.await_count == 1
    if name == 'rally':
        assert done.json()['bonus_maneuver_result'] == waiting.json()['bonus_maneuver_result']


@pytest.mark.parametrize('after_commit', [False, True])
async def test_automatic_parry_commit_fault_restores_damage_and_reaction(client, db_session,
        incoming_battle, combat_server_dice, monkeypatch, after_commit):
    from api.combat import ai_turn
    from services.character_control_service import set_character_control
    session, hero, _, headers, decision = incoming_battle
    hero.char_class, hero.subclass, hero.level = 'Fighter', 'Battle Master', 10
    hero.ability_scores = {**hero.ability_scores, 'dex': 14}
    hero.derived = {**calc_derived('Fighter', 10, hero.ability_scores, hero.subclass), 'ac': 14, 'hp_max': 30}
    hero.class_resources = {'maneuvers_known': ['parry'], 'superiority_dice_remaining': 3}
    hero.known_spells, hero.concentration = [], None
    set_character_control(session, hero, user_id=None)
    game = deepcopy(session.game_state)
    game['enemies'][0].update(multiattack=1)
    game['enemies'][0]['derived']['damage_dice'] = '2d6+3'
    session.game_state = game
    await db_session.commit()
    commit = ai_turn.commit_revisioned

    async def fail(db, session, **kwargs):
        if after_commit:
            await commit(db, session, **kwargs)
        raise RuntimeError('parry response lost')

    monkeypatch.setattr(ai_turn, 'commit_revisioned', fail)
    combat_server_dice(d20=[15], damage=[3])
    url, body = f'/game/combat/{session.id}/ai-turn', {'expected_turn_token': '1:0:enemy'}
    with pytest.raises(RuntimeError, match='parry response lost'):
        await client.post(url, headers=headers, json=body)
    monkeypatch.setattr(ai_turn, 'commit_revisioned', commit)
    await db_session.refresh(hero)
    assert hero.class_resources['superiority_dice_remaining'] == (2 if after_commit else 3)
    assert hero.hp_current == (26 if after_commit else 30)
    retried = await client.post(url, headers=headers, json=body)
    assert retried.status_code == (409 if after_commit else 200), retried.text
    await db_session.refresh(hero)
    assert hero.class_resources['superiority_dice_remaining'] == 2 and hero.hp_current == 26
    assert decision.await_count == (1 if after_commit else 2)


@pytest.mark.parametrize('name', ['rally', 'feinting'])
@pytest.mark.parametrize('after_commit', [False, True])
async def test_bonus_plan_commit_fault_is_atomic(client, db_session, maneuver_battle,
        combat_server_dice, monkeypatch, name, after_commit):
    from api.combat import ai_turn
    _, _, hero, actor, headers, _, _ = maneuver_battle
    url, body, decision = await setup_ai(db_session, maneuver_battle, monkeypatch, name)
    if name == 'rally':
        decision.return_value.update(attack_maneuver=None, bonus_maneuver='rally', bonus_target_id=hero.id)
    commit = ai_turn.commit_revisioned

    async def fail(db, session, **kwargs):
        if after_commit:
            await commit(db, session, **kwargs)
        raise RuntimeError('bonus response lost')

    monkeypatch.setattr(ai_turn, 'commit_revisioned', fail)
    combat_server_dice(d20=[15], damage=[3])
    with pytest.raises(RuntimeError, match='bonus response lost'):
        await client.post(url + '/ai-turn', headers=headers, json=body)
    monkeypatch.setattr(ai_turn, 'commit_revisioned', commit)
    await db_session.refresh(actor)
    await db_session.refresh(hero)
    assert actor.class_resources['superiority_dice_remaining'] == (2 if after_commit else 3)
    if name == 'rally':
        assert get_temporary_hp(hero) == (3 if after_commit else 0)
    retried = await client.post(url + '/ai-turn', headers=headers, json=body)
    assert retried.status_code == (409 if after_commit else 200), retried.text
    await db_session.refresh(actor)
    assert actor.class_resources['superiority_dice_remaining'] == 2
