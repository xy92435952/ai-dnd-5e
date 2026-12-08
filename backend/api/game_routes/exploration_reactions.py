from copy import deepcopy

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.ext.asyncio import AsyncSession

from api.deps import (
    assert_can_act,
    assert_session_access,
    char_brief,
    get_session_or_404,
    get_user_id,
)
from database import get_db
from models import Character, GameLog
from schemas.game_requests import ExplorationReactionRequest
from schemas.game_responses import PlayerActionResponse
from services.exploration_reaction_service import (
    pending_exploration_reaction,
    clear_pending_exploration_reaction,
    persist_pending_exploration_reaction,
    resolve_pending_exploration_reaction,
    user_can_answer_exploration_reaction,
)
from services.state_applicator import StateApplicator
from services.state_revision_service import commit_revisioned
from services.character_control_service import reconcile_pending_control
from services.gameplay_lock import serialized_gameplay_mutation
from services.gameplay_domain import read_gameplay_state, write_gameplay_state


router = APIRouter(prefix="/game", tags=["game"])


@router.post(
    "/sessions/{session_id}/exploration-reaction",
    response_model=PlayerActionResponse,
)
@serialized_gameplay_mutation
async def use_exploration_reaction(
    session_id: str,
    req: ExplorationReactionRequest,
    db: AsyncSession = Depends(get_db),
    user_id: str = Depends(get_user_id),
):
    return await resolve_exploration_reaction_locked(session_id, req, db, user_id)


async def resolve_exploration_reaction_locked(session_id, req, db, user_id, *, before_commit=None):
    session = await get_session_or_404(session_id, db)
    member = await assert_session_access(session, user_id, db)
    await reconcile_pending_control(db, session)
    cached = read_gameplay_state(session).adjudication.reactions.get(req.prompt_id or "")
    if cached:
        reactor = await db.get(Character, cached["character_id"])
        if not reactor:
            raise HTTPException(404, "反应角色不存在")
        await assert_can_act(session, user_id, reactor.id, db, require_current_turn=False, allow_incapacitated=True)
        if cached.get('automatic_counterspell'):
            raise HTTPException(409, '原反制已由当前托管完成，请刷新。')
        if (cached["reaction_type"] != req.reaction_type or cached.get('indomitable_die') != req.indomitable_die
                or cached.get('spell_slot_level') != req.spell_slot_level
                or cached.get('target_ids') != req.target_ids
                or ((req.target_id is not None or req.metamagic is not None or req.feather_fall_source is not None
                     or req.shield_source is not None or req.absorb_elements_source is not None)
                    and 'choice_payload' not in cached)
                or (req.character_id and req.character_id != reactor.id)
                or ('choice_payload' in cached and cached['choice_payload'] != req.model_dump())):
            raise HTTPException(409, "同一反应不能重复更改决定")
        response = _project_response(cached['response'], user_id, session)
        if prompt := response.get('exploration_reaction_prompt'):
            from services.exploration_reaction_service import refresh_exploration_spell_prompt
            response['exploration_reaction_prompt'] = await refresh_exploration_spell_prompt(db, session, prompt)
        return response
    pending = pending_exploration_reaction(session)
    if not pending:
        raise HTTPException(409, "No pending exploration reaction")
    if req.prompt_id and req.prompt_id != pending.get("id"):
        raise HTTPException(409, "反应提示已改变，请刷新后决定")

    controlled_character_id = (
        member.character_id
        if member and member.character_id
        else session.player_character_id
    )
    if not user_can_answer_exploration_reaction(
        pending,
        user_id=user_id,
        character_id=controlled_character_id,
        session=session,
    ):
        raise HTTPException(403, "Only the prompted character can answer this reaction")

    reactor_id = str(pending.get("reactor_character_id") or "")
    if req.character_id and str(req.character_id) != reactor_id:
        raise HTTPException(400, "Reaction character does not match the pending prompt")

    reactor = await db.get(Character, reactor_id)
    if pending.get('_world_return_feather_fall'):
        from services.world_banishment_return_fall import load_world_return_fall_target

        target = await load_world_return_fall_target(db, session, pending)
    else:
        target = await db.get(Character, str(pending.get("target_character_id") or ""))
    if not reactor or not target:
        raise HTTPException(404, "Pending reaction character no longer exists")

    await assert_can_act(
        session,
        user_id,
        reactor.id,
        db,
        require_current_turn=False,
        allow_incapacitated=req.reaction_type in {"decline", "indomitable"},
    )
    return await resolve_pending_exploration_choice(db, session, reactor, target, pending, req,
        user_id, before_commit=before_commit)


