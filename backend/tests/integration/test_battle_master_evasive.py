"""Movement AC is tested against real opportunity/readied attack resolution."""
import asyncio
from copy import deepcopy
from uuid import uuid4

import pytest

from services.combat_evasive_service import evasive_ac_bonus
from services.dnd_rules import calc_derived, get_effective_derived
from tests.integration.test_battle_master_trip import battle, trip_battle  # noqa: F401
from tests.integration.test_battle_master_maneuvering import maneuver_battle, hit_to_movement  # noqa: F401

pytestmark = pytest.mark.integration


@pytest.fixture
async def evasive_battle(db_session, trip_battle):
    session, combat, hero, headers, _, calls = trip_battle
    hero.class_resources = {**hero.class_resources, 'maneuvers_known': ['evasive']}
    combat.turn_states = {hero.id: {'movement_used': 0, 'movement_max': 6, 'action_used': True,
        'bonus_action_used': True, 'reaction_used': False, 'attacks_made': 2, 'attacks_max': 2}}
    await db_session.commit()
    body = {'entity_id': hero.id, 'combat_id': combat.id, 'expected_turn_token': f'1:0:{hero.id}',
        'request_id': str(uuid4()), 'to_x': 4, 'to_y': 5, 'evasive_footwork': True}
    return session, combat, hero, headers, body, calls


@pytest.mark.parametrize('kind', ['normal', 'ready', 'level3', 'level18', 'sentinel', 'down'])
async def test_evasive_applies_during_attack_then_ends_and_replays(client, db_session, evasive_battle, monkeypatch, combat_server_dice, kind):
    from services import combat_attack_service
    from services.combat_ready_action_service import build_ready_attack_payload
    session, combat, hero, headers, body, calls = evasive_battle
    if kind.startswith('level'):
        hero.level = int(kind.removeprefix('level'))
        hero.derived = calc_derived('Fighter', hero.level, hero.ability_scores, hero.subclass)
    if kind == 'ready':
        combat.entity_positions = {**combat.entity_positions, 'target': {'x': 3, 'y': 5}}
        combat.turn_states = {**combat.turn_states, 'target': {'ready_action': build_ready_attack_payload(
            actor_id='target', actor_name='Target', target_id=hero.id, target_name=hero.name, trigger_match='enters_reach')}}
    if kind in {'sentinel', 'down'}:
        combat_server_dice(d20=[20], damage=[3])
        if kind == 'sentinel':
            game = deepcopy(session.game_state)
            game['enemies'][0]['traits'] = [{'name': 'Sentinel'}]
            session.game_state = game
        else:
            hero.hp_current = 1
    await db_session.commit()
    base_ac = get_effective_derived(hero)['ac']
    real, observed = combat_attack_service.roll_attack, []
    def track(*args, **kwargs):
        roll = real(*args, **kwargs)
        observed.append(roll)
        return roll
    monkeypatch.setattr(combat_attack_service, 'roll_attack', track)
    url = f'/game/combat/{session.id}/move'
    responses = await asyncio.gather(*(client.post(url, headers=headers, json=body) for _ in range(2)))
    assert all(r.status_code == 200 for r in responses), [r.text for r in responses]
    assert responses[0].json() == responses[1].json()
    effect = responses[0].json()['movement']['evasive_footwork']
    assert effect['ac_bonus'] == effect['total'] == 3 and effect['ended']
    assert effect['faces'] == (8 if hero.level < 10 else 12 if hero.level >= 18 else 10)
    assert len(observed) == 1 and observed[0]['target_ac'] == base_ac + 3
    await db_session.refresh(hero)
    await db_session.refresh(combat)
    assert hero.class_resources['superiority_dice_remaining'] == 2
    assert get_effective_derived(hero)['ac'] == base_ac and evasive_ac_bonus(hero) == 0
    if kind in {'sentinel', 'down'}:
        assert responses[0].json()['movement_stop']
        assert responses[0].json()['positions'][hero.id] == {'x': 5, 'y': 5}
    else:
        assert combat.turn_states[hero.id]['movement_used'] == 1
    if not responses[0].json()['combat_over']:
        assert combat.turn_states[hero.id]['action_used'] and combat.turn_states[hero.id]['bonus_action_used']
        assert not combat.turn_states[hero.id]['reaction_used']
        snapshot = (await client.get(f'/game/combat/{session.id}', headers=headers)).json()
        assert snapshot['entities'][hero.id]['derived']['ac'] == base_ac


@pytest.mark.parametrize('kind', ['same_cell', 'far', 'wall', 'occupied', 'unknown', 'empty', 'unbound', 'bad_bool', 'incapacitated'])
async def test_invalid_evasive_movement_never_pays(client, db_session, evasive_battle, kind):
    session, combat, hero, headers, body, calls = evasive_battle
    if kind == 'same_cell': body['to_x'] = 5
    if kind == 'far': body['to_x'] = 15
    if kind == 'wall': combat.grid_data = {'4_5': 'wall'}
    if kind == 'occupied': body['to_x'] = 6
    if kind == 'unknown': hero.class_resources = {**hero.class_resources, 'maneuvers_known': ['precision']}
    if kind == 'empty': hero.class_resources = {**hero.class_resources, 'superiority_dice_remaining': 0}
    if kind == 'unbound': body.pop('request_id')
    if kind == 'bad_bool': body['evasive_footwork'] = 'true'
    if kind == 'incapacitated': hero.conditions = ['incapacitated']
    await db_session.commit()
    before = deepcopy(hero.class_resources)
    result = await client.post(f'/game/combat/{session.id}/move', headers=headers, json=body)
    assert result.status_code in {400, 409, 422}, result.text
    await db_session.refresh(hero)
    assert hero.class_resources == before and calls == [] and evasive_ac_bonus(hero) == 0


