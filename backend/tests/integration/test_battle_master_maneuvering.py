"""Hit -> damage -> another owner's movement, with real HTTP receipts."""
import asyncio
from copy import deepcopy
from datetime import datetime, timedelta
from uuid import uuid4

import pytest

from api.auth import create_token
from models import Character, SessionMember, User
from tests.integration.test_battle_master_trip import battle, trip_battle  # noqa: F401

pytestmark = pytest.mark.integration


@pytest.fixture
async def maneuver_battle(trip_battle, db_session):
    session, combat, hero, headers, body, calls = trip_battle
    hero.class_resources = {**hero.class_resources, 'maneuvers_known': ['maneuvering']}
    ally = Character(id=str(uuid4()), user_id=hero.user_id, session_id=session.id, name='同行者',
        char_class='Fighter', race='Human', level=1, hp_current=30, ability_scores=hero.ability_scores,
        derived={'base_speed': 30, 'ac': 15, 'hp_max': 30}, is_player=False)
    db_session.add(ally)
    session.game_state = {**session.game_state, 'companion_ids': [ally.id]}
    combat.turn_order = [*combat.turn_order, {'character_id': ally.id, 'name': ally.name, 'is_player': False, 'is_enemy': False}]
    combat.entity_positions = {**combat.entity_positions, ally.id: {'x': 5, 'y': 6}}
    combat.turn_states = {**combat.turn_states, ally.id: {'movement_used': 25, 'movement_max': 30, 'action_used': True, 'bonus_action_used': True}}
    await db_session.commit()
    return session, combat, hero, ally, headers, body, calls


async def hit_to_movement(client, fixture, *, target_id=None):
    session, combat, hero, ally, headers, body, _ = fixture
    url = f'/game/combat/{session.id}'
    hit = await client.post(url + '/attack-roll', headers=headers, json=body)
    assert hit.status_code == 200, hit.text
    answer = {'character_id': hero.id, 'combat_id': combat.id, 'target_id': target_id or ally.id,
        'reaction_type': 'maneuvering_attack', 'pending_reaction_id': hit.json()['reaction_prompt']['pending_reaction_id']}
    chosen = await client.post(url + '/reaction', headers=headers, json=answer)
    assert chosen.status_code == 200, chosen.text
    assert (await client.post(url + '/reaction', headers=headers, json=answer)).json() == chosen.json()
    damage_body = {'pending_attack_id': hit.json()['pending_attack_id']}
    damage = await client.post(url + '/damage-roll', headers=headers, json=damage_body)
    assert damage.status_code == 200, damage.text
    assert damage.json()['pending_movement'] and not damage.json()['combat_over']
    return url, damage_body, {'character_id': target_id or ally.id, 'combat_id': combat.id, 'target_id': 'target',
        'reaction_type': 'maneuver_move', 'pending_reaction_id': f"maneuver_move_{damage_body['pending_attack_id']}",
        'maneuver_move_path': [{'x': 4, 'y': 6}, {'x': 3, 'y': 6}]}, damage.json()


