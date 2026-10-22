"""AI attack plans spend real Fighter resources through the HTTP turn owner."""
import asyncio
from copy import deepcopy
from unittest.mock import AsyncMock

import pytest

from services.combat_turn_state_service import DEFAULT_TURN_STATE
from services.dnd_rules import calc_derived
from tests.integration.test_battle_master_maneuvering import maneuver_battle, trip_battle, battle  # noqa: F401

pytestmark = pytest.mark.integration


async def setup_ai(db, fixture, monkeypatch, name, *, level=10, far=False):
    session, combat, hero, actor, headers, _, _ = fixture
    actor.level, actor.subclass = level, 'Battle Master'
    actor.ability_scores = {'str': 16, 'dex': 14, 'con': 14, 'int': 10, 'wis': 10, 'cha': 10}
    actor.derived = calc_derived('Fighter', level, actor.ability_scores, actor.subclass)
    actor.equipment = {'weapons': [{'name': 'Greatsword', 'equipped': True}]}
    actor.class_resources = {'superiority_dice_remaining': 3, 'maneuvers_known': [name] if name else []}
    combat.current_turn_index = 2
    combat.turn_states = {hero.id: {**DEFAULT_TURN_STATE, 'reaction_used': True},
        actor.id: {**DEFAULT_TURN_STATE}, 'target': {**DEFAULT_TURN_STATE, 'reaction_used': True}}
    combat.entity_positions = {**combat.entity_positions, actor.id: {'x': 4 if far else 5, 'y': 6}}
    decision = AsyncMock(return_value={'action_type': 'attack', 'target_id': 'target',
        'attack_maneuver': name, 'reason': 'fixed maneuver plan', '_planned': True})
    monkeypatch.setattr('services.ai_combat_agent.get_ai_decision', decision)
    monkeypatch.setattr('api.combat.ai_turn_attack.narrate_batch', AsyncMock(return_value=['']))
    await db.commit()
    return f'/game/combat/{session.id}', {'expected_turn_token': f'1:2:{actor.id}'}, decision


@pytest.mark.parametrize('name', ['trip', 'goading', 'menacing', 'distracting', 'disarm'])
async def test_ai_hit_maneuver_uses_one_die_for_attack_sequence(client, db_session,
        maneuver_battle, combat_server_dice, monkeypatch, name):
    session, combat, hero, actor, headers, _, _ = maneuver_battle
    url, body, decision = await setup_ai(db_session, maneuver_battle, monkeypatch, name)
    if name == 'disarm':
        game = deepcopy(session.game_state)
        game['enemies'][0]['equipment'] = {'weapons': [{'name': 'Longsword', 'equipped': True}]}
        session.game_state = game
        await db_session.commit()
    combat_server_dice(d20=[15, 1, 15, 15, 15] if name != 'distracting' else [15], damage=[3])
    response = await client.post(url + '/ai-turn', headers=headers, json=body)
    assert response.status_code == 200, response.text
    result = response.json()
    assert result['damage'] == 21, result
    assert len(result['maneuver_results']) == 1
    effect = result['maneuver_results'][0]['effect']
    assert result['maneuver_results'][0]['name'] == name
    if name != 'disarm':
        assert effect['name'] == name
    await db_session.refresh(session)
    await db_session.refresh(actor)
    await db_session.refresh(combat)
    assert actor.class_resources['superiority_dice_remaining'] == 2
    assert session.game_state['enemies'][0]['hp_current'] == 79
    if name == 'disarm':
        assert effect['dropped']
    else:
        assert effect['condition'] == {'trip': 'prone', 'goading': 'goaded', 'menacing': 'frightened',
            'distracting': 'distracted'}[name]
    assert decision.await_count == 1
    assert (await client.post(url + '/ai-turn', headers=headers, json=body)).status_code == 409
    await db_session.refresh(actor)
    assert actor.class_resources['superiority_dice_remaining'] == 2


