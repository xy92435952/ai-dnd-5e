"""Validated data rules for standard source-bound creature control spells."""
from itertools import combinations
import json
from pathlib import Path
import re
from typing import Literal

from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field, TypeAdapter
from sqlalchemy.orm.attributes import flag_modified

from services.combat_core_spell_service import field
from services.spell_effect_identity_service import effect_spell_name


class OrdinaryMaterial(BaseModel):
    model_config = ConfigDict(extra='forbid', frozen=True, strict=True)
    label: str
    material_text: str
    item_names: list[str] = Field(min_length=1)


class ControlRule(BaseModel):
    model_config = ConfigDict(extra='forbid', frozen=True, strict=True)
    label: str
    condition: Literal['incapacitated', 'paralyzed']
    immune_intelligence_at_most: int | None = Field(default=None, ge=0, le=30)
    target_type: Literal['humanoid'] | None = None
    extra_targets_per_slot: Literal[0, 1] = 0
    target_separation_ft: int | None = Field(default=None, gt=0)
    add_condition: Literal['prone'] | None = None
    prevents_standing: bool = False
    initial_bardic_choice: bool = False
    damage_save: Literal['advantage'] | None = None
    ordinary_material: OrdinaryMaterial | None = None
    audit_gaps: list[str] = Field(default_factory=list)
    audit_evidence: list[str] = Field(default_factory=list)


PROFILE_PATH = Path(__file__).resolve().parents[1] / 'data' / 'spell_control_rules_2014.json'
CONTROL_RULES = TypeAdapter(dict[str, ControlRule]).validate_json(PROFILE_PATH.read_bytes())
PRIMARY_CONDITIONS = frozenset(rule.condition for rule in CONTROL_RULES.values())
PHB_HUMANOID_SPECIES = frozenset({
    'dragonborn', 'dwarf', 'elf', 'gnome', 'half-elf', 'half-orc', 'halfling', 'human', 'tiefling',
    '龙裔', '矮人', '精灵', '侏儒', '半精灵', '半兽人', '半身人', '人类', '提夫林',
})


def spell_control_rule(spell):
    if spell and spell.get('rules_version', '5e_2014') == '5e_2014':
        return CONTROL_RULES.get(spell.get('name_en'))
    return None


def uses_initial_bardic_choice(spell):
    rule = spell_control_rule(spell)
    return bool(rule and rule.initial_bardic_choice)


def effect_control_rule(metadata, condition=None):
    if condition is not None and condition not in PRIMARY_CONDITIONS:
        return None
    if not metadata or not metadata.get('spell_name'):
        return None
    rule = CONTROL_RULES.get(effect_spell_name(metadata))
    if rule is not None and (condition is None or rule.condition == condition):
        return rule
    return None


def control_immunity(rule, target):
    limit = rule.immune_intelligence_at_most
    if limit is not None:
        scores = field(target, 'ability_scores', {}) or {}
        derived = field(target, 'derived', {}) or {}
        intelligence = scores.get('int', (derived.get('ability_scores') or {}).get('int'))
        if type(intelligence) is int and intelligence <= limit:
            return f'intelligence_{limit}_or_lower'
    return None


def active_control_effects(conditions, durations):
    from services.dnd_character_rules import normalize_condition
    for key in dict.fromkeys(normalize_condition(value) for value in conditions or ()):
        metadata = (durations or {}).get(key)
        if isinstance(metadata, dict) and (rule := effect_control_rule(metadata, key)):
            yield rule, metadata


def control_prevents_standing(conditions, durations):
    return any(rule.prevents_standing for rule, _ in active_control_effects(conditions, durations))


def control_allows_movement(actor):
    from services.combat_action_rules_service import action_blocking_reasons
    return (control_prevents_standing(field(actor, 'conditions'), field(actor, 'condition_durations'))
        and set(action_blocking_reasons(actor)) <= {'incapacitated'})


