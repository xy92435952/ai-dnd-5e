"""
StateApplicator — 将 WF3 返回的 state_delta 应用到数据库
==========================================================
职责：
  - 解析 DM Agent 返回的 state_delta JSON
  - 更新 Character（HP / 条件 / 法术位 / 濒死豁免 / 专注）
  - 更新 CombatState 中的敌人状态（HP / 条件 / 死亡）
  - 处理战斗触发（combat_trigger）和战斗结束（combat_end）
  - 将所有变化写入 GameLog

设计原则：
  - 所有 HP 变化都做边界校验（不超 max，不低于 0）
  - 遇到找不到的实体 ID 时记录警告，不抛异常
  - 返回 ApplyResult 供 API 层决定下一步（触发战斗/结束战斗/继续）
"""

import json
import logging
from uuid import uuid4
from fastapi import HTTPException
from pydantic import ValidationError
from typing import Optional

from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm.attributes import flag_modified

from models import Module
from models.character import Character
from models.session import Session, CombatState
from services.campaign_delta import apply_campaign_delta, normalize_campaign_delta
from services.dnd_rules import apply_character_damage, apply_character_healing, stabilize_character
from services.exploration_concentration_service import end_incapacitated_concentration
from services.exploration_rules_service import (
    resolve_trap_attack,
    apply_trap_resolution_to_target,
    resolve_trap_trigger,
    resolve_trap_disarm,
)
from services.exploration_reaction_service import maybe_create_feather_fall_prompt
from services.feather_fall_service import FeatherFallError
from services.state_apply_result import ApplyResult
from services.location_graph_service import (
    apply_location_update,
    build_location_graph_context,
    tag_player_choices_with_location_exits,
)
from services.loot_service import ensure_loot_state
from services.module_content import get_module_content
from services.state_log_service import append_session_history, write_game_logs
from services.graphs.dm_agent_output_validator import validate_dm_output_adjudication
from schemas.gameplay import WorldPatch
from services.world_state_service import apply_world_patch

logger = logging.getLogger(__name__)


