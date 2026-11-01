"""2014 Magical Secrets learning plans, without database or casting side effects.

The caller must authorize/lock the character, enforce the shared level-up
replacement budget, and commit the complete plan with its command receipt.
HTTP, creation/level-up UI, and casting-source integration are separate work.
Flat spell lists remain intact; this ledger identifies which entries consume
Magical Secrets slots. Missing legacy provenance is never inferred on reads.
"""
from copy import deepcopy
from dataclasses import dataclass
from functools import lru_cache
import json
from pathlib import Path

from fastapi import HTTPException

from schemas.magical_secrets import MagicalSecrets, SecretGrant, SecretSlot, SecretReplacement
from services.dnd_rules import _normalize_class, get_cantrips_count
from services.spell_component_service import field
from services.spell_reference_service import character_spell_index, with_spell_identity_record
from services.spell_identity_service import identity_for_id
from services.spell_source_policy_service import learning_source_error, POLICY_KEY, source_policy

KEY = 'magical_secrets'


@dataclass(frozen=True)
class Grant:
    level: int
    max_spell_level: int
    counts_against_known: bool


GRANTS = {
    'lore_6': Grant(6, 3, False),
    'bard_10': Grant(10, 5, True),
    'bard_14': Grant(14, 7, True),
    'bard_18': Grant(18, 9, True),
}


@lru_cache(maxsize=1)
def _bard_list():
    document = json.loads((Path(__file__).resolve().parents[1] / 'data/bard_srd_spell_list_2014.json').read_text(encoding='utf-8'))
    if document['version'] != 1 or document['rules_version'] != '5e_2014':
        raise ValueError('诗人职业法术表的规则来源版本不受支持。')
    return {name.casefold(): level for name, level in document['spells'].items()}


@lru_cache(maxsize=1)
def _reviewed_levels():
    document = json.loads((Path(__file__).resolve().parents[1] / 'data/magical_secrets_spell_levels_2014.json').read_text(encoding='utf-8'))
    if (document['version'] != 1 or document['rules_version'] != '5e_2014'
            or any(not identity_for_id(key) or type(level) is not int or not 0 <= level <= 9
                   for key, level in document['levels'].items())):
        raise ValueError('魔法奥秘的法术环级来源记录不受支持。')
    return document['levels']


def _is_reviewed_bard_spell(index, name, spell):
    identity = identity_for_id(index.identity_id(name))
    aliases = [identity['canonical_name'], *identity['aliases']] if identity else [spell.get('name_en') or name]
    return (type(spell.get('level')) is int and spell.get('rules_version', '5e_2014') == '5e_2014'
            and any(_bard_list().get(alias.casefold()) == spell.get('level') for alias in aliases))


def _learning_policy(character, policy):
    # Bound-campaign callers must pass the authoritative campaign policy.
    saved = (field(character, 'class_resources', {}) or {}).get(POLICY_KEY)
    return source_policy(saved if policy is None else policy)


def available_grants(character):
    """Only single-class Bard levels are currently represented by this planner."""
    level = field(character, 'level', 1)
    if type(level) is not int or not 1 <= level <= 20:
        raise ValueError('诗人等级必须是1至20的整数。')
    if field(character, 'multiclass_info'):
        raise ValueError('魔法奥秘尚未接入多职业等级，不能按角色总等级授予。')
    if _normalize_class(field(character, 'char_class', '')) != 'Bard':
        return {}
    return {key: grant for key, grant in GRANTS.items() if level >= grant.level
            and (key != 'lore_6' or field(character, 'subclass') == 'Lore')}


def ordinary_capacity(level):
    """Reserve all base Secrets slots, even when they are not selected yet."""
    if type(level) is not int or not 1 <= level <= 20:
        raise ValueError('诗人等级必须是1至20的整数。')
    from services.character_leveling_service import SPELLS_KNOWN, _progression_count
    reserved = sum(2 for grant in GRANTS.values() if grant.counts_against_known and level >= grant.level)
    return {'known_spells': _progression_count(SPELLS_KNOWN['Bard'], level) - reserved,
            'cantrips': get_cantrips_count('Bard', level)}


