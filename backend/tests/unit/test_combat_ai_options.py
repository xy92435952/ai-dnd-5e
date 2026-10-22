from copy import deepcopy
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from scripts.evaluate_combat_ai import cases
from services.combat_ai_options import build_decision_options, select_decision, usable_spell_names


def scenario(name):
    return deepcopy(next(c['input'] for c in cases() if c['id'] == name))


def plan(data):
    return build_decision_options(**data)


@pytest.mark.parametrize('weapon,can_attack', [('Glaive', True), ('Longsword', False)])
def test_immobile_companion_can_attack_with_its_actual_weapon_reach(weapon, can_attack):
    actor = {'id': 'ally', 'name': 'Ally', 'hp_current': 20, 'derived': {'speed': 0},
        'conditions': ['grappled'], 'equipment': {'weapons': [{'name': weapon, 'equipped': True}]}}
    enemy = {'id': 'enemy', 'name': 'Enemy', 'hp_current': 10}
    options = build_decision_options(actor=actor, actor_is_enemy=False, all_characters=[actor], all_enemies=[enemy],
        positions={'ally': {'x': 0, 'y': 0}, 'enemy': {'x': 2, 'y': 0}})
    assert any(option['action_type'] == 'attack' for option in options) == can_attack


def test_rescue_candidate_targets_downed_friend_not_dead_or_enemy():
    data = scenario('rescue_downed')
    choice = select_decision(plan(data))
    assert choice['action_type'] == 'spell'
    assert choice['target_id'] == 'hero'
    assert choice['action_name'] == '治愈之语'
    data['all_characters'][1]['death_saves'] = {'failures': 3}
    data['all_characters'][1]['dead'] = True
    assert not any(o['target_id'] == 'hero' for o in plan(data))


def test_spellbook_does_not_offer_unprepared_or_exhausted_spells():
    data = scenario('rescue_downed')
    actor = data['actor']
    actor['prepared_spells'] = []
    assert 'Healing Word' not in usable_spell_names(actor)
    assert not any(o['target_id'] == 'hero' for o in plan(data))
    actor['prepared_spells'] = ['Healing Word']
    actor['spell_slots'] = {'1st': 0}
    assert not any(o['target_id'] == 'hero' for o in plan(data))


def test_wounded_raider_retreats_but_mindless_continues():
    raider = select_decision(plan(scenario('wounded_raider')))
    mindless = select_decision(plan(scenario('mindless_holds')))
    assert raider['action_type'] == 'disengage'
    assert raider['_destination'] != {'x': 6, 'y': 4}
    assert mindless['action_type'] == 'attack'


def test_large_candidate_pool_preserves_defense_and_limits_payload():
    data = scenario('mindless_holds')
    data['actor']['hp_current'] = 18
    data['all_characters'] = [dict(data['all_characters'][0], id=f'hero{i}') for i in range(20)]
    data['positions'].update({f'hero{i}': {'x': 7, 'y': 4} for i in range(20)})
    options = plan(data)
    assert len(options) <= 12
    assert {o['action_type'] for o in options} == {'attack', 'dodge'}


def test_no_secret_stats_or_targets_behind_total_cover_in_prompt():
    from services.ai_combat_agent_context import build_ai_combat_context
    data = scenario('intercept_exit')
    data.pop('battlefield')
    data['all_characters'][0].update(char_class='SecretWizard', hp_current=13, ac=27, concentration='SecretSpell')
    data['positions']['hero'] = {'x': 10, 'y': 4}
    data['grid_data'] = {'8_4': 'total_cover'}
    context = build_ai_combat_context(**data)
    assert 'hero' not in context['targets_info']
    assert 'runner' in context['targets_info']
    assert not any(o['target_id'] == 'hero' for o in plan(data))
    data['grid_data'] = {}
    info = build_ai_combat_context(**data)['targets_info']
    assert '负伤' in info
    assert all(secret not in info for secret in ('SecretWizard', 'SecretSpell', '13/', 'AC:'))


@pytest.mark.parametrize('condition', ['restrained', 'grappled', 'paralyzed'])
def test_speed_zero_never_offers_movement(condition):
    data = scenario('wounded_raider')
    data['actor']['conditions'] = [condition]
    assert all(not o.get('_destination') and not o.get('move_first') for o in plan(data))


def test_guard_holds_anchor_and_objective_interceptor_is_consistent():
    data = scenario('intercept_exit')
    assert select_decision(plan(data))['target_id'] == 'runner'
    data.pop('battlefield')
    data['actor'].update(guard_position={'x': 1, 'y': 1}, ai_behavior={'archetype': 'guard', 'guard_radius': 2})
    assert select_decision(plan(data))['action_type'] == 'dodge'


def test_model_cannot_replace_candidate_fields_or_inject_destination():
    options = plan(scenario('mindless_holds'))
    selected = select_decision(options, {'option_id': options[0]['option_id'],
        'action_type': 'spell', 'target_id': 'invented', '_destination': {'x': 999, 'y': 999}})
    assert selected['action_type'] == options[0]['action_type']
    assert selected['target_id'] == options[0]['target_id']
    assert '_destination' not in selected
    assert select_decision(options, {'option_id': 'invented'})['_fallback']


