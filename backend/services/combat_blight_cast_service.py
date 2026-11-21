"""Route new Blight casts using their original spell and effect identities."""
from fastapi import HTTPException


def saved_blight_cast(record):
    if not record or not any(key in record for key in (
            'blight_spell_policy', 'blight_cast_snapshot', 'blight_target_facts', 'blight_plant_snapshot')):
        return None
    policy = record.get('blight_spell_policy')
    if type(policy) is not int or policy != 1:
        raise HTTPException(409, '原枯萎术施法标记不完整，请刷新。')
    from services.combat_blight_service import require_blight_cast
    saved = require_blight_cast(record.get('blight_cast_snapshot'))
    if record.get('spell_level') != saved['spell_level']:
        raise HTTPException(409, '原枯萎术法术位环级已改变，请刷新。')
    return saved


async def validate_blight_creature(db, *, session, combat, caster, caster_id, target_ids, enemies):
    from services.combat_spell_target_service import validate_creature_spell_targets
    await validate_creature_spell_targets(db, session=session, caster=caster, caster_id=caster_id,
        target_ids=target_ids, enemies=enemies, positions=dict(getattr(combat, 'entity_positions', None) or {}),
        grid=dict(getattr(combat, 'grid_data', None) or {}), spell_range=6, require_visible=True)


async def capture_blight_creature(db, *, session, combat, caster, caster_id, target_ids, enemies):
    from services.combat_core_spell_service import resolve_target
    from services.combat_blight_service import capture_blight_target
    await validate_blight_creature(db, session=session, combat=combat, caster=caster,
        caster_id=caster_id, target_ids=target_ids, enemies=enemies)
    target = await resolve_target(db, enemies, target_ids[0])
    return capture_blight_target(target, target_id=target_ids[0])


def blight_save_disadvantage(facts):
    return {facts['target_id']: 'blight_plant'} if facts and facts['branch'] == 'plant' else None


def formed_blight_damage(record):
    return bool(record.get('blight_spell_policy') == 1 and record.get('blight_target_facts')
        and (record.get('single_damage') or {}).get('rolled'))


def apply_blight_plant_effect(session, combat, *, pending, cast):
    from services.combat_blight_plant_service import apply_blight_plant, validate_blight_plant_snapshot
    from services.combat_spell_application_service import SpellApplicationResult
    snapshot = validate_blight_plant_snapshot(session, combat, pending['blight_plant_snapshot'])
    magical = snapshot['phase'] == 'magical'
    maximum = (8 + cast['spell_level'] - 4) * 8 if magical else 0
    save = pending.get('blight_plant_save')
    if magical and save is None:
        from services.dnd_dice import roll_saving_throw
        rolled = roll_saving_throw({'derived': {'saving_throws': {'con': snapshot['con_save_bonus']}}},
            'con', cast['spell_context']['spell_save_dc'], disadvantage=True)
        save = {key: rolled[key] for key in ('ability', 'd20', 'other_roll', 'advantage', 'disadvantage',
            'total', 'dc', 'success')}
        save['condition_disadvantage_reasons'] = ['blight_plant']
        pending['blight_plant_save'] = save
    result = apply_blight_plant(session, combat, snapshot, application_id=pending['pending_spell_id'],
        base_damage=maximum, save_result=save)
    if not result['public_visible']:
        return SpellApplicationResult(dice_detail={'mechanical_summary': '场景植物的效果已结算。'})
    row = {key: value for key, value in result.items() if key not in {'public_visible', '_plant_visibility'}}
    state = {**row, 'target_id': row['id'], 'new_hp': row.get('hp_current')}
    summary = f"{row['name']}枯死。" if not magical else f"{row['name']}受到 {row['damage']} 点坏死伤害。"
    dice = {'object_results': [row], 'mechanical_summary': summary, 'damage_roll_available': False}
    if magical:
        dice.update(maximum_damage=maximum, fixed_damage=True, total=maximum)
    return SpellApplicationResult(result_damage=row.get('damage', 0), dice_detail=dice,
        target_state=state, target_new_hp=row.get('hp_current'), save_detail=save)
