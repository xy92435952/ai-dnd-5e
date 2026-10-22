"""Lunging is a paid single attack on the fighter's own turn, including Ready."""
from copy import deepcopy
from unittest.mock import AsyncMock

import pytest

from services.combat_ready_action_service import build_ready_attack_payload
from tests.integration.test_battle_master_maneuvering import maneuver_battle, trip_battle, battle, hit_to_movement  # noqa: F401
from tests.integration.test_ready_trigger_choice import choice
from tests.integration.test_ready_precision import incoming_battle, protection_battle, setup_ready, declare  # noqa: F401
from tests.integration.test_opportunity_precision import shield_battle, spell_battle, prepare as prepare_opportunity  # noqa: F401

pytestmark = pytest.mark.integration


async def own_turn_ready(client, db, fixture, dice, monkeypatch, *, far=False, default=False, shield=False):
    session, combat, hero, ally, headers, _, _ = fixture
    target = ally
    if shield:
        from tests.integration.test_reaction_sweeping import add_secondary
        target = await add_secondary(db, session, combat, hero, {'x': 6, 'y': 7}, defense='shield')
        target.conditions = ['grappled']
        target.condition_durations = {'grappled': {'source_id': ally.id}}
        ally.derived = {**ally.derived, 'base_speed': 60}
    hero.class_resources = {**hero.class_resources, 'maneuvers_known': ['maneuvering', 'lunging', 'precision']}
    # Snapshot after Ready plus Action Surge: a held attack and a new Attack
    # action coexist. The latter grants the ally a real reaction movement.
    combat.turn_states = {**combat.turn_states, hero.id: {'reaction_used': False,
        'ready_action': build_ready_attack_payload(actor_id=hero.id, actor_name=hero.name,
            target_id=target.id, target_name=target.name, attack_maneuver='lunging' if default else None)}}
    ally.derived = {**ally.derived, 'ac': 20 if shield else 10}
    if far:
        combat.entity_positions = {**combat.entity_positions, ally.id: {'x': 6, 'y': 6}}
    monkeypatch.setattr('api.combat.reactions.narrate_action', AsyncMock(return_value=None))
    await db.commit()
    dice(d20=[15], damage=[3])
    url, damage, move, original = await hit_to_movement(client, fixture)
    move['maneuver_move_path'] = [{'x': 7, 'y': 6}] if far else [{'x': 4, 'y': 6}]
    response = await client.post(url + '/reaction', headers=headers, json=move)
    assert response.status_code == 200, response.text
    prompt = response.json()['reaction_prompt']
    assert prompt, response.json().get('maneuver_effect')
    assert prompt['trigger'] == 'readied_attack' and prompt['reactor_character_id'] == hero.id
    assert 'lunging' in [option.get('attack_maneuver') for option in prompt['options']]
    if far:
        assert [option['attack_maneuver'] for option in prompt['options']] == ['lunging']
    return url, damage, move, original, prompt, target


@pytest.mark.parametrize('far,default,roll', [(False, False, 15), (True, False, 15), (True, True, 15),
    (False, False, 20), (False, False, 1)])
async def test_ready_lunge_on_own_turn_has_one_saved_die_and_single_attack_reach(client, db_session,
        maneuver_battle, combat_server_dice, monkeypatch, far, default, roll):
    session, combat, hero, ally, headers, _, _ = maneuver_battle
    url, damage, move, original, prompt, _ = await own_turn_ready(client, db_session, maneuver_battle,
        combat_server_dice, monkeypatch, far=far, default=default)
    answer = {**choice(hero, combat, prompt), 'attack_maneuver': 'lunging'}
    if far:
        wrong = await client.post(url + '/reaction', headers=headers, json={**answer, 'attack_maneuver': 'none'})
        assert wrong.status_code == 409, wrong.text
    combat_server_dice(d20=[roll], damage=[3])
    done = await client.post(url + '/reaction', headers=headers, json=answer)
    assert done.status_code == 200 and not done.json()['pending_movement'], done.text
    assert (await client.post(url + '/reaction', headers=headers, json=answer)).json() == done.json()
    replay = await client.post(url + '/reaction', headers=headers, json=move)
    assert replay.status_code == 200 and not replay.json()['pending_movement'], replay.text
    await db_session.refresh(hero)
    await db_session.refresh(ally)
    await db_session.refresh(combat)
    assert hero.class_resources['superiority_dice_remaining'] == 1
    assert combat.turn_states[hero.id]['reaction_used']
    assert ally.hp_current == (30 if roll == 1 else 9 if roll == 20 else 18)
    from services.combat_ammunition_service import character_melee_reach
    assert character_melee_reach(hero) == 5
    root = (await client.post(url + '/damage-roll', headers=headers, json=damage)).json()
    assert not root['pending_movement'] and root['total_damage'] == original['total_damage']


async def test_ready_lunge_then_shield_preserves_spent_die(client, db_session, maneuver_battle,
        combat_server_dice, monkeypatch):
    _, combat, hero, ally, headers, _, _ = maneuver_battle
    url, damage, move, _, prompt, ward = await own_turn_ready(client, db_session, maneuver_battle,
        combat_server_dice, monkeypatch, far=True, shield=True)
    combat_server_dice(d20=[15], damage=[3])
    answer = {**choice(hero, combat, prompt), 'attack_maneuver': 'lunging'}
    waiting = await client.post(url + '/reaction', headers=headers, json=answer)
    assert waiting.status_code == 200 and waiting.json()['pending_movement'], waiting.text
    prompt = waiting.json()['reaction_prompt']
    assert prompt['reactor_character_id'] == ward.id
    done = await client.post(url + '/reaction', headers=headers, json=choice(ward, combat, prompt, 'shield'))
    assert done.status_code == 200 and not done.json()['pending_movement'], done.text
    await db_session.refresh(hero)
    await db_session.refresh(ward)
    assert ward.hp_current == 50 and hero.class_resources['superiority_dice_remaining'] == 1
    assert not (await client.post(url + '/reaction', headers=headers, json=answer)).json()['pending_movement']


