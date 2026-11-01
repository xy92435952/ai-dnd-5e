from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.ext.asyncio import AsyncSession

from api.deps import get_optional_user_id, get_user_id
from api.character_inventory_equipment import (
    load_character_or_404 as _load_character_or_404,
    recalculate_character_derived as _recalculate_character_derived,
    update_character_ammo as _update_character_ammo,
    update_character_equipment as _update_character_equipment,
    update_character_equipment_bulk as _update_character_equipment_bulk,
    update_character_gold as _update_character_gold,
)
from api.character_inventory_shop import (
    buy_character_item as _buy_character_item,
    sell_character_item as _sell_character_item,
    shop_pricing_for_character as _shop_pricing_for_character,
    transfer_character_item as _transfer_character_item,
)
from api.character_inventory_use_item import use_character_item as _use_character_item
from database import get_db
from services.character_mutation_service import campaign_character_write
from schemas.character_requests import (
    AmmoRequest,
    BuyItemRequest,
    EquipmentBulkUpdateRequest,
    EquipmentUpdateRequest,
    GoldRequest,
    SellItemRequest,
    TransferItemRequest,
    UseItemRequest,
    WeaponBondRequest,
    PactTomeReplacementRequest,
    RecallWeaponRequest,
    HeldItemRequest,
    HolySymbolRequest,
    GroundItemRequest,
    WeaponGripRequest,
)
from schemas.game_responses import AmmoUpdateResult, GoldUpdateResult
from services.shop_pricing_service import build_shop_inventory

router = APIRouter(prefix="/characters", tags=["characters"])


@router.post('/{character_id}/pact-tome/replacement')
@campaign_character_write()
async def replace_pact_tome(character_id: str, req: PactTomeReplacementRequest,
        db: AsyncSession = Depends(get_db), user_id: str = Depends(get_user_id)):
    from models import Session
    from services.pact_tome_lifecycle_service import conduct_replacement
    char = await _load_character_or_404(db, character_id, user_id=user_id, write=True)
    session = await db.get(Session, char.session_id) if char.session_id else None
    return await conduct_replacement(db, session, char, req)


@router.post('/{character_id}/weapon-grip')
@campaign_character_write('item')
async def set_weapon_grip(character_id: str, req: WeaponGripRequest,
        db: AsyncSession = Depends(get_db), user_id: str = Depends(get_user_id)):
    from models import Session, CombatState
    from sqlalchemy import select
    from services.weapon_grip_service import attack_hand_extras, change_weapon_grip
    char = await _load_character_or_404(db, character_id, user_id=user_id, write=True)
    session = await db.get(Session, char.session_id) if char.session_id else None
    combat = (await db.scalar(select(CombatState).where(CombatState.session_id == session.id)
        .order_by(CombatState.created_at.desc()))) if session and session.combat_active else None
    extras = await attack_hand_extras(db, session, combat, char)
    return change_weapon_grip(char, req, extra_hands=extras)


@router.post('/{character_id}/ground-item')
@campaign_character_write('item')
async def pick_up_ground_item(character_id: str, req: GroundItemRequest,
        db: AsyncSession = Depends(get_db), user_id: str = Depends(get_user_id)):
    from models import Session, CombatState, GameLog
    from sqlalchemy import select
    from services.character_roster import CharacterRoster
    from services.combat_held_item_service import pickup_ground_item, public_ground_items
    char = await _load_character_or_404(db, character_id, user_id=user_id, write=True)
    session = await db.get(Session, char.session_id) if char.session_id else None
    if not session or not session.combat_active:
        raise HTTPException(409, '此拾取操作用于当前战场，请刷新。')
    combat = await db.scalar(select(CombatState).where(CombatState.session_id == session.id)
        .order_by(CombatState.created_at.desc()))
    if not combat or str(combat.id) != req.combat_id:
        raise HTTPException(409, '物品所属战场已改变，请刷新。')
    if req.ground_item_id not in {entry['id'] for entry in public_ground_items(session, combat, viewer=char)}:
        raise HTTPException(409, '该物品已不在可见战场，请刷新。')
    others = [*await CharacterRoster(db, session).party(), *(session.game_state or {}).get('enemies', [])]
    result = pickup_ground_item(session=session, combat=combat, entity=char,
        ground_item_id=req.ground_item_id, others=others, allow_action=req.allow_action)
    result['narration'] = f"{char.name}拾起{result['name']}，使用{'一个动作' if result['cost'] == 'action' else '本回合免费物品交互'}。"
    db.add(GameLog(session_id=session.id, role='player', log_type='combat', content=result['narration']))
    return result