async def resolve_pending_exploration_choice(db, session, reactor, target, pending, req, user_id, *,
                                             before_commit=None, automatic=False):
    """Settle the authorized choice in its caller's transaction."""
    kind = pending.get('type', 'feather_fall')
    fall_counter = bool(pending.get('_exploration_feather_fall_counterspell'))
    from services.counterspell_cutting_words_service import CHECK_CHOICES
    if (req.target_id is not None and kind not in CHECK_CHOICES
            or req.reaction_type in CHECK_CHOICES and req.reaction_type != kind):
        raise HTTPException(409, '当前没有对应的反制检定选择。')
    if pending.get('_feather_fall_group'):
        from services.exploration_fall_group_service import resolve_feather_fall_group_reaction
        from services.feather_fall_service import FeatherFallError
        try:
            return await resolve_feather_fall_group_reaction(db, session, reactor, pending, req, user_id,
                before_commit=before_commit, automatic=automatic)
        except FeatherFallError as exc:
            raise HTTPException(409, str(exc)) from exc
    if pending.get('_world_return_feather_fall'):
        from services.world_banishment_return_fall import load_world_return_fall_target
        from services.world_banishment_return_reaction import resolve_world_return_reaction
        from services.feather_fall_service import FeatherFallError

        try:
            if automatic:
                target = await load_world_return_fall_target(db, session, pending)
            return await resolve_world_return_reaction(db, session, target, pending, req, user_id,
                before_commit=before_commit, reactor=reactor, automatic=automatic)
        except FeatherFallError as exc:
            raise HTTPException(409, str(exc)) from exc
    if req.target_ids is not None:
        raise HTTPException(409, '当前羽落术提示没有多目标选择。')
    if any(pending.get(marker) for marker in ('_exploration_sleep_counterspell',
            '_exploration_color_spray_counterspell', '_exploration_narrative_cantrip_counterspell')):
        from services.exploration_sleep_counterspell import resolve_area_counterspell
        return await resolve_area_counterspell(db, session, reactor, pending, req, user_id,
            before_commit=before_commit, automatic=automatic)
    if pending.get('_exploration_mage_armor_counterspell'):
        from services.exploration_mage_armor_counterspell import resolve_armor_counterspell
        return await resolve_armor_counterspell(db, session, reactor, pending, req, user_id,
            before_commit=before_commit, automatic=automatic)
    if pending.get('_world_absorb_counterspell'):
        from services.world_banishment_absorb_counterspell import resolve_counterspell_choice
        return await resolve_counterspell_choice(db, session, reactor, pending, req, user_id,
            before_commit=before_commit, automatic=automatic, defer_commit=automatic)
    if pending.get('_world_banishment_return'):
        from services.world_banishment_return_reaction import resolve_world_return_reaction
        try:
            return await resolve_world_return_reaction(db, session, target, pending, req, user_id,
                before_commit=before_commit)
        except ValueError as exc:
            raise HTTPException(409, str(exc)) from exc
    accept = req.reaction_type == kind
    is_concentration = pending.get('save_kind') == 'concentration'
    trap_counter = bool(pending.get('_exploration_trap_absorb_counterspell'))
    trap_absorb = trap_counter or bool(pending.get('_exploration_trap_absorb'))
    shield_counter = bool(pending.get('_exploration_trap_shield_counterspell'))
    trap_shield = shield_counter or bool(pending.get('_exploration_trap_shield'))
    trap_defense = trap_absorb or trap_shield
    from services.exploration_consequence_service import trap_absorb_action_receipt
    trap_action_receipt = trap_absorb_action_receipt(session, start=trap_defense, pending_id=pending['id'])
    landing_concentration = is_concentration and pending.get('_feather_fall_expiration')
    has_parent = landing_concentration and read_gameplay_state(session).adjudication.exploration_consequences is not None
    exit_origin = None
    narrative_exit = None
    narrative_receipt = None
    if landing_concentration:
        from services.feather_fall_expiration_service import require_feather_fall_expiration
        _, landing_batch, _ = require_feather_fall_expiration(session, pending)
        exit_origin = landing_batch.get('exit_origin')
        if exit_origin:
            _require_exit_landing_receipt(session, exit_origin, pending['id'])
        narrative_exit = landing_batch.get('narrative_exit')
        if narrative_exit:
            from services.exploration_consequence_service import require_narrative_exit_consequences
            require_narrative_exit_consequences(session, action_id=narrative_exit['action_id'], prompt_id=pending['id'])
            if origin := narrative_exit.get('receipt'):
                narrative_receipt = _require_narrative_landing_receipt(session, origin)
    single_fall_id = None
    try:
        if is_concentration:
            from services.exploration_concentration_service import resolve_exploration_concentration
            concentration_log = await resolve_exploration_concentration(db, session, target, pending, req)
            result = {'save': concentration_log.dice_result, 'target_state': {}}
        elif trap_absorb:
            result = await _resolve_trap_absorb(db, session, reactor, target, pending, req,
                user_id=user_id, counter=trap_counter, automatic=automatic)
        elif trap_shield:
            result = await _resolve_trap_shield(db, session, reactor, target, pending, req,
                user_id=user_id, counter=shield_counter, automatic=automatic)
        elif kind == 'indomitable':
            from services.exploration_indomitable_service import resolve_exploration_indomitable
            result = await resolve_exploration_indomitable(db, session=session, target=target, pending=pending, req=req)
        elif fall_counter or kind == 'feather_fall' and accept:
            result, target, single_fall_id = await _resolve_single_feather_fall(
                db, session, reactor, target, pending, req, counter=fall_counter, automatic=automatic)
        else:
            if req.reaction_type not in {'feather_fall', 'decline'}:
                raise ValueError('当前提示只能选择羽落术或放弃。')
            from services.spell_component_service import session_component_others
            result = resolve_pending_exploration_reaction(session=session, reactor=reactor, target=target, accept=accept,
                component_others=await session_component_others(db, session))
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc

    from services.exploration_concentration_service import end_incapacitated_concentration
    await end_incapacitated_concentration(db, session, target, result=result)

    applicator = StateApplicator(db)
    if is_concentration:
        from services.exploration_concentration_service import concentration_dice
        dice_display = [concentration_dice(concentration_log)]
        narrative = concentration_log.content
        next_prompt = None
        if landing_concentration:
            from services.feather_fall_expiration_service import resume_feather_fall_expirations
            try:
                advanced = await resume_feather_fall_expirations(db, session, pending,
                    actor_user_id=pending.get('trigger_actor_user_id'),
                    concentration_check=concentration_log.dice_result)
            except ValueError as exc:
                raise HTTPException(409, str(exc)) from exc
            next_prompt = advanced['exploration_reaction_prompt']
            if exit_origin:
                _refresh_exit_landing_receipt(session, exit_origin, pending['id'], advanced)
    else:
        attack_trap = trap_defense and 'attack' in result
        dice_display = (applicator._trap_attack_dice_display(result) if attack_trap
            else applicator._trap_dice_display(result))
        next_prompt = result.get('next_prompt')
        if not next_prompt:
            if attack_trap:
                applicator._record_trap_attack_state(session, result)
            else:
                applicator._record_trap_trigger_state(session, result)
        else:
            dice_display = dice_display[:1]  # The saved damage has not been applied yet.
        if trap_shield:
            effect = result['trap_shield_effect']
            if next_prompt:
                dice_display = []
                narrative = (f'{target.name}放弃护盾术，原攻击伤害等待吸收元素选择。'
                    if next_prompt.get('type') == 'absorb_elements'
                    else '原陷阱的攻击和伤害骰已保存，等待护盾术的反制结算。')
            else:
                choice = (f'{target.name}放弃护盾术' if effect.get('declined') else
                    f'{target.name}的护盾术生效' if effect.get('outcome') == 'resolved' else
                    f'{target.name}的护盾术未生效')
                narrative = (f'{choice}，挡下{result["name"]}的攻击。' if effect.get('blocked_attack')
                    else f'{choice}。{result["name"]}造成{result["final_damage"]}点伤害。')
        elif trap_absorb:
            if next_prompt:
                dice_display = []
                narrative = f'{result["name"]}的伤害已保存，等待吸收元素的反制结算。'
            else:
                effect = result['trap_absorb_effect']
                if effect.get('declined'):
                    choice = f'{target.name}放弃吸收元素'
                elif effect.get('outcome') == 'resolved':
                    choice = f'{target.name}施放{effect["slot_level"]}环吸收元素'
                else:
                    choice = f'{target.name}的吸收元素未生效'
                narrative = f'{choice}。{result["name"]}造成{result["final_damage"]}点伤害。'
        elif kind == 'indomitable':
            save = result['save']
            narrative = f'{target.name}{"使用不屈" if accept else "保留原豁免"}：{result["name"]}豁免总值{save["total"]}，{"成功" if save["success"] else "失败"}。'
            if next_prompt:
                narrative += ('陷阱伤害尚未结算，等待吸收元素选择。' if next_prompt.get('type') == 'absorb_elements'
                    else '坠落伤害尚未结算，等待羽落术选择。')
            else:
                narrative += f'结算{result["final_damage"]}点伤害。'
        else:
            narrative = _reaction_narrative(result, reactor_name=reactor.name, target_name=target.name, accepted=accept)
            if single_fall_id and next_prompt:
                dice_display = []
                narrative = '原坠落伤害已保存，等待羽落术的反制结算。'
            elif fall_counter:
                effect = result['feather_fall']
                narrative = (f"{effect['caster_name']}的羽落术未生效，"
                    f"{result['name']}对{target.name}造成{result['final_damage']}点坠落伤害。"
                    if effect.get('counterspelled') or effect.get('cancelled') else
                    f"{effect['caster_name']}的羽落术生效，防止{effect['damage_prevented']}点坠落伤害。")
    db.add(GameLog(
        session_id=session.id,
        role="system",
        content=narrative,
        log_type="narrative",
        dice_result=dice_display or None,
    ))

    if not is_concentration and not next_prompt:
        from services.exploration_concentration_service import check_exploration_damage, concentration_dice
        damage = (result.get('damage_application') or {}).get('damage', result.get('final_damage', 0))
        next_prompt, log = await check_exploration_damage(db, session, target, damage,
            actor_user_id=pending.get('trigger_actor_user_id'))
        if log:
            db.add(log)
            narrative += '\n\n' + log.content
            dice_display = [*dice_display, concentration_dice(log)]

    from services.exploration_consequence_service import continue_exploration_consequences
    continued = await continue_exploration_consequences(applicator, session,
        prompt_id=pending['id'], next_prompt=next_prompt)
    combat_triggered = bool(continued and continued.combat_triggered)
    if continued:
        next_prompt = continued.exploration_reaction_prompt
        if continued.narrative or continued.dice_display:
            db.add(GameLog(session_id=session.id, role='system',
                content=continued.narrative or '继续结算原探索行动的后续结果。',
                log_type='narrative', dice_result=continued.dice_display or None))
        narrative += continued.narrative
        dice_display = [*dice_display, *continued.dice_display]
        if combat_triggered:
            from models import Module
            from services.character_roster import CharacterRoster
            from services.game_combat_setup_service import init_combat
            await init_combat(session=session, initial_enemies=continued.initial_enemies,
                characters=await CharacterRoster(db, session).party(),
                module=await db.get(Module, session.module_id), db=db)

    next_user = None
    if session.is_multiplayer and not next_prompt and not session.combat_active and (
            not landing_concentration or has_parent):
        from api.ws import _advance_speaker

        next_user = await _advance_speaker(
            db,
            session.id,
            str(pending.get("trigger_actor_user_id") or user_id),
            commit=False,
        )

    reaction_effect = (result.get('save', {}).get('indomitable') if kind == 'indomitable'
        else result.get("feather_fall") or result.get("reaction_declined"))
    if trap_absorb:
        reaction_effect = result['trap_absorb_effect']
        if trap_counter:
            reaction_effect = {key: reaction_effect[key] for key in ('outcome', 'counterspelled', 'cancelled')}
    elif trap_shield:
        shield_effect = result['trap_shield_effect']
        reaction_effect = _public_trap_shield_effect(shield_effect) if shield_counter else shield_effect
    if fall_counter and reaction_effect:
        reaction_effect = {key: value for key, value in reaction_effect.items()
                           if key not in {'material_cost', 'spell_slots'}}
    fall_waiting = bool(single_fall_id and next_prompt and next_prompt.get('_exploration_feather_fall_counterspell'))
    response = {
        "type": "exploration_reaction",
        "action": "reaction" if accept else "reaction_declined",
        "reaction_type": kind,
        "narrative": narrative,
        "companion_reactions": "",
        "dice_display": dice_display,
        "player_choices": continued.player_choices if continued else [],
        "needs_check": {"required": False},
        "combat_triggered": combat_triggered,
        "combat_ended": False,
        "combat_end_result": None,
        "combat_update": None,
        "reaction_effect": reaction_effect,
        "target_state": ({**result['target_state'], 'hp_current': target.hp_current,
            'conditions': list(target.conditions or []), 'condition_durations': dict(target.condition_durations or {}),
            'death_saves': target.death_saves, 'concentration': target.concentration} if 'target_state' in result else None),
        "caster_state": char_brief(reactor),
        "exploration_reaction_prompt": next_prompt,
        **({'pending_damage': True} if fall_waiting or trap_shield and result.get('next_prompt') else {}),
        **({'feather_fall_expiration_results': advanced['target_results']} if exit_origin or narrative_exit else {}),
        "errors": [],
        **({'skill_whispers': continued.skill_whispers} if continued and continued.skill_whispers else {}),
    }
    if narrative_receipt:
        _refresh_narrative_landing_receipt(session, narrative_exit['receipt'], narrative_receipt, response)
    if trap_action_receipt:
        from services.exploration_consequence_service import refresh_trap_absorb_action_receipt
        refresh_trap_absorb_action_receipt(session, trap_action_receipt, dice=dice_display,
            continued=continued, next_prompt=next_prompt)
    state = read_gameplay_state(session)
    shield_root = result.get('trap_shield_root') or next((
        record['trap_shield_root'] for record in state.adjudication.reactions.values()
        if record.get('trap_shield_root') and record.get('trap_shield_next') == pending['id']), None)
    state.adjudication.reactions[pending["id"]] = {
        "character_id": str(reactor.id), "reaction_type": req.reaction_type, "response": response,
        'indomitable_die': req.indomitable_die,
        **({'spell_slot_level': req.spell_slot_level, 'choice_payload': req.model_dump()}
            if trap_defense or fall_counter or req.metamagic or req.feather_fall_source
            or req.spell_slot_level is not None else {}),
        **({'feather_fall_root': single_fall_id} if single_fall_id else {}),
        **({'trap_shield_root': shield_root, 'trap_shield_next': next_prompt['id'] if next_prompt else None}
            if shield_root else {}),
    }
    if shield_root:
        for identity, receipt in state.adjudication.reactions.items():
            if identity == pending['id'] or receipt.get('trap_shield_root') != shield_root:
                continue
            prior = receipt['response']
            for field in ('target_state', 'exploration_reaction_prompt', 'player_choices'):
                prior[field] = deepcopy(response[field])
            prior['pending_damage'] = bool(next_prompt and response.get('pending_damage'))
            if trap_shield and (reaction_effect or {}).get('outcome') != 'pending':
                prior['reaction_effect'] = deepcopy(shield_effect if identity == shield_root
                    else _public_trap_shield_effect(shield_effect))
                prior['narrative'] = narrative
    if fall_counter:
        for identity, receipt in state.adjudication.reactions.items():
            if identity == pending['id'] or receipt.get('feather_fall_root') != single_fall_id:
                continue
            for field in ('target_state', 'exploration_reaction_prompt', 'player_choices'):
                receipt['response'][field] = deepcopy(response[field])
            receipt['response']['pending_damage'] = fall_waiting
            if not fall_waiting:
                effect = result['feather_fall'] if identity == single_fall_id else reaction_effect
                receipt['response']['reaction_effect'] = deepcopy(effect)
    for takeover in state.adjudication.takeovers.values():
        if takeover.get("pending_reaction_id") == pending["id"]:
            takeover.update(phase="pending" if next_prompt else "completed", response=response,
                pending_reaction_id=next_prompt['id'] if next_prompt else None)
    for key in list(state.adjudication.reactions)[:-32]:
        del state.adjudication.reactions[key]
    write_gameplay_state(session, state)
    if automatic:
        return _project_response(response, user_id, session)
    if before_commit:
        await before_commit(_project_response(response, user_id, session) if single_fall_id or shield_root else response)

    revision = await commit_revisioned(
        db,
        session,
        session_changed=True,
        combat_changed=combat_triggered,
    )

    if session.is_multiplayer:
        from services.passive_whisper_service import notify_passive_whisper_recipients
        await notify_passive_whisper_recipients(session, response.get('skill_whispers', []), actor_user_id=user_id)
        await _broadcast_exploration_reaction_result(
            db=db,
            session=session,
            actor_user_id=user_id,
            next_user=next_user,
            session_revision=revision.session_revision,
            narrative=narrative,
            dice_display=dice_display,
            combat_triggered=combat_triggered,
        )
        if next_prompt:
            from services.game_exploration_service import _send_exploration_reaction_prompt
            from services.exploration_reaction_service import project_exploration_reaction_prompt
            public_prompt = project_exploration_reaction_prompt(next_prompt,
                viewer_user_id=next_prompt.get('reactor_user_id')) if trap_defense or single_fall_id else next_prompt
            if public_prompt:
                await _send_exploration_reaction_prompt(session=session, prompt=public_prompt)

    return _project_response(response, user_id, session)


