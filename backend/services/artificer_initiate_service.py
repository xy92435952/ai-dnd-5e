"""TCE Artificer Initiate learning, spell provenance, and long-rest use."""
from functools import lru_cache

from fastapi import HTTPException

from services.battle_master_service import ARTISAN_TOOLS
from services.spell_component_service import field

FEAT_NAME = 'Artificer Initiate'
SOURCE_ID = 'artificer_initiate'
SLOT_SOURCE = 'artificer_initiate_slot'
RESOURCE_KEY = 'artificer_initiate_spell_uses_remaining'
FEAT_SOURCES = {SOURCE_ID, SLOT_SOURCE}
ACTION_SPELLS = {'Cure Wounds'}


def choice_catalog(spell_service):
    spells = spell_service.get_for_class('Artificer', 1)
    return {
        'cantrips': [{'name': spell['name'], 'name_en': spell.get('name_en')} for spell in spells if spell['level'] == 0],
        'spells': [{'name': spell['name'], 'name_en': spell.get('name_en')} for spell in spells if spell['level'] == 1],
        'tools': {key: names[1] for key, names in ARTISAN_TOOLS.items()},
    }


@lru_cache(maxsize=1)
def _spell_choices():
    from services.character_feat_service import _spell_name_lookup
    from services.spell_service import spell_service

    options = choice_catalog(spell_service)
    return _spell_name_lookup(options['cantrips']), _spell_name_lookup(options['spells'])


def normalize_choices(feat, *, required=False):
    from services.character_feat_service import CharacterFeatError

    if not isinstance(feat, dict):
        feat = {}
    cantrips, spells = _spell_choices()
    cantrip = cantrips.get(str(feat.get('cantrip') or '').strip().lower())
    spell = spells.get(str(feat.get('spell') or '').strip().lower())
    tool = feat.get('tool')
    if cantrip and spell and isinstance(tool, str) and tool in ARTISAN_TOOLS:
        return {'cantrip': cantrip, 'spell': spell, 'tool': tool}
    if required:
        raise CharacterFeatError(400, '奇械师入门需要分别选择一个奇械师戏法、一个一环法术和一种工匠工具。')
    return {}


def learned(caster):
    from services.character_feat_service import _canonical_feat_name, _feat_name

    for feat in field(caster, 'feats', []) or ():
        if _canonical_feat_name(_feat_name(feat)) == FEAT_NAME:
            return normalize_choices(feat)
    return {}


def knows(caster, name, *, cantrip=False):
    from services.spell_reference_service import character_spell_index

    selection = learned(caster).get('cantrip' if cantrip else 'spell')
    if not selection:
        return False
    try:
        index = character_spell_index(caster)
    except ValueError:
        return False
    return index.canonical(selection) == index.canonical(name)


def remaining(caster):
    value = (field(caster, 'class_resources', {}) or {}).get(RESOURCE_KEY)
    return int(value == 1 and type(value) is int)


def action_options(caster):
    selection = learned(caster)
    if not selection:
        return None
    from services.exploration_sleep_service import slot_access
    from services.spell_service import spell_service

    name = selection['spell']
    spell = spell_service.get(name) or {}
    if spell.get('name_en') not in ACTION_SPELLS:
        return None
    options = []
    if uses := remaining(caster):
        options.append({'level': 1, 'resource': SOURCE_ID, 'remaining': uses})
    for level in range(1, 10):
        slots = (caster.spell_slots or {}).get(spell_service.slot_key(level), 0)
        if level > 1 and slots <= 0:
            continue
        ordinary, magic_initiate = slot_access(caster, level, name)
        if ordinary and slots > 0 and not magic_initiate:
            options.append({'level': level, 'resource': 'slot', 'remaining': slots})
        if magic_initiate:
            options.append({'level': level, 'resource': 'magic_initiate', 'remaining': 1})
        if slots > 0:
            options.append({'level': level, 'resource': SLOT_SOURCE, 'remaining': slots})
    return {'spell': name, 'options': options}


def validate_action_selection(caster, spell, level, resource):
    name = spell.get('name_en')
    if resource is not None:
        validate_action_resource(caster, spell, level, resource)
    elif name in ACTION_SPELLS and knows(caster, name):
        from services.exploration_sleep_service import slot_access
        ordinary, magic_initiate = slot_access(caster, level, spell.get('name') or name)
        if not ordinary and not magic_initiate:
            raise HTTPException(400, '请选择奇械师入门的免费次数或法术位。')


def validate_action_resource(caster, spell, level, resource):
    name = spell.get('name_en')
    if (resource not in FEAT_SOURCES or name not in ACTION_SPELLS or spell.get('level') != 1
            or spell.get('rules_version', '5e_2014') != '5e_2014' or not knows(caster, name)):
        raise HTTPException(400, '当前不能通过奇械师入门施放所选法术。')
    if resource == SOURCE_ID and (level != 1 or not remaining(caster)):
        raise HTTPException(400, '没有可用的奇械师入门一环免费次数。')


def resource_result(caster):
    return {'resource_source': SOURCE_ID, 'resource_key': RESOURCE_KEY, 'uses_remaining': remaining(caster)}


def spend(caster, spell_name):
    if not knows(caster, spell_name) or not remaining(caster):
        raise HTTPException(400, '没有可用的奇械师入门施法次数。')
    caster.class_resources = {**(caster.class_resources or {}), RESOURCE_KEY: 0}
