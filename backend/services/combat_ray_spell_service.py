"""Ordered, durable attacks belonging to one paid Scorching Ray cast."""
from copy import deepcopy

from fastapi import HTTPException


def is_ray_spell(spell):
    return spell.get('name_en') == 'Scorching Ray'


def _current_ray_sequence(pending, target_id):
    sequence = pending.get('ray_sequence') or {}
    targets = sequence.get('targets') or []
    index = sequence.get('index')
    if (type(index) is int and 0 <= index < len(targets)
            and pending.get('target_ids') == [target_id] and targets[index] == target_id):
        return sequence
    return {}


def is_focused_ray_target(pending, target_id):
    sequence = _current_ray_sequence(pending, target_id)
    return bool(sequence and sequence.get('targeting') != 'sequential'
        and all(identity == target_id for identity in sequence['targets']))


def is_selected_ready_ray(pending, target_id):
    sequence = _current_ray_sequence(pending, target_id)
    selected = sequence.get('selected_index')
    return sequence.get('targeting') == 'sequential' and type(selected) is int and selected == sequence['index']


def active_ray_shield_index(pending, target_id):
    """Identify the current paid attack before any damage for that ray."""
    sequence = _current_ray_sequence(pending, target_id)
    checkpoint = pending.get('ray_damage') or {}
    if (not sequence or sequence.get('stopped') or len(sequence.get('results') or []) != sequence['index']
            or not pending.get('cast_costs_paid') or not pending.get('slot_already_consumed')
            or checkpoint.get('rolled') or checkpoint.get('application')):
        return None
    targeting = sequence.get('targeting')
    if targeting in {None, 'planned'} or is_selected_ready_ray(pending, target_id):
        return sequence['index'] + 1
    return None


def active_ray_absorb_index(pending, target_id, checkpoint):
    """Identify the current real ray whose damage has been rolled but not applied."""
    sequence = _current_ray_sequence(pending, target_id)
    if (not sequence or sequence.get('stopped') or len(sequence.get('results') or []) != sequence['index']
            or not pending.get('cast_costs_paid') or not pending.get('slot_already_consumed')
            or not checkpoint.get('rolled') or checkpoint.get('application')):
        return None
    if sequence.get('targeting') in {None, 'planned'} or is_selected_ready_ray(pending, target_id):
        return sequence['index'] + 1
    return None


def has_paid_ray_defense(pending):
    from services.enemy_spell_shield_counterspell_service import EFFECTS, ABSORB_EFFECTS
    return any(type(effect.get('ray_index')) is int
        for key in (EFFECTS, ABSORB_EFFECTS) for effect in pending.get(key, []))


def remember_ray_choice(sequence, receipt):
    identity = receipt.get('key') or f"reaction:{receipt['pending_reaction_id']}"
    existing = next((item for item in sequence['reactions']
        if (item.get('key') or f"reaction:{item['pending_reaction_id']}") == identity), None)
    if existing is None:
        sequence['reactions'].append(receipt)
        return True
    existing.update(receipt)
    return False


def ray_interrupted(caster, sequence, checkpoint, attack_roll=None, *, combat=None, caster_id=None):
    # A previously applied ray finishes its reactions even if the source falls.
    if checkpoint.get('application') or not sequence['results']:
        return False
    from services.combat_action_rules_service import action_blocking_reasons, is_slowed, slow_attack_spent
    from services.combat_banishment_service import is_banished
    if is_banished(caster) and attack_roll:
        return False  # Preserve this saved attack as a cancelled ray before stopping.
    hp = caster.get('hp_current', 0) if isinstance(caster, dict) else caster.hp_current
    if hp <= 0 or action_blocking_reasons(caster):
        sequence['interrupted'] = {'reason': 'caster_absent' if is_banished(caster) else 'caster_incapacitated',
            'remaining_rays': len(sequence['targets']) - sequence['index']}
        return True
    from services.combat_reaction_spell_timing_service import is_own_turn
    from services.combat_turn_state_service import get_turn_state
    if (not attack_roll and is_slowed(caster) and is_own_turn(combat, caster_id)
            and slow_attack_spent(get_turn_state(combat, caster_id))):
        sequence['interrupted'] = {'reason': 'slow_attack_limit',
            'remaining_rays': len(sequence['targets']) - sequence['index']}
        return True
    return False


