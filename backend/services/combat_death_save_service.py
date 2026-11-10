"""One authoritative death save per actor turn, shared by humans and AI."""
from fastapi import HTTPException
from models import Character, GameLog
from services.dnd_rules import apply_character_healing, default_death_saves, get_life_state, roll_dice
from services.bardic_inspiration_service import (
    BardicInspirationError, spend_bardic_inspiration, apply_bardic_inspiration_to_saving_throw, get_bardic_inspiration_die,
)
from services.combat_command_service import combat_receipt, remember_combat_response
from services.combat_turn_state_service import get_turn_state, save_turn_state
from services.combat_condition_duration_service import expire_turn_start_conditions


def turn_token(combat):
    current = combat.turn_order[combat.current_turn_index or 0]
    return f"{combat.round_number}:{combat.current_turn_index or 0}:{current['character_id']}"


def death_save_key(combat, character_id):
    return f"death-save:{combat.id}:{turn_token(combat)}:{character_id}"


def record_turn_start(combat, character, *, db=None, session_id=None):
    if character is None:
        return
    state = get_turn_state(combat, character.id)
    token = turn_token(combat)
    if state.get("turn_start_token") != token:
        from services.combat_absorb_elements_service import advance_absorb_elements
        advance_absorb_elements(character, combat, phase='start')
        expire_turn_start_conditions(character, turn_token=token)
        state.pop("death_save_resolved_token", None)
        from services.dnd_rules import get_effective_derived
        derived = get_effective_derived(character)
        recovery = derived.get('subclass_effects', {}).get('survivor_healing', 0)
        old_hp = int(character.hp_current or 0)
        state.pop('survivor_healed', None)
        if recovery and 0 < old_hp <= derived.get('hp_max', 0) // 2:
            apply_character_healing(character, recovery)
            state['survivor_healed'] = int(character.hp_current) - old_hp
        state.update(turn_start_token=token, turn_start_hp=int(character.hp_current or 0),
                     turn_start_life_state=get_life_state(character))
        save_turn_state(combat, character.id, state)
        if state.get('survivor_healed', 0) > 0:
            recovery = {'feature': 'survivor', 'character_id': str(character.id),
                'healing': state['survivor_healed'], 'hp_current': character.hp_current,
                'log': f"{getattr(character, 'name', '战士')} 的生存者恢复 {state['survivor_healed']} HP。"}
            if db is not None and session_id is not None:
                db.add(GameLog(session_id=session_id, role='system', content=recovery['log'],
                    log_type='combat', dice_result={'turn_start_recovery': recovery}))
            return recovery


def death_save_due(session, combat, character):
    if character is None or get_life_state(character) != "dying":
        return False
    state = get_turn_state(combat, character.id)
    # Old saves lack a start snapshot; use their current HP for the first resumed turn.
    started_down = state.get("turn_start_token") != turn_token(combat) or state.get("turn_start_hp", 0) <= 0
    started_dying = state.get("turn_start_token") != turn_token(combat) or state.get("turn_start_life_state", "dying") == "dying"
    return started_down and started_dying and combat_receipt(session, death_save_key(combat, character.id)) is None


def resolve_turn_death_save(db, session, combat, char, *, use_bardic_inspiration=False, auto_use_indomitable=False):
    key = death_save_key(combat, char.id)
    record = combat_receipt(session, key)
    if record is not None:
        return record.response
    from services.indomitable_service import PENDING_INDOMITABLE, can_reroll_save, reroll_failed_save, build_indomitable_prompt
    pending = get_turn_state(combat, char.id).get(PENDING_INDOMITABLE)
    if pending:
        if pending['continuation'].get('use_bardic_inspiration') != bool(use_bardic_inspiration):
            raise HTTPException(409, '本次豁免已掷出，请先完成不屈选择。')
        return _pending_death_save_result(combat, char, pending)
    if get_life_state(char) == "dead":
        raise HTTPException(400, "Character is dead and needs a resurrection effect")
    if not death_save_due(session, combat, char):
        raise HTTPException(400, "当前回合无需死亡豁免（角色可能已稳定、死亡，或在本回合中才倒下）")
    bardic_die = get_bardic_inspiration_die(char) if use_bardic_inspiration else None
    if use_bardic_inspiration and bardic_die not in {"d6", "d8", "d10", "d12"}:
        raise BardicInspirationError(400, "No valid Bardic Inspiration die available.")
    record_turn_start(combat, char)
    d20 = roll_dice("1d20")["total"]
    save_roll = {"d20": d20, "total": d20, "success": d20 >= 10, 'dc': 10}
    if use_bardic_inspiration:
        bardic = spend_bardic_inspiration(char,
            bardic_roll=roll_dice(f"1{bardic_die}")["total"], context="death_save")
        save_roll = apply_bardic_inspiration_to_saving_throw(save_roll, bardic_inspiration=bardic, dc=10)
    if can_reroll_save(char, save_roll, death_save=True):
        if auto_use_indomitable:
            save_roll = reroll_failed_save(char, save_roll, roller=roll_dice, death_save=True)
        else:
            pending = build_indomitable_prompt(char, combat, save_roll, context='死亡豁免', continuation={
                'kind': 'death_save', 'turn_token': turn_token(combat), 'use_bardic_inspiration': bool(use_bardic_inspiration)})
            state = get_turn_state(combat, char.id)
            state[PENDING_INDOMITABLE] = pending
            save_turn_state(combat, char.id, state)
            return _pending_death_save_result(combat, char, pending)
    return finish_turn_death_save(db, session, combat, char, save_roll, use_bardic_inspiration=use_bardic_inspiration)