@pytest.mark.parametrize('level,die', [(3, '1d8'), (10, '1d10'), (18, '1d12')])
async def test_ai_precision_retains_d20_and_growth_die(client, db_session, maneuver_battle,
        combat_server_dice, monkeypatch, level, die):
    session, combat, _, actor, headers, _, _ = maneuver_battle
    url, body, _ = await setup_ai(db_session, maneuver_battle, monkeypatch, 'precision', level=level)
    game = deepcopy(session.game_state)
    game['enemies'][0]['derived']['ac'] = 7 + actor.derived['attack_bonus'] + 2
    session.game_state = game
    await db_session.commit()
    combat_server_dice(d20=[7, 15], damage=[3])
    response = await client.post(url + '/ai-turn', headers=headers, json=body)
    assert response.status_code == 200, response.text
    result = response.json()
    roll = result['attack_result']
    assert roll['d20'] == 7 and roll['hit']
    assert roll['precision_attack']['die'] == die
    assert roll['attack_total'] == roll['precision_attack']['original_total'] + 3
    assert len(result['maneuver_results']) == 1
    await db_session.refresh(actor)
    assert actor.class_resources['superiority_dice_remaining'] == 2


@pytest.mark.parametrize('roll', [15, 20, 1])
async def test_ai_lunge_uses_one_attack_reach_without_free_followup(client, db_session, maneuver_battle,
        combat_server_dice, monkeypatch, roll):
    _, combat, _, actor, headers, _, _ = maneuver_battle
    url, body, _ = await setup_ai(db_session, maneuver_battle, monkeypatch, 'lunging', far=True)
    combat_server_dice(d20=[roll], damage=[3])
    response = await client.post(url + '/ai-turn', headers=headers, json=body)
    assert response.status_code == 200, response.text
    result = response.json()
    assert result['damage'] == (0 if roll == 1 else 21 if roll == 20 else 12), result
    assert result['entity_positions'][actor.id] == {'x': 4, 'y': 6}
    assert len(result['maneuver_results']) == 1
    await db_session.refresh(actor)
    assert actor.class_resources['superiority_dice_remaining'] == 2


async def test_ai_maneuver_concurrent_request_cannot_spend_twice(client, db_session,
        maneuver_battle, combat_server_dice, monkeypatch):
    session, _, _, actor, headers, _, _ = maneuver_battle
    url, body, decision = await setup_ai(db_session, maneuver_battle, monkeypatch, 'distracting')
    combat_server_dice(d20=[15], damage=[3])
    responses = await asyncio.gather(*(client.post(url + '/ai-turn', headers=headers, json=body) for _ in range(2)))
    assert sorted(r.status_code for r in responses) == [200, 409]
    assert decision.await_count == 1
    await db_session.refresh(session)
    await db_session.refresh(actor)
    assert actor.class_resources['superiority_dice_remaining'] == 2
    assert session.game_state['enemies'][0]['hp_current'] == 79


@pytest.mark.parametrize('name', ['trip', 'precision', 'lunging'])
async def test_live_ai_context_supplies_only_server_maneuver_candidates(client, db_session,
        maneuver_battle, combat_server_dice, monkeypatch, name):
    from services.combat_ai_options import build_decision_options, select_decision
    _, _, _, _, headers, _, _ = maneuver_battle
    url, body, decision = await setup_ai(db_session, maneuver_battle, monkeypatch, name, far=name == 'lunging')

    async def choose(**kwargs):
        assert kwargs['actor']['subclass'] == 'Battle Master'
        assert kwargs['actor']['class_resources']['superiority_dice_remaining'] == 3
        options = build_decision_options(**{key: kwargs[key] for key in
            ('actor', 'actor_is_enemy', 'all_characters', 'all_enemies', 'positions', 'grid_data', 'battlefield')})
        option = next(option for option in options if option.get('attack_maneuver') == name)
        return select_decision(options, {'option_id': option['option_id'], 'target_id': 'forged', 'damage': 999})

    decision.side_effect = choose
    combat_server_dice(d20=[15, 1, 15, 15], damage=[3])
    response = await client.post(url + '/ai-turn', headers=headers, json=body)
    assert response.status_code == 200 and response.json()['target_id'] == 'target', response.text


