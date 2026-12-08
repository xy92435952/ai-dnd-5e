"""
api.combat.attack_rolls — two-step attack and damage roll endpoints.
"""
from datetime import datetime

from services.combat_reaction_command_service import assert_no_pending_reaction
from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm.attributes import flag_modified

from database import get_db
from models import Character, CombatState, GameLog
from api.deps import assert_can_act, assert_character_in_session, assert_session_access, get_session_or_404, get_user_id
from api.combat._shared import (
    _assert_expected_turn_token,
    _get_ts,
    _broadcast_combat,
    _has_ally_adjacent_to,
    _save_ts,
    svc,
)
from services.combat_attack_damage_service import (
    MissingAttackTarget,
    apply_attack_damage_to_target,
    find_pending_attack,
    resolve_pending_attack_damage,
)
from services.combat_smite_service import build_pending_smite, can_offer_smite
from services.combat_smite_target_service import target_gets_divine_smite_extra_damage
from services.combat_temporary_hp_service import apply_generic_temporary_hp_to_character
from api.combat.schemas import AttackRollRequest, DamageRollRequest
from services.combat_attack_prepare_service import prepare_attack_roll
from services.combat_attack_roll_service import CombatAttackRollError
from services.combat_narrator import narrate_action
from services.combat_outcome_service import check_and_cleanup_combat_outcome
from services.combat_thrown_recovery_service import (
    public_thrown_recovery_pool,
    record_recoverable_thrown_weapon,
)
from services.state_revision_service import commit_revisioned, combat_revision_after_commit
from services.combat_command_service import (
    assert_no_pending_smite, assert_no_pending_attack, assert_no_pending_spell, combat_receipt, remember_combat_response, replay_combat_response,
)
from schemas.combat_responses import CombatActionResult
from schemas.ws_events import CombatUpdate

from api.combat.mutation_route import CombatMutationRoute

router = APIRouter(prefix="/game", tags=["combat"], route_class=CombatMutationRoute)


@router.post("/combat/{session_id}/attack-roll", response_model=CombatActionResult)
async def attack_roll(
    session_id: str,
    req:        AttackRollRequest,
    db: AsyncSession = Depends(get_db),
    user_id: str = Depends(get_user_id),
):
    """两步攻击：先处理护卫，再掷命中骰；命中后由原攻击者确认伤害。"""
    from api.combat._shared import _project_combat_event_for_user
    response = await _execute_attack_roll(session_id, req, db, user_id)
    session = await get_session_or_404(session_id, db)
    return await _project_combat_event_for_user(db, session, user_id, response)


