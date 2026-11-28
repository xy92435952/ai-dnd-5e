from types import SimpleNamespace

from services.combat_skill_bar_service import build_skill_bar


def _character(
    char_class,
    level=1,
    slots=None,
    resources=None,
    equipment=None,
    class_resources=None,
    conditions=None,
    known_spells=None,
):
    return SimpleNamespace(
        char_class=char_class,
        level=level,
        spell_slots=slots or {},
        derived={"class_resources": resources or {}},
        equipment=equipment or {},
        class_resources=class_resources or {},
        conditions=conditions or [],
        known_spells=known_spells or [],
    )


def test_build_skill_bar_returns_ten_slots_with_attack_first():
    bar = build_skill_bar(_character("Fighter", level=1))

    assert len(bar) == 11
    assert bar[-1]['k']=='rescue_drag'
    bar=bar[:10]
    assert bar[0]["k"] == "atk"
    assert bar[-1]["key"] == "0"
    assert bar[-1]["k"] == "pot_heal"
    assert bar[-1]["kind"] == "item"
    assert bar[-1]["cost"] == "动作"
    assert any(slot["k"] == "grapple" and slot["available"] is True for slot in bar)


def test_spellbook_is_available_without_low_level_slots_or_a_target():
    wizard = _character('Wizard', level=9, slots={'1st': 0, '5th': 2}, known_spells=['驱逐术'])
    book = next(item for item in build_skill_bar(wizard) if item['k'] == 'spell')
    assert book['available'] and not book['requires_target']
    assert book['key'] == '' and book['cost'] == '选择法术'


def test_armor_blocks_spell_shortcuts_but_not_spellbook_attacks_or_divine_smite():
    wizard = _character('Wizard', level=5, slots={'1st': 2}, known_spells=['Shield'],
        equipment={'armor': [{'name': 'Plate'}]})
    bar = {item['k']: item for item in build_skill_bar(wizard)}
    for key in ('firebolt', 'shield'):
        assert not bar[key]['available'] and '没有重甲熟练' in bar[key]['reason']
    assert bar['spell']['available'] and bar['atk']['available']
    paladin = _character('Paladin', slots={'1st': 1}, equipment={'armor': [{'name': 'Unverified custom armor'}]})
    bar = {item['k']: item for item in build_skill_bar(paladin)}
    assert bar['smite']['available'] and not bar['bless']['available']


def test_spellbook_covers_feat_cantrips_and_exhausted_prepared_casters():
    fighter = _character('Fighter')
    fighter.cantrips = ['火焰箭']
    cleric = _character('Cleric', slots={'1st': 0})
    cleric.prepared_spells = ['祝福']
    for actor in (fighter, cleric):
        assert next(item for item in build_skill_bar(actor) if item['k'] == 'spell')['available']


def test_spellbook_keeps_the_wild_shape_casting_restriction():
    druid = _character('Druid', level=2, known_spells=['纠缠术'], class_resources={'wild_shape_active': 'Wolf'})
    book = next(item for item in build_skill_bar(druid) if item['k'] == 'spell')
    assert book['available'] is False
    assert book['reason'] == '野性变身中请先恢复原形'


def test_spellbook_exposes_separate_racial_grant_without_class_spells():
    from services.racial_cantrip_service import learn
    fighter = _character('Fighter', class_resources={'racial_cantrip': learn('Elf', 'Fire Bolt')})
    fighter.race = 'Elf'
    assert next(item for item in build_skill_bar(fighter) if item['k'] == 'spell')['available']
    fighter.race = 'Human'
    assert not any(item['k'] == 'spell' for item in build_skill_bar(fighter))
    fighter.race = 'Elf'
    fighter.class_resources = {}
    assert not any(item['k'] == 'spell' for item in build_skill_bar(fighter))


def test_spellbook_exposes_magic_initiate_without_copying_class_cantrips():
    fighter = _character('Fighter')
    fighter.feats = [{'name': 'Magic Initiate', 'spellcasting_class': 'Cleric',
                     'cantrips': ['Guidance', 'Light'], 'spell': 'Bless'}]
    assert next(item for item in build_skill_bar(fighter) if item['k'] == 'spell')['available']