class StateApplicator:

    def __init__(self, db: AsyncSession):
        self.db = db

    # ─────────────────────────────────────────────
    # 主入口
    # ─────────────────────────────────────────────

    async def apply(
        self,
        session: Session,
        result_json: str,
        characters: list[Character],
        combat_state: Optional[CombatState] = None,
        actor_user_id: str | None = None,
        source_action_id: str | None = None,
        time_paid_activity_id: str | None = None,
        narrative_origin: dict | None = None,
    ) -> ApplyResult:
        """
        解析 WF3 返回的完整 JSON，应用所有状态变化。

        Args:
            session:       当前游戏会话
            result_json:   WF3 返回的 result 字段（完整 JSON 字符串）
            characters:    本次会话的所有角色（玩家+队友）
            combat_state:  当前战斗状态（战斗中）或 None

        Returns:
            ApplyResult，包含叙述文本和触发/结束战斗标志
        """
        ar = ApplyResult()

        try:
            data = json.loads(result_json)
        except Exception as e:
            ar.errors.append(f"result JSON 解析失败: {e}")
            ar.narrative = "（DM 回应解析失败，请重试）"
            return ar

        # Enforce the boundary again at the writer, including alternate graph
        # clients and imported results that did not run the normal graph validator.
        if not isinstance(data, dict):
            ar.errors.append("DM result must be an object")
            ar.narrative = "（DM 回应格式错误，请重试）"
            return ar
        data, _warnings = validate_dm_output_adjudication(
            data, {"combat_active": bool(session.combat_active),
                   "game_state": {"location_graph_context": build_location_graph_context(session.game_state)}},
        )

        # 提取展示字段
        ar.narrative           = data.get("narrative", "")
        ar.action_type         = data.get("action_type", "unknown")
        ar.companion_reactions = data.get("companion_reactions", "")
        ar.dice_display        = data.get("dice_results", [])
        ar.player_choices      = data.get("player_choices", [])
        ar.needs_check         = data.get("needs_check", {"required": False})

        delta = data.get("state_delta", {})

        from services.gameplay_domain import read_gameplay_state
        if read_gameplay_state(session).adjudication.exploration_consequences:
            raise HTTPException(409, "请先完成当前探索后果，不能开始另一项行动")

        # A check declaration is stripped by the validator above. Completed actions
        # may now persist durable world facts and advance the same clock as rests.
        source_action_id = source_action_id or str(uuid4())
        try:
            patch = WorldPatch.model_validate(delta.get("world_changes") or {})
            minutes = delta.get("time_cost_minutes") or 0
            if isinstance(minutes, bool) or not isinstance(minutes, int) or not 0 <= minutes <= 1440:
                raise ValueError("Invalid action time cost")
        except (ValidationError, ValueError) as exc:
            raise HTTPException(502, "DM 世界变化格式无效，当前行动未提交，请重试") from exc
        from services.banishment_world_service import present_in_scene
        present_characters = [character for character in characters if present_in_scene(character, session)]
        elapsed_minutes = 0
        if time_paid_activity_id:
            from services.narrative_activity_service import assert_activity_time_paid
            assert_activity_time_paid(session, time_paid_activity_id, result_json, minutes)
        elif minutes and not session.combat_active:
            from services.exploration_interval_service import advance_exploration_minutes
            timing, _ = await advance_exploration_minutes(self.db, session, minutes, source_action_id=source_action_id,
                actor_user_id=actor_user_id, resolved_check_id=source_action_id)
            elapsed_minutes = timing['elapsed_minutes']
        if patch.entities or patch.facts or patch.rest_conditions is not None or patch.location_rest_conditions:
            if patch.entities:
                from services.world_entity_reconciliation import canonicalize_npc_patch
                patch = canonicalize_npc_patch(session, patch, characters, await self._get_session_module_content(session))
            apply_world_patch(session, patch, source_action_id=source_action_id)
            from services.stoneskin_presence_service import reconcile_retained_stoneskin
            await reconcile_retained_stoneskin(self.db, session)

        # 建立角色索引（id → Character 对象）
        char_map = {str(c.id): c for c in present_characters}
        from services.character_control_service import character_operator
        self._reaction_operators = {
            str(c.id): await character_operator(self.db, session, c) for c in present_characters
        }

        if not session.combat_active and combat_state is None:
            from services.exploration_consequence_service import apply_exploration_consequences
            completed_ai_turns = await apply_exploration_consequences(self, session, data, present_characters, ar,
                actor_user_id=actor_user_id, source_action_id=source_action_id, narrative_origin=narrative_origin)
            if elapsed_minutes and not ar.combat_triggered and not (ar.needs_check or {}).get('required'):
                from services.exploration_appearance_observer_service import observe_active_disguises
                await observe_active_disguises(self.db, session, resolved_check_id=source_action_id)
            self._append_session_history(session, ar)
            # Each AI segment is logged only when its own effects have finished.
            await self._write_logs(session, ar, {**data, 'ai_turns': completed_ai_turns})
            return ar

        # ── 应用角色状态变化 ──
        for char_delta in delta.get("characters", []):
            await self._apply_character_delta(char_delta, char_map, session)

        # ── 应用 AI 回合中的状态变化 ──
        for ai_turn in data.get("ai_turns", []):
            sub_delta = ai_turn.get("state_delta", {})
            for char_delta in sub_delta.get("characters", []):
                await self._apply_character_delta(char_delta, char_map, session)
            for trap_update in sub_delta.get("trap_updates", []):
                self._apply_trap_update_delta(trap_update, session)
            for trap_delta in sub_delta.get("trap_triggers", []):
                if ar.exploration_reaction_prompt:
                    break
                self._apply_trap_trigger_delta(
                    trap_delta,
                    char_map,
                    ar,
                    session,
                    actor_user_id=actor_user_id,
                )
            for attack_delta in sub_delta.get("trap_attacks", []):
                if ar.exploration_reaction_prompt:
                    break
                self._apply_trap_attack_delta(attack_delta, char_map, ar, session)
            for disarm_delta in sub_delta.get("trap_disarms", []):
                self._apply_trap_disarm_delta(disarm_delta, char_map, ar, session, actor_user_id=actor_user_id)
            for character in present_characters:
                await end_incapacitated_concentration(self.db, session, character)
            if combat_state:
                for enemy_delta in sub_delta.get("enemies", []):
                    self._apply_enemy_delta(enemy_delta, session)
            ar.dice_display.extend(ai_turn.get("dice_results", []))

        # ── 应用敌人状态变化 ──
        if combat_state:
            for enemy_delta in delta.get("enemies", []):
                self._apply_enemy_delta(enemy_delta, session)

        # ── 金币变化 ──
        for gold_delta in delta.get("gold_changes", []):
            await self._apply_gold_change(gold_delta, char_map)

        if delta.get("loot_discoveries"):
            parsed_module = await self._get_session_module_content(session)
            ready_rewards = []
            for loot_delta in delta.get("loot_discoveries", []):
                reward = self._apply_loot_discovery_delta(loot_delta, session, parsed_module)
                if reward and reward not in ready_rewards:
                    ready_rewards.append(reward)
            if ready_rewards:
                ar.narrative += "\n\n【待领取奖励】" + "、".join(ready_rewards) + "。请在战利品中领取，领取后才计入背包。"

        for trap_update in delta.get("trap_updates", []):
            self._apply_trap_update_delta(trap_update, session)

        for trap_delta in delta.get("trap_triggers", []):
            if ar.exploration_reaction_prompt:
                break
            self._apply_trap_trigger_delta(
                trap_delta,
                char_map,
                ar,
                session,
                actor_user_id=actor_user_id,
            )

        for attack_delta in delta.get("trap_attacks", []):
            if ar.exploration_reaction_prompt:
                break
            self._apply_trap_attack_delta(attack_delta, char_map, ar, session)

        for disarm_delta in delta.get("trap_disarms", []):
            self._apply_trap_disarm_delta(disarm_delta, char_map, ar, session, actor_user_id=actor_user_id)
        for character in present_characters:
            await end_incapacitated_concentration(self.db, session, character)

        await self._finish_state_delta(session, data, characters, combat_state, ar)

        # The final clock tick hands off positions before the location update.
        # Resolve a saved fall only in the physical scene that remains afterward.
        if ar.combat_ended and combat_state is not None:
            from services.feather_fall_expiration_service import finish_battle_exit_feather_fall_expirations
            expiration = await finish_battle_exit_feather_fall_expirations(self.db, session, combat_state,
                narrative_action_id=source_action_id, actor_user_id=actor_user_id, narrative_origin=narrative_origin)
            ar.feather_fall_expiration_results = expiration.get('feather_fall_expiration_results', [])
            if prompt := expiration.get('exploration_reaction_prompt'):
                from services.exploration_consequence_service import defer_narrative_exit
                ar.exploration_reaction_prompt = prompt
                defer_narrative_exit(session, characters, ar, actor_user_id=actor_user_id,
                    source_action_id=source_action_id)

        # ── 写入会话历史 ──
        self._append_session_history(session, ar)

        # ── 写入 GameLog ──
        await self._write_logs(session, ar, data)

        return ar

    async def _settle_skill_whispers(self, session, data, characters, ar):
        from services.passive_whisper_service import settle_passive_whispers

        ar.pending_whisper_logs = await settle_passive_whispers(self.db, session, characters,
            await self._get_session_module_content(session), data.get('skill_whispers') or [],
            action_visibility=data.get('visibility') if isinstance(data.get('visibility'), dict) else None)

    async def _finish_state_delta(self, session, data, characters, combat_state, ar):
        delta = data.get("state_delta", {})
        # ── 位置变化（自然语言战斗中的移动）──
        if combat_state:
            for pc in delta.get("position_changes", []):
                eid = str(pc.get("id", ""))
                new_pos = pc.get("position")
                if eid and new_pos and isinstance(new_pos, dict):
                    positions = dict(combat_state.entity_positions or {})
                    x, y = new_pos.get("x", 0), new_pos.get("y", 0)
                    if 0 <= x < 20 and 0 <= y < 12:
                        positions[eid] = {"x": x, "y": y}
                        from services.mending_contact_events_service import forget_displaced_contacts
                        forget_displaced_contacts(session, combat_state.entity_positions, positions)
                        combat_state.entity_positions = positions
                        logger.info(f"位置变化: {eid[:8]} → ({x},{y}) | {pc.get('reason','')}")

        # ── 战斗触发 ──
        if delta.get("combat_trigger"):
            ar.combat_triggered  = True
            ar.initial_enemies   = delta.get("initial_enemies", [])

        # ── 战斗结束 ──
        if delta.get("combat_end"):
            ar.combat_ended     = True
            ar.combat_end_result = delta.get("combat_end_result")
            from services.long_casting_clock_service import leave_combat_clock
            await leave_combat_clock(self.db, session, combat_state)
            session.combat_active = False

        # ── 场景推进 ──
        from services.world_state_service import current_location_id
        previous_location_id = current_location_id(session)
        previous_scene = session.current_scene
        if ar.action_type == 'movement' or delta.get('scene_advance'):
            from services.gameplay_domain import invalidate_physical_scene
            invalidate_physical_scene(session)
        if delta.get("scene_advance") and delta.get("new_scene_hint"):
            session.current_scene = delta["new_scene_hint"]

        # ── Living Campaign State（v0.11）──
        campaign_delta = dict(data.get("campaign_delta") or {})
        if delta.get("clues_add") and "clues_add" not in campaign_delta:
            campaign_delta["clues_add"] = delta.get("clues_add")
        if delta.get("scene_vibe") and "scene_vibe" not in campaign_delta:
            campaign_delta["scene_vibe"] = delta.get("scene_vibe")

        normalized_campaign_delta = normalize_campaign_delta(campaign_delta)
        scene_vibe = normalized_campaign_delta.get("scene_vibe")
        if scene_vibe:
            gs = dict(session.game_state or {})
            gs["scene_vibe"] = scene_vibe
            module = await self.db.get(Module, session.module_id) if session.module_id and hasattr(self.db, "get") else None
            gs = apply_location_update(
                gs,
                get_module_content(module),
                location_name=scene_vibe.get("location"),
                location_id=scene_vibe.get("location_id"),
                route=scene_vibe.get("route") if isinstance(scene_vibe.get("route"), dict) else None,
            )
            if previous_location_id != (gs.get('location_graph') or {}).get('current_location_id'):
                # Invalidate while the session still identifies the old site.
                # The DM action label does not establish spatial continuity.
                from services.gameplay_domain import invalidate_physical_scene
                invalidate_physical_scene(session)
                gs = {**session.game_state, 'scene_vibe': scene_vibe, 'location_graph': gs['location_graph']}
            session.game_state = gs
            flag_modified(session, "game_state")
            graph = gs.get("location_graph") or {}
            current_node = next((node for node in graph.get("nodes", [])
                                 if node.get("id") == graph.get("current_location_id")), None)
            if current_node and (ar.action_type == "movement" or delta.get("scene_advance")
                                 or current_node.get("name") != (session.current_scene or "")):
                session.current_scene = current_node["name"]
            if previous_location_id != current_location_id(session):
                from services.physical_space_service import bind_authored_physical_scene
                bind_authored_physical_scene(session, module, characters)
            elif ar.action_type != 'movement' and not delta.get('scene_advance'):
                from services.physical_space_service import rename_physical_scene
                rename_physical_scene(session, previous_scene)

        if any(normalized_campaign_delta.get(key) for key in (
            "quest_updates",
            "npc_updates",
            "companion_updates",
            "key_decisions_add",
            "world_flags_set",
            "clues_add",
        )):
            session.campaign_state = apply_campaign_delta(
                session.campaign_state or {},
                normalized_campaign_delta,
            )
            flag_modified(session, "campaign_state")

        from services.quest_reward_status import expire_completed_quest_hints, sync_quest_reward_status
        from services.world_entity_reconciliation import sync_npc_combat_state
        sync_quest_reward_status(session)
        if not ar.needs_check.get("required"):
            expire_completed_quest_hints(session, [q["quest"] for q in normalized_campaign_delta["quest_updates"] if q.get("next_step")])
        sync_npc_combat_state(session)

        ar.player_choices = tag_player_choices_with_location_exits(
            ar.player_choices,
            session.game_state or {},
        )

        from services.progression_service import evaluate_milestones
        from services.character_roster import CharacterRoster
        from services.gameplay_domain import read_gameplay_state
        if read_gameplay_state(session).progression.milestones:
            evaluate_milestones(session, await CharacterRoster(self.db, session).party())


    # ─────────────────────────────────────────────
    # 角色状态变化
    # ─────────────────────────────────────────────

    async def _apply_character_delta(
        self,
        delta: dict,
        char_map: dict[str, Character],
        session: Session,
    ) -> None:
        char_id = str(delta.get("id", ""))
        char = char_map.get(char_id)
        if not char:
            logger.warning(f"state_delta 包含未知角色 ID: {char_id}")
            return

        # HP 变化（边界保护）
        hp_change = int(delta.get("hp_change", 0))
        if hp_change != 0:
            if hp_change < 0:
                apply_character_damage(char, abs(hp_change))
            else:
                apply_character_healing(char, hp_change)
            # End immediately on falling unconscious, even if this same delta
            # subsequently revives the character or removes the condition.
            await end_incapacitated_concentration(self.db, session, char)

        # 条件管理
        conditions = set(char.conditions or [])
        for c in delta.get("conditions_add", []):
            conditions.add(c)
        for c in delta.get("conditions_remove", []):
            conditions.discard(c)
        char.conditions = list(conditions)
        await end_incapacitated_concentration(self.db, session, char)

        # 法术位消耗
        slots_used = delta.get("spell_slots_used", {})
        if slots_used:
            current_slots = dict(char.spell_slots or {})
            for slot_level, count in slots_used.items():
                current = current_slots.get(slot_level, 0)
                current_slots[slot_level] = max(0, current - int(count))
            char.spell_slots = current_slots

        # 濒死豁免
        ds_change = delta.get("death_saves")
        if ds_change:
            ds = dict(char.death_saves or {"successes": 0, "failures": 0, "stable": False})
            ds["successes"] = min(3, ds.get("successes", 0) + int(ds_change.get("successes_add", 0)))
            ds["failures"]  = min(3, ds.get("failures", 0)  + int(ds_change.get("failures_add", 0)))
            if ds_change.get("stabilized"):
                ds = stabilize_character(char)
            elif ds_change.get("revived"):
                apply_character_healing(char, 1)
                ds = char.death_saves
            else:
                char.death_saves = ds
            await end_incapacitated_concentration(self.db, session, char)

        # 鼓舞（inspiration）
        if delta.get("inspiration_gained"):
            # 预留字段，Character 模型后续可加 has_inspiration
            pass

    # ─────────────────────────────────────────────
    # 金币变化
    # ─────────────────────────────────────────────

    async def _get_session_module_content(self, session: Session) -> dict:
        module = (
            await self.db.get(Module, session.module_id)
            if session.module_id and hasattr(self.db, "get")
            else None
        )
        return get_module_content(module)

    def _apply_loot_discovery_delta(
        self,
        delta: dict,
        session: Session,
        parsed_module: dict,
    ) -> str | None:
        if not isinstance(delta, dict):
            delta = {"name": str(delta or "")}

        loot_id = str(delta.get("loot_id") or delta.get("id") or "").strip()
        loot_name = str(delta.get("name") or delta.get("item") or delta.get("reward") or "").strip()
        if not loot_id and not loot_name:
            logger.warning("loot_discoveries entry missing id/name")
            return

        game_state = dict(session.game_state or {})
        pool = game_state.get("loot_pool")
        if not isinstance(pool, dict) or not isinstance(pool.get("items"), list):
            game_state = ensure_loot_state(game_state, parsed_module)
            pool = game_state.get("loot_pool")

        items = list((pool or {}).get("items") or [])
        target = self._find_loot_item(items, loot_id=loot_id, loot_name=loot_name)
        if not target:
            logger.warning("loot_discoveries references unknown loot: %s%s", loot_id, loot_name)
            return
        if target.get("status") == "claimed":
            return

        target["status"] = "available"
        target["discovered"] = True
        if delta.get("reason"):
            target["discovery_reason"] = str(delta.get("reason"))
        if delta.get("source"):
            target["discovery_source"] = str(delta.get("source"))
        if delta.get("description") and not target.get("description"):
            target["description"] = str(delta.get("description"))

        pool["items"] = items
        game_state["loot_pool"] = pool
        session.game_state = game_state
        flag_modified(session, "game_state")
        return target["name"]

    def _find_loot_item(
        self,
        items: list[dict],
        *,
        loot_id: str = "",
        loot_name: str = "",
    ) -> dict | None:
        normalized_name = self._normalize_loot_lookup(loot_name)
        for item in items:
            if not isinstance(item, dict):
                continue
            if loot_id and str(item.get("id")) == loot_id:
                return item
            if normalized_name and self._normalize_loot_lookup(item.get("name")) == normalized_name:
                return item
        return None

    def _normalize_loot_lookup(self, value) -> str:
        return " ".join(str(value or "").strip().lower().split())

    # Exploration trap triggers.
    def _apply_trap_update_delta(self, delta: dict, session: Session) -> None:
        if not isinstance(delta, dict):
            return

        trap_data = delta.get("trap") if isinstance(delta.get("trap"), dict) else delta
        trap_id = self._trap_id_from_update(trap_data)
        if not trap_id:
            logger.warning("trap_updates missing trap id/name")
            return

        game_state = dict(session.game_state or {})
        trap_states = dict(game_state.get("trap_states") or {})
        if self._trap_update_removes(delta):
            trap_states.pop(trap_id, None)
            game_state["trap_states"] = trap_states
            session.game_state = game_state
            flag_modified(session, "game_state")
            return

        existing = dict(trap_states.get(trap_id) or {})
        status = str(delta.get("status") or trap_data.get("status") or "").strip().lower()
        update = {
            "id": trap_id,
            "name": str(trap_data.get("name") or existing.get("name") or trap_id),
            "scene_id": str(
                delta.get("scene_id")
                or delta.get("scene_key")
                or trap_data.get("scene_id")
                or existing.get("scene_id")
                or session.current_scene
                or ""
            ),
        }
        for key in (
            "discovered",
            "hidden",
            "armed",
            "disarmed",
            "triggered",
            "disabled",
        ):
            value = delta.get(key, trap_data.get(key))
            if value is not None:
                update[key] = bool(value)

        if status:
            update["status"] = status
            update.update(self._trap_status_flags(status))

        notes = delta.get("notes", trap_data.get("notes"))
        if notes is not None:
            update["notes"] = str(notes)
        source = delta.get("source", trap_data.get("source"))
        if source is not None:
            update["source"] = str(source)

        existing.update(update)
        trap_states[trap_id] = existing
        game_state["trap_states"] = trap_states
        session.game_state = game_state
        flag_modified(session, "game_state")

    def _trap_update_removes(self, delta: dict) -> bool:
        status = str(delta.get("status") or "").strip().lower()
        return bool(delta.get("remove") or delta.get("removed") or status == "removed")

    def _trap_status_flags(self, status: str) -> dict:
        if status == "hidden":
            return {"hidden": True, "discovered": False}
        if status == "discovered":
            return {"hidden": False, "discovered": True}
        if status == "armed":
            return {"armed": True, "disarmed": False, "disabled": False}
        if status == "disarmed":
            return {"disarmed": True, "armed": False, "disabled": True}
        if status == "triggered":
            return {"triggered": True, "armed": False}
        if status == "reset":
            return {"armed": True, "disarmed": False, "triggered": False, "disabled": False}
        return {}

    def _apply_trap_trigger_delta(
        self,
        delta: dict,
        char_map: dict[str, Character],
        ar: ApplyResult,
        session: Session,
        *,
        actor_user_id: str | None = None,
        source_action_id: str | None = None,
        source_kind: str = 'trap_trigger',
    ) -> dict | None:
        if not isinstance(delta, dict):
            return

        trap = delta.get("trap") if isinstance(delta.get("trap"), dict) else delta
        trap_id = self._trap_id_from_data(trap)
        if self._trap_is_disarmed(session, trap_id):
            logger.info("ignored disarmed trap trigger: session=%s trap=%s", session.id, trap_id)
            return

        target_id = str(
            delta.get("target_character_id")
            or delta.get("character_id")
            or delta.get("target_id")
            or delta.get("id")
            or ""
        )
        target = char_map.get(target_id)
        if not target:
            logger.warning(f"trap_triggers contains unknown character ID: {target_id}")
            return

        from services.exploration_indomitable_service import prepare_exploration_save, maybe_create_indomitable_prompt
        resolution = prepare_exploration_save(session, target, resolve_trap_trigger(trap, target))
        prompt = maybe_create_indomitable_prompt(session=session, target=target, trap=trap, resolution=resolution,
            operator_user_ids=getattr(self, '_reaction_operators', None), trigger_actor_user_id=actor_user_id)
        if prompt:
            ar.exploration_reaction_prompt = prompt
            ar.player_choices = []
            ar.needs_check = {'required': False}
            return

        feather_fall_caster = None
        feather_fall_reaction_state = None
        feather_fall_caster_id = str(
            delta.get("feather_fall_caster_id")
            or trap.get("feather_fall_caster_id")
            or ""
        )
        # An exploration DM proposal cannot spend another character's reaction.
        # Always open the server prompt; only its authorized resolution spends it.
        if not session.combat_active:
            feather_fall_caster_id = ""
        if feather_fall_caster_id:
            feather_fall_caster = char_map.get(feather_fall_caster_id)
            if not feather_fall_caster:
                logger.warning(
                    "trap_triggers contains unknown Feather Fall caster ID: %s",
                    feather_fall_caster_id,
                )
            elif getattr(session, "combat_active", False) and getattr(session, "combat_state", None):
                turn_states = dict(session.combat_state.turn_states or {})
                feather_fall_reaction_state = dict(turn_states.get(feather_fall_caster_id) or {})
        else:
            prompt = maybe_create_feather_fall_prompt(
                session=session,
                trap=trap,
                target=target,
                characters=list(char_map.values()),
                trigger_actor_user_id=actor_user_id,
                operator_user_ids=getattr(self, "_reaction_operators", None),
                resolution=resolution,
            )
            if prompt:
                ar.exploration_reaction_prompt = prompt
                ar.player_choices = []
                ar.needs_check = {"required": False}
                logger.info(
                    "pending Feather Fall exploration reaction: session=%s trap=%s target=%s reactor=%s",
                    session.id,
                    trap_id,
                    target_id[:8],
                    prompt.get("reactor_character_id"),
                )
                return

        if self._offer_saved_trap_defense(session, target, trap, resolution, char_map, ar,
                source_action_id=source_action_id, actor_user_id=actor_user_id, source_kind=source_kind):
            return

        trigger_kwargs = {}
        if feather_fall_caster is not None:
            trigger_kwargs["feather_fall_caster"] = feather_fall_caster
            trigger_kwargs["feather_fall_reaction_state"] = feather_fall_reaction_state
            trigger_kwargs['component_others'] = [*char_map.values(), *((session.game_state or {}).get('enemies') or [])]

        try:
            result = apply_trap_resolution_to_target(
                resolution,
                target,
                trap=trap,
                **trigger_kwargs,
            )
        except FeatherFallError as exc:
            logger.warning(
                "ignored invalid Feather Fall trap reaction: session=%s trap=%s caster=%s reason=%s",
                session.id,
                trap_id,
                feather_fall_caster_id or None,
                exc,
            )
            result = apply_trap_resolution_to_target(resolution, target, trap=trap)

        if feather_fall_reaction_state is not None and getattr(session, "combat_state", None):
            turn_states = dict(session.combat_state.turn_states or {})
            turn_states[feather_fall_caster_id] = feather_fall_reaction_state
            session.combat_state.turn_states = turn_states
            flag_modified(session.combat_state, "turn_states")

        ar.dice_display.extend(self._trap_dice_display(result))
        self._record_trap_trigger_state(session, result)
        logger.info(
            "trap triggered: session=%s trap=%s target=%s damage=%s hp=%s->%s",
            session.id,
            result.get("trap_id"),
            target_id[:8],
            result.get("final_damage", 0),
            result.get("hp_before"),
            result.get("hp_after"),
        )
        return result

    def _trap_dice_display(self, result: dict) -> list[dict]:
        trap_name = result.get("name") or result.get("trap_id") or "Trap"
        save = result.get("save") if isinstance(result.get("save"), dict) else {}
        damage_roll = result.get("damage_roll") if isinstance(result.get("damage_roll"), dict) else {}
        rows = [
            {
                "label": f"{trap_name} saving throw",
                "kind": "saving_throw",
                "ability": result.get("save_ability"),
                "dc": result.get("save_dc"),
                "raw": save.get("d20"),
                "modifier": save.get("modifier", 0),
                "total": save.get("total"),
                "success": result.get("saved"),
                "target_id": result.get("target_id"),
                **({'indomitable': save['indomitable']} if save.get('indomitable') else {}),
                **({key: save.get(key) for key in ('other_roll', 'advantage', 'disadvantage')}
                    if save.get('other_roll') is not None else {}),
            },
            {
                "label": f"{trap_name} damage",
                "kind": "damage",
                "damage_type": result.get("damage_type"),
                "formula": result.get("damage_dice"),
                "rolls": damage_roll.get("rolls", []),
                "raw": result.get("rolled_damage", damage_roll.get("total", 0)),
                "total": result.get("final_damage", 0),
                "halved": bool(result.get("saved") and result.get("half_on_save")),
                "target_id": result.get("target_id"),
            },
        ]
        feather_fall = result.get("feather_fall") if isinstance(result.get("feather_fall"), dict) else None
        if feather_fall:
            rows.append({
                "label": "Feather Fall reaction",
                "kind": "reaction",
                "reaction_type": "feather_fall",
                "spell_name": feather_fall.get("spell_name") or "Feather Fall",
                "slot_level": feather_fall.get("slot_level"),
                "damage_prevented": feather_fall.get("damage_prevented", 0),
                "target_id": result.get("target_id"),
                "actor_id": feather_fall.get("caster_id"),
            })
        return rows

    def _record_trap_trigger_state(self, session: Session, result: dict) -> None:
        game_state = dict(session.game_state or {})
        trap_states = dict(game_state.get("trap_states") or {})
        trap_id = str(result.get("trap_id") or "")
        if not trap_id:
            return
        existing = dict(trap_states.get(trap_id) or {})
        last_trigger = {
            "save_ability": result.get("save_ability"),
            "save_dc": result.get("save_dc"),
            "saved": result.get("saved"),
            "damage": result.get("final_damage", 0),
            "damage_type": result.get("damage_type"),
            "conditions_added": result.get("conditions_added", []),
        }
        if result.get("feather_fall"):
            feather_fall = dict(result.get("feather_fall") or {})
            feather_fall.pop("spell_slots", None)
            feather_fall.pop('material_cost', None)
            last_trigger["feather_fall"] = feather_fall
        existing.update({
            "id": trap_id,
            "name": result.get("name") or trap_id,
            "triggered": True,
            "last_target_id": result.get("target_id"),
            "last_trigger": last_trigger,
        })
        trap_states[trap_id] = existing
        game_state["trap_states"] = trap_states
        session.game_state = game_state
        flag_modified(session, "game_state")

    def _offer_saved_trap_defense(self, session, target, trap, resolution, char_map, ar, *,
                                  source_action_id, actor_user_id, source_kind):
        if not source_action_id or session.combat_active:
            return False
        from services.exploration_reaction_service import project_exploration_reaction_prompt
        from services.exploration_trap_absorb_service import offer_trap_absorb

        target_id = str(target.id)
        operator_id = (getattr(self, '_reaction_operators', None) or {}).get(target_id)
        context = {'source_action_id': source_action_id, 'operator_user_id': operator_id,
            'actor_user_id': actor_user_id,
            'component_others': [*char_map.values(), *((session.game_state or {}).get('enemies') or [])]}
        prompt = None
        if source_kind == 'trap_attack':
            from services.exploration_trap_shield_service import offer_trap_shield
            prompt = offer_trap_shield(session, target, trap, resolution, **context)
        if prompt is None:
            prompt = offer_trap_absorb(session, target, trap, resolution, source_kind=source_kind, **context)
        if prompt is None:
            return False
        ar.exploration_reaction_prompt = project_exploration_reaction_prompt(prompt,
            viewer_user_id=operator_id, viewer_character_id=target_id)
        ar.player_choices = []
        ar.needs_check = {'required': False}
        return True

    def _apply_trap_attack_delta(
        self,
        delta: dict,
        char_map: dict[str, Character],
        ar: ApplyResult,
        session: Session,
        *,
        actor_user_id: str | None = None,
        source_action_id: str | None = None,
    ) -> dict | None:
        if not isinstance(delta, dict):
            return

        target_id = str(
            delta.get("target_character_id")
            or delta.get("character_id")
            or delta.get("target_id")
            or delta.get("id")
            or ""
        )
        target = char_map.get(target_id)
        if not target:
            logger.warning(f"trap_attacks contains unknown target character ID: {target_id}")
            return

        trap = delta.get("trap") if isinstance(delta.get("trap"), dict) else delta
        trap_id = self._trap_id_from_data(trap)
        if self._trap_is_disarmed(session, trap_id):
            logger.info("ignored disarmed trap attack: session=%s trap=%s", session.id, trap_id)
            return

        resolution = resolve_trap_attack(trap, target)
        if 'target_character_ids' not in delta and self._offer_saved_trap_defense(
                session, target, trap, resolution, char_map, ar, source_action_id=source_action_id,
                actor_user_id=actor_user_id, source_kind='trap_attack'):
            return
        result = apply_trap_resolution_to_target(resolution, target, trap=trap)
        ar.dice_display.extend(self._trap_attack_dice_display(result))
        self._record_trap_attack_state(session, result)
        logger.info(
            "trap attack: session=%s trap=%s target=%s hit=%s damage=%s hp=%s->%s",
            session.id,
            result.get("trap_id"),
            target_id[:8],
            result.get("hit"),
            result.get("final_damage", 0),
            result.get("hp_before"),
            result.get("hp_after"),
        )
        return result

    def _trap_attack_dice_display(self, result: dict) -> list[dict]:
        trap_name = result.get("name") or result.get("trap_id") or "Trap"
        attack = result.get("attack") if isinstance(result.get("attack"), dict) else {}
        damage_roll = result.get("damage_roll") if isinstance(result.get("damage_roll"), dict) else {}
        display = [
            {
                "label": f"{trap_name} attack roll",
                "kind": "attack_roll",
                "raw": attack.get("d20"),
                "modifier": attack.get("attack_bonus", 0),
                "total": attack.get("attack_total"),
                "target_ac": attack.get("target_ac"),
                "hit": result.get("hit"),
                "is_crit": attack.get("is_crit"),
                "is_fumble": attack.get("is_fumble"),
                "target_id": result.get("target_id"),
                "trap_id": result.get("trap_id"),
            }
        ]
        if result.get("hit"):
            display.append({
                "label": f"{trap_name} damage",
                "kind": "damage",
                "damage_type": result.get("damage_type"),
                "formula": result.get("damage_dice"),
                "rolls": damage_roll.get("rolls", []),
                "raw": result.get("rolled_damage", damage_roll.get("total", 0)),
                "total": result.get("final_damage", 0),
                "target_id": result.get("target_id"),
                "trap_id": result.get("trap_id"),
            })
        return display

    def _record_trap_attack_state(self, session: Session, result: dict) -> None:
        game_state = dict(session.game_state or {})
        trap_states = dict(game_state.get("trap_states") or {})
        trap_id = str(result.get("trap_id") or "")
        if not trap_id:
            return
        existing = dict(trap_states.get(trap_id) or {})
        existing.update({
            "id": trap_id,
            "name": result.get("name") or trap_id,
            "triggered": True,
            "last_target_id": result.get("target_id"),
            "last_attack": {
                "target_ac": (result.get("attack") or {}).get("target_ac"),
                "total": (result.get("attack") or {}).get("attack_total"),
                "hit": result.get("hit"),
                "damage": result.get("final_damage", 0),
            },
        })
        trap_states[trap_id] = existing
        game_state["trap_states"] = trap_states
        session.game_state = game_state
        flag_modified(session, "game_state")

    def _apply_trap_disarm_delta(
        self,
        delta: dict,
        char_map: dict[str, Character],
        ar: ApplyResult,
        session: Session,
        *,
        actor_user_id: str | None = None,
        source_action_id: str | None = None,
    ) -> dict | None:
        trigger = self._resolve_trap_disarm_trigger(delta, char_map, ar, session)
        if trigger:
            return self._apply_trap_trigger_delta(trigger, char_map, ar, session,
                actor_user_id=actor_user_id,
                source_action_id=source_action_id if 'target_character_ids' not in delta else None,
                source_kind='trap_disarm')

    def _resolve_trap_disarm_trigger(self, delta, char_map, ar, session) -> dict | None:
        """Record the disarm check and identify the victim when its trap triggers."""
        if not isinstance(delta, dict):
            return

        actor_id = str(
            delta.get("actor_character_id")
            or delta.get("character_id")
            or delta.get("actor_id")
            or delta.get("id")
            or ""
        )
        actor = char_map.get(actor_id)
        if not actor:
            logger.warning(f"trap_disarms contains unknown actor character ID: {actor_id}")
            return

        trap = delta.get("trap") if isinstance(delta.get("trap"), dict) else delta
        result = resolve_trap_disarm(trap, actor)
        ar.dice_display.append(self._trap_disarm_dice_display(result))
        self._record_trap_disarm_state(session, result)

        if result.get("triggered"):
            target_id = str(
                delta.get("target_character_id")
                or delta.get("target_id")
                or actor_id
            )
            return {"target_character_id": target_id, "trap": trap}

    def _trap_disarm_dice_display(self, result: dict) -> dict:
        trap_name = result.get("name") or result.get("trap_id") or "Trap"
        return {
            "label": f"{trap_name} disarm check",
            "kind": "ability_check",
            "ability": result.get("ability"),
            "tool": result.get("tool"),
            "tool_proficient": result.get("tool_proficient"),
            "dc": result.get("dc"),
            "raw": result.get("d20"),
            "modifier": result.get("modifier", 0),
            "total": result.get("total"),
            "success": result.get("success"),
            "triggered": result.get("triggered"),
            "actor_id": result.get("actor_id"),
            "trap_id": result.get("trap_id"),
        }

    def _record_trap_disarm_state(self, session: Session, result: dict) -> None:
        game_state = dict(session.game_state or {})
        trap_states = dict(game_state.get("trap_states") or {})
        trap_id = str(result.get("trap_id") or "")
        if not trap_id:
            return
        existing = dict(trap_states.get(trap_id) or {})
        existing.update({
            "id": trap_id,
            "name": result.get("name") or trap_id,
            "disarmed": bool(result.get("success")),
            "triggered": bool(result.get("triggered")),
            "last_actor_id": result.get("actor_id"),
            "last_check": {
                "ability": result.get("ability"),
                "tool": result.get("tool"),
                "dc": result.get("dc"),
                "total": result.get("total"),
                "success": result.get("success"),
            },
        })
        trap_states[trap_id] = existing
        game_state["trap_states"] = trap_states
        session.game_state = game_state
        flag_modified(session, "game_state")

    def _trap_is_disarmed(self, session: Session, trap_id: str) -> bool:
        trap_states = ((session.game_state or {}).get("trap_states") or {})
        trap_state = trap_states.get(trap_id) if isinstance(trap_states, dict) else None
        return bool(isinstance(trap_state, dict) and trap_state.get("disarmed"))

    def _trap_id_from_data(self, trap: dict) -> str:
        trap_data = trap if isinstance(trap, dict) else {}
        return str(
            trap_data.get("id")
            or trap_data.get("trap_id")
            or trap_data.get("feature_id")
            or trap_data.get("name")
            or "trap"
        )

    def _trap_id_from_update(self, trap: dict) -> str:
        trap_data = trap if isinstance(trap, dict) else {}
        return str(
            trap_data.get("id")
            or trap_data.get("trap_id")
            or trap_data.get("feature_id")
            or trap_data.get("name")
            or ""
        )

    # Gold changes.
    async def _apply_gold_change(
        self,
        delta: dict,
        char_map: dict[str, Character],
    ) -> None:
        char_id = str(delta.get("id", ""))
        char = char_map.get(char_id)
        if not char:
            logger.warning(f"gold_changes 包含未知角色 ID: {char_id}")
            return

        amount = int(delta.get("amount", 0))
        if amount == 0:
            return

        equipment = dict(char.equipment or {})
        current_gold = equipment.get("gold", 0)
        new_gold = max(0, current_gold + amount)
        equipment["gold"] = new_gold
        char.equipment = equipment

        reason = delta.get("reason", "")
        logger.info(f"角色 {char.name} 金币变化: {current_gold} → {new_gold} ({'+' if amount > 0 else ''}{amount}, {reason})")

    # ─────────────────────────────────────────────
    # 敌人状态变化（存储在 Session.game_state.enemies）
    # ─────────────────────────────────────────────

    def _apply_enemy_delta(self, delta: dict, session: Session) -> None:
        enemy_id = str(delta.get("id", ""))
        if not enemy_id:
            return

        game_state = dict(session.game_state or {})
        enemies = game_state.get("enemies", [])

        for enemy in enemies:
            if str(enemy.get("id", "")) == enemy_id:
                hp_max = enemy.get("hp_max", enemy.get("hp_current", 0))

                # HP 变化
                hp_change = int(delta.get("hp_change", 0))
                from services.combat_chill_touch_service import healing_blocked
                if hp_change > 0 and healing_blocked(enemy):
                    hp_change = 0
                if hp_change != 0:
                    enemy["hp_current"] = max(
                        0, min(hp_max, enemy.get("hp_current", 0) + hp_change)
                    )

                # 条件
                conds = set(enemy.get("conditions", []))
                for c in delta.get("conditions_add", []):
                    conds.add(c)
                for c in delta.get("conditions_remove", []):
                    conds.discard(c)
                enemy["conditions"] = list(conds)

                # 死亡
                if delta.get("dead") or enemy["hp_current"] == 0:
                    enemy["dead"] = True
                    enemy["conditions"] = ["死亡"]

                break
        else:
            logger.warning(f"state_delta 包含未知敌人 ID: {enemy_id}")

        session.game_state = game_state
        flag_modified(session, 'game_state')

    # ─────────────────────────────────────────────
    # 会话历史追加
    # ─────────────────────────────────────────────

    def _append_session_history(self, session: Session, ar: ApplyResult) -> None:
        append_session_history(session, ar)

    # ─────────────────────────────────────────────
    # GameLog 写入
    # ─────────────────────────────────────────────

    async def _write_logs(
        self,
        session: Session,
        ar: ApplyResult,
        full_data: dict,
    ) -> None:
        await write_game_logs(self.db, session=session, ar=ar, full_data=full_data)