async def _execute_attack_roll(session_id, req, db, user_id, *, continuation=None):
    """
    两步攻击流程 Step 1：仅掷 d20 攻击检定，判定命中/未中/暴击/大失手。
    不掷伤害骰、不扣 HP。结果暂存到 turn_states.pending_attack 供 /damage-roll 使用。
    """
    session = await get_session_or_404(session_id, db)
    await assert_session_access(session, user_id, db)
    receipt_key = f"attack:{req.request_id}"
    payload = req.model_dump(exclude={"d20_value", "second_d20_value", "lucky_d20_value", "bardic_inspiration_roll"})
    if req.maneuver is None:
        payload.pop('maneuver', None)  # Preserve pre-maneuver receipt fingerprints.
    record = combat_receipt(session, receipt_key)
    if record and continuation is None:
        await assert_can_act(session, user_id, record.actor_character_id, db,
                             require_current_turn=False, allow_incapacitated=True)
        from services.combat_active_hit_service import refresh_active_hit_replay

        response = replay_combat_response(record, payload)
        return await refresh_active_hit_replay(db, session, record, response)
    if req.non_lethal and (req.action_type != 'melee' or req.is_ranged):
        raise HTTPException(400, '只有近战攻击可以宣告非致命击倒')
    from services.combat_boss_command_service import assert_no_pending_boss_window
    assert_no_pending_boss_window(session)
    if not session.combat_active:
        raise HTTPException(400, "当前不在战斗中")
    # 多人联机：校验该用户有权操作攻击者
    if continuation is None:
        await assert_can_act(session, user_id, req.entity_id, db)

    combat_result = await db.execute(select(CombatState).where(CombatState.session_id == session_id))
    combat = combat_result.scalars().first()
    if not combat:
        raise HTTPException(404, "战斗状态不存在")

    if str(combat.id) != req.combat_id:
        raise HTTPException(409, "攻击所属战斗已经变化，请刷新")
    _assert_expected_turn_token(combat, req.expected_turn_token, detail_prefix="Attack roll")
    assert_no_pending_attack(combat)
    assert_no_pending_spell(combat)
    assert_no_pending_smite(combat)
    if continuation is None:
        await assert_no_pending_reaction(db, combat)

    if continuation is None:
        await db.refresh(session)
    player    = await db.get(Character, req.entity_id)
    if not player:
        raise HTTPException(404, "攻击者不存在")
    await assert_character_in_session(player, session, db)
    player_id   = req.entity_id
    state       = session.game_state or {}
    enemies     = list(state.get("enemies", []))

    from services.combat_active_protection_service import (
        prepare_active_protection, AttackProtectionPending, save_waiting_attack, save_declaration,
    )
    try:
        prepared = await prepare_attack_roll(
            db,
            combat=combat,
            session=session,
            player=player,
            player_id=player_id,
            target_id=req.target_id,
            action_type=req.action_type,
            is_offhand=req.is_offhand,
            use_war_magic=req.use_war_magic,
            maneuver=req.maneuver,
            weapon_name=req.weapon_name,
            d20_value=None,
            second_d20_value=None,
            use_lucky=req.use_lucky,
            lucky_d20_value=None,
            use_bardic_inspiration=req.use_bardic_inspiration,
            bardic_inspiration_roll=None,
            enemies=enemies,
            before_roll=lambda target: prepare_active_protection(db, session, combat, player, target,
                req, payload, continuation=continuation),
        )
    except AttackProtectionPending as waiting:
        return await save_waiting_attack(db, session, combat, player, req, payload, prompt=waiting.prompt)
    except CombatAttackRollError as exc:
        if continuation is not None:
            save_declaration(combat, player_id, None)
            return await save_waiting_attack(db, session, combat, player, req, payload, cancelled=exc.detail)
        raise HTTPException(exc.status_code, exc.detail) from exc
    prepared.pending_attack.update(combat_id=str(combat.id), turn_token=req.expected_turn_token)
    if req.non_lethal:
        prepared.pending_attack['non_lethal'] = True
    from services.combat_precision_attack_service import offer_precision_attack
    maneuver_prompt = offer_precision_attack(player, combat, prepared.pending_attack,
        origin={'key': receipt_key, 'payload': payload})
    defense_prompt = None
    riposte_prompt = None
    from services.combat_active_hit_service import stage_active_hit, save_active_attack
    if not maneuver_prompt:
        defense_prompt, maneuver_prompt = await stage_active_hit(db, session=session, combat=combat, character=player,
            pending=prepared.pending_attack, origin={'key': receipt_key, 'payload': payload})
    enemy_shield = prepared.pending_attack.pop('_enemy_shield_effect', None)
    enemy_shield_narration = prepared.pending_attack.pop('_enemy_shield_narration', '')
    counterspell_waiting = bool(prepared.pending_attack.get('pending_counterspell'))
    if enemy_shield or counterspell_waiting:
        # The stack may have used another reaction on this same attacker's turn.
        prepared.turn_state = {**_get_ts(combat, player_id), 'pending_attack': prepared.pending_attack}
    attack_roll_result = prepared.pending_attack['attack_roll']
    if not attack_roll_result["hit"] and not maneuver_prompt:
        from services.combat_active_miss_service import stage_active_miss
        riposte_prompt = await stage_active_miss(db, session=session, combat=combat, character=player,
            pending=prepared.pending_attack, origin={'key': receipt_key, 'payload': payload})
        prepared.turn_state.pop("pending_attack", None)
    prepared.turn_state = save_active_attack(combat, player_id, prepared.turn_state, prepared.pending_attack)
    if prepared.weapon_resource and prepared.weapon_resource.get("recoverable"):
        from services.weapon_bond_service import plane_of
        recovery_state = record_recoverable_thrown_weapon(
            session.game_state,
            character_id=str(player.id),
            character_name=player.name,
            weapon_resource=prepared.weapon_resource,
            source="attack_roll",
            plane=plane_of(player, session),
        )
        if recovery_state is not None:
            session.game_state = recovery_state
            flag_modified(session, "game_state")

    # Generate vivid narration for miss / fumble (hit narration done in damage-roll)
    miss_narration = ""
    if not attack_roll_result["hit"] and not maneuver_prompt and not enemy_shield:
        vivid = await narrate_action(
            actor_name=prepared.attacker_name,
            actor_class=prepared.attacker_class,
            target_name=prepared.target_name,
            action_type="attack", hit=False,
            is_fumble=attack_roll_result["is_fumble"],
        )
        if vivid:
            miss_narration = vivid
        else:
            miss_narration = svc._build_narration(
                prepared.attacker_name,
                prepared.target_name,
                attack_roll_result,
                0,
            )
    attack_prepare_result = {
        "type": "attack_prepare",
        "actor_id": str(player_id),
        "actor_name": prepared.attacker_name,
        "target_id": prepared.pending_attack.get("target_id"),
        "target_name": prepared.target_name,
        "action_type": req.action_type,
        "is_offhand": req.is_offhand,
        "is_martial_arts": bool(prepared.pending_attack.get("is_martial_arts")),
        "attack": {
            **attack_roll_result,
            "maneuver": prepared.pending_attack.get('maneuver'),
            "target_conditions": prepared.pending_attack.get("target_conditions", []),
        },
        "hit": attack_roll_result["hit"],
        "is_crit": attack_roll_result["is_crit"],
        "is_fumble": attack_roll_result["is_fumble"],
        "damage_dice": prepared.damage_dice,
        "attacks_made": prepared.turn_state["attacks_made"],
        "attacks_max": prepared.attacks_max,
        "defender_interception": prepared.defender_interception,
        "weapon_resource": prepared.weapon_resource,
        "lucky": attack_roll_result.get("lucky"),
        "bardic_inspiration": attack_roll_result.get("bardic_inspiration"),
        **({'reaction_effect': enemy_shield} if enemy_shield else {}),
    }
    if attack_roll_result["hit"]:
        hit_text = "critically hits" if attack_roll_result["is_crit"] else "hits"
        narration = (
            f"{prepared.attacker_name} attacks {prepared.target_name} and {hit_text} "
            f"({attack_roll_result['attack_total']} vs AC{attack_roll_result['target_ac']})."
        )
    else:
        narration = maneuver_prompt['context'] if maneuver_prompt else miss_narration
    if counterspell_waiting:
        narration = f'{prepared.target_name}已施放护盾术，等待反制。原攻击尚未确认命中，也未掷伤害。'
    elif defense_prompt:
        narration += ' 等待目标选择护盾术，尚未确认命中效果或掷伤害。'
    elif enemy_shield:
        narration = f'{narration} {enemy_shield_narration}'.strip()
    if riposte_prompt:
        narration += ' 等待目标选择是否反击。'

    db.add(GameLog(
        session_id=session_id, role="player",
        content=narration, log_type="combat",
        dice_result=attack_prepare_result,
    ))

    response = {
        "actor_id": str(player_id),
        "combat_id": str(combat.id),
        "combat_revision": combat_revision_after_commit(db, session),
        "action":           "attack_roll",
        "d20":              attack_roll_result["d20"],
        "attack_bonus":     attack_roll_result["attack_bonus"],
        "condition_modifier": attack_roll_result.get("condition_modifier", 0),
        "roll_modifiers":    attack_roll_result.get("roll_modifiers", []),
        "d20_rolls":         attack_roll_result.get("d20_rolls"),
        "selected_d20":      attack_roll_result.get("selected_d20"),
        "other_roll":        attack_roll_result.get("other_roll"),
        "d20_selection":     attack_roll_result.get("d20_selection"),
        "attack_total":     attack_roll_result["attack_total"],
        "target_ac":        attack_roll_result["target_ac"],
        "hit":              attack_roll_result["hit"],
        "is_crit":          attack_roll_result["is_crit"],
        "forced_crit":      attack_roll_result.get("forced_crit"),
        "is_fumble":        attack_roll_result["is_fumble"],
        "cover_bonus":      prepared.cover_bonus,
        "advantage":        prepared.advantage,
        "disadvantage":     prepared.disadvantage,
        "advantage_sources": prepared.advantage_sources,
        "disadvantage_sources": prepared.disadvantage_sources,
        "roll_state":       prepared.roll_state,
        "target_conditions": prepared.pending_attack.get("target_conditions", []),
        "target_name":      prepared.target_name,
        "attacker_name":    prepared.attacker_name,
        "attacks_made":     prepared.turn_state["attacks_made"],
        "attacks_max":      prepared.attacks_max,
        "damage_dice":      prepared.damage_dice,
        "pending_attack_id": prepared.pending_attack_id,
        "pending_maneuver": bool(maneuver_prompt),
        "pending_save": bool(defense_prompt or riposte_prompt),
        "pending_riposte": bool(riposte_prompt),
        "pending_defense": bool(defense_prompt),
        **({'pending_counterspell': counterspell_waiting} if counterspell_waiting or enemy_shield else {}),
        **({'reaction_effect': enemy_shield} if enemy_shield else {}),
        "maneuver": prepared.pending_attack.get('maneuver'),
        "reaction_prompt": defense_prompt or maneuver_prompt or riposte_prompt,
        "defender_interception": prepared.defender_interception,
        "weapon_resource":  prepared.weapon_resource,
        "lucky":            attack_roll_result.get("lucky"),
        "bardic_inspiration": attack_roll_result.get("bardic_inspiration"),
        "class_resources":  player.class_resources or {},
        "thrown_weapon_recovery_pool": public_thrown_recovery_pool(
            (session.game_state or {}).get("thrown_weapon_recovery_pool")
        ),
        "turn_state":       prepared.turn_state,
        "narration":        narration,
        "dice_result":      attack_prepare_result,
        "special_action":   attack_prepare_result,
    }
    remember_combat_response(session, key=receipt_key, combat_id=str(combat.id), actor_id=player_id,
                             payload=payload, response=response)

    await commit_revisioned(db, session, session_changed=bool(counterspell_waiting or enemy_shield), combat_changed=True)
    await _broadcast_combat(
        session,
        combat,
        CombatUpdate(
            actor_id=str(player_id),
            actor_name=prepared.attacker_name,
            narration=narration,
            action="attack_roll",
            target_id=prepared.pending_attack.get("target_id"),
            target_name=prepared.target_name,
            attack_result=attack_prepare_result["attack"],
            dice_result=attack_prepare_result,
            special_action=attack_prepare_result,
            weapon_resource=prepared.weapon_resource,
            reaction_prompt=defense_prompt or maneuver_prompt or riposte_prompt,
            pending_save=bool(defense_prompt or riposte_prompt), pending_riposte=bool(riposte_prompt),
            **({'pending_counterspell': counterspell_waiting} if counterspell_waiting or enemy_shield else {}),
            **({'reaction_effect': enemy_shield} if enemy_shield else {}),
        ),
        db=db,
    )

    return response


