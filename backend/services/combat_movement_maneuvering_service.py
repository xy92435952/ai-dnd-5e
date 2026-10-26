"""A reaction hit grants an ally movement under its original moving parent."""
from copy import deepcopy

from models import Character
from services.combat_movement_frame_service import movement_frame, save_movement_frame
from services.combat_turn_state_service import get_turn_state, save_turn_state

FRAME = 'pending_movement_maneuvering'


async def start_movement_maneuvering(db, *, session, combat, actor, pending, waiting_primary=False):
    if ((pending or {}).get('maneuver') or {}).get('name') != 'maneuvering':
        return None
    if waiting_primary:
        state = get_turn_state(combat, actor.id)
        state[FRAME] = deepcopy(pending)
        save_turn_state(combat, actor.id, state)
        return None
    from services.combat_maneuvering_service import offer_maneuver_movement
    from services.combat_movement_followup_absence_service import followup_absent, cancelled_effect
    if await followup_absent(db, session, combat, pending, actor.id, pending['maneuver']['beneficiary_id']):
        from services.combat_movement_followup_absence_service import attach_cancelled_followup
        attach_cancelled_followup(combat, pending, actor.id, {**cancelled_effect('maneuvering'),
            'beneficiary_id': pending['maneuver']['beneficiary_id'], 'pending_movement': False})
        return None
    return await offer_maneuver_movement(db, session=session, combat=combat, character=actor, pending=pending)


async def resume_movement_maneuvering(db, *, session, combat, owner_id):
    from services.combat_move_continuation_service import movement_waiting_prompt
    from services.combat_reaction_command_service import project_pending_reactions
    parent = movement_frame(combat, owner_id)
    if not parent or movement_waiting_prompt(await project_pending_reactions(db, combat), owner_id, combat=combat):
        return
    for actor_id in list(combat.turn_states or {}):
        pending = deepcopy(get_turn_state(combat, actor_id).get(FRAME))
        origin = (pending or {}).get('attack_origin') or {}
        if origin.get('movement_owner_id') != owner_id or origin.get('movement_depth') != parent.get('depth', 0):
            continue
        state = get_turn_state(combat, actor_id)
        state.pop(FRAME)
        save_turn_state(combat, actor_id, state)
        actor = await db.get(Character, actor_id)
        await start_movement_maneuvering(db, session=session, combat=combat, actor=actor, pending=pending)


def attach_maneuver_movement(combat, prompt, result):
    owner, depth = prompt['movement_owner_id'], prompt['movement_depth']
    parent = movement_frame(combat, owner, depth)
    entries = (parent.get('ready_actions', []) if parent['phase'] == 'ready'
        else [item['result'] for item in parent.get('opportunities', [])])
    for entry in entries:
        if str(entry.get('actor_id')) == prompt['source_id']:
            entry['maneuver_effect'] = {'name': 'maneuvering', 'beneficiary_id': prompt['reactor_character_id'],
                'pending_movement': result['pending_movement'], 'declined': result['reaction_effect'] is None,
                'movement': deepcopy(result['reaction_effect']), 'narration': result['narration']}
            if result.get('cancelled'):
                entry['maneuver_effect'].update(cancelled=True, cancellation_reason='participant_absent', declined=False)
    save_movement_frame(combat, owner, parent)
    # The validated movement can also carry or displace a parent participant.
    # Keep original trigger squares intact so stale triggers are skipped.
    if result['reaction_effect'] is not None:
        while parent:
            # A beneficiary can finish an already-granted move after the
            # original mover left the plane; do not recreate its position.
            if owner in combat.entity_positions:
                parent['origin'] = deepcopy(combat.entity_positions[owner])
            for trigger in parent.get('ready_triggers') or []:
                current = combat.entity_positions.get(trigger['target_id'])
                if current != trigger['to']:
                    trigger['displaced_to'] = deepcopy(current)
            save_movement_frame(combat, owner, parent)
            source = parent.get('source') or {}
            if source.get('kind') not in {'ready', 'movement_hit'}:
                break
            owner, depth = source['parent_owner_id'], source['parent_depth']
            parent = movement_frame(combat, owner, depth)
