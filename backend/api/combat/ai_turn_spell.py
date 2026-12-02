"""
api.combat.ai_turn_spell — AI spell-casting branch for combat turns.
"""
from copy import deepcopy
from uuid import uuid4

from sqlalchemy.orm.attributes import flag_modified

from api.combat._shared import _get_ts, _save_ts
from api.combat.ai_turn_utils import resolve_ai_end_of_turn
from models import Character, GameLog
from services.artificer_initiate_service import AI_ACTION_SOURCE
from services.combat_ai_cure_wounds_service import AI_DISTANT_CURE
from services.metamagic_service import TWINNED_CURE_WOUNDS
from services.combat_narrator import narrate_action
from services.dnd_rules import _normalize_class
from services.spell_service import spell_service
from services.state_revision_service import commit_revisioned

def _compact_dict(data: dict) -> dict:
    return {
        key: value
        for key, value in data.items()
        if value is not None and value != [] and value != {}
    }


def _build_ai_spell_dice_result(spell_resolution, tactical_decision: dict | None = None) -> dict:
    spell_data = spell_resolution.spell_data or {}
    distant_cure = (tactical_decision or {}).get(AI_DISTANT_CURE)
    twinned_cure = bool(spell_data.get(TWINNED_CURE_WOUNDS))
    from services.combat_disguise_service import is_disguise_self
    from services.combat_minor_illusion_service import is_minor_illusion
    if is_minor_illusion(spell_data) or is_disguise_self(spell_data):
        tactical_decision = None  # Appearance and location are actor-scoped observations.
    elif ((tactical_decision or {}).get(AI_ACTION_SOURCE) or (tactical_decision or {}).get('_monster_spell_grant_id')
            or distant_cure or twinned_cure):
        from services.combat_ai_role_decision_service import tactical_decision_metadata
        tactical_decision = tactical_decision_metadata(tactical_decision)
    damage_type = getattr(spell_resolution, "damage_type", None)
    dice_detail = getattr(spell_resolution, "dice_detail", None)
    save_result = getattr(spell_resolution, "save_result", None)
    aoe_results = getattr(spell_resolution, "aoe_results", None)
    spell = _compact_dict({
        "name": spell_resolution.spell_name,
        "spell_name": spell_resolution.spell_name,
        "level": spell_resolution.spell_level,
        "spell_level": spell_resolution.spell_level,
        "is_cantrip": spell_resolution.is_cantrip,
        "metamagic": "twinned" if twinned_cure else "distant" if distant_cure else None,
        "type": spell_data.get("type"),
        "damage_dice": spell_data.get("damage") or spell_data.get("damage_dice"),
        "damage_type": damage_type or spell_data.get("damage_type"),
        "save": spell_data.get("save"),
        "is_aoe": bool(spell_data.get("aoe")),
        "concentration": (
            bool(spell_data.get("concentration"))
            if spell_data.get("concentration") is not None
            else None
        ),
    })
    return _compact_dict({
        "type": "ai_spell",
        "spell": spell,
        "dice": dice_detail,
        "attack": spell_resolution.attack_roll,
        "damage": spell_resolution.damage,
        "heal": spell_resolution.heal,
        "damage_roll": (
            dice_detail
            if spell_resolution.damage or spell_resolution.heal
            else None
        ),
        "damage_type": damage_type,
        "target_state": spell_resolution.target_state,
        "save_result": (
            save_result
            or (spell_resolution.target_state or {}).get("save")
        ),
        "aoe": aoe_results,
        "target_results": getattr(spell_resolution, 'target_results', None) or aoe_results,
        "tactical_decision": tactical_decision,
    })


def _find_pending_counterspell(combat, actor_id: str):
    for reactor_id, state in (combat.turn_states or {}).items():
        pending = (state or {}).get("pending_spell_reaction") or {}
        if (
            pending.get("trigger") == "spell_cast"
            and str(pending.get("caster_id")) == str(actor_id)
        ):
            return str(reactor_id), dict(state or {}), pending
    return None, None, None


def find_resumable_spell_reaction(combat, actor_id: str):
    for reactor_id, state in (combat.turn_states or {}).items():
        pending = (state or {}).get("resume_spell_reaction") or {}
        if (
            pending.get("trigger") == "spell_cast"
            and str(pending.get("caster_id")) == str(actor_id)
        ):
            return str(reactor_id), dict(state or {}), pending
    return None, None, None


