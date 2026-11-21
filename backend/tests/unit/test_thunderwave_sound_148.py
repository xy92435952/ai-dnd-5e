"""A boom is an effect, not a dice roll or a grant of sight/alarm knowledge."""
from copy import deepcopy
from types import SimpleNamespace

import pytest

from services.combat_thunderwave_sound_service import apply_thunderwave_sound
from services.combat_public_projection_service import public_combat_payload


def scene(conditions):
    caster = {'id': 'caster', 'conditions': ['hidden', 'invisible'],
        'condition_durations': {'hidden': {'remaining': 3}, 'invisible': {'remaining': 3}}}
    listeners = [{'id': str(index), 'conditions': values} for index, values in enumerate(conditions)]
    session = SimpleNamespace(game_state={'enemies': [caster, *listeners]})
    combat = SimpleNamespace(entity_positions={'caster': {'x': 1, 'y': 1},
        **{row['id']: {'x': 4+index, 'y': 1} for index, row in enumerate(listeners)}})
    pending = {'area_sequence': {}, 'area_plan': {'center': {'x': 1, 'y': 1}}}
    return caster, session, combat, pending


@pytest.mark.asyncio
@pytest.mark.parametrize('condition', ['deafened', 'unconscious', 'petrified', 'dead', 'silenced'])
async def test_inaudible_or_unaware_listeners_do_not_end_global_hiding(condition):
    caster, session, combat, pending = scene([[condition]])
    effect = await apply_thunderwave_sound(None, session=session, combat=combat, caster=caster, pending=pending)
    assert effect['range_ft'] == 300 and effect['hidden_revealed'] is False
    assert 'hidden' in caster['conditions'] and 'invisible' in caster['conditions']
    assert pending['area_sequence']['sound_heard_by'] == []


@pytest.mark.asyncio
async def test_boom_reveals_position_under_existing_global_model_but_never_invisibility():
    caster, session, combat, pending = scene([['deafened'], ['incapacitated']])
    effect = await apply_thunderwave_sound(None, session=session, combat=combat, caster=caster, pending=pending)
    assert effect == {'effect': 'thunderous_boom', 'range_ft': 300,
        'origin': {'x': 1, 'y': 1}, 'hidden_revealed': True}
    assert caster['conditions'] == ['invisible']
    assert caster['condition_durations'] == {'invisible': {'remaining': 3}}
    assert pending['area_sequence']['sound_heard_by'] == ['1']
    assert 'alarm' not in session.game_state
    assert public_combat_payload({'sound_effect': effect, **pending}) == {'sound_effect': effect}
    # A later Hide and movement must not be undone by a saved cast's replay.
    caster['conditions'].append('hidden')
    combat.entity_positions['caster'] = {'x': 8, 'y': 1}
    before = deepcopy(session.game_state)
    assert await apply_thunderwave_sound(None, session=session, combat=combat, caster=caster, pending=pending) == effect
    assert session.game_state == before


@pytest.mark.asyncio
async def test_no_listeners_or_other_plane_and_out_of_range_do_not_reveal():
    caster, session, combat, pending = scene([[], []])
    session.game_state['enemies'][1]['class_resources'] = {'current_plane': 'astral'}
    combat.entity_positions['1'] = {'x': 62, 'y': 1}
    effect = await apply_thunderwave_sound(None, session=session, combat=combat, caster=caster, pending=pending)
    assert effect['hidden_revealed'] is False
    assert pending['area_sequence']['sound_heard_by'] == []
