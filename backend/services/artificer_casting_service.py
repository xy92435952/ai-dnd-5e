"""TCE Tools Required for a spell cast through the Artificer class feature."""
from fastapi import HTTPException

from services.artificer_spell_list_service import artificer_spell_entry, artificer_spell_rank_limit
from services.spell_component_service import field, occupied_casting_hands


def artificer_tool_choices():
    from services.battle_master_service import ARTISAN_TOOLS

    return {key: names[1] for key, names in ARTISAN_TOOLS.items() if key != 'tinker'}


def starting_artificer_tool_proficiencies(background_tools, selected):
    from services.battle_master_service import ARTISAN_TOOLS, normalize_artisan_tool

    proficiencies = list(dict.fromkeys([*background_tools, "Thieves' Tools", "Tinker's Tools"]))
    if selected is None:
        return proficiencies
    if selected not in artificer_tool_choices() or any(normalize_artisan_tool(tool) == selected for tool in proficiencies):
        raise HTTPException(400, '请选择一项尚不熟练的工匠工具。')
    return [*proficiencies, ARTISAN_TOOLS[selected][0]]


def artificer_class(caster):
    from services.dnd_rules import _normalize_class

    return _normalize_class(field(caster, 'char_class') or '') == 'Artificer'


def _tool_key(name):
    from services.battle_master_service import ARTISAN_TOOLS, normalize_artisan_tool

    key = normalize_artisan_tool(name)
    if key in {"thieves' tools", '盗贼工具'}:
        return 'thieves'
    return key if key in ARTISAN_TOOLS else None


def artificer_focus(caster, spell, *, learning_source=None, spell_resource=None, others=()):
    from services.artificer_initiate_service import FEAT_SOURCES
    if (not artificer_class(caster)
            or spell_resource in {'magic_initiate', 'mask_of_many_faces', 'monster_grant'}
            or spell_resource in FEAT_SOURCES
            or learning_source is not None and learning_source.id != 'class:Artificer'):
        return None

    from services.spell_reference_service import character_spell_index
    from services.spell_service import spell_service

    name = spell.get('name') or spell.get('name_en') or ''
    entry = artificer_spell_entry(name, spell)
    if entry is None:
        raise HTTPException(400, '这不是当前奇械师的职业法术。')
    max_rank = artificer_spell_rank_limit(field(caster, 'level', 0))
    try:
        index = character_spell_index(caster)
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc
    saved_names = field(caster, 'cantrips' if entry.rank == 0 else 'prepared_spells', []) or []
    saved = index.choices(saved_names)
    saved_english = {(spell_service.get(choice) or {}).get('name_en', choice) for choice in saved}
    if entry.rank > max_rank or (index.canonical(name) not in saved and spell.get('name_en') not in saved_english):
        raise HTTPException(400, '尚未学习或准备这一奇械师法术。')

    # The trusted inventory hand routine also accounts for grappling and shields.
    from services.combat_held_item_service import held_items

    proficiencies = {_tool_key(name) for name in field(caster, 'tool_proficiencies', []) or []}
    proficiencies.discard(None)
    if occupied_casting_hands(caster, others) <= 2:
        for row in held_items(caster):
            item = row['item']
            quantity = item.get('quantity', 1)
            if (row['category'] == 'gear' and item.get('held') is True and type(quantity) is int and quantity > 0
                    and _tool_key(item.get('name')) in proficiencies):
                return item['name']
    raise HTTPException(400, '奇械师施放职业法术需要手持熟练的盗贼工具或工匠工具。')