@pytest.mark.parametrize('mode', ['move', 'decline', 'last_enemy', 'crit', 'self', 'before_commit', 'after_commit'])
async def test_hit_followup_persists_and_replays(client, db_session, maneuver_battle, monkeypatch, mode):
    session, combat, hero, ally, headers, body, calls = maneuver_battle
    if mode == 'last_enemy':
        game = deepcopy(session.game_state)
        game['enemies'][0]['hp_current'] = 1
        session.game_state = game
    if mode == 'crit':
        monkeypatch.setattr('services.dnd_dice.random.randint', lambda low, high: 20 if high == 20 else 3)
    if mode == 'self':
        combat.turn_states = {**combat.turn_states, hero.id: {'reaction_used': False}}
    await db_session.commit()
    url, damage_body, answer, damage = await hit_to_movement(client, maneuver_battle, target_id=hero.id if mode == 'self' else None)
    assert damage['maneuver_damage']['count'] == (2 if mode == 'crit' else 1)
    await db_session.refresh(combat)
    await db_session.refresh(hero)
    await db_session.refresh(session)
    mover = hero if mode == 'self' else ally
    original_state = deepcopy(combat.turn_states[mover.id])
    assert original_state['pending_maneuver_move']['pending_reaction_id'] == answer['pending_reaction_id']
    assert hero.class_resources['superiority_dice_remaining'] == 2
    hp = session.game_state['enemies'][0]['hp_current']
    snapshot = await client.get(url, headers=headers)
    assert snapshot.status_code == 200 and snapshot.json()['reaction_pending'], snapshot.text
    assert snapshot.json()['turn_states'][mover.id]['pending_maneuver_move']['pending_reaction_id'] == answer['pending_reaction_id']
    blocked = await client.post(url + '/attack-roll', headers=headers, json={**body, 'request_id': str(uuid4())})
    assert blocked.status_code == 409, blocked.text
    preview = await client.post(url + '/reaction-move-preview', headers=headers, json=answer)
    assert preview.status_code == 200 and preview.json()['cost_ft'] == 10, preview.text
    await db_session.refresh(combat)
    assert combat.turn_states[mover.id] == original_state
    if mode == 'decline':
        answer = {k: v for k, v in answer.items() if k != 'maneuver_move_path'}
        answer['reaction_type'] = 'decline'
    if mode.endswith('commit'):
        from services import combat_maneuvering_service as decisions
        real = decisions.commit_revisioned
        async def fail(db, session, **kw):
            if mode == 'after_commit':
                await real(db, session, **kw)
            raise RuntimeError('movement fault')
        monkeypatch.setattr(decisions, 'commit_revisioned', fail)
        with pytest.raises(RuntimeError, match='movement fault'):
            await client.post(url + '/reaction', headers=headers, json=answer)
        monkeypatch.setattr(decisions, 'commit_revisioned', real)
    a, b = await asyncio.gather(*(client.post(url + '/reaction', headers=headers, json=answer) for _ in range(2)))
    assert a.status_code == b.status_code == 200, (a.text, b.text)
    assert a.json() == b.json()
    assert 'pending_maneuver_move' not in str(a.json()['reaction_effect'])
    assert a.json()['turn_state'].get('reaction_used', False) == (mode != 'decline')
    assert 'pending_maneuver_move' not in a.json()['turn_state']
    assert bool(a.json()['combat_over']) == (mode == 'last_enemy')
    if mover is ally:
        assert a.json()['turn_state']['movement_used'] == 25 and a.json()['turn_state']['action_used']
    await db_session.refresh(session)
    await db_session.refresh(hero)
    assert session.game_state['enemies'][0]['hp_current'] == hp
    assert hero.class_resources['superiority_dice_remaining'] == 2
    replay = await client.post(url + '/damage-roll', headers=headers, json=damage_body)
    assert replay.status_code == 200 and not replay.json()['pending_movement'], replay.text
    assert 'pending_maneuver_move' not in replay.json()['turn_state']
    tampered = {**answer, 'target_id': 'another-enemy'}
    assert (await client.post(url + '/reaction', headers=headers, json=tampered)).status_code == 409
    if mode != 'last_enemy':
        await db_session.refresh(combat)
        expected = {'x': 5, 'y': 6} if mode == 'decline' else {'x': 3, 'y': 6}
        assert combat.entity_positions[mover.id] == expected
        assert (combat.turn_states.get('target') or {}).get('reaction_used', False) is False


@pytest.mark.parametrize('mode', ['far', 'wrong_event', 'wrong_target', 'float', 'bool', 'extra_key', 'stand_string', 'unconscious'])
async def test_invalid_route_keeps_original_choice(client, db_session, maneuver_battle, mode):
    session, combat, hero, ally, headers, _, _ = maneuver_battle
    url, _, answer, _ = await hit_to_movement(client, maneuver_battle)
    if mode == 'far': answer['maneuver_move_path'] = [{'x': 0, 'y': 0}]
    if mode == 'wrong_event': answer['pending_reaction_id'] = 'foreign'
    if mode == 'wrong_target': answer['target_id'] = 'foreign'
    if mode == 'float': answer['maneuver_move_path'][0]['x'] = 4.5
    if mode == 'bool': answer['maneuver_move_path'][0]['x'] = True
    if mode == 'extra_key': answer['maneuver_move_path'][0]['budget'] = 100
    if mode == 'stand_string': answer['maneuver_stand_up'] = 'false'
    if mode == 'unconscious':
        ally.hp_current = 0
        ally.conditions = ['unconscious']
        await db_session.commit()
    rejected = await client.post(url + '/reaction', headers=headers, json=answer)
    assert rejected.status_code in {400, 409, 422}, rejected.text
    await db_session.refresh(combat)
    assert combat.turn_states[ally.id].get('pending_maneuver_move')
    assert not combat.turn_states[ally.id].get('reaction_used')
    assert combat.entity_positions[ally.id] == {'x': 5, 'y': 6}
    if mode == 'unconscious':
        answer.pop('maneuver_move_path')
        answer['reaction_type'] = 'decline'
        assert (await client.post(url + '/reaction', headers=headers, json=answer)).status_code == 200


