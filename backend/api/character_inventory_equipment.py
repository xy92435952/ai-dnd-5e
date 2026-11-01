from services.character_mutation_service import commit_character_changes
from typing import Optional

from fastapi import HTTPException
from sqlalchemy.ext.asyncio import AsyncSession

from api.deps import assert_character_access, assert_character_write_access
from models import Character
from services.dnd_rules import calc_derived
from services.inventory_service import (
    InventoryError,
    update_ammo as update_inventory_ammo,
    update_equipment as update_inventory_equipment,
    update_gold as update_inventory_gold,
)


def recalculate_character_derived(char: Character, equipment: Optional[dict] = None) -> dict:
    saved_hp_max = (char.derived or {}).get('hp_max')
    derived = calc_derived(
        char.char_class,
        char.level,
        char.ability_scores,
        char.subclass,
        fighting_style=char.fighting_style,
        feats=char.feats or None,
        equipment=char.equipment if equipment is None else equipment,
        race=char.race,
        proficient_skills=char.proficient_skills or [],
        feature_choices=(char.class_resources or {}).get('feature_choices', {}),
    )
    # Changing gear must not replace earned/rolled HP with the level-average formula.
    if isinstance(saved_hp_max, int) and not isinstance(saved_hp_max, bool) and saved_hp_max > 0:
        derived['hp_max'] = saved_hp_max
    char.derived = derived
    from services.mage_armor_service import end_mage_armor_on_equipment_change
    from services.dnd_rules import get_effective_derived
    end_mage_armor_on_equipment_change(char)
    return get_effective_derived(char)


async def load_character_or_404(
    db: AsyncSession,
    character_id: str,
    *,
    user_id: str | None = None,
    write: bool = False,
) -> Character:
    char = await db.get(Character, character_id)
    if not char:
        raise HTTPException(404, "角色不存在")
    if user_id is not None:
        if write:
            await assert_character_write_access(char, user_id, db)
        else:
            await assert_character_access(char, user_id, db)
    return char


async def update_character_gold(
    *,
    db: AsyncSession,
    character_id: str,
    amount: int,
    reason: str,
    user_id: str | None = None,
) -> dict:
    char = await load_character_or_404(db, character_id, user_id=user_id, write=True)
    try:
        result = update_inventory_gold(char.equipment, amount=amount, reason=reason)
    except InventoryError as exc:
        raise HTTPException(exc.status_code, exc.detail) from exc

    char.equipment = result["equipment"]
    await commit_character_changes(db)
    return {
        "gold": result["gold"],
        "change": result["change"],
        "reason": result["reason"],
    }


async def update_character_ammo(
    *,
    db: AsyncSession,
    character_id: str,
    weapon_name: str,
    change: int,
    user_id: str | None = None,
) -> dict:
    char = await load_character_or_404(db, character_id, user_id=user_id, write=True)
    try:
        result = update_inventory_ammo(
            char.equipment,
            weapon_name=weapon_name,
            change=change,
        )
    except InventoryError as exc:
        raise HTTPException(exc.status_code, exc.detail) from exc

    char.equipment = result["equipment"]
    await commit_character_changes(db)
    return {
        "weapon": result["weapon"],
        "ammo": result["ammo"],
        "change": result["change"],
    }


async def update_character_equipment(
    *,
    db: AsyncSession,
    character_id: str,
    item_name: str,
    item_category: str,
    equip: bool,
    user_id: str | None = None,
) -> dict:
    char = await load_character_or_404(db, character_id, user_id=user_id, write=True)
    try:
        result = update_inventory_equipment(
            char.equipment,
            item_name=item_name,
            item_category=item_category,
            equip=equip,
        )
    except InventoryError as exc:
        raise HTTPException(exc.status_code, exc.detail) from exc

    equipment = result["equipment"]
    previous_equipment = char.equipment
    char.equipment = equipment
    derived = recalculate_character_derived(char, equipment)

    if char.session_id:
        from models import Session
        from services.mending_casting_state_service import interrupt_unqualified_mending_casts
        session = await db.get(Session, char.session_id)
        if session:
            from services.mending_contact_events_service import forget_relocated_equipment_contacts
            forget_relocated_equipment_contacts(session, previous_equipment, equipment)
            interrupt_unqualified_mending_casts(session, char)

    await commit_character_changes(db)
    await db.refresh(char)
    return {
        "equipment": char.equipment,
        "derived": derived,
        "ac": derived.get("ac", 10),
    }


async def update_character_equipment_bulk(
    *,
    db: AsyncSession,
    character_id: str,
    equipment: dict,
    user_id: str | None = None,
) -> dict:
    char = await load_character_or_404(db, character_id, user_id=user_id, write=True)
    if char.session_id:
        from models import Session
        from services.mending_contact_events_service import forget_relocated_equipment_contacts
        session = await db.get(Session, char.session_id)
        forget_relocated_equipment_contacts(session, char.equipment, equipment)
    char.equipment = equipment
    derived = recalculate_character_derived(char, equipment)

    await commit_character_changes(db)
    await db.refresh(char)
    return {
        "ok": True,
        "equipment": char.equipment,
        "derived": derived,
    }
