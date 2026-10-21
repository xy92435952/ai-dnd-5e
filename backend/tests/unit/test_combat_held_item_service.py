from copy import deepcopy
from unittest.mock import AsyncMock, Mock

import pytest
from fastapi import HTTPException

from models import Character, CombatState, Session
from services.combat_held_item_service import (
    GROUND_ITEMS, drop_held_item, held_items, occupied_hands, pickup_ground_item,
    prepare_held_items, public_ground_items, spend_object_interaction, change_item_hold,
)
from services.combat_turn_state_service import reset_turn_state
from services.dnd_rules import calc_derived
from services.weapon_bond_service import recall_bound_weapon


def setup():
    hero = Character(id='hero', session_id='session', name='Knight', char_class='Fighter',
        level=3, subclass='Eldritch Knight', conditions=[], condition_durations={}, hp_current=20,
        class_resources={}, equipment={'weapons': [{'name': 'Dagger', 'quantity': 3, 'equipped': True}],
        'gear': [{'name': 'Torch', 'quantity': 2, 'held': True}, {'name': 'Rope', 'equipped': True}]},
        derived=calc_derived('Fighter', 3, dict(str=16, dex=14, con=14, int=14, wis=10, cha=10), 'Eldritch Knight'))
    session = Session(id='session', combat_active=True, game_state={'enemies': [], 'location_graph': {'current_location_id': 'cave'}})
    combat = CombatState(id='battle', session_id='session', entity_positions={'hero': {'x': 1, 'y': 1}},
        grid_data={}, turn_states={'hero': {'action_used': False}}, turn_order=[])
    return hero, session, combat


def dropped():
    hero, session, combat = setup()
    item_id = prepare_held_items(hero)[0]['item']['instance_id']
    result = drop_held_item(session=session, combat=combat, entity=hero, item_id=item_id)
    return hero, session, combat, result


def test_identifying_held_objects_splits_stacks_and_is_idempotent():
    hero, _, _ = setup()
    original = deepcopy(hero.equipment)
    assert len(held_items(hero)) == 2
    assert hero.equipment == original  # Reads never allocate identity or split stacks.
    first = prepare_held_items(hero)
    assert len(first) == 2
    assert [w['quantity'] for w in hero.equipment['weapons']] == [1, 2]
    assert [w.get('quantity', 1) for w in hero.equipment['gear']] == [1, 1, 1]
    assert hero.equipment['gear'][1]['held'] is False
    assert prepare_held_items(hero) == first
    assert original['weapons'][0]['quantity'] == 3


@pytest.mark.parametrize('quantity', [0, -1, True, '2', 1.5])
def test_corrupt_held_counts_are_rejected_without_mutation(quantity):
    hero, _, _ = setup()
    hero.equipment['weapons'][0]['quantity'] = quantity
    old = deepcopy(hero.equipment)
    with pytest.raises(HTTPException, match='数量记录异常'):
        prepare_held_items(hero)
    assert hero.equipment == old


def test_identity_collision_with_an_item_in_the_pack_is_rejected():
    hero, _, _ = setup()
    hero.equipment = {'weapons': [{'name': 'Dagger', 'quantity': 1, 'equipped': True, 'instance_id': 'same'},
        {'name': 'Dagger', 'quantity': 1, 'equipped': False, 'instance_id': 'same'}]}
    before = deepcopy(hero.equipment)
    with pytest.raises(HTTPException, match='编号重复'):
        prepare_held_items(hero)
    assert hero.equipment == before


def test_drop_preserves_one_physical_item_and_excludes_pack_and_armor():
    hero, session, combat, result = dropped()
    assert result['dropped'] and result['position'] == {'x': 1, 'y': 1}
    assert hero.equipment['weapons'] == [{'name': 'Dagger', 'quantity': 2, 'equipped': False, 'held': False}]
    entry = session.game_state[GROUND_ITEMS][0]
    assert entry['item']['instance_id'] == result['item_id']
    assert entry['item']['quantity'] == 1 and entry['item']['equipped'] is False
    assert (entry['combat_id'], entry['location_id'], entry['plane']) == ('battle', 'cave', 'material')
    assert 'item' not in public_ground_items(session, combat)[0]
    before = deepcopy(session.game_state)
    with pytest.raises(HTTPException, match='已不在目标手中'):
        drop_held_item(session=session, combat=combat, entity=hero, item_id=result['item_id'])
    assert session.game_state == before
    combat.id = 'next-battle'
    assert public_ground_items(session, combat) == []