async def test_guest_controls_only_their_followup(client, db_session, maneuver_battle):
    session, combat, hero, ally, headers, _, _ = maneuver_battle
    guest = User(id=str(uuid4()), username=f'guest-{uuid4()}', password_hash='unused')
    db_session.add(guest)
    ally.user_id, ally.is_player = guest.id, True
    session.is_multiplayer, session.host_user_id = True, hero.user_id
    session.game_state = {**session.game_state, 'companion_ids': []}
    db_session.add_all([SessionMember(session_id=session.id, user_id=hero.user_id, character_id=hero.id, role='host'),
        SessionMember(session_id=session.id, user_id=guest.id, character_id=ally.id, role='player')])
    await db_session.commit()
    guest_headers = {'Authorization': f'Bearer {create_token(guest.id, guest.username)}'}
    url, _, answer, _ = await hit_to_movement(client, maneuver_battle)
    own = await client.get(url, headers=guest_headers)
    other = await client.get(url, headers=headers)
    assert own.status_code == other.status_code == 200, (own.text, other.text)
    assert 'pending_maneuver_move' in own.json()['turn_states'][ally.id]
    assert 'pending_maneuver_move' not in other.json()['turn_states'][ally.id]
    assert other.json()['reaction_pending']
    # A foreign actor cannot steal the decision even by changing its character ID.
    foreign = {**answer, 'character_id': hero.id}
    assert (await client.post(url + '/reaction', headers=headers, json=foreign)).status_code == 409
    for route in ['/reaction', '/reaction-move-preview']:
        denied = await client.post(url + route, headers=headers, json=answer)
        assert denied.status_code == 403, denied.text
    accepted = await client.post(url + '/reaction', headers=guest_headers, json=answer)
    assert accepted.status_code == 200, accepted.text
    assert (await client.post(url + '/reaction', headers=headers, json=answer)).status_code == 403


@pytest.mark.parametrize('mode', ['hazard', 'sentinel', 'other_oa', 'ready'])
async def test_http_route_triggers_and_persists_partial_effects(client, db_session, maneuver_battle, mode):
    session, combat, hero, ally, headers, _, _ = maneuver_battle
    if mode in {'sentinel', 'other_oa'}:
        state = deepcopy(session.game_state)
        other = {**deepcopy(state['enemies'][0]), 'id': 'other', 'name': '守卫',
            'attack_bonus': 20, 'damage_dice': '1d4', 'damage_type': 'slashing',
            'traits': [{'name': 'Sentinel'}] if mode == 'sentinel' else []}
        state['enemies'].append(other)
        session.game_state = state
        combat.entity_positions = {**combat.entity_positions, 'other': {'x': 4, 'y': 5}}
        combat.turn_order = [*combat.turn_order, {'character_id': 'other', 'is_enemy': True}]
    if mode == 'sentinel':
        combat.turn_states = {**combat.turn_states, hero.id: {'reaction_used': False}}
    if mode == 'hazard':
        combat.grid_data = {'4_6': {'type': 'hazard', 'damage_dice': '1d6', 'damage_type': 'fire'}}
    if mode == 'ready':
        from services.combat_ready_action_service import build_ready_attack_payload
        state = deepcopy(session.game_state)
        enemy = state['enemies'][0]
        enemy['equipment'] = {'weapons': [{'name': 'Javelin', 'equipped': True, 'instance_id': 'prepared-javelin'}]}
        enemy['actions'] = [{'name': 'Javelin', 'required_weapon': 'Javelin', 'type': 'ranged_attack',
            'attack_bonus': 8, 'damage_dice': '1d6+3'}]
        session.game_state = state
        ready = build_ready_attack_payload(actor_id='target', actor_name='目标', target_id=ally.id,
            target_name=ally.name, is_ranged=True)
        ready['enemy_action'] = deepcopy(enemy['actions'][0])
        combat.turn_states = {**combat.turn_states, 'target': {'ready_action': ready}}
    await db_session.commit()
    url, _, answer, _ = await hit_to_movement(client, maneuver_battle, target_id=hero.id if mode == 'sentinel' else None)
    answer['maneuver_move_path'].append({'x': 2, 'y': 6})
    response = await client.post(url + '/reaction', headers=headers, json=answer)
    assert response.status_code == 200, response.text
    effect = response.json()['reaction_effect']
    await db_session.refresh(combat)
    if mode == 'hazard':
        assert effect['hazards'] and effect['actor_state']['hp_current'] == 27
    if mode == 'ready':
        assert effect['ready_action_results'] and combat.turn_states['target']['reaction_used']
    if mode == 'other_oa':
        assert [attack['attacker_id'] for attack in effect['opportunity_results']] == ['other']
        assert effect['distance_ft'] == 15
    if mode == 'sentinel':
        assert effect['stop_reason'] == 'sentinel' and effect['distance_ft'] == 10
        assert combat.entity_positions[hero.id] == {'x': 3, 'y': 6}
        # Even with unspent normal movement, a self-beneficiary has speed zero
        # for the rest of this turn. The effect must not last into another turn.
        body = {'entity_id': hero.id, 'to_x': 3, 'to_y': 7, 'combat_id': combat.id,
            'request_id': str(uuid4()), 'expected_turn_token': f'1:0:{hero.id}'}
        denied = await client.post(url + '/move', headers=headers, json=body)
        assert denied.status_code == 400 and '速度' in denied.text, denied.text
        combat.round_number = 2
        await db_session.commit()
        from services.combat_reaction_movement_service import plan_reaction_movement
        # Testing the token lifetime, independently of the reaction already used.
        combat.turn_states = {**combat.turn_states, hero.id: {**combat.turn_states[hero.id], 'reaction_used': False}}
        plan = await plan_reaction_movement(db_session, session=session, combat=combat, actor=hero, path=[{'x': 3, 'y': 7}])
        assert plan['budget_ft'] == 15


