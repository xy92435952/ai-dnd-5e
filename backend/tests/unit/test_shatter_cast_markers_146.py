"""A damaged new paid frame cannot silently enter the legacy AoE executor."""
from copy import deepcopy
from types import SimpleNamespace

import pytest
from fastapi import HTTPException

from services.combat_ai_spell_service import resolve_ai_spell_action
from services.combat_spell_confirm_service import confirm_pending_spell


@pytest.mark.parametrize('parent', ['ordinary', 'ai'])
@pytest.mark.parametrize('missing', ['area_plan', 'area_cast_snapshot'])
async def test_partial_new_paid_frame_refuses_without_live_facts_or_payment(parent, missing):
    actor = SimpleNamespace(id='caster', spell_slots={'2nd': 2}, class_resources={})
    pending = {'area_spell_policy': 1, 'area_cast_snapshot': {'version': 1},
        'area_plan': {'version': 1, 'center': {'x': 5, 'y': 1}, 'creature_ids': [],
            'inorganic_ids': [], 'objects': []}, 'cast_costs_paid': True}
    pending.pop(missing)
    original = deepcopy(pending)
    with pytest.raises(HTTPException) as error:
        if parent == 'ordinary':
            await confirm_pending_spell(None, session_id='session', combat_obj=None, caster=actor,
                caster_entity_id=actor.id, pending=pending, spell={'name_en': 'Shatter'},
                state={}, enemies=[], damage_values=None)
        else:
            await resolve_ai_spell_action(None, session=None, actor_name='Caster', is_enemy=True,
                caster=actor, actor_derived={}, decided_target_id=None, decided_reason='',
                decision={}, state={}, enemies=[], enemies_alive=[], all_characters=[], resume_hit=pending)
    assert error.value.status_code == 409
    assert pending == original
    assert actor.spell_slots == {'2nd': 2} and actor.class_resources == {}
