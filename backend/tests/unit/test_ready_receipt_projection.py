"""Legacy nested actor identity still uses the current viewer's control set."""
from copy import deepcopy
import pytest
from api.combat._shared import _project_combat_event_for_viewer, _project_receipt_turn_states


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


@pytest.mark.parametrize(('viewer', 'single_player', 'visible'), [
    ({'caster'}, False, True), ({'other'}, False, False), (None, False, False), (None, True, True),
])
def test_manual_ai_spell_completion_id_is_projected_only_to_caster(viewer, single_player, visible):
    receipt = {'actor_id': 'caster', '_turn_state_owner_id': 'caster',
        '_manual_completion_spell_id': 'paid-command', 'turn_state': {'action_used': True}}
    result = _project_receipt_turn_states(receipt, viewer_character_id=viewer, single_player=single_player)
    assert result.get('pending_spell_id') == ('paid-command' if visible else None)
    assert '_manual_completion_spell_id' not in result
