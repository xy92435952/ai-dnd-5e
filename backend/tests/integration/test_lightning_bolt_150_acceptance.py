"""Independent Lightning Bolt native HTTP contracts, isolated from Fireball149.

Only fixture entities, RNG and narration are controlled. Geometry, execution,
materials, saves, public projection and receipts use actual application paths.
"""
from copy import deepcopy
import os
from pathlib import Path
from uuid import uuid4

import pytest

from services.dnd_rules import calc_derived
from services.combat_death_save_service import turn_token
from services.spell_service import SPELL_REGISTRY
from tests.integration.test_authoritative_combat_spells import spell_battle  # noqa: F401
from tests.integration.test_spell_hit_shield import shield_battle  # noqa: F401
from tests.integration.test_burning_hands_147_acceptance import (
    burning_battle, dice_spy, enemy, refresh,  # noqa: F401
)

pytestmark = pytest.mark.integration
NAME = next(key for key, value in SPELL_REGISTRY.items() if value.get('name_en') == 'Lightning Bolt')
PRIVATE = {'area_plan', 'area_cast_snapshot', 'area_spell_policy', 'area_sequence',
    'area_damage', 'area_cast_state', 'area_save_choices', 'save_cover', 'area_save_cover',
    '_object_bindings', 'object_combat', 'area_shared_origin', 'public_visible',
    'ai_spell_continuation', 'pending_ready_spell_hit', 'snapshot_fingerprint'}


def assert_public(value):
    if isinstance(value, dict):
        assert not PRIVATE.intersection(value), PRIVATE.intersection(value)
        assert not (isinstance(value.get('continuation'), dict)
            and value['continuation'].get('kind') == 'spell_save')
        for child in value.values():
            assert_public(child)
    elif isinstance(value, list):
        for child in value:
            assert_public(child)


@pytest.fixture
async def lightning_battle(db_session, burning_battle):
    session, caster, combat, headers, body, ward = burning_battle
    caster.known_spells = caster.prepared_spells = [NAME]
    caster.spell_slots = {'3rd': 3, '4th': 1}
    caster.equipment = {'gear': ['Fur', 'Glass Rod']}
    session.game_state = {**session.game_state, 'enemies': [enemy('target'), enemy('outside')]}
    combat.turn_order = [
        {'character_id': caster.id, 'initiative': 20, 'is_enemy': False},
        {'character_id': ward.id, 'initiative': 19, 'is_enemy': False},
        {'character_id': 'target', 'initiative': 10, 'is_enemy': True},
        {'character_id': 'outside', 'initiative': 9, 'is_enemy': True}]
    combat.entity_positions = {caster.id: {'x': 3, 'y': 5}, ward.id: {'x': 5, 'y': 5},
        'target': {'x': 7, 'y': 5}, 'outside': {'x': 7, 'y': 6}}
    body.update(spell_name=NAME, spell_level=3, target_ids=[],
        aoe_center='4_5', area_include_origin=False)
    await db_session.commit()
    return session, caster, combat, headers, body, ward


