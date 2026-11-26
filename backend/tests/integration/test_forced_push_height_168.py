"""Native push consumers preserve an already saved, protected descent and receipts.

The fixture constructs the existing world motion/binding through its real services;
this is not acceptance of a new combat fall or a new Feather Fall casting entry.
"""
from copy import deepcopy

import pytest

from services.feather_fall_motion_service import (
    KEY, apply_feather_fall_motion, prepare_fall_targets,
    prepare_feather_fall_combat, bind_feather_fall_combat,
    advance_feather_fall_motion, public_feather_fall_rows,
)
from services.long_casting_clock_service import advance_clock_interval
from tests.integration.test_mending_targets import scene
from tests.integration.test_battle_master_trip import trip_battle, battle  # noqa: F401
from tests.integration.test_pushing_indomitable_hazards import pushing_battle  # noqa: F401
from tests.integration.test_authoritative_combat_spells import spell_battle  # noqa: F401
from tests.integration.test_burning_hands_area_147 import burning_battle  # noqa: F401
from tests.integration.test_thunderwave_area_148 import push_battle  # noqa: F401

pytestmark = pytest.mark.integration


def saved_descent(session, combat, caster, target):
    session.combat_active = False
    points = {identity: {**point, 'z': 70.0}
              for identity, point in combat.entity_positions.items()}
    scene(session, caster, points)
    snapshot = prepare_fall_targets(session, {'fall_id': 'push168', 'landing_z_ft': 0}, [target])
    apply_feather_fall_motion(session, 'saved-cast168', caster.id, snapshot['targets'], snapshot=snapshot)
    prepared = prepare_feather_fall_combat(session, participant_ids=list(points),
        grid_data={}, positions=points)
    combat.entity_positions, combat.grid_data = prepared['positions'], prepared['grid_data']
    bind_feather_fall_combat(session, combat, prepared)
    session.combat_active = True
    target.class_resources = {**target.class_resources, 'indomitable_remaining': 0}
    return deepcopy(session.game_state[KEY]['casts']['saved-cast168'])


def fixed_dice(monkeypatch, d20):
    values, calls = iter(d20), []
    def roll(low, high):
        value = next(values) if high == 20 else 3
        calls.append((high, value))
        return value
    monkeypatch.setattr('services.dnd_dice.random.randint', roll)
    return calls


async def unchanged_replay(client, db, session, combat, caster, target, headers, path, request, result, calls):
    for obj in (session, combat, caster, target):
        await db.refresh(obj)
    before = deepcopy((session.game_state, session.combat_revision, combat.entity_positions,
        combat.turn_states, caster.spell_slots, caster.class_resources, target.hp_current, calls))
    repeated = await client.post(path, headers=headers, json=request)
    assert repeated.status_code == 200 and repeated.json() == result, repeated.text
    for obj in (session, combat, caster, target):
        await db.refresh(obj)
    assert before == (session.game_state, session.combat_revision, combat.entity_positions,
        combat.turn_states, caster.spell_slots, caster.class_resources, target.hp_current, calls)


async def next_tick(session, combat, target, original, expected_xy):
    before_hp = target.hp_current
    await advance_clock_interval(None, session, 'push168-next-tick')
    advance_feather_fall_motion(session, combat=combat)
    assert combat.entity_positions[target.id] == {**expected_xy, 'z': 10.0}
    row = next(r for r in public_feather_fall_rows(session, combat=combat) if r['character_id'] == target.id)
    assert row['protected'] and row['current_z'] == 10
    saved = session.game_state[KEY]['casts']['saved-cast168']
    assert saved['stamp'] == original['stamp']
    assert saved['targets'][0]['deadline_tick'] == original['targets'][0]['deadline_tick']
    assert target.hp_current == before_hp


