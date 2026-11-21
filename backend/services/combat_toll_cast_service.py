"""Bind Toll the Dead's shared cast routes to their original target and dice."""
from fastapi import HTTPException

from services.combat_toll_the_dead_service import capture_toll_target, require_toll_cast


def saved_toll_cast(record):
    if not record or not any(key in record for key in (
            'toll_spell_policy', 'toll_cast_snapshot', 'toll_target_facts')):
        return None
    policy = record.get('toll_spell_policy')
    if type(policy) is not int or policy != 1:
        raise HTTPException(409, '原亡者丧钟施法标记不完整，请刷新。')
    cast = require_toll_cast(record.get('toll_cast_snapshot'))
    if record.get('spell_level') != cast['spell_level']:
        raise HTTPException(409, '原亡者丧钟环级已改变，请刷新。')
    return cast


async def capture_toll_creature(db, *, session, combat, caster, caster_id, target_ids, enemies):
    from services.combat_core_spell_service import resolve_target
    from services.combat_spell_target_service import validate_creature_spell_targets

    await validate_creature_spell_targets(db, session=session, caster=caster, caster_id=caster_id,
        target_ids=target_ids, enemies=enemies, positions=dict(combat.entity_positions or {}),
        grid=dict(combat.grid_data or {}), spell_range=12, require_visible=True)
    target = await resolve_target(db, enemies, target_ids[0])
    return capture_toll_target(target, target_id=target_ids[0])
