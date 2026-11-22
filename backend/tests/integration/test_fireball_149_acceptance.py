"""Independent native Fireball contracts common to both proposed spread policies.

Only the pending policy selector is overridden; geometry/execution remain real.
These candidate-policy checks are not final acceptance before the project ruling.
Historical paid frames are explicit trusted fixtures, not a user downgrade endpoint.
A owns shared damage/reaction combinations.
"""
from copy import deepcopy
import json
import os
from pathlib import Path

import pytest

from schemas.gameplay import WorldEntity
from services.dnd_rules import calc_derived
from services.gameplay_domain import read_gameplay_state, write_gameplay_state
from services.weapon_bond_service import plane_of
from tests.integration.test_authoritative_combat_spells import spell_battle  # noqa: F401
from tests.integration.test_spell_hit_shield import shield_battle  # noqa: F401
from tests.integration.test_burning_hands_147_acceptance import (
    burning_battle, dice_spy, enemy, refresh,  # noqa: F401
)

pytestmark = pytest.mark.integration
NAME = '火球术'
PRIVATE = {'area_plan', 'area_cast_snapshot', 'area_spell_policy', 'area_sequence',
    'area_damage', 'area_cast_state', 'save_cover', 'area_save_cover',
    '_object_bindings', 'object_combat', 'area_shared_origin', '_object_visibility',
    'public_visible', 'area_shared_cutting_words_complete', 'ai_spell_continuation',
    'pending_ready_spell_hit', 'movement_applications', 'snapshot_fingerprint'}


def dictionaries(value):
    if isinstance(value, dict):
        yield value
        for child in value.values():
            yield from dictionaries(child)
    elif isinstance(value, list):
        for child in value:
            yield from dictionaries(child)


def assert_public(value):
    for row in dictionaries(value):
        assert not PRIVATE.intersection(row), PRIVATE.intersection(row)
        assert not (isinstance(row.get('continuation'), dict)
            and row['continuation'].get('kind') == 'spell_save')


def assert_center(value, point):
    centers = [row['area_center'] for row in dictionaries(value) if 'area_center' in row]
    assert centers and all(center == point for center in centers), centers


@pytest.fixture(params=['radius_only', 'route_limit'])
def spread_policy(monkeypatch, request):
    from services import combat_fireball_target_service as fire

    monkeypatch.setattr(fire, 'FIREBALL_SPREAD_RULE', request.param)
    return request.param


@pytest.fixture
async def fireball_battle(db_session, burning_battle):
    session, caster, combat, headers, body, ward = burning_battle
    caster.known_spells = caster.prepared_spells = [NAME]
    caster.spell_slots = {'3rd': 3, '4th': 1}
    caster.equipment = {'gear': ['Component Pouch']}
    ward.concentration = None
    session.game_state = {**session.game_state,
        'enemies': [enemy('target'), enemy('outside')]}
    combat.turn_order = [
        {'character_id': caster.id, 'initiative': 20, 'is_enemy': False},
        {'character_id': ward.id, 'initiative': 19, 'is_enemy': False},
        {'character_id': 'target', 'initiative': 10, 'is_enemy': True},
        {'character_id': 'outside', 'initiative': 9, 'is_enemy': True}]
    combat.entity_positions = {caster.id: {'x': 2, 'y': 6},
        ward.id: {'x': 8, 'y': 6}, 'target': {'x': 12, 'y': 6},
        'outside': {'x': 12, 'y': 7}}
    body.update(spell_name=NAME, spell_level=3, target_ids=[], aoe_center='8_6')
    body.pop('area_include_origin', None)
    await db_session.commit()
    return session, caster, combat, headers, body, ward