async def test_weapon_push_keeps_protected_height_and_original_damage_receipt(
        client, db_session, pushing_battle, monkeypatch):
    session, combat, hero, ward, headers, url, body = pushing_battle
    original = saved_descent(session, combat, hero, ward)
    await db_session.commit()
    calls = fixed_dice(monkeypatch, [19, 1])
    attack = await client.post(url + '/attack-roll', headers=headers, json=body)
    assert attack.status_code == 200, attack.text
    choice = {'character_id': hero.id, 'combat_id': combat.id, 'reaction_type': 'pushing_attack',
        'target_id': ward.id, 'maneuver_distance_ft': 10,
        'pending_reaction_id': attack.json()['reaction_prompt']['pending_reaction_id']}
    selected = await client.post(url + '/reaction', headers=headers, json=choice)
    assert selected.status_code == 200 and not selected.json().get('pending_save'), selected.text
    damage = {'pending_attack_id': attack.json()['pending_attack_id']}
    done = await client.post(url + '/damage-roll', headers=headers, json=damage)
    assert done.status_code == 200, done.text
    await db_session.refresh(combat)
    assert combat.entity_positions[ward.id] == {'x': 5, 'y': 8, 'z': 70.0}
    effect = done.json()['maneuver_effect']
    assert effect['path'] == [{'x': 5, 'y': y, 'z': 70.0} for y in (7, 8)]
    assert effect['distance_ft'] == 10 and not effect['hazards']
    assert done.json()['target_state']['position'] == combat.entity_positions[ward.id]
    await unchanged_replay(client, db_session, session, combat, hero, ward, headers,
        url + '/damage-roll', damage, done.json(), calls)
    assert hero.class_resources['superiority_dice_remaining'] == 2
    assert combat.turn_states[ward.id]['movement_used'] == 3
    await next_tick(session, combat, ward, original, {'x': 5, 'y': 8})


async def test_saved_area_push_keeps_protected_height_and_next_descent(
        db_session, push_battle):
    # The current Thunderwave target selector rejects non-zero height. Exercise
    # the saved displacement consumer directly, not a claimed high-altitude cast.
    from services.combat_area_push_service import advance_area_pushes
    session, caster, combat, _, _, ward = push_battle
    original = saved_descent(session, combat, caster, ward)
    await db_session.commit()
    pending = {'area_plan': {'version': 3, 'kind': 'thunderwave',
        'center': deepcopy(combat.entity_positions[caster.id]),
        'direction': {'x': 1, 'y': 0}, 'face_offset_ft': 0, 'include_origin': False,
        'creature_ids': [ward.id], 'inorganic_ids': [], 'objects': [],
        'push_origins': {ward.id: deepcopy(combat.entity_positions[ward.id])}},
        'area_sequence': {'event_id': 'saved-area168', 'phase': 'displacements',
            'targets': [ward.id], 'checkpoints': {ward.id: {'save_result': {'success': False},
                'application': {'target_state': {'target_id': ward.id}}}}}}
    cast_state = {'origin': {}, 'spell': {'name': 'Thunderwave', 'name_en': 'Thunderwave'}}
    await advance_area_pushes(db_session, session=session, combat=combat, caster=caster,
        pending=pending, cast_state=cast_state)
    assert combat.entity_positions[ward.id] == {'x': 5, 'y': 5, 'z': 70.0}
    result = pending['area_sequence']['checkpoints'][ward.id]['application']['target_state']
    assert result['forced_movement']['path'] == [{'x': x, 'y': 5, 'z': 70.0} for x in (4, 5)]
    assert result['forced_movement']['distance_ft'] == 10
    before = deepcopy((session.game_state, combat.entity_positions, pending))
    await advance_area_pushes(db_session, session=session, combat=combat, caster=caster,
        pending=pending, cast_state=cast_state)
    assert (session.game_state, combat.entity_positions, pending) == before
    assert ward.hp_current == 100 and combat.turn_states[ward.id]['movement_used'] == 3
    await next_tick(session, combat, ward, original, {'x': 5, 'y': 5})