def _is_humanoid(target):
    from services.dnd_character_rules import _character_creature_type
    kind = _character_creature_type(target).strip().casefold()
    if not isinstance(target, dict) and kind in PHB_HUMANOID_SPECIES:
        return True
    # Enemy stat blocks can attach a size prefix and a subtype to their type.
    kind = re.sub(r'^(tiny|small|medium|large|huge|gargantuan)\s+', '', kind)
    return kind.split('(', 1)[0].split('（', 1)[0].strip() in {'humanoid', '类人生物', '人形生物'}


async def validate_control_targets(db, *, spell, spell_level, caster, caster_id, session, combat, targets, enemies):
    from services.combat_spell_target_service import validate_creature_spell_targets
    from services.combat_area_target_service import sphere_board_position
    from services.combat_core_spell_service import resolve_target
    rule = spell_control_rule(spell)
    if combat is None:
        raise HTTPException(400, f'{rule.label}需要当前战场及明确的生物目标。')
    positions, grid = combat.entity_positions or {}, combat.grid_data or {}
    maximum = 1 + rule.extra_targets_per_slot * max(0, spell_level - spell['level'])
    ids = await validate_creature_spell_targets(db, session=session, caster=caster,
        caster_id=caster_id, target_ids=targets, enemies=enemies, positions=positions, grid=grid,
        spell_range=spell['range'], max_targets=maximum, require_visible=True)
    origin = positions[str(caster_id)]
    range_ft = spell['range'] * 5
    for target_id in ids:
        point = positions[target_id]
        if (not sphere_board_position(origin) or not sphere_board_position(point)
                or abs(point.get('z', 0) - origin.get('z', 0)) > range_ft):
            raise HTTPException(400, f'{rule.label}的目标须在{range_ft}尺内。')
        if rule.target_type == 'humanoid' and not _is_humanoid(await resolve_target(db, enemies, target_id)):
            raise HTTPException(400, f'{rule.label}只能选择已确认的人形生物。')
    if rule.target_separation_ft is not None:
        for a, b in combinations((positions[key] for key in ids), 2):
            distance = max(5 * abs(a['x'] - b['x']), 5 * abs(a['y'] - b['y']), abs(a.get('z', 0) - b.get('z', 0)))
            if distance > rule.target_separation_ft:
                raise HTTPException(400, f'{rule.label}的每对目标须相距不超过{rule.target_separation_ft}尺。')
    return ids


async def end_control_concentration_after_saves(db, session, results, *, enemies=None):
    names = {effect_spell_name(row) for row in results if row.get('ended') and effect_control_rule(row)}
    if names:
        await end_empty_control_concentrations(db, session, names, enemies=enemies)


async def end_empty_control_concentrations(db, session, names, *, enemies=None, caster_id=None):
    """End a source when its last owned target succeeded or was unaffected."""
    if session is None:
        return
    from services.character_roster import CharacterRoster
    from services.combat_concentration_effect_service import _source_map
    from services.concentration_identity_service import end_concentration_identity
    from services.stoneskin_presence_service import retained_entities

    live = list((session.game_state or {}).get('enemies', [])) if enemies is None else enemies
    actors = [*await CharacterRoster(db, session).party(), *live, *retained_entities(session, live)]
    holding = {(str(source['caster_id']), effect_spell_name(source))
        for target in actors for key, rows in _source_map(target).items() for source in rows
        if key in PRIMARY_CONDITIONS and source.get('source_type') == 'concentration'
        and source.get('caster_id') and effect_control_rule(source, key)}
    enemy_concentration_changed = False
    for actor in actors:
        identity = str(field(actor, 'id'))
        if caster_id is not None and identity != str(caster_id):
            continue
        concentration = {'spell_name': field(actor, 'concentration')}
        if effect_control_rule(concentration) is None:
            continue
        name = effect_spell_name(concentration)
        if name in names and (identity, name) not in holding:
            end_concentration_identity(actor)
            enemy_concentration_changed |= isinstance(actor, dict)
    if enemy_concentration_changed:
        session.game_state = {**(session.game_state or {}), 'enemies': live}
        if hasattr(session, '_sa_instance_state'):
            flag_modified(session, 'game_state')