@pytest.mark.parametrize('entry', ['spell', 'spell-roll'])
async def test_open_sphere_dark_center_boundary_friends_and_replay(client, db_session,
        fireball_battle, combat_server_dice, monkeypatch, entry, spread_policy):
    session, caster, combat, headers, body, ward = fireball_battle
    # Fireball has no "a point you can see" requirement. This is not a wall.
    combat.grid_data = {**combat.grid_data, '8_6': 'darkness'}
    await db_session.commit()
    combat_server_dice(d20=[1, 20], damage=[3])
    rolls = dice_spy(monkeypatch)
    url = f'/game/combat/{session.id}'
    first = await client.post(url+'/'+entry, headers=headers, json=body)
    assert first.status_code == 200, first.text
    assert_public(first.json())
    command = body
    route = '/spell'
    if entry == 'spell-roll':
        await refresh(db_session, caster)
        assert caster.spell_slots == {'3rd': 3, '4th': 1}
        command = {'pending_spell_id': first.json()['pending_spell_id']}
        route = '/spell-confirm'
        first = await client.post(url+route, headers=headers, json=command)
        assert first.status_code == 200, first.text
    result = first.json()
    assert not result.get('pending_save') and not result.get('pending_defense')
    rows = {row['target_id']: row for row in result['target_results']}
    assert {ident: row['damage'] for ident, row in rows.items()} == {ward.id: 24, 'target': 12}
    assert rows[ward.id]['save']['ability'] == 'dex'
    assert_center(result, {'x': 8, 'y': 6})
    assert_public(result)
    await refresh(db_session, session, caster, ward, combat)
    assert (caster.hp_current, ward.hp_current) == (100, 76)
    assert {row['id']: row['hp_current'] for row in session.game_state['enemies']} == {
        'target': 88, 'outside': 100}
    assert caster.spell_slots == {'3rd': 2, '4th': 1}
    assert [call.args for call in rolls.call_args_list].count((1, 6)) == 8
    assert [call.args for call in rolls.call_args_list].count((1, 20)) == 2
    count = rolls.call_count
    original = deepcopy((session.game_state, session.combat_revision,
        combat.turn_states, caster.spell_slots, ward.hp_current))
    replay = await client.post(url+route, headers=headers, json=command)
    assert replay.status_code == 200 and replay.json() == result, replay.text
    for path in (url, f'/game/sessions/{session.id}'):
        public = await client.get(path, headers=headers)
        assert public.status_code == 200, public.text
        assert_public(public.json())
    await refresh(db_session, session, caster, ward, combat)
    assert original == (session.game_state, session.combat_revision,
        combat.turn_states, caster.spell_slots, ward.hp_current)
    assert rolls.call_count == count


async def test_unseen_wall_point_bursts_on_near_side_and_includes_caster(client,
        db_session, fireball_battle, combat_server_dice, monkeypatch, spread_policy):
    session, caster, combat, headers, body, ward = fireball_battle
    combat.grid_data = {**combat.grid_data, '5_6': 'wall'}
    combat.entity_positions = {caster.id: {'x': 2, 'y': 6},
        ward.id: {'x': 2, 'y': 1}, 'target': {'x': 4, 'y': 8},
        'outside': {'x': 10, 'y': 6}}
    await db_session.commit()
    combat_server_dice(d20=[1], damage=[3])
    rolls = dice_spy(monkeypatch)
    url = f'/game/combat/{session.id}'
    prepared = await client.post(url+'/spell-roll', headers=headers, json=body)
    assert prepared.status_code == 200, prepared.text
    await refresh(db_session, caster)
    assert caster.spell_slots == {'3rd': 3, '4th': 1}
    command = {'pending_spell_id': prepared.json()['pending_spell_id']}
    final = await client.post(url+'/spell-confirm', headers=headers, json=command)
    assert final.status_code == 200, final.text
    result = final.json()
    assert_center(result, {'x': 4, 'y': 6})
    assert {row['target_id']: row['damage'] for row in result['target_results']} == {
        caster.id: 24, 'target': 24}
    assert_public(result)
    await refresh(db_session, session, caster, ward, combat)
    assert (caster.hp_current, ward.hp_current) == (76, 100)
    assert {row['id']: row['hp_current'] for row in session.game_state['enemies']} == {
        'target': 76, 'outside': 100}
    assert caster.spell_slots == {'3rd': 2, '4th': 1}
    assert [call.args for call in rolls.call_args_list].count((1, 6)) == 8
    assert [call.args for call in rolls.call_args_list].count((1, 20)) == 2
    count = rolls.call_count
    replay = await client.post(url+'/spell-confirm', headers=headers, json=command)
    assert replay.status_code == 200 and replay.json() == result, replay.text
    assert rolls.call_count == count


