from services.dnd_data import CLERIC_DOMAIN_SPELLS, RANGER_BONUS_KNOWN_SPELLS, SUBCLASS_BONUS_SPELLS


SUBCLASS_BONUS_SPELL_ALIASES = {
    **{name.removesuffix(" Domain"): name for name in CLERIC_DOMAIN_SPELLS},
    "Fiend": "The Fiend",
    "Archfey": "The Archfey",
    "Great Old One": "The Great Old One",
}


def subclass_bonus_spell_key(subclass: str | None) -> str | None:
    requested = (subclass or "").strip()
    if not requested:
        return None
    if requested in SUBCLASS_BONUS_SPELLS:
        return requested
    if requested in SUBCLASS_BONUS_SPELL_ALIASES:
        return SUBCLASS_BONUS_SPELL_ALIASES[requested]
    requested_lower = requested.lower()
    for key in SUBCLASS_BONUS_SPELLS:
        if key.lower() == requested_lower:
            return key
    for alias, key in SUBCLASS_BONUS_SPELL_ALIASES.items():
        if alias.lower() == requested_lower:
            return key
    return None


def raw_subclass_bonus_spell_names(
    subclass: str | None,
    *,
    level: int | None = None,
) -> list[str]:
    key = subclass_bonus_spell_key(subclass)
    if not key:
        return []

    names: list[str] = []
    for threshold, spells in sorted(SUBCLASS_BONUS_SPELLS.get(key, {}).items()):
        if level is not None and int(threshold) > int(level):
            continue
        names.extend(spells)
    return names


def cleric_domain_names(char_class, subclass, level):
    from services.dnd_rules import _normalize_class
    key = subclass_bonus_spell_key(subclass)
    if _normalize_class(char_class or '') != 'Cleric' or key not in CLERIC_DOMAIN_SPELLS:
        return []
    return raw_subclass_bonus_spell_names(key, level=level)


def _resolved_grant_names(names, index):
    by_english = {}
    for display_name, spell in index.catalog.items():
        if spell.get('rules_version', '5e_2014') == '5e_2014' and spell.get('name_en') in names:
            by_english.setdefault(spell['name_en'], []).append(display_name)
    resolved = {}
    for name in names:
        identity = index.identity_id(name)
        if identity in index.names_by_id:
            resolved[name] = index.names_by_id[identity]
        # The subclass table verifies this grant. Match older entries
        # without a shared identity only by a unique English catalogue name.
        elif len(by_english.get(name, ())) == 1:
            resolved[name] = by_english[name][0]
    return resolved


def cleric_domain_choices(char_class, subclass, level, index):
    names = cleric_domain_names(char_class, subclass, level)
    if not names:
        return set()
    return set(index.choices(names)) | set(_resolved_grant_names(names, index).values())


def ranger_bonus_names(char_class, subclass, level):
    from services.dnd_rules import _normalize_class
    key = subclass_bonus_spell_key(subclass)
    if _normalize_class(char_class or '') != 'Ranger' or key not in RANGER_BONUS_KNOWN_SPELLS:
        return []
    return raw_subclass_bonus_spell_names(key, level=level)


def ranger_bonus_choices(char_class, subclass, level, index):
    names = ranger_bonus_names(char_class, subclass, level)
    if not names:
        return set()
    return set(index.choices(names)) | set(_resolved_grant_names(names, index).values())


def known_spell_fields(character, *, index=None):
    from services.spell_component_service import field
    from services.spell_reference_service import character_spell_index
    selected = list(field(character, 'known_spells') or [])
    names = ranger_bonus_names(field(character, 'char_class'), field(character, 'subclass'), field(character, 'level', 0))
    if not names:
        return {'known_spells': selected}
    try:
        index = index if index is not None else character_spell_index(character)
    except ValueError:
        return {'known_spells': selected}
    bonus = list(_resolved_grant_names(names, index).values())
    if not bonus:
        return {'known_spells': selected}
    grant_names = set(index.choices(names)) | set(bonus)
    selected = [name for name in selected if index.canonical(name) not in grant_names]
    return {'known_spells': [*selected, *bonus], 'bonus_known_spells': bonus}


def ranger_bonus_has_spell(character, spell_name, *, index=None):
    from services.spell_component_service import field
    from services.spell_reference_service import character_spell_index
    names = ranger_bonus_names(field(character, 'char_class'), field(character, 'subclass'), field(character, 'level', 0))
    if not names:
        return False
    index = index if index is not None else character_spell_index(character)
    resolved = _resolved_grant_names(names, index)
    return spell_name in resolved or index.canonical(spell_name) in resolved.values()


def cleric_domain_spells(character, *, index=None):
    from services.spell_component_service import field
    names = cleric_domain_names(field(character, 'char_class'), field(character, 'subclass'), field(character, 'level', 0))
    if not names:
        return []
    from services.spell_reference_service import character_spell_index
    index = index if index is not None else character_spell_index(character)
    return list(_resolved_grant_names(names, index).values())


