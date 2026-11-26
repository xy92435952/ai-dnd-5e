from copy import deepcopy

import pytest

from models import Character, CombatState, Session
from services.feather_fall_service import FeatherFallError
from services.feather_fall_motion_service import KEY, advance_feather_fall_motion, handoff_feather_fall_motion
from services.gameplay_domain import read_gameplay_state
from tests.unit.test_feather_fall_motion_166 import tick


def battle():
    session = Session(id='session169', current_scene='tower', combat_active=True,
        game_state={'location_graph': {'current_location_id': 'tower'}})
    caster = Character(id='caster', session_id=session.id, name='Caster', char_class='Bard', level=3,
        hp_current=30, known_spells=['Feather Fall'], prepared_spells=[], conditions=[],
        class_resources={}, spell_slots={'1st': 2}, equipment={'gear': ['Small Feather']})
    target = Character(id='falling', session_id=session.id, name='Falling', hp_current=30,
        conditions=['invisible'], class_resources={})
    combat = CombatState(id='battle169', session_id=session.id, round_number=1, current_turn_index=0,
        turn_order=[{'character_id': caster.id}, {'character_id': target.id}], turn_states={},
        entity_positions={'caster': {'x': 1, 'y': 1, 'z': 20}, 'falling': {'x': 2, 'y': 1, 'z': 20}},
        grid_data={'2_1': {'terrain': 'hazard', 'label': 'authored drop'}, 'width': 20})
    event = {'id': 'drop169', 'combat_id': combat.id, 'turn_token': '1:0:caster',
        'target_id': target.id, 'position': deepcopy(combat.entity_positions[target.id]),
        'landing_z_ft': 0, 'label': 'Authored drop'}
    return session, combat, caster, target, event


def prepared(session, combat, event, target):
    from services.combat_feather_fall_service import prepare_combat_feather_fall
    return prepare_combat_feather_fall(session, combat, event, [target])


def cast(session, combat, caster, target, snapshot):
    from services.combat_feather_fall_service import resolve_combat_feather_fall
    return resolve_combat_feather_fall(session, combat, caster, snapshot, [target.id if not isinstance(target, dict) else target['id']],
        cast_id='drop169', target_entities=[target])


async def test_battle_cast_uses_shared_cost_no_initial_descent_then_real_tick_lands_and_replay_is_exact():
    from services.combat_feather_fall_service import combat_feather_fall_option
    session, combat, caster, target, event = battle()
    snapshot = prepared(session, combat, event, target)
    before = deepcopy((session.game_state, combat.turn_states, combat.entity_positions))
    option = combat_feather_fall_option(session, combat, caster, snapshot, target_entities=[target])
    assert option['type'] == 'feather_fall' and option['slot_level'] == '1st'
    assert option['target_ids'] == [target.id]
    assert not {'damage_before', 'damage_after', 'damage_prevented'}.intersection(option)
    assert (session.game_state, combat.turn_states, combat.entity_positions) == before
    result = cast(session, combat, caster, target, snapshot)
    assert caster.spell_slots == {'1st': 1} and combat.turn_states[caster.id]['reaction_used'] is True
    assert target.hp_current == 30 and combat.entity_positions[target.id]['z'] == 20
    row = session.game_state[KEY]['casts']['drop169']['targets'][0]
    assert row['cast_tick'] == row['last_tick'] == 0 and row['deadline_tick'] == 10
    assert result['feather_fall_descents'][0]['protected'] is True
    assert cast(session, combat, caster, target, snapshot) == result
    await tick(session)
    advance_feather_fall_motion(session, combat=combat)
    assert combat.entity_positions[target.id]['z'] == 0
    assert session.game_state[KEY]['casts']['drop169']['targets'][0]['landed'] is True
    final = deepcopy((session.game_state, combat.turn_states, combat.entity_positions, caster.spell_slots))
    assert cast(session, combat, caster, target, snapshot) == result
    assert (session.game_state, combat.turn_states, combat.entity_positions, caster.spell_slots) == final


def test_enemy_dict_unseen_target_at_sixty_feet_is_legal_without_can_see_requirement():
    session, combat, caster, target, event = battle()
    target = {'id': target.id, 'name': 'Enemy falling', 'conditions': ['invisible'], 'class_resources': {}}
    combat.entity_positions[target['id']] = {'x': 13, 'y': 1, 'z': 20}
    event['position'] = deepcopy(combat.entity_positions[target['id']])
    snapshot = prepared(session, combat, event, target)
    result = cast(session, combat, caster, target, snapshot)
    assert result['target_ids'] == [target['id']] and caster.spell_slots == {'1st': 1}


