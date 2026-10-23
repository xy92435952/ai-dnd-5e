"""Ongoing effects retain paid levels without changing condition lifetimes."""
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from services.combat_spell_effect_service import _apply_condition_to_character, _apply_condition_to_enemy
from services.combat_concentration_effect_service import clear_concentration_sources_from_target, _source_map
from services.combat_condition_duration_service import tick_character_conditions, tick_enemy_conditions


def target(enemy):
    data = {'id': 'target', 'name': 'Target', 'hp_current': 20, 'conditions': [],
        'condition_durations': {}, 'class_resources': {}}
    return data if enemy else SimpleNamespace(**data)


def get(entity, key):
    return entity.get(key) if isinstance(entity, dict) else getattr(entity, key)


@pytest.mark.parametrize('enemy', [False, True])
@pytest.mark.parametrize('concentration', [False, True])
def test_actual_level_survives_timer_then_expires(enemy, concentration):
    creature = target(enemy)
    apply = _apply_condition_to_enemy if enemy else _apply_condition_to_character
    apply(creature, 'blinded', 2, caster_id='caster', spell_name='Blindness/Deafness',
        is_concentration=concentration, spell_level=5)
    metadata = get(creature, 'condition_durations')['blinded']
    assert metadata['spell_level'] == 5 and metadata['source_id'] == 'caster'
    if concentration:
        assert _source_map(creature)['blinded'][0]['spell_level'] == 5
    tick = tick_enemy_conditions if enemy else tick_character_conditions
    tick(creature)
    assert get(creature, 'condition_durations')['blinded'] == {**metadata, 'duration_rounds': 1}
    tick(creature)
    assert 'blinded' not in get(creature, 'conditions') and not _source_map(creature)


@pytest.mark.parametrize('enemy', [False, True])
def test_concentration_cleanup_restores_prior_nonspell_duration(enemy):
    creature = target(enemy)
    get(creature, 'conditions').append('blinded')
    get(creature, 'condition_durations')['blinded'] = 7
    apply = _apply_condition_to_enemy if enemy else _apply_condition_to_character
    apply(creature, 'blinded', 10, caster_id='caster', spell_name='Test ongoing spell',
        is_concentration=True, spell_level=6)
    assert clear_concentration_sources_from_target(creature, caster_id='caster') == []
    assert get(creature, 'condition_durations')['blinded'] == 7
    assert get(creature, 'conditions') == ['blinded'] and not _source_map(creature)


def test_legacy_source_does_not_invent_a_cast_level():
    creature = target(True)
    _apply_condition_to_enemy(creature, 'restrained', 10, caster_id='caster', spell_name='Entangle', is_concentration=True)
    assert 'spell_level' not in _source_map(creature)['restrained'][0]
    assert creature['condition_durations']['restrained'] == 10


@pytest.mark.parametrize('concentration', [False, True])
async def test_ai_common_control_path_records_actual_resolution_level(concentration):
    from services.combat_ai_spell_models import AiSpellResolution
    from services.combat_ai_spell_effect_service import apply_ai_control_spell
    creature = target(True)
    session = SimpleNamespace(id='session', game_state={})
    resolution = AiSpellResolution(spell_name='Blindness/Deafness', spell_level=5, spell_target='target',
        spell_data={'condition': 'blinded', 'save': None, 'duration_rounds': 10,
            'concentration': concentration}, is_cantrip=False)
    await apply_ai_control_spell(AsyncMock(), resolution=resolution, session=session, enemies=[creature],
        spell_save_dc=12, state={}, caster_id='caster', flag_modified_func=lambda *_: None,
        resolved_saves={'target': {'success': False, 'total': 2, 'dc': 12}})
    assert creature['condition_durations']['blinded']['spell_level'] == 5
    if concentration:
        assert creature['condition_sources']['blinded'][0]['spell_level'] == 5


@pytest.mark.parametrize('kind', ['sleep', 'mage_armor'])
async def test_core_spell_level_is_the_paid_level(kind):
    from services.combat_core_spell_service import apply_core_spell
    creature = target(True)
    creature.update(derived={'ac': 10}, ability_scores={'dex': 10}, equipment={})
    result = await apply_core_spell(AsyncMock(), kind=kind, caster_id='caster', spell_level=4,
        enemies=[creature], target_ids=['target'], roller=lambda _: {'total': 30, 'rolls': [30]})
    assert result
    metadata = creature['condition_durations']['magical_sleep' if kind == 'sleep' else 'mage_armor']
    assert metadata['spell_level'] == 4 and metadata['source_id'] == 'caster'


def test_corrected_catalog_stays_unavailable_until_executor_is_ready():
    from services.spell_service import spell_service
    from services.rule_support_service import spell_support
    dispel, banish = spell_service.get('消除魔法'), spell_service.get('驱逐术')
    assert '法术攻击检定' not in dispel['desc'] and '施法关键属性检定' in dispel['desc']
    assert '维持满1分钟' in banish['desc']
    assert spell_support('Dispel Magic', dispel)['status'] == 'unsupported'
    assert spell_support('Banishment', banish)['status'] == 'unsupported'
