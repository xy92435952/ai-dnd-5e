from dataclasses import dataclass

from services.dnd_rules import (
    SPELLCASTER_CLASSES,
    STARTING_SPELLS_COUNT,
    _normalize_class,
    get_cantrips_count,
)
from services.subclass_spell_service import available_spells_with_subclass_bonus, cleric_domain_choices, ranger_bonus_choices
from services.third_caster_service import is_third_caster, third_caster_cantrips, third_caster_known, spell_list_class
from services.third_caster_learning_service import assign_unrestricted_spells, require_mage_hand


SLOT_LEVELS = {
    "1st": 1,
    "2nd": 2,
    "3rd": 3,
    "4th": 4,
    "5th": 5,
    "6th": 6,
    "7th": 7,
    "8th": 8,
    "9th": 9,
}


@dataclass
class CharacterStartingSpellError(Exception):
    status_code: int
    detail: str

    def __str__(self) -> str:
        return self.detail


def starting_spell_counts(cls_key, subclass, level):
    third_caster = is_third_caster(cls_key, subclass, level)
    expected_cantrips = third_caster_cantrips(cls_key, level) if third_caster else get_cantrips_count(cls_key, level)
    expected_spells = third_caster_known(level) if third_caster else STARTING_SPELLS_COUNT.get(cls_key, 0)
    if cls_key in ('Warlock', 'Ranger'):
        from services.character_leveling_service import SPELLS_KNOWN, _progression_count
        expected_spells = _progression_count(SPELLS_KNOWN[cls_key], level)
    if cls_key == 'Bard':
        from services.magical_secrets_learning_service import ordinary_capacity
        expected_spells = ordinary_capacity(level)['known_spells']
    return expected_cantrips, expected_spells


