from copy import deepcopy
from uuid import uuid4

import pytest

from services.combat_evasive_service import evasive_ac_bonus
from services.dnd_rules import get_effective_derived
from tests.integration.test_battle_master_trip import battle, trip_battle  # noqa: F401
from tests.integration.test_battle_master_maneuvering import maneuver_battle  # noqa: F401

pytestmark = pytest.mark.integration


async def prepare(db, fixture):
    session, combat, hero, ally, headers, _, calls = fixture
    hero.class_resources = {**hero.class_resources, 'maneuvers_known': ['evasive']}
    combat.turn_states = {**combat.turn_states, hero.id: {'movement_used': 12, 'movement_max': 12,
        'base_movement_max': 6, 'action_used': False, 'reaction_used': False}}
    combat.entity_positions = {**combat.entity_positions, 'target': {'x': 6, 'y': 4}}
    await db.commit()
    declaration = {'entity_id': hero.id, 'target_id': ally.id, 'action_type': 'move',
        'move_to_x': 4, 'move_to_y': 5, 'combat_id': combat.id,
        'expected_turn_token': f'1:0:{hero.id}', 'evasive_footwork': True}
    return session, combat, hero, ally, headers, calls, declaration


@pytest.mark.parametrize('kind', ['normal', 'difficult', 'prone', 'exhausted_resource', 'speed_zero', 'before_commit', 'after_commit'])
async def test_prepared_movement_has_own_budget_and_evasive_window(client, db_session, maneuver_battle, monkeypatch, kind):
    from services import combat_attack_service
    from services import state_revision_service
    from services.state_revision_service import COMBAT_BATCH_KEY
    session, combat, hero, ally, headers, calls, declaration = await prepare(db_session, maneuver_battle)
    if kind == 'difficult': combat.grid_data = {'4_5': {'terrain': 'difficult'}}
    if kind == 'prone': hero.conditions = ['prone']
    await db_session.commit()
    url = f'/game/combat/{session.id}'
    declared = await client.post(url + '/ready-action', headers=headers, json=declaration)
    assert declared.status_code == 200, declared.text
    assert declared.json()['ready_action']['movement_budget_ft'] == 30
    assert declared.json()['turn_state']['movement_used'] == 12
    await db_session.refresh(hero)
    assert hero.class_resources['superiority_dice_remaining'] == 3 and not calls
    await db_session.refresh(combat)
    combat.current_turn_index = next(i for i, entry in enumerate(combat.turn_order) if entry['character_id'] == ally.id)
    combat.turn_states = {**combat.turn_states, ally.id: {'movement_used': 0, 'movement_max': 6}}
    if kind == 'exhausted_resource': hero.class_resources = {**hero.class_resources, 'superiority_dice_remaining': 0}
    if kind == 'speed_zero': hero.conditions = ['grappled']
    await db_session.commit()
    base_ac = get_effective_derived(hero)['ac']
    observed = []
    original_attack = combat_attack_service.roll_attack
    def attack(*args, **kwargs):
        result = original_attack(*args, **kwargs)
        observed.append(result['target_ac'])
        return result
    monkeypatch.setattr(combat_attack_service, 'roll_attack', attack)
    body = {'entity_id': ally.id, 'to_x': 4, 'to_y': 6, 'request_id': str(uuid4()),
        'combat_id': combat.id, 'expected_turn_token': f'1:{combat.current_turn_index}:{ally.id}'}
    response = await client.post(url + '/move', headers=headers, json=body)
    assert response.status_code == 200, response.text
    prompt = response.json().get('reaction_prompt')
    command = ({'character_id': hero.id, 'combat_id': combat.id, 'reaction_type': 'ready_move',
        'pending_reaction_id': prompt['pending_reaction_id'], 'target_id': ally.id} if prompt else None)
    original_commit = state_revision_service.commit_revisioned
    async def fail_commit(db, session, **kwargs):
        if db.sync_session.info.get(COMBAT_BATCH_KEY): return await original_commit(db, session, **kwargs)
        if kind == 'after_commit': await original_commit(db, session, **kwargs)
        raise RuntimeError('ready movement commit fault')
    if kind in {'before_commit', 'after_commit'}:
        monkeypatch.setattr(state_revision_service, 'commit_revisioned', fail_commit)
        with pytest.raises(RuntimeError, match='ready movement commit fault'):
            await client.post(url + '/reaction', headers=headers, json=command)
        assert evasive_ac_bonus(hero) == 0
        monkeypatch.setattr(state_revision_service, 'commit_revisioned', original_commit)
    if command:
        released = await client.post(url + '/reaction', headers=headers, json=command)
        assert released.status_code == 200, released.text
    response = await client.post(url + '/move', headers=headers, json=body)
    assert response.status_code == 200, response.text
    result = response.json()['ready_action_results'][0]
    before_replay = list(calls)
    assert (await client.post(url + '/move', headers=headers, json=body)).json() == response.json()
    assert calls == before_replay
    await db_session.refresh(hero)
    await db_session.refresh(combat)
    state = combat.turn_states[hero.id]
    assert state['movement_used'] == 12 and 'ready_action' not in state
    assert get_effective_derived(hero)['ac'] == base_ac and evasive_ac_bonus(hero) == 0
    if kind in {'exhausted_resource', 'speed_zero'}:
        assert not result['applied'] and not state.get('reaction_used')
        assert hero.class_resources['superiority_dice_remaining'] == (0 if kind == 'exhausted_resource' else 3)
        assert not calls
    else:
        assert observed and all(ac == base_ac + 3 for ac in observed)
        assert result['evasive_footwork']['ended'] and result['budget_ft'] == 30
        assert result['cost_ft'] == (20 if kind == 'prone' else 10 if kind == 'difficult' else 5)
        assert state['reaction_used'] and hero.class_resources['superiority_dice_remaining'] == 2


@pytest.mark.parametrize('kind', ['full_speed', 'too_far', 'wall', 'stale_battle', 'attack_option'])
async def test_ready_declaration_validates_real_speed_without_dash(client, db_session, maneuver_battle, kind):
    session, combat, hero, ally, headers, calls, body = await prepare(db_session, maneuver_battle)
    body['move_to_x'], body['move_to_y'] = 11, 5
    if kind == 'too_far': body['move_to_x'] = 12
    if kind == 'wall': combat.grid_data = {'7_5': {'terrain': 'wall'}}
    if kind == 'stale_battle': body['combat_id'] = 'old-battle'
    if kind == 'attack_option': body['action_type'] = 'attack'
    await db_session.commit()
    response = await client.post(f'/game/combat/{session.id}/ready-action', headers=headers, json=body)
    assert response.status_code == (200 if kind == 'full_speed' else 409 if kind == 'stale_battle' else 422 if kind == 'attack_option' else 400), response.text
    await db_session.refresh(hero)
    assert hero.class_resources['superiority_dice_remaining'] == 3 and not calls
