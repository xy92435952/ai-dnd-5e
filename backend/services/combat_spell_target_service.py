from typing import Any
import re

from fastapi import HTTPException

from models import Character
from services.combat_grid_service import chebyshev_distance
from services.dnd_rules import can_receive_ordinary_healing, ordinary_healing_block_reason
from services.session_access_service import assert_character_in_session


def single_target_damage_error(spell, target_ids, *, magic_missile_plan=None):
    # Until per-ray/dart allocation exists, extra targets must not bypass the
    # single-target defense continuation or be silently discarded after payment.
    from services.combat_ray_spell_service import is_ray_spell
    from services.combat_acid_splash_service import is_acid_splash
    from services.combat_magic_missile_service import is_magic_missile
    if is_magic_missile(spell.get('name'), spell) and (magic_missile_plan or {}).get('version') == 2:
        return None
    if is_acid_splash(spell):
        if not 1 <= len(target_ids) <= 2 or len(set(target_ids)) != len(target_ids):
            return '酸液飞溅必须选择一个或两个不同的生物。'
        return None
    if spell.get('type') == 'damage' and not spell.get('aoe') and not is_ray_spell(spell) and len(target_ids) > 1:
        return '此法术当前仅支持一个目标，请重新选择；多束或逐弹分配尚未接通。'
    return None


def collect_spell_target_ids(
    target_id: str | None,
    target_ids: list[str] | None,
    enemies: list[dict[str, Any]],
    *,
    is_aoe: bool,
) -> list[str]:
    raw_ids = target_ids if target_ids is not None else ([target_id] if target_id else [])
    if is_aoe and not raw_ids:
        from services.combat_banishment_service import is_banished
        raw_ids = [enemy["id"] for enemy in enemies if enemy.get("hp_current", 0) > 0 and not is_banished(enemy)]
    return list(raw_ids)


async def collect_spell_target_names(
    db,
    target_ids: list[str],
    enemies: list[dict[str, Any]],
    session=None,
) -> list[str]:
    target_names = []
    from services.combat_banishment_service import is_banished
    for target_id in target_ids:
        enemy = next((item for item in enemies if item["id"] == target_id), None)
        if enemy:
            if is_banished(enemy):
                raise HTTPException(400, '目标已被放逐，不在当前战场。')
            target_names.append(enemy.get("name", "Enemy"))
            continue

        target_character = await db.get(Character, target_id)
        if target_character:
            if is_banished(target_character):
                raise HTTPException(400, '目标已被放逐，不在当前战场。')
            if session is not None:
                await assert_character_in_session(target_character, session, db)
            target_names.append(target_character.name)
            continue

        raise HTTPException(400, f"Target does not exist: {target_id}")
    return target_names


async def validate_ordinary_healing_targets(
    db,
    target_ids: list[str],
    enemies: list[dict[str, Any]],
    session=None,
) -> None:
    """Reject ordinary healing when a target is already dead or immune to ordinary healing."""
    for target_id in target_ids:
        enemy = next((item for item in enemies if item["id"] == target_id), None)
        if enemy:
            _raise_if_healing_blocked(enemy)
            continue

        target_character = await db.get(Character, target_id)
        if not target_character:
            continue
        if session is not None:
            await assert_character_in_session(target_character, session, db)
        _raise_if_healing_blocked(target_character)


def _raise_if_healing_blocked(target: Any) -> None:
    if can_receive_ordinary_healing(target):
        return
    reason = ordinary_healing_block_reason(target)
    if reason == "dead":
        raise HTTPException(400, "Ordinary healing cannot revive a dead target")
    if reason == 'chill_touch':
        raise HTTPException(400, '目标受到冻寒之触影响，当前无法恢复生命值。')
    raise HTTPException(400, "Ordinary healing has no effect on undead or construct targets")


def parse_spell_range_ft(spell_range: int | str | None) -> int:
    if isinstance(spell_range, str):
        match = re.search(r"(\d+)", str(spell_range))
        return int(match.group(1)) if match else 0
    return int(spell_range or 0)


def parse_spell_range_tiles(spell_range: int | str | None) -> int:
    """Return spell range in grid tiles.

    Local spell data stores numeric ranges as grid tiles; imported/string ranges
    are usually authored in feet, so strings are converted to 5ft tiles.
    """
    if isinstance(spell_range, str):
        range_ft = parse_spell_range_ft(spell_range)
        return max(range_ft // 5, 1) if range_ft > 0 else 0
    return max(0, int(spell_range or 0))


def validate_spell_range(
    *,
    target_ids: list[str],
    positions: dict[str, dict[str, Any]],
    caster_id: str,
    spell_range_ft: int | str | None,
) -> None:
    spell_range_tiles = parse_spell_range_tiles(spell_range_ft)
    if spell_range_tiles <= 0 or not target_ids:
        return

    caster_position = positions.get(str(caster_id))
    for target_id in target_ids:
        target_position = positions.get(str(target_id))
        distance = chebyshev_distance(caster_position, target_position)
        if distance > spell_range_tiles:
            raise HTTPException(400, f"目标超出法术射程（距离{distance*5}ft，射程{spell_range_tiles*5}ft）")


async def validate_creature_spell_targets(
    db, *, session, caster, caster_id, target_ids, enemies, positions, grid,
    spell_range, max_targets=1, require_visible=False,
):
    """Validate explicit creature selection for a new, unpaid cast or Ready release.

    Paid continuations keep their saved targets and dice; callers must not apply
    this live selection check to a spell already resolving its consequences.
    This uses the existing battlefield/sight model, without inventing positions.
    """
    from services.combat_banishment_service import is_banished
    from services.combat_core_spell_service import resolve_target, sight_blocked, field
    from services.combat_fear_service import can_see_fear_source
    from services.dnd_rules import get_life_state
    from services.weapon_bond_service import plane_of

    ids = list(target_ids or [])
    if (not ids or len(ids) > max_targets or any(not isinstance(key, str) or not key for key in ids)
            or len(ids) != len(set(ids))):
        raise HTTPException(400, f'请选择 1–{max_targets} 个不同的生物目标。')

    def battlefield_point(identity):
        value = positions.get(str(identity))
        if not isinstance(value, dict) or any(type(value.get(axis)) is not int for axis in ('x', 'y')):
            return None
        return value

    origin = battlefield_point(caster_id)
    if origin is None or is_banished(caster):
        raise HTTPException(400, '施法者必须在当前战场，且具有有效位置。')
    for target_id in ids:
        target = await resolve_target(db, enemies, target_id)
        if target is not None and not isinstance(target, dict):
            await assert_character_in_session(target, session, db)
        point = battlefield_point(target_id)
        if (target is None or point is None or is_banished(target) or get_life_state(target) == 'dead'
                or 'dead' in (field(target, 'conditions', []) or [])
                or isinstance(target, dict) and field(target, 'hp_current', 0) <= 0):
            raise HTTPException(400, '请选择仍在战场且未死亡的生物。')
        if plane_of(target, session).casefold() != plane_of(caster, session).casefold():
            raise HTTPException(400, '法术目标必须与施法者位于同一位面。')
        if sight_blocked(grid, origin, point):
            raise HTTPException(400, '法术目标不能隔着实体障碍。')
        if require_visible and not can_see_fear_source(caster, target, origin, point, grid):
            raise HTTPException(400, '施法者必须能够看见法术目标。')
    validate_spell_range(target_ids=ids, positions=positions, caster_id=caster_id,
        spell_range_ft=spell_range)
    return ids