def validate_starting_spell_choices(
    *,
    spell_service,
    char_class: str,
    subclass: str | None,
    level: int,
    derived: dict | None,
    cantrips: list[str] | None,
    known_spells: list[str] | None,
    unrestricted_spells: list[str] | None = None,
    spell_sources=None,
) -> dict:
    cls_key = _normalize_class(char_class)
    from services.spell_source_policy_service import learning_source_error
    from services.bard_spell_learning_service import bard_spell_details
    class_details = (bard_spell_details(spell_service) if cls_key == 'Bard'
                     else spell_service.get_for_class(spell_list_class(cls_key, subclass, level)))
    catalog = {spell['name']: spell for spell in class_details}
    from services.spell_reference_service import SpellReferenceIndex
    references = SpellReferenceIndex(catalog)
    requested_cantrips = references.choices(_clean_choices(cantrips))
    requested_spells = references.choices(_clean_choices(known_spells))
    unrestricted_spells = references.choices(unrestricted_spells)
    source_error = learning_source_error([*requested_cantrips, *requested_spells], spell_sources, catalog=catalog)
    if source_error:
        raise CharacterStartingSpellError(400, source_error)

    third_caster = is_third_caster(cls_key, subclass, level)
    if unrestricted_spells and not third_caster:
        raise CharacterStartingSpellError(400, '当前职业没有第三施法者的不限学派名额。')
    if cls_key not in SPELLCASTER_CLASSES and cls_key not in {'Artificer', 'Ranger'} and not third_caster:
        if requested_cantrips or requested_spells:
            raise CharacterStartingSpellError(400, f"{cls_key} does not choose starting spells.")
        return {"cantrips": [], "known_spells": []}

    _reject_duplicate_choices(requested_cantrips, "cantrips")
    _reject_duplicate_choices(requested_spells, "known_spells")
    domain = cleric_domain_choices(cls_key, subclass, level, SpellReferenceIndex()) if cls_key == 'Cleric' else set()
    if any(spell in domain for spell in requested_spells):
        raise CharacterStartingSpellError(400, '领域法术已经常备，请将起始名额用于其他法术。')

    if cls_key == 'Ranger' and set(requested_spells) & ranger_bonus_choices(cls_key, subclass, level, SpellReferenceIndex()):
        raise CharacterStartingSpellError(400, '该法术由游侠子职业额外授予，请选择其他职业法术。')

    expected_cantrips, expected_spells = starting_spell_counts(cls_key, subclass, level)
    if len(requested_cantrips) != expected_cantrips:
        raise CharacterStartingSpellError(
            400,
            f"{cls_key} requires {expected_cantrips} starting cantrips; selected {len(requested_cantrips)}.",
        )
    if cls_key != 'Artificer' and len(requested_spells) != expected_spells:
        raise CharacterStartingSpellError(
            400,
            f"{cls_key} requires {expected_spells} starting spells; selected {len(requested_spells)}.",
        )

    available_cantrips = {
        spell.get("name")
        for spell in (class_details if cls_key == 'Bard' else spell_service.get_cantrips_for_class(spell_list_class(cls_key, subclass, level)))
        if spell.get("name") and (cls_key != 'Bard' or spell.get('level') == 0)
    }
    for cantrip in requested_cantrips:
        if cantrip not in available_cantrips:
            raise CharacterStartingSpellError(400, f"Cantrip '{cantrip}' is not a {cls_key} cantrip.")

    if cls_key == 'Artificer':
        from services.artificer_spell_list_service import preparable_artificer_spells
        from services.character_spell_service import CharacterSpellError, build_prepared_spells_update

        try:
            preparation = build_prepared_spells_update(
                known_spells=[], requested_spells=requested_spells, level=level, derived=derived,
                char_class=cls_key, available_class_spells=preparable_artificer_spells(spell_service, level, spell_sources),
            )
        except CharacterSpellError as exc:
            raise CharacterStartingSpellError(exc.status_code, exc.detail) from exc
        return {'cantrips': requested_cantrips, 'known_spells': [], 'prepared_spells': preparation['prepared_spells']}

    max_spell_level = _max_leveled_spell_rank((derived or {}).get("spell_slots_max", {}))
    available_spell_levels = {
        spell.get("name"): int(spell.get("level", 0) or 0)
        for spell in (class_details if cls_key == 'Bard' else available_spells_with_subclass_bonus(
            spell_service,
            cls_key,
            subclass,
            level=level,
        ))
        if spell.get("name")
    }
    for spell_name in requested_spells:
        spell_level = available_spell_levels.get(spell_name)
        if spell_level is None or spell_level <= 0:
            raise CharacterStartingSpellError(400, f"Spell '{spell_name}' is not a {cls_key} leveled spell.")
        if max_spell_level <= 0 or spell_level > max_spell_level:
            raise CharacterStartingSpellError(
                400,
                f"Spell '{spell_name}' requires level {spell_level}; max allowed is {max_spell_level}.",
            )

    result = {
        "cantrips": requested_cantrips,
        "known_spells": requested_spells,
    }
    if third_caster:
        try:
            details = spell_service.get_for_class('Wizard')
            result['unrestricted_spells'] = assign_unrestricted_spells(cls_key, level, requested_spells, details, requested=unrestricted_spells)
            require_mage_hand(cls_key, requested_cantrips, details)
        except ValueError as exc:
            raise CharacterStartingSpellError(400, str(exc)) from exc
    return result


def _clean_choices(choices: list[str] | None) -> list[str]:
    return [str(choice).strip() for choice in choices or [] if str(choice).strip()]


def _reject_duplicate_choices(choices: list[str], label: str) -> None:
    if len(set(choices)) != len(choices):
        raise CharacterStartingSpellError(400, f"Duplicate choices are not allowed in {label}.")


def _max_leveled_spell_rank(spell_slots_max: dict | None) -> int:
    max_rank = 0
    for slot_key, count in (spell_slots_max or {}).items():
        try:
            slot_count = int(count or 0)
        except (TypeError, ValueError):
            slot_count = 0
        if slot_count <= 0:
            continue
        max_rank = max(max_rank, SLOT_LEVELS.get(slot_key, _parse_slot_level(slot_key)))
    return max_rank


def _parse_slot_level(slot_key: str) -> int:
    try:
        return int(str(slot_key).strip().lower().replace("level", ""))
    except (TypeError, ValueError):
        return 0