@pytest.mark.parametrize('incapacitated', [False, True])
def test_weapon_bond_protection_does_not_protect_other_objects(incapacitated):
    hero, session, combat = setup()
    weapon, torch = prepare_held_items(hero)
    uid = weapon['item']['instance_id']
    hero.class_resources = {'weapon_bonds': [{'weapon_id': uid, 'name': 'Dagger'}]}
    hero.conditions = ['stunned'] if incapacitated else []
    result = drop_held_item(session=session, combat=combat, entity=hero, item_id=uid)
    assert result['dropped'] is incapacitated
    assert bool(result.get('weapon_bond_protected')) is not incapacitated
    result = drop_held_item(session=session, combat=combat, entity=hero, item_id=torch['item']['instance_id'])
    assert result['dropped']


def test_owner_can_voluntarily_drop_bonded_weapon():
    hero, session, combat = setup()
    uid = prepare_held_items(hero)[0]['item']['instance_id']
    hero.class_resources = {'weapon_bonds': [{'weapon_id': uid, 'name': 'Dagger'}]}
    assert drop_held_item(session=session, combat=combat, entity=hero, item_id=uid, source='voluntary')['dropped']


def test_incapacitated_character_cannot_voluntarily_drop_or_pick_up():
    hero, session, combat = setup()
    uid = prepare_held_items(hero)[0]['item']['instance_id']
    hero.hp_current = 0
    before = deepcopy(hero.equipment)
    with pytest.raises(HTTPException):
        drop_held_item(session=session, combat=combat, entity=hero, item_id=uid, source='voluntary')
    assert hero.equipment == before and GROUND_ITEMS not in session.game_state


def test_duplicate_ground_identity_cannot_be_picked_up_from_either_entry():
    hero, session, combat, result = dropped()
    session.game_state[GROUND_ITEMS].append({**deepcopy(session.game_state[GROUND_ITEMS][0]), 'id': 'other-entry'})
    before = deepcopy((hero.equipment, combat.turn_states))
    with pytest.raises(HTTPException, match='重复的物品编号'):
        pickup_ground_item(session=session, combat=combat, entity=hero, ground_item_id=result['ground_item_id'])
    assert (hero.equipment, combat.turn_states) == before


def test_pickup_moves_the_original_object_and_spends_only_one_free_interaction():
    hero, session, combat, result = dropped()
    picked = pickup_ground_item(session=session, combat=combat, entity=hero, ground_item_id=result['ground_item_id'])
    assert picked['cost'] == 'object_interaction'
    assert picked['turn_state']['object_interaction_used'] and not picked['turn_state']['action_used']
    assert sum(w.get('quantity', 1) for w in hero.equipment['weapons']) == 3
    assert hero.equipment['weapons'][-1]['instance_id'] == result['item_id']
    assert hero.equipment['weapons'][-1]['equipped']
    assert public_ground_items(session, combat) == []
    with pytest.raises(HTTPException, match='已不在地面'):
        pickup_ground_item(session=session, combat=combat, entity=hero, ground_item_id=result['ground_item_id'])
    assert len(hero.equipment['weapons']) == 2


def test_second_pickup_needs_explicit_action_and_resets_on_new_turn():
    hero, session, combat, result = dropped()
    combat.turn_states = {'hero': {'object_interaction_used': True, 'action_used': False, 'additional_actions_remaining': 1}}
    before = deepcopy(hero.equipment)
    with pytest.raises(HTTPException, match='明确选择消耗动作'):
        pickup_ground_item(session=session, combat=combat, entity=hero, ground_item_id=result['ground_item_id'])
    assert hero.equipment == before and session.game_state[GROUND_ITEMS][0]['status'] == 'available'
    result = pickup_ground_item(session=session, combat=combat, entity=hero, ground_item_id=result['ground_item_id'], allow_action=True)
    assert result['cost'] == 'action'
    assert result['turn_state']['additional_actions_remaining'] == 0  # Surge promotes its queued action.
    assert not result['turn_state']['action_used'] and result['turn_state']['object_interaction_used']
    reset_turn_state(combat, 'hero')
    assert not combat.turn_states['hero'].get('object_interaction_used')


@pytest.mark.parametrize('state', [{'action_used': True}, {'attacks_made': 1}])
def test_partial_attack_or_spent_action_cannot_fund_second_interaction(state):
    before = {'object_interaction_used': True, **state}
    with pytest.raises(HTTPException, match='完整动作'):
        spend_object_interaction(before, allow_action=True)
    assert before == {'object_interaction_used': True, **state}