async def _resolve_single_feather_fall(db, session, reactor, target, pending, req, *, counter, automatic=False):
    from services.exploration_feather_fall_counterspell import begin_feather_counterspell, resolve_feather_counterspell
    from services.exploration_reaction_service import has_saved_feather_fall_injury
    from services.exploration_rules_service import apply_trap_resolution_to_target
    from services.feather_fall_service import resolve_feather_fall_reaction
    from services.spell_component_service import session_component_others

    if counter:
        outcome, prompt, original, payment = await resolve_feather_counterspell(
            db, session, reactor, pending, req, automatic=automatic)
        target = await db.get(Character, original['target_character_id'])
        if target is None or str(target.session_id) != str(session.id):
            raise HTTPException(409, '原坠落目标已缺失。')
    else:
        original = pending
        facts = original.get('trap_resolution')
        if (req.metamagic or req.feather_fall_source or req.spell_slot_level is not None) and not has_saved_feather_fall_injury(original):
            raise HTTPException(409, '原坠落伤害记录缺失或改变，不能确认所选羽落术。')
        if not facts:
            result = resolve_pending_exploration_reaction(session=session, reactor=reactor, target=target, accept=True,
                component_others=await session_component_others(db, session))
            return result, target, None
        event = {**(original.get('trap') or {}), **facts}
        payment = resolve_feather_fall_reaction(caster=reactor, fall_event=event, targets=[target],
            reaction_state={}, session=session, component_others=await session_component_others(db, session),
            metamagic=req.metamagic, feather_fall_source=req.feather_fall_source, spell_slot_level=req.spell_slot_level)
        outcome, prompt = await begin_feather_counterspell(db, session, reactor, pending, req, payment)
    resolution = original['trap_resolution']
    if prompt:
        persist_pending_exploration_reaction(session, prompt)
        result = {**resolution, 'next_prompt': prompt, 'feather_fall': payment}
    else:
        if outcome != 'resolved':
            payment.update(counterspelled=outcome == 'countered', cancelled=outcome == 'cancelled',
                damage_prevented=0, damage_after=payment['damage_before'])
        clear_pending_exploration_reaction(session)
        result = apply_trap_resolution_to_target(resolution, target, trap=original.get('trap'), paid_feather_fall=payment)
    return result, target, original['id']


