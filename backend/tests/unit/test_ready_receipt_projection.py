"""Legacy nested actor identity still uses the current viewer's control set."""
from copy import deepcopy
import pytest
from api.combat._shared import _project_combat_event_for_viewer


@pytest.mark.parametrize('viewer,private', [({'hero', 'companion'}, True), ({'hero'}, False), (None, False)])
def test_legacy_ready_receipt_keeps_only_current_controller_details(viewer, private):
    ready = {'actor_id': 'companion', 'actor_name': 'Companion', 'condition_text': 'SECRET_TRIGGER',
        'action_type': 'attack', 'type': 'ready_action'}
    payload = {'action': 'ready_action', 'ready_action': ready,
        'narration': 'SECRET_TRIGGER', 'dice_result': {'type': 'ready_action_declared', 'ready_action': ready},
        'turn_state': {'action_used': True, 'ready_action': ready},
        'reaction_prompt': {'reactor_character_id': 'unrelated', 'options': [{'type': 'shield'}]}, 'player_can_react': True}
    before = deepcopy(payload)
    result = _project_combat_event_for_viewer(payload, viewer_character_id=viewer)
    assert ('SECRET_TRIGGER' in str(result)) is private
    assert result['turn_state']['action_used']
    assert result['reaction_prompt'] is None and not result['player_can_react']
    assert payload == before
