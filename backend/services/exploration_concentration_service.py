"""Close concentration after an exploration consequence has actually applied."""
from copy import deepcopy
from types import SimpleNamespace
from uuid import uuid4

from services.combat_concentration_end_service import end_concentration_for_character
from services.dnd_rules import is_incapacitated


async def end_incapacitated_concentration(db, session, character, *, result=None):
    if not character.concentration or not is_incapacitated(character):
        return
    await end_concentration_for_character(db, session, character, reason='incapacitated')
    if result is not None:
        # Trap replies were assembled by the synchronous rules before cleanup.
        result['target_state'] = {
            **(result.get('target_state') or {}),
            'concentration': None,
            'conditions': list(character.conditions or []),
            'condition_durations': dict(character.condition_durations or {}),
        }


def concentration_dice(log):
    result = deepcopy(log.dice_result)
    return {**result, 'label': f'{result["spell_name"]} 专注豁免', 'raw': result['d20'],
        'against': result['dc'], 'outcome': '已取消' if result.get('cancelled') else '失败' if result['broke'] else '成功'}


async def _finish_check(db, session, character, check):
    from services.combat_concentration_service import finish_concentration_check
    log = finish_concentration_check(character, check, str(session.id))
    log.dice_result = {**log.dice_result, 'damage_applied': check['damage_applied']}
    if log.dice_result.get('broke'):
        from services.combat_concentration_effect_service import clear_concentration_effects_for_caster
        from services.combat_ready_spell_concentration_service import clear_ready_spell_for_lost_concentration
        await clear_concentration_effects_for_caster(db, session, character.id, spell_name=check['spell_name'])
        await clear_ready_spell_for_lost_concentration(db, session, character,
            concentration_spell_name=check['spell_name'], reason='concentration_lost', add_log=False)
    return log


async def check_exploration_damage(db, session, character, damage, *, actor_user_id=None):
    """Damage is already applied, including temporary/form HP; never pay it here."""
    await end_incapacitated_concentration(db, session, character)
    if not character.concentration or damage <= 0:
        return None, None
    from services.combat_condition_service import check_concentration
    from services.dnd_rules import get_effective_derived
    from services.concentration_identity_service import bind_concentration_check
    from services.indomitable_service import maybe_auto_reroll_save, can_reroll_save, build_indomitable_prompt
    from services.character_control_service import is_ai_controlled, character_operator
    check = check_concentration({'concentration': character.concentration,
        'derived': get_effective_derived(character), 'proficient_saves': character.proficient_saves or [],
        'conditions': character.conditions or [], 'condition_durations': character.condition_durations or {},
        'hp_current': character.hp_current, 'death_saves': character.death_saves}, damage)
    bind_concentration_check(character, check)
    check['damage_applied'] = damage
    check['roll_result'] = maybe_auto_reroll_save(character, check['roll_result'], session=session)
    check['broke'] = not check['roll_result']['success']
    if not is_ai_controlled(session, character) and can_reroll_save(character, check['roll_result']):
        from services.exploration_reaction_service import persist_pending_exploration_reaction, project_exploration_reaction_prompt
        common = build_indomitable_prompt(character, SimpleNamespace(id='exploration'), check['roll_result'],
            context=f'【{check["spell_name"]}】受伤后的专注豁免', continuation='exploration_concentration')
        prompt = {key: value for key, value in common.items() if key not in {'combat_id', 'pending_reaction_id'}}
        operator = await character_operator(db, session, character)
        prompt.update(id=f'explore:concentration:{uuid4()}', type='indomitable', save_kind='concentration',
            resolution_stage='after_damage', damage_applied=damage, spell_name=check['spell_name'],
            reactor_user_id=operator, reactor_character_name=character.name,
            target_character_id=str(character.id), target_character_name=character.name,
            trigger_actor_user_id=actor_user_id, can_decline=True, _concentration_check=deepcopy(check))
        persist_pending_exploration_reaction(session, prompt)
        return project_exploration_reaction_prompt(prompt, viewer_user_id=operator, viewer_character_id=str(character.id)), None
    return None, await _finish_check(db, session, character, check)


async def resolve_exploration_concentration(db, session, character, pending, req):
    from services.concentration_identity_service import saved_concentration_replaced
    from services.exploration_reaction_service import clear_pending_exploration_reaction
    from services.combat_concentration_service import cancelled_concentration_check
    from services.indomitable_service import reroll_failed_save
    if req.reaction_type not in {'indomitable', 'decline'} or req.prompt_id != pending['id']:
        raise ValueError('请按原专注豁免选择不屈或保留结果。')
    check = deepcopy(pending['_concentration_check'])
    if character.concentration != check['spell_name'] or saved_concentration_replaced(character, check):
        log = cancelled_concentration_check(character, check, session.id, 'concentration_replaced')
        log.dice_result = {**log.dice_result, 'damage_applied': check['damage_applied']}
    else:
        if req.reaction_type == 'indomitable':
            check['roll_result'] = reroll_failed_save(character, check['roll_result'], reroll_die=req.indomitable_die)
        check['broke'] = not check['roll_result']['success']
        log = await _finish_check(db, session, character, check)
    clear_pending_exploration_reaction(session)
    return log
