"""Native ordinary movement preserves actual height and ground-route distance."""
import os
from uuid import uuid4

import pytest

from services.combat_death_save_service import turn_token
from services.dnd_rules import calc_derived
from tests.integration.test_authored_module_import import upload_env  # noqa: F401
from tests.integration.test_combat_feather_fall_169 import authored_combat_drop, persisted  # noqa: F401
from tests.integration.test_ready_enemy_weapon_shield_counters_189 import request


pytestmark = pytest.mark.integration


def move_command(combat, actor, x, y):
    return {'entity_id': actor.id, 'to_x': x, 'to_y': y, 'request_id': str(uuid4()),
        'combat_id': combat.id, 'expected_turn_token': turn_token(combat)}


async def native_fall(client, session, actor, combat, headers, label):
    url = f'/game/combat/{session.id}'
    command = move_command(combat, actor, 3, 1)
    waiting = await request(client, f'{label}-waiting-move', url + '/move', headers, command)
    assert waiting['pending_movement'] and waiting['movement_cost'] == 1
    prompt = waiting['reaction_prompt']
    assert prompt['trigger'] == 'fall_damage'
    decline = {'character_id': actor.id, 'combat_id': combat.id,
        'pending_reaction_id': prompt['pending_reaction_id'], 'reaction_type': 'decline'}
    done = await request(client, f'{label}-decline-fall', url + '/reaction', headers, decline)
    assert not done.get('pending_movement')
    terminal = await request(client, f'{label}-terminal-move', url + '/move', headers, command)
    return terminal, waiting, done, command, decline


async def test_actual_landing_then_full_zero_height_route(client, db_session, authored_combat_drop, monkeypatch):
    if directory := os.environ.get('B221_EVIDENCE_DIR'):
        monkeypatch.setenv('C189_EVIDENCE_DIR', directory)
    session, actor, combat, headers, _, rolls = authored_combat_drop
    await native_fall(client, session, actor, combat, headers, 'land-then-walk')
    await persisted(db_session, session, actor, combat)
    assert combat.entity_positions[actor.id] == {'x': 2, 'y': 1, 'z': 0}
    assert actor.hp_current == 23 and 'prone' in actor.conditions
    assert combat.turn_states[actor.id]['movement_used'] == 1
    assert rolls == [(20, 18), (20, 1), (6, 3), (6, 4)]

    url = f'/game/combat/{session.id}'
    command = move_command(combat, actor, 4, 1)
    walked = await request(client, 'land-then-walk-real-walk', url + '/move', headers, command)
    assert walked['movement_steps'] == 2 and not walked.get('movement_stop'), walked
    assert walked['stood_up'] and walked['stand_up_cost'] == 3
    assert walked['movement_cost'] == 2 and walked['movement_used'] == 6
    final = await persisted(db_session, session, actor, combat)
    actual = combat.entity_positions[actor.id]
    assert (actual['x'], actual['y'], actual.get('z', 0)) == (4, 1, 0)
    assert walked['movement']['from'] == {'x': 2, 'y': 1, 'z': 0}
    assert walked['movement']['to'] == walked['movement']['position'] == actual
    assert actor.hp_current == 23 and 'prone' not in actor.conditions
    assert await request(client, 'land-then-walk-replay', url + '/move', headers, command) == walked
    assert await persisted(db_session, session, actor, combat) == final
    assert rolls == [(20, 18), (20, 1), (6, 3), (6, 4)]