@pytest.mark.parametrize('mode', ['empty', 'unlearned', 'champion', 'fumble', 'impossible', 'hit', 'plain'])
async def test_ai_precision_never_spends_without_a_legal_use(client, db_session, maneuver_battle,
        combat_server_dice, monkeypatch, mode):
    session, _, _, actor, headers, _, _ = maneuver_battle
    url, body, _ = await setup_ai(db_session, maneuver_battle, monkeypatch, None if mode == 'plain' else 'precision')
    if mode == 'empty': actor.class_resources = {**actor.class_resources, 'superiority_dice_remaining': 0}
    if mode == 'unlearned': actor.class_resources = {**actor.class_resources, 'maneuvers_known': []}
    if mode == 'champion': actor.subclass = 'Champion'
    game = deepcopy(session.game_state)
    game['enemies'][0]['derived']['ac'] = 40 if mode == 'impossible' else 20
    session.game_state = game
    await db_session.commit()
    combat_server_dice(d20=[1 if mode == 'fumble' else 20 if mode == 'hit' else 7], damage=[3])
    response = await client.post(url + '/ai-turn', headers=headers, json=body)
    assert response.status_code == 200 and not response.json()['maneuver_results'], response.text
    await db_session.refresh(actor)
    assert actor.class_resources['superiority_dice_remaining'] == (0 if mode == 'empty' else 3)


@pytest.mark.parametrize('mode', ['resistance', 'legendary', 'immune', 'huge'])
async def test_ai_hit_uses_common_save_critical_and_resistance_rules(client, db_session,
        maneuver_battle, combat_server_dice, monkeypatch, mode):
    session, _, _, actor, headers, _, _ = maneuver_battle
    url, body, _ = await setup_ai(db_session, maneuver_battle, monkeypatch, 'trip', level=3)
    game = deepcopy(session.game_state)
    target = game['enemies'][0]
    if mode == 'resistance': target['resistances'] = ['slashing']
    if mode == 'legendary': target['legendary_resistances'] = 1
    if mode == 'immune': target['condition_immunities'] = ['prone']
    if mode == 'huge': target['size'] = 'Huge'
    session.game_state = game
    await db_session.commit()
    combat_server_dice(d20=[20, 1], damage=[3])
    response = await client.post(url + '/ai-turn', headers=headers, json=body)
    assert response.status_code == 200, response.text
    result = response.json()
    assert result['damage'] == (10 if mode == 'resistance' else 21)
    assert result['maneuver_results'][0]['damage_roll']['count'] == 2
    await db_session.refresh(session)
    await db_session.refresh(actor)
    assert actor.class_resources['superiority_dice_remaining'] == 2
    assert ('prone' in session.game_state['enemies'][0].get('conditions', [])) == (mode == 'resistance')


@pytest.mark.parametrize('ammo', [0, 1, 2])
async def test_ranged_ai_precision_pays_ammo_once_per_real_attack(client, db_session,
        maneuver_battle, combat_server_dice, monkeypatch, ammo):
    session, _, _, actor, headers, _, _ = maneuver_battle
    url, body, _ = await setup_ai(db_session, maneuver_battle, monkeypatch, 'precision')
    actor.equipment = {'weapons': [{'name': 'Longbow', 'equipped': True, 'ammo': ammo}]}
    game = deepcopy(session.game_state)
    game['enemies'][0]['derived']['ac'] = 16
    session.game_state = game
    await db_session.commit()
    combat_server_dice(d20=[7, 15], damage=[3])
    response = await client.post(url + '/ai-turn', headers=headers, json=body)
    assert response.status_code == 200, response.text
    result = response.json()
    assert result['damage'] == ammo * 5
    await db_session.refresh(actor)
    assert actor.equipment['weapons'][0]['ammo'] == 0
    assert actor.class_resources['superiority_dice_remaining'] == (3 if ammo == 0 else 2)


