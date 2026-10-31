from copy import deepcopy
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from fastapi import HTTPException

from models import Session, CombatState
from services.weapon_bond_service import (prepare_weapon_bond, finish_weapon_bond, recall_bound_weapon,
    bond_prevents_disarm, BONDS, PENDING_BOND, WORLD_WEAPONS)
from services.combat_thrown_recovery_service import grant_recovered_thrown_weapon
from services.dnd_rules import calc_derived


def knight():
    return SimpleNamespace(id='hero', name='Knight', char_class='Fighter', level=3, subclass='Eldritch Knight',
        derived=calc_derived('Fighter', 3, dict(str=16, dex=14, con=14, int=14, wis=10, cha=10), 'Eldritch Knight'),
        hp_current=20, conditions=[], condition_durations={}, class_resources={},
        equipment={'weapons': [{'name': 'Dagger', 'quantity': 3, 'equipped': False}]})


def bind(hero):
    pending = prepare_weapon_bond(hero, item_name='Dagger')
    assert finish_weapon_bond(hero)['status'] == 'completed'
    return pending['weapon_id']


def test_bind_one_physical_weapon_from_stack_and_never_merge_on_recovery():
    hero = knight()
    uid = bind(hero)
    identified, stack = hero.equipment['weapons']
    assert identified['instance_id'] == uid and identified['quantity'] == 1
    assert stack['quantity'] == 2 and 'instance_id' not in stack
    recovered = grant_recovered_thrown_weapon({'weapons': [stack]}, identified)
    assert len(recovered['weapons']) == 2
    assert sum(w['quantity'] for w in recovered['weapons']) == 3
    assert hero.class_resources[BONDS] == [{'weapon_id': uid, 'name': 'Dagger'}]


def test_two_bonds_require_explicit_replacement_and_interruption_keeps_old_bond():
    hero = knight()
    first = bind(hero)
    second = prepare_weapon_bond(hero, item_name='Dagger', item_index=1)
    finish_weapon_bond(hero)
    with pytest.raises(HTTPException, match='最多同时绑定两把'):
        prepare_weapon_bond(hero, item_name='Dagger', item_index=2)
    prepare_weapon_bond(hero, item_name='Dagger', item_index=2, replace_weapon_id=first)
    assert finish_weapon_bond(hero, interrupted=True)['status'] == 'interrupted'
    assert [b['weapon_id'] for b in hero.class_resources[BONDS]] == [first, second['weapon_id']]
    prepare_weapon_bond(hero, item_name='Dagger', item_index=2, replace_weapon_id=first)
    assert finish_weapon_bond(hero)['status'] == 'completed'
    assert first not in [b['weapon_id'] for b in hero.class_resources[BONDS]]
    assert PENDING_BOND not in hero.class_resources


@pytest.mark.parametrize('change', ['duplicate_target', 'missing_replacement'])
def test_finish_rechecks_binding_selection_and_keeps_current_bonds(change):
    hero = knight()
    first = bind(hero)
    pending = prepare_weapon_bond(hero, item_name='Dagger', item_index=1, replace_weapon_id=first)
    current = ([{'weapon_id': first, 'name': 'Dagger'}, {'weapon_id': pending['weapon_id'], 'name': 'Dagger'}]
               if change == 'duplicate_target' else [])
    hero.class_resources = {**hero.class_resources, BONDS: deepcopy(current)}
    assert finish_weapon_bond(hero)['status'] == 'interrupted'
    assert hero.class_resources[BONDS] == current
    assert PENDING_BOND not in hero.class_resources


def test_disarm_protection_is_weapon_specific_and_ends_while_incapacitated():
    hero = knight()
    bind(hero)
    bonded, ordinary = hero.equipment['weapons']
    assert bond_prevents_disarm(hero, bonded)
    assert not bond_prevents_disarm(hero, ordinary)
    hero.conditions = ['stunned']
    assert not bond_prevents_disarm(hero, bonded)
    hero.conditions, hero.subclass = [], 'Champion'
    assert not bond_prevents_disarm(hero, bonded)


def test_disarming_maneuver_reports_binding_protection():
    from services.combat_maneuver_service import _resolve_maneuver_effect
    hero = knight()
    bind(hero)
    hero.equipment['weapons'][0]['equipped'] = True
    payload = {}
    _resolve_maneuver_effect(maneuver_name='disarm', payload=payload, actor_name='Opponent',
        target={'character': hero}, target_name=hero.name, maneuver_dc=99, sd_value=4)
    assert payload == {'disarmed': False, 'weapon_bond_protected': True, 'extra_damage': 4}


@pytest.mark.parametrize('invalid', ['plane', 'duplicate', 'hands', 'bonus', 'missing', 'grapple', 'rescue'])
async def test_recall_rejects_without_manufacturing_or_spending(invalid):
    hero = knight()
    uid = bind(hero)
    item = hero.equipment['weapons'].pop(0)
    hero.equipment['weapons'] = []
    session = Session(id='session', game_state={WORLD_WEAPONS: [
        {'item': item, 'status': 'available', 'plane': 'astral' if invalid == 'plane' else 'material'}]})
    if invalid == 'duplicate':
        session.game_state[WORLD_WEAPONS].append(deepcopy(session.game_state[WORLD_WEAPONS][0]))
    if invalid == 'missing':
        session.game_state[WORLD_WEAPONS] = []
    if invalid in ('hands', 'grapple', 'rescue'):
        hero.equipment['shield'] = {'equipped': True}
        if invalid == 'hands':
            hero.equipment['weapons'] = [{'name': 'Sword', 'equipped': True}]
        elif invalid == 'rescue':
            hero.class_resources['rescue_target'] = 'friend'
    ally = SimpleNamespace(id='ally', equipment={}, condition_durations={'grappled': {'source_id': hero.id}} if invalid == 'grapple' else {})
    db = AsyncMock()
    db.scalars.return_value = SimpleNamespace(all=lambda: [hero, ally])
    combat = CombatState(id='battle', turn_states={})
    turn = {'bonus_action_used': invalid == 'bonus'}
    before = deepcopy((hero.equipment, session.game_state, turn))
    with pytest.raises(HTTPException):
        await recall_bound_weapon(db, session=session, character=hero, weapon_id=uid, combat=combat, turn_state=turn)
    assert (hero.equipment, session.game_state, turn) == before


async def test_recall_transferred_weapon_removes_it_from_holder():
    hero = knight()
    uid = bind(hero)
    item = hero.equipment['weapons'].pop(0)
    holder = SimpleNamespace(id='friend', equipment={'weapons': [item]}, condition_durations={})
    db = AsyncMock()
    db.scalars.return_value = SimpleNamespace(all=lambda: [hero, holder])
    session = Session(id='s', game_state={})
    combat = CombatState(id='b', turn_states={})
    turn = {'bonus_action_used': False, 'action_used': True}
    result = await recall_bound_weapon(db, session=session, character=hero, weapon_id=uid, combat=combat, turn_state=turn)
    assert holder.equipment['weapons'] == []
    assert turn['bonus_action_used'] and turn['action_used']
    assert result['equipment']['weapons'][-1]['instance_id'] == uid
    assert result['equipment']['weapons'][-1]['equipped']
