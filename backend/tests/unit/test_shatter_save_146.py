"""Original Shatter save/cast facts, independent of pending grid policy."""
from copy import deepcopy
from unittest.mock import AsyncMock, Mock

import pytest
from fastapi import HTTPException

from models import CombatState
from services.combat_area_cast_service import capture_area_cast, require_area_cast, resolve_area_damage
from services.combat_spell_effect_service import roll_spell_save
from services.combat_spell_resolution_service import build_spell_resolution_context
from services.combat_spell_save_phase_service import advance_spell_save_phase, accept_spell_save_choice

SPELL = {'name': '碎裂术', 'name_en': 'Shatter', 'level': 2, 'type': 'damage',
    'save': 'con', 'half_on_save': True, 'aoe': True, 'range': 12,
    'damage_dice': '3d8', 'upcast_dice': '1d8', 'damage_type': 'thunder'}


def snapshot():
    derived = {'spell_save_dc': 15, 'spell_ability': 'int', 'ability_modifiers': {'int': 4}}
    return {'version': 1, 'spell': deepcopy(SPELL), 'spell_level': 3,
        'derived': derived, 'spell_context': build_spell_resolution_context(derived)}


async def test_inorganic_con_save_rolls_two_and_keeps_lower_without_automatic_failure(
        combat_server_dice, monkeypatch):
    from services import dnd_dice
    target = {'id': 'c146-inorganic', 'derived': {'saving_throws': {'con': 5}}}
    db = AsyncMock()
    db.get.side_effect = AssertionError('An existing enemy needs no Character lookup')
    combat_server_dice(d20=[20, 12])
    rolls = Mock(wraps=dnd_dice.random.randint)
    monkeypatch.setattr(dnd_dice.random, 'randint', rolls)
    result = await roll_spell_save(db, [target], target['id'], save_ability='con',
        spell_save_dc=15, shatter_inorganic=True, allow_auto_indomitable=False)
    assert result['d20'] == 12 and result['other_roll'] == 20
    assert result['total'] == 17 and result['success'] is True
    assert result['disadvantage'] and not result['advantage'] and not result['auto_fail']
    assert 'shatter_inorganic' in result['condition_disadvantage_reasons']
    assert [call.args for call in rolls.call_args_list] == [(1, 20), (1, 20)]


def test_existing_advantage_and_inorganic_disadvantage_cancel_at_roll_primitive(
        combat_server_dice, monkeypatch):
    """Roll-composition unit only; does not grant any creature a new save advantage."""
    from services import dnd_dice
    combat_server_dice(d20=[12, 20])
    rolls = Mock(wraps=dnd_dice.random.randint)
    monkeypatch.setattr(dnd_dice.random, 'randint', rolls)
    result = dnd_dice.roll_saving_throw({'derived': {'saving_throws': {'con': 5}}},
        'con', 15, advantage=True, disadvantage=True)
    assert result['d20'] == 12 and result['other_roll'] is None
    assert not result['advantage'] and not result['disadvantage']
    assert result['total'] == 17 and result['success']
    assert [call.args for call in rolls.call_args_list] == [(1, 20)]


async def test_completed_save_is_original_copy_without_live_actor_dc_or_another_roll(monkeypatch):
    original = {'ability': 'con', 'd20': 2, 'other_roll': 20, 'modifier': 5,
        'total': 7, 'dc': 15, 'success': False, 'disadvantage': True,
        'condition_disadvantage_reasons': ['shatter_inorganic']}
    records = {'c146-saved': deepcopy(original)}
    db = AsyncMock()
    db.get.side_effect = AssertionError('No new actor lookup after save is saved')
    monkeypatch.setattr('services.combat_spell_effect_service.roll_saving_throw',
        Mock(side_effect=AssertionError('No new dice after save is saved')))
    result = await roll_spell_save(db, [], 'c146-saved', save_ability='con',
        spell_save_dc=99, shatter_inorganic=False, resolved_saves=records)
    assert result == original
    result['condition_disadvantage_reasons'].append('caller-mutation')
    assert records['c146-saved'] == original
    with pytest.raises(HTTPException) as caught:
        await roll_spell_save(db, [], 'missing', save_ability='con',
            spell_save_dc=15, resolved_saves=records)
    assert caught.value.status_code == 409


