"""A readied move can trigger the enemy's first melee hit on its own turn."""
from copy import deepcopy

import pytest

from services.character_control_service import set_character_control
from services.combat_absorb_elements_service import apply_absorb_elements_state, eligible_absorb_rider
from services.combat_turn_state_service import get_turn_state, save_turn_state
from tests.integration.test_ai_enemy_movement import setup_enemy_move
from tests.integration.test_authoritative_combat_spells import spell_battle  # noqa: F401
from tests.absorb_elements_helpers import prime_absorb_rider
from tests.integration.test_battle_master_trip import trip_battle, battle  # noqa: F401
from tests.integration.test_enemy_ready_movement import answer, arm_enemy
from tests.integration.test_spell_hit_shield import shield_battle  # noqa: F401
from tests.integration.test_weapon_shield_counterspell_186 import recorded_dice  # noqa: F401

pytestmark = pytest.mark.integration


@pytest.mark.parametrize(('attack_roll', 'expected_damage'), [(15, 13), (1, 0)])
async def test_enemy_own_turn_opportunity_uses_absorbed_element(client, db_session, shield_battle,
        combat_turn_intent, recorded_dice, monkeypatch, attack_roll, expected_damage):
    session, mover, combat, headers, _, ward = shield_battle
    url, _, decision = await setup_enemy_move(client, db_session, shield_battle,
        combat_turn_intent, monkeypatch, 'dash', ready=False)
    set_character_control(session, ward, user_id=session.user_id)
    mover.hp_current = 50
    mover.cantrips = mover.known_spells = []
    combat.current_turn_index = 0
    combat.entity_positions = {**combat.entity_positions, mover.id: {'x': 6, 'y': 6}}
    enemies = deepcopy(session.game_state['enemies'])
    enemy = enemies[0]
    enemy['actions'] = [{'name': 'Claw', 'type': 'melee weapon attack', 'attack_bonus': 5,
        'damage_dice': '1d4', 'damage_type': 'slashing', 'natural': True}]
    apply_absorb_elements_state(enemy, 'cold', 3, combat=combat)
    saved = deepcopy(enemy['class_resources']['absorb_elements'])
    save_turn_state(combat, 'target', {**get_turn_state(combat, 'target'), 'reaction_used': True})
    session.game_state = {**session.game_state, 'enemies': enemies}
    await db_session.commit()

    declaration = await combat_turn_intent(session.id, {'entity_id': mover.id, 'action_type': 'move',
        'target_id': 'target', 'trigger': 'target_moves', 'move_to_x': 6, 'move_to_y': 8})
    ready = await client.post(url + '/ready-action', headers=headers, json=declaration)
    assert ready.status_code == 200, ready.text
    for _ in range(2):
        end = await client.post(url + '/end-turn', headers=headers, json=await combat_turn_intent(session.id))
        assert end.status_code == 200, end.text
    request = await combat_turn_intent(session.id)
    assert request['expected_turn_token'] == '1:2:target'
    await db_session.refresh(session)
    await db_session.refresh(combat)
    source = session.game_state['enemies'][0]
    assert eligible_absorb_rider(source, combat)['cast_id'] == saved['cast_id']
    assert 'cold_resistance' not in source['conditions']

    dice, rolls = recorded_dice
    dice(d20=[attack_roll], damage=[4, 3, 3, 3])
    opening = await client.post(url + '/ai-turn', headers=headers, json=request)
    assert opening.status_code == 200, opening.text
    prompt = opening.json()['reaction_prompt']
    assert opening.json()['pending_movement'] and prompt['trigger'] == 'readied_move', opening.json()
    move = {'character_id': mover.id, 'combat_id': combat.id, 'reaction_type': 'ready_move',
        'pending_reaction_id': prompt['pending_reaction_id'], 'target_id': 'target'}
    released = await client.post(url + '/reaction', headers=headers, json=move)
    assert released.status_code == 200, released.text
    await db_session.refresh(mover)
    await db_session.refresh(session)
    await db_session.refresh(combat)
    assert combat.entity_positions[mover.id] == {'x': 6, 'y': 8}
    assert get_turn_state(combat, mover.id)['reaction_used']
    assert get_turn_state(combat, 'target')['reaction_used'], (combat.entity_positions, mover.hp_current, rolls, released.json())
    assert mover.hp_current == 50 - expected_damage, (released.json(), rolls)
    ready_state = get_turn_state(combat, mover.id)['ready_action_resolved']
    opportunity, = ready_state['opportunity_attacks']
    assert opportunity['damage'] == expected_damage
    if expected_damage:
        assert 'absorb_elements' not in session.game_state['enemies'][0]['class_resources']
        assert any(part['damage_type'] == 'cold' and part['damage'] == 9
            for part in opportunity['damage_components'])
        assert rolls == [(20, 15), (4, 4), (6, 3), (6, 3), (6, 3)]
    else:
        assert eligible_absorb_rider(session.game_state['enemies'][0], combat)['cast_id'] == saved['cast_id']
        assert rolls == [(20, 1)]

    saved_rolls = list(rolls)
    terminal = await client.post(url + '/ai-turn', headers=headers, json=request)
    assert terminal.status_code == 200 and not terminal.json()['pending_movement'], terminal.text
    replay = await client.post(url + '/reaction', headers=headers, json=move)
    assert replay.status_code == 200, replay.text
    assert (await client.post(url + '/reaction', headers=headers, json=move)).json() == replay.json()
    await db_session.refresh(mover)
    await db_session.refresh(session)
    assert mover.hp_current == 50 - expected_damage and decision.await_count == 1
    assert rolls == saved_rolls
    assert 'absorb_elements' not in session.game_state['enemies'][0]['class_resources']



