"""Saved movement results cannot grant access through their outer owner."""
from copy import deepcopy

import pytest

from api.combat._shared import _project_turn_states_for_viewer


@pytest.mark.parametrize('viewer', [{'outer'}, {'child'}, {'outer', 'child'}, set()])
def test_nested_ready_result_uses_each_actors_current_controller(viewer):
    prompt = {'pending_reaction_id': 'child-save', 'character_id': 'child',
        'continuation': {'kind': 'concentration', 'pending_hit': {'secret': 'paid-hit'}},
        'options': [{'reaction_type': 'indomitable'}]}
    original = {'outer': {'action_used': True, 'ready_action_resolved': {
        'actor_id': 'outer', 'ready_action_results': [{'actor_id': 'child',
            'turn_state': {'reaction_used': True, 'pending_indomitable': prompt,
                'pending_movement_continuation': {'outer_frames': ['private']}},
            'reaction_prompt': prompt}]}},
        'child': {'reaction_used': True, 'pending_indomitable': prompt}}
    before = deepcopy(original)
    public = _project_turn_states_for_viewer(original, viewer_character_id=viewer)
    child = public['outer']['ready_action_resolved']['ready_action_results'][0]
    assert child['turn_state']['reaction_used'] and public['outer']['action_used']
    assert bool(child['turn_state'].get('pending_indomitable')) == ('child' in viewer)
    assert bool(public['child'].get('pending_indomitable')) == ('child' in viewer)
    assert 'continuation' not in str(public) and 'paid-hit' not in str(public)
    assert 'outer_frames' not in str(public)
    assert original == before
