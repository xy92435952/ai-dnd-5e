from copy import deepcopy
from types import SimpleNamespace

import pytest
from fastapi import HTTPException
from pydantic import ValidationError

from models import Session
from schemas.gameplay import GameplayState, HouseRules, RulesProfile, WorldFact, FactVisibility
from services.gameplay_domain import (
    apply_ability_check_profile, controller_for, initialize_gameplay,
    public_gameplay_state, read_gameplay_state, write_gameplay_state,
)
from services.campaign_visibility_service import public_game_state
from services.context_builder_memory import build_campaign_memory


def test_legacy_save_projection_does_not_rewrite_old_keys():
    session = Session(game_state={"flags":{"gate_open":False},"companion_ids":["ally"]})
    original = deepcopy(session.game_state)
    assert read_gameplay_state(session).rules.ruleset_id == "dnd5e-2014"
    assert public_gameplay_state(session)["world"]["clock"]["elapsed_minutes"] == 0
    assert public_gameplay_state(session)["world"]["clock"]["subminute_rounds"] == 0
    assert session.game_state == original
    initialize_gameplay(session)
    assert session.game_state["flags"] == original["flags"]
    assert session.game_state["companion_ids"] == ["ally"]


@pytest.mark.parametrize("raw", [
    {"schema_version":2}, {"rules":{"ruleset_id":"dnd5e-2024"}},
    {"rules":{"house_rules":{"unlimited_rest":True}}},
    {"world":{"clock":{"elapsed_minutes":-1}}},
    {"world":{"clock":{"subminute_rounds":-1}}},
    {"world":{"clock":{"subminute_rounds":10}}},
])
def test_unknown_or_invalid_saved_rules_are_rejected_without_rewriting(raw):
    session = Session(game_state={"gameplay":raw})
    original = deepcopy(session.game_state)
    with pytest.raises(HTTPException) as error:
        initialize_gameplay(session)
    assert error.value.status_code == 409
    assert session.game_state == original


def test_existing_rules_cannot_be_implicitly_replaced():
    session = Session(game_state={})
    initialize_gameplay(session)
    with pytest.raises(HTTPException):
        initialize_gameplay(session, rules=RulesProfile(house_rules=HouseRules(ability_check_critical_outcomes=True)))


def test_secret_and_private_world_facts_stay_out_of_other_player_snapshots():
    session = Session(game_state={})
    state = GameplayState()
    for scope, viewers in [("party",[]),("dm",[]),("characters",["scout"])]:
        state.world.facts[scope] = WorldFact(id=scope,subject_id="gate",text=scope,visibility=FactVisibility(scope=scope,character_ids=viewers))
    write_gameplay_state(session,state)
    party = public_game_state(session.game_state,{},viewer_character_id="fighter")
    scout = public_game_state(session.game_state,{},viewer_character_id="scout")
    assert set(party["gameplay"]["world"]["facts"]) == {"party"}
    assert set(scout["gameplay"]["world"]["facts"]) == {"party","characters"}
    assert set(read_gameplay_state(session).world.facts) == {"party","characters","dm"}


@pytest.mark.parametrize("multiplayer",[False,True])
def test_human_and_ai_characters_share_controller_contract(multiplayer):
    session = Session(game_state={},user_id="owner",is_multiplayer=multiplayer)
    human = SimpleNamespace(id="hero",user_id="owner",is_player=True)
    ai = SimpleNamespace(id="ally",user_id=None,is_player=False)
    initialize_gameplay(session,[human,ai])
    assert controller_for(session,human).kind == "human"
    assert controller_for(session,human).user_id == "owner"
    assert controller_for(session,ai).kind == "ai"
    assert controller_for(session,ai).policy == "assist"


def test_2014_and_explicit_house_rule_check_results_remain_distinct():
    result = {"d20":20,"total":20,"dc":25,"success":False}
    assert apply_ability_check_profile(result,RulesProfile())["success"] is False
    house = RulesProfile(house_rules=HouseRules(ability_check_critical_outcomes=True))
    assert apply_ability_check_profile(result,house)["success"] is True
    assert apply_ability_check_profile({**result,"auto_fail":True},house)["success"] is False
    assert result["success"] is False
    with pytest.raises(ValidationError):
        RulesProfile(house_rules={"unlimited_spell_slots":True})


def test_memory_keeps_recent_decisions_promises_next_steps_and_false_flags():
    session = SimpleNamespace(current_scene="岗哨",campaign_state={
        "key_decisions":[f"old-{i}" for i in range(6)]+["最新决定"],
        "quest_log":[{"quest":"救人","status":"active","next_step":"前往井下"}],
        "npc_registry":{"守卫":{"relationship":"友好","key_facts":["弟弟被俘"],"promises":["午夜开门"]}},
        "world_flags":{"alarm_active":False},
    })
    text = build_campaign_memory(session,player_action="我找守卫兑现承诺")
    for expected in ["最新决定","前往井下","弟弟被俘","午夜开门","alarm_active=False"]:
        assert expected in text
    assert "old-0" not in text


def test_action_relevant_npc_survives_large_registry_truncation():
    registry = {"老守卫":{"relationship":"友好","promises":["开门"]}}
    registry.update({f"后来的人{i}":{} for i in range(12)})
    session = SimpleNamespace(current_scene="桥",campaign_state={"npc_registry":registry})
    assert "老守卫" in build_campaign_memory(session,player_action="去见老守卫")
