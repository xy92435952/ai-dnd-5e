"""Optional Fighter save rerolls before a saved exploration trap takes effect."""
from copy import deepcopy
from types import SimpleNamespace
from uuid import uuid4

from services.character_control_service import is_ai_controlled, character_operator
from services.indomitable_service import can_reroll_save, reroll_failed_save, build_indomitable_prompt
from services.exploration_rules_service import apply_trap_resolution_to_target
from services.exploration_reaction_service import (
    persist_pending_exploration_reaction, clear_pending_exploration_reaction,
    maybe_create_feather_fall_prompt, project_exploration_reaction_prompt,
)


def with_trap_save(resolution, save):
    result = deepcopy(resolution)
    saved = bool(save['success'])
    result.update(save=save, saved=saved,
        final_damage=(result['rolled_damage'] // 2 if result['half_on_save'] else 0) if saved else result['rolled_damage'],
        conditions_applied=[] if saved else result['conditions_applied'])
    return result


def prepare_exploration_save(session, target, resolution):
    if not session.combat_active and is_ai_controlled(session, target) and can_reroll_save(target, resolution['save']):
        return with_trap_save(resolution, reroll_failed_save(target, resolution['save']))
    return resolution


def maybe_create_indomitable_prompt(*, session, target, trap, resolution, operator_user_ids=None, trigger_actor_user_id=None):
    if session.combat_active or is_ai_controlled(session, target) or not can_reroll_save(target, resolution['save']):
        return None
    from services.gameplay_domain import controller_for
    operator = operator_user_ids.get(str(target.id)) if operator_user_ids is not None else controller_for(session, target).user_id
    common = build_indomitable_prompt(target, SimpleNamespace(id='exploration'), resolution['save'],
        context=f'{resolution["name"]}豁免', continuation='exploration_trap')
    prompt = {key: value for key, value in common.items() if key not in {'combat_id', 'pending_reaction_id'}}
    prompt.update(id=f'explore:indomitable:{uuid4()}', type='indomitable',
        reactor_user_id=operator, reactor_character_name=target.name,
        target_character_id=str(target.id), target_character_name=target.name,
        trap_id=resolution['trap_id'], trap_name=resolution['name'], trap=deepcopy(trap),
        trap_resolution=deepcopy(resolution), trigger_actor_user_id=trigger_actor_user_id, can_decline=True)
    persist_pending_exploration_reaction(session, prompt)
    return project_exploration_reaction_prompt(prompt, viewer_character_id=str(target.id), viewer_user_id=operator)


async def resolve_exploration_indomitable(db, *, session, target, pending, req):
    if req.reaction_type not in {'indomitable', 'decline'} or req.prompt_id != pending['id']:
        raise ValueError('请按当前探索豁免提示选择不屈或保留原结果。')
    resolution = deepcopy(pending['trap_resolution'])
    if req.reaction_type == 'indomitable':
        resolution = with_trap_save(resolution,
            reroll_failed_save(target, resolution['save'], reroll_die=req.indomitable_die))
    clear_pending_exploration_reaction(session)
    from services.character_roster import CharacterRoster
    party = await CharacterRoster(db, session).party()
    operators = {str(c.id): await character_operator(db, session, c) for c in party}
    next_prompt = maybe_create_feather_fall_prompt(session=session, trap=pending['trap'], target=target,
        characters=party, trigger_actor_user_id=pending.get('trigger_actor_user_id'),
        operator_user_ids=operators, resolution=resolution)
    if next_prompt:
        return {**resolution, 'mutates_hp': False, 'next_prompt': next_prompt}
    return apply_trap_resolution_to_target(resolution, target, trap=pending['trap'])