@pytest.mark.parametrize('commit_fault', [None, 'before', 'after'])
async def test_character_own_turn_opportunity_uses_absorbed_element(
        client, db_session, trip_battle, recorded_dice, monkeypatch, commit_fault):
    session, combat, actor, headers, _, _ = trip_battle
    url, command = await arm_enemy(db_session, trip_battle)
    prime_absorb_rider(actor, combat, 'cold', 3)
    await db_session.commit()
    dice, rolls = recorded_dice
    dice(d20=[15], damage=[3])
    opening = await client.post(url + '/move', headers=headers, json=command)
    assert opening.status_code == 200 and opening.json()['pending_movement'], opening.text
    prompt = opening.json()['reaction_prompt']
    assert prompt['trigger'] == 'opportunity_attack_offer'
    choice = answer(actor, combat, prompt, maneuver='lunging')
    if commit_fault:
        from services import combat_reaction_move_continuation_service as continuation, state_revision_service
        commit = continuation.commit_revisioned

        async def interrupt(db, session, **kwargs):
            if db.sync_session.info.get(state_revision_service.COMBAT_BATCH_KEY):
                return await commit(db, session, **kwargs)
            if commit_fault == 'after':
                await commit(db, session, **kwargs)
            raise RuntimeError('absorbed opportunity response interrupted')

        with monkeypatch.context() as patch:
            patch.setattr(continuation, 'commit_revisioned', interrupt)
            with pytest.raises(RuntimeError, match='absorbed opportunity response interrupted'):
                await client.post(url + '/reaction', headers=headers, json=choice)
        await db_session.refresh(actor)
        await db_session.refresh(session)
        if commit_fault == 'before':
            assert 'absorb_elements' in actor.class_resources
            assert session.game_state['enemies'][0]['hp_current'] == 100
            dice(d20=[15], damage=[3])
        else:
            assert 'absorb_elements' not in actor.class_resources
            assert session.game_state['enemies'][0]['hp_current'] == 79

    completed = await client.post(url + '/reaction', headers=headers, json=choice)
    assert completed.status_code == 200 and not completed.json()['pending_movement'], completed.text
    for record in (session, actor, combat):
        await db_session.refresh(record)
    enemy = session.game_state['enemies'][0]
    move = get_turn_state(combat, 'target')['ready_action_resolved']
    assert enemy['hp_current'] == 79, (enemy['hp_current'], rolls)
    opportunity, = move['opportunity_attacks']
    assert opportunity['damage'] == 21
    assert any(part['damage_type'] == 'cold' and part['damage'] == 9
        for part in opportunity['damage_components'])
    attack_rolls = [(20, 15), (6, 3), (6, 3), (10, 3), (6, 3), (6, 3), (6, 3)]
    assert rolls == attack_rolls * (2 if commit_fault == 'before' else 1)
    assert 'absorb_elements' not in actor.class_resources
    assert actor.class_resources['superiority_dice_remaining'] == 2
    assert get_turn_state(combat, actor.id)['reaction_used']
    assert get_turn_state(combat, 'target')['reaction_used']
    assert combat.entity_positions[actor.id] == {'x': 5, 'y': 3}
    assert combat.entity_positions['target'] == {'x': 8, 'y': 5}
    saved_rolls = list(rolls)
    assert (await client.post(url + '/reaction', headers=headers, json=choice)).json() == completed.json()
    terminal = await client.post(url + '/move', headers=headers, json=command)
    assert terminal.status_code == 200 and not terminal.json()['pending_movement'], terminal.text
    assert (await client.post(url + '/move', headers=headers, json=command)).json() == terminal.json()
    assert rolls == saved_rolls
