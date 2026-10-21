import pytest


class FakePlayer:
    id = "player-1"
    name = "战士"
    char_class = "Fighter"
    level = 5
    hp_current = 42
    conditions = []
    death_saves = {}
    derived = {"ability_modifiers": {"str": 4}, "proficiency_bonus": 3}
    proficient_skills = ["运动"]


class FakeBardPlayer(FakePlayer):
    char_class = "Bard"
    subclass = "Lore"
    level = 5
    class_resources = {"bardic_inspiration_remaining": 2}
    derived = {
        "ability_modifiers": {"str": 4},
        "proficiency_bonus": 3,
        "subclass_effects": {
            "lore_bard": True,
            "cutting_words": True,
            "inspiration_die": "d8",
        },
    }


class FakeDb:
    def __init__(self, player=None):
        self.player = player or FakePlayer()

    async def get(self, _model, entity_id):
        if entity_id == "player-1":
            return self.player
        return None


class FakeSession:
    combat_active = True
    player_character_id = "player-1"

    def __init__(self):
        self.game_state = {
            "enemies": [{
                "id": "goblin-1",
                "name": "哥布林",
                "conditions": [],
                "derived": {"ability_modifiers": {"str": 0, "dex": 2}, "proficiency_bonus": 2},
            }]
        }


class FakeCombat:
    def __init__(self):
        self.turn_order = [{"character_id": "player-1"}]
        self.current_turn_index = 0
        self.turn_states = {"player-1": {"action_used": False, "attacks_made": 0}}
        self.entity_positions = {
            "player-1": {"x": 5, "y": 5},
            "goblin-1": {"x": 6, "y": 5},
        }


class FakeCombatService:
    def get_attack_count(self, *_args):
        return 2

    def resolve_grapple(self, *_args, **_kwargs):
        return {
            "success": True,
            "attacker_roll": {"total": 18},
            "target_roll": {"total": 10},
        }

    def resolve_shove(self, *_args, **_kwargs):
        return {
            "success": True,
            "attacker_roll": {"total": 18},
            "target_roll": {"total": 10},
        }


class FakeFailedContestService(FakeCombatService):
    def resolve_grapple(self, *_args, **_kwargs):
        return {
            "success": False,
            "attacker_roll": {"total": 18},
            "target_roll": {"total": 20},
        }


def save_turn_state(combat, entity_id, turn_state):
    combat.turn_states[str(entity_id)] = turn_state


@pytest.mark.asyncio
async def test_resolve_grapple_adds_condition_and_consumes_one_attack():
    from services.combat_grapple_service import resolve_grapple_shove

    session = FakeSession()
    combat = FakeCombat()

    result = await resolve_grapple_shove(
        FakeDb(),
        session=session,
        combat=combat,
        action_type="grapple",
        target_id="goblin-1",
        combat_service=FakeCombatService(),
        flag_modified_func=lambda *_args: None,
        save_turn_state_func=save_turn_state,
        narrate_action_func=lambda **_kwargs: None,
    )

    assert session.game_state["enemies"][0]["conditions"] == ["grappled"]
    assert result.payload["success"] is True
    assert result.payload["turn_state"]["attacks_made"] == 1
    assert result.payload["turn_state"]["attacks_max"] == 2
    assert result.payload["turn_state"]["action_used"] is False
    assert "成功擒抱" in result.narration


@pytest.mark.asyncio
async def test_resolve_shove_push_moves_enemy_away_and_marks_action_when_last_attack():
    from services.combat_grapple_service import resolve_grapple_shove

    session = FakeSession()
    combat = FakeCombat()
    combat.turn_states["player-1"]["attacks_made"] = 1

    result = await resolve_grapple_shove(
        FakeDb(),
        session=session,
        combat=combat,
        action_type="shove",
        shove_type="push",
        target_id="goblin-1",
        combat_service=FakeCombatService(),
        flag_modified_func=lambda *_args: None,
        save_turn_state_func=save_turn_state,
        narrate_action_func=lambda **_kwargs: None,
    )

    assert combat.entity_positions["goblin-1"] == {"x": 7, "y": 5}
    assert result.payload["turn_state"]["attacks_made"] == 2
    assert result.payload["turn_state"]["action_used"] is True


@pytest.mark.asyncio
async def test_resolve_grapple_can_spend_cutting_words_on_target_contested_check():
    from services.combat_grapple_service import resolve_grapple_shove

    session = FakeSession()
    combat = FakeCombat()
    bard = FakeBardPlayer()

    result = await resolve_grapple_shove(
        FakeDb(player=bard),
        session=session,
        combat=combat,
        action_type="grapple",
        target_id="goblin-1",
        combat_service=FakeFailedContestService(),
        flag_modified_func=lambda *_args: None,
        save_turn_state_func=save_turn_state,
        narrate_action_func=lambda **_kwargs: None,
        use_cutting_words=True,
        cutting_words_roll=3,
    )

    assert result.payload["success"] is True
    assert session.game_state["enemies"][0]["conditions"] == ["grappled"]
    assert bard.class_resources["bardic_inspiration_remaining"] == 1
    assert result.payload["class_resources"]["bardic_inspiration_remaining"] == 1
    cutting = result.payload["cutting_words"]
    assert cutting["context"] == "ability_check"
    assert cutting["check_total_before"] == 20
    assert cutting["check_total_after"] == 17
    assert result.payload["target_roll"]["total"] == 17
    assert result.payload["target_roll"]["cutting_words"]["roll"] == 3
    assert result.log_dice_result["cutting_words"] == cutting
    assert result.payload["turn_state"]["reaction_used"] is True