async def test_saved_phase_keeps_original_inorganic_ids_after_human_choice(
        db_session, sample_session, sample_character, combat_server_dice, monkeypatch):
    from services import dnd_dice
    hero = sample_character
    hero.char_class, hero.subclass, hero.level = 'Fighter', None, 9
    hero.conditions, hero.condition_durations = [], {}
    hero.class_resources = {'indomitable_remaining': 1}
    enemy = {'id': 'c146-second', 'derived': {'saving_throws': {'con': 0}},
        'conditions': [], 'class_resources': {}}
    combat = CombatState(id='c146-save-only', session_id=sample_session.id,
        current_turn_index=0, round_number=1, turn_order=[{'character_id': hero.id}], turn_states={})
    kwargs = dict(session=sample_session, combat=combat, caster_id=None,
        spell_name='碎裂术', spell=deepcopy(SPELL), target_ids=[hero.id, enemy['id']],
        spell_save_dc=15, origin={'source': 'spell_confirm', 'pending_spell_id': 'c146-original'},
        enemies=[enemy])
    combat_server_dice(d20=[1, 20, 2])
    rolls = Mock(wraps=dnd_dice.random.randint)
    monkeypatch.setattr(dnd_dice.random, 'randint', rolls)
    phase, prompt = await advance_spell_save_phase(db_session, **kwargs,
        shatter_inorganic_ids=[enemy['id']])
    assert prompt['reactor_character_id'] == hero.id
    assert phase['remaining'] == [enemy['id']] and rolls.call_count == 1
    resumed = accept_spell_save_choice(prompt['continuation'], prompt['save_result'])
    done, pending = await advance_spell_save_phase(db_session, **kwargs,
        phase=resumed, shatter_inorganic_ids=[])
    assert pending is None
    assert done['shatter_inorganic_ids'] == [enemy['id']]
    assert done['results'][enemy['id']]['d20'] == 2
    assert done['results'][enemy['id']]['other_roll'] == 20
    assert done['results'][enemy['id']]['disadvantage'] is True
    assert done['results'][hero.id] == prompt['save_result']
    assert rolls.call_count == 3 and hero.class_resources['indomitable_remaining'] == 1
    same, pending = await advance_spell_save_phase(db_session, **kwargs, phase=done)
    assert same == done and pending is None and rolls.call_count == 3
    with pytest.raises(HTTPException) as caught:
        await advance_spell_save_phase(db_session, **{**kwargs, 'spell_save_dc': 99}, phase=done)
    assert caught.value.status_code == 409 and rolls.call_count == 3


@pytest.mark.parametrize('missing', [
    'version', 'spell_level', 'spell.damage_dice', 'spell.upcast_dice',
    'derived.spell_save_dc', 'spell_context.spell_save_dc', 'spell_context.spell_mod',
])
def test_new_area_snapshot_missing_original_fact_refuses_instead_of_defaulting(missing):
    saved = snapshot()
    path = missing.split('.')
    node = saved[path[0]] if len(path) > 1 else saved
    node.pop(path[-1])
    before = deepcopy(saved)
    with pytest.raises(HTTPException) as caught:
        require_area_cast(saved)
    assert caught.value.status_code == 409 and saved == before


def test_area_snapshot_damage_and_dc_are_unchanged_by_live_input_mutation(combat_server_dice, monkeypatch):
    from services import dnd_dice
    spell, derived = deepcopy(SPELL), deepcopy(snapshot()['derived'])
    actor = {'id': 'c146-caster', 'derived': derived}
    saved = capture_area_cast(actor, spell, 3, derived)
    spell['damage_dice'] = '99d8'
    derived['spell_save_dc'] = 99
    derived['ability_modifiers']['int'] = 40
    combat_server_dice(damage=[3])
    rolls = Mock(wraps=dnd_dice.random.randint)
    monkeypatch.setattr(dnd_dice.random, 'randint', rolls)
    amount, detail = resolve_area_damage(saved)
    assert saved['spell_context']['spell_save_dc'] == 15 and saved['spell_context']['spell_mod'] == 4
    assert amount == 12 and detail['base_roll']['notation'] == '3d8'
    assert detail['extra_rolls'][0]['notation'] == '1d8'
    assert [call.args for call in rolls.call_args_list] == [(1, 8)] * 4
    copied = require_area_cast(saved)
    copied['spell']['damage_dice'] = '88d8'
    assert saved['spell']['damage_dice'] == '3d8'


@pytest.mark.parametrize('origin', ['spell_confirm', 'ready_spell'])
async def test_object_only_area_skips_initial_creature_attack_defense_stage(origin):
    """Initial save spell has no attack/creature victim, before the area sequence exists."""
    from services.combat_spell_hit_reaction_service import stage_spell_hit
    from types import SimpleNamespace
    db = AsyncMock()
    db.get.side_effect = AssertionError('No invented creature target for an object-only area')
    pending = {'pending_spell_id': 'c146-object-only', 'spell_name': '碎裂术',
        'is_aoe': True, 'target_ids': [],
        'area_plan': {'version': 1, 'creature_ids': [], 'objects': [{'entity_id': 'c146-object'}]},
        'area_cast_snapshot': snapshot()}
    before = deepcopy(pending)
    result = await stage_spell_hit(db, session=SimpleNamespace(id='c146-session'),
        combat=SimpleNamespace(id='c146-combat'), caster=SimpleNamespace(id='c146-caster', name='Caster'),
        pending=pending, spell=deepcopy(SPELL),
        cast_state={'origin': {'source': origin, 'ready_action': {'area_spell_policy': 1}}})
    assert result is None and pending == before
    db.get.assert_not_called()