async def _refresh_hit_defender(db, resolution, session=None):
    if not resolution.spell_target:
        return
    if getattr(resolution, 'target_results', None):
        from services.combat_ai_ray_service import target_snapshot
        for target in resolution.target_results:
            target.update(await target_snapshot(db, session, target['target_id'],
                list((session.game_state or {}).get('enemies', []))))
        resolution.target_state = deepcopy(next(t for t in resolution.target_results
            if t['target_id'] == resolution.spell_target))
        resolution.target_new_hp = resolution.target_state['new_hp']
        return
    from services.combat_temporary_hp_service import build_character_target_state
    from services.dnd_rules import get_temporary_hp, get_wild_shape_hp
    defender = await db.get(Character, resolution.spell_target)
    if defender is None:
        return  # The damage resolver already projects NPCs.
    resolution.target_state = {**(resolution.target_state or {}),
        **build_character_target_state(defender), 'entity_id': str(defender.id),
        'target_name': defender.name, 'spell_slots': dict(defender.spell_slots or {}),
        'class_resources': dict(defender.class_resources or {}),
        'condition_durations': dict(defender.condition_durations or {}),
        'temporary_hp': get_temporary_hp(defender), 'wild_shape_hp': get_wild_shape_hp(defender)}
    resolution.target_new_hp = defender.hp_current


async def finish_player_slow_spell_as_ai(db, session, combat, caster, actor_name, user_id, pending_id, aim):
    from api.combat.schemas import SpellConfirmRequest
    from api.combat.spell_rolls import confirm_spell_command
    from services.ai_counterspell_service import remember_result
    from services.combat_ai_budget_service import begin_ai_action
    from services.combat_banishment_return_ai_spell_service import finish_ai_spell_turn
    from services.combat_death_save_service import turn_token
    from services.combat_slow_spell_delay_service import AI_PLAYER_COMPLETION, player_spell_is_waiting

    actor_id, token = str(caster.id), turn_token(combat)
    begin_ai_action(combat, actor_id, kind='spell')
    state = _get_ts(combat, actor_id)
    state[AI_PLAYER_COMPLETION] = {'turn_token': token, 'pending_spell_id': pending_id, 'aim': aim}
    _save_ts(combat, actor_id, state)
    result = await confirm_spell_command(str(session.id), SpellConfirmRequest(pending_spell_id=pending_id, **aim),
        db, user_id, project_response=False)
    result = {**result, 'actor_id': actor_id, 'actor_name': actor_name, 'next_turn_index': combat.current_turn_index,
        'round_number': combat.round_number, 'entity_positions': dict(combat.entity_positions or {})}
    if player_spell_is_waiting(result):
        remember_result(session, combat, actor_id, token, result, allow_new_defense=True)
        return result
    if not result.get('combat_over'):
        state = _get_ts(combat, actor_id)
        state.pop(AI_PLAYER_COMPLETION, None)
        _save_ts(combat, actor_id, state)
        logs = await resolve_ai_end_of_turn(db, combat=combat, session_id=str(session.id),
            session=session, actor_name=actor_name, is_enemy=False, enemy=None, character=caster,
            enemies=list((session.game_state or {}).get('enemies', [])))
        for log in logs:
            db.add(log)
        result = await finish_ai_spell_turn(db, session=session, combat=combat,
            actor_id=actor_id, actor_name=actor_name, saved={'turn_token': token}, result=result)
    remember_result(session, combat, actor_id, token, result, allow_new_defense=True)
    return result