async def test_pure_ignition_no_damage_roll_no_words_and_hidden_object_stays_private(
        client, db_session, fireball_battle, monkeypatch, spread_policy):
    session, caster, combat, headers, body, bard = fireball_battle
    bard.char_class, bard.subclass, bard.level = 'Bard', 'Lore', 5
    bard.derived = {**calc_derived('Bard', 5, bard.ability_scores, 'Lore'), 'hp_max': 100}
    bard.class_resources = {'bardic_inspiration_remaining': 2}
    combat.entity_positions = {caster.id: {'x': 2, 'y': 6},
        bard.id: {'x': 3, 'y': 6}, 'target': {'x': 15, 'y': 6},
        'outside': {'x': 16, 'y': 6}}
    session.game_state = {**session.game_state, 'location_graph': {'current_location_id': 'c149-room'}}
    world = read_gameplay_state(session)
    definitions = {
        'c149-magic-wood': (True, False, True, 'party', (8, 6)),
        'c149-hidden-wood': (True, False, None, 'dm', (9, 6)),
        'c149-carried': (True, True, False, 'party', (8, 7)),
        'c149-stone': (False, False, False, 'party', (8, 8))}
    for key, (flammable, carried, magical, scope, _) in definitions.items():
        world.world.entities[key] = WorldEntity.model_validate({
            'id': key, 'kind': 'object', 'name': key, 'location_id': 'c149-room',
            'visibility': {'scope': scope}, 'object_combat': {
                'material': 'wood' if flammable else 'stone', 'ac': 15,
                'hp_max': 30, 'hp_current': 30, 'flammable': flammable,
                'worn_or_carried': carried, 'magical': magical,
                'fire_response': 'immune', 'damage_threshold': 100}})
    write_gameplay_state(session, world)
    combat.grid_data = {**combat.grid_data, '_object_bindings': {
        'version': 1, 'location_id': 'c149-room', 'plane': plane_of(None, session),
        'object_ids': list(definitions), 'positions': {
            key: {'x': row[4][0], 'y': row[4][1]} for key, row in definitions.items()},
        'geometry_revisions': {key: 0 for key in definitions}}}
    await db_session.commit()
    rolls = dice_spy(monkeypatch)
    url = f'/game/combat/{session.id}'
    first = await client.post(url+'/spell', headers=headers, json=body)
    assert first.status_code == 200, first.text
    result = first.json()
    assert result['target_results'] == [] and result['damage'] == 0
    assert not result.get('pending_defense') and not result.get('pending_save')
    assert [row['id'] for row in result['object_results']] == ['c149-magic-wood']
    assert result['object_results'][0]['effect'] == 'ignition'
    assert 'damage' not in result['object_results'][0]
    assert_center(result, {'x': 8, 'y': 6})
    assert_public(result)
    assert 'c149-hidden-wood' not in first.text and rolls.call_count == 0
    await refresh(db_session, session, caster, bard, combat)
    entities = read_gameplay_state(session).world.entities
    assert {key: entities[key].object_combat.hp_current for key in definitions} == {
        key: 30 for key in definitions}
    assert {key: entities[key].object_combat.burning for key in definitions} == {
        'c149-magic-wood': True, 'c149-hidden-wood': True, 'c149-carried': False, 'c149-stone': False}
    assert len(entities['c149-magic-wood'].object_combat.applications) == 1
    assert len(entities['c149-hidden-wood'].object_combat.applications) == 1
    assert bard.class_resources['bardic_inspiration_remaining'] == 2
    assert not combat.turn_states.get(bard.id, {}).get('reaction_used')
    assert caster.spell_slots == {'3rd': 2, '4th': 1}
    replay = await client.post(url+'/spell', headers=headers, json=body)
    assert replay.status_code == 200 and replay.json() == result, replay.text
    for path in (url, f'/game/sessions/{session.id}'):
        public = await client.get(path, headers=headers)
        assert public.status_code == 200 and 'c149-hidden-wood' not in public.text, public.text
        assert_public(public.json())
    assert rolls.call_count == 0
    # Optional immutable artifact recording for the independent UI renderer.
    # This preserves the actual ASGI public envelope; it does not replace it.
    evidence_dir = os.environ.get('C149_PRIVACY_EVIDENCE_DIR')
    if evidence_dir:
        evidence = Path(evidence_dir) / f'pure-ignition-{spread_policy}-response.json'
        with evidence.open('x', encoding='utf-8', newline='\n') as stream:
            json.dump(result, stream, ensure_ascii=False, indent=2)
            stream.write('\n')