def ray_interruption_summary(interruption):
    reasons = {'caster_absent': '施法者已离场', 'caster_incapacitated': '施法者失去行动能力',
        'slow_attack_limit': '迟缓限制本回合只能攻击一次'}
    return f"；{reasons[interruption['reason']]}，剩余{interruption['remaining_rays']}束停止。"


def ray_target_results(results):
    """Latest HP/conditions, with total damage from this cast for each target."""
    targets = {}
    for ray in results:
        if ray.get('target_state'):
            key = ray['target_id']
            total = targets.get(key, {}).get('damage', 0) + ray['damage']
            targets[key] = {**deepcopy(ray['target_state']), 'damage': total}
    return list(targets.values())


def retain_cancelled_ready_ray_results(result, sequence):
    """Keep completed rays in the receipt when the next paid defense cancels."""
    from services.combat_ray_absence_service import ray_summary

    rays = deepcopy(sequence['results'])
    targets = ray_target_results(rays)
    damage = sum(ray['damage'] for ray in rays)
    result.damage = damage
    result.target_results = targets
    if targets:
        result.target_state = targets[-1]
        result.target_new_hp = result.target_state['new_hp']
    summary = '；'.join([*(ray_summary(ray) for ray in rays), '参与者已离场，剩余射线未造成伤害。'])
    result.dice_detail.update(rays=rays, total=damage, damage=damage, mechanical_summary=summary)
    result.log_dice_result.update(rays=deepcopy(rays), damage=damage, target_results=deepcopy(targets))


def ray_targets(spell, level, targets):
    if not is_ray_spell(spell):
        return None
    if type(level) is not int or not 2 <= level <= 9:
        raise HTTPException(400, '灼热射线需要 2–9 环法术位。')
    count = level + 1
    if len(targets) == 1:
        return list(targets) * count
    if len(targets) != count:
        raise HTTPException(400, f'请按顺序为全部 {count} 束射线选择目标，或选择一个集火目标。')
    return list(targets)


async def validate_ray_targets(db, *, caster, caster_id, session, combat, enemies, targets,
                               check_casting=True, omit_verbal_somatic=False):
    from services.combat_presence_service import require_present
    require_present(caster)
    from services.combat_core_spell_service import resolve_target, field, sight_blocked
    from services.weapon_bond_service import plane_of
    from services.combat_spell_target_service import validate_spell_range
    from services.combat_charmed_service import is_charmed_by_target, CHARMED_HARMFUL_SPELL_ERROR
    if check_casting and not omit_verbal_somatic and 'silenced' in (field(caster, 'conditions', []) or []):
        raise HTTPException(400, '灼热射线需要言语成分，沉默中无法施放。')
    positions = dict(combat.entity_positions or {}) if combat else {}
    validate_spell_range(target_ids=targets, positions=positions, caster_id=caster_id, spell_range_ft=24)
    for target_id in dict.fromkeys(targets):
        if is_charmed_by_target(field(caster, 'conditions', []), field(caster, 'condition_durations', {}), target_id):
            raise HTTPException(400, CHARMED_HARMFUL_SPELL_ERROR)
        target = await resolve_target(db, enemies, target_id)
        if target is None or not isinstance(target, dict) and str(target.session_id) != str(session.id):
            raise HTTPException(400, '射线目标已不在战场。')
        require_present(target)
        if ('dead' in (field(target, 'conditions', []) or [])
                or int((field(target, 'death_saves', {}) or {}).get('failures', 0)) >= 3
                or isinstance(target, dict) and field(target, 'hp_current', 0) <= 0):
            raise HTTPException(400, '不能将射线分配给已经死亡的目标。')
        origin, point = positions.get(str(caster_id)), positions.get(str(target_id))
        if not origin or not point or sight_blocked(combat.grid_data or {}, origin, point):
            raise HTTPException(400, '射线目标需要在战场内，且没有实体障碍完全挡住。')
        if plane_of(caster, session) != plane_of(target, session):
            raise HTTPException(400, '射线目标必须位于同一位面。')