async def test_native_line_acquires_friendly_targets_and_original_cover(client, db_session,
        lightning_battle, combat_server_dice, monkeypatch):
    session, caster, combat, headers, body, ward = lightning_battle
    session.game_state = {**session.game_state,
        'enemies': [enemy(key) for key in ('target', 'outside', 'behind', 'wall_shadow')]}
    combat.turn_order = combat.turn_order + [
        {'character_id': key, 'initiative': 8-index, 'is_enemy': True}
        for index, key in enumerate(('behind', 'wall_shadow'))]
    combat.entity_positions = {**combat.entity_positions,
        'behind': {'x': 2, 'y': 5}, 'wall_shadow': {'x': 11, 'y': 5}}
    combat.grid_data = {**combat.grid_data, '4_5': 'half_cover',
        '6_5': 'three_quarters_cover', '10_5': 'wall'}
    # A client's selected creature cannot replace the authoritative line.
    body['target_ids'] = ['outside']
    await db_session.commit()
    combat_server_dice(d20=[12], damage=[3])
    rolls = dice_spy(monkeypatch)
    url = f'/game/combat/{session.id}'
    response = await client.post(url+'/spell', headers=headers, json=body)
    assert response.status_code == 200, response.text
    result = response.json()
    assert_public(result)
    rows = {row['target_id']: row for row in result['target_results']}
    assert {key: row['damage'] for key, row in rows.items()} == {ward.id: 24, 'target': 12}
    assert rows[ward.id]['save']['cover_bonus'] == 2
    assert rows['target']['save']['cover_bonus'] == 5
    assert rows[ward.id]['save']['ability'] == 'dex'
    assert rows[ward.id]['save']['dc'] == rows['target']['save']['dc'] == 15
    await refresh(db_session, session, caster, ward, combat)
    assert caster.hp_current == 100 and ward.hp_current == 76
    assert {row['id']: row['hp_current'] for row in session.game_state['enemies']} == {
        'target': 88, 'outside': 100, 'behind': 100, 'wall_shadow': 100}
    assert caster.spell_slots == {'3rd': 2, '4th': 1}
    assert caster.equipment == {'gear': ['Fur', 'Glass Rod']}
    calls = [call.args for call in rolls.call_args_list]
    assert calls.count((1, 6)) == 8 and calls.count((1, 20)) == 2
    saved = deepcopy((session.game_state, combat.turn_states, session.combat_revision,
        caster.spell_slots, ward.hp_current))
    replay = await client.post(url+'/spell', headers=headers, json=body)
    assert replay.status_code == 200 and replay.json() == result, replay.text
    for path in (url, f'/game/sessions/{session.id}'):
        public = await client.get(path, headers=headers)
        assert public.status_code == 200, public.text
        assert_public(public.json())
    await refresh(db_session, session, caster, ward, combat)
    assert saved == (session.game_state, combat.turn_states, session.combat_revision,
        caster.spell_slots, ward.hp_current)
    assert rolls.call_count == len(calls)