def test_action_surge_explains_unlock_level_separately_from_used_resource():
    locked = next(slot for slot in build_skill_bar(_character("Fighter", level=1, resources={"action_surge_remaining": 1})) if slot["k"] == "action_surge")
    spent = next(slot for slot in build_skill_bar(_character("Fighter", level=2, class_resources={"action_surge_used": True})) if slot["k"] == "action_surge")
    assert locked["available"] is False
    assert locked["reason"] == "战士 2 级解锁"
    assert spent["available"] is False
    assert "短休或长休" in spent["reason"]


def test_paladin_smite_reflects_first_level_slot_availability():
    bar = build_skill_bar(_character("Paladin", level=3, slots={"1st": 0}))

    smite = bar[1]
    assert smite["k"] == "smite"
    assert smite["available"] is False
    assert smite["reason"] == "需要 1 环法术位"


def test_rogue_skill_bar_keeps_sneak_attack_hint_scaling():
    bar = build_skill_bar(_character("Rogue", level=5))

    assert bar[1]["k"] == "sneak"
    assert "+3d6" in bar[1]["dmg_hint"]


def test_rogue_skill_bar_exposes_cunning_action_options_at_level_two():
    bar = build_skill_bar(_character("Rogue", level=2))
    slots = {slot["k"]: slot for slot in bar}

    assert slots["cunning_action_hide"]["key"] == "6"
    assert slots["cunning_action_hide"]["cost"] == "附赠"
    assert slots["cunning_action_dash"]["key"] == "7"
    assert slots["cunning_action_dash"]["cost"] == "附赠"
    assert slots["cunning_action_disengage"]["key"] == "8"
    assert slots["cunning_action_disengage"]["cost"] == "附赠"
    assert "dash" not in slots
    assert "disg" not in slots


def test_first_level_rogue_uses_normal_dash_and_disengage():
    bar = build_skill_bar(_character("Rogue", level=1))
    slots = {slot["k"]: slot for slot in bar}

    assert slots["dash"]["key"] == "7"
    assert slots["dash"]["cost"] == "动作"
    assert slots["disg"]["key"] == "8"
    assert slots["disg"]["cost"] == "动作"
    assert "cunning_action_dash" not in slots
    assert "cunning_action_disengage" not in slots


def test_action_cost_skills_are_not_labeled_as_bonus_actions():
    bar = build_skill_bar(_character("Paladin", level=3))
    slots = {slot["k"]: slot for slot in bar}

    assert slots["lay"]["cost"] == "动作"
    assert slots["lay"]["kind"] == "action"
    assert slots["divine_sense"]["cost"] == "动作"
    assert slots["divine_sense"]["kind"] == "action"
    assert slots["pot_heal"]["kind"] == "item"


def test_grappled_actor_skill_bar_exposes_grapple_escape_shortcut():
    bar = build_skill_bar(_character("Bard", level=5, conditions=["grappled"]))
    slots = {slot["k"]: slot for slot in bar}

    assert slots["grapple_escape"]["key"] == "0"
    assert slots["grapple_escape"]["kind"] == "action"
    assert slots["grapple_escape"]["available"] is True
    assert slots["grapple_escape"]["requires_target"] is False
    assert slots["grapple_escape"]["target_type"] == "none"
    assert "pot_heal" not in slots


def test_skill_bar_prefers_live_class_resources_over_derived_snapshot():
    bar = build_skill_bar(_character(
        "Fighter",
        level=2,
        resources={"second_wind_remaining": 1, "action_surge_remaining": 1},
        class_resources={"second_wind_used": True, "action_surge_used": True},
    ))
    slots = {slot["k"]: slot for slot in bar}

    assert slots["action_surge"]["available"] is False
    assert slots["second_wind"]["available"] is False


def test_bard_skill_bar_exposes_bardic_inspiration_with_target_requirement():
    bar = build_skill_bar(_character("Bard", resources={"bardic_inspiration_remaining": 2}))
    slots = {slot["k"]: slot for slot in bar}

    assert slots["off_attack"]["key"] == "2"
    assert slots["bardic_inspiration"]["key"] == "6"
    assert slots["bardic_inspiration"]["kind"] == "bonus"
    assert slots["bardic_inspiration"]["available"] is True
    assert slots["bardic_inspiration"]["requires_target"] is True
    assert slots["bardic_inspiration"]["target_type"] == "ally"