async def confirm_ray_spell(db, **kwargs):
    from services.combat_spell_confirm_service import confirm_pending_spell, finish_pending_spell, ConfirmedSpellResult
    from services.combat_spell_prepare_service import roll_spell_attack
    from services.combat_spell_application_service import SpellApplicationResult
    from services.combat_turn_state_service import get_turn_state, save_turn_state

    pending, spell = kwargs['pending'], kwargs['spell']
    session, combat, caster = kwargs['session'], kwargs['combat_obj'], kwargs['caster']
    seq = pending.get('ray_sequence')
    origin = kwargs.get('save_origin') or (pending.get('hit_resolution') or {}).get('origin')
    if not seq or not origin or origin.get('source') not in {'spell_confirm', 'ready_spell'}:
        raise HTTPException(400, '灼热射线需要完整的逐束施法流程。')
    if not pending.get('cast_costs_paid'):
        await validate_ray_targets(db, caster=caster, caster_id=kwargs['caster_entity_id'],
            session=session, combat=combat, enemies=kwargs['enemies'], targets=seq['targets'],
            omit_verbal_somatic=pending.get('metamagic') == 'subtle')
    kwargs['save_origin'] = origin
    targets, results = seq['targets'], seq['results']
    while seq['index'] < len(targets) and not seq.get('stopped'):
        if ray_interrupted(caster, seq, pending.get('ray_damage') or {}, pending.get('attack_roll'),
                combat=combat, caster_id=kwargs['caster_entity_id']):
            break
        index = seq['index']
        from services.combat_ray_target_service import stage_ray_target_choice
        await stage_ray_target_choice(db, session=session, combat=combat, caster=caster,
            pending=pending, spell=spell)
        target_id = targets[index]
        pending['target_ids'] = [target_id]
        from services.combat_ray_absence_service import absent_ray_application
        application = await absent_ray_application(db, session=session, caster=caster, target_id=target_id,
            checkpoint=pending.get('ray_damage') or {}, enemies=kwargs['enemies'])
        casting_unresolved = pending.get('attack_roll_deferred') and not pending.get('counterspell_checked') and index == 0
        if pending.get('attack_roll') is None and application is None and not casting_unresolved:
            # Costs remain paid, but a new ray has not passed its Shield window.
            pending.pop('hit_resolution', None)
            pending['attack_roll'] = await roll_spell_attack(db, combat_obj=combat,
                session=session, caster=caster, caster_id=kwargs['caster_entity_id'],
                spell=spell, target_id=target_id, enemies=kwargs['enemies'])
            pending.update(hit=pending['attack_roll']['hit'], is_crit=pending['attack_roll']['is_crit'])
        # The ordinary single-hit path stages Shield with this entire sequence.
        # No next ray is rolled until the previous ray has applied its damage.
        if (pending.get('ray_damage') or {}).get('application'):
            from services.combat_ray_concentration_service import resume_applied_character_ray
            application = await resume_applied_character_ray(db, session=session, combat=combat,
                caster=caster, pending=pending, spell=spell)
        elif application is None:
            application = await confirm_pending_spell(db, **kwargs, defer_cast_completion=True)
        if isinstance(application, ConfirmedSpellResult):
            return application  # Existing saved-proposal cancellation, before new payment.
        for log in application.concentration_logs:
            db.add(log)
        # Misses still publish Shield/slot changes and the target's latest state.
        if application.target_state is None:
            from models import Character
            from services.combat_temporary_hp_service import build_character_target_state
            from services.combat_enemy_damage_service import enemy_target_state
            target = await db.get(Character, target_id)
            if target:
                application.target_state = {**build_character_target_state(target),
                    'target_id': target_id, 'target_name': target.name, 'new_hp': target.hp_current,
                    'spell_slots': dict(target.spell_slots or {}),
                    'condition_durations': dict(target.condition_durations or {}), 'damage': 0}
            else:
                enemies = (session.game_state or {}).get('enemies', kwargs['enemies'])
                enemy = next((e for e in enemies if e.get('id') == target_id), None)
                if enemy is not None:
                    application.target_state = {**enemy_target_state(enemy), 'damage': 0}
        results.append({'index': index + 1, 'target_id': target_id,
            'attack_roll': deepcopy(pending.get('attack_roll') or {}),
            'damage': (application.target_state or {}).get('damage', 0),
            'raw_damage': application.result_damage, 'dice_detail': deepcopy(application.dice_detail),
            'target_state': deepcopy(application.target_state)})
        seq['index'] += 1
        pending.pop('ray_damage', None)
        pending.pop('pending_concentration', None)
        pending.pop('pending_after_damage', None)
        pending.pop('hit_resolution', None)
        pending.pop('attack_roll', None)
        kwargs['state'] = session.game_state or {}
        kwargs['enemies'] = list(kwargs['state'].get('enemies', []))
        if origin['source'] == 'spell_confirm':
            state = get_turn_state(combat, caster.id)
            state['pending_spell'] = deepcopy(pending)
            save_turn_state(combat, caster.id, state)
        from services.combat_banishment_return_ray_service import stage_ray_returns
        await stage_ray_returns(db, session=session, combat=combat, caster=caster,
            pending=pending, spell=spell, origin=origin)

    latest = {r['target_id']: r for r in ray_target_results(results)}
    from services.combat_ray_absence_service import ray_summary
    summary = '；'.join(ray_summary(r) for r in results)
    if seq.get('interrupted'):
        summary += ray_interruption_summary(seq['interrupted'])
    elif seq.get('stopped'):
        summary += f"；主动停止剩余{len(targets) - seq['index']}束射线，法术位不返还。"
    application = SpellApplicationResult(result_damage=sum(r['raw_damage'] for r in results),
        dice_detail={'rays': deepcopy(results), 'total': sum(r['raw_damage'] for r in results),
            'mechanical_summary': summary, **({'interrupted': seq['interrupted']} if seq.get('interrupted') else {})},
        target_state=latest.get(results[-1]['target_id']),
        target_new_hp=(latest.get(results[-1]['target_id']) or {}).get('new_hp'))
    final = await finish_pending_spell(db, session_id=kwargs['session_id'], session=session,
        combat_obj=combat, caster=caster, caster_entity_id=kwargs['caster_entity_id'],
        pending=pending, spell=spell, spell_application=application, enemies=kwargs['enemies'],
        new_slots=dict(caster.spell_slots or {}),
        complete_pending_spell_func=kwargs['complete_pending_spell_func'],
        roll_dice_func=kwargs['roll_dice_func'], roll_wild_magic_surge_func=kwargs['roll_wild_magic_surge_func'],
        check_combat_outcome_func=kwargs['check_combat_outcome_func'])
    final.target_results = list(latest.values())
    final.log_dice_result['rays'] = deepcopy(results)
    final.log_dice_result['target_results'] = deepcopy(final.target_results)
    if origin['source'] == 'ready_spell':
        final.damage = sum(r['damage'] for r in results)
        final.log_dice_result['damage'] = final.damage
    return final


