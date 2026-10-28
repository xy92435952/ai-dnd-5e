"""Restore an active weapon's paid push after actual arrival consequences."""
from copy import deepcopy


def active_push_return_due(combat, pending):
    from services.combat_banishment_return_hazard_service import has_unfinished_returns
    # AI and attacks embedded in movement have different owning continuations.
    return not pending.get('attack_origin') and has_unfinished_returns(combat)


def pushing_return_fields(root):
    if (root.get('maneuver_effect') or {}).get('name') != 'pushing':
        return {}
    return {key: deepcopy(root.get(key)) for key in ('maneuver_effect', 'target_results',
        'pending_pushing', 'pending_concentration', 'pending_retaliation', 'pending_after_damage')}


async def resume_return_push(db, session, combat, frame):
    from services.combat_active_aftermath_service import aftermath_prompts
    from services.combat_pushing_hazard_service import advance_saved_push
    from services.combat_banishment_return_hazard_service import has_unfinished_returns
    from services.combat_turn_start_hazard_service import _begin_return_consequences
    aftermath = frame['attack_aftermath']
    while aftermath.get('pushing'):
        await advance_saved_push(db, session=session, combat=combat, frame=aftermath, root=frame['response'])
        prompts = await aftermath_prompts(db, combat, frame['actor_id'], frame['attack_pending']['pending_attack_id'])
        if prompts:
            return prompts[0], True
        if has_unfinished_returns(combat):
            prompt = await _begin_return_consequences(db, session=session, combat=combat,
                owner_id=frame['turn']['actor_id'], after={'kind': 'banishment_command', 'command_id': frame['id']})
            if prompt:
                return prompt, False
        else:
            break
    return None, False
