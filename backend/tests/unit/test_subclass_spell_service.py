from services.subclass_spell_service import (
    available_spells_with_subclass_bonus,
    known_spell_fields,
    resolved_subclass_bonus_spell_details,
    subclass_bonus_spell_key,
)


from services.spell_service import spell_service


class FakeSpellService:
    def get_all(self):
        return [
            {"name": "burning-hands-zh", "name_en": "Burning Hands", "level": 1},
            {"name": "command-zh", "name_en": "Command", "level": 1},
            {"name": "scorching-ray-zh", "name_en": "Scorching Ray", "level": 2},
        ]

    def get_for_class(self, cls):
        return [{"name": f"{cls}-spell", "name_en": f"{cls} Spell", "level": 1}]


def test_gloom_stalker_known_spells_gain_catalogued_tiers():
    names = {spell['name_en']: spell['name'] for spell in spell_service.get_all() if spell.get('name_en')}
    ranger = {'char_class': 'Ranger', 'subclass': 'Gloom Stalker', 'known_spells': [names["Hunter's Mark"]]}
    for level, spell_names in ((2, []), (3, ['Disguise Self']), (7, ['Disguise Self']),
                               (9, ['Disguise Self', 'Fear']), (17, ['Disguise Self', 'Fear', 'Greater Invisibility'])):
        projected = known_spell_fields({**ranger, 'level': level})
        grants = [names[name] for name in spell_names]
        assert projected.get('bonus_known_spells', []) == grants
        assert projected['known_spells'] == [*ranger['known_spells'], *grants]


def test_subclass_bonus_spell_key_accepts_player_facing_aliases():
    assert subclass_bonus_spell_key("Fiend") == "The Fiend"
    assert subclass_bonus_spell_key("The Fiend") == "The Fiend"


def test_resolved_subclass_bonus_spell_details_maps_name_en_to_registry_names():
    spells = resolved_subclass_bonus_spell_details(FakeSpellService(), "Fiend", level=1)

    assert spells == [
        {"name": "burning-hands-zh", "name_en": "Burning Hands", "level": 1},
        {"name": "command-zh", "name_en": "Command", "level": 1},
    ]


def test_available_spells_with_subclass_bonus_merges_class_and_bonus_spells():
    spells = available_spells_with_subclass_bonus(
        FakeSpellService(),
        "Warlock",
        "Fiend",
        level=3,
    )

    assert [spell["name"] for spell in spells] == [
        "Warlock-spell",
        "burning-hands-zh",
        "command-zh",
        "scorching-ray-zh",
    ]