async def test_legacy_paid_save_frame_does_not_expand_into_new_area(client, db_session,
        fireball_battle, combat_server_dice, monkeypatch):
    session, caster, combat, headers, body, ward = fireball_battle
    ward.char_class, ward.subclass, ward.level = 'Fighter', None, 13
    ward.derived = {**calc_derived('Fighter', 13, ward.ability_scores), 'hp_max': 100}
    ward.proficient_saves = ['str', 'con']
    ward.class_resources = {'indomitable_remaining': 2}
    combat.entity_positions = {caster.id: {'x': 2, 'y': 6},
        ward.id: {'x': 8, 'y': 6}, 'target': {'x': 15, 'y': 6},
        'outside': {'x': 16, 'y': 6}}
    body['target_ids'] = [ward.id]
    await db_session.commit()
    combat_server_dice(d20=[1], damage=[3])
    rolls = dice_spy(monkeypatch)
    url = f'/game/combat/{session.id}'
    prepared = await client.post(url+'/spell-roll', headers=headers, json=body)
    assert prepared.status_code == 200, prepared.text
    command = {'pending_spell_id': prepared.json()['pending_spell_id']}
    waiting = await client.post(url+'/spell-confirm', headers=headers, json=command)
    assert waiting.status_code == 200 and waiting.json().get('pending_save'), waiting.text
    await refresh(db_session, caster, combat)
    assert caster.spell_slots == {'3rd': 2, '4th': 1}
    states = deepcopy(combat.turn_states)
    pending = states[caster.id]['pending_spell']
    # Explicit historical fixture: the existing paid save-resolution predates
    # the new area marker. This is not a client migration/downgrade API.
    for key in ('area_spell_policy', 'area_plan', 'area_cast_snapshot'):
        pending.pop(key, None)
    assert pending['slot_already_consumed'] and pending.get('save_resolution')
    assert not any(key in pending for key in ('area_plan', 'area_sequence', 'area_cast_snapshot'))
    combat.turn_states = states
    # Already-paid saved facts must not acquire a new target or new live DC.
    combat.entity_positions = {**combat.entity_positions, 'target': {'x': 9, 'y': 6}}
    caster.derived = {**caster.derived, 'spell_save_dc': 99}
    caster.equipment = {}
    await db_session.commit()
    public = await client.get(url, headers=headers)
    assert public.status_code == 200, public.text
    assert_public(public.json())
    prompt = public.json()['turn_states'][ward.id]['pending_indomitable']
    answer = {'character_id': ward.id, 'combat_id': combat.id, 'reaction_type': 'decline',
        'pending_reaction_id': prompt['pending_reaction_id']}
    final = await client.post(url+'/reaction', headers=headers, json=answer)
    assert final.status_code == 200 and not final.json().get('pending_save'), final.text
    assert_public(final.json())
    await refresh(db_session, caster, ward, combat, session)
    assert ward.hp_current == 76 and caster.hp_current == 100
    assert all(row['hp_current'] == 100 for row in session.game_state['enemies'])
    assert caster.spell_slots == {'3rd': 2, '4th': 1}
    assert ward.class_resources['indomitable_remaining'] == 2
    assert [call.args for call in rolls.call_args_list].count((1, 6)) == 8
    assert [call.args for call in rolls.call_args_list].count((1, 20)) == 1
    count = rolls.call_count
    replay = await client.post(url+'/reaction', headers=headers, json=answer)
    assert replay.status_code == 200 and replay.json() == final.json(), replay.text
    assert rolls.call_count == count


