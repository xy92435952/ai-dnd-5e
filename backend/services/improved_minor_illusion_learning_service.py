"""The 2014 Illusion wizard's extra cantrip has its own durable learning source."""
from typing import Literal

from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict

from services.character_feat_service import magic_initiate_learning
from services.dnd_subclass_progression import has_improved_minor_illusion
from services.racial_cantrip_service import names as racial_cantrip_names
from services.spell_component_service import field
from services.spell_reference_service import character_spell_index
from services.spell_source_policy_service import learning_source_error

KEY = 'improved_minor_illusion'
SOURCE_ID = 'subclass:illusion'
MINOR_ILLUSION = 'Minor Illusion'


class IllusionCantripGrant(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True)

    version: Literal[1] = 1
    spell_id: str
    selection: Literal['automatic', 'replacement']


def wizard_cantrip(index, value):
    name = index.canonical(value)
    spell = index.catalog.get(name)
    identity = index.identity_id(name)
    if not spell or spell.get('level') != 0 or not identity or 'Wizard' not in spell.get('classes', []):
        return None
    return {'name': name, 'spell_id': identity}


def known_ids(character, index):
    names = list(field(character, 'cantrips', []) or [])
    index.validate_saved_choices(names)
    names.extend(racial_cantrip_names(character))
    for feat in magic_initiate_learning(field(character, 'feats', [])):
        names.extend(feat['cantrips'])
    return {value for name in names if (value := index.identity_id(name)) is not None}


def learned(character):
    saved = (field(character, 'class_resources', {}) or {}).get(KEY)
    if saved is None:
        return None
    try:
        grant = IllusionCantripGrant.model_validate(saved)
        index = character_spell_index(character)
        spell = wizard_cantrip(index, grant.spell_id)
        is_minor_illusion = grant.spell_id == index.identity_id(MINOR_ILLUSION)
        if (not has_improved_minor_illusion(character) or not spell or spell['spell_id'] != grant.spell_id
                or is_minor_illusion != (grant.selection == 'automatic')):
            raise ValueError('Invalid saved Illusion Cantrip')
        return {**spell, 'selection': grant.selection}
    except (ValueError, TypeError) as exc:
        raise HTTPException(409, '精通次级幻影的戏法记录无法验证，请核对存档。') from exc


def grant_for(character, requested, *, policy):
    if not has_improved_minor_illusion(character):
        raise HTTPException(400, '当前角色没有解锁 2014 幻术学派 2 级的额外戏法。')
    if learned(character) is not None:
        raise HTTPException(409, '已获得精通次级幻影的额外戏法。')
    try:
        index = character_spell_index(character)
        known = known_ids(character, index)
    except (ValueError, TypeError) as exc:
        raise HTTPException(409, '已学戏法的记录无法验证，请核对存档。') from exc
    needs_choice = index.identity_id(MINOR_ILLUSION) in known
    if needs_choice and requested is None:
        raise HTTPException(400, '已知次级幻象，请为精通次级幻影选择另一项法师戏法。')
    if not needs_choice and requested is not None:
        raise HTTPException(400, '尚未知次级幻象时，精通次级幻影会直接授予次级幻象。')
    spell = wizard_cantrip(index, requested if needs_choice else MINOR_ILLUSION)
    if not spell or spell['spell_id'] in known:
        raise HTTPException(400, '请选择已收录且尚未学会的 2014 法师戏法。')
    if error := learning_source_error([spell['name']], policy):
        raise HTTPException(400, error)
    return IllusionCantripGrant(spell_id=spell['spell_id'],
        selection='replacement' if needs_choice else 'automatic').model_dump()


def grant_generated_companion(character, *, policy):
    """Apply only a catalog-validated choice to a newly built AI sheet."""
    if not has_improved_minor_illusion(character):
        return
    index = character_spell_index(character)
    known = known_ids(character, index)
    replacement = None
    if index.identity_id(MINOR_ILLUSION) in known:
        candidates = sorted(index.names_by_id.items())
        replacement = next((name for identity, name in candidates if identity not in known
            and wizard_cantrip(index, name) and not learning_source_error([name], policy)), None)
        if replacement is None:
            raise HTTPException(422, '生成的幻术学派队友没有合适的额外戏法，请重新生成。')
    grant = grant_for(character, replacement, policy=policy)
    character.class_resources = {**character.class_resources, KEY: grant}


def learning_view(character):
    if not has_improved_minor_illusion(character):
        return None
    try:
        selected = learned(character)
        if selected is not None:
            return {'selected': selected}
        index = character_spell_index(character)
        known = known_ids(character, index)
        return {'needs_choice': index.identity_id(MINOR_ILLUSION) in known, 'known_cantrip_ids': sorted(known)}
    except (HTTPException, ValueError, TypeError):
        return {'error': '精通次级幻影的已学戏法无法验证，请核对存档。'}
