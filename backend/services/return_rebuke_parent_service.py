"""Bind an arrival's saved event and owning command behind its Ready hit."""
from copy import deepcopy

from fastapi import HTTPException

from services.combat_banishment_return_hazard_service import event_for, event_turn, _current_turn


def snapshot(combat, owner, frame, frame_identity):
    event = deepcopy(event_for(combat, frame['return_event_id']))
    if (not event or event['target_id'] != owner or event['status'] == 'complete'
            or event_turn(event) != _current_turn(combat)):
        raise HTTPException(409, '地狱斥责所属返场事件已经改变，请刷新。')
    # The live movement frame owns the settled hit/child. The event mirrors it
    # for display, and its wait id follows the currently visible reaction.
    event.pop('ready_wait', None)
    event['ready_results'] = deepcopy(frame_identity['ready_actions'])
    result = {'event': event}
    if frame['after'].get('kind') == 'banishment_command':
        from services.combat_banishment_return_command_service import validate_return_command
        command = validate_return_command(combat, frame['after'])
        command.pop('child_receipts', None)
        command['waiting_placement'] = bool(command.get('waiting_placement'))
        result['command'] = command
    return result