async def test_enemy_paid_ready_fixed_point_uses_saved_cast_and_finishes_parent_move(
        client, db_session, fireball_battle, combat_turn_intent,
        combat_server_dice, monkeypatch, spread_policy):
    from services.combat_area_cast_service import capture_area_cast
    from services.combat_ready_action_service import build_ready_spell_payload
    from services.combat_ready_spell_concentration_service import build_ready_spell_concentration_name
    from services.spell_service import spell_service

    session, victim, combat, headers, _, mover = fireball_battle
    original_derived = {'hp_max': 100, 'ac': 10, 'spell_save_dc': 15}
    held_caster = enemy('target', name='C149 held Fireball', level=5,
        known_spells=[NAME], spell_slots={'3rd': 1}, derived=original_derived,
        equipment={'gear': ['Component Pouch']},
        concentration=build_ready_spell_concentration_name(NAME))
    # Trusted existing paid enemy Ready, not autonomous enemy declaration.
    # The remaining slot is the already-paid balance; release must not pay again.
    ready = build_ready_spell_payload(actor_id='target', actor_name=held_caster['name'],
        target_id=mover.id, target_name=mover.name, spell_name=NAME, spell_level=3,
        trigger_match='any_movement', slot_already_consumed=True,
        slot_key='3rd', slots_remaining=1)
    ready.update(area_spell_policy=1, aoe_center='8_6',
        area_cast_snapshot=capture_area_cast(held_caster, spell_service.get(NAME),
            3, original_derived))
    original_snapshot = deepcopy(ready['area_cast_snapshot'])
    # The live actor/catalog no longer matches the already-paid spell facts.
    # This is a trusted fixture mutation, not a supported respec/downgrade API.
    held_caster.update(derived={**original_derived, 'spell_save_dc': 99},
        known_spells=[], equipment={})
    session.game_state = {**session.game_state,
        'enemies': [held_caster, enemy('outside')]}
    combat.current_turn_index = 1
    combat.turn_states = {'target': {'action_used': True, 'ready_action': ready}}
    combat.entity_positions = {'target': {'x': 2, 'y': 6},
        victim.id: {'x': 8, 'y': 6}, mover.id: {'x': 3, 'y': 9},
        'outside': {'x': 12, 'y': 7}}
    await db_session.commit()
    original_get = spell_service.get

    def changed_catalog(name):
        value = original_get(name)
        if value and value.get('name_en') == 'Fireball':
            return {**value, 'damage_dice': '99d6', 'damage_type': 'cold',
                'save': 'con', 'range': 1}
        return value

    monkeypatch.setattr(spell_service, 'get', changed_catalog)
    combat_server_dice(d20=[14], damage=[3])
    rolls = dice_spy(monkeypatch)
    url = f'/game/combat/{session.id}'
    before = await client.get(url, headers=headers)
    assert before.status_code == 200, before.text
    assert_public(before.json())
    movement = {'entity_id': mover.id, 'to_x': 3, 'to_y': 10,
        **await combat_turn_intent(session.id)}
    released = await client.post(url+'/move', headers=headers, json=movement)
    assert released.status_code == 200 and not released.json().get('pending_movement'), released.text
    outcome, = released.json()['ready_action_results']
    assert outcome['spell_name'] == NAME
    assert {row['target_id']: row['damage'] for row in outcome['target_results']} == {victim.id: 24}
    saved_target, = outcome['target_results']
    assert saved_target['save']['ability'] == 'dex' and saved_target['save']['dc'] == 15
    assert saved_target['damage_type'] == 'fire'
    assert_center(outcome, {'x': 8, 'y': 6})
    assert_public(released.json())
    await refresh(db_session, session, victim, mover, combat)
    assert victim.hp_current == 76 and mover.hp_current == 100
    assert combat.entity_positions[mover.id] == {'x': 3, 'y': 10}
    assert not combat.turn_states[mover.id].get('reaction_used')
    enemies = {row['id']: row for row in session.game_state['enemies']}
    assert enemies['target']['spell_slots'] == {'3rd': 1}
    assert enemies['target'].get('concentration') is None
    assert enemies['target']['hp_current'] == enemies['outside']['hp_current'] == 100
    assert enemies['target']['equipment'] == {} and enemies['target']['known_spells'] == []
    assert combat.turn_states['target']['reaction_used']
    assert not combat.turn_states['target'].get('ready_action')
    assert all(not state.get('pending_movement') and not state.get('pending_ready_spell_hit')
        for state in combat.turn_states.values())
    assert original_snapshot['spell']['damage_dice'] == '8d6'
    assert [call.args for call in rolls.call_args_list].count((1, 6)) == 8
    assert [call.args for call in rolls.call_args_list].count((1, 20)) == 1
    count = rolls.call_count
    original = deepcopy((session.game_state, session.combat_revision, combat.turn_states,
        combat.entity_positions, victim.hp_current, victim.spell_slots, mover.hp_current))
    replay = await client.post(url+'/move', headers=headers, json=movement)
    assert replay.status_code == 200 and replay.json() == released.json(), replay.text
    assert_public(replay.json())
    for path in (url, f'/game/sessions/{session.id}'):
        public = await client.get(path, headers=headers)
        assert public.status_code == 200, public.text
        assert_public(public.json())
    await refresh(db_session, session, victim, mover, combat)
    assert original == (session.game_state, session.combat_revision, combat.turn_states,
        combat.entity_positions, victim.hp_current, victim.spell_slots, mover.hp_current)
    assert rolls.call_count == count