async def test_composed_move_receipts_report_actual_fall_heights(client, db_session, authored_combat_drop, monkeypatch):
    if directory := os.environ.get('B221_EVIDENCE_DIR'):
        monkeypatch.setenv('C189_EVIDENCE_DIR', directory)
    session, actor, combat, headers, _, rolls = authored_combat_drop
    terminal, waiting, done, command, decline = await native_fall(client, session, actor, combat, headers, 'drop-height')
    assert waiting['movement']['position'] == {'x': 2, 'y': 1, 'z': 20}
    assert terminal['movement']['position'] == {'x': 2, 'y': 1, 'z': 0}
    assert waiting['movement']['to'] == waiting['movement']['position']
    assert terminal['movement']['to'] == terminal['movement']['position']
    assert terminal['movement']['attempted_to'] == {'x': 3, 'y': 1}
    assert terminal['movement_steps'] == terminal['movement_cost'] == terminal['movement_used'] == 1
    final = await persisted(db_session, session, actor, combat)
    assert combat.entity_positions[actor.id] == terminal['movement']['to']
    assert actor.hp_current == 23 and 'prone' in actor.conditions
    url = f'/game/combat/{session.id}'
    assert await request(client, 'drop-height-replay-root', url + '/move', headers, command) == terminal
    assert await request(client, 'drop-height-replay-child', url + '/reaction', headers, decline) == done
    assert await persisted(db_session, session, actor, combat) == final
    assert rolls == [(20, 18), (20, 1), (6, 3), (6, 4)]


@pytest.mark.parametrize('start_height', [20, None], ids=['elevated-20', 'legacy-ground'])
async def test_same_height_native_walk_finishes_at_saved_point(
        client, db_session, authored_combat_drop, monkeypatch, start_height):
    if directory := os.environ.get('B221_EVIDENCE_DIR'):
        monkeypatch.setenv('C189_EVIDENCE_DIR', directory)
    session, actor, combat, headers, _, rolls = authored_combat_drop
    start = {'x': 1, 'y': 1, **({'z': start_height} if start_height is not None else {})}
    if start_height is None:
        combat.entity_positions = {**combat.entity_positions, actor.id: start}
        await db_session.commit()
    command = move_command(combat, actor, 1, 3)
    label = f'same-height-{start_height}'
    url = f'/game/combat/{session.id}/move'
    walked = await request(client, label, url, headers, command)
    terminal = await persisted(db_session, session, actor, combat)
    end = {**start, 'y': 3}
    assert walked['movement_steps'] == walked['movement_cost'] == walked['movement_used'] == 2
    assert not walked.get('movement_stop') and not walked.get('hazard_results')
    assert combat.entity_positions[actor.id] == end
    assert walked['movement']['from'] == start and walked['movement']['position'] == end
    assert walked['movement']['to'] == end
    assert await request(client, f'{label}-replay', url, headers, command) == walked
    assert await persisted(db_session, session, actor, combat) == terminal
    assert rolls == [(20, 18), (20, 1)]


@pytest.mark.parametrize('evasive', [False, True], ids=['stationary', 'evasive-rejected'])
async def test_same_square_at_positive_height_spends_no_movement_or_evasive_dice(
        client, db_session, authored_combat_drop, monkeypatch, evasive):
    if directory := os.environ.get('B221_EVIDENCE_DIR'):
        monkeypatch.setenv('C189_EVIDENCE_DIR', directory)
    session, actor, combat, headers, _, rolls = authored_combat_drop
    actor.char_class, actor.subclass, actor.level = 'Fighter', 'Battle Master', 3
    actor.derived = calc_derived('Fighter', 3, actor.ability_scores, 'Battle Master')
    actor.class_resources = {'superiority_dice_remaining': 4, 'maneuvers_known': ['evasive_footwork']}
    await db_session.commit()
    command = move_command(combat, actor, 1, 1)
    if evasive:
        command['evasive_footwork'] = True
    label = f'elevated-noop-{evasive}'
    url = f'/game/combat/{session.id}/move'
    result = await request(client, label, url, headers, command, status=400 if evasive else 200)
    if not evasive:
        assert result['movement_steps'] == result['movement_cost'] == result['movement_used'] == 0
        assert result['movement']['to'] == result['movement']['from'] == {'x': 1, 'y': 1, 'z': 20}
        assert not result.get('pending_movement')
        assert await request(client, f'{label}-replay', url, headers, command) == result
    await persisted(db_session, session, actor, combat)
    assert combat.entity_positions[actor.id] == {'x': 1, 'y': 1, 'z': 20}
    assert combat.turn_states.get(actor.id, {}).get('movement_used', 0) == 0
    assert actor.class_resources['superiority_dice_remaining'] == 4
    assert rolls == [(20, 18), (20, 1)]
