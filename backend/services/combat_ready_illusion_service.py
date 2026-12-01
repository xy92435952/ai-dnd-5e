"""Original paid choices for Ready spells that create a sensory effect."""
from uuid import uuid4

from fastapi import HTTPException

from services.cantrip_source_service import bound_source, spell_derived
from services.combat_command_service import combat_command_fingerprint, combat_receipt
from services.combat_core_spell_service import field
from services.combat_disguise_service import (
    disguise_save_dc, is_disguise_self, require_disguise_cast, validate_disguise_battle, validate_disguise_resource,
)
from services.combat_fear_service import can_see_fear_source
from services.combat_minor_illusion_service import (
    illusion_board_point, is_minor_illusion, require_illusion_form, require_illusion_placement,
)
from services.concentration_identity_service import INSTANCE_KEY


def capture_ready_illusion(session, combat, caster, spell, request, spell_level):
    placement, disguise = request.illusion_placement, request.disguise_cast
    if not placement and not disguise:
        return {}
    if (placement and disguise or placement and not is_minor_illusion(spell)
            or disguise and not is_disguise_self(spell)):
        raise HTTPException(400, '准备法术的表现选择与原法术不符。')
    if str(request.target_id) == str(caster.id) or not any(
            str(row.get('character_id')) == str(request.target_id) for row in combat.turn_order or ()):
        raise HTTPException(400, '请选择另一名在场生物的移动作为触发。')
    if placement:
        require_illusion_form(caster, placement.accompanying_sound)
        if bound_source(spell) is None:
            raise HTTPException(400, '当前角色缺少可施放次级幻象的戏法来源。')
        illusion_board_point(placement)
        return {
            'illusion_placement': placement.model_dump(mode='json'),
            'ready_illusion_cast': {'id': str(uuid4()), 'dc': spell_derived(caster, spell)['spell_save_dc']},
        }
    validate_disguise_battle(session, combat, caster)
    validate_disguise_resource(caster, spell_level, disguise.resource)
    snapshot = {'id': str(uuid4()), 'dc': disguise_save_dc(caster, spell, disguise.resource)}
    if request.metamagic == 'extended':
        snapshot['duration_rounds'] = spell['_metamagic_duration']
    return {'disguise_cast': disguise.model_dump(mode='json'), 'ready_illusion_cast': snapshot}


def require_held_illusion(session, combat, actor_id, ready, spell):
    """Use only the appearance and DC from this actor's original paid receipt."""
    origin = ready.get('ready_declaration_origin') or {}
    payload, key = origin.get('payload') or {}, origin.get('key')
    record = combat_receipt(session, key) if key else None
    from services.combat_ready_action_service import READY_TRIGGER_TARGET_MOVES, normalize_ready_trigger_match

    original = (record.response or {}).get('ready_action') if record else None
    snapshot = ready.get('ready_illusion_cast')
    choice_key = 'illusion_placement' if is_minor_illusion(spell) else 'disguise_cast'
    choice = ready.get(choice_key)
    valid = (isinstance(snapshot, dict) and isinstance(snapshot.get('id'), str) and bool(snapshot['id'])
        and type(snapshot.get('dc')) is int and snapshot['dc'] > 0
        and isinstance(original, dict) and snapshot == original.get('ready_illusion_cast')
        and isinstance(choice, dict) and choice == original.get(choice_key) == payload.get(choice_key)
        and ready.get('_monster_spell_grant') == original.get('_monster_spell_grant') == payload.get('_monster_spell_grant')
        and record.combat_id == payload.get('combat_id') == str(combat.id)
        and record.actor_character_id == payload.get('entity_id') == str(actor_id)
        and record.fingerprint == combat_command_fingerprint(payload)
        and all(ready.get(field) == original.get(field) for field in (
            'actor_id', 'trigger', 'trigger_match', 'target_id', 'spell_identity', 'spell_level',
            'concentration_spell_name', 'slot_already_consumed'))
        and ready.get('target_id') == payload.get('target_id')
        and ready.get('trigger') == (payload.get('trigger') or READY_TRIGGER_TARGET_MOVES)
        and ready.get('trigger_match') == (normalize_ready_trigger_match(payload.get('trigger_match'))
            if ready.get('trigger') == READY_TRIGGER_TARGET_MOVES else None)
        and ready.get('trigger_square') == original.get('trigger_square') == payload.get('trigger_square'))
    if not valid:
        raise HTTPException(409, '原准备法术的外观、施法难度或费用已经改变。')
    if choice_key == 'illusion_placement':
        return snapshot, require_illusion_placement(ready)
    disguise = require_disguise_cast(ready)
    if disguise.appearance.item_changes:
        from services.disguise_belongings_service import disguise_binding_matches
        if not disguise_binding_matches(disguise.appearance, snapshot.get('appearance')):
            raise HTTPException(409, '原准备易容术的随身物品记录已改变。')
    return snapshot, disguise


async def perceives_illusion_trigger(db, combat, caster, moving_id, enemies, old_pos, ready):
    from services.combat_core_spell_service import resolve_target

    points = combat.entity_positions or {}
    origin = points.get(str(field(caster, 'id')))
    mover = await resolve_target(db, enemies, moving_id)
    destination = points.get(moving_id)
    observed = (destination,) if ready.get('trigger_square') is not None else (old_pos, destination)
    return bool(origin and mover and any(
        point and can_see_fear_source(caster, mover, origin, point, combat.grid_data)
        for point in observed))


def matches_enemy_illusion_hold(caster, ready):
    identity = (ready.get('ready_illusion_cast') or {}).get('hold_id')
    return bool(identity and identity == (caster.get('class_resources') or {}).get(INSTANCE_KEY, {}).get('id'))
