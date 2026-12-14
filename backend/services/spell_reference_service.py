"""Identity-aware learning without rewriting saved names or command payloads.

Only exact, reviewed references are merged. Missing runtime entries remain
unavailable; metadata does not install spells or grant casting permission.
"""
from copy import deepcopy
from functools import lru_cache
import json
from pathlib import Path

from services.spell_identity_service import identity_for_catalog_spell, identity_for_id

RECORD_KEY = 'spell_identity_record'
PREPARED_SPELLS_CONFIRMED = '_prepared_spells_confirmed'


def _key(value):
    return ' '.join(str(value or '').replace('’', "'").split()).casefold()


@lru_cache(maxsize=1)
def _legacy_aliases():
    document = json.loads((Path(__file__).resolve().parents[1] / 'data/spell_legacy_aliases_2014.json').read_text(encoding='utf-8'))
    if document['version'] != 1:
        raise ValueError('未知的法术旧名清单版本。')
    aliases = {}
    for name, spell_id in document['aliases'].items():
        if not identity_for_id(spell_id) or _key(name) in aliases:
            raise ValueError('法术旧名清单包含无效身份或重复别名。')
        aliases[_key(name)] = spell_id
    return aliases


def reference_identity(value):
    value = str(value or '').strip()
    return (identity_for_id(value) or identity_for_catalog_spell(value, {})
            or identity_for_id(_legacy_aliases().get(_key(value))))


def public_spell_identity(name, spell):
    """Expose reviewed legacy labels for read-only clients, without new spells."""
    identity = identity_for_catalog_spell(name, spell)
    if identity:
        old_names = [alias for alias, spell_id in _legacy_aliases().items() if spell_id == identity['spell_id']]
        identity['aliases'] = list(dict.fromkeys([*identity['aliases'], *old_names]))
    return identity


def character_spell_index(character=None):
    """Read saved bindings without migrating names, slots, or command receipts."""
    resources = (character.get('class_resources') if isinstance(character, dict)
                 else getattr(character, 'class_resources', None)) or {}
    return SpellReferenceIndex(record=resources.get(RECORD_KEY))


def canonical_spell_name(value, character=None):
    return character_spell_index(character).canonical(value)


def character_spell_names(character, fields):
    """Project learned names for rule checks; corrupt records grant no access."""
    read = character.get if isinstance(character, dict) else lambda key: getattr(character, key, None)
    try:
        index = character_spell_index(character)
    except ValueError:
        return []
    names = []
    for field in fields:
        values = read(field)
        if field == 'known_spells':
            from services.subclass_spell_service import known_spell_fields
            values = known_spell_fields(character, index=index)['known_spells']
        if field == 'prepared_spells':
            from services.subclass_spell_service import cleric_domain_spells
            values = [*(values or []), *cleric_domain_spells(character, index=index)]
        if field == 'cantrips':
            from services.artificer_initiate_service import learned as initiate
            from services.racial_cantrip_service import names as racial_names
            from services.pact_tome_service import names as tome_names
            from services.improved_minor_illusion_learning_service import learned as illusion_spell
            from fastapi import HTTPException
            try:
                values = [*(values or []), *racial_names(character)]
            except HTTPException:
                pass  # Invalid optional grant does not manufacture spell access.
            try:
                illusion = illusion_spell(character)
                if illusion:
                    values = [*(values or []), illusion['name']]
            except HTTPException:
                pass
            feat_cantrip = initiate(character).get('cantrip')
            if feat_cantrip:
                values = [*(values or []), feat_cantrip]
            try:
                values = [*(values or []), *tome_names(character)]
            except HTTPException:
                pass
        for name in values if isinstance(values, list) else []:
            names.append(index.canonical(name))
            identity = identity_for_id(index.identity_id(name))
            if identity:
                names.append(identity['canonical_name'])
    return names


def character_reaction_spell_names(character, legacy_fields=('known_spells', 'prepared_spells')):
    """Read slot-based reaction spells from a daily caster's current prepared list."""
    from services.dnd_rules import SPELL_PREPARATION_TYPE, _normalize_class

    read = character.get if isinstance(character, dict) else lambda key: getattr(character, key, None)
    preparation_type = SPELL_PREPARATION_TYPE.get(_normalize_class(read('char_class') or ''))
    prepared = read('prepared_spells')
    confirmed = (read('class_resources') or {}).get(PREPARED_SPELLS_CONFIRMED) is True
    if preparation_type in {'prepared', 'spellbook'} and (confirmed or (isinstance(prepared, list) and prepared)):
        # Older empty defaults carry no authoritative preparation decision.
        return character_spell_names(character, ('prepared_spells',))
    return character_spell_names(character, legacy_fields)