@router.post("/combat/{session_id}/damage-roll", response_model=CombatActionResult)
async def damage_roll(
    session_id: str,
    req:        DamageRollRequest,
    db: AsyncSession = Depends(get_db),
    user_id: str = Depends(get_user_id),
):
    """命中确认后掷伤害骰；需要防御反应时等待选择，完成后返回最终伤害。"""
    from api.combat._shared import _project_combat_event_for_user
    response = await _execute_damage_roll(session_id, req, db, user_id)
    session = await get_session_or_404(session_id, db)
    return await _project_combat_event_for_user(db, session, user_id, response)


async def _execute_damage_roll(session_id, req, db, user_id):
    """
    两步攻击流程 Step 2：掷伤害骰，应用伤害/偷袭/狂暴/专长/抗性，扣 HP。
    必须在 /attack-roll 命中后调用。
    """
    session = await get_session_or_404(session_id, db)
    await assert_session_access(session, user_id, db)
    receipt_key = f"damage:{req.pending_attack_id}"
    payload = {"pending_attack_id": req.pending_attack_id}
    record = combat_receipt(session, receipt_key)
    if record:
        from services.enemy_reaction_move_feather_fall_service import require_waiting_ally_replay
        from services.enemy_active_weapon_absorb_service import require_waiting_replay
        from services.enemy_active_sweep_absorb_service import require_waiting_replay as require_sweep_replay

        await assert_can_act(session, user_id, record.actor_character_id, db,
                             require_current_turn=False, allow_incapacitated=True)
        response = replay_combat_response(record, payload)
        if req.non_lethal and not response.get('non_lethal') and not response.get('pending_damage'):
            raise HTTPException(409, '本次伤害已绑定原攻击意图')
        await require_waiting_ally_replay(db, session, receipt_key, response)
        await require_waiting_replay(db, session, receipt_key, response)
        await require_sweep_replay(db, session, receipt_key, response)
        return response
    if not session.combat_active:
        raise HTTPException(400, "当前不在战斗中")

    combat_result = await db.execute(select(CombatState).where(CombatState.session_id == session_id))
    combat = combat_result.scalars().first()
    if not combat:
        raise HTTPException(404, "战斗状态不存在")

    await db.refresh(session)
    assert_no_pending_spell(combat)
    assert_no_pending_smite(combat)
    await assert_no_pending_reaction(db, combat)
    state   = session.game_state or {}
    enemies = list(state.get("enemies", []))

    # ── 读取暂存的 pending_attack ──
    attacker_entity_id, pending = find_pending_attack(
        dict(combat.turn_states or {}),
        req.pending_attack_id,
    )

    if not pending:
        raise HTTPException(404, "未找到待处理的攻击检定，可能已过期或 ID 错误")

    # 多人联机：校验该用户有权操作该 pending_attack 的攻击者
    await assert_can_act(session, user_id, attacker_entity_id, db, allow_incapacitated=True)

    if not pending["hit"]:
        raise HTTPException(400, "该攻击未命中，无法掷伤害骰")
    if pending.get('maneuver_prompt'):
        raise HTTPException(409, '请先完成本次攻击的战技选择。')
    if (pending.get('maneuver') or {}).get('save_pending'):
        raise HTTPException(409, '正在等待目标完成战技豁免选择。')
    if pending.get("combat_id") and pending["combat_id"] != str(combat.id):
        raise HTTPException(409, "待结算攻击不属于当前战斗")
    _assert_expected_turn_token(combat, pending.get("turn_token"), detail_prefix="Damage roll")
    if req.non_lethal:
        if pending.get('is_ranged') or pending.get('is_martial_arts'):
            raise HTTPException(400, '只有近战攻击可以宣告非致命击倒')
        pending['non_lethal'] = True
        ts = _get_ts(combat, attacker_entity_id)
        ts['pending_attack'] = pending
        _save_ts(combat, attacker_entity_id, ts)

    player = await db.get(Character, attacker_entity_id)
    if not player:
        raise HTTPException(404, "攻击者角色不存在")

    await assert_character_in_session(player, session, db)
    player_name = player.name
    from services.combat_weapon_dice_choice_service import WeaponDicePending, pause_active_choice
    try:
        damage_resolution = await resolve_pending_attack_damage(
            db, session=session, combat=combat, player=player, attacker_entity_id=attacker_entity_id,
            pending=pending, enemies=enemies, damage_values=None, has_ally_adjacent_to=_has_ally_adjacent_to)
    except WeaponDicePending as waiting:
        return await pause_active_choice(db, session=session, combat=combat, actor=player, pending=pending, prompt=waiting.prompt)
    except MissingAttackTarget:
        from services.combat_attack_absence_service import cancel_unavailable_attack
        response = cancel_unavailable_attack(db, session, combat, player, pending)
        narration = response['narration']
        await commit_revisioned(db, session, session_changed=False, combat_changed=True)
        await _broadcast_combat(session, combat, CombatUpdate(action='attack', actor_id=attacker_entity_id,
            narration=narration, dice_result=response['dice_result']), db=db)
        return response

    from services.combat_active_damage_service import stage_active_damage
    waiting = await stage_active_damage(db, session=session, combat=combat, character=player,
        pending=pending, resolution=damage_resolution, origin={'key': receipt_key, 'payload': payload})
    if waiting is not None:
        return waiting
    return await finish_attack_damage(db, session=session, combat=combat, player=player,
        pending=pending, damage_resolution=damage_resolution)