@pytest.mark.asyncio
async def test_resolve_grapple_rejects_cutting_words_when_reaction_used():
    from services.combat_grapple_service import CombatGrappleError, resolve_grapple_shove

    session = FakeSession()
    combat = FakeCombat()
    combat.turn_states["player-1"]["reaction_used"] = True
    bard = FakeBardPlayer()

    with pytest.raises(CombatGrappleError) as exc:
        await resolve_grapple_shove(
            FakeDb(player=bard),
            session=session,
            combat=combat,
            action_type="grapple",
            target_id="goblin-1",
            combat_service=FakeFailedContestService(),
            flag_modified_func=lambda *_args: None,
            save_turn_state_func=save_turn_state,
            narrate_action_func=lambda **_kwargs: None,
            use_cutting_words=True,
            cutting_words_roll=3,
        )

    assert exc.value.status_code == 400
    assert exc.value.detail == "Reaction already used this turn."
    assert bard.class_resources["bardic_inspiration_remaining"] == 2


@pytest.mark.asyncio
async def test_resolve_grapple_shove_rejects_unknown_action():
    from services.combat_grapple_service import CombatGrappleError, resolve_grapple_shove

    with pytest.raises(CombatGrappleError) as exc:
        await resolve_grapple_shove(
            FakeDb(),
            session=FakeSession(),
            combat=FakeCombat(),
            action_type="throw",
            target_id="goblin-1",
            combat_service=FakeCombatService(),
            narrate_action_func=lambda **_kwargs: None,
        )

    assert exc.value.status_code == 400
    assert exc.value.detail == "未知动作类型：throw"


@pytest.mark.asyncio
async def test_new_grapple_preserves_existing_other_source():
    from services.combat_grapple_service import resolve_grapple_shove
    session = FakeSession()
    session.game_state["enemies"][0].update(conditions=["grappled"],
        condition_durations={"grappled": {"source_id": "another-grappler"}})
    result = await resolve_grapple_shove(FakeDb(), session=session, combat=FakeCombat(),
        action_type="grapple", target_id="goblin-1", combat_service=FakeCombatService(),
        flag_modified_func=lambda *_: None, save_turn_state_func=save_turn_state,
        narrate_action_func=lambda **_: None)
    assert result.payload["target_state"]["condition_durations"]["grappled"]["source_ids"] == ["another-grappler", "player-1"]


@pytest.mark.parametrize("race,target_size,allowed", [("Human", "Large", True), ("Halfling", "Large", False), ("Gnome", "Medium", True)])
def test_size_and_hand_admission_boundaries(race, target_size, allowed):
    from services.combat_grapple_rules_service import grapple_admission_error
    player = FakePlayer()
    player.race = race
    player.equipment = {"weapons": [{"name": "Greatsword", "equipped": True, "properties": ["two-handed"]}]}
    error = grapple_admission_error(player, {"id": "goblin-1", "size": target_size},
        FakeCombat().entity_positions, action_type="grapple")
    assert (error is None) is allowed


@pytest.mark.asyncio
@pytest.mark.parametrize('other_hand', ['weapon', 'grapple', 'empty'])
async def test_rescue_reserves_one_hand_for_later_grapple(other_hand):
    from services.combat_grapple_service import CombatGrappleError, resolve_grapple_shove
    player, session, combat = FakePlayer(), FakeSession(), FakeCombat()
    player.class_resources = {'rescue_target': 'fallen-ally'}
    player.equipment = {'weapons': [{'name': 'Longsword', 'equipped': True}]} if other_hand == 'weapon' else {}
    if other_hand == 'grapple':
        session.game_state['enemies'].append({'id': 'held-foe', 'conditions': ['grappled'],
            'condition_durations': {'grappled': {'source_id': player.id}}})
    async def execute():
        return await resolve_grapple_shove(FakeDb(player), session=session, combat=combat,
            action_type='grapple', target_id='goblin-1', combat_service=FakeCombatService(),
            flag_modified_func=lambda *_: None, save_turn_state_func=save_turn_state,
            narrate_action_func=lambda **_: None)
    if other_hand == 'empty':
        result = await execute()
        assert result.payload['success']
    else:
        with pytest.raises(CombatGrappleError, match='空手'):
            await execute()
        assert not combat.turn_states[player.id]['action_used']
        assert combat.turn_states[player.id]['attacks_made'] == 0
        assert session.game_state['enemies'][0]['conditions'] == []
