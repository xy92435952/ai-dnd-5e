import pytest


class FakeActor:
    char_class, subclass, level = 'Fighter', 'Battle Master', 5
    id = "fighter-1"
    name = "Battle Master"
    hp_current = 44
    conditions = []
    death_saves = {}
    derived = {
        "proficiency_bonus": 3,
        "ability_modifiers": {"str": 4, "dex": 2},
        "subclass_effects": {
            "battle_master": True,
            "maneuvers": ["precision", "trip", "menacing"],
            "superiority_die": "d8",
        },
    }

    def __init__(self):
        self.class_resources = {
            "superiority_dice_remaining": 2,
            "maneuvers_known": ["trip"],
        }


class FakeDb:
    def __init__(self, actor):
        self.actor = actor

    async def get(self, model, entity_id):
        return self.actor if entity_id == "fighter-1" else None


class FakeCombat:
    current_turn_index = 0
    turn_order = [{"character_id": "fighter-1"}]


class FakeSession:
    game_state = {
        "enemies": [
            {
                "id": "orc-1",
                "name": "Orc",
                "conditions": [],
                "ability_scores": {"str": 8, "wis": 8},
            }
        ]
    }


@pytest.mark.asyncio
async def test_resolve_maneuver_uses_known_maneuver_list_when_present():
    from services.combat_maneuver_service import CombatManeuverError, resolve_maneuver

    with pytest.raises(CombatManeuverError) as exc:
        await resolve_maneuver(
            FakeDb(FakeActor()),
            session=FakeSession(),
            combat=FakeCombat(),
            maneuver_name="menacing",
            target_id="orc-1",
        )

    assert exc.value.status_code == 400
    assert "trip" in exc.value.detail


@pytest.mark.parametrize('name', ['parry', 'sweeping', 'commanders', 'evasive', 'lunging', 'maneuvering', 'distracting'])
async def test_detached_or_unimplemented_trigger_never_spends_or_rolls_a_die(monkeypatch, name):
    from services import combat_maneuver_service as service
    actor = FakeActor()
    actor.class_resources['maneuvers_known'] = [name]
    def forbidden_roll(*args):
        raise AssertionError('Unavailable trigger must not roll')
    monkeypatch.setattr(service, 'roll_dice', forbidden_roll)
    reason = {'parry': '反应提示', 'evasive': '移动', 'commanders': '尚在接入'}.get(name, '武器攻击')
    with pytest.raises(service.CombatManeuverError, match=reason):
        await service.resolve_maneuver(FakeDb(actor), session=FakeSession(), combat=FakeCombat(), maneuver_name=name, target_id='orc-1')
    assert actor.class_resources['superiority_dice_remaining'] == 2
