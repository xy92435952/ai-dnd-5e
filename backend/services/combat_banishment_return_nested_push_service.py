"""Transfer the whole nested route between a paid push and its return command."""
from copy import deepcopy

from services.combat_command_service import combat_receipt, remember_combat_response


async def capture_push_nested_return(db, session, combat, frame):
    from services.combat_banishment_return_nested_move_service import capture_nested_return
    aftermath = frame.get('attack_aftermath') or {}
    if not aftermath.get('pushing'):
        return
    nested, receipts = await capture_nested_return(db, session, combat,
        str(aftermath['pending']['target_id']), root_kind='pushing')
    if not nested:
        return
    frame['nested_frames'] = nested
    frame['response']['pending_movement'] = True
    for item in receipts:
        record = combat_receipt(session, item['key'])
        if not item.get('actor_id') and record:
            item['actor_id'] = str(record.actor_character_id)
    # Keep these also after finish_attack_return has cleared attack_aftermath.
    frame['push_nested_receipts'] = list({item['key']: item for item in
        [*frame.get('push_nested_receipts', []), *aftermath.get('receipts', []), *receipts]}.values())
    aftermath['receipts'] = deepcopy(frame['push_nested_receipts'])


async def resume_push_nested_return(db, session, combat, frame):
    from services.combat_banishment_return_nested_move_service import resume_nested_return
    from services.combat_pushing_hazard_service import update_push_result
    from services.combat_movement_frame_service import movement_frame
    owner, parent, effect = await resume_nested_return(db, session, combat, frame, return_chain=True)
    frame.pop('nested_frames', None)
    aftermath = frame['attack_aftermath']
    update_push_result(combat, frame['response'], effect)
    if effect.get('pending_movement'):
        current = movement_frame(combat, owner, parent.get('depth', 0)) or parent
        aftermath['pushing'] = deepcopy(current['progress'])
    else:
        aftermath.pop('pushing', None)


async def sync_push_nested_receipts(db, session, combat, frame, response):
    from services.combat_banishment_return_attack_service import return_attack_fields
    for item in frame.get('push_nested_receipts', []):
        previous = combat_receipt(session, item['key'])
        if previous and previous.response:
            remember_combat_response(session, key=item['key'], combat_id=str(combat.id),
                actor_id=str(previous.actor_character_id), payload=item['payload'],
                response={**deepcopy(previous.response), **return_attack_fields(response)})
