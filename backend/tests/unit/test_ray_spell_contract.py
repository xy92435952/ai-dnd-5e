from copy import deepcopy

import pytest
from fastapi import HTTPException

from services.combat_ray_spell_service import ray_targets
from services.spell_service import spell_service


@pytest.mark.parametrize('level,count', [(2, 3), (3, 4), (9, 10)])
def test_allocation_preserves_duplicates_and_order(level, count):
    spell = spell_service.get('灼热射线')
    plan = ['first', 'second'] + ['first'] * (count - 2)
    assert ray_targets(spell, level, plan) == plan
    assert ray_targets(spell, level, ['first']) == ['first'] * count
    with pytest.raises(HTTPException):
        ray_targets(spell, level, plan[:-1])


@pytest.mark.parametrize('level', [0, 1, 10, True, 2.5])
def test_invalid_slot_cannot_expand_or_shrink_ray_count(level):
    with pytest.raises(HTTPException):
        ray_targets(spell_service.get('灼热射线'), level, ['target'])


def test_ai_offers_one_paid_cast_with_server_owned_ray_plan():
    from services.combat_ai_options import build_decision_options
    actor = {'id': 'caster', 'name': 'Mage', 'char_class': 'Sorcerer', 'level': 5, 'hp_current': 30,
        'derived': {'hp_max': 30, 'speed': 30}, 'conditions': [], 'cantrips': ['Fire Bolt'],
        'known_spells': ['Scorching Ray'], 'spell_slots': {'2nd': 2}}
    enemy = {'id': 'enemy', 'name': 'Enemy', 'hp_current': 30}
    options = build_decision_options(actor=actor, actor_is_enemy=False, all_characters=[actor],
        all_enemies=[enemy], positions={'caster': {'x': 1, 'y': 1}, 'enemy': {'x': 5, 'y': 1}})
    spells = [o['action_name'] for o in options if o['action_type'] == 'spell']
    assert '灼热射线' in spells
    ray = next(o for o in options if o.get('action_name') == '灼热射线')
    assert ray['_ray_targets'] == ['enemy'] * 3
    from services.combat_ai_options import select_decision
    assert select_decision(options, {'option_id': ray['option_id'], '_ray_targets': ['forged']})['_ray_targets'] == ['enemy'] * 3
    assert '火焰射线' in spells


async def test_single_hit_direct_executor_rejects_rays_before_accessing_or_spending_state():
    from services.combat_direct_spell_service import cast_direct_spell, CombatDirectSpellError
    with pytest.raises(CombatDirectSpellError):
        await cast_direct_spell(None, session_id='session', session=None, combat_obj=None,
            caster=None, caster_id='caster', spell_name='灼热射线', spell_level=2,
            target_id='target', target_ids=None)


async def test_forged_ai_ray_choice_cannot_pay_or_deal_one_incomplete_hit():
    from services.combat_ai_spell_service import resolve_ai_spell_action
    caster = {'id': 'caster', 'name': 'Mage', 'level': 5, 'spell_slots': {'2nd': 2}}
    before = deepcopy(caster)
    result = await resolve_ai_spell_action(None, session=None, actor_name='Mage', is_enemy=True,
        caster=caster, actor_derived={}, decided_target_id='target', decided_reason='',
        decision={'action_type': 'spell', 'action_name': '灼热射线'}, state={}, enemies=[],
        enemies_alive=[], all_characters=[])
    assert result is None and caster == before