@pytest.mark.asyncio
async def test_model_failure_uses_same_legal_candidates(monkeypatch):
    from services import ai_combat_agent
    data = scenario('intercept_exit')
    mock = AsyncMock(side_effect=TimeoutError())
    monkeypatch.setattr(ai_combat_agent, 'get_llm', lambda **kwargs: SimpleNamespace(ainvoke=mock))
    result = await ai_combat_agent.get_ai_decision(**data)
    assert result['_fallback'] and result['_planned']
    assert result['target_id'] == 'runner'
    assert mock.await_count == 1


def test_author_behavior_survives_enemy_creation_and_invalid_legacy_hints_fall_back():
    from schemas.enemy_behavior import EnemyBehavior, behavior_profile
    from services.game_combat_setup_service import build_enemy_from_module
    enemy = build_enemy_from_module({'name': '守门人', 'hp': 20,
        'ai_behavior': {'archetype': 'guard', 'guard_radius': 1, 'retreat_threshold': 0}})
    assert enemy['ai_behavior']['guard_radius'] == 1
    with pytest.raises(ValueError):
        EnemyBehavior.model_validate({'archetype': 'omniscient'})
    assert behavior_profile({'type': 'beast', 'ai_behavior': {'bad': True}})['archetype'] == 'beast'


def test_area_options_use_geometry_and_avoid_friendly_fire():
    from services.combat_ai_area_targets import planned_area_targets
    from services.combat_ai_role_decision_service import _resolve_spell_name
    spell = _resolve_spell_name('Fireball')[1]
    positions = {'caster': {'x': 1, 'y': 1}, 'near': {'x': 10, 'y': 5}, 'far': {'x': 19, 'y': 11}}
    hostiles = [{'id': 'near', 'hp_current': 20}, {'id': 'far', 'hp_current': 20}]
    friends = [{'id': 'caster', 'hp_current': 20}]
    assert planned_area_targets(spell, 'caster', 'near', hostiles, friends, positions, {}) == ['near']
    friends.append({'id': 'friend', 'hp_current': 20})
    positions['friend'] = {'x': 10, 'y': 6}
    assert planned_area_targets(spell, 'caster', 'near', hostiles, friends, positions, {}) == []


def test_spell_context_keeps_prepared_only_spells_and_high_level_slots():
    from services.ai_combat_agent_context import format_spells
    text = format_spells({'char_class': 'Cleric', 'prepared_spells': ['Healing Word'],
                         'known_spells': [], 'spell_slots': {'6th': 1}})
    assert 'Healing Word' in text and '6th' in text


def test_leader_phase_is_resource_neutral_and_intelligent_undead_are_not_mindless():
    from schemas.enemy_behavior import behavior_profile
    actor = {'hp_current': 9, 'hp_max': 20, 'ai_behavior': {'archetype': 'leader'}}
    original = deepcopy(actor)
    assert behavior_profile(actor)['phase'] == 'bloodied'
    assert actor == original
    assert behavior_profile({'type': 'undead', 'ability_scores': {'int': 12}})['archetype'] != 'mindless'


def test_chinese_recharge_range_does_not_become_default_thirty_feet():
    from services.combat_ai_role_decision_service import _recharge_range_tiles
    from api.combat.ai_turn_special import _area_range_tiles
    assert _recharge_range_tiles({'area': '15尺锥形'}) == 3
    assert _area_range_tiles({'area': '15尺锥形'}) == 3


@pytest.mark.asyncio
async def test_malformed_legacy_context_yields_safe_defense(monkeypatch):
    from services import ai_combat_agent
    data = scenario('mindless_holds')
    data['actor']['speed'] = 'not a speed'
    llm = AsyncMock()
    monkeypatch.setattr(ai_combat_agent, 'get_llm', llm)
    result = await ai_combat_agent.get_ai_decision(**data)
    assert result['action_type'] == 'dodge' and result['_fallback']
    llm.assert_not_called()


@pytest.mark.parametrize('state,can_heal', [
    ({'action_used': True}, True),
    ({'action_used': True, 'bonus_action_used': True}, False),
    ({'action_used': True, 'leveled_action_spell_cast': True}, False),
    ({'action_used': True, 'own_turn_reaction_spell_cast': True}, False),
])
def test_spent_main_action_preserves_only_legal_bonus_spell_candidates(state, can_heal):
    data = scenario('rescue_downed')
    data['actor']['turn_state'] = state
    options = plan(data)
    assert any(o['action_type'] == 'spell' for o in options) == can_heal
    assert all(o['action_type'] in {'spell', 'end_turn'} for o in options)


@pytest.mark.parametrize('made,used,expected', [(0, False, {'attack', 'dodge'}),
    (1, False, {'attack'}), (2, True, {'end_turn'})])
def test_partially_completed_attack_action_filters_other_main_actions(made, used, expected):
    actor = {'id': 'fighter', 'name': 'Fighter', 'hp_current': 30,
        'equipment': {'weapons': [{'name': 'Longsword', 'equipped': True}]},
        'turn_state': {'attacks_made': made, 'attacks_max': 2, 'action_used': used, 'movement_max': 0}}
    options = build_decision_options(actor=actor, actor_is_enemy=False, all_characters=[actor],
        all_enemies=[{'id': 'foe', 'name': 'Foe', 'hp_current': 30}],
        positions={'fighter': {'x': 1, 'y': 1}, 'foe': {'x': 2, 'y': 1}})
    assert {o['action_type'] for o in options} == expected
