from types import SimpleNamespace

from services.character_serializer import serialize_character


def _minimal_character(**overrides):
    data = {
        "id": "char-min",
        "is_player": True,
        "name": "Minimal",
        "race": "Human",
        "char_class": "Fighter",
        "subclass": None,
        "level": 1,
        "background": None,
        "alignment": None,
        "ability_scores": {},
        "derived": {"hp_max": 12, "ac": 16},
        "hp_current": 12,
        "spell_slots": None,
        "known_spells": None,
        "prepared_spells": None,
        "cantrips": None,
        "concentration": None,
        "proficient_skills": None,
        "proficient_saves": None,
        "equipment": None,
        "fighting_style": None,
        "languages": None,
        "tool_proficiencies": None,
        "feats": None,
        "conditions": [],
        "death_saves": None,
        "personality": None,
        "speech_style": None,
        "combat_preference": None,
        "backstory": None,
        "catchphrase": None,
        "multiclass_info": None,
        "condition_durations": {},
        "class_resources": {},
    }
    data.update(overrides)
    return SimpleNamespace(**data)


def test_serialize_character_includes_class_resources():
    char = _minimal_character(class_resources={"second_wind_used": True})

    data = serialize_character(char)

    assert data["class_resources"] == {"second_wind_used": True}


def test_serialize_character_falls_back_to_safe_collections_and_derived_values():
    char = SimpleNamespace(
        id="char-1",
        is_player=True,
        name="测试角色",
        race="Human",
        char_class="Fighter",
        subclass=None,
        level=1,
        background="Soldier",
        alignment="中立善良",
        ability_scores={"str": 16},
        derived={"hp_max": 12, "ac": 16, "subclass_effects": {"crit_threshold": 19}},
        hp_current=7,
        spell_slots=None,
        known_spells=None,
        prepared_spells=None,
        cantrips=None,
        concentration=None,
        proficient_skills=None,
        proficient_saves=None,
        equipment=None,
        fighting_style="Defense",
        languages=None,
        tool_proficiencies=None,
        feats=None,
        conditions=None,
        death_saves=None,
        personality="沉默",
        speech_style="短句",
        combat_preference="防守",
        backstory="边境老兵",
        catchphrase="继续前进。",
        multiclass_info=None,
        condition_durations=None,
    )

    data = serialize_character(char)

    assert data["hp_max"] == 12
    assert data["ac"] == 16
    assert data["spell_slots"] == {}
    assert data["known_spells"] == []
    assert data["equipment"] == {}
    # A level-one fighter cannot acquire Champion's critical range from a
    # stale cached flag. The original record is not rewritten on a read.
    assert data["subclass_effects"] == {}
    assert data['derived']['crit_threshold'] == 20
    assert char.derived['subclass_effects'] == {'crit_threshold': 19}


def test_serialize_character_uses_effective_hp_max_for_exhaustion():
    char = SimpleNamespace(
        id="char-2",
        is_player=True,
        name="Exhausted",
        race="Human",
        char_class="Fighter",
        subclass=None,
        level=1,
        background=None,
        alignment=None,
        ability_scores={},
        derived={"hp_max": 12, "ac": 16},
        hp_current=6,
        spell_slots=None,
        known_spells=None,
        prepared_spells=None,
        cantrips=None,
        concentration=None,
        proficient_skills=None,
        proficient_saves=None,
        equipment=None,
        fighting_style=None,
        languages=None,
        tool_proficiencies=None,
        feats=None,
        conditions=["exhaustion"],
        death_saves=None,
        personality=None,
        speech_style=None,
        combat_preference=None,
        backstory=None,
        catchphrase=None,
        multiclass_info=None,
        condition_durations={"exhaustion_level": 4},
    )

    data = serialize_character(char)

    assert data["hp_max"] == 6
    assert data["base_hp_max"] == 12
    assert data["derived"]["hp_max"] == 6
    assert data["derived"]["base_hp_max"] == 12
    assert char.derived["hp_max"] == 12


def test_serialize_character_includes_life_state():
    char = SimpleNamespace(
        id="char-3",
        is_player=True,
        name="Dying",
        race="Human",
        char_class="Fighter",
        subclass=None,
        level=1,
        background=None,
        alignment=None,
        ability_scores={},
        derived={"hp_max": 12, "ac": 16},
        hp_current=0,
        spell_slots=None,
        known_spells=None,
        prepared_spells=None,
        cantrips=None,
        concentration=None,
        proficient_skills=None,
        proficient_saves=None,
        equipment=None,
        fighting_style=None,
        languages=None,
        tool_proficiencies=None,
        feats=None,
        conditions=[],
        death_saves={"successes": 0, "failures": 1, "stable": False},
        personality=None,
        speech_style=None,
        combat_preference=None,
        backstory=None,
        catchphrase=None,
        multiclass_info=None,
        condition_durations={},
    )

    data = serialize_character(char)

    assert data["life_state"] == "dying"
