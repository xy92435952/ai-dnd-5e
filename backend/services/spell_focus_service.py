"""Reviewed class focus permissions, including explicit feat-only spell sources.

This does not grant other classes' focus features or subclass/multiclass
features. Physical worn/shield holy-symbol providers live in their own adapter.
"""
from fastapi import HTTPException
from services.character_feat_service import magic_initiate_learning
from services.dnd_rules import _normalize_class
from services.spell_material_definitions import FOCUS_ITEMS
from services.spell_reference_service import character_spell_index


def available_focus_names(caster, requirement, *, learning_source=None, spell_resource=None):
    from services.artificer_initiate_service import FEAT_SOURCES

    ordinary = [] if spell_resource in FEAT_SOURCES else ordinary_focus_names(
        caster, requirement, learning_source=learning_source)
    return list(dict.fromkeys([
        *ordinary,
        *_artificer_initiate_focus_names(caster, requirement, learning_source, spell_resource),
    ]))


def _artificer_initiate_focus_names(caster, requirement, learning_source, spell_resource):
    from services.artificer_initiate_service import FEAT_SOURCES, learned
    from services.spell_component_service import field

    tool = learned(caster).get('tool')
    if not tool:
        return []
    if spell_resource in FEAT_SOURCES:
        ability = 'int'
    elif spell_resource == 'magic_initiate':
        try:
            index = character_spell_index(caster)
        except (ValueError, TypeError):
            return []
        entry = next((feat for feat in magic_initiate_learning(field(caster, 'feats'))
            if index.identity_id(feat['spell']) == requirement['spell_id']), None)
        ability = 'int' if entry and entry['spellcasting_class'] == 'Wizard' else None
    elif spell_resource in {'mask_of_many_faces', 'monster_grant'}:
        ability = None
    elif learning_source:
        ability = learning_source.ability
    else:
        ability = (field(caster, 'derived', {}) or {}).get('spell_ability')
    if ability != 'int':
        return []
    from services.battle_master_service import normalize_artisan_tool
    return [item['name'] for item in (field(caster, 'equipment', {}) or {}).get('gear', [])
            if isinstance(item, dict) and isinstance(item.get('name'), str)
            and normalize_artisan_tool(item['name']) == tool]


def ordinary_focus_names(caster, requirement, *, learning_source=None):
    read = caster.get if isinstance(caster, dict) else lambda key, default=None: getattr(caster, key, default)
    cls = _normalize_class(read('char_class', '') or '')
    if learning_source is not None:
        if learning_source.id.startswith('magical_secrets:'):
            from services.magical_secrets_learning_service import sources
            return list(FOCUS_ITEMS.get('Bard', [])) if cls == 'Bard' and any(
                row['id'] == learning_source.id and row['spell_id'] == requirement['spell_id']
                and row['spellcasting_class'] == learning_source.spellcasting_class and row['ability'] == learning_source.ability
                for row in sources(caster)) else []
        if learning_source.id.startswith('racial:'):
            return []  # A Wizard-list racial spell does not grant a class focus feature.
        if learning_source.id.startswith('pact:tome:'):
            return list(FOCUS_ITEMS.get('Warlock', [])) if cls == 'Warlock' else []
        if cls not in requirement['focus_classes']:
            return []
        return list(FOCUS_ITEMS.get(cls, [])) if cls == learning_source.spellcasting_class else []
    from services.cantrip_source_service import source_options
    try:
        options = source_options(caster, requirement['spell_id'])
        if options and options[0]['id'].startswith('magical_secrets:'):
            return list(FOCUS_ITEMS.get('Bard', [])) if cls == 'Bard' else []
        if options and options[0]['id'].startswith('racial:'):
            return []
        if options and options[0]['id'].startswith('pact:tome:'):
            return list(FOCUS_ITEMS.get('Warlock', [])) if cls == 'Warlock' else []
    except (HTTPException, ValueError, TypeError):
        return []
    if cls not in requirement['focus_classes']:
        return []
    choices = magic_initiate_learning(read('feats', []) or [])
    if choices:
        try:
            index = character_spell_index(caster)
            spell_id = requirement['spell_id']
            sources = {entry['spellcasting_class'] for entry in choices
                if any(index.identity_id(name) == spell_id
                    for name in [*entry['cantrips'], entry['spell']] if name)}
            # Ordinary saved spell fields remain the existing class-learning
            # authority. A separate feat-only source must match the focus class.
            class_learned = any(index.identity_id(name) == spell_id
                for key in ('cantrips', 'known_spells', 'prepared_spells')
                for name in (read(key, []) or []))
            if sources and not class_learned and cls not in sources:
                return []
        except (ValueError, TypeError):
            return []
    return list(FOCUS_ITEMS.get(cls, []))
