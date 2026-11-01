"""2014 armor penalties follow actual abilities and current source facts."""
from copy import deepcopy
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from services.armor_proficiency_service import (
    ARMOR_ROLL_REASON, armor_roll_context, armor_roll_disadvantage,
    initialize_stat_block_armor,
)
from services.dnd_rules import roll_skill_check, roll_saving_throw, roll_initiative
from services.combat_attack_service import resolve_melee_attack
from services.combat_tactical_service import resolve_grapple


def wearer(**extra):
    return {'id': 'wearer', 'name': 'Wearer', 'char_class': 'Wizard', 'level': 3,
        'equipment': {'armor': [{'name': 'Plate', 'private_note': 'SECRET_INVENTORY'}]},
        'derived': {'ability_modifiers': {'str': 1, 'dex': 2}, 'proficiency_bonus': 2}, **extra}


@pytest.mark.parametrize('extra,penalty', [
    ({}, True), ({'char_class': 'Fighter'}, False),
    ({'char_class': 'Cleric', 'subclass': 'Life'}, False),
    ({'char_class': 'Cleric', 'subclass': 'Tempest'}, False),
    ({'multiclass_info': {'class': 'Fighter', 'level': 1}}, False),
    ({'feats': [{'name': 'Heavily Armored'}]}, False),
    ({'derived': {'armor_proficiencies': ['heavy']}}, True),
    ({'equipment': {'armor': [{'name': 'Plate', 'type': 'light'}]}, 'char_class': 'Rogue'}, True),
    ({'equipment': {'armor': [{'name': 'Plate', 'equipped': False}]}}, False),
    ({'equipment': {'armor': [{'name': 'Unclassified robe', 'ac': 18}]}}, False),
    ({'equipment': {'armor': [{'name': 'Leather'}, {'name': 'Plate'}]}, 'char_class': 'Rogue'}, True),
    ({'equipment': {'shield': {'name': 'Shield'}}}, True),
    ({'equipment': {'shield': {'name': 'Shield', 'equipped': False}}}, False),
    ({'equipment': {'armor': ['Hide']}, 'race': 'Mountain Dwarf'}, False),
])
def test_current_sources_without_cached_grants_or_mutation(extra, penalty):
    actor = wearer(**extra); before = deepcopy(actor)
    assert armor_roll_disadvantage(actor, 'str') is penalty
    assert armor_roll_disadvantage(actor, 'dex') is penalty
    assert not armor_roll_disadvantage(actor, 'wis')
    assert actor == before


def test_private_companion_context_never_becomes_a_monster_grant():
    actor = SimpleNamespace(**wearer(is_player=False))
    snapshot = armor_roll_context(actor)
    assert armor_roll_disadvantage(actor, 'dex')
    assert armor_roll_disadvantage(snapshot, 'dex')
    assert armor_roll_disadvantage(armor_roll_context(snapshot), 'dex')
    snapshot['equipment']['armor'].clear()
    assert actor.equipment['armor']  # snapshot is not the mutable save
    monster = wearer(is_player=False)
    initialize_stat_block_armor(monster)
    assert not armor_roll_disadvantage(armor_roll_context(monster), 'dex')
    monster['equipment'] = {'armor': ['Leather']}
    assert not armor_roll_disadvantage(monster, 'dex')  # new monster gear needs a ruling


@pytest.mark.parametrize('skill,override,affected', [
    ('athletics', None, True), ('acrobatics', None, True), ('stealth', None, True),
    ('Sleight of Hand', None, True), ('arcana', None, False),
    ('intimidation', 'str', True), ('athletics', 'cha', False),
])
def test_skill_uses_resolved_ability(skill, override, affected, monkeypatch):
    dice = Mock(side_effect=[18, 3])
    monkeypatch.setattr('services.dnd_dice.random.randint', dice)
    result = roll_skill_check(wearer(), skill, 12, ability_override=override)
    assert result['d20'] == (3 if affected else 18)
    assert result['disadvantage'] is affected
    assert (ARMOR_ROLL_REASON in result['condition_disadvantage_reasons']) is affected
    assert dice.call_count == (2 if affected else 1)
    assert 'SECRET_INVENTORY' not in str(result)


