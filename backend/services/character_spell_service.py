from dataclasses import dataclass

from services.dnd_rules import CASTER_TYPE, SPELL_PREPARATION_TYPE, _normalize_class


@dataclass
class CharacterSpellError(Exception):
    status_code: int
    detail: str

    def __str__(self) -> str:
        return self.detail


def build_prepared_spells_update(
    *,
    known_spells: list[str] | None,
    requested_spells: list[str],
    level: int,
    derived: dict | None,
    char_class: str | None = None,
    subclass: str | None = None,
    available_class_spells: list[str] | None = None,
    identity_record: dict | None = None,
) -> dict:
    cls_key = _normalize_class(char_class) if char_class else None
    preparation_type = SPELL_PREPARATION_TYPE.get(cls_key) if cls_key else None
    from services.third_caster_service import is_third_caster
    if is_third_caster(cls_key, subclass, level):
        preparation_type = 'known'
    from services.spell_reference_service import SpellReferenceIndex
    try:
        index = SpellReferenceIndex(record=identity_record)
        index.validate_saved_choices(known_spells)
    except ValueError as exc:
        raise CharacterSpellError(409, str(exc)) from exc
    known = set(index.choices(known_spells))
    requested = index.choices(requested_spells)
    if len(set(requested)) != len(requested):
        raise CharacterSpellError(400, "准备法术列表不能包含重复法术")

    if preparation_type == "known":
        from services.subclass_spell_service import ranger_bonus_choices
        bonus = ranger_bonus_choices(cls_key, subclass, level, index)
        if set(requested) - bonus != known - bonus:
            raise CharacterSpellError(400, "Known-spell casters do not prepare a daily subset")
        return {
            "prepared_spells": list(known_spells or []),
            "max_prepared": len(known - bonus),
            "preparation_type": preparation_type,
        }

    from services.subclass_spell_service import cleric_domain_choices
    domain = cleric_domain_choices(cls_key, subclass, level, index)
    requested = [spell for spell in requested if spell not in domain]
    allowed_spells = known
    if preparation_type == "prepared" and available_class_spells is not None:
        allowed_spells = set(index.choices(available_class_spells))

    for spell in requested:
        if spell not in allowed_spells:
            source = "class spell list" if preparation_type == "prepared" else "known spell list"
            raise CharacterSpellError(400, f"Spell '{spell}' is not in the character's {source}")

    derived_data = derived or {}
    modifiers = derived_data.get("ability_modifiers", {})
    spell_ability = derived_data.get("spell_ability")
    spell_modifier = modifiers.get(spell_ability, 0) if spell_ability else 0
    max_prepared = _max_prepared_spells(
        level=level,
        spell_modifier=spell_modifier,
        cls_key=cls_key,
        preparation_type=preparation_type,
    )

    if len(requested) > max_prepared:
        raise CharacterSpellError(
            400,
            f"Prepared spell limit is {max_prepared} "
            f"(level {level}, modifier {spell_modifier}); selected {len(requested)}.",
        )

    return {
        "prepared_spells": index.preserve_names(known_spells, requested),
        "max_prepared": max_prepared,
        "preparation_type": preparation_type or "spellbook",
    }


def _max_prepared_spells(
    *,
    level: int,
    spell_modifier: int,
    cls_key: str | None,
    preparation_type: str | None,
) -> int:
    caster_type = CASTER_TYPE.get(cls_key) if cls_key else None
    if preparation_type == "prepared" and caster_type == "half":
        return max(1, (level // 2) + spell_modifier)
    return max(1, level + spell_modifier)
