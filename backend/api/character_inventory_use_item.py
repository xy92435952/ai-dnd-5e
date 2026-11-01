from services.character_mutation_service import commit_character_changes
from fastapi import HTTPException
from sqlalchemy.ext.asyncio import AsyncSession

from api.combat._shared import _get_ts, _save_ts
from api.character_inventory_equipment import load_character_or_404
from models import Character, Session
from services.combat_grid_service import chebyshev_distance
from services.combat_item_service import (
    CombatItemAction,
    CombatItemActionError,
    consume_combat_item_action,
    prepare_combat_item_action,
)
from services.inventory_service import InventoryError, consume_gear_item_use, prepare_gear_item_use
from services.item_effects import ItemEffectError, apply_item_effect, get_direct_use_effect


async def use_character_item(
    *,
    db: AsyncSession,
    character_id: str,
    item_name: str,
    target_character_id: str | None = None,
    session_id: str | None = None,
    use_in_combat: bool = False,
    user_id: str | None = None,
) -> dict:
    char = await load_character_or_404(db, character_id, user_id=user_id, write=True)
    if session_id and session_id != char.session_id:
        raise HTTPException(409, "物品操作所属战役已改变，请刷新角色")
    session = await db.get(Session, char.session_id) if char.session_id else None
    in_combat = bool(session and session.combat_active)
    if use_in_combat and not in_combat:
        raise HTTPException(409, "该角色当前不在战斗中，请刷新角色")

    combat_action: CombatItemAction | None = None
    if in_combat:
        try:
            combat_action = await prepare_combat_item_action(
                db=db,
                character_id=character_id,
                session_id=char.session_id,
                get_turn_state=_get_ts,
            )
        except CombatItemActionError as exc:
            raise HTTPException(exc.status_code, exc.detail) from exc

    try:
        prepared_item = prepare_gear_item_use(char.equipment, item_name=item_name)
    except InventoryError as exc:
        raise HTTPException(exc.status_code, exc.detail) from exc
    item_data = prepared_item.item_data

    try:
        effect = get_direct_use_effect(item_name, item_data)
    except ItemEffectError as exc:
        raise HTTPException(exc.status_code, exc.detail) from exc

    target = None
    if effect == "stabilize":
        target_id = target_character_id or character_id
        target = char if str(target_id) == str(character_id) else await db.get(Character, target_id)
        if not target:
            raise HTTPException(404, "目标角色不存在")

    if target is not None and target.id != char.id:
        if not target.session_id or target.session_id != char.session_id:
            raise HTTPException(400, "Target character is not in the same party")
        if combat_action is not None:
            combat = combat_action.combat
            if not any(str(entry.get("character_id")) == str(target.id) and not entry.get("is_enemy")
                       for entry in (combat.turn_order or [])):
                raise HTTPException(400, "目标不在本场战斗的队伍中")
            positions = combat.entity_positions or {}
            actor_pos, target_pos = positions.get(str(char.id)), positions.get(str(target.id))
            if actor_pos is None or target_pos is None or chebyshev_distance(actor_pos, target_pos) > 1:
                raise HTTPException(400, "医疗包需要接触目标，请先移动到相邻格")

    try:
        result = apply_item_effect(
            actor=char,
            item_name=item_name,
            item_data=item_data,
            target=target,
        )
    except ItemEffectError as exc:
        raise HTTPException(exc.status_code, exc.detail) from exc

    consume_result = consume_gear_item_use(prepared_item)
    equipment = consume_result["equipment"]
    if "uses_remaining" in consume_result:
        result["uses_remaining"] = consume_result["uses_remaining"]
    from services.mending_contact_events_service import forget_removed_equipment_contacts
    forget_removed_equipment_contacts(session, char.equipment, equipment)
    char.equipment = equipment

    if combat_action is not None:
        turn_state = consume_combat_item_action(
            combat_action,
            character_id=character_id,
            save_turn_state=_save_ts,
        )
        result["turn_state"] = turn_state

    await commit_character_changes(db)
    result["equipment"] = equipment
    result["hp_current"] = char.hp_current
    return result