async def test_pending_smite_waits_for_movement(client, db_session, maneuver_battle, monkeypatch):
    session, combat, hero, ally, headers, _, _ = maneuver_battle
    # Exercise the shared hit-rider queue even before multiclass Fighter/Paladin
    # selection exists. All combat commands after eligibility are real services.
    monkeypatch.setattr('api.combat.attack_rolls.can_offer_smite', lambda *_a, **_k: True)
    url, damage_body, answer, damage = await hit_to_movement(client, maneuver_battle)
    assert damage['turn_state']['pending_smite'] and not damage['can_smite']
    response = await client.post(url + '/reaction', headers=headers, json=answer)
    assert response.status_code == 200, response.text
    replay = await client.post(url + '/damage-roll', headers=headers, json=damage_body)
    assert replay.json()['can_smite'] and replay.json()['turn_state']['pending_smite']


@pytest.mark.parametrize('mode', ['reaction_used', 'blind_deaf', 'different_plane', 'unconscious', 'hears', 'zero_speed'])
async def test_beneficiary_perception_and_reaction_admission(db_session, maneuver_battle, mode):
    from services.combat_maneuvering_service import movement_beneficiaries
    session, combat, hero, ally, _, _, _ = maneuver_battle
    if mode == 'reaction_used': combat.turn_states = {**combat.turn_states, ally.id: {'reaction_used': True}}
    if mode == 'blind_deaf': ally.conditions = ['blinded', 'deafened']
    if mode == 'different_plane': ally.class_resources = {'current_plane': 'ethereal'}
    if mode == 'unconscious': ally.hp_current = 0
    if mode == 'hears': ally.conditions = ['blinded']
    if mode == 'zero_speed': ally.conditions = ['grappled']
    targets = await movement_beneficiaries(db_session, session=session, combat=combat, character=hero)
    assert [str(target.id) for target in targets] == ([ally.id] if mode in {'hears', 'zero_speed'} else [])


@pytest.mark.parametrize('after_commit', [False, True])
async def test_damage_failure_recovery_does_not_duplicate_damage_or_prompt(client, db_session, maneuver_battle, monkeypatch, after_commit):
    session, combat, hero, ally, headers, body, _ = maneuver_battle
    url = f'/game/combat/{session.id}'
    hit = await client.post(url + '/attack-roll', headers=headers, json=body)
    attack_id = hit.json()['pending_attack_id']
    selected = await client.post(url + '/reaction', headers=headers, json={'character_id': hero.id,
        'combat_id': combat.id, 'reaction_type': 'maneuvering_attack', 'target_id': ally.id,
        'pending_reaction_id': hit.json()['reaction_prompt']['pending_reaction_id']})
    assert selected.status_code == 200, selected.text
    from api.combat import attack_rolls
    real = attack_rolls.commit_revisioned
    async def fail(db, session, **kw):
        if after_commit:
            await real(db, session, **kw)
        raise RuntimeError('damage commit fault')
    monkeypatch.setattr(attack_rolls, 'commit_revisioned', fail)
    with pytest.raises(RuntimeError, match='damage commit fault'):
        await client.post(url + '/damage-roll', headers=headers, json={'pending_attack_id': attack_id})
    monkeypatch.setattr(attack_rolls, 'commit_revisioned', real)
    a = await client.post(url + '/damage-roll', headers=headers, json={'pending_attack_id': attack_id})
    b = await client.post(url + '/damage-roll', headers=headers, json={'pending_attack_id': attack_id})
    assert a.status_code == b.status_code == 200 and a.json() == b.json(), (a.text, b.text)
    await db_session.refresh(session)
    await db_session.refresh(combat)
    await db_session.refresh(hero)
    assert session.game_state['enemies'][0]['hp_current'] == 100 - a.json()['total_damage']
    assert hero.class_resources['superiority_dice_remaining'] == 2
    prompts = [state['pending_maneuver_move'] for state in combat.turn_states.values() if state.get('pending_maneuver_move')]
    assert len(prompts) == 1 and prompts[0]['pending_attack_id'] == attack_id


