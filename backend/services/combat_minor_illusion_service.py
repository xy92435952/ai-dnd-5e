"""Validate and commit a normal combat cast to the shared illusion ledger."""
from fastapi import HTTPException
from pydantic import ValidationError

from schemas.narrative_cantrip import ActiveIllusionSound, IllusionPlacement, MINOR_ILLUSION_ROUNDS, StoredCantrip
from services.banishment_continuation_service import scope
from services.combat_area_target_service import SOLID_AREA_TERRAIN, shatter_path_blocked, sphere_board_position
from services.combat_spell_application_service import SpellApplicationResult
from services.combat_tactical_service import terrain_kind
from services.exploration_illusion_service import battle_position
from services.dnd_subclass_progression import has_improved_minor_illusion
from services.gameplay_domain import read_gameplay_state, write_gameplay_state
from services.long_casting_clock_service import world_tick
from services.state_revision_service import mark_session_revision_changed


def is_minor_illusion(spell):
    return (spell.get('name_en') == 'Minor Illusion' and spell.get('level') == 0
        and spell.get('rules_version', '5e_2014') == '5e_2014')


def illusion_board_point(placement):
    point = placement.point.model_dump()
    if not sphere_board_position(point):
        raise HTTPException(400, '请选择战场内有效的幻象落点。')
    return point


def require_illusion_form(caster, accompanying_sound):
    if accompanying_sound is not None and not has_improved_minor_illusion(caster):
        raise HTTPException(400, '声画并用需要2014幻术学派法师2级的精通次级幻影。')


def validate_illusion_placement(session, combat, caster, placement, *, target_ids=(), destination=None, aoe_center=None):
    require_illusion_form(caster, placement.accompanying_sound)
    if target_ids or destination is not None or aoe_center is not None:
        raise HTTPException(400, '次级幻象只接受一个独立落点。')
    origin = battle_position(session, read_gameplay_state(session), caster, combat)
    if origin is None:
        raise HTTPException(409, '当前战斗没有可信的施法起点。')
    validate_illusion_aim(origin.model_dump(), combat.grid_data, placement)


def validate_illusion_aim(start, grid, placement):
    point = illusion_board_point(placement)
    if not sphere_board_position(start):
        raise HTTPException(409, '当前战斗没有可信的施法起点。')
    if max(5 * abs(start['x'] - point['x']), 5 * abs(start['y'] - point['y']), abs(start['z'] - point['z'])) > 30:
        raise HTTPException(400, '次级幻象的落点须在30尺内。')
    grid = grid or {}
    if terrain_kind(grid.get(f"{point['x']}_{point['y']}")) in SOLID_AREA_TERRAIN or shatter_path_blocked(grid, start, point):
        raise HTTPException(400, '该落点被实体或完全掩护阻隔。')


def require_illusion_placement(pending):
    if pending.get('spell_level') != 0:
        raise HTTPException(409, '原次级幻象的戏法环级不一致。')
    try:
        return IllusionPlacement.model_validate(pending.get('illusion_placement'))
    except ValidationError as exc:
        raise HTTPException(409, '原次级幻象缺少有效的落点或表现。') from exc


def apply_minor_illusion(session, combat, caster_id, pending, placement, spell_save_dc):
    state = read_gameplay_state(session)
    now = world_tick(session)
    attached = placement.accompanying_sound
    schedule = attached.sound_schedule if attached else placement.sound_schedule
    playback = ActiveIllusionSound(start_tick=now, cues=schedule) if schedule is not None else None
    effect = StoredCantrip(spell='minor-illusion', caster_id=str(caster_id), anchor=scope(session),
        combat_id=str(combat.id), cast_id=pending['pending_spell_id'], point=placement.point,
        spell_save_dc=spell_save_dc, option_id=placement.option_id, illusion_mode=placement.mode,
        illusion_description=placement.illusion_description, sound_schedule=playback,
        accompanying_sound_description=attached.description if attached else None,
        sound_volume=attached.sound_volume if attached else placement.sound_volume,
        expires_at_tick=now + MINOR_ILLUSION_ROUNDS)
    state.adjudication.narrative_cantrips[f'{caster_id}:minor-illusion'] = effect
    write_gameplay_state(session, state)
    mark_session_revision_changed(session)
    return SpellApplicationResult()