async def resume_ray_reaction(db, *, session, combat, caster, character, pending, req, effect, cast_state):
    """Resolve one Shield decision, then continue the original cast/receipts."""
    from models import GameLog
    from services.combat_spell_confirm_service import confirm_pending_spell
    from services.combat_spell_hit_reaction_service import SpellHitPending
    from services.combat_confirmed_spell_response_service import build_confirmed_spell_response, build_waiting_spell_response
    from services.combat_command_service import remember_combat_response
    from services.combat_reaction_command_service import reaction_command_payload
    from services.combat_outcome_service import check_and_cleanup_combat_outcome
    from services.state_revision_service import commit_revisioned
    from api.combat._shared import _broadcast_combat

    origin = cast_state['origin']
    seq = pending['ray_sequence']
    new_choice = remember_ray_choice(seq, {'actor_id': str(character.id), 'key': f'reaction:{req.pending_reaction_id}',
        'payload': reaction_command_payload(req), 'pending_reaction_id': req.pending_reaction_id,
        'effect': deepcopy(effect), 'kind': req.reaction_type})
    from services.combat_spell_damage_choice_service import reaction_label
    label = ('放弃不屈，采用原专注豁免结果' if req.reaction_type == 'decline' and effect.get('concentration_check')
        else reaction_label(req.reaction_type))
    if effect.get('cancelled_action') == 'ray_spell':
        label = '结束已取消的射线，不消耗防御资源'
    if effect.get('ray_target_choice'):
        label = '停止剩余射线' if effect.get('stopped') else '选择下一束射线目标'
    if effect.get('counterspelled'):
        label += '但被反制'
    text = f"{character.name}{label}，继续结算第{seq['index'] + 1}束射线。"
    if new_choice:
        db.add(GameLog(session_id=session.id, role='system', content=text, log_type='combat',
            dice_result={'reaction_type': req.reaction_type, 'reaction_effect': deepcopy(effect)}))
    confirmed = None
    from services.combat_banishment_return_ray_service import RayReturnPending, decorate_ray_return, ray_return_event
    try:
        confirmed = await confirm_pending_spell(db, session_id=session.id, session=session, combat_obj=combat,
            caster=caster, caster_entity_id=str(caster.id), pending=pending, spell=cast_state['spell'],
            state=session.game_state or {}, enemies=list((session.game_state or {}).get('enemies', [])),
            damage_values=None, check_combat_outcome_func=check_and_cleanup_combat_outcome)
        caster_response, event = build_confirmed_spell_response(db, session=session, combat=combat,
            caster=caster, confirmed=confirmed)
        caster_response.update(pending_save=False, pending_defense=False, pending_concentration=False, pending_after_damage=False, reaction_prompt=None,
            pending_spell_id=pending['pending_spell_id'])
        from services.combat_banishment_return_spell_service import begin_spell_return
        caster_response, event = await begin_spell_return(db, session=session, combat=combat, caster=caster,
            origin=origin, response=caster_response, event=event)
    except SpellHitPending as waiting:
        caster_response, event = build_waiting_spell_response(session=session, combat=combat, caster=caster,
            pending=pending, prompt=waiting.prompt)
    except RayReturnPending as waiting:
        caster_response = waiting.response
        event = ray_return_event(caster, caster_response)
    caster_response = await decorate_ray_return(db, session, combat, pending, caster_response, prompt=event.reaction_prompt)
    if caster_response.get('return_spell'):
        event = ray_return_event(caster, caster_response)
    remember_combat_response(session, key=origin['receipt_key'], combat_id=str(combat.id),
        actor_id=str(caster.id), payload=origin['payload'], response=caster_response)
    answers = await sync_ray_choice_receipts(db, session=session, combat=combat, caster=caster,
        sequence=seq, response=caster_response, prompt=event.reaction_prompt)
    response = answers[f'reaction:{req.pending_reaction_id}']
    await commit_revisioned(db, session, session_changed=bool(caster_response.get('combat_over')), combat_changed=True)
    await _broadcast_combat(session, combat, event, db=db)
    return response


