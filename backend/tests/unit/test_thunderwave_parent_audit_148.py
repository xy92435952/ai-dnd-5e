"""Independent checks that a displacement cannot switch its paid spell parent."""
from copy import deepcopy
from types import SimpleNamespace

import pytest
from fastapi import HTTPException

from services.combat_area_push_continuation_service import require_area_push_parent
from services.movement_rebuke_parent_service import area_spell_snapshot


def saved_parent(family='area'):
    ready = {'_movement_owner_id': 'trigger', '_movement_depth': 0}
    origin = {'source': 'ready_spell' if 'ready' in family else
        'ai_spell' if family == 'area_ai' else 'spell_confirm'}
    if 'ready' in family:
        origin['ready_action'] = deepcopy(ready)
    if family == 'area':
        origin.update(receipt_key='spell-confirm:original', payload={'request_id': 'original'})
    cast = {'origin': origin}
    if family in {'area', 'area_ready'}:
        cast['spell'] = {'name_en': 'Thunderwave', 'damage_dice': '2d8', 'damage_type': 'thunder'}
    pending = {'pending_spell_id': 'original', 'spell_level': 1,
        'target_ids': ['target'], 'resolved_saves': {'target': {'success': False, 'dc': 15}},
        'area_plan': {'version': 3, 'kind': 'thunderwave', 'center': {'x': 3, 'y': 5}},
        'area_cast_snapshot': {'spell_level': 1, 'spell_context': {'spell_save_dc': 15}},
        'area_cast_state': deepcopy(cast),
        'area_sequence': {'event_id': 'event', 'phase': 'displacements',
            'push_state': {'caster_id': 'caster', 'family': family, 'targets': ['target'], 'index': 0}}}
    parent = {'combat_id': 'combat', 'turn_token': '1:0:caster', 'pending_spell_id': 'original'}
    if family == 'area':
        parent['cast_state'] = deepcopy(cast)
        state = {'pending_spell': deepcopy(pending), 'pending_spell_hit': parent}
    elif family == 'area_ai':
        parent['hit_resolution'] = deepcopy(pending)
        state = {'ai_spell_continuation': parent}
    else:
        parent['context'] = ({'pending': deepcopy(pending), 'cast_state': deepcopy(cast)}
            if family == 'area_ready' else deepcopy(pending))
        parent['ready_action'] = deepcopy(ready)
        state = {'pending_ready_spell_hit': parent}
    frame = {'kind': 'area_push', 'depth': 0, 'turn_token': '1:0:caster',
        'origin': {'x': 4, 'y': 5}, 'phase': 'ready',
        'source': {'kind': 'area_push', 'caster_id': 'caster', 'family': family, 'event_id': 'event'},
        'pending': deepcopy(pending), 'cast_state': deepcopy(cast)}
    combat = SimpleNamespace(id='combat', session_id='session', round_number=1,
        current_turn_index=0, turn_order=[{'character_id': 'caster'}],
        turn_states={'caster': state}, entity_positions={'target': {'x': 4, 'y': 5}})
    return combat, frame


@pytest.mark.parametrize('family', ['area', 'area_ai', 'area_ready', 'area_ready_ai'])
async def test_matching_saved_parent_admits_each_actual_area_family(family):
    combat, frame = saved_parent(family)
    assert area_spell_snapshot(combat, 'target', frame)['family'] == family
    result = await require_area_push_parent(None, SimpleNamespace(id='session'), combat, 'target', frame)
    assert result[1] == 'target'


@pytest.mark.parametrize('change', ['receipt', 'spell', 'ready_owner'])
async def test_same_event_cannot_replace_executed_cast_state(change):
    combat, frame = saved_parent('area_ready' if change == 'ready_owner' else 'area')
    if change == 'receipt':
        frame['cast_state']['origin']['receipt_key'] = 'spell-confirm:another-command'
    elif change == 'spell':
        frame['cast_state']['spell']['damage_dice'] = '9d8'
    else:
        frame['cast_state']['origin']['ready_action']['_movement_owner_id'] = 'another-trigger'
    # Frame/event/target/paid snapshots still match; the object used for actual
    # resumption must also be bound to the independently saved original parent.
    with pytest.raises(HTTPException) as captured:
        await require_area_push_parent(None, SimpleNamespace(id='session'), combat, 'target', frame)
    assert captured.value.status_code == 409
    with pytest.raises(HTTPException) as captured:
        area_spell_snapshot(combat, 'target', frame)
    assert captured.value.status_code == 409


async def test_unknown_family_cannot_fall_back_to_ordinary_paid_parent():
    combat, frame = saved_parent()
    frame['source']['family'] = 'unknown-area'
    frame['pending']['area_sequence']['push_state']['family'] = 'unknown-area'
    combat.turn_states['caster']['pending_spell']['area_sequence'] = deepcopy(frame['pending']['area_sequence'])
    with pytest.raises(HTTPException) as captured:
        await require_area_push_parent(None, SimpleNamespace(id='session'), combat, 'target', frame)
    assert captured.value.status_code == 409
