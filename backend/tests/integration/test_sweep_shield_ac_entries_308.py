"""A paid NPC Shield applies to subsequent Ready and delegated Sweeping Attacks."""
from copy import deepcopy
from uuid import uuid4

import pytest

from services.combat_death_save_service import turn_token
from services.combat_turn_state_service import get_turn_state
from tests.integration.test_ai_sweeping import setup_sweep
from tests.integration.test_battle_master_maneuvering import battle, maneuver_battle, trip_battle  # noqa: F401
from tests.integration.test_ready_postroll_precision import incoming_battle, trigger  # noqa: F401
from tests.integration.test_ready_precision import setup_ready, declare
from tests.integration.test_reaction_sweeping import sweep_choice
from tests.integration.test_weapon_shield_counterspell_186 import recorded_dice  # noqa: F401

pytestmark = pytest.mark.integration
ROLLS = [(20, 12), (20, 12), (8, 6), (8, 5)]


async def post(client, url, headers, payload):
    result = await client.post(url, headers=headers, json=payload)
    assert result.status_code == 200, result.text
    return result.json()


def configure_shield(session, caster_id):
    enemies = deepcopy(session.game_state['enemies'])
    enemy = next(row for row in enemies if row['id'] == caster_id)
    enemy.update(char_class='Wizard', level=5, known_spells=['Shield'], prepared_spells=['Shield'],
        spell_slots={'1st': 1}, equipment={}, class_resources={}, conditions=[])
    enemy['derived']['ac'] = 15
    session.game_state = {**session.game_state, 'enemies': enemies}


async def buy_shield(client, db, session, combat, actor, caster_id, headers):
    actor.equipment = {'weapons': [{'name': 'Longbow', 'equipped': True, 'ammo': 3}]}
    await db.commit()
    spell_trigger = {'entity_id': actor.id, 'target_id': caster_id, 'action_type': 'ranged',
        'weapon_name': 'Longbow', 'request_id': str(uuid4()), 'combat_id': str(combat.id),
        'expected_turn_token': turn_token(combat)}
    url = f'/game/combat/{session.id}/attack-roll'
    cast = await post(client, url, headers, spell_trigger)
    assert 15 <= cast['attack_total'] < 20 and not cast['hit'] and cast['target_ac'] == 20
    assert await post(client, url, headers, spell_trigger) == cast
    return await verify_shield(db, session, combat, caster_id)


async def verify_shield(db, session, combat, caster_id):
    await db.refresh(session)
    await db.refresh(combat)
    enemy = next(row for row in session.game_state['enemies'] if row['id'] == caster_id)
    assert enemy['spell_slots'] == {'1st': 0} and 'shield_spell' in enemy['conditions']
    assert get_turn_state(combat, caster_id)['reaction_used']
    duration = enemy['condition_durations']['shield_spell']
    assert duration['spell_level'] == 1 and duration['expires_on'] == 'turn_start'
    return enemy['hp_current'], duration


def assert_sweep_misses(summary):
    assert 15 <= summary['attack_total'] < 20 and summary['damage_roll']['rolls'] == [5]
    assert (summary['target_ac'], summary['hit'], summary['total_damage']) == (20, False, 0)


async def test_ready_sweep_respects_active_enemy_shield(client, db_session, incoming_battle, recorded_dice):
    session, mover, combat, headers, _ = incoming_battle
    actor, declaration, move = await setup_ready(db_session, incoming_battle, level=5, human=True)
    declaration.pop('attack_maneuver')
    actor.equipment = {'weapons': [{'name': 'Longsword', 'equipped': True}]}
    actor.fighting_style = 'Defense'
    actor.class_resources = {'maneuvers_known': ['sweeping'], 'superiority_dice_remaining': 3}
    mover.derived = {**mover.derived, 'ac': 15}
    configure_shield(session, 'enemy')
    await db_session.commit()
    ready = await declare(client, incoming_battle, declaration)
    assert ready['turn_state']['action_used']
    await db_session.refresh(combat)
    combat.current_turn_index = 1
    await db_session.commit()
    dice, rolls = recorded_dice
    dice(d20=[12, 12], damage=[6, 5])
    original_hp, shield = await buy_shield(client, db_session, session, combat, mover, 'enemy', headers)
    assert original_hp == 100
    url = f'/game/combat/{session.id}'
    opening, release = await trigger(client, url, headers, actor, combat, move)
    answer = sweep_choice(actor, combat, opening['reaction_prompt'], 'enemy')
    done = await post(client, url + '/reaction', headers, answer)
    root = await post(client, url + '/move', headers, move)
    result, = root['ready_action_results']
    assert result['damage'] == 9 and root['movement_used'] == 1 and root['x'] == 6
    assert not done['pending_movement'] and await post(client, url + '/reaction', headers, answer) == done
    assert not (await post(client, url + '/reaction', headers, release))['pending_movement']
    await db_session.refresh(mover)
    await db_session.refresh(actor)
    assert mover.hp_current == 41 and actor.class_resources['superiority_dice_remaining'] == 2
    assert rolls == ROLLS
    hp, after = await verify_shield(db_session, session, combat, 'enemy')
    assert after == shield
    assert_sweep_misses(result['sweeping_attack'])
    assert hp == original_hp and get_turn_state(combat, actor.id)['reaction_used']


async def test_allied_ai_sweep_respects_active_enemy_shield(client, db_session, maneuver_battle,
        recorded_dice, combat_turn_intent, monkeypatch):
    session, combat, hero, actor, headers, _, _ = maneuver_battle
    url, ai, planner = await setup_sweep(db_session, maneuver_battle, monkeypatch, level=3)
    ai['combat_id'] = str(combat.id)
    actor.equipment = {'weapons': [{'name': 'Longsword', 'equipped': True}]}
    actor.fighting_style = 'Defense'
    configure_shield(session, 'second')
    rows = {row['character_id']: row for row in combat.turn_order}
    combat.turn_order = [rows[key] for key in ('second', hero.id, actor.id, 'target')]
    combat.entity_positions = {**combat.entity_positions, hero.id: {'x': 4, 'y': 5}}
    combat.current_turn_index = 1
    await db_session.commit()
    dice, rolls = recorded_dice
    dice(d20=[12, 12], damage=[6, 5])
    original_hp, shield = await buy_shield(client, db_session, session, combat, hero, 'second', headers)
    assert original_hp == 30
    ended = await post(client, url + '/end-turn', headers, await combat_turn_intent(session.id))
    assert ended['next_turn_index'] == 2
    result = await post(client, url + '/ai-turn', headers, ai)
    assert result['damage'] == 9 and result['target_new_hp'] == 91
    assert len(result['maneuver_results']) == 1 and planner.await_count == 1
    await db_session.refresh(actor)
    assert actor.class_resources['superiority_dice_remaining'] == 2 and rolls == ROLLS
    hp, after = await verify_shield(db_session, session, combat, 'second')
    assert after == shield
    assert_sweep_misses(result['sweeping_attack'])
    assert hp == original_hp