def _spell(index, value, *, max_level, bard_only=False):
    name = index.canonical(value)
    spell = index.catalog.get(name)
    identity = index.identity_id(name)
    if (not identity or not spell or type(spell.get('level')) is not int
            or _reviewed_levels().get(identity) != spell['level']
            or not 0 <= spell['level'] <= max_level
            or not isinstance(spell.get('classes'), list) or not spell['classes']
            or bard_only and (not _is_reviewed_bard_spell(index, name, spell) or spell['level'] == 0)):
        raise ValueError('请选择符合环级、职业列表且已核实2014身份的现有法术。')
    return identity, name, spell


def _flat_lists(character, index):
    values = {}
    for key in ('known_spells', 'cantrips'):
        raw = field(character, key, []) or []
        if not isinstance(raw, list) or any(not isinstance(name, str) or not name.strip() for name in raw):
            raise ValueError('已知法术或戏法列表格式不受支持。')
        index.validate_saved_choices(raw)
        values[key] = list(raw)
    if set(index.choices(values['known_spells'])) & set(index.choices(values['cantrips'])):
        raise ValueError('同一法术不能同时记为戏法与有环法术。')
    return values


def _validated_record(character, index):
    value = (field(character, 'class_resources', {}) or {}).get(KEY)
    if value is None:
        return None
    row = MagicalSecrets.model_validate(value)
    grants = available_grants(character)
    if _normalize_class(field(character, 'char_class', '')) != 'Bard':
        raise ValueError('当前职业没有魔法奥秘。')
    flat = _flat_lists(character, index)
    seen, replaced_levels = set(), set()
    for key, saved in row.grants.items():
        if key not in grants:
            raise ValueError('已保存的魔法奥秘来源尚未解锁。')
        definition = grants[key]
        initial_ids = set()
        for slot in saved.slots:
            identity, _, spell = _spell(index, slot.initial_spell_id, max_level=definition.max_spell_level)
            if identity != slot.initial_spell_id or identity in initial_ids:
                raise ValueError('魔法奥秘必须保存不同的稳定法术身份。')
            initial_ids.add(identity)
            previous_level, previous_id = definition.level, identity
            for replacement in slot.replacements:
                if (spell['level'] == 0 or not previous_level < replacement.bard_level <= field(character, 'level')
                        or replacement.bard_level in replaced_levels):
                    raise ValueError('魔法奥秘替换的等级或每级一次名额不合法。')
                identity, _, spell = _spell(index, replacement.spell_id,
                    max_level=min(9, (replacement.bard_level + 1) // 2), bard_only=True)
                if identity != replacement.spell_id or identity == previous_id:
                    raise ValueError('替换必须保存另一法术的稳定身份。')
                replaced_levels.add(replacement.bard_level)
                previous_level, previous_id = replacement.bard_level, identity
            if slot.spell_id in seen:
                raise ValueError('不同魔法奥秘名额不能重复授予同一个法术。')
            seen.add(slot.spell_id)
            target = 'cantrips' if spell['level'] == 0 else 'known_spells'
            if slot.spell_id not in {index.identity_id(name) for name in flat[target]}:
                raise ValueError('魔法奥秘的当前法术不在角色已学列表中。')
    return row


def record(character):
    """Read-only, policy-independent validation of an already saved grant."""
    try:
        return _validated_record(character, character_spell_index(character))
    except (ValueError, TypeError, AttributeError) as exc:
        raise HTTPException(409, f'魔法奥秘记录无法验证：{exc} 不会自动改写存档。') from exc


def _inventory(character, index, row):
    flat = _flat_lists(character, index)
    secrets = {slot.spell_id for grant in (row.grants.values() if row else []) for slot in grant.slots}
    ordinary = {key: [name for name in names if index.identity_id(name) not in secrets] for key, names in flat.items()}
    capacity = ordinary_capacity(field(character, 'level', 1))
    for key, names in ordinary.items():
        if len(names) > capacity[key]:
            raise ValueError('旧角色超出普通诗人名额，请明确核对原魔法奥秘；不会自动删除或挪用已学法术。')
        for name in names:
            spell = index.catalog.get(index.canonical(name))
            # Existing unidentified Bard spells can stay, but cannot become a
            # Secrets grant until their source identity has been reviewed.
            if (not spell or not _is_reviewed_bard_spell(index, name, spell)
                    or spell['level'] > min(9, (field(character, 'level') + 1) // 2)
                    or (spell.get('level') == 0) != (key == 'cantrips')):
                raise ValueError('旧角色含有未归属的跨职业法术，请先核对学习来源。')
    return flat, {key: capacity[key] - len(ordinary[key]) for key in capacity}


def _plan(character, row, flat):
    resources = deepcopy(field(character, 'class_resources', {}) or {})
    resources[KEY] = row.model_dump()
    resources = with_spell_identity_record(resources, flat['known_spells'], flat['cantrips'], feats=field(character, 'feats'))
    updated = {**flat, 'class_resources': resources}
    probe = {'char_class': field(character, 'char_class'), 'subclass': field(character, 'subclass'),
             'level': field(character, 'level'), 'multiclass_info': field(character, 'multiclass_info'), **updated}
    index = character_spell_index(probe)
    _validated_record(probe, index)
    _, remaining = _inventory(probe, index, row)
    return {**updated, 'ordinary_remaining': remaining,
            'unselected_grants': [key for key in available_grants(probe) if key not in row.grants]}


def select_grants(character, selections, *, policy=None, adopt_existing=False):
    """Plan complete pairs; explicit legacy adoption retains original flat names.

    This does not spend a level-up or mutate the character. It is not an HTTP
    handler and must not be called from a GET or a casting-access fallback.
    """
    try:
        if type(adopt_existing) is not bool or not isinstance(selections, dict) or not selections:
            raise ValueError('请按已解锁来源选择成对法术。')
        index = character_spell_index(character)
        policy = _learning_policy(character, policy)
        row = record(character) or MagicalSecrets()
        grants = available_grants(character)
        flat = _flat_lists(character, index)
        all_ids = {index.identity_id(name) or index.canonical(name) for names in flat.values() for name in names}
        secret_ids = {slot.spell_id for grant in row.grants.values() for slot in grant.slots}
        for key, choices in selections.items():
            if key not in grants:
                raise ValueError('该魔法奥秘来源尚未解锁。')
            if key in row.grants:
                raise HTTPException(409, '这组魔法奥秘已经选定；不能重复领取或在此更换。')
            if not isinstance(choices, list) or len(choices) != 2 or any(not isinstance(v, str) for v in choices):
                raise ValueError('每组魔法奥秘需要选择两个不同的法术或戏法。')
            slots = []
            for value in choices:
                identity, name, spell = _spell(index, value, max_level=grants[key].max_spell_level)
                if error := learning_source_error([name], policy, catalog=index.catalog):
                    raise ValueError(error)
                if identity in secret_ids or identity in all_ids and not adopt_existing:
                    raise ValueError('不能重复学习已有法术；旧档来源须通过明确的归属核对处理。')
                target = 'cantrips' if spell['level'] == 0 else 'known_spells'
                if identity in all_ids and identity not in {index.identity_id(v) for v in flat[target]}:
                    raise ValueError('旧法术环级与其保存列表不一致。')
                if identity not in all_ids:
                    flat[target].append(name)
                all_ids.add(identity)
                secret_ids.add(identity)
                slots.append(SecretSlot(initial_spell_id=identity))
            row.grants[key] = SecretGrant(slots=slots)
        return _plan(character, row, flat)
    except (ValueError, TypeError, AttributeError) as exc:
        raise HTTPException(400, str(exc)) from exc


def replace_secret(character, old_spell, new_spell, *, next_level, policy=None, other_replacements=0):
    """Plan one Secrets replacement within the *shared* Bard level-up allowance.

    It retains the original grant's quota, even after selecting a Bard-list
    spell. Cantrip replacement and optional Tasha features are not enabled.
    The caller applies this plan in the same transaction as the level gain.
    """
    try:
        if (type(next_level) is not int or next_level != field(character, 'level', 1) + 1 or next_level > 20
                or type(other_replacements) is not int or other_replacements != 0):
            raise ValueError('只能在下一诗人等级使用共用的一次法术替换名额。')
        row = record(character)
        if row is None:
            raise ValueError('没有可验证的魔法奥秘学习来源。')
        index = character_spell_index(character)
        policy = _learning_policy(character, policy)
        flat, _ = _inventory(character, index, row)
        old_id = index.identity_id(old_spell)
        slot = next((slot for grant in row.grants.values() for slot in grant.slots if slot.spell_id == old_id), None)
        if slot is None:
            raise ValueError('替换目标不属于已保存的魔法奥秘。')
        if index.catalog[index.canonical(old_id)]['level'] == 0:
            raise ValueError('此入口尚不支持魔法奥秘戏法替换；不会借用可选规则。')
        identity, name, _ = _spell(index, new_spell, max_level=min(9, (next_level + 1) // 2), bard_only=True)
        if error := learning_source_error([name], policy, catalog=index.catalog):
            raise ValueError(error)
        if identity in {index.identity_id(v) for values in flat.values() for v in values}:
            raise ValueError('不能替换为已经学会的同一法术。')
        slot.replacements.append(SecretReplacement(bard_level=next_level, spell_id=identity))
        flat['known_spells'] = [name if index.identity_id(v) == old_id else v for v in flat['known_spells']]
        # Validate against the future class level, without changing live level.
        probe = {'char_class': field(character, 'char_class'), 'subclass': field(character, 'subclass'),
                 'level': next_level, 'multiclass_info': field(character, 'multiclass_info'),
                 'class_resources': field(character, 'class_resources'), 'feats': field(character, 'feats')}
        return _plan(probe, row, flat)
    except (ValueError, TypeError, AttributeError, KeyError) as exc:
        raise HTTPException(400, str(exc)) from exc


def sources(character):
    """Learning provenance only: this function grants no casting/focus access."""
    row = record(character)
    if row is None:
        return []
    index = character_spell_index(character)
    return [{'id': f'magical_secrets:{key}:{position}', 'spell_id': slot.spell_id,
             'name': index.canonical(slot.spell_id), 'spellcasting_class': 'Bard', 'ability': 'cha',
             'grant_level': GRANTS[key].level, 'counts_against_known': GRANTS[key].counts_against_known}
            for key, grant in row.grants.items() for position, slot in enumerate(grant.slots)]


def learning_view(character):
    if _normalize_class(field(character, 'char_class', '') or '') != 'Bard':
        return {'eligible':False, 'grants':[], 'error':None}
    try:
        grants = available_grants(character)
        row = record(character)
        index = character_spell_index(character)
        choices = sources(character)
        result = {'eligible':True, 'grants':[
            {'id':key, 'level':grant.level, 'max_spell_level':grant.max_spell_level,
             'counts_against_known':grant.counts_against_known,
             'selected':[item for item in choices if item['id'].startswith(f'magical_secrets:{key}:')]}
            for key, grant in grants.items()], 'error':None, 'record_error':False}
        try:
            _, remaining = _inventory(character, index, row)
            result['ordinary_remaining'] = remaining
        except ValueError as exc:
            result['error'] = str(exc)
        return result
    except (HTTPException, ValueError, TypeError) as exc:
        return {'eligible':True, 'grants':[], 'record_error':True, 'error':str(getattr(exc, 'detail', exc))}


def choice_catalog():
    index = character_spell_index()
    choices = []
    from services.spell_component_service import component_definition
    for name, spell in index.catalog.items():
        try:
            identity, _, _ = _spell(index, name, max_level=9)
        except ValueError:
            continue
        choices.append({'name':name, 'spell_id':identity, 'level':spell['level'],
                        'unavailable':None if component_definition(spell) else '施法成分尚未核实，暂不可自动结算'})
    return {'grants':{key:{'level':value.level, 'max_spell_level':value.max_spell_level,
                          'counts_against_known':value.counts_against_known} for key,value in GRANTS.items()},
            'spells':choices, 'ordinary_capacity':{str(level):ordinary_capacity(level) for level in range(1,21)}}
