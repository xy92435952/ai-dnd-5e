"""Explicit 2014 Tome grant and physical Book of Shadows possession.

This module grants no rituals/invocations and never infers a boon from spell names.
Replacement ceremonies and death cleanup must use the same book identity.
"""
from copy import deepcopy
from typing import Literal
from uuid import uuid4
from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field
from services.dnd_rules import _normalize_class
from services.spell_component_service import field
from services.spell_reference_service import SpellReferenceIndex
from services.spell_source_policy_service import learning_source_error

KEY = 'pact_tome'
BOONS = ('tome', 'Pact of the Tome', '书契')


class PactTome(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True)
    version: Literal[1] = 1
    spell_ids: list[str] = Field(min_length=3, max_length=3)
    book_id: str = Field(min_length=1, max_length=60)
    book_state: Literal['intact', 'ash'] = 'intact'


def eligible(character):
    return _normalize_class(field(character, 'char_class', '') or '') == 'Warlock' and (field(character, 'level', 0) or 0) >= 3


def validate_choices(values, policy=None):
    index = SpellReferenceIndex()
    ids = []
    if not isinstance(values, list) or len(values) != 3:
        raise HTTPException(400, '书契需要选择三个不同的戏法。')
    for value in values:
        name = index.canonical(value)
        spell = index.catalog.get(name)
        identity = index.identity_id(name)
        if not spell or spell.get('level') != 0 or not spell.get('classes') or not identity:
            raise HTTPException(400, '请选择已核实2014来源、已收录在职业列表中的戏法。')
        if error := learning_source_error([name], policy):
            raise HTTPException(400, error)
        if identity in ids:
            raise HTTPException(400, '书契不能通过别名重复选择同一个戏法。')
        ids.append(identity)
    return ids


def record(character):
    resources = field(character, 'class_resources', {}) or {}
    value = resources.get(KEY)
    if value is None:
        return None
    try:
        row = PactTome.model_validate(value)
        if not eligible(character) or resources.get('pact_boon') not in BOONS:
            raise ValueError('Tome eligibility changed')
        # Saved grants survive a later book-policy change, but not corrupt identities.
        if validate_choices(row.spell_ids, {'allowed_books':['PHB2014','XGE','TCE']}) != row.spell_ids:
            raise ValueError('Tome requires stable identities')
        return row
    except (ValueError, TypeError, HTTPException) as exc:
        raise HTTPException(409, '书契记录无法验证，请核对存档；不会自动替换。') from exc


def has_book(character, row=None):
    from services.dnd_character_rules import is_dead
    row = row or record(character)
    if not row or row.book_state != 'intact' or is_dead(character):
        return False
    return any(isinstance(item, dict) and item.get('instance_id') == row.book_id
               and item.get('pact_tome_owner') == str(field(character, 'id', ''))
               and item.get('quantity', 1) == 1 and not item.get('destroyed')
               for item in (field(character, 'equipment', {}) or {}).get('gear', []))


def names(character, *, require_book=True):
    row = record(character)
    if not row or require_book and not has_book(character, row):
        return []
    index = SpellReferenceIndex()
    return [index.canonical(value) for value in row.spell_ids]


def book_item(character, row):
    return {'name':'影之书', 'instance_id':row.book_id, 'pact_tome_owner':str(character.id),
            'quantity':1, 'magical':True,
            'desc':'随身携带时可施放书契戏法；它本身不代替法术材料或奥术法器。'}


def grant(character, choices, *, policy=None):
    resources = field(character, 'class_resources', {}) or {}
    if not eligible(character):
        raise HTTPException(400, '书契在邪术师3级解锁。')
    if resources.get(KEY) is not None:
        raise HTTPException(409, '书契已经选定；不能在此更换戏法或领取额外影之书。')
    if resources.get('pact_boon') is not None and resources.get('pact_boon') not in BOONS:
        raise HTTPException(409, '已有其他契约恩赐，不能同时选择书契。')
    ids = validate_choices(choices, policy)
    book_id = 'tome_' + uuid4().hex
    row = PactTome(spell_ids=ids, book_id=book_id)
    equipment = deepcopy(field(character, 'equipment', {}) or {})
    equipment['gear'] = [*(equipment.get('gear') or []), book_item(character, row)]
    character.equipment = equipment
    character.class_resources = {**resources, 'pact_boon':'tome', KEY:row.model_dump()}
    return row


def learning_view(character):
    try:
        row = record(character)
        resources = field(character, 'class_resources', {}) or {}
        return {'eligible':eligible(character), 'other_boon':resources.get('pact_boon') not in (*BOONS, None),
                'selected':names(character, require_book=False) if row else [],
                'book_present':has_book(character, row) if row else False,
                'book_id':row.book_id if row else None, 'book_state':row.book_state if row else None,
                'replacement_scheduled':bool(resources.get('pending_pact_tome')), 'ability':'cha', 'error':None}
    except HTTPException as exc:
        return {'eligible':eligible(character), 'selected':[], 'book_present':False, 'ability':'cha', 'error':str(exc.detail)}