async def test_player_ready_line_tracks_moved_origin_without_repaying_materials(
        client, db_session, lightning_battle, combat_turn_intent,
        combat_server_dice, monkeypatch):
    session, caster, combat, headers, _, mover = lightning_battle
    combat.entity_positions = {caster.id: {'x': 3, 'y': 3},
        mover.id: {'x': 4, 'y': 7}, 'target': {'x': 7, 'y': 5},
        'outside': {'x': 7, 'y': 3}}
    await db_session.commit()
    combat_server_dice(d20=[14], damage=[3])
    rolls = dice_spy(monkeypatch)
    url = f'/game/combat/{session.id}'
    declaration = {'entity_id': caster.id, 'combat_id': combat.id, 'action_type': 'spell',
        'target_id': mover.id, 'trigger': 'target_moves', 'trigger_match': 'any_movement',
        'spell_name': NAME, 'spell_level': 3, 'aoe_direction': '1_0',
        'area_include_origin': False, 'expected_turn_token': turn_token(combat),
        'request_id': str(uuid4())}
    declared = await client.post(url+'/ready-action', headers=headers, json=declaration)
    assert declared.status_code == 200, declared.text
    assert_public(declared.json())
    await refresh(db_session, caster, combat)
    original = deepcopy(combat.turn_states[caster.id]['ready_action'])
    assert original['aoe_direction'] == '1_0' and original['area_include_origin'] is False
    assert 'area_plan' not in original and caster.spell_slots == {'3rd': 2, '4th': 1}
    moved = await client.post(url+'/move', headers=headers, json={
        'entity_id': caster.id, 'to_x': 3, 'to_y': 5,
        **await combat_turn_intent(session.id)})
    assert moved.status_code == 200 and not moved.json().get('pending_movement'), moved.text
    await refresh(db_session, caster, combat)
    assert combat.entity_positions[caster.id] == {'x': 3, 'y': 5}
    assert combat.turn_states[caster.id]['ready_action']['area_cast_snapshot'] == original['area_cast_snapshot']
    # Trusted mutation tests paid facts, not an in-game respec/equipment UI.
    caster.derived = {**caster.derived, 'spell_save_dc': 99}
    caster.equipment = {}
    await db_session.commit()
    ended = await client.post(url+'/end-turn', headers=headers,
        json=await combat_turn_intent(session.id))
    assert ended.status_code == 200, ended.text
    movement = {'entity_id': mover.id, 'to_x': 4, 'to_y': 8,
        **await combat_turn_intent(session.id)}
    waiting = await client.post(url+'/move', headers=headers, json=movement)
    assert waiting.status_code == 200 and waiting.json().get('pending_movement'), waiting.text
    snapshot = await client.get(url, headers=headers)
    assert snapshot.status_code == 200, snapshot.text
    assert_public(snapshot.json())
    prompt = snapshot.json()['turn_states'][caster.id]['pending_ready_trigger']
    answer = {'character_id': caster.id, 'combat_id': combat.id, 'reaction_type': 'ready_spell',
        'target_id': mover.id, 'pending_reaction_id': prompt['pending_reaction_id']}
    released = await client.post(url+'/reaction', headers=headers, json=answer)
    assert released.status_code == 200 and not released.json().get('pending_movement'), released.text
    parent = await client.post(url+'/move', headers=headers, json=movement)
    assert parent.status_code == 200 and not parent.json().get('pending_movement'), parent.text
    outcome, = parent.json()['ready_action_results']
    assert {row['target_id']: row['damage'] for row in outcome['target_results']} == {'target': 24}
    assert outcome['target_results'][0]['save']['dc'] == 15
    assert outcome['target_results'][0]['damage_type'] == 'lightning'
    assert_public(parent.json())
    await refresh(db_session, session, caster, mover, combat)
    assert {row['id']: row['hp_current'] for row in session.game_state['enemies']} == {
        'target': 76, 'outside': 100}
    assert caster.hp_current == mover.hp_current == 100
    assert caster.spell_slots == {'3rd': 2, '4th': 1} and caster.concentration is None
    assert combat.turn_states[caster.id]['reaction_used']
    assert not combat.turn_states[caster.id].get('ready_action')
    assert not combat.turn_states[mover.id].get('pending_movement')
    calls = [call.args for call in rolls.call_args_list]
    assert calls.count((1, 20)) == 1 and calls.count((1, 6)) == 8
    for route, request, expected in (('/reaction', answer, released.json()),
            ('/move', movement, parent.json()), ('/ready-action', declaration, declared.json())):
        replay = await client.post(url+route, headers=headers, json=request)
        assert replay.status_code == 200 and replay.json() == expected, replay.text
        assert_public(replay.json())
    assert rolls.call_count == len(calls)