async def _resolve_trap_shield(db, session, reactor, target, pending, req, *, user_id, counter, automatic=False):
    from services.character_control_service import character_operator
    from services.combat_reaction_service import apply_paid_shield
    from services.exploration_consequence_service import require_trap_shield_consequences
    from services.exploration_rules_service import apply_trap_resolution_to_target
    from services.exploration_trap_absorb_service import offer_trap_absorb
    from services.exploration_trap_shield_counterspell import (
        advance_trap_shield_counterspell, stage_trap_shield_counterspell,
    )
    from services.exploration_trap_shield_service import (
        require_trap_shield_origin, resolve_trap_shield, settle_trap_shield,
    )
    from services.spell_component_service import session_component_others

    if counter:
        original, outcome, next_prompt = await advance_trap_shield_counterspell(
            db, session, reactor, target, pending, req, automatic=automatic)
        effect = {'outcome': 'pending', 'counterspelled': False, 'cancelled': False}
    else:
        original = pending
        origin = require_trap_shield_origin(session, target, original)
        require_trap_shield_consequences(session, action_id=origin['source_action_id'], pending=original)
        operator = await character_operator(db, session, target)
        others = await session_component_others(db, session)
        effect = resolve_trap_shield(session, target, original, req, user_id=user_id,
            operator_user_id=operator, component_others=others)
        outcome, next_prompt = (None, None) if effect.get('declined') else await stage_trap_shield_counterspell(
            db, session, target, original)
    origin = require_trap_shield_origin(session, target, original, require_live=outcome != 'cancelled')
    resolution = deepcopy(origin['resolution'])
    result_fields = {'trap_shield_root': original['id']}
    if next_prompt:
        persist_pending_exploration_reaction(session, next_prompt)
        return {**resolution, **result_fields, 'next_prompt': next_prompt, 'trap_shield_effect': effect}
    clear_pending_exploration_reaction(session)
    if outcome:
        effect = settle_trap_shield(session, target, original, outcome=outcome)
    if outcome == 'resolved':
        apply_paid_shield(target, None, effect['slot_level'])
        resolution['attack']['target_ac'] = effect['new_ac']
        if effect['blocked_attack']:
            resolution['attack']['hit'] = False
            resolution.update(hit=False, final_damage=0, conditions_applied=[])
    elif not counter and effect.get('declined'):
        absorb = offer_trap_absorb(session, target, origin['trap'], resolution,
            source_action_id=origin['source_action_id'], operator_user_id=operator,
            actor_user_id=original.get('trigger_actor_user_id'), component_others=others,
            source_kind='trap_attack')
        if absorb:
            return {**resolution, **result_fields, 'next_prompt': absorb, 'trap_shield_effect': effect}
    result = apply_trap_resolution_to_target(resolution, target, trap=origin['trap'])
    return {**result, **result_fields, 'trap_shield_effect': effect}


