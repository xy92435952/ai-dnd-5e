"""A reaction hit pushes after its damage, returning to its exact movement parent."""
from copy import deepcopy

from fastapi import HTTPException

from models import GameLog
from services.combat_movement_frame_service import movement_frame, save_movement_frame
from services.combat_turn_state_service import get_turn_state, save_turn_state

FRAME = 'pending_movement_push'


def _store(combat, actor_id, pending):
    state = get_turn_state(combat, actor_id)
    state.pop(FRAME, None)
    if pending:
        state[FRAME] = deepcopy(pending)
    save_turn_state(combat, actor_id, state)


def sync_push_parent_positions(combat, pending):
    """Only a validated child may update positions used by parent guards."""
    origin = pending['attack_origin']
    owner, depth = origin['movement_owner_id'], origin['movement_depth']
    target_id = str(pending['target_id'])
    while True:
        parent = movement_frame(combat, owner, depth)
        if parent is None:
            # A running movement consumes its paused frame before executing;
            # its caller records the new position if this child pauses again.
            break
        if owner in combat.entity_positions:
            parent['origin'] = deepcopy(combat.entity_positions[owner])
        for trigger in parent.get('ready_triggers') or []:
            if trigger['target_id'] == target_id:
                trigger['displaced_to'] = deepcopy(combat.entity_positions.get(target_id))
        save_movement_frame(combat, owner, parent)
        source = parent.get('source') or {}
        if source.get('kind') not in {'ready', 'movement_hit'}:
            break
        owner, depth = source['parent_owner_id'], source['parent_depth']


def attach_push_result(combat, pending, effect):
    origin = pending['attack_origin']
    parent = movement_frame(combat, origin['movement_owner_id'], origin['movement_depth'])
    entries = (parent.get('ready_actions', []) if parent['phase'] == 'ready'
        else [item['result'] for item in parent.get('opportunities', [])])
    for entry in entries:
        if str(entry.get('actor_id')) == str(pending['maneuver']['source_id']):
            entry['maneuver_effect'] = deepcopy(effect)
            if effect.get('to') != effect.get('from') and effect.get('distance_ft'):
                if parent['phase'] != 'ready':
                    entry['movement_stop'] = {'reason': 'displaced', 'to': deepcopy(effect['to'])}
            states = [item for item in effect.get('target_results', []) if item.get('target_id') == pending['target_id']]
            if states:
                entry['target_state'] = deepcopy(states[-1])
                entry['target_new_hp'] = states[-1].get('hp_current')
    save_movement_frame(combat, origin['movement_owner_id'], parent)


async def _start(db, session, combat, pending, *, enemies=None):
    from services.combat_movement_followup_absence_service import followup_absent, cancelled_effect
    actor_id = pending['maneuver']['source_id']
    if await followup_absent(db, session, combat, pending, actor_id, actor_id, pending['target_id']):
        return {**cancelled_effect('pushing'), 'distance_ft': 0, 'pending_movement': False,
            'requested_distance_ft': pending['maneuver']['distance_ft'],
            'save': deepcopy(pending['maneuver']['save_result']), 'target_results': [],
            'hazards': [], 'ready_action_results': []}, None
    from services.combat_pushing_service import apply_pushing
    live_enemies = (session.game_state or {}).get('enemies', [])
    if enemies is None:
        enemies = list(live_enemies)
    else:
        enemies[:] = live_enemies
    effect = await apply_pushing(db, session=session, combat=combat, pending=pending,
        enemies=enemies, target_state={'target_id': pending['target_id']})
    child = movement_frame(combat, pending['target_id'], pending['attack_origin']['movement_depth'] + 1)
    prompt = deepcopy(child['prompt']) if child else None
    return effect, prompt


async def start_movement_push(db, *, session, combat, actor, pending, waiting_primary=False, enemies=None):
    if ((pending or {}).get('maneuver') or {}).get('name') != 'pushing':
        return None, None
    if waiting_primary:
        _store(combat, actor.id, pending)
        return None, None
    return await _start(db, session, combat, deepcopy(pending), enemies=enemies)


async def resume_movement_pushes(db, *, session, combat, owner_id):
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
        _store(combat, actor_id, None)
        effect, _ = await _start(db, session, combat, pending)
        attach_push_result(combat, pending, effect)


async def resume_reaction_push_hazard(db, *, session, combat, character, req, continuation, save):
    from services.combat_hazard_absence_service import hazard_position_matches
    from services.combat_hazard_concentration_service import apply_hazard_with_concentration, refresh_hazard_receipts
    from services.combat_hazard_decision_service import hazard_choice_response
    from services.combat_hazard_service import hazard_result_to_log_text
    owner, depth = continuation['movement_owner_id'], continuation['movement_depth']
    frame = movement_frame(combat, owner, depth) or {}
    pending, progress = frame.get('pending') or {}, frame.get('progress') or {}
    if (frame.get('kind') != 'pushing' or (frame.get('source') or {}).get('kind') != 'movement_hit'
            or pending.get('pending_attack_id') != continuation.get('pending_attack_id')
            or pending.get('target_id') != str(character.id) or progress.get('phase') != 'hazard'
            or progress.get('cursor') != continuation.get('cursor')
            or req.target_id not in {None, str(character.id)} or req.pending_spell_id
            or not hazard_position_matches(combat, character, continuation)
            or progress.get('position') != continuation['position']):
        raise HTTPException(409, '推离的原攻击、危险格或进度已经改变，请刷新。')
    hazard, prompt = await apply_hazard_with_concentration(db, session=session, combat=combat,
        character=character, continuation=continuation, save=save, req=req)
    if not prompt:
        progress['result']['hazards'].append(deepcopy(hazard))
        progress['phase'] = 'ready'
        save_movement_frame(combat, owner, frame)
        db.add(GameLog(session_id=session.id, role='system', log_type='combat',
            content=hazard_result_to_log_text(hazard), dice_result={'hazard': hazard}))
    response = hazard_choice_response(character, req, hazard, save, hazard_result_to_log_text(hazard),
        prompt=prompt, concentration=bool(continuation.get('completed_hazard')),
        control_damage='hazard_control_checkpoint' in continuation)
    refresh_hazard_receipts(session, combat, continuation, response)
    return response
