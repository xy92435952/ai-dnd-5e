"""Return consequences between a paid active hit and its optional follow-ups.

The damage command stays the root; arrival children never rerun its damage,
defenses, attack cost, narration or after-damage events.
"""
from copy import deepcopy

from models import Character
from services.combat_banishment_return_hazard_service import has_unfinished_returns


RETURN_FIELDS = ('banishment_return', 'return_attack', 'pending_return_placement',
    'pending_save', 'pending_movement', 'awaiting_attack', 'reaction_prompt',
    'player_can_react', 'combat_over', 'outcome', 'combat', 'combat_revision', 'entity_positions', 'can_smite')


def return_attack_fields(root):
    if root.get('return_boss'):
        from services.combat_banishment_return_boss_service import boss_return_fields
        return boss_return_fields(root)
    if root.get('return_spell'):
        from services.combat_banishment_return_spell_service import spell_return_fields
        from services.combat_banishment_return_ai_service import ai_return_fields
        return {**spell_return_fields(root), **ai_return_fields(root)}
    if root.get('return_reaction_movement'):
        from services.combat_banishment_return_reaction_move_service import reaction_return_fields
        return reaction_return_fields(root)
    if root.get('return_movement'):
        return {**{field: deepcopy(root.get(field)) for field in RETURN_FIELDS if field not in {'return_attack', 'can_smite'}},
            'return_movement': True, 'pending_after_damage': bool(root.get('pending_after_damage')),
            'movement_result': deepcopy({key: value for key, value in root.items() if key != 'movement_result'})}
    if root.get('return_attack'):
        from services.combat_banishment_return_push_service import pushing_return_fields
        return {**{field: deepcopy(root.get(field)) for field in RETURN_FIELDS},
            'pending_after_damage': bool(root.get('pending_after_damage')), **pushing_return_fields(root)}
    if root.get('ai_return'):
        from services.combat_banishment_return_ai_service import ai_return_fields
        return {**{field: deepcopy(root.get(field)) for field in RETURN_FIELDS if field != 'return_attack'},
            **ai_return_fields(root)}
    return {}


async def begin_attack_return(db, *, session, combat, player, pending, response, aftermath=None):
    # The AI turn has its own post-attack advance. Its adapter is separate work.
    if (pending.get('attack_origin') or {}).get('kind') == 'ai_attack' or not has_unfinished_returns(combat):
        return response
    from services.combat_banishment_return_command_service import (
        start_return_command, save_command_frame, finish_return_command,
    )
    frame = start_return_command(combat, kind='active_attack', actor_id=str(player.id),
        key=f'damage:{pending["pending_attack_id"]}', payload={'pending_attack_id': pending['pending_attack_id']},
        response={**deepcopy(response), 'return_attack': True})
    frame['attack_pending'] = deepcopy(pending)
    from services.combat_active_aftermath_service import FRAME
    from services.combat_turn_state_service import get_turn_state
    frame['attack_aftermath'] = deepcopy(aftermath or get_turn_state(combat, str(player.id)).get(FRAME))
    frame['previous_returns'] = deepcopy(response.get('banishment_return') or {})
    from services.combat_banishment_return_nested_push_service import capture_push_nested_return
    await capture_push_nested_return(db, session, combat, frame)
    save_command_frame(combat, frame)
    return await finish_return_command(db, session=session, combat=combat)


async def finish_attack_return(db, *, session, combat, frame):
    from api.combat.attack_rolls import finish_attack_followups
    from services.combat_turn_start_hazard_service import _begin_return_consequences
    source = await db.get(Character, frame['actor_id'])
    from services.combat_active_aftermath_service import FRAME, waiting_flags
    from services.combat_active_after_damage_service import advance_after_events
    from services.combat_turn_state_service import get_turn_state, save_turn_state
    from services.combat_active_sweeping_service import sweep_result, attach_sweep
    from services.combat_banishment_return_command_service import save_command_frame
    aftermath = frame.get('attack_aftermath')
    if aftermath:
        # Finish the actual returns before offering retaliation or the next
        # sweep. Those later effects may now be impossible (dead/absent actor).
        root = frame['response']
        from services.combat_banishment_return_push_service import resume_return_push
        prompt, push_handoff = await resume_return_push(db, session, combat, frame)
        if prompt and not push_handoff:
            save_command_frame(combat, frame)
            return {}, prompt, False
        if not prompt:
            prompt = await advance_after_events(db, session, combat, source, aftermath, root)
        attach_sweep(root, await sweep_result(db, session, aftermath))
        state = get_turn_state(combat, source.id)
        if prompt:
            known = {row['key'] for row in aftermath['receipts']}
            aftermath['receipts'].extend(deepcopy(row) for row in frame.get('child_receipts', []) if row['key'] not in known)
            state[FRAME] = aftermath
            state['pending_attack'] = {**deepcopy(aftermath['pending']), **waiting_flags([prompt])}
            save_turn_state(combat, source.id, state)
            return {**waiting_flags([prompt]), 'pending_movement': bool(aftermath.get('pushing')),
                'combat_over': False, 'outcome': None,
                'reaction_prompt': prompt, 'can_smite': False}, prompt, True
        state.pop(FRAME, None)
        state.pop('pending_attack', None)
        save_turn_state(combat, source.id, state)
        frame['attack_aftermath'] = None
        root.update(**waiting_flags([]), pending_movement=False)
        save_command_frame(combat, frame)
    while True:
        followups = await finish_attack_followups(db, session=session, combat=combat,
            player=source, pending=frame['attack_pending'])
        if not has_unfinished_returns(combat):
            return followups, None, False
        # An automatic outcome may end another Banishment and create arrivals.
        # Re-evaluate victory/objectives only after those contacts and responses.
        prompt = await _begin_return_consequences(db, session=session, combat=combat,
            owner_id=frame['turn']['actor_id'], after={'kind': 'banishment_command', 'command_id': frame['id']})
        if prompt:
            return {}, prompt, False


async def refresh_attack_return_state(db, session, combat, response, actor_id):
    from services.combat_active_aftermath_service import live_target_state, public_state
    from services.concentration_identity_service import public_class_resources
    identity = (response.get('target_state') or {}).get('target_id') or response.get('target_id')
    target = next((enemy for enemy in (session.game_state or {}).get('enemies', [])
        if str(enemy.get('id')) == str(identity)), None)
    if target is None and identity:
        target = await db.get(Character, str(identity))
    if target is not None:
        response['target_state'] = {**(response.get('target_state') or {}), **live_target_state(target)}
        if 'target_new_hp' in response:
            response['target_new_hp'] = response['target_state']['hp_current']
    actor = await db.get(Character, actor_id)
    if actor:
        response['turn_state'] = public_state(combat, actor_id)
        if 'class_resources' in response:
            response['class_resources'] = public_class_resources(actor)