@pytest.mark.parametrize('kind', ['far', 'other_board', 'other_plane', 'other_campaign', 'incapacitated', 'wild_shape', 'no_hands', 'ended', 'wall', 'corner'])
def test_invalid_pickup_never_moves_item_or_spends_action(kind):
    hero, session, combat, result = dropped()
    if kind == 'far': combat.entity_positions = {'hero': {'x': 5, 'y': 5}}
    elif kind == 'other_board': combat.id = 'next'
    elif kind == 'other_plane': hero.class_resources = {'current_plane': 'astral'}
    elif kind == 'other_campaign': hero.session_id = 'foreign'
    elif kind == 'incapacitated': hero.conditions = ['paralyzed']
    elif kind == 'wild_shape': hero.class_resources = {'wild_shape_active': True}
    elif kind == 'no_hands': hero.equipment = {**hero.equipment, 'shield': {'equipped': True}}
    elif kind == 'ended': session.combat_active = False
    elif kind == 'wall': combat.grid_data = {'1_1': 'wall'}
    elif kind == 'corner':
        combat.entity_positions = {'hero': {'x': 2, 'y': 2}}
        combat.grid_data = {'1_2': 'wall', '2_1': {'terrain': 'total_cover'}}
    before = deepcopy((hero.equipment, session.game_state, combat.turn_states))
    with pytest.raises(HTTPException):
        pickup_ground_item(session=session, combat=combat, entity=hero, ground_item_id=result['ground_item_id'])
    assert (hero.equipment, session.game_state, combat.turn_states) == before


def test_enemy_item_transfer_is_saved_in_session_and_natural_actions_are_untouched():
    hero, session, combat = setup()
    enemy = {'id': 'orc', 'actions': [{'name': 'Bite', 'damage': '1d6'}],
        'equipment': {'weapons': [{'name': 'Axe', 'equipped': True}]}}
    prepare_held_items(enemy)
    session.game_state = {'enemies': [deepcopy(enemy)]}
    combat.entity_positions = {'hero': {'x': 1, 'y': 1}, 'orc': {'x': 2, 'y': 1}}
    result = drop_held_item(session=session, combat=combat, entity=enemy, item_id=enemy['equipment']['weapons'][0]['instance_id'])
    assert session.game_state['enemies'][0]['equipment']['weapons'] == []
    assert session.game_state['enemies'][0]['actions'] == [{'name': 'Bite', 'damage': '1d6'}]
    hero.equipment = {'weapons': []}
    pickup_ground_item(session=session, combat=combat, entity=hero, ground_item_id=result['ground_item_id'])
    assert hero.equipment['weapons'][0]['name'] == 'Axe'
    assert hero.equipment['weapons'][0]['instance_id'] == result['item_id']


def test_public_projection_never_exposes_archived_or_cross_plane_items():
    hero, session, combat, result = dropped()
    entry = session.game_state[GROUND_ITEMS][0]
    entry['item']['secret_property'] = 'unidentified curse'
    from services.campaign_visibility_service import public_game_state
    state = {**session.game_state, 'world_weapon_locations': [{'holder': 'secret merchant'}]}
    public = public_game_state(state, {}, viewer_character_id=hero.id)
    assert GROUND_ITEMS not in public and 'world_weapon_locations' not in public
    assert state[GROUND_ITEMS][0]['item']['secret_property'] == 'unidentified curse'
    visible = public_ground_items(session, combat, viewer=hero)
    assert visible[0]['id'] == result['ground_item_id'] and 'secret_property' not in str(visible)
    hero.class_resources = {'current_plane': 'astral'}
    assert public_ground_items(session, combat, viewer=hero) == []


def test_gear_grapples_and_rescue_each_occupy_a_hand():
    hero, _, _ = setup()
    assert occupied_hands(hero) == 2  # Weapon and torch, not the equipped rope.
    hero.equipment = {'weapons': [{'name': 'Greatsword', 'properties': ['two-handed'], 'equipped': True}]}
    assert occupied_hands(hero) == 1
    hero.class_resources = {'rescue_target': 'ally'}
    assert occupied_hands(hero) == 2
    target = {'condition_durations': {'grappled': {'source_ids': ['hero']}}}
    assert occupied_hands(hero, others=[target]) == 3