async def sync_ray_choice_receipts(db, *, session, combat, caster, sequence, response, prompt=None,
        retain_viewer_prompt=False):
    from models import Character
    from services.combat_command_service import remember_combat_response
    from services.combat_move_continuation_service import public_move_state
    from services.combat_turn_state_service import get_turn_state
    answers = {}
    caster_response = response
    for receipt in sequence['reactions']:
        reactor = await db.get(Character, receipt['actor_id'])
        slots = dict(reactor.spell_slots or {}) if reactor else {}
        resources = dict(reactor.class_resources or {}) if reactor else {}
        answer = {**caster_response, 'reaction_type': receipt['kind'],
            'pending_reaction_id': receipt['pending_reaction_id'], 'reaction_resolved': True,
            'reaction_effect': {**receipt['effect'], 'class_resources': resources},
            'remaining_slots': slots, 'class_resources': resources,
            'caster_turn_state': caster_response.get('turn_state'),
            '_caster_turn_state_owner_id': str(caster.id),
            'turn_state': public_move_state(get_turn_state(combat, receipt['actor_id'])),
            '_turn_state_owner_id': receipt['actor_id']}
        from services.combat_ray_concentration_service import concentration_response
        concentration_response(answer, receipt['effect'])
        if receipt.get('dice_roll'):
            answer['dice_roll'] = deepcopy(receipt['dice_roll'])
        if caster_response.get('action') == 'reaction_prompt' and not caster_response.get('return_spell'):
            # An area successor can belong to a second character of the same
            # operator. Its HTTP replay applies the current viewer policy.
            answer['reaction_prompt'] = prompt if retain_viewer_prompt or (prompt or {}).get('reactor_character_id') == receipt['actor_id'] else None
            answer['player_can_react'] = bool(answer['reaction_prompt'])
        remember_combat_response(session, key=receipt['key'], combat_id=str(combat.id),
            actor_id=receipt['actor_id'], payload=receipt['payload'], response=answer)
        answers[receipt['key']] = answer
    from services.combat_ray_aftermath_service import refresh_ray_aftermath_receipts
    await refresh_ray_aftermath_receipts(db, session, combat, sequence, caster_response)
    return answers