def test_monk_skill_bar_exposes_ki_defense_and_step_of_the_wind():
    bar = build_skill_bar(_character("Monk", level=2, resources={"ki_remaining": 1}))
    slots = {slot["k"]: slot for slot in bar}

    assert slots["ki_flurry"]["key"] == "2"
    assert slots["ki_patient_defense"]["key"] == "4"
    assert slots["ki_step_of_the_wind_dash"]["key"] == "7"
    assert slots["ki_step_of_the_wind_disengage"]["key"] == "8"
    assert all(slots[key]["available"] is True for key in (
        "ki_flurry",
        "ki_patient_defense",
        "ki_step_of_the_wind_dash",
        "ki_step_of_the_wind_disengage",
    ))


def test_paladin_skill_bar_exposes_lay_on_hands_cure_when_conditioned():
    poisoned = build_skill_bar(_character(
        "Paladin",
        level=3,
        class_resources={"lay_on_hands_remaining": 10},
        conditions=["poisoned"],
    ))
    diseased = build_skill_bar(_character(
        "Paladin",
        level=3,
        class_resources={"lay_on_hands_remaining": 10},
        conditions=["disease"],
    ))

    assert {slot["key"]: slot["k"] for slot in poisoned}["6"] == "lay_on_hands_cure_poison"
    assert {slot["key"]: slot["k"] for slot in diseased}["6"] == "lay_on_hands_cure_disease"


def test_wizard_shield_is_shown_as_reaction_prompt_not_active_cast():
    bar = build_skill_bar(_character("Wizard", level=3, slots={"1st": 1}, known_spells=["Shield"]))
    slots = {slot["k"]: slot for slot in bar}

    assert slots["shield"]["cost"] == "反应·1环及以上法术位"
    assert slots["shield"]["available"] is False
    assert slots["shield"]["reason"] == "反应法术会在被攻击时自动提示，可选择消耗的环级"


def test_wizard_shield_still_reports_missing_slots_first():
    bar = build_skill_bar(_character("Wizard", level=3, slots={"1st": 0}))
    slots = {slot["k"]: slot for slot in bar}

    assert slots["shield"]["available"] is False
    assert slots["shield"]["reason"] == "需要已学习护盾术及可用的1环以上法术位"


def test_offhand_skill_requires_two_equipped_light_melee_weapons():
    equipment = {
        "weapons": [
            {"name": "Longsword", "equipped": True},
            {"name": "Dagger", "equipped": True},
        ],
        "shield": {"name": "Shield", "equipped": False},
    }
    bar = build_skill_bar(_character("Bard", equipment=equipment))
    slots = {slot["k"]: slot for slot in bar}

    assert slots["off_attack"]["available"] is False
    assert "two equipped light melee weapons" in slots["off_attack"]["reason"]


def test_offhand_skill_available_for_two_equipped_light_melee_weapons():
    equipment = {
        "weapons": [
            {"name": "Shortsword", "equipped": True},
            {"name": "Dagger", "equipped": True},
        ],
        "shield": {"name": "Shield", "equipped": False},
    }
    bar = build_skill_bar(_character("Bard", equipment=equipment))
    slots = {slot["k"]: slot for slot in bar}

    assert slots["off_attack"]["available"] is True
    assert slots["off_attack"]["reason"] is None


def test_shield_hint_accepts_higher_slots_after_first_level_is_empty():
    actor = _character('Wizard', level=7, slots={'1st': 0, '4th': 1}, known_spells=['Shield'])
    shield = next(slot for slot in build_skill_bar(actor) if slot['k'] == 'shield')
    assert '可选择消耗的环级' in shield['reason']
    assert not shield['available']  # Casting still starts from a bound reaction prompt.


def test_universal_help_stays_available_when_a_class_uses_slot_six():
    for char_class in ('Bard', 'Druid', 'Paladin', 'Rogue', 'Wizard'):
        bar = build_skill_bar(_character(char_class, level=3))
        help_actions = [item for item in bar if item['k'] == 'help']
        assert len(help_actions) == 1, char_class
        assert help_actions[0]['available'] and help_actions[0]['cost'] == '动作'
        assert help_actions[0]['key'] == ''
        assert next(item for item in bar if item['key'] == '6')['k'] != 'help'