def test_stow_then_draw_uses_interaction_then_action_and_preserves_identity():
    hero, session, combat = setup()
    stowed = change_item_hold(session=session, combat=combat, entity=hero, category='weapon',
        item_index=0, expected_name='Dagger', held=False)
    assert stowed['cost'] == 'object_interaction'
    assert len(hero.equipment['weapons']) == 2 and hero.equipment['weapons'][0]['quantity'] == 1
    before = deepcopy(hero.equipment)
    with pytest.raises(HTTPException, match='明确选择消耗动作'):
        change_item_hold(session=session, combat=combat, entity=hero, category='weapon',
            item_index=0, expected_name='Dagger', held=True)
    assert hero.equipment == before
    drawn = change_item_hold(session=session, combat=combat, entity=hero, category='weapon',
        item_index=0, expected_name='Dagger', held=True, allow_action=True)
    assert drawn['item_id'] == stowed['item_id'] and drawn['cost'] == 'action'
    assert drawn['turn_state']['action_used'] and drawn['turn_state']['object_interaction_used']
    assert sum(w['quantity'] for w in hero.equipment['weapons']) == 3


@pytest.mark.parametrize('kind', ['wrong_index', 'wrong_name', 'shield', 'same_hold', 'full_hands', 'grapple_hand'])
def test_draw_and_stow_reject_invalid_selection_before_equipment_or_action_mutation(kind):
    hero, session, combat = setup()
    kwargs = dict(category='weapon', item_index=0, expected_name='Dagger', held=False)
    others = []
    if kind == 'wrong_index': kwargs['item_index'] = 10
    elif kind == 'wrong_name': kwargs['expected_name'] = 'Longsword'
    elif kind == 'shield': kwargs['category'] = 'shield'
    elif kind == 'same_hold': kwargs['held'] = True
    else:
        hero.equipment['gear'].append({'name': 'Focus', 'held': False})
        kwargs = dict(category='gear', item_index=2, expected_name='Focus', held=True)
        if kind == 'grapple_hand':
            hero.equipment['weapons'][0]['equipped'] = False
            others = [{'condition_durations': {'grappled': {'source_ids': ['hero']}}}]
    before = deepcopy((hero.equipment, combat.turn_states))
    with pytest.raises(HTTPException):
        change_item_hold(session=session, combat=combat, entity=hero, others=others, **kwargs)
    assert (hero.equipment, combat.turn_states) == before


@pytest.mark.asyncio
async def test_ground_weapon_recall_marks_same_entry_and_cannot_duplicate():
    hero, session, combat, result = dropped()
    uid = result['item_id']
    hero.class_resources = {'weapon_bonds': [{'weapon_id': uid, 'name': 'Dagger'}]}
    db = AsyncMock()
    db.scalars.return_value = Mock(all=Mock(return_value=[hero]))
    recalled = await recall_bound_weapon(db, session=session, character=hero, weapon_id=uid,
        combat=combat, turn_state={'bonus_action_used': False})
    assert recalled['weapon_id'] == uid
    assert session.game_state[GROUND_ITEMS][0]['status'] == 'recalled'
    assert public_ground_items(session, combat) == []
    assert sum(w.get('instance_id') == uid for w in hero.equipment['weapons']) == 1
    assert combat.turn_states['hero']['bonus_action_used']
    with pytest.raises(HTTPException, match='已不在地面'):
        pickup_ground_item(session=session, combat=combat, entity=hero, ground_item_id=result['ground_item_id'])


@pytest.mark.asyncio
async def test_recall_respects_held_gear_and_rejects_duplicated_ground_identity():
    hero, session, combat, result = dropped()
    uid = result['item_id']
    hero.class_resources = {'weapon_bonds': [{'weapon_id': uid, 'name': 'Dagger'}]}
    db = AsyncMock()
    db.scalars.return_value = Mock(all=Mock(return_value=[hero]))
    hero.equipment['gear'].append({'name': 'Focus', 'held': True})
    with pytest.raises(HTTPException, match='需要一只空手'):
        await recall_bound_weapon(db, session=session, character=hero, weapon_id=uid)
    hero.equipment['gear'].pop()
    session.game_state[GROUND_ITEMS].append(deepcopy(session.game_state[GROUND_ITEMS][0]))
    with pytest.raises(HTTPException, match='唯一位置'):
        await recall_bound_weapon(db, session=session, character=hero, weapon_id=uid)