def _public_trap_shield_effect(effect):
    return {key: effect[key] for key in ('outcome', 'counterspelled', 'cancelled', 'blocked_attack', 'new_ac')
            if key in effect}


async def _resolve_trap_absorb(db, session, reactor, target, pending, req, *, user_id, counter, automatic=False):
    from services.character_control_service import character_operator
    from services.exploration_consequence_service import require_trap_absorb_consequences
    from services.exploration_rules_service import apply_trap_resolution_to_target
    from services.exploration_trap_absorb_service import (
        require_trap_absorb_origin, resolve_trap_absorb, settle_trap_absorb,
    )
    from services.exploration_trap_absorb_counterspell import (
        advance_trap_absorb_counterspell, stage_trap_absorb_counterspell,
    )
    from services.spell_component_service import session_component_others

    if counter:
        original, outcome, next_prompt = await advance_trap_absorb_counterspell(
            db, session, reactor, target, pending, req, automatic=automatic)
        effect = {'outcome': 'pending', 'counterspelled': False, 'cancelled': False}
    else:
        original = pending
        marker = require_trap_absorb_origin(session, target, original)
        require_trap_absorb_consequences(session, action_id=marker['source_action_id'], pending=original)
        effect = resolve_trap_absorb(session, target, original, req, user_id=user_id,
            operator_user_id=await character_operator(db, session, target),
            component_others=await session_component_others(db, session))
        outcome, next_prompt = (None, None) if effect.get('declined') else await stage_trap_absorb_counterspell(
            db, session, target, original)
    origin = require_trap_absorb_origin(session, target, original, require_live=outcome != 'cancelled')
    if next_prompt:
        persist_pending_exploration_reaction(session, next_prompt)
        return {**origin['resolution'], 'next_prompt': next_prompt, 'trap_absorb_effect': effect}
    if outcome is not None:
        effect = settle_trap_absorb(session, target, original, outcome=outcome)
    clear_pending_exploration_reaction(session)
    result = apply_trap_resolution_to_target(origin['resolution'], target, trap=origin['trap'])
    return {**result, 'trap_absorb_effect': effect}