async def test_native_pure_ignition_has_no_damage_roll_or_shared_cw(client, db_session,
        lightning_battle, monkeypatch):
    from schemas.gameplay import WorldEntity
    from services.gameplay_domain import read_gameplay_state, write_gameplay_state
    from services.weapon_bond_service import plane_of

    session, caster, combat, headers, body, bard = lightning_battle
    bard.char_class, bard.subclass, bard.level = 'Bard', 'Lore', 5
    bard.derived = {**calc_derived('Bard', 5, bard.ability_scores, 'Lore'), 'hp_max': 100}
    bard.class_resources = {'bardic_inspiration_remaining': 2}
    combat.entity_positions = {caster.id: {'x': 3, 'y': 5}, bard.id: {'x': 3, 'y': 4},
        'target': {'x': 12, 'y': 6}, 'outside': {'x': 14, 'y': 6}}
    session.game_state = {**session.game_state, 'location_graph': {'current_location_id': 'c150-room'}}
    world = read_gameplay_state(session)
    definitions = {
        'c150-magic-wood': (True, False, True, 'party', (5, 5)),
        'c150-hidden-wood': (True, False, None, 'dm', (7, 5)),
        'c150-carried': (True, True, False, 'party', (8, 5)),
        'c150-stone': (False, False, False, 'party', (9, 5))}
    for identity, (flammable, carried, magical, scope, _) in definitions.items():
        world.world.entities[identity] = WorldEntity.model_validate({
            'id': identity, 'kind': 'object', 'name': identity, 'location_id': 'c150-room',
            'visibility': {'scope': scope},
            'object_combat': {'material': 'wood' if flammable else 'stone', 'ac': 15,
                'hp_max': 30, 'hp_current': 30, 'flammable': flammable,
                'worn_or_carried': carried, 'magical': magical,
                'fire_response': 'immune', 'damage_threshold': 100}})
    write_gameplay_state(session, world)
    combat.grid_data = {**combat.grid_data, '_object_bindings': {
        'version': 1, 'location_id': 'c150-room', 'plane': plane_of(None, session),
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
    assert [row['id'] for row in result['object_results']] == ['c150-magic-wood']
    assert result['object_results'][0]['effect'] == 'ignition'
    assert 'c150-hidden-wood' not in first.text
    assert_public(result)
    assert rolls.call_count == 0
    await refresh(db_session, session, caster, bard, combat)
    entities = read_gameplay_state(session).world.entities
    assert {key: entities[key].object_combat.hp_current for key in definitions} == {
        key: 30 for key in definitions}
    assert {key: entities[key].object_combat.burning for key in definitions} == {
        'c150-magic-wood': True, 'c150-hidden-wood': True, 'c150-carried': False, 'c150-stone': False}
    assert bard.class_resources['bardic_inspiration_remaining'] == 2
    assert not combat.turn_states.get(bard.id, {}).get('reaction_used')
    assert caster.spell_slots == {'3rd': 2, '4th': 1}
    frozen = deepcopy((session.game_state, session.combat_revision, combat.turn_states))
    replay = await client.post(url+'/spell', headers=headers, json=body)
    assert replay.status_code == 200 and replay.json() == result, replay.text
    snapshots = []
    for path in (url, f'/game/sessions/{session.id}'):
        snapshot = await client.get(path, headers=headers)
        assert snapshot.status_code == 200 and 'c150-hidden-wood' not in snapshot.text, snapshot.text
        assert_public(snapshot.json())
        snapshots.append(snapshot)
    await refresh(db_session, session, combat)
    assert frozen == (session.game_state, session.combat_revision, combat.turn_states)
    assert rolls.call_count == 0
    evidence_dir = os.environ.get('C150_PUBLIC_EVIDENCE_DIR')
    if evidence_dir:
        for suffix, response in [('response', first), ('session-get', snapshots[-1])]:
            with (Path(evidence_dir)/f'c-pure-ignition-{suffix}.json').open('xb') as stream:
                stream.write(response.content)


async def test_legacy_paid_line_keeps_original_target_dc_and_single_payment(client,
        db_session, lightning_battle, combat_server_dice, monkeypatch):
    session, caster, combat, headers, body, ward = lightning_battle
    ward.char_class, ward.subclass, ward.level = 'Fighter', None, 13
    ward.derived = {**calc_derived('Fighter', 13, ward.ability_scores), 'hp_max': 100}
    ward.proficient_saves = ['str', 'con']
    ward.class_resources = {'indomitable_remaining': 2}
    combat.entity_positions = {**combat.entity_positions, 'target': {'x': 7, 'y': 7}}
    body.pop('area_include_origin')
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
    # Trusted historical fixture: paid pre-area record, never a client downgrade.
    for key in ('area_spell_policy', 'area_plan', 'area_cast_snapshot'):
        pending.pop(key, None)
    assert pending['slot_already_consumed'] and pending.get('save_resolution')
    assert 'area_sequence' not in pending
    assert pending['save_resolution']['phase']['signature']['save_dc'] == 15
    combat.turn_states = states
    combat.entity_positions = {**combat.entity_positions, 'target': {'x': 7, 'y': 5}}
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
    assert final.json()['reaction_effect']['save']['dc'] == 15
    await refresh(db_session, session, caster, ward, combat)
    assert ward.hp_current == 76 and caster.hp_current == 100
    assert all(row['hp_current'] == 100 for row in session.game_state['enemies'])
    assert caster.spell_slots == {'3rd': 2, '4th': 1}
    assert ward.class_resources['indomitable_remaining'] == 2
    calls = [call.args for call in rolls.call_args_list]
    assert calls.count((1, 6)) == 8 and calls.count((1, 20)) == 1
    replay = await client.post(url+'/reaction', headers=headers, json=answer)
    assert replay.status_code == 200 and replay.json() == final.json(), replay.text
    assert rolls.call_count == len(calls)


async def test_enemy_paid_ready_line_uses_original_cast_and_keeps_trigger_separate(
        client, db_session, lightning_battle, combat_turn_intent,
        combat_server_dice, monkeypatch):
    from services.combat_area_cast_service import capture_area_cast
    from services.combat_ready_action_service import build_ready_spell_payload
    from services.combat_ready_spell_concentration_service import build_ready_spell_concentration_name
    from services.spell_service import spell_service

    session, victim, combat, headers, _, mover = lightning_battle
    original_derived = {'hp_max': 100, 'ac': 10, 'spell_save_dc': 15}
    held_caster = enemy('target', name='C150 held Lightning Bolt', level=5,
        known_spells=[NAME], spell_slots={'3rd': 1}, derived=original_derived,
        equipment={'gear': ['Fur', 'Amber Rod']},
        concentration=build_ready_spell_concentration_name(NAME))
    # Trusted already-paid enemy source; no autonomous declaration is claimed.
    ready = build_ready_spell_payload(actor_id='target', actor_name=held_caster['name'],
        target_id=mover.id, target_name=mover.name, spell_name=NAME, spell_level=3,
        trigger_match='any_movement', slot_already_consumed=True,
        slot_key='3rd', slots_remaining=1)
    ready.update(area_spell_policy=1, aoe_direction='1_0', area_include_origin=False,
        area_cast_snapshot=capture_area_cast(held_caster, spell_service.get(NAME),
            3, original_derived))
    original_snapshot = deepcopy(ready['area_cast_snapshot'])
    # Fixture-only trusted changes must not replace the paid spell/DC/materials.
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
        if value and value.get('name_en') == 'Lightning Bolt':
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
    target, = outcome['target_results']
    assert target['save']['ability'] == 'dex' and target['save']['dc'] == 15
    assert target['damage_type'] == 'lightning'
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
    calls = [call.args for call in rolls.call_args_list]
    assert calls.count((1, 6)) == 8 and calls.count((1, 20)) == 1
    original = deepcopy((session.game_state, session.combat_revision, combat.turn_states,
        combat.entity_positions, victim.hp_current, victim.spell_slots, mover.hp_current))
    replay = await client.post(url+'/move', headers=headers, json=movement)
    assert replay.status_code == 200 and replay.json() == released.json(), replay.text
    for path in (url, f'/game/sessions/{session.id}'):
        public = await client.get(path, headers=headers)
        assert public.status_code == 200, public.text
        assert_public(public.json())
    await refresh(db_session, session, victim, mover, combat)
    assert original == (session.game_state, session.combat_revision, combat.turn_states,
        combat.entity_positions, victim.hp_current, victim.spell_slots, mover.hp_current)
    assert rolls.call_count == len(calls)
