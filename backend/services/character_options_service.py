from services.dnd_rules import (
    ALIGNMENTS,
    ALL_LANGUAGES,
    ALL_SKILLS,
    ARMOR,
    ASI_LEVELS,
    ASI_LEVELS_FIGHTER,
    ASI_LEVELS_ROGUE,
    BACKGROUNDS,
    BACKGROUND_EQUIPMENT,
    BACKGROUND_FEATURES,
    BATTLE_MASTER_MANEUVERS,
    BATTLE_MASTER_MANEUVERS_KNOWN_BY_LEVEL,
    CLASSES,
    CLASS_ARMOR_PROFICIENCY,
    CLASS_SAVE_PROFICIENCIES,
    CLASS_SKILL_CHOICES,
    CLASS_WEAPON_PROFICIENCY,
    FEATS,
    FIGHTING_STYLES,
    FIGHTING_STYLE_CLASSES,
    RACIAL_ABILITY_BONUSES,
    RACIAL_LANGUAGES,
    RACES,
    SPELLCASTER_CLASSES,
    SPELL_PREPARATION_TYPE,
    STARTING_EQUIPMENT,
    STARTING_GEAR_PACKS,
    STARTING_SPELLS_COUNT,
    SUBCLASS_BONUS_SPELLS,
    WEAPONS,
    get_cantrips_count,
    get_item_zh,
)
from services.character_feat_service import magic_initiate_spell_options
from services.dnd_subclass_progression import SUBCLASS_OPTIONS, SUBCLASS_UNLOCK_LEVELS
from services.subclass_spell_service import all_subclass_bonus_spell_details