def _require_exit_landing_receipt(session, origin, prompt_id):
    from services.combat_command_service import combat_command_fingerprint, combat_receipt

    key = origin.get('key') if isinstance(origin, dict) else None
    record = combat_receipt(session, key) if isinstance(key, str) and key.startswith('end_combat:') else None
    response = record.response if record else None
    if (not response or response.get('combat_over') is not True
            or record.combat_id != origin.get('combat_id')
            or record.actor_character_id != origin.get('actor_id')
            or record.fingerprint != combat_command_fingerprint(origin.get('payload') or {})
            or (response.get('exploration_reaction_prompt') or {}).get('id') != prompt_id):
        raise HTTPException(409, '原退战的羽落术到期选择已改变，请刷新。')
    return response


def _refresh_exit_landing_receipt(session, origin, prompt_id, advanced):
    from services.combat_command_service import remember_combat_response

    original = _require_exit_landing_receipt(session, origin, prompt_id)
    positions = {**(original.get('entity_positions') or {}), **{
        row['target_id']: row['position'] for row in advanced['target_results'] if row.get('position')
    }}
    response = {**original, 'exploration_reaction_prompt': advanced['exploration_reaction_prompt'],
        'feather_fall_expiration_results': advanced['target_results'], 'entity_positions': positions}
    remember_combat_response(session, key=origin['key'], combat_id=origin['combat_id'],
        actor_id=origin['actor_id'], payload=origin['payload'], response=response)