@pytest.mark.parametrize('fault', ['position', 'turn', 'target', 'range', 'wall', 'landing', 'height'])
def test_invalid_original_event_or_current_geometry_rejects_before_cost(fault):
    session, combat, caster, target, event = battle()
    snapshot = prepared(session, combat, event, target)
    if fault == 'position': combat.entity_positions[target.id]['x'] = 3
    elif fault == 'turn': combat.current_turn_index = 1
    elif fault == 'target': snapshot['event']['target_id'] = 'different'
    elif fault == 'range': combat.entity_positions[caster.id]['z'] = 81
    elif fault == 'wall': combat.grid_data['2_1'] = 'wall'
    elif fault == 'landing': snapshot['event']['landing_z_ft'] = 20
    elif fault == 'height': combat.entity_positions[target.id].pop('z')
    before = deepcopy((session.game_state, combat.turn_states, combat.entity_positions, caster.spell_slots))
    with pytest.raises(FeatherFallError): cast(session, combat, caster, target, snapshot)
    assert (session.game_state, combat.turn_states, combat.entity_positions, caster.spell_slots) == before


@pytest.mark.parametrize('fault', ['material', 'silence', 'reaction', 'slot'])
def test_shared_admission_is_rechecked_before_payment(fault):
    from services.combat_feather_fall_service import combat_feather_fall_option
    session, combat, caster, target, event = battle()
    snapshot = prepared(session, combat, event, target)
    if fault == 'material': caster.equipment = {}
    elif fault == 'silence': caster.conditions = ['silenced']
    elif fault == 'reaction': combat.turn_states = {caster.id: {'reaction_used': True}}
    elif fault == 'slot': caster.spell_slots = {'1st': 0}
    before = deepcopy((session.game_state, combat.turn_states, caster.spell_slots, caster.equipment))
    assert combat_feather_fall_option(session, combat, caster, snapshot, target_entities=[target]) is None
    with pytest.raises(FeatherFallError): cast(session, combat, caster, target, snapshot)
    assert (session.game_state, combat.turn_states, caster.spell_slots, caster.equipment) == before


async def test_new_battle_cast_appends_existing_binding_without_restarting_old_world_descent():
    from tests.unit.test_feather_fall_combat_motion_167 import active, enter
    session, _, old_target = active()
    combat = enter(session)
    await tick(session)
    advance_feather_fall_motion(session, combat=combat)
    _, _, caster, target, event = battle()
    caster.session_id = target.session_id = session.id
    target.id = 'new-falling'
    combat.entity_positions[target.id] = {'x': 3, 'y': 1, 'z': 130}
    event.update(combat_id=combat.id, turn_token='1:0:caster', target_id=target.id,
        position=deepcopy(combat.entity_positions[target.id]), landing_z_ft=110)
    original = deepcopy(session.game_state[KEY]['casts']['cast167'])
    snapshot = prepared(session, combat, event, target)
    cast(session, combat, caster, target, snapshot)
    assert session.game_state[KEY]['casts']['cast167'] == original
    assert session.game_state[KEY]['combat_binding']['cast_ids'] == ['cast167', 'drop169']
    assert session.game_state[KEY]['casts']['drop169']['targets'][0]['deadline_tick'] == 11
    await tick(session)
    advance_feather_fall_motion(session, combat=combat)
    assert combat.entity_positions[old_target.id]['z'] == 10
    assert combat.entity_positions[target.id]['z'] == 110


async def test_new_binding_handoff_restores_actual_landing_and_preserves_combat_grid():
    session, combat, caster, target, event = battle()
    snapshot = prepared(session, combat, event, target)
    cast(session, combat, caster, target, snapshot)
    original_grid = deepcopy(combat.grid_data)
    await tick(session)
    advance_feather_fall_motion(session, combat=combat)
    handoff_feather_fall_motion(session, combat)
    session.combat_active = False
    assert read_gameplay_state(session).world.physical_scene.positions[target.id].z == 0
    assert combat.grid_data == original_grid
    assert 'combat_binding' not in session.game_state[KEY]


def test_second_event_cannot_restart_same_active_fall_or_change_paid_cast_identity():
    session, combat, caster, target, event = battle()
    snapshot = prepared(session, combat, event, target)
    cast(session, combat, caster, target, snapshot)
    before = deepcopy((session.game_state, combat.turn_states, caster.spell_slots))
    event['id'] = 'another-drop'
    with pytest.raises(FeatherFallError): prepared(session, combat, event, target)
    snapshot['event']['id'] = 'changed'
    with pytest.raises(FeatherFallError): cast(session, combat, caster, target, snapshot)
    assert (session.game_state, combat.turn_states, caster.spell_slots) == before


def test_existing_binding_cannot_accept_an_occupied_new_falling_cell():
    from tests.unit.test_feather_fall_combat_motion_167 import active, enter
    session, _, _ = active()
    combat = enter(session)
    _, _, caster, target, event = battle()
    caster.session_id = target.session_id = session.id
    target.id = 'new-falling'
    combat.entity_positions[target.id] = {'x': 2, 'y': 1, 'z': 130}
    event.update(combat_id=combat.id, turn_token='1:0:caster', target_id=target.id,
        position=deepcopy(combat.entity_positions[target.id]), landing_z_ft=110)
    snapshot = prepared(session, combat, event, target)
    before = deepcopy((session.game_state, combat.turn_states, caster.spell_slots))
    with pytest.raises(FeatherFallError): cast(session, combat, caster, target, snapshot)
    assert (session.game_state, combat.turn_states, caster.spell_slots) == before