async def test_ai_plan_survives_human_ready_choice_during_approach(client, db_session,
        maneuver_battle, combat_server_dice, monkeypatch):
    from services.combat_ready_action_service import build_ready_attack_payload
    session, combat, hero, actor, headers, _, _ = maneuver_battle
    url, body, decision = await setup_ai(db_session, maneuver_battle, monkeypatch, 'distracting')
    combat.entity_positions = {**combat.entity_positions, 'target': {'x': 10, 'y': 6}}
    hero.class_resources = {**hero.class_resources, 'maneuvers_known': []}
    states = deepcopy(combat.turn_states)
    states[hero.id].update(reaction_used=False, ready_action=build_ready_attack_payload(
        actor_id=hero.id, actor_name=hero.name, target_id=actor.id, target_name=actor.name))
    combat.turn_states = states
    await db_session.commit()
    combat_server_dice(d20=[15], damage=[3])
    waiting = await client.post(url + '/ai-turn', headers=headers, json=body)
    assert waiting.status_code == 200 and waiting.json()['pending_movement'], waiting.text
    await db_session.refresh(actor)
    assert actor.class_resources['superiority_dice_remaining'] == 3
    prompt = waiting.json()['reaction_prompt']
    assert prompt['trigger'] == 'readied_attack'
    choice = {'character_id': hero.id, 'combat_id': combat.id, 'reaction_type': 'ready_attack',
        'pending_reaction_id': prompt['pending_reaction_id'], 'target_id': actor.id}
    released = await client.post(url + '/reaction', headers=headers, json=choice)
    assert released.status_code == 200 and not released.json()['pending_movement'], released.text
    done = await client.post(url + '/ai-turn', headers=headers, json=body)
    assert done.status_code == 200 and done.json()['damage'] == 21, done.text
    assert decision.await_count == 1
    await db_session.refresh(actor)
    assert actor.class_resources['superiority_dice_remaining'] == 2 and actor.hp_current == 21


@pytest.mark.parametrize('after_commit', [False, True])
async def test_ai_maneuver_commit_failures_preserve_resource_and_turn_token(client, db_session,
        maneuver_battle, combat_server_dice, monkeypatch, after_commit):
    from api.combat import ai_turn
    session, _, _, actor, headers, _, _ = maneuver_battle
    url, body, decision = await setup_ai(db_session, maneuver_battle, monkeypatch, 'distracting')
    commit = ai_turn.commit_revisioned

    async def fail(db, session, **kwargs):
        if after_commit:
            await commit(db, session, **kwargs)
        raise RuntimeError('AI maneuver response lost')

    monkeypatch.setattr(ai_turn, 'commit_revisioned', fail)
    combat_server_dice(d20=[15], damage=[3])
    with pytest.raises(RuntimeError, match='AI maneuver response lost'):
        await client.post(url + '/ai-turn', headers=headers, json=body)
    monkeypatch.setattr(ai_turn, 'commit_revisioned', commit)
    await db_session.refresh(actor)
    await db_session.refresh(session)
    assert actor.class_resources['superiority_dice_remaining'] == (2 if after_commit else 3)
    assert session.game_state['enemies'][0]['hp_current'] == (79 if after_commit else 100)
    retried = await client.post(url + '/ai-turn', headers=headers, json=body)
    assert retried.status_code == (409 if after_commit else 200), retried.text
    await db_session.refresh(actor)
    assert actor.class_resources['superiority_dice_remaining'] == 2
    assert decision.await_count == (1 if after_commit else 2)