def _require_narrative_landing_receipt(session, origin):
    from services.game_action_idempotency_service import _get_record

    record = _get_record(session, origin['key']) or {}
    response = record.get('response')
    if (record.get('status') != 'completed' or record.get('user_id') != origin['user_id']
            or record.get('fingerprint') != origin['fingerprint'] or not isinstance(response, dict)
            or response.get('combat_ended') is not True or not response.get('feather_fall_expiration_results')):
        raise HTTPException(409, '原叙事停战的行动回执已改变，请刷新。')
    return response


def _refresh_narrative_landing_receipt(session, origin, original, child):
    from services.exploration_reaction_service import project_exploration_reaction_prompt
    from services.game_action_idempotency_service import mark_action_completed

    response = {**original, 'player_choices': child['player_choices'],
        'feather_fall_expiration_results': child['feather_fall_expiration_results'],
        'exploration_reaction_prompt': project_exploration_reaction_prompt(
            child['exploration_reaction_prompt'], viewer_user_id=origin['user_id'])}
    mark_action_completed(session, key=origin['key'], fingerprint=origin['fingerprint'], response=response)


def _project_response(response, user_id, session):
    from services.exploration_reaction_service import project_saved_exploration_response
    return project_saved_exploration_response(session, response, viewer_user_id=user_id)