@router.post('/{character_id}/held-item')
@campaign_character_write('item')
async def change_held_item(character_id: str, req: HeldItemRequest,
        db: AsyncSession = Depends(get_db), user_id: str = Depends(get_user_id)):
    from models import Session, CombatState, GameLog
    from sqlalchemy import select
    from services.character_roster import CharacterRoster
    from services.combat_held_item_service import change_item_hold
    char = await _load_character_or_404(db, character_id, user_id=user_id, write=True)
    session = await db.get(Session, char.session_id) if char.session_id else None
    if not session:
        raise HTTPException(409, '请先进入战役，再整理手持物品。')
    combat = await db.scalar(select(CombatState).where(CombatState.session_id == session.id)
        .order_by(CombatState.created_at.desc())) if session.combat_active else None
    if (session.combat_active and (not combat or str(combat.id) != req.combat_id)
            or not session.combat_active and req.combat_id):
        raise HTTPException(409, '物品操作所属战斗已改变，请刷新。')
    items = (char.equipment or {}).get('weapons' if req.item_category == 'weapon' else 'gear') or []
    if req.item_index >= len(items) or items[req.item_index] != req.item_snapshot:
        raise HTTPException(409, '所选物品已经改变，请刷新背包后重新选择。')
    others = [*await CharacterRoster(db, session).party(), *(session.game_state or {}).get('enemies', [])]
    result = change_item_hold(session=session, combat=combat, entity=char, category=req.item_category,
        item_index=req.item_index, expected_name=req.item_name, held=req.held,
        others=others, allow_action=req.allow_action)
    cost_text = '' if result['cost'] == 'none' else f"，使用{'一个动作' if result['cost'] == 'action' else '本回合免费物品交互'}"
    result['narration'] = f"{char.name}{'拿出' if req.held else '收起'}{req.item_name}{cost_text}。"
    db.add(GameLog(session_id=session.id, role='player', log_type='combat' if combat else 'system', content=result['narration']))
    return result


@router.post('/{character_id}/holy-symbol')
@campaign_character_write('item')
async def set_holy_symbol(character_id: str, req: HolySymbolRequest,
        db: AsyncSession = Depends(get_db), user_id: str = Depends(get_user_id)):
    from models import Session, CombatState, GameLog
    from sqlalchemy import select
    from services.character_roster import CharacterRoster
    from services.holy_symbol_service import change_holy_symbol
    char = await _load_character_or_404(db, character_id, user_id=user_id, write=True)
    session = await db.get(Session, char.session_id) if char.session_id else None
    if not session:
        raise HTTPException(409, '请先进入战役，再整理圣徽。')
    combat = await db.scalar(select(CombatState).where(CombatState.session_id == session.id)
        .order_by(CombatState.created_at.desc())) if session.combat_active else None
    others = [*await CharacterRoster(db, session).party(), *(session.game_state or {}).get('enemies', [])]
    result = change_holy_symbol(session=session, combat=combat, entity=char, req=req, others=others)
    db.add(GameLog(session_id=session.id, role='player', log_type='combat' if combat else 'system', content=result['narration']))
    return result


@router.post('/{character_id}/weapon-bond')
@campaign_character_write()
async def bind_weapon(character_id: str, req: WeaponBondRequest,
        db: AsyncSession = Depends(get_db), user_id: str = Depends(get_user_id)):
    from models import Session
    from services.weapon_bond_service import conduct_weapon_bond
    char = await _load_character_or_404(db, character_id, user_id=user_id, write=True)
    session = await db.get(Session, char.session_id) if char.session_id else None
    result = await conduct_weapon_bond(db, session, char, req)
    from services.concentration_identity_service import public_class_resources
    return {**result, 'equipment': char.equipment, 'class_resources': public_class_resources(char)}


@router.post('/{character_id}/recall-weapon')
@campaign_character_write()
async def recall_weapon(character_id: str, req: RecallWeaponRequest,
        db: AsyncSession = Depends(get_db), user_id: str = Depends(get_user_id)):
    from models import Session
    from services.weapon_bond_service import recall_bound_weapon
    char = await _load_character_or_404(db, character_id, user_id=user_id, write=True)
    session = await db.get(Session, char.session_id) if char.session_id else None
    return await recall_bound_weapon(db, session=session, character=char, weapon_id=req.weapon_id)


