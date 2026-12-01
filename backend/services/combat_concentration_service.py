from services.dnd_rules import get_effective_derived
from typing import Optional

from models import GameLog
from services.combat_service import CombatService
from services.dnd_rules import get_incapacitating_reasons
from services.concentration_identity_service import end_concentration_identity

svc = CombatService()


def break_concentration_if_incapacitated(
    char,
    session_id: str,
) -> Optional[GameLog]:
    """End concentration automatically when a character is incapacitated."""
    if 'unconscious' in (getattr(char, 'conditions', None) or []):
        from services.wild_shape_service import end_form
        if (getattr(char, 'class_resources', None) or {}).get('wild_shape_active'): end_form(char)
    if not getattr(char, "concentration", None):
        return None

    reasons = get_incapacitating_reasons(char)
    if not reasons:
        return None

    from services.combat_disguise_service import public_disguise_concentration
    spell_name = char.concentration
    display = public_disguise_concentration(spell_name)
    end_concentration_identity(char)
    reason_text = "、".join(reasons)
    return GameLog(
        session_id=session_id,
        role="system",
        content=f"💔 {char.name} 因【{reason_text}】失去了【{display}】的专注。",
        log_type="dice",
        dice_result={
            "type": "concentration",
            "broke": True,
            "automatic": True,
            "reason": "incapacitated",
            "reasons": reasons,
            "spell_name": spell_name,
        },
    )


async def do_concentration_check(
    char,
    damage: int,
    session_id: str,
    *, session=None, combat=None, continuation=None, context='专注豁免',
) -> Optional[GameLog]:
    """
    受伤后的专注中断检定。
    - 若无专注或伤害为 0，直接返回 None
    - 失败则清除 char.concentration
    - 返回需要写入 DB 的 GameLog，调用方负责 db.add()
    """
    if not char.concentration:
        return None

    automatic_log = break_concentration_if_incapacitated(char, session_id)
    if automatic_log:
        return automatic_log

    if damage <= 0:
        return None

    check = svc.check_concentration(
        character_dict={
            "concentration": char.concentration,
            "derived": get_effective_derived(char),
            "proficient_saves": char.proficient_saves or [],
            "conditions": getattr(char, "conditions", None) or [],
            "condition_durations": getattr(char, "condition_durations", None) or {},
            "hp_current": getattr(char, "hp_current", None),
            "death_saves": getattr(char, "death_saves", None),
        },
        damage=damage,
    )
    if not check:
        return None

    from services.concentration_identity_service import bind_concentration_check
    bind_concentration_check(char, check)

    if session is not None:
        from services.indomitable_service import maybe_auto_reroll_save, can_reroll_save, build_indomitable_prompt, PENDING_INDOMITABLE
        from services.character_control_service import is_ai_controlled
        from services.combat_death_save_service import turn_token
        from services.combat_turn_state_service import get_turn_state, save_turn_state
        check['roll_result'] = maybe_auto_reroll_save(char, check['roll_result'], session=session)
        check['broke'] = not check['roll_result'].get('success', not check['broke'])
        if (combat is not None and continuation and not is_ai_controlled(session, char)
                and can_reroll_save(char, check['roll_result'])):
            prompt = build_indomitable_prompt(char, combat, check['roll_result'], context=context,
                continuation={**continuation, 'kind': 'concentration', 'turn_token': turn_token(combat), 'check': check})
            state = get_turn_state(combat, char.id)
            state[PENDING_INDOMITABLE] = prompt
            save_turn_state(combat, char.id, state)
            return None
    return finish_concentration_check(char, check, session_id)


def finish_concentration_check(char, check, session_id):
    """Apply the selected save without rolling again; caller cleans linked effects."""
    from services.concentration_identity_service import CHECK_KEY, saved_concentration_replaced
    if check.get(CHECK_KEY) and saved_concentration_replaced(char, check):
        return cancelled_concentration_check(char, check, session_id, 'concentration_replaced')
    roll_result = check["roll_result"]
    from services.combat_disguise_service import public_disguise_concentration
    spell_name = check["spell_name"]
    display = public_disguise_concentration(spell_name)
    war_caster_tag = "（战争施法者·优势）" if check.get("war_caster") else ""
    if check["broke"]:
        end_concentration_identity(char)
        message = (
            f"💔 {char.name} 失去了【{display}】的专注！"
            f" CON豁免{war_caster_tag} DC{check['dc']}："
            f"d20={roll_result['d20']}+{roll_result['modifier']}={roll_result['total']} ❌"
        )
    else:
        message = (
            f"🧘 {char.name} 维持了【{display}】的专注。"
            f" CON豁免{war_caster_tag} DC{check['dc']}："
            f"d20={roll_result['d20']}+{roll_result['modifier']}={roll_result['total']} ✅"
        )

    return GameLog(
        session_id=session_id,
        role="system",
        content=message,
        log_type="dice",
        dice_result={
            "type": "concentration",
            "dc": check["dc"],
            "broke": check["broke"],
            "spell_name": spell_name,
            **roll_result,
        },
    )


def cancelled_concentration_check(char, check, session_id, reason):
    check.update(broke=False, cancelled=True, cancellation_reason=reason)
    from services.combat_disguise_service import public_disguise_concentration
    display = public_disguise_concentration(check['spell_name'])
    return GameLog(session_id=session_id, role='system', log_type='dice',
        content=f"{char.name} 原【{display}】专注已结束或被替换。关闭旧豁免，保留已结算伤害，不消耗不屈。",
        dice_result={**check['roll_result'], 'type': 'concentration', 'dc': check['dc'],
            'spell_name': check['spell_name'], 'broke': False, 'cancelled': True, 'cancellation_reason': reason})