async def finish_attack_damage(db, *, session, combat, player, pending, damage_resolution, enemy_absorb=None):
    """Settle a saved damage roll; only internal continuations may bypass the roll step."""
    session_id, attacker_entity_id, player_name = str(session.id), str(player.id), player.name
    receipt_key = f"damage:{pending['pending_attack_id']}"
    payload = {'pending_attack_id': pending['pending_attack_id']}
    enemies = list((session.game_state or {}).get('enemies', []))
    # Build narration (mechanical fallback)
    mechanical_narration = svc._build_narration(
        player_name,
        damage_resolution.target_name,
        damage_resolution.attack_roll_result,
        damage_resolution.total_damage,
    )
    if pending.get("ranged_penalty"):
        mechanical_narration = f"（相邻敌人，远程劣势）{mechanical_narration}"
    if damage_resolution.extra_damage_notes:
        mechanical_narration += f"（{', '.join(damage_resolution.extra_damage_notes)}）"

    # LLM vivid narration (async, fallback to mechanical)
    vivid = await narrate_action(
        actor_name=player_name,
        actor_class=damage_resolution.player_class,
        target_name=damage_resolution.target_name,
        action_type="attack",
        hit=True,
        is_crit=damage_resolution.is_crit,
        damage=damage_resolution.total_damage,
        damage_type=damage_resolution.damage_type,
        extra_details=", ".join(damage_resolution.extra_damage_notes) if damage_resolution.extra_damage_notes else "",
    )
    narration = vivid if vivid else mechanical_narration

    # ── Apply HP ──
    hp_before = {str(player.id): player.hp_current}
    if not damage_resolution.target_is_enemy:
        target_character = await db.get(Character, damage_resolution.target_id)
        if target_character:
            hp_before[str(target_character.id)] = target_character.hp_current
    control_checkpoint = {}
    target_new_hp, conc_log, target_state = await apply_attack_damage_to_target(
        db,
        session_id=session_id,
        enemies=enemies,
        target_id=damage_resolution.target_id,
        target_is_enemy=damage_resolution.target_is_enemy,
        damage=damage_resolution.total_damage,
        session=session,
        is_critical=damage_resolution.is_crit,
        attacker_id=str(attacker_entity_id),
        attacker_is_enemy=False,
        is_melee=not bool(pending.get("is_ranged")), combat=combat,
        non_lethal=bool(pending.get("non_lethal")),
        concentration_continuation={'source': 'active_attack', 'owner_id': str(player.id),
            'pending_attack_id': pending['pending_attack_id'], 'damage_source_id': str(player.id)},
        control_damage_checkpoint=control_checkpoint,
    )
    defer_push = False
    if (pending.get('maneuver') or {}).get('name') == 'pushing' and control_checkpoint.get('control_save_pending'):
        from services.combat_active_after_damage_service import advance_weapon_control_save
        from services.combat_active_aftermath_service import concentration_prompts
        target = await db.get(Character, damage_resolution.target_id)
        if target and not concentration_prompts(combat, player.id, pending['pending_attack_id']):
            await advance_weapon_control_save(db, session=session, combat=combat, owner_id=player.id,
                pending=pending, target=target, checkpoint=control_checkpoint, target_state=target_state)
        defer_push = bool(control_checkpoint.get('control_save_pending'))
    from services.combat_maneuver_save_service import apply_maneuver_condition
    maneuver_effect = await apply_maneuver_condition(db, session=session, combat=combat, pending=pending,
        enemies=enemies, target_state=target_state, defer_pushing=defer_push)
    if maneuver_effect:
        narration += f" {maneuver_effect['narration']}"
        if maneuver_effect['name'] == 'pushing' and target_state:
            target_new_hp = target_state.get('hp_current', target_new_hp)
    target_results = []
    if maneuver_effect and maneuver_effect['name'] == 'pushing':
        target_results.extend(maneuver_effect.get('target_results', []))
    if damage_resolution.target_is_enemy:
        session.game_state = {**(session.game_state or {}), 'enemies': enemies}
        flag_modified(session, "game_state")

    # ── Dark One's Blessing: Warlock gains temp HP on kill ──
    if target_new_hp is not None and target_new_hp <= 0 and damage_resolution.target_is_enemy:
        if damage_resolution.player_derived.get("subclass_effects", {}).get("dark_ones_blessing"):
            cha_mod_val = damage_resolution.player_derived.get("ability_modifiers", {}).get("cha", 0)
            temp_hp = max(1, cha_mod_val + damage_resolution.player_level)
            apply_generic_temporary_hp_to_character(
                player,
                amount=temp_hp,
                source="dark_ones_blessing",
            )
            damage_resolution.extra_damage_notes.append(f"黑暗祝福+{temp_hp}临时HP")

    # ── Clear pending_attack ──
    from services.combat_active_aftermath_service import is_sweep_counter, stage_active_aftermath
    from services.enemy_active_sweep_absorb_service import primary_damage_facts

    sweep_primary = None
    if (pending.get('maneuver') or {}).get('name') == 'sweeping':
        sweep_primary = primary_damage_facts({'target_id': damage_resolution.target_id,
            'total_damage': damage_resolution.total_damage, 'raw_damage': damage_resolution.raw_damage,
            'damage_roll': damage_resolution.damage_roll_result, 'damage_components': damage_resolution.damage_components})
    aftermath_prompt = await stage_active_aftermath(db, combat, player, pending,
        session=session, damage=damage_resolution.total_damage,
        retaliation=(target_state or {}).get('retaliation'), hp_before=hp_before, sweep_primary=sweep_primary,
        control_checkpoint=control_checkpoint, target_state=target_state)
    from services.combat_pushing_move_continuation_service import pushing_ready_shield_binder
    bind_ready_shield = pushing_ready_shield_binder(aftermath_prompt)
    ready_shield_waiting = bool(bind_ready_shield)
    ready_shield_flags = {'pending_counterspell': True, 'pending_defense': True} if ready_shield_waiting else {}
    hostile_hazard_waiting = bool((aftermath_prompt or {}).get('enemy_hazard_absorb_counterspell'))
    push_fall_waiting = bool((aftermath_prompt or {}).get('pushing_feather_fall_counterspell'))
    push_defense_waiting = hostile_hazard_waiting or push_fall_waiting
    push_defense_flags = ({'pending_counterspell': True, 'pending_defense': True, 'pending_damage': True}
        if push_defense_waiting else {})
    sweep_defense_flags = ({'pending_counterspell': True, 'pending_defense': True, 'pending_damage': True}
        if is_sweep_counter(aftermath_prompt) else {})
    sweeping = pending.pop('sweeping_result', None)
    if sweeping:
        narration += f" {sweeping['narration']}"
        if sweeping.get('target_state'):
            target_results.append(sweeping['target_state'])
    aftermath_state = _get_ts(combat, player.id).get("pending_attack") or {}
    ts = _get_ts(combat, attacker_entity_id)
    if not aftermath_prompt:
        ts.pop("pending_attack", None)
    ts["last_attack_target"] = damage_resolution.target_id
    ts["last_attack_is_crit"] = bool(damage_resolution.is_crit)
    _save_ts(combat, attacker_entity_id, ts)

    captured = bool(pending.get('non_lethal') and (target_state or {}).get('life_state') in {'unconscious', 'stable'})
    if captured:
        narration += f" {damage_resolution.target_name} 被非致命击倒。"
    # ── GameLog ──
    attack_log_result = {
        **damage_resolution.attack_roll_result,
        "target_conditions": list(pending.get("target_conditions") or []),
    }
    db.add(GameLog(
        session_id  = session_id,
        role        = "player",
        content     = narration,
        log_type    = "combat",
        created_at  = datetime.utcnow(),
        dice_result = {
            "attack": attack_log_result,
            "attack_already_logged": True,
            **({
                'non_lethal_capture': True, 'target_id': damage_resolution.target_id,
                'actor_character_id': str(attacker_entity_id), 'combat_id': str(combat.id),
            } if captured else {}),
            "damage": damage_resolution.damage_roll_result,
            "sneak_attack": (
                damage_resolution.sneak_attack_damage
                if damage_resolution.sneak_attack_applied
                else None
            ),
            "extra_damage": (
                damage_resolution.extra_damage_notes
                if damage_resolution.extra_damage_notes
                else None
            ),
            "crit_extra": damage_resolution.crit_extra,
            "maneuver_damage": damage_resolution.maneuver_damage,
            "maneuver_effect": maneuver_effect,
            "sweeping_attack": sweeping,
            "target_results": target_results,
            "total_damage": damage_resolution.total_damage,
            "raw_damage": damage_resolution.raw_damage,
            "damage_components": list(damage_resolution.damage_components),
            "damage_resolution_components": list(damage_resolution.damage_resolution_components),
            "damage_type": damage_resolution.damage_type,
            "damage_before_resistance": damage_resolution.damage_before_resistance,
            "damage_after_resistance": damage_resolution.damage_after_resistance,
            "resistance_applied": damage_resolution.resistance_applied,
            "resistance_sources": list(damage_resolution.resistance_sources),
            **({'reaction_effect': enemy_absorb} if enemy_absorb else {}),
        },
    ))
    if conc_log:
        db.add(conc_log)

    if aftermath_prompt:
        followups = {'combat_over': False, 'outcome': None, 'can_smite': False,
            'pending_movement': bool((maneuver_effect or {}).get('pending_movement')),
            'turn_state': _get_ts(combat, attacker_entity_id)}
    else:
        followups = await finish_attack_followups(db, session=session, combat=combat, player=player, pending=pending)
    combat_over, outcome = followups['combat_over'], followups['outcome']
    if combat_over:
        from services.combat_source_maneuver_service import refresh_goading_snapshots
        await refresh_goading_snapshots(db, session, target_state, target_results)

    response = {
        "combat_id": str(combat.id),
        "combat_revision": combat_revision_after_commit(db, session),
        "actor_id": attacker_entity_id,
        "damage_dice":          damage_resolution.damage_dice_expr,
        "damage_rolls":         damage_resolution.damage_rolls,
        "critical_damage_rolls": damage_resolution.damage_roll_result.get("critical_rolls", []),
        "damage_modifier":      damage_resolution.dmg_mod,
        "damage_total":         damage_resolution.damage_roll_result["total"],
        "damage_roll":          damage_resolution.damage_roll_result,
        "maneuver_damage": damage_resolution.maneuver_damage,
        "maneuver_effect": maneuver_effect,
        "sweeping_attack": sweeping,
        "target_results": target_results,
        "crit_extra":           damage_resolution.crit_extra,
        "damage_type":          damage_resolution.damage_type,
        "sneak_attack_dice":    (
            damage_resolution.sneak_attack_dice
            if damage_resolution.sneak_attack_applied
            else None
        ),
        "sneak_attack":         damage_resolution.sneak_attack_applied,
        "sneak_attack_damage":  (
            damage_resolution.sneak_attack_damage
            if damage_resolution.sneak_attack_applied
            else 0
        ),
        "dueling_bonus":        damage_resolution.dueling_bonus,
        "rage_bonus":           damage_resolution.rage_bonus,
        "feat_bonus":           damage_resolution.feat_power_bonus_dmg,
        "extra_damage_notes":   damage_resolution.extra_damage_notes,
        "defender_interception": damage_resolution.attack_roll_result.get("defender_interception"),
        "total_damage":         damage_resolution.total_damage,
        "raw_damage": damage_resolution.raw_damage,
        "damage_components": list(damage_resolution.damage_components),
        "damage_resolution_components": list(damage_resolution.damage_resolution_components),
        "damage_before_resistance": damage_resolution.damage_before_resistance,
        "damage_after_resistance": damage_resolution.damage_after_resistance,
        "resistance_applied":   damage_resolution.resistance_applied,
        "resistance_sources":   list(damage_resolution.resistance_sources),
        "target_new_hp":        target_new_hp,
        "target_state":         target_state,
        "target_id":            damage_resolution.target_id,
        "target_name":          damage_resolution.target_name,
        "narration":            narration,
        "combat_over":          combat_over,
        "outcome":              outcome,
        "can_smite":            followups["can_smite"],
        "pending_movement": followups["pending_movement"] or ready_shield_waiting or push_defense_waiting,
        "pending_save": bool(aftermath_state.get("pending_save")),
        "pending_pushing": bool(aftermath_state.get("pending_pushing")),
        "pending_concentration": bool(aftermath_state.get("pending_concentration")),
        "pending_retaliation": bool(aftermath_state.get("pending_retaliation")),
        "pending_after_damage": bool(aftermath_state.get("pending_after_damage")),
        "reaction_prompt": aftermath_prompt,
        "is_crit":              damage_resolution.is_crit,
        "concentration_check":  conc_log.dice_result if conc_log else None,
        "thrown_weapon_recovery_pool": public_thrown_recovery_pool(
            (session.game_state or {}).get("thrown_weapon_recovery_pool")
        ),
        "turn_state":           {k: v for k, v in followups["turn_state"].items() if k != "pending_active_aftermath"},
        **ready_shield_flags, **push_defense_flags, **sweep_defense_flags,
    }
    if enemy_absorb:
        response.update(action='attack', pending_attack_id=pending['pending_attack_id'],
            actor_name=player_name, attack_result=attack_log_result,
            reaction_effect=enemy_absorb, _turn_state_owner_id=attacker_entity_id)
    if sweeping:
        from services.combat_temporary_hp_service import build_character_target_state
        response['actor_state'] = build_character_target_state(player)
    if not aftermath_prompt:
        from services.combat_banishment_return_attack_service import begin_attack_return
        response = await begin_attack_return(db, session=session, combat=combat,
            player=player, pending=pending, response=response)
        combat_over, outcome = response['combat_over'], response['outcome']
    if combat_over and (session.game_state or {}).get('last_encounter_result'):
        response['encounter_result'] = session.game_state['last_encounter_result']
    if pending.get('non_lethal'):
        response['non_lethal'] = True
    remember_combat_response(session, key=receipt_key, combat_id=str(combat.id), actor_id=attacker_entity_id,
                             payload=payload, response=response)
    if ready_shield_waiting:
        bind_ready_shield(session, combat, aftermath_prompt)
    if hostile_hazard_waiting:
        from services.combat_pushing_hazard_service import bind_enemy_push_origin
        bind_enemy_push_origin(session, combat, aftermath_prompt)
    if push_fall_waiting:
        from services.pushing_feather_fall_counterspell_service import bind_enemy_pushing_fall_damage
        bind_enemy_pushing_fall_damage(session, combat, aftermath_prompt)

    await commit_revisioned(
        db,
        session,
        session_changed=bool(combat_over) or bool(maneuver_effect and maneuver_effect.get('dropped')),
        combat_changed=True,
    )

    await _broadcast_combat(
        session,
        combat,
        CombatUpdate(
            actor_id=str(attacker_entity_id),
            actor_name=player_name,
            narration=response['narration'],
            action="attack",
            encounter_result=response.get('encounter_result'),
            target_id=damage_resolution.target_id,
            target_name=damage_resolution.target_name,
            target_new_hp=target_new_hp,
            target_state=target_state,
            attack_result=attack_log_result,
            damage=damage_resolution.damage_roll_result["total"],
            total_damage=damage_resolution.total_damage,
            raw_damage=damage_resolution.raw_damage,
            damage_components=list(damage_resolution.damage_components),
            damage_resolution_components=list(damage_resolution.damage_resolution_components),
            damage_roll=damage_resolution.damage_roll_result,
            damage_type=damage_resolution.damage_type,
            damage_before_resistance=damage_resolution.damage_before_resistance,
            damage_after_resistance=damage_resolution.damage_after_resistance,
            resistance_applied=damage_resolution.resistance_applied,
            resistance_sources=list(damage_resolution.resistance_sources),
            crit_extra=damage_resolution.crit_extra,
            sneak_attack=damage_resolution.sneak_attack_applied,
            sneak_attack_damage=(
                damage_resolution.sneak_attack_damage
                if damage_resolution.sneak_attack_applied
                else 0
            ),
            extra_damage_notes=damage_resolution.extra_damage_notes,
            maneuver_damage=damage_resolution.maneuver_damage,
            maneuver_effect=maneuver_effect,
            sweeping_attack=sweeping,
            actor_state=response.get('actor_state'),
            target_results=target_results,
            defender_interception=damage_resolution.attack_roll_result.get("defender_interception"),
            weapon_resource=pending.get("weapon_resource"),
            concentration_check=conc_log.dice_result if conc_log else None,
            reaction_prompt=response.get('reaction_prompt'), pending_save=bool(response.get('pending_save')),
            banishment_return=response.get('banishment_return'),
            pending_pushing=bool(aftermath_state.get("pending_pushing")),
            pending_concentration=bool(aftermath_state.get("pending_concentration")),
            pending_retaliation=bool(aftermath_state.get("pending_retaliation")),
            pending_after_damage=bool(aftermath_state.get("pending_after_damage")),
            combat_over=combat_over,
            outcome=outcome,
            **({'pending_movement': True, **ready_shield_flags, **push_defense_flags}
                if ready_shield_waiting or push_defense_waiting else {}),
            **sweep_defense_flags,
            **({'reaction_effect': enemy_absorb, 'pending_attack_id': pending['pending_attack_id']}
                if enemy_absorb else {}),
        ),
        db=db,
    )

    return response