@router.get("/shop/inventory")
async def get_shop_inventory(
    character_id: str | None = None,
    db: AsyncSession = Depends(get_db),
    user_id: str | None = Depends(get_optional_user_id),
):
    """Return all available items for purchase (weapons, armor, gear)."""
    if not character_id:
        return build_shop_inventory()
    if user_id is None:
        raise HTTPException(401, "未登录，请先登录")
    char = await _load_character_or_404(db, character_id, user_id=user_id)
    pricing = await _shop_pricing_for_character(db, char)
    return build_shop_inventory(pricing)


@router.patch("/{character_id}/gold", response_model=GoldUpdateResult)
@campaign_character_write("manual")
async def update_gold(
    character_id: str,
    req: GoldRequest,
    db: AsyncSession = Depends(get_db),
    user_id: str = Depends(get_user_id),
):
    """Add or spend gold. Equipment.gold tracks the character's gold."""
    return await _update_character_gold(
        db=db,
        character_id=character_id,
        amount=req.amount,
        reason=req.reason,
        user_id=user_id,
    )


@router.patch("/{character_id}/ammo", response_model=AmmoUpdateResult)
@campaign_character_write("manual")
async def update_ammo(
    character_id: str,
    req: AmmoRequest,
    db: AsyncSession = Depends(get_db),
    user_id: str = Depends(get_user_id),
):
    """Track ammunition for ranged weapons."""
    return await _update_character_ammo(
        db=db,
        character_id=character_id,
        weapon_name=req.weapon_name,
        change=req.change,
        user_id=user_id,
    )


@router.patch("/{character_id}/equipment")
@campaign_character_write()
async def update_equipment(
    character_id: str,
    req: EquipmentUpdateRequest,
    db: AsyncSession = Depends(get_db),
    user_id: str = Depends(get_user_id),
):
    """Update character equipment (equip/unequip weapons/armor)."""
    return await _update_character_equipment(
        db=db,
        character_id=character_id,
        item_name=req.item_name,
        item_category=req.item_category,
        equip=req.equip,
        user_id=user_id,
    )


@router.patch("/{character_id}/equipment-bulk")
@campaign_character_write("manual")
async def update_equipment_bulk(
    character_id: str,
    req: EquipmentBulkUpdateRequest,
    db: AsyncSession = Depends(get_db),
    user_id: str = Depends(get_user_id),
):
    """Replace full equipment dict and recalculate derived stats."""
    return await _update_character_equipment_bulk(
        db=db,
        character_id=character_id,
        equipment=req.equipment,
        user_id=user_id,
    )


@router.post("/{character_id}/shop/buy")
@campaign_character_write()
async def buy_item(
    character_id: str,
    req: BuyItemRequest,
    db: AsyncSession = Depends(get_db),
    user_id: str = Depends(get_user_id),
):
    """Buy an item from the shop. Deducts gold and adds to equipment."""
    return await _buy_character_item(
        db=db,
        character_id=character_id,
        item_name=req.item_name,
        item_category=req.item_category,
        quantity=req.quantity,
        user_id=user_id,
    )


@router.post("/{character_id}/shop/sell")
@campaign_character_write()
async def sell_item(
    character_id: str,
    req: SellItemRequest,
    db: AsyncSession = Depends(get_db),
    user_id: str = Depends(get_user_id),
):
    """Sell an item for half its purchase price. Removes from equipment."""
    return await _sell_character_item(
        db=db,
        character_id=character_id,
        item_name=req.item_name,
        item_category=req.item_category,
        item_index=req.item_index,
        user_id=user_id,
    )


@router.post("/{character_id}/transfer-item")
@campaign_character_write()
async def transfer_item(
    character_id: str,
    req: TransferItemRequest,
    db: AsyncSession = Depends(get_db),
    user_id: str = Depends(get_user_id),
):
    """Move one inventory item from this character to a party member."""
    return await _transfer_character_item(
        db=db,
        character_id=character_id,
        target_character_id=req.target_character_id,
        item_name=req.item_name,
        item_category=req.item_category,
        item_index=req.item_index,
        user_id=user_id,
    )


@router.post("/{character_id}/use-item")
@campaign_character_write("item")
async def use_item(
    character_id: str,
    req: UseItemRequest,
    db: AsyncSession = Depends(get_db),
    user_id: str = Depends(get_user_id),
):
    """Use a direct-effect consumable item."""
    return await _use_character_item(
        db=db,
        character_id=character_id,
        item_name=req.item_name,
        target_character_id=req.target_character_id,
        session_id=req.session_id,
        use_in_combat=req.use_in_combat,
        user_id=user_id,
    )
