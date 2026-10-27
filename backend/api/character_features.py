"""Campaign abilities available between combat encounters."""
from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.ext.asyncio import AsyncSession

from api.deps import get_user_id
from services.concentration_identity_service import public_class_resources
from api.character_inventory_equipment import load_character_or_404
from database import get_db
from models import GameLog
from schemas.character_requests import SecondWindCommand
from services.character_mutation_service import campaign_character_write
from services.combat_action_rules_service import CombatActionRuleError, validate_can_take_action
from services.dnd_rules import (
    _normalize_class, apply_character_healing, can_receive_ordinary_healing,
    get_effective_hp_max, roll_dice,
)

router = APIRouter(prefix='/characters', tags=['characters'])


@router.post('/{character_id}/second-wind')
@campaign_character_write()
async def use_second_wind(character_id: str, req: SecondWindCommand,
        db: AsyncSession = Depends(get_db), user_id: str = Depends(get_user_id)):
    actor = await load_character_or_404(db, character_id, user_id=user_id, write=True)
    if not actor.session_id:
        raise HTTPException(409, '进入战役后才能使用活力恢复。')
    if _normalize_class(actor.char_class) != 'Fighter' or actor.level < 1:
        raise HTTPException(400, '只有战士可以使用活力恢复。')
    try:
        validate_can_take_action(actor)
    except CombatActionRuleError as exc:
        raise HTTPException(exc.status_code, '当前无法行动，不能使用活力恢复。') from exc
    if not can_receive_ordinary_healing(actor):
        raise HTTPException(400, '当前角色不能接受普通治疗。')
    resources = dict(actor.class_resources or {})
    if resources.get('second_wind_used'):
        raise HTTPException(409, '活力恢复已使用，完成短休或长休后恢复。')
    hp_max = get_effective_hp_max(actor)
    if actor.hp_current >= hp_max:
        raise HTTPException(409, '生命值已满，无需使用活力恢复。')
    rolled = roll_dice(f'1d10+{actor.level}')
    healing = apply_character_healing(actor, rolled['total'])
    actor.class_resources = {**resources, 'second_wind_used': True}
    narration = (f'{actor.name}使用活力恢复：1d10+{actor.level}={rolled["total"]}，'
        f'恢复{healing["hp_after"] - healing["hp_before"]}点生命（{actor.hp_current}/{hp_max}）。'
        '完成短休或长休后可再次使用。')
    response = {**healing, 'feature': 'second_wind', 'actor_id': str(actor.id),
        'hp_max': hp_max, 'class_resources': public_class_resources(actor), 'narration': narration,
        'dice_roll': {'faces': 10, 'result': rolled['rolls'][0], 'rolls': rolled['rolls'],
            'modifier': actor.level, 'total': rolled['total'], 'label': '活力恢复'}}
    db.add(GameLog(session_id=actor.session_id, role='player', log_type='dice', content=narration,
        dice_result={'type': 'class_feature', **response}))
    return response