@lru_cache(maxsize=8)
def _catalog_identity_maps(signature):
    """Index only identity-bearing catalog fields. Never cache a character's bindings."""
    names_by_id = {}
    ids_by_name = {}
    for name, name_en, rules_version in signature:
        if rules_version != '5e_2014':
            continue
        identity = identity_for_catalog_spell(name, {'name_en': name_en}) or (reference_identity(name) if not name_en else None)
        if identity:
            spell_id = identity['spell_id']
            prior = reference_identity(name)
            if prior and prior['spell_id'] != spell_id:
                raise ValueError('目录复用了另一法术的既有别名，须先核实身份迁移。')
            if spell_id in names_by_id and names_by_id[spell_id] != name:
                raise ValueError('目录中存在重复法术身份，须先核实，不能按名字猜测。')
            names_by_id[spell_id] = name
            ids_by_name[name] = spell_id
    return names_by_id, ids_by_name


class SpellReferenceIndex:
    def __init__(self, catalog=None, record=None):
        if catalog is None:
            from services.spell_service import SPELL_REGISTRY
            catalog = SPELL_REGISTRY
        self.catalog = catalog
        signature = tuple((name, spell.get('name_en'), spell.get('rules_version', '5e_2014'))
                          for name, spell in catalog.items())
        names, ids = _catalog_identity_maps(signature)
        self.names_by_id = names.copy()
        self.ids_by_name = ids.copy()
        self.bindings = {}
        if record is not None:
            if not isinstance(record, dict) or record.get('version') != 1 or not isinstance(record.get('bindings'), dict):
                raise ValueError('已保存的法术身份记录格式不受支持，请先核实存档。')
            for name, spell_id in record['bindings'].items():
                identity = reference_identity(name)
                current = self.ids_by_name.get(name)
                if (not identity_for_id(spell_id) or (identity and identity['spell_id'] != spell_id)
                        or (current and current != spell_id) or (name in catalog and catalog[name].get('rules_version', '5e_2014') != '5e_2014')):
                    raise ValueError(f'已保存的【{name}】法术身份发生冲突，请先核实存档。')
                self.bindings[name] = spell_id

    def identity_id(self, value):
        if value in self.catalog:
            # An explicitly modern/unreviewed runtime entry cannot inherit a
            # legacy identity just because its display label is reused.
            return self.ids_by_name.get(value)
        identity = reference_identity(value)
        return self.bindings.get(value) or (identity['spell_id'] if identity else None)

    def canonical(self, value):
        value = str(value).strip()
        spell_id = self.identity_id(value)
        return self.names_by_id.get(spell_id, value)

    def choices(self, values):
        return [self.canonical(value) for value in values or []]

    def preserve_names(self, original, updated):
        previous = {self.canonical(name): name for name in original or []}
        return [previous.get(name, name) for name in updated]

    def validate_saved_choices(self, values):
        keys = [self.identity_id(value) or str(value) for value in values or []]
        if len(keys) != len(set(keys)):
            raise ValueError('旧存档重复记录了同一法术，请先核实；不会自动合并或重新分配学习名额。')


def validate_saved_spell_identity(resources, known, cantrips):
    record = (resources or {}).get(RECORD_KEY)
    index = SpellReferenceIndex(record=record)
    index.validate_saved_choices(known)
    index.validate_saved_choices(cantrips)
    free = (resources or {}).get('third_caster_unrestricted_spells', [])
    index.validate_saved_choices(free)
    known_keys = {index.identity_id(name) or name for name in known or []}
    if any((index.identity_id(name) or name) not in known_keys for name in free):
        raise ValueError('已保存的不限学派名额不属于已知法术，请先核实存档。')
    if record is not None:
        free_ids = [index.identity_id(name) for name in free]
        if record.get('unrestricted_spell_ids') != free_ids:
            raise ValueError('已保存的不限学派法术身份与原名额不一致，请先核实存档。')
    return index


def with_spell_identity_record(resources, known, cantrips, *, unrestricted_origin=None, feats=None):
    result = deepcopy(resources or {})
    previous = result.get(RECORD_KEY)
    index = SpellReferenceIndex(record=previous)
    index.validate_saved_choices(known)
    index.validate_saved_choices(cantrips)
    from services.spell_source_policy_service import feat_spell_names
    feat_names = feat_spell_names(feats)
    names = list(dict.fromkeys([*(known or []), *(cantrips or []), *feat_names, *result.get('third_caster_unrestricted_spells', [])]))
    bindings = {name: index.identity_id(name) for name in names if index.identity_id(name)}
    result[RECORD_KEY] = {
        'version': 1, 'bindings': bindings,
        'unresolved': [name for name in names if name not in bindings],
        'unrestricted_origin': (previous or {}).get('unrestricted_origin') or unrestricted_origin or 'none',
        'unrestricted_spell_ids': [bindings.get(name) for name in result.get('third_caster_unrestricted_spells', [])],
    }
    return result