async def test_reaction_movement_preview_then_evasive_execution(client, db_session, maneuver_battle, monkeypatch):
    from services import combat_attack_service
    session, combat, hero, ally, headers, _, calls = maneuver_battle
    ally.char_class, ally.subclass, ally.level = 'Fighter', 'Battle Master', 10
    ally.derived = calc_derived('Fighter', 10, ally.ability_scores, 'Battle Master')
    ally.class_resources = {'maneuvers_known': ['evasive'], 'superiority_dice_remaining': 3}
    game = deepcopy(session.game_state)
    game['enemies'].append({**deepcopy(game['enemies'][0]), 'id': 'other', 'name': 'Other'})
    session.game_state = game
    combat.turn_order = [*combat.turn_order, {'character_id': 'other', 'is_enemy': True}]
    combat.entity_positions = {**combat.entity_positions, 'other': {'x': 6, 'y': 6}}
    await db_session.commit()
    base_ac = get_effective_derived(ally)['ac']
    url, _, body, damage = await hit_to_movement(client, maneuver_battle)
    await db_session.refresh(combat)
    assert combat.turn_states[ally.id]['pending_maneuver_move']['evasive_footwork_available']
    body['evasive_footwork'] = True
    before = list(calls)
    preview = await client.post(url + '/reaction-move-preview', headers=headers, json=body)
    assert preview.status_code == 200, preview.text
    await db_session.refresh(ally)
    assert ally.class_resources['superiority_dice_remaining'] == 3 and calls == before
    real, observed = combat_attack_service.roll_attack, []
    def track(*args, **kwargs):
        roll = real(*args, **kwargs)
        observed.append(roll)
        return roll
    monkeypatch.setattr(combat_attack_service, 'roll_attack', track)
    response = await client.post(url + '/reaction', headers=headers, json=body)
    assert response.status_code == 200, response.text
    assert response.json()['reaction_effect']['evasive_footwork']['ac_bonus'] == 3
    assert response.json()['reaction_effect']['evasive_footwork']['ended']
    assert observed and all(roll['target_ac'] == base_ac + 3 for roll in observed)
    assert (await client.post(url + '/reaction', headers=headers, json=body)).json() == response.json()
    await db_session.refresh(ally)
    await db_session.refresh(combat)
    assert ally.class_resources['superiority_dice_remaining'] == 2
    assert combat.turn_states[ally.id]['reaction_used'] and combat.turn_states[ally.id]['movement_used'] == 25
    assert get_effective_derived(ally)['ac'] == base_ac and evasive_ac_bonus(ally) == 0


@pytest.mark.parametrize('stage', ['before_commit', 'after_commit'])
async def test_movement_faults_never_leave_ac_or_charge_twice(client, db_session, evasive_battle, monkeypatch, stage):
    from api.combat import movement
    from services.state_revision_service import COMBAT_BATCH_KEY
    session, combat, hero, headers, body, _ = evasive_battle
    base_ac = get_effective_derived(hero)['ac']
    original = movement.commit_revisioned
    async def fail(db, session, **kwargs):
        if db.sync_session.info.get(COMBAT_BATCH_KEY):
            return await original(db, session, **kwargs)
        if stage == 'after_commit': await original(db, session, **kwargs)
        raise RuntimeError('evasive commit fault')
    monkeypatch.setattr(movement, 'commit_revisioned', fail)
    url = f'/game/combat/{session.id}/move'
    with pytest.raises(RuntimeError, match='evasive commit fault'):
        await client.post(url, headers=headers, json=body)
    monkeypatch.setattr(movement, 'commit_revisioned', original)
    await db_session.refresh(hero)
    assert hero.class_resources['superiority_dice_remaining'] == (3 if stage == 'before_commit' else 2)
    assert get_effective_derived(hero)['ac'] == base_ac and evasive_ac_bonus(hero) == 0
    result = await client.post(url, headers=headers, json=body)
    assert result.status_code == 200, result.text
    assert (await client.post(url, headers=headers, json=body)).json() == result.json()
    await db_session.refresh(hero)
    assert hero.class_resources['superiority_dice_remaining'] == 2


async def test_only_current_controller_can_move_or_replay_evasive(client, db_session, evasive_battle, sample_user):
    from models import User, SessionMember
    from api.auth import create_token
    from services.character_control_service import set_character_control
    session, combat, hero, headers, body, calls = evasive_battle
    guest = User(id=str(uuid4()), username='evasive-guest', password_hash='not-a-login')
    db_session.add(guest)
    await db_session.flush()
    session.is_multiplayer, session.host_user_id = True, sample_user.id
    db_session.add_all([SessionMember(session_id=session.id, user_id=sample_user.id, character_id=hero.id, role='host'),
        SessionMember(session_id=session.id, user_id=guest.id, role='player')])
    await db_session.commit()
    guest_headers = {'Authorization': f'Bearer {create_token(guest.id, guest.username)}'}
    url = f'/game/combat/{session.id}/move'
    assert (await client.post(url, headers=guest_headers, json=body)).status_code == 403
    first = await client.post(url, headers=headers, json=body)
    assert first.status_code == 200, first.text
    before = list(calls)
    assert (await client.post(url, headers=guest_headers, json=body)).status_code == 403
    await db_session.refresh(session)
    set_character_control(session, hero, user_id=guest.id)
    await db_session.commit()
    assert (await client.post(url, headers=headers, json=body)).status_code == 403
    assert (await client.post(url, headers=guest_headers, json=body)).json() == first.json()
    assert calls == before