def build_character_options(spell_service) -> dict:
    from services.artificer_initiate_service import choice_catalog as artificer_initiate_catalog
    from services.artificer_casting_service import artificer_tool_choices
    from services.spell_reference_service import public_spell_identity
    from schemas.spell_sources import SpellSourcePolicy
    from services.subclass_coverage_service import subclass_coverage_catalog
    from services.subclass_choice_service import choice_catalog
    from services.metamagic_learning_service import OPTIONS as metamagic_options
    from services.character_leveling_service import SPELLS_KNOWN, _progression_count
    from services.spell_component_service import component_definition
    from services.third_caster_service import third_caster_catalog
    from services.rule_support_service import class_support_catalog, spell_support
    classes_with_cantrips = [*SPELLCASTER_CLASSES, 'Artificer']
    classes_with_spell_lists = [*classes_with_cantrips, 'Ranger']
    spell_support_catalog = {s['name']: spell_support(s['name'], s)
                             for cls in classes_with_spell_lists for s in spell_service.get_for_class(cls)}
    class_cantrips = {
        cls: [spell["name"] for spell in spell_service.get_cantrips_for_class(cls)]
        for cls in classes_with_cantrips
    }
    class_spells = {
        cls: [spell["name"] for spell in spell_service.get_for_class(cls) if spell["level"] > 0]
        for cls in classes_with_spell_lists
    }
    class_spell_details = {
        cls: [
            {"name": spell["name"], "level": spell["level"], **({'school': spell['school']} if spell.get('school') else {})}
            for spell in spell_service.get_for_class(cls)
            if spell["level"] > 0
        ]
        for cls in classes_with_spell_lists
    }
    from services.bard_spell_learning_service import bard_spell_details
    from services.magical_secrets_learning_service import choice_catalog as secrets_catalog, ordinary_capacity
    bard_spells = bard_spell_details(spell_service)
    class_cantrips['Bard'] = [spell['name'] for spell in bard_spells if spell['level'] == 0]
    class_spells['Bard'] = [spell['name'] for spell in bard_spells if spell['level'] > 0]
    class_spell_details['Bard'] = [{'name':spell['name'], 'level':spell['level']} for spell in bard_spells if spell['level'] > 0]
    starting_cantrips_count = {
        cls: get_cantrips_count(cls, 1)
        for cls in classes_with_cantrips
    }

    return {
        'artificer_tool_choices': artificer_tool_choices(),
        'magical_secrets_rules': secrets_catalog(),
        'spell_source_default': SpellSourcePolicy().model_dump(),
        'spell_source_catalog': {spell['name']: identity for cls in classes_with_spell_lists
            for spell in spell_service.get_for_class(cls)
            if (identity := public_spell_identity(spell['name'], spell)) is not None},
        "rules_support": {"classes": class_support_catalog(), "spells": spell_support_catalog,
                          "subclasses": subclass_coverage_catalog()},
        "races": RACES,
        "classes": CLASSES,
        "backgrounds": BACKGROUNDS,
        "alignments": ALIGNMENTS,
        "racial_bonuses": RACIAL_ABILITY_BONUSES,
        "class_skill_choices": CLASS_SKILL_CHOICES,
        "class_save_proficiencies": CLASS_SAVE_PROFICIENCIES,
        "all_skills": ALL_SKILLS,
        "class_cantrips": class_cantrips,
        "racial_cantrip_rules": {"races": ["Elf", "精灵"], "spell_list_class": "Wizard", "ability": "int"},
        "pact_tome_rules": {"class": "Warlock", "level": 3, "count": 3, "ability": "cha",
            "cantrips": list(dict.fromkeys(name for names in class_cantrips.values() for name in names)),
            "unavailable": {spell['name']: '施法成分尚未核实，暂不可自动结算' for cls in SPELLCASTER_CLASSES
                for spell in spell_service.get_cantrips_for_class(cls) if component_definition(spell) is None}},
        "class_spells": class_spells,
        "class_spell_details": class_spell_details,
        "starting_cantrips_count": starting_cantrips_count,
        "starting_spells_count": STARTING_SPELLS_COUNT,
        "starting_spell_progression": {
            **{cls: {str(level): {'cantrips': get_cantrips_count(cls, level), 'spells': STARTING_SPELLS_COUNT[cls]}
                     for level in range(1, 21)} for cls in ('Cleric', 'Druid', 'Sorcerer', 'Wizard')},
            "Bard":{str(level):{'cantrips':get_cantrips_count('Bard',level),
            'spells':ordinary_capacity(level)['known_spells']} for level in range(1,21)},
            "Artificer": {str(level): {'cantrips': get_cantrips_count('Artificer', level)}
                          for level in range(1, 21)},
            **{cls: {str(level): {'cantrips': get_cantrips_count(cls, level),
                'spells': _progression_count(SPELLS_KNOWN[cls], level)} for level in range(1, 21)}
                for cls in ('Warlock', 'Ranger')}},
        "spellcaster_classes": classes_with_cantrips,
        "fighting_styles": FIGHTING_STYLES,
        "fighting_style_classes": FIGHTING_STYLE_CLASSES,
        "weapons": WEAPONS,
        "armor": ARMOR,
        "starting_equipment": {
            **STARTING_EQUIPMENT,
            "Artificer": [{**option, 'items': [{**item, 'zh': get_item_zh(item['name'])} for item in option['items']]}
                          for option in STARTING_EQUIPMENT['Artificer']],
        },
        "starting_gear_packs": build_starting_gear_pack_options(),
        "background_equipment": build_background_equipment_options(),
        "background_features": BACKGROUND_FEATURES,
        "racial_languages": RACIAL_LANGUAGES,
        "all_languages": ALL_LANGUAGES,
        "spell_preparation_type": SPELL_PREPARATION_TYPE,
        "subclass_bonus_spells": SUBCLASS_BONUS_SPELLS,
        "subclass_bonus_spell_details": all_subclass_bonus_spell_details(spell_service),
        "subclass_unlock_levels": SUBCLASS_UNLOCK_LEVELS,
        "subclass_options": SUBCLASS_OPTIONS,
        "subclass_feature_choices": choice_catalog(),
        "metamagic_options": {key: dict(value) for key, value in metamagic_options.items()},
        "third_caster_rules": third_caster_catalog(),
        "feats": FEATS,
        "magic_initiate_spell_options": magic_initiate_spell_options(spell_service),
        "artificer_initiate_options": artificer_initiate_catalog(spell_service),
        "maneuvers": BATTLE_MASTER_MANEUVERS,
        "battle_master_maneuvers_known_by_level": BATTLE_MASTER_MANEUVERS_KNOWN_BY_LEVEL,
        "asi_levels": ASI_LEVELS,
        "asi_levels_fighter": ASI_LEVELS_FIGHTER,
        "asi_levels_rogue": ASI_LEVELS_ROGUE,
        "class_armor_proficiency": CLASS_ARMOR_PROFICIENCY,
        "class_weapon_proficiency": CLASS_WEAPON_PROFICIENCY,
    }


def build_starting_gear_pack_options() -> dict:
    return {
        pack_name: [
            {"name": item_name, "zh": get_item_zh(item_name), "quantity": quantity}
            for item_name, quantity in items
        ]
        for pack_name, items in STARTING_GEAR_PACKS.items()
    }


def build_background_equipment_options() -> dict:
    return {
        background: {
            "gold": config.get("gold", 0),
            "items": [
                {"name": item_name, "zh": get_item_zh(item_name), "quantity": quantity}
                for item_name, quantity in config.get("items", [])
            ],
        }
        for background, config in BACKGROUND_EQUIPMENT.items()
    }
