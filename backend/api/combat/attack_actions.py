"""
api.combat.attack_actions — 玩家主动战斗动作里的独立分支处理。

把 attacks.py 里最前面的 dash / disengage / help / dodge / offhand
这些“与普通攻击并列、但逻辑独立”的分支拆出来，便于主文件继续收缩。
"""
from fastapi import HTTPException

from models import Character, GameLog, Session, CombatState
from api.combat._shared import _get_ts, _save_ts
from services.character_roster import CharacterRoster
from services.dnd_rules import get_effective_hp_max
from services.combat_action_rules_service import CombatActionRuleError, validate_can_take_action
from services.combat_turn_state_service import record_mobile_dash_difficult_terrain_ignore, add_dash_movement
from services.session_access_service import assert_character_in_session
from services.state_revision_service import commit_revisioned


def is_wake_action(text):
    return text.strip().casefold() in {'唤醒', 'wake'}


async def maybe_handle_pre_attack_action(
    *,
    session_id: str,
    action_text: str,
    target_id: str | None,
    db,
    session: Session,
    combat: CombatState,
    player: Character | None,
    player_id: str,
    player_name: str,
    state: dict,
    enemies: list,
) -> dict | None:
    """处理不会进入普通攻击主流程的前置动作。"""
    ts = _get_ts(combat, player_id)

    if action_text in {'rescue_drag','release_rescue'}:
        from services.combat_rescue_service import resolve_rescue
        return await resolve_rescue(db,session=session,combat=combat,player=player,target_id=target_id,
            turn_state=ts,release=action_text=='release_rescue')

    explicit_wake = is_wake_action(action_text)
    if target_id and (explicit_wake or '协助' in action_text or 'help' in action_text.lower()):
        from services.combat_core_spell_service import resolve_target, field, wake_magical_sleep
        target = await resolve_target(db, enemies, target_id)
        if target and (field(target, 'condition_durations', {}) or {}).get('magical_sleep'):
            if player is None:
                raise HTTPException(403, '只能用当前控制的角色唤醒生物。')
            _assert_player_can_take_basic_action(player, ts)
            if ts['action_used'] or int(ts.get('attacks_made') or 0) > 0:
                raise HTTPException(400, '本回合行动已用尽')
            if isinstance(target, Character):
                await assert_character_in_session(target, session, db)
            from services.banishment_world_service import present_in_scene
            from services.combat_held_item_service import can_reach_adjacent
            from services.dnd_character_rules import is_dead
            from services.weapon_bond_service import plane_of
            if is_dead(target):
                raise HTTPException(409, '目标已死亡，无法唤醒。')
            positions = combat.entity_positions or {}
            if (field(target, 'present', True) is False or not present_in_scene(target, session)
                    or plane_of(player, session) != plane_of(target, session)
                    or not can_reach_adjacent(combat.grid_data, positions.get(str(player_id)), positions.get(str(target_id)))):
                raise HTTPException(400, '唤醒需要触及同一位面 5 尺内的目标，且没有实体阻隔。')
            wake_magical_sleep(target)
            ts['action_used'] = True
            _save_ts(combat, player_id, ts)
            if isinstance(target, dict):
                from sqlalchemy.orm.attributes import flag_modified
                session.game_state = {**state, 'enemies': enemies}
                flag_modified(session, 'game_state')
            conditions = field(target, 'conditions', []) or []
            if 'unconscious' in conditions:
                narration = f"{player_name}用一个动作结束了{field(target, 'name')}的魔法睡眠，目标仍失去意识。"
            else:
                narration = f"{player_name}用一个动作唤醒了{field(target, 'name')}。"
                if 'prone' in conditions:
                    narration += '目标仍处于倒地姿态。'
            db.add(GameLog(session_id=session_id, role='player', content=narration, log_type='combat'))
            await commit_revisioned(db, session, session_changed=False, combat_changed=True)
            return {'action': 'wake', 'narration': narration, 'turn_state': ts, 'target_id': target_id,
                'target_state': {'target_id': target_id, 'conditions': conditions,
                    'condition_durations': field(target, 'condition_durations', {})}, 'combat_over': False, 'outcome': None}
    if explicit_wake:
        raise HTTPException(409, '目标当前没有魔法睡眠。')

    # ── 冲刺 ────────────────────────────────────────────
    if "冲刺" in action_text or "dash" in action_text.lower():
        _assert_player_can_take_basic_action(player, ts)
        if ts["action_used"] or int(ts.get("attacks_made") or 0) > 0:
            raise HTTPException(400, "本回合行动已用尽")
        ts["action_used"] = True
        add_dash_movement(ts)
        ts = record_mobile_dash_difficult_terrain_ignore(
            ts,
            actor_derived=(player.derived or {}) if player else {},
        )
        _save_ts(combat, player_id, ts)
        db.add(GameLog(
            session_id=session_id, role="player",
            content=f"{player_name} 使用「冲刺」行动，本回合移动力翻倍！",
            log_type="combat",
        ))
        await commit_revisioned(db, session, session_changed=False, combat_changed=True)
        return {
            "action": "dash", "narration": f"{player_name} 使用「冲刺」，移动力翻倍！",
            "turn_state": ts, "combat_over": False, "outcome": None,
        }

    # ── 脱离接战 ────────────────────────────────────────
    if "脱离" in action_text or "disengage" in action_text.lower():
        _assert_player_can_take_basic_action(player, ts)
        if ts["action_used"] or int(ts.get("attacks_made") or 0) > 0:
            raise HTTPException(400, "本回合行动已用尽")
        ts["action_used"] = True
        ts["disengaged"] = True
        _save_ts(combat, player_id, ts)
        db.add(GameLog(
            session_id=session_id, role="player",
            content=f"{player_name} 「脱离接战」，本回合移动不会触发借机攻击。",
            log_type="combat",
        ))
        await commit_revisioned(db, session, session_changed=False, combat_changed=True)
        return {
            "action": "disengage", "narration": f"{player_name} 脱离接战。",
            "turn_state": ts, "combat_over": False, "outcome": None,
        }

    # ── 协助 ────────────────────────────────────────────
    if "协助" in action_text or "help" in action_text.lower():
        _assert_player_can_take_basic_action(player, ts)
        if ts["action_used"] or int(ts.get("attacks_made") or 0) > 0:
            raise HTTPException(400, "本回合行动已用尽")
        ts["action_used"] = True
        _save_ts(combat, player_id, ts)

        helped_name = "队友"
        if target_id:
            t_ts = _get_ts(combat, target_id)
            t_ts["being_helped"] = True
            _save_ts(combat, target_id, t_ts)
            tchar = await db.get(Character, target_id)
            if tchar:
                await assert_character_in_session(tchar, session, db)
                helped_name = tchar.name
        else:
            _roster = CharacterRoster(db, session)
            best_cid, best_hp_pct = None, 1.1
            for c in await _roster.companions_alive():
                pct = c.hp_current / max(1, get_effective_hp_max(c))
                if pct < best_hp_pct:
                    best_hp_pct = pct
                    best_cid = c.id
                    helped_name = c.name
            if best_cid:
                t_ts = _get_ts(combat, best_cid)
                t_ts["being_helped"] = True
                _save_ts(combat, best_cid, t_ts)

        db.add(GameLog(
            session_id=session_id, role="player",
            content=f"{player_name} 「协助」{helped_name}，对方下次攻击具有优势！",
            log_type="combat",
        ))
        await commit_revisioned(db, session, session_changed=False, combat_changed=True)
        return {
            "action": "help", "narration": f"{player_name} 协助 {helped_name}。",
            "turn_state": ts, "combat_over": False, "outcome": None,
        }

    # ── 闪避 ────────────────────────────────────────────
    is_dodge = "闪避" in action_text or "dodge" in action_text.lower()
    if is_dodge:
        _assert_player_can_take_basic_action(player, ts)
        if ts["action_used"] or int(ts.get("attacks_made") or 0) > 0:
            raise HTTPException(400, "本回合行动已用尽")
        ts["action_used"] = True
        ts["dodging"] = True
        _save_ts(combat, player_id, ts)
        narration = f"{player_name} 采取了闪避姿态，专注于躲避攻击。"
        db.add(GameLog(session_id=session_id, role="player", content=narration, log_type="combat"))
        await commit_revisioned(db, session, session_changed=False, combat_changed=True)
        return {
            "action": "dodge", "narration": narration,
            "turn_state": ts, "combat_over": False, "outcome": None,
        }

    return None


def _assert_player_can_take_basic_action(player: Character | None, state) -> None:
    from services.combat_action_rules_service import require_slow_action
    require_slow_action(player, state, 'action')
    try:
        validate_can_take_action(player)
    except CombatActionRuleError as exc:
        raise HTTPException(exc.status_code, exc.detail) from exc