@pytest.mark.parametrize('ability', ['str', 'dex', 'con', 'int', 'wis', 'cha'])
@pytest.mark.parametrize('advantage', [False, True])
def test_saves_and_advantage_cancellation_use_only_required_dice(ability, advantage, monkeypatch):
    dice = Mock(side_effect=[18, 3])
    monkeypatch.setattr('services.dnd_dice.random.randint', dice)
    result = roll_saving_throw(wearer(), ability, 12, advantage=advantage)
    affected = ability in {'str', 'dex'}
    assert result['disadvantage'] is (affected and not advantage)
    assert result['advantage'] is (advantage and not affected)
    assert result['d20'] == (3 if affected and not advantage else 18)
    assert dice.call_count == (2 if affected != advantage else 1)
    assert 'SECRET_INVENTORY' not in str(result)


def test_multiple_disadvantages_do_not_stack(monkeypatch):
    dice = Mock(side_effect=[18, 3])
    monkeypatch.setattr('services.dnd_dice.random.randint', dice)
    result = roll_skill_check(wearer(conditions=['poisoned']), 'athletics', 12, disadvantage=True)
    assert result['d20'] == 3 and dice.call_count == 2
    assert set(result['condition_disadvantage_reasons']) == {'poisoned', ARMOR_ROLL_REASON}


def test_initiative_uses_real_ai_character_sources_without_public_inventory(monkeypatch):
    dice = Mock(side_effect=[18, 3, 11])
    monkeypatch.setattr('services.dnd_dice.random.randint', dice)
    actor = SimpleNamespace(**wearer(is_player=False))
    order = roll_initiative([{**armor_roll_context(actor), 'derived': actor.derived, 'name': 'AI'},
        wearer(char_class='Fighter', id='fighter')])
    ai = next(row for row in order if row['character_id'] == actor.id)
    assert ai['initiative'] == 5 and ai['d20_rolls'] == [18, 3]
    assert ai['disadvantage_sources'] == [ARMOR_ROLL_REASON]
    assert dice.call_count == 3 and 'SECRET_INVENTORY' not in str(order)
    assert '_armor_character_context' not in str(order)


@pytest.mark.parametrize('ability,penalty', [('str', True), ('dex', True), ('cha', False), (None, False)])
def test_shared_weapon_executor_uses_actual_profile(ability, penalty, monkeypatch):
    dice = Mock(side_effect=[18, 3])
    monkeypatch.setattr('services.dnd_dice.random.randint', dice)
    actor = SimpleNamespace(**wearer(is_player=False))
    profile = {'ability': ability, 'dice': '1', 'modifier': 0, 'static': True, 'attack_bonus': 3}
    result = resolve_melee_attack({**actor.derived, '_weapon_profile': profile}, {'ac': 30},
        attacker_entity=actor).attack_roll
    assert result['d20'] == (3 if penalty else 18)
    assert result['disadvantage'] is penalty
    assert (ARMOR_ROLL_REASON in result['disadvantage_sources']) is penalty
    assert dice.call_count == (2 if penalty else 1)


def test_opposed_grapple_uses_both_actual_actors(monkeypatch):
    dice = Mock(side_effect=[18, 3, 17, 4])
    monkeypatch.setattr('services.dnd_dice.random.randint', dice)
    actor = SimpleNamespace(**wearer())
    result = resolve_grapple(actor.derived, actor.derived, attacker=actor, target=actor)
    assert result['attacker_roll']['d20'] == 3
    assert result['target_roll']['d20'] == 4
    assert dice.call_count == 4 and 'SECRET_INVENTORY' not in str(result)


@pytest.mark.parametrize('action,ability', [
    ({'name': 'Sword', 'type': 'melee', 'attack_bonus': 3}, 'str'),
    ({'name': 'Bow', 'type': 'ranged', 'attack_bonus': 3}, 'dex'),
    ({'name': 'Bolt', 'type': 'ranged spell attack', 'attack_bonus': 3}, None),
    ({'name': 'Hex weapon', 'type': 'melee', 'attack_bonus': 3, 'attack_ability': 'cha'}, 'cha'),
    ({'name': 'Unknown', 'attack_ability': 'unverified'}, None),
])
def test_enemy_weapon_ability_does_not_reinterpret_authored_mental_attacks(action, ability):
    from services.combat_enemy_weapon_service import enemy_weapon_ability
    assert enemy_weapon_ability(action) == ability