async def finish_ai_slow_spell_as_player(db, session, combat, caster, frame, origin, user_id, **aim):
    from fastapi import HTTPException
    from api.combat.ai_turn import _broadcast_ai_turn_result
    from api.combat.ai_turn_context import build_ai_turn_context
    from services.combat_slow_spell_delay_service import activate_manual_ai_spell
    from services.state_revision_service import atomic_combat_batch

    caster_id = str(caster.id)
    state = session.game_state or {}
    enemies = list(state.get('enemies', []))
    with atomic_combat_batch(db):
        saved = await activate_manual_ai_spell(db, session, combat, caster, frame, origin, **aim)
        context = await build_ai_turn_context(db, session, combat, caster_id, caster.name, enemies)
        result = await handle_ai_spell_action(str(session.id), db, session, combat, combat.turn_order,
            (combat.current_turn_index + 1) % len(combat.turn_order), caster_id, caster.name, False, caster,
            saved['actor_derived'], saved['decided_target_id'], saved['decided_reason'], saved['decision'],
            state, enemies, context['enemies_alive'], context['all_characters'], resume_cast=saved)
        if result is None:
            raise HTTPException(409, '已付费的延后施法无法继续，请刷新原结果。')
    await commit_revisioned(db, session, session_changed=bool(result.get('combat_over')), combat_changed=True)
    await _broadcast_ai_turn_result(session, None if result.get('combat_over') else combat, db, result, user_id)
    return result