async def test_normal_movement_sentinel_stop_also_limits_later_reaction(client, db_session, maneuver_battle):
    from services.combat_turn_state_service import DEFAULT_TURN_STATE
    session, combat, hero, ally, headers, _, _ = maneuver_battle
    hero.hp_current = 100
    state = deepcopy(session.game_state)
    state['enemies'].append({**deepcopy(state['enemies'][0]), 'id': 'guard', 'name': 'Guard',
        'attack_bonus': 20, 'damage_dice': '1d4', 'traits': [{'name': 'Sentinel'}]})
    session.game_state = state
    combat.entity_positions = {**combat.entity_positions, 'guard': {'x': 4, 'y': 5}}
    combat.turn_order = [*combat.turn_order, {'character_id': 'guard', 'is_enemy': True}]
    combat.turn_states = {**combat.turn_states, hero.id: dict(DEFAULT_TURN_STATE)}
    await db_session.commit()
    url = f'/game/combat/{session.id}'
    stopped = await client.post(url + '/move', headers=headers, json={'entity_id': hero.id, 'to_x': 5, 'to_y': 7,
        'request_id': str(uuid4()), 'combat_id': combat.id, 'expected_turn_token': f'1:0:{hero.id}'})
    assert stopped.status_code == 200, stopped.text
    assert stopped.json()['movement_stop']['type'] == 'sentinel'
    _, _, answer, _ = await hit_to_movement(client, maneuver_battle, target_id=hero.id)
    rejected = await client.post(url + '/reaction-move-preview', headers=headers, json=answer)
    assert rejected.status_code == 400 and '速度为0' in rejected.text, rejected.text
    answer.pop('maneuver_move_path')
    answer['reaction_type'] = 'decline'
    assert (await client.post(url + '/reaction', headers=headers, json=answer)).status_code == 200


@pytest.mark.parametrize('unclaimed', [False, True])
async def test_ai_driver_handoff_or_unclaimed_sheet_cannot_strand_movement(client, db_session, maneuver_battle, unclaimed):
    from services.character_control_service import set_character_control
    session, combat, hero, ally, headers, _, _ = maneuver_battle
    guest = User(id=str(uuid4()), username=f'move-driver-{uuid4()}', password_hash='unused')
    db_session.add(guest)
    session.is_multiplayer, session.host_user_id = True, hero.user_id
    now = datetime.utcnow()
    host_member = SessionMember(session_id=session.id, user_id=hero.user_id, character_id=hero.id, role='host', last_seen_at=now)
    guest_member = SessionMember(session_id=session.id, user_id=guest.id, character_id=None, role='player', last_seen_at=now)
    db_session.add_all([host_member, guest_member])
    if unclaimed:
        ally.is_player, ally.user_id = True, None
    else:
        set_character_control(session, ally, user_id=None)
    await db_session.commit()
    if unclaimed:
        from services.combat_maneuvering_service import movement_beneficiaries
        assert not await movement_beneficiaries(db_session, session=session, combat=combat, character=hero)
        return
    url, _, answer, _ = await hit_to_movement(client, maneuver_battle)
    await db_session.refresh(host_member)
    host_member.last_seen_at = now - timedelta(minutes=10)
    await db_session.commit()
    guest_headers = {'Authorization': f'Bearer {create_token(guest.id, guest.username)}'}
    pending = await client.get(url, headers=guest_headers)
    assert pending.status_code == 200, pending.text
    assert 'pending_maneuver_move' in pending.json()['turn_states'][ally.id]
    assert (await client.post(url + '/reaction', headers=headers, json=answer)).status_code == 403
    completed = await client.post(url + '/reaction', headers=guest_headers, json=answer)
    assert completed.status_code == 200, completed.text
