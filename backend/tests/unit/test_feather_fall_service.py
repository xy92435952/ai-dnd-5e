from types import SimpleNamespace

import pytest

from services.feather_fall_service import (
    FeatherFallError,
    apply_feather_fall_damage_prevention,
    build_feather_fall_reaction_option,
    build_feather_fall_reaction_options,
    character_can_cast_feather_fall,
    character_knows_feather_fall,
    is_fall_damage_event,
    resolve_feather_fall_reaction,
)


def _caster(**overrides):
    data = {
        "id": "bard-1",
        "name": "Lyra",
        "char_class": "Bard",
        "hp_current": 20,
        "known_spells": ["Feather Fall"],
        "prepared_spells": [],
        "spell_slots": {"1st": 1, "2nd": 1},
        "equipment": {"gear": ["Small Feather"]},
    }
    data.update(overrides)
    return SimpleNamespace(**data)


def test_detects_fall_damage_metadata_without_matching_generic_bludgeoning():
    assert is_fall_damage_event({
        "name": "Hidden pit",
        "damage_type": "bludgeoning",
        "damage": 12,
    }) is True
    assert is_fall_damage_event({
        "label": "Collapsed ledge",
        "fall_distance_ft": 40,
        "damage": 14,
    }) is True
    assert is_fall_damage_event({
        "label": "Stone hammer trap",
        "damage_type": "bludgeoning",
        "damage": 9,
    }) is False


def test_character_knows_feather_fall_from_english_or_chinese_alias():
    assert character_knows_feather_fall(_caster(known_spells=["feather-fall"])) is True
    assert character_knows_feather_fall(_caster(known_spells=["\u8dcc\u843d\u4e4b\u7fbd"])) is True
    assert character_knows_feather_fall(_caster(known_spells=["Shield"])) is False


def test_build_reaction_option_reports_slot_and_prevented_damage():
    caster = _caster(spell_slots={"1st": 0, "2nd": 2})
    event = {"label": "Falling shaft", "damage_type": "falling", "final_damage": 16}

    option = build_feather_fall_reaction_option(
        caster,
        event,
        targets=[{"id": "hero-1", "name": "Hero"}],
    )

    assert option == {
        "id": "feather_fall",
        "name": "Feather Fall",
        "type": "feather_fall",
        "trigger": "fall_damage",
        "cost": "2nd spell slot + reaction",
        "slot_level": "2nd",
        "slot_level_number": 2,
        "spell_slot_level": 2,
        "slots_remaining": 2,
        "damage_before": 16,
        "damage_after": 0,
        "damage_prevented": 16,
        "max_targets": 5,
        "target_ids": ["hero-1"],
    }


def test_resolve_feather_fall_spends_lowest_slot_and_reaction():
    caster = _caster(spell_slots={"1st": 0, "2nd": 1})
    reaction_state = {}
    event = {"label": "Falling shaft", "damage_type": "fall", "damage": 11}

    result = resolve_feather_fall_reaction(
        caster=caster,
        fall_event=event,
        targets=[{"id": "hero-1", "name": "Hero"}],
        reaction_state=reaction_state,
    )

    assert caster.spell_slots == {"1st": 0, "2nd": 0}
    assert reaction_state["reaction_used"] is True
    assert reaction_state["feather_fall"]["damage_prevented"] == 11
    assert result["slot_level"] == "2nd"
    assert result["damage_before"] == 11
    assert result["damage_after"] == 0
    assert result["damage_prevented"] == 11
    assert result["target_ids"] == ["hero-1"]
    assert result["target_names"] == ["Hero"]


def test_resolve_feather_fall_rejects_missing_spell_slot_or_spent_reaction():
    assert character_can_cast_feather_fall(_caster(spell_slots={"1st": 0})) is False

    with pytest.raises(FeatherFallError, match="Reaction already used"):
        resolve_feather_fall_reaction(
            caster=_caster(),
            fall_event={"label": "Falling shaft", "damage_type": "fall", "damage": 8},
            reaction_state={"reaction_used": True},
        )


def test_resolve_feather_fall_caps_targets_at_five_creatures():
    targets = [{"id": f"hero-{index}"} for index in range(6)]

    with pytest.raises(FeatherFallError, match="at most five"):
        resolve_feather_fall_reaction(
            caster=_caster(),
            fall_event={"label": "Falling shaft", "damage_type": "fall", "damage": 8},
            targets=targets,
        )


@pytest.mark.parametrize(('base_class', 'feat_class', 'prepared', 'may_use_slot'), [
    ('Fighter', 'Wizard', [], False),
    ('Bard', 'Bard', [], True),
    ('Sorcerer', 'Bard', [], False),
    ('Wizard', 'Wizard', ['Shield'], False),
    ('Wizard', 'Wizard', ['Feather Fall'], True),
])
def test_feat_use_stays_separate_from_class_casting(base_class, feat_class, prepared, may_use_slot):
    caster = _caster(char_class=base_class, known_spells=[], prepared_spells=prepared,
        level=5,
        feats=[{'name': 'Magic Initiate', 'spellcasting_class': feat_class, 'spell': 'Feather Fall'}],
        class_resources={'magic_initiate_spell_uses_remaining': 1})
    event = {'is_fall': True, 'damage': 10}
    options = build_feather_fall_reaction_options(caster, event)
    expected_slots = [(None, 1), (None, 2)] if may_use_slot else []
    assert [(option.get('feather_fall_source'), option.get('spell_slot_level')) for option in options] == (
        [*expected_slots, ('magic_initiate', None)])
    effect = resolve_feather_fall_reaction(caster=caster, fall_event=event,
        feather_fall_source='magic_initiate')
    assert effect['slot_level_number'] == 1
    assert effect['slot_level'] is None and effect['damage_prevented'] == 10
    assert effect['uses_remaining'] == 0 and caster.spell_slots == {'1st': 1, '2nd': 1}
    remaining_options = build_feather_fall_reaction_options(caster, event)
    assert [(option.get('feather_fall_source'), option.get('spell_slot_level'))
            for option in remaining_options] == expected_slots


def test_feat_spell_uses_the_chosen_class_for_its_focus():
    caster = _caster(char_class='Wizard', prepared_spells=['Feather Fall'],
        equipment={'gear': [{'name': 'Arcane Focus', 'held': True}]},
        feats=[{'name': 'Magic Initiate', 'spellcasting_class': 'Bard', 'spell': 'Feather Fall'}],
        class_resources={'magic_initiate_spell_uses_remaining': 1})
    event = {'is_fall': True}
    assert build_feather_fall_reaction_option(caster, event)
    assert not build_feather_fall_reaction_option(caster, event, feather_fall_source='magic_initiate')
    assert caster.class_resources['magic_initiate_spell_uses_remaining'] == 1


def test_apply_feather_fall_damage_prevention_keeps_original_event_metadata():
    event = {"label": "Falling shaft", "damage_type": "fall", "damage": 11}
    prevented = {
        "type": "feather_fall",
        "damage_prevented": 11,
        "slot_level": "1st",
    }

    result = apply_feather_fall_damage_prevention(event, prevented)

    assert result["label"] == "Falling shaft"
    assert result["damage_type"] == "fall"
    assert result["damage"] == 0
    assert result["final_damage"] == 0
    assert result["feather_fall"] == prevented