async def test_declared_ready_lunge_cannot_be_forced_on_another_actors_turn(client, db_session,
        incoming_battle, combat_server_dice):
    session, _, combat, headers, _ = incoming_battle
    actor, body, move = await setup_ready(db_session, incoming_battle, human=True)
    actor.class_resources = {**actor.class_resources, 'maneuvers_known': ['lunging']}
    body['attack_maneuver'] = 'lunging'
    await db_session.commit()
    initial = await declare(client, incoming_battle, body)
    assert initial['ready_action']['attack_maneuver'] == 'lunging'
    await db_session.refresh(actor)
    await db_session.refresh(combat)
    assert actor.class_resources['superiority_dice_remaining'] == 3
    combat.current_turn_index = 1
    await db_session.commit()
    url = f'/game/combat/{session.id}'
    first = await client.post(url + '/move', headers=headers, json=move)
    assert first.status_code == 200, first.text
    prompt = first.json()['reaction_prompt']
    assert [option['attack_maneuver'] for option in prompt['options']] == ['none']
    answer = {**choice(actor, combat, prompt), 'attack_maneuver': 'lunging'}
    assert (await client.post(url + '/reaction', headers=headers, json=answer)).status_code == 409
    combat_server_dice(d20=[20], damage=[3])
    done = await client.post(url + '/reaction', headers=headers, json={**answer, 'attack_maneuver': 'none'})
    assert done.status_code == 200, done.text
    await db_session.refresh(actor)
    assert actor.class_resources['superiority_dice_remaining'] == 3


@pytest.mark.parametrize('fault_after', [False, True])
async def test_own_turn_lunge_restores_parent_after_commit_failure(client, db_session, maneuver_battle,
        combat_server_dice, monkeypatch, fault_after):
    from services import state_revision_service, combat_reaction_move_continuation_service as continuation
    _, combat, hero, ally, headers, _, _ = maneuver_battle
    url, damage, move, _, prompt, _ = await own_turn_ready(client, db_session, maneuver_battle,
        combat_server_dice, monkeypatch, far=True)
    answer = {**choice(hero, combat, prompt), 'attack_maneuver': 'lunging'}
    commit = continuation.commit_revisioned

    async def fail(db, session, **kwargs):
        if db.sync_session.info.get(state_revision_service.COMBAT_BATCH_KEY):
            return await commit(db, session, **kwargs)
        if fault_after:
            await commit(db, session, **kwargs)
        raise RuntimeError('lunging response lost')

    monkeypatch.setattr(continuation, 'commit_revisioned', fail)
    combat_server_dice(d20=[15], damage=[3])
    with pytest.raises(RuntimeError, match='lunging response lost'):
        await client.post(url + '/reaction', headers=headers, json=answer)
    monkeypatch.setattr(continuation, 'commit_revisioned', commit)
    await db_session.refresh(hero)
    await db_session.refresh(ally)
    assert hero.class_resources['superiority_dice_remaining'] == (1 if fault_after else 2)
    assert ally.hp_current == (18 if fault_after else 30)
    done = await client.post(url + '/reaction', headers=headers, json=answer)
    assert done.status_code == 200 and not done.json()['pending_movement'], done.text
    assert not (await client.post(url + '/reaction', headers=headers, json=move)).json()['pending_movement']


@pytest.mark.parametrize('roll,damage', [(15, 9), (20, 15), (1, 0)])
async def test_own_turn_opportunity_lunge_service_keeps_original_attack_math(client, db_session,
        shield_battle, combat_turn_intent, combat_server_dice, monkeypatch, roll, damage):
    from services.combat_opportunity_attack_service import eligible_character_opportunity, _resolve_character_opportunity
    session, actor, combat, _, _, _, _ = await prepare_opportunity(client, db_session, shield_battle,
        combat_turn_intent, monkeypatch, primary=True)
    actor.class_resources = {**actor.class_resources, 'maneuvers_known': ['lunging', 'precision', 'trip']}
    combat.current_turn_index = next(i for i, row in enumerate(combat.turn_order) if row['character_id'] == actor.id)
    enemies = deepcopy(session.game_state['enemies'])
    target = enemies[0]
    positions = combat.entity_positions
    old = positions[target['id']]
    new = {'x': old['x'], 'y': old['y'] - 1}
    derived = await eligible_character_opportunity(db_session, session, combat, actor, target,
        old, new, positions, {})
    assert derived is not None
    hp = target['hp_current']
    combat_server_dice(d20=[roll], damage=[3])
    result = await _resolve_character_opportunity(db_session, session, combat, actor, target, enemies,
        old_pos=old, new_pos=new, positions=positions, derived=derived, frame=None,
        allow_incoming_reactions=True, declared_maneuver='lunging')
    assert result['reaction_prompt'] is None and target['hp_current'] == hp - damage
    assert actor.class_resources['superiority_dice_remaining'] == 2
    assert combat.turn_states[actor.id]['reaction_used']
