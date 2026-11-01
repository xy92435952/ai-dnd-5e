"""Explicit 2014 High Elf learning, separate from class quotas and spell slots.

The existing Elf option has always used High Elf ability scores. Missing old
records mean unchosen, never permission to infer a grant from a flat spell list.
"""
from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, ValidationError
from typing import Literal

from services.spell_component_service import field
from services.spell_reference_service import SpellReferenceIndex
from services.spell_source_policy_service import learning_source_error

KEY = 'racial_cantrip'
SOURCE_ID = 'racial:high_elf'


class RacialCantrip(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True)
    version: Literal[1] = 1
    origin: Literal['high_elf'] = 'high_elf'
    spell_id: str


def eligible(race):
    return race in ('Elf', '精灵')


def learn(race, requested, *, policy=None):
    if not eligible(race):
        raise HTTPException(400, '当前种族不能学习高等精灵戏法。')
    index = SpellReferenceIndex()
    name = index.canonical(requested)
    spell = index.catalog.get(name)
    if not spell or spell.get('level') != 0 or 'Wizard' not in spell.get('classes', []) or not index.identity_id(name):
        raise HTTPException(400, '请选择已收录的2014法师戏法；不占职业戏法名额。')
    if error := learning_source_error([name], policy):
        raise HTTPException(400, error)
    return RacialCantrip(spell_id=index.identity_id(name)).model_dump()


def learned(character):
    value = (field(character, 'class_resources', {}) or {}).get(KEY)
    if value is None:
        return None
    try:
        record = RacialCantrip.model_validate(value)
        index = SpellReferenceIndex()
        name = index.canonical(record.spell_id)
        spell = index.catalog.get(name)
        if (not eligible(field(character, 'race', '')) or not spell
                or spell.get('level') != 0 or 'Wizard' not in spell.get('classes', [])):
            raise ValueError('Invalid saved racial grant')
        return {'spell_id': record.spell_id, 'name': name}
    except (ValueError, TypeError, ValidationError) as exc:
        raise HTTPException(409, '种族戏法记录无法验证，请核对存档；不会自动替换。') from exc


def names(character):
    record = learned(character)
    return [record['name']] if record else []


def learning_view(character):
    try:
        record = learned(character)
        return {'eligible': eligible(field(character, 'race', '')), 'selected': record,
                'ability': 'int', 'error': None}
    except HTTPException as exc:
        return {'eligible': eligible(field(character, 'race', '')), 'selected': None,
                'ability': 'int', 'error': str(exc.detail)}