async def finish_attack_followups(db, *, session, combat, player, pending):
    """Run once, after all saved concentration decisions for this attack."""
    session_id, attacker_entity_id = str(session.id), str(player.id)
    from services.combat_banishment_return_hazard_service import has_unfinished_returns
    def waiting_for_returns():
        return {'combat_over': False, 'outcome': None, 'can_smite': False,
            'pending_movement': False, 'turn_state': _get_ts(combat, attacker_entity_id)}
    if has_unfinished_returns(combat):
        return waiting_for_returns()
    enemies = list((session.game_state or {}).get('enemies', []))
    from services.combat_maneuvering_service import offer_maneuver_movement
    movement_prompt = await offer_maneuver_movement(db, session=session, combat=combat, character=player, pending=pending)
    # ── Check combat over ──
    combat_over, outcome = await check_and_cleanup_combat_outcome(
        db,
        session=session,
        session_id=session_id,
        enemies=enemies,
        check_combat_over=svc.check_combat_over,
    )
    if has_unfinished_returns(combat):
        return waiting_for_returns()
    smite_target = next((enemy for enemy in enemies if str(enemy.get("id")) == str(pending['target_id'])), None)
    can_smite = can_offer_smite(player, is_ranged=pending.get("is_ranged", False),
        target=smite_target, combat_over=combat_over)
    ts = _get_ts(combat, attacker_entity_id)
    if can_smite:
        ts["pending_smite"] = build_pending_smite(
            combat,
            target_id=pending['target_id'],
            target_name=pending['target_name'],
            is_crit=pending.get('is_crit', False),
            source="damage_roll",
            target_is_undead_or_fiend=target_gets_divine_smite_extra_damage(
                next((enemy for enemy in enemies if str(enemy.get("id")) == str(pending['target_id'])), None)
            ),
        )
    else:
        ts.pop("pending_smite", None)
    _save_ts(combat, attacker_entity_id, ts)

    return {'combat_over': combat_over, 'outcome': outcome,
        'can_smite': can_smite and not movement_prompt, 'pending_movement': bool(movement_prompt),
        'turn_state': ts}