def _pending_death_save_result(combat, char, pending):
    save = pending['save_result']
    from services.pact_tome_lifecycle_service import mark_tome_death
    mark_tome_death(char)
    target = _build_death_save_target_state(char, char.id)
    dice = {'type': 'death_save', 'd20': save['d20'], 'total': save['total'], 'outcome': 'awaiting_choice'}
    return {**dice, 'pending_save': True, 'character_id': char.id, 'character_name': char.name,
        'target_id': char.id, 'target_state': target, 'death_saves': char.death_saves,
        'class_resources': char.class_resources, 'narration': pending['context'], 'log_msg': pending['context'],
        'dice_result': dice, 'death_save': dice, 'reaction_prompt': pending,
        'turn_state': get_turn_state(combat, char.id), 'combat_id': str(combat.id)}


def finish_turn_death_save(db, session, combat, char, save_roll, *, use_bardic_inspiration=False):
    key = death_save_key(combat, char.id)
    d20 = save_roll['d20']
    saves = dict(char.death_saves or default_death_saves())
    recovered = apply_character_healing(char, 1) if d20 == 20 else None
    if recovered and recovered['hp_after'] > 0:
        saves = default_death_saves()
        outcome = "revive"
    elif d20 == 1 or not save_roll["success"]:
        saves["failures"] = min(3, saves.get("failures", 0) + (2 if d20 == 1 else 1))
        char.death_saves = saves
        outcome = "dead" if saves["failures"] >= 3 else "failure"
    else:
        saves["successes"] = min(3, saves.get("successes", 0) + 1)
        outcome = "stable" if saves["successes"] >= 3 else "success"
        char.death_saves = ({"successes": 0, "failures": 0, "stable": True} if outcome == "stable" else saves)
    target = _build_death_save_target_state(char, char.id)
    result = {"type": "death_save", "character_id": char.id, "character_name": char.name,
        "target_id": char.id, "target_name": char.name, "d20": d20, "total": save_roll["total"],
        "save_succeeded": d20 != 1 and (d20 == 20 or save_roll["success"]), "outcome": outcome,
        "successes": saves.get("successes", 0), "failures": saves.get("failures", 0),
        "revived": outcome == "revive", "dead": outcome == "dead", "stable": outcome == "stable",
        "hp_current": char.hp_current, "hp": char.hp_current, "death_saves": char.death_saves,
        **({'healing_blocked': recovered['healing_blocked']} if recovered and recovered.get('healing_blocked') else {}),
        "class_resources": char.class_resources or {}, "life_state": get_life_state(char), "target_state": target,
        **({"bardic_inspiration": save_roll["bardic_inspiration"]} if save_roll.get("bardic_inspiration") else {})}
    if save_roll.get('indomitable'):
        result['indomitable'] = save_roll['indomitable']
    labels = {"revive": "自然 20，恢复 1 HP", "dead": "累计三次失败，死亡", "stable": "累计三次成功，已稳定", "success": "成功", "failure": "失败"}
    message = f"{char.name} 死亡豁免 d20={d20}：{labels[outcome]}。"
    db.add(GameLog(session_id=session.id, role="system", content=message, log_type="dice", dice_result=result))
    state = get_turn_state(combat, char.id)
    state["death_save_resolved_token"] = turn_token(combat)
    save_turn_state(combat, char.id, state)
    response = {**result, "log_msg": message, "narration": message, "death_save": result,
        "dice_result": result, "special_action": result, "turn_state": state,
        "combat_id": str(combat.id), "combat_revision": int(session.combat_revision or 0) + 1}
    payload = {"character_id": char.id, "combat_id": str(combat.id),
        "expected_turn_token": turn_token(combat), "use_bardic_inspiration": bool(use_bardic_inspiration)}
    remember_combat_response(session, key=key, combat_id=str(combat.id), actor_id=char.id, payload=payload, response=response)
    return response


def _build_death_save_target_state(char: Character, character_id: str) -> dict:
    state = {
        "target_id": character_id,
        "character_id": character_id,
        "target_name": char.name,
        "character_name": char.name,
        "hp_current": char.hp_current,
        "new_hp": char.hp_current,
        "death_saves": char.death_saves,
        "conditions": char.conditions or [],
        "life_state": get_life_state(char),
    }
    if char.class_resources:
        state["class_resources"] = char.class_resources
    return state