async def handle_ai_spell_action(
    session_id: str,
    db,
    session,
    combat,
    turn_order,
    next_index: int,
    actor_id: str,
    actor_name: str,
    is_enemy: bool,
    achar,
    actor_derived: dict,
    decided_target_id: str | None,
    decided_reason: str,
    decision: dict,
    state: dict,
    enemies: list,
    enemies_alive: list,
    all_characters: list,
    enemy=None,
    resume_cast=None,
):
    """Handle AI spell casting and return a response dict when resolved."""
    if resume_cast:
        decision = deepcopy(resume_cast['decision'])
        decided_target_id = resume_cast['decided_target_id']
        decided_reason = resume_cast['decided_reason']
        actor_derived = deepcopy(resume_cast['actor_derived'])
    pending_reactor_id, _pending_ts, pending_spell = (None, None, None) if resume_cast else _find_pending_counterspell(combat, actor_id)
    if pending_spell:
        return {
            "actor_name": actor_name,
            "actor_id": actor_id,
            "narration": f"{actor_name} is waiting for a reaction to {pending_spell.get('spell_name', 'the spell')}.",
            "attack_result": {},
            "damage": 0,
            "target_id": pending_spell.get("spell_target_id"),
            "target_new_hp": None,
            "player_targeted": bool(pending_spell.get("spell_target_id")),
            "player_can_react": True,
            "reaction_prompt": {
                "can_react": True,
                "trigger": "spell_cast",
                "context": f"{actor_name} is casting {pending_spell.get('spell_name', 'a spell')}.",
                "attacker_name": actor_name,
                "attacker_id": actor_id,
                "caster_name": actor_name,
                "caster_id": actor_id,
                "spell_name": pending_spell.get("spell_name"),
                "spell_level": pending_spell.get("spell_level"),
                "reactor_character_id": pending_reactor_id,
                "target_id": actor_id,
                "spell_target_id": pending_spell.get("spell_target_id"),
                "available_reactions": [{
                    "id": "counterspell",
                    "name": "Counterspell",
                    "type": "counterspell",
                    "effect": f"Cancel {actor_name}'s {pending_spell.get('spell_name', 'spell')}",
                }],
                "options": [{
                    "type": "counterspell",
                    "target_id": actor_id,
                    "character_id": pending_reactor_id,
                    "label": f"Counterspell - Cancel {actor_name}'s {pending_spell.get('spell_name', 'spell')}",
                }],
            },
            "next_turn_index": combat.current_turn_index,
            "round_number": combat.round_number,
            "combat_over": False,
            "outcome": None,
            "entity_positions": dict(combat.entity_positions or {}),
        }

    resume_reactor_id, resume_ts, resume_spell = (None, None, None) if resume_cast else find_resumable_spell_reaction(combat, actor_id)
    if resume_spell:
        decision = resume_spell.get("decision") or decision
        decided_target_id = resume_spell.get("spell_target_id")
        decided_reason = resume_spell.get("decided_reason") or decided_reason
        if resume_ts is not None:
            resume_ts.pop("resume_spell_reaction", None)
            _save_ts(combat, resume_reactor_id, resume_ts)

    spell_name = decision.get("action_name")
    if decision.get('action_type') == 'spell' and spell_name and not resume_cast:
        from services.spell_reference_service import canonical_spell_name
        from services.combat_spell_reference_service import saved_spell_name
        try:
            spell_name = saved_spell_name(resume_spell) if resume_spell else canonical_spell_name(spell_name, enemy if is_enemy else achar)
        except ValueError:
            return None
    spell_data = spell_service.get(spell_name) if decision.get("action_type") == "spell" and spell_name else None
    from services.spell_consent_service import SpellConsentRequired
    async def defer_unwilling_spell():
        from api.combat.ai_turn_actions import handle_ai_simple_action
        db.add(GameLog(session_id=session_id, role='system', log_type='combat',
            content=f'{actor_name}本回合暂缓石皮术，采取闪避。'))
        return await handle_ai_simple_action(combat, session, db, turn_order, next_index,
            actor_id, actor_name, 'dodge', None, '本回合暂缓石皮术。', dict(combat.entity_positions or {}),
            is_enemy, enemy=enemy, character=achar, enemies=enemies, session_id=session_id)

    if is_enemy and spell_data and not resume_spell and not resume_cast:
        from services.spell_material_service import material_error
        from services.combat_ai_ready_control_service import SPELL as LAUGHTER
        monster_grant = (decision.get('_monster_spell_grant_id') and decision.get('_planned')
            and spell_data.get('name_en') in {'Minor Illusion', 'Disguise Self', LAUGHTER})
        subtle = decision.get('_planned') and decision.get('_disguise_metamagic') == 'subtle'
        # The executor validates the authored grant and its remaining components.
        if not monster_grant and material_error(enemy, spell_data, others=[*all_characters, *enemies],
                target_ids=[str(decided_target_id)] if decided_target_id else [], omit_verbal_somatic=subtle):
            return None
        from fastapi import HTTPException
        from services.combat_core_spell_service import core_spell_kind, resolve_target
        if core_spell_kind(spell_name, spell_data) == 'stoneskin':
            from services.rule_support_service import spell_admission_error
            if spell_admission_error(spell_name, spell_data):
                return None
            from services.stoneskin_service import validate_stoneskin
            from services.spell_consent_service import request_npc_cast_consent
            try:
                ids = await validate_stoneskin(db, session=session, caster=enemy, caster_id=actor_id,
                    target_ids=[str(decided_target_id)] if decided_target_id else [],
                    positions=combat.entity_positions or {}, grid=combat.grid_data or {},
                    enemies=enemies, check_willingness=False)
                consent = await request_npc_cast_consent(db, session=session, combat=combat, caster=enemy,
                    target=await resolve_target(db, enemies, ids[0]))
            except HTTPException:
                return None
            if consent and consent['status'] != 'accepted':
                return await defer_unwilling_spell()

    from services.combat_spell_save_phase_service import SpellSavePending
    from services.combat_ai_spell_hit_service import AiSpellHitPending
    from services.combat_death_save_service import turn_token
    from services.combat_banishment_return_ai_spell_service import (
        AiSpellReturnPending, begin_ai_spell_return, resolve_or_restore_ai_spell, finish_ai_spell_turn,
        merge_spell_prefix,
    )
    cast_saved = {**deepcopy(resume_cast or {}), 'decision': deepcopy(decision),
        'decided_target_id': decided_target_id, 'decided_reason': decided_reason,
        'actor_derived': deepcopy(actor_derived), 'turn_token': turn_token(combat)}
    from services.ai_counterspell_service import AiCounterspellPending, waiting_result, remember_result
    from services.combat_slow_spell_delay_service import MANUAL_AI_COMPLETION, remember_manual_ai_completion

    manual = cast_saved.get(MANUAL_AI_COMPLETION)
    try:
        spell_resolution = await resolve_or_restore_ai_spell(
            db,
            resume_cast=resume_cast,
            session=session,
            actor_name=actor_name,
            is_enemy=is_enemy,
            caster=enemy if is_enemy else achar,
            actor_derived=actor_derived,
            decided_target_id=decided_target_id,
            decided_reason=decided_reason,
            decision=decision,
            state=state,
            enemies=enemies,
            enemies_alive=enemies_alive,
            all_characters=all_characters,
            positions=dict(combat.entity_positions or {}),
            grid_data=dict(combat.grid_data or {}),
            turn_states=dict(combat.turn_states or {}),
            combat=combat, declared_cast=resume_spell, resume_save=(resume_cast or {}).get('save_resolution'),
            resume_hit=(resume_cast or {}).get('hit_resolution'),
            resume_counter=(resume_cast or {}).get('counter_resolution'),
            counter_origin=cast_saved if not resume_spell else None,
        )
    except AiCounterspellPending as waiting:
        result = await waiting_result(db, session, combat, waiting.window)
        remember_result(session, combat, actor_id, cast_saved['turn_token'], result, saved=cast_saved)
        await commit_revisioned(db, session, session_changed=True, combat_changed=True)
        return result
    except SpellConsentRequired:
        return await defer_unwilling_spell()
    except AiSpellReturnPending as waiting:
        return await begin_ai_spell_return(db, session=session, combat=combat, actor_id=actor_id,
            actor_name=actor_name, saved={**cast_saved, 'hit_resolution': waiting.context})
    except (SpellSavePending, AiSpellHitPending) as waiting:
        from services.combat_death_save_service import turn_token
        from services.ai_spell_enemy_shield_service import ABSORB_FLAG, FLAGS as AI_DEFENSE_FLAGS, bind_ai_shield
        from services.combat_area_enemy_hazard_ai_service import ai_area_hazard_prompt
        defense = isinstance(waiting, AiSpellHitPending)
        area_hazard = ai_area_hazard_prompt(waiting.prompt)
        area_fall_counter = bool(waiting.prompt.get('area_push_feather_fall_counterspell'))
        enemy_cast_wait = area_hazard or area_fall_counter or not AI_DEFENSE_FLAGS.isdisjoint(waiting.prompt)
        saved = {**cast_saved, 'decision': deepcopy(decision), 'decided_target_id': decided_target_id,
            'decided_reason': decided_reason, 'actor_derived': deepcopy(actor_derived),
            'turn_token': turn_token(combat),
            'hit_resolution' if defense else 'save_resolution': waiting.context}
        caster_turn = _get_ts(combat, actor_id)
        caster_turn['ai_spell_continuation'] = saved
        if enemy_cast_wait:
            from services.combat_spell_roll_service import spell_action_cost
            spell = waiting.context['spell_data']
            if spell_action_cost(spell) == 'bonus':
                caster_turn.update(bonus_action_used=True, bonus_spell_cast=True)
            else:
                caster_turn['action_used'] = True
                if spell.get('level', 0) > 0:
                    caster_turn['leveled_action_spell_cast'] = True
        _save_ts(combat, actor_id, caster_turn)
        flag_modified(session, 'game_state')
        from services.combat_ray_spell_service import ray_target_results
        seq = waiting.context.get('ray_sequence')
        from services.combat_ray_concentration_service import visible_ray_results
        visible = visible_ray_results(seq, waiting.context.get('ray_damage'), waiting.context.get('attack_roll')) if seq else []
        acid = waiting.context.get('acid_sequence')
        if acid:
            from services.combat_acid_splash_service import acid_results
            visible = acid_results(waiting.context)
        area = waiting.context.get('area_sequence')
        objects = []
        if area:
            from services.combat_area_spell_service import area_results, public_area_objects
            visible = area_results(waiting.context)
            objects = public_area_objects(waiting.context)
        missile = waiting.context.get('missile_sequence')
        if missile:
            from services.combat_magic_missile_service import missile_results
            visible = missile_results(waiting.context)
        single = waiting.context.get('single_attack')
        single_state = deepcopy(((waiting.context.get('single_damage') or {}).get('application') or {}).get('target_state')) if single else None
        progress = f"第{seq['index'] + 1}/{len(seq['targets'])}束射线，" if seq else ''
        decision_label = ('伤害减免' if waiting.prompt.get('resolution_stage') == 'before_damage'
            else '护盾术') if defense else '豁免'
        aftermath = waiting.prompt.get('ray_wait_kind') == 'after_damage'
        rider_save = bool(single and (waiting.prompt.get('continuation') or {}).get('kind') == 'spell_save')
        concentrating = waiting.prompt.get('trigger') == 'failed_saving_throw' and defense and not aftermath and not rider_save
        area_push = bool(waiting.prompt.get('area_push_pending'))
        from services.combat_hazard_control_save_service import is_hazard_control_prompt
        if area_push:
            concentrating = bool((waiting.prompt.get('continuation') or {}).get('hazard_concentration'))
            defense = (waiting.prompt.get('trigger') == 'incoming_attack'
                and waiting.prompt.get('resolution_stage') == 'before_damage')
        if concentrating:
            decision_label = '专注不屈'
        elif aftermath:
            decision_label = '伤后反应与豁免'
        elif rider_save:
            decision_label = '命中附效豁免'
        elif area_push:
            decision_label = ('环境豁免' if waiting.prompt.get('trigger') == 'failed_saving_throw'
                else '受击防御' if defense else '推离途中的反应')
        if area_fall_counter:
            decision_label = '反制敌方羽落术'
        elif enemy_cast_wait:
            decision_label = ('反制敌方吸收元素' if area_hazard or waiting.prompt.get(ABSORB_FLAG)
                else '反制敌方护盾术')
        result = merge_spell_prefix(cast_saved, {'action': 'reaction_prompt',
            'pending_save': (not area_push or waiting.prompt.get('trigger') == 'failed_saving_throw'
                or is_hazard_control_prompt(waiting.prompt)),
            **({'pending_movement': True} if area_push else {}),
            'pending_defense': defense and not (single and (rider_save or concentrating or aftermath)),
            'pending_concentration': concentrating,
            'pending_after_damage': aftermath,
            'actor_id': actor_id, 'actor_name': actor_name,
            'narration': f'{actor_name}施放{waiting.context["spell_name"]}，{progress}等待{decision_label}选择。',
            'damage': single_state.get('damage', 0) if single_state else sum(r.get('damage', 0) for r in [*visible, *objects]),
            **({'target_state': single_state} if single_state else {}),
            **({'target_results': deepcopy(visible)} if area or acid or missile else
                {'target_results': ray_target_results(visible)} if seq else {}),
            **({'object_results': objects, 'dice_detail': {**deepcopy(area['shared_damage']['dice']),
                **({'sound_effect': deepcopy(area['sound_effect'])} if area.get('sound_effect') else {}),
                'target_results': deepcopy(visible), 'object_results': objects}} if area else {}),
            'player_targeted': True, 'player_can_react': True, 'reaction_prompt': waiting.prompt,
            'next_turn_index': combat.current_turn_index, 'round_number': combat.round_number,
            'combat_over': False, 'entity_positions': dict(combat.entity_positions or {})})
        if enemy_cast_wait:
            result.update(pending_counterspell=True, pending_defense=True, pending_damage=area_fall_counter,
                ai_counter_complete=False, actor_is_enemy=is_enemy if area_hazard or area_fall_counter else False)
            if seq:
                result.update(ray_progress={'current': seq['index'] + 1, 'total': len(seq['targets'])},
                    dice_result={'type': 'ai_spell', 'dice': {'rays': visible,
                        'total': sum(row['raw_damage'] for row in visible)}})
            elif single:
                result.update(target_id=waiting.context['spell_target'],
                    attack_result=deepcopy(waiting.context['attack_roll']))
        result = remember_manual_ai_completion(db, session, combat, actor_id, cast_saved, result)
        from services.combat_control_damage_choice_service import KIND as CONTROL_DAMAGE_SAVE
        control_save_wait = (waiting.prompt.get('continuation') or {}).get('kind') == CONTROL_DAMAGE_SAVE
        from services.combat_control_rules_service import uses_initial_bardic_choice
        initial_control_save = not defense and (waiting.context.get('_monster_spell_grant')
            or uses_initial_bardic_choice(waiting.context.get('spell_data')))
        if enemy_cast_wait or control_save_wait or initial_control_save:
            remember_result(session, combat, actor_id, saved['turn_token'], result, saved=saved,
                allow_new_defense=True)
        if enemy_cast_wait and not (area_hazard or area_fall_counter) and resume_cast:
            bind_ai_shield(session, combat, waiting.prompt)
        if (cast_saved.get('_slow_ai_completion') or cast_saved.get('_slow_ai_roll')
                or 'ray_of_frost_damage_snapshot' in waiting.context.get('spell_data', {})):
            remember_result(session, combat, actor_id, saved['turn_token'], result,
                saved=saved, allow_new_defense=True)
        await commit_revisioned(db, session, session_changed=False, combat_changed=True)
        return result
    if spell_resolution is None:
        return None
    # Counterspell can update enemy slots/turn state while the original cast waits.
    state = session.game_state or {}
    enemies = list(state.get('enemies', []))
    if is_enemy:
        enemy = next((e for e in enemies if str(e.get('id')) == str(actor_id)), enemy)
    from services.combat_ai_spell_concentration_service import advance_ai_spell_concentration
    prompt = None if spell_resolution.single_attack_complete or spell_resolution.area_spell_complete else await advance_ai_spell_concentration(
        db, session=session, combat=combat, actor_id=actor_id, saved=cast_saved, resolution=spell_resolution)
    if prompt:
        from dataclasses import asdict
        cast_saved['completed_resolution'] = asdict(spell_resolution)
        caster_turn = _get_ts(combat, actor_id)
        caster_turn['ai_spell_continuation'] = deepcopy(cast_saved)
        _save_ts(combat, actor_id, caster_turn)
        result = merge_spell_prefix(cast_saved, {'action': 'reaction_prompt', 'actor_id': actor_id, 'actor_name': actor_name,
            'pending_save': True, 'pending_concentration': True, 'reaction_prompt': prompt,
            'player_can_react': True, 'damage': spell_resolution.damage, 'target_state': spell_resolution.target_state,
            'aoe_results': spell_resolution.aoe_results,
            'narration': f'{spell_name}伤害已结算，等待目标的专注不屈选择。',
            'next_turn_index': combat.current_turn_index, 'round_number': combat.round_number,
            'combat_over': False, 'outcome': None, 'entity_positions': dict(combat.entity_positions or {})})
        result = remember_manual_ai_completion(db, session, combat, actor_id, cast_saved, result)
        await commit_revisioned(db, session, session_changed=False, combat_changed=True)
        return result
    from services.combat_banishment_return_hazard_service import has_unfinished_returns
    if has_unfinished_returns(combat):
        return await begin_ai_spell_return(db, session=session, combat=combat, actor_id=actor_id,
            actor_name=actor_name, saved=cast_saved, resolution=spell_resolution)
    if (resume_cast or {}).get('hit_resolution') or spell_resolution.target_results:
        await _refresh_hit_defender(db, spell_resolution, session)
    spell_turn = _get_ts(combat, actor_id)
    spell_turn.pop('ai_spell_continuation', None)
    budget_key = 'bonus_action_used' if spell_resolution.spell_data.get('casting_time') == 'bonus_action' else 'action_used'
    spell_turn[budget_key] = True
    if budget_key == 'bonus_action_used':
        spell_turn['bonus_spell_cast'] = True
    elif not spell_resolution.is_cantrip:
        spell_turn['leveled_action_spell_cast'] = True
    delayed = (spell_resolution.dice_detail or {}).get('slow_spell_delayed')
    if achar and not delayed:
        from services.eldritch_knight_service import record_war_magic
        from services.combat_spell_roll_service import spell_action_cost
        record_war_magic(achar, spell_turn, is_cantrip=spell_resolution.is_cantrip,
            action_cost=spell_action_cost(spell_resolution.spell_data))
    _save_ts(combat, actor_id, spell_turn)
    spell_dice_result = _build_ai_spell_dice_result(spell_resolution, decision)

    ai_class = _normalize_class(achar.char_class) if achar else actor_name
    attack_roll = spell_resolution.attack_roll or {}
    spell_attack_detail = ""
    if attack_roll:
        if attack_roll.get("is_crit"):
            spell_attack_detail = "结果：法术攻击暴击"
        elif attack_roll.get("is_fumble"):
            spell_attack_detail = "结果：法术攻击大失手"
        elif attack_roll.get("hit"):
            spell_attack_detail = "结果：法术攻击命中"
        else:
            spell_attack_detail = "结果：法术攻击未命中"
    from services.combat_minor_illusion_service import is_minor_illusion
    from services.combat_disguise_service import is_disguise_self
    disguise = is_disguise_self(spell_resolution.spell_data)
    private_disguise = disguise and decision.get('_disguise_metamagic') == 'subtle'
    sensory_cast = is_minor_illusion(spell_resolution.spell_data) or disguise
    vivid = None if (resume_cast or delayed or (spell_resolution.dice_detail or {}).get('spell_blocked')
        or sensory_cast
        or spell_resolution.target_results) else await narrate_action(
        actor_name=actor_name,
        actor_class=ai_class,
        target_name=spell_resolution.target_name or "目标",
        action_type="spell",
        hit=bool(attack_roll.get("hit")) if attack_roll else False,
        is_crit=bool(attack_roll.get("is_crit")) if attack_roll else False,
        is_fumble=bool(attack_roll.get("is_fumble")) if attack_roll else False,
        spell_name=spell_resolution.spell_name,
        damage=spell_resolution.damage,
        heal_amount=spell_resolution.heal,
        extra_details=spell_attack_detail,
    )
    narration = vivid if vivid else spell_resolution.mechanical_narration
    if (resume_cast or {}).get('hit_reaction'):
        reaction = resume_cast['hit_reaction']
        from services.combat_spell_damage_choice_service import reaction_label
        if not reaction['reaction_effect'].get('cancelled'):
            label = reaction_label(reaction['reaction_type'])
            if reaction['reaction_effect'].get('counterspelled'):
                label += '但被反制'
            narration = f"{reaction['reactor_name']}{label}。" + narration
        spell_dice_result.update(deepcopy(reaction))

    entry = None
    if private_disguise:
        narration = ''
        spell_dice_result = None
    else:
        entry = GameLog(id=str(uuid4()), session_id=session_id,
            role=('player' if manual else 'enemy' if is_enemy else f'companion_{actor_name}'),
            content=narration, log_type='combat', dice_result=spell_dice_result)
        db.add(entry)
    if not manual:
        tick_logs = await resolve_ai_end_of_turn(db, combat=combat,
            session_id=session_id, session=session, actor_name=actor_name, is_enemy=is_enemy,
            enemy=enemy, character=achar, enemies=enemies)
        for log in tick_logs:
            db.add(log)

    flag_modified(session, "game_state")
    from services.combat_source_maneuver_service import refresh_goading_snapshots
    await refresh_goading_snapshots(db, session, spell_resolution.target_state, spell_resolution.aoe_results)
    result = {
        "actor_name": actor_name,
        "actor_id": actor_id,
        "narration": narration,
        "attack_result": attack_roll,
        "damage": spell_resolution.damage,
        "target_id": str(spell_resolution.spell_target) if spell_resolution.spell_target and not private_disguise else None,
        "target_new_hp": spell_resolution.target_new_hp,
        "target_state": spell_resolution.target_state,
        "spell_result": spell_dice_result,
        "target_results": spell_resolution.target_results,
        "dice_result": spell_dice_result,
        "entity_positions": dict(combat.entity_positions or {}),
    }
    if manual:
        from services.combat_spell_confirm_service import _build_caster_state

        slots = dict(achar.spell_slots or {})
        result.update(log_id=entry.id if entry else None, log_role=entry.role if entry else None,
            remaining_slots=slots, heal=spell_resolution.heal,
            caster_state=_build_caster_state(achar, caster_entity_id=actor_id, spell_slots=slots),
            dice_detail=spell_resolution.dice_detail)
    result = await finish_ai_spell_turn(db, session=session, combat=combat, actor_id=actor_id,
        actor_name=actor_name, saved=cast_saved, result=merge_spell_prefix(cast_saved, result))
    paid_terrain_defense = any(
        hazard.get('absorb_elements') or (hazard.get('feather_fall') or {}).get('reaction_spent')
        for target in spell_resolution.target_results or []
        for hazard in (target.get('forced_movement') or {}).get('hazards', []))
    from services.combat_slow_cast_service import is_slow
    remember_result(session, combat, actor_id, cast_saved['turn_token'], result, saved=cast_saved,
        allow_new_defense=bool(sensory_cast or paid_terrain_defense or is_slow(spell_resolution.spell_data)
            or decision.get(AI_ACTION_SOURCE) or decision.get(AI_DISTANT_CURE) or decision.get(TWINNED_CURE_WOUNDS)
            or cast_saved.get('_slow_ai_roll') or cast_saved.get('_slow_ai_completion')))
    await commit_revisioned(db, session, session_changed=bool(result.get('combat_over')), combat_changed=True)
    return result