def _reaction_narrative(
    result: dict,
    *,
    reactor_name: str,
    target_name: str,
    accepted: bool,
) -> str:
    trap_name = result.get("name") or result.get("trap_id") or "the trap"
    if accepted:
        prevented = (result.get("feather_fall") or {}).get("damage_prevented", 0)
        return (
            f"{reactor_name} casts Feather Fall as {target_name} drops through "
            f"{trap_name}, preventing {prevented} fall damage."
        )
    damage = int(result.get("final_damage") or 0)
    return (
        f"{reactor_name} lets the Feather Fall window pass; "
        f"{trap_name} deals {damage} damage to {target_name}."
    )


async def _broadcast_exploration_reaction_result(
    *,
    db: AsyncSession,
    session,
    actor_user_id: str,
    next_user: str | None,
    session_revision: int,
    narrative: str,
    dice_display: list,
    combat_triggered: bool = False,
) -> None:
    from schemas.ws_events import DMResponded, DMSpeakTurn, RoomStateUpdated
    from services import room_service
    from services.ws_manager import ws_manager

    try:
        await ws_manager.broadcast(
            session.id,
            DMResponded(
                by_user_id=actor_user_id,
                action_type="exploration_reaction",
                narrative=narrative,
                companion_reactions="",
                dice_display=dice_display or [],
                combat_triggered=combat_triggered,
                combat_ended=False,
            ).with_revisions(session_revision=session_revision),
        )
    except Exception:
        pass

    if not next_user:
        return
    try:
        room_info = await room_service.get_room_info(db, session.id)
        await ws_manager.broadcast(
            session.id,
            DMSpeakTurn(user_id=next_user, auto=True).with_revisions(
                session_revision=session_revision,
            ),
        )
        await ws_manager.broadcast(session.id, RoomStateUpdated(room=room_info))
    except Exception:
        pass