async def test_ai_thrown_weapon_tracks_recovery_without_extra_attack(client, db_session,
        maneuver_battle, combat_server_dice, monkeypatch):
    from services.combat_thrown_recovery_service import THROWN_RECOVERY_POOL_KEY
    session, combat, _, actor, headers, _, _ = maneuver_battle
    url, body, _ = await setup_ai(db_session, maneuver_battle, monkeypatch, 'distracting')
    actor.equipment = {'weapons': [{'name': 'Javelin', 'equipped': True, 'type': 'ranged', 'quantity': 1}]}
    combat.entity_positions = {**combat.entity_positions, 'target': {'x': 9, 'y': 6}}
    await db_session.commit()
    combat_server_dice(d20=[15], damage=[3])
    response = await client.post(url + '/ai-turn', headers=headers, json=body)
    assert response.status_code == 200, response.text
    # This authored ranged weapon uses Dexterity (+2), not a standard melee javelin.
    assert response.json()['damage'] == 8, response.text
    await db_session.refresh(actor)
    await db_session.refresh(session)
    assert not actor.equipment['weapons']
    items = session.game_state[THROWN_RECOVERY_POOL_KEY]['items']
    assert len(items) == 1 and items[0]['character_id'] == actor.id and items[0]['weapon'] == 'Javelin'


@pytest.mark.parametrize('handoff', [False, True])
async def test_only_current_multiplayer_driver_can_spend_ai_maneuvers(client, db_session,
        maneuver_battle, combat_server_dice, monkeypatch, handoff):
    from datetime import datetime, timedelta
    from uuid import uuid4
    from api.auth import create_token
    from models import SessionMember, User
    session, _, hero, actor, host, _, _ = maneuver_battle
    url, body, decision = await setup_ai(db_session, maneuver_battle, monkeypatch, 'distracting')
    guest = User(id=str(uuid4()), username=f'ai-driver-{uuid4()}', password_hash='unused')
    db_session.add(guest)
    session.is_multiplayer, session.host_user_id = True, hero.user_id
    now = datetime.utcnow()
    db_session.add_all([
        SessionMember(session_id=session.id, user_id=hero.user_id, character_id=hero.id,
            role='host', last_seen_at=now - timedelta(minutes=10) if handoff else now),
        SessionMember(session_id=session.id, user_id=guest.id, role='player', last_seen_at=now)])
    await db_session.commit()
    guest_headers = {'Authorization': f'Bearer {create_token(guest.id, guest.username)}'}
    operator, forbidden = (guest_headers, host) if handoff else (host, guest_headers)
    assert (await client.post(url + '/ai-turn', headers=forbidden, json=body)).status_code == 403
    await db_session.refresh(actor)
    assert actor.class_resources['superiority_dice_remaining'] == 3 and decision.await_count == 0
    combat_server_dice(d20=[15], damage=[3])
    result = await client.post(url + '/ai-turn', headers=operator, json=body)
    assert result.status_code == 200 and result.json()['damage'] == 21, result.text
    await db_session.refresh(actor)
    assert actor.class_resources['superiority_dice_remaining'] == 2
    assert (await client.post(url + '/ai-turn', headers=operator, json=body)).status_code == 409


async def test_ai_plan_never_spends_player_controlled_fighter_resources(client, db_session,
        maneuver_battle, monkeypatch):
    from services.character_control_service import set_character_control
    session, _, hero, actor, headers, _, _ = maneuver_battle
    url, body, decision = await setup_ai(db_session, maneuver_battle, monkeypatch, 'distracting')
    set_character_control(session, actor, user_id=hero.user_id)
    await db_session.commit()
    assert (await client.post(url + '/ai-turn', headers=headers, json=body)).status_code == 400
    await db_session.refresh(actor)
    assert actor.class_resources['superiority_dice_remaining'] == 3 and decision.await_count == 0