def cleric_domain_has_spell(character, spell_name, *, index=None):
    from services.spell_reference_service import character_spell_index
    from services.spell_component_service import field
    from services.dnd_rules import _normalize_class
    if _normalize_class(field(character, 'char_class') or '') != 'Cleric':
        return False
    index = index if index is not None else character_spell_index(character)
    names = cleric_domain_names(field(character, 'char_class'), field(character, 'subclass'), field(character, 'level', 0))
    resolved = _resolved_grant_names(names, index) if names else {}
    return spell_name in resolved or index.canonical(spell_name) in resolved.values()


def prepared_spell_fields(character):
    """Project effective preparation while retaining the stored daily selection."""
    from services.spell_component_service import field
    from services.spell_reference_service import character_spell_index
    selected = list(field(character, 'prepared_spells') or [])
    names = cleric_domain_names(field(character, 'char_class'), field(character, 'subclass'), field(character, 'level', 0))
    if not names:
        return {'prepared_spells': selected}
    try:
        index = character_spell_index(character)
    except ValueError:
        return {'prepared_spells': selected}
    domain = list(_resolved_grant_names(names, index).values())
    if not domain:
        return {'prepared_spells': selected}
    domain_choices = set(index.choices(names)) | set(domain)
    selected = [name for name in selected if index.canonical(name) not in domain_choices]
    return {'prepared_spells': [*selected, *domain], 'always_prepared_spells': domain}


def spell_registry_by_name_or_alias(spell_service) -> dict[str, dict]:
    registry: dict[str, dict] = {}
    for spell in spell_service.get_all():
        name = spell.get("name")
        if name:
            registry[str(name)] = spell
        name_en = spell.get("name_en")
        if name_en:
            registry[str(name_en)] = spell
    return registry


def resolve_spell_by_name_or_alias(spell_service, spell_name: str) -> dict | None:
    return spell_registry_by_name_or_alias(spell_service).get(spell_name)


def resolved_spell_details_for_names(spell_service, spell_names: list[str]) -> list[dict]:
    if not spell_names:
        return []
    details = []
    seen = set()
    registry = spell_registry_by_name_or_alias(spell_service)
    for spell_name in spell_names:
        spell = registry.get(spell_name)
        if not spell:
            continue
        canonical_name = spell.get("name")
        if not canonical_name or canonical_name in seen:
            continue
        seen.add(canonical_name)
        details.append(
            {
                "name": canonical_name,
                "name_en": spell.get("name_en"),
                "level": spell.get("level", 0),
            }
        )
    return details


def resolved_subclass_bonus_spell_details(
    spell_service,
    subclass: str | None,
    *,
    level: int | None = None,
) -> list[dict]:
    return resolved_spell_details_for_names(
        spell_service,
        raw_subclass_bonus_spell_names(subclass, level=level),
    )


def all_subclass_bonus_spell_details(spell_service) -> dict:
    details = {}
    registry = spell_registry_by_name_or_alias(spell_service)
    for subclass, tiers in SUBCLASS_BONUS_SPELLS.items():
        details[subclass] = {}
        for level, spells in sorted(tiers.items()):
            available = resolved_spell_details_for_names(spell_service, spells)
            if subclass in CLERIC_DOMAIN_SPELLS or subclass in RANGER_BONUS_KNOWN_SPELLS:
                domain = subclass in CLERIC_DOMAIN_SPELLS
                by_name = {entry['name_en']: entry for entry in available
                    if registry[entry['name_en']].get('rules_version', '5e_2014') == '5e_2014'}
                spell_level = (level + 1) // 2 if domain else (level + 3) // 4
                kind = 'always_prepared' if domain else 'bonus_known'
                available = [{**by_name.get(name, {'name': name, 'name_en': name, 'level': spell_level}),
                    kind: True, 'catalogued': name in by_name} for name in spells]
            details[subclass][str(level)] = available

    for alias, key in SUBCLASS_BONUS_SPELL_ALIASES.items():
        if key in details:
            details[alias] = details[key]
    return details


def available_spells_with_subclass_bonus(
    spell_service,
    char_class: str,
    subclass: str | None,
    *,
    level: int | None = None,
) -> list[dict]:
    from services.third_caster_service import spell_list_class
    spells = list(spell_service.get_for_class(spell_list_class(char_class, subclass, level or 1)))
    from services.dnd_rules import _normalize_class
    if _normalize_class(char_class) == "Artificer":
        return spells
    key = subclass_bonus_spell_key(subclass)
    if key in RANGER_BONUS_KNOWN_SPELLS:
        return spells
    domain = key in CLERIC_DOMAIN_SPELLS
    if domain and _normalize_class(char_class) != 'Cleric':
        return spells
    seen = {spell.get("name") for spell in spells if spell.get("name")}
    names = raw_subclass_bonus_spell_names(subclass, level=level)
    if not names:
        return spells
    registry = spell_registry_by_name_or_alias(spell_service)
    for name in names:
        spell = registry.get(name)
        if not spell or not spell.get('name') or spell['name'] in seen:
            continue
        if domain and spell.get('rules_version', '5e_2014') != '5e_2014':
            continue
        spells.append(spell)
        seen.add(spell['name'])
    return spells
