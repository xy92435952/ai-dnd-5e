from types import SimpleNamespace

import pytest


@pytest.fixture(autouse=True)
def fake_inventory_persistence(monkeypatch):
    # This module uses SimpleNamespace sessions, not mapped SQLAlchemy rows.
    monkeypatch.setattr('services.combat_enemy_weapon_service.flag_modified', lambda *_: None)


class FakeDb:
    def __init__(self, characters=None):
        self.characters = characters or {}

    async def get(self, _model, entity_id):
        return self.characters.get(str(entity_id))

    def add(self, _item):
        pass


class FakeAttackResult:
    attack_roll = {
        "hit": False,
        "is_crit": False,
        "is_fumble": False,
    }
    damage = 0

    def to_dict(self):
        return {"attack_roll": self.attack_roll, "damage": self.damage}


class FakeHitAttackResult:
    attack_roll = {
        "hit": True,
        "is_crit": False,
        "is_fumble": False,
        "attack_total": 18,
        "target_ac": 12,
    }
    damage = 0

    def to_dict(self):
        return {"attack_result": self.attack_roll, "damage": self.damage}


def _combat(turn_states=None):
    return SimpleNamespace(turn_states=turn_states or {}, entity_positions={})


def _session(enemies):
    return SimpleNamespace(
        id="sess-1",
        is_multiplayer=False,
        player_character_id="hero-1",
        game_state={"enemies": enemies},
    )


@pytest.mark.asyncio
async def test_incapacitated_enemy_cannot_make_opportunity_attack(monkeypatch):
    from services import combat_opportunity_attack_service as opportunity

    def fail_if_called(**_kwargs):
        raise AssertionError("incapacitated enemy should not attack")

    monkeypatch.setattr(opportunity.svc, "resolve_melee_attack", fail_if_called)

    enemies = [{
        "id": "goblin-1",
        "name": "Goblin",
        "hp_current": 7,
        "conditions": ["stunned"],
        "derived": {"attack_bonus": 4, "hp_max": 7},
    }]
    moving_char = SimpleNamespace(
        id="hero-1",
        name="Hero",
        hp_current=12,
        conditions=[],
        derived={"ac": 14, "hp_max": 12},
    )

    results = await opportunity.resolve_opportunity_attacks(
        FakeDb({"hero-1": moving_char}),
        session=_session(enemies),
        combat=_combat(),
        moving_id="hero-1",
        old_pos={"x": 5, "y": 5},
        new_pos={"x": 8, "y": 5},
        positions={
            "hero-1": {"x": 5, "y": 5},
            "goblin-1": {"x": 6, "y": 5},
        },
    )

    assert results == []


@pytest.mark.asyncio
@pytest.mark.parametrize('companion', [False, True])
@pytest.mark.parametrize('old,new,triggered', [(1, 2, False), (2, 3, True), (3, 4, False)])
async def test_reach_weapon_opportunity_waits_until_target_leaves_ten_feet(monkeypatch, companion, old, new, triggered):
    from services import combat_opportunity_attack_service as opportunity
    from unittest.mock import Mock
    actor = SimpleNamespace(id='ally' if companion else 'hero-1', name='Fighter', hp_current=20,
        conditions=[], derived={}, equipment={'weapons': [{'name': 'Glaive', 'equipped': True}]})
    class Roster:
        def __init__(self, *args): pass
        async def party(self): return [actor] if companion else []
    attack = Mock(return_value=FakeAttackResult())
    monkeypatch.setattr(opportunity, 'CharacterRoster', Roster)
    monkeypatch.setattr(opportunity.svc, 'resolve_melee_attack', attack)
    monkeypatch.setattr(opportunity.svc, '_build_narration', lambda *args: 'Miss')
    monkeypatch.setattr(opportunity, 'save_turn_state', lambda combat, id, state: combat.turn_states.update({id: state}))
    enemy = {'id': 'enemy', 'name': 'Enemy', 'hp_current': 10, 'derived': {}}
    combat = _combat()
    result = await opportunity.resolve_opportunity_attacks(FakeDb({actor.id: actor}), _session([enemy]), combat,
        'enemy', {'x': old, 'y': 0}, {'x': new, 'y': 0}, {actor.id: {'x': 0, 'y': 0}})
    assert len(result) == int(triggered)
    assert attack.call_count == int(triggered)
    assert bool(combat.turn_states.get(actor.id, {}).get('reaction_used')) == triggered


@pytest.mark.asyncio
async def test_mobile_target_does_not_make_opportunity_attack(monkeypatch):
    from services import combat_opportunity_attack_service as opportunity

    def fail_if_called(**_kwargs):
        raise AssertionError("Mobile target should not make an opportunity attack")

    monkeypatch.setattr(opportunity.svc, "resolve_melee_attack", fail_if_called)

    enemies = [{
        "id": "goblin-1",
        "name": "Goblin",
        "hp_current": 7,
        "conditions": [],
        "derived": {"attack_bonus": 4, "hp_max": 7},
    }]
    moving_char = SimpleNamespace(
        id="hero-1",
        name="Hero",
        hp_current=12,
        conditions=[],
        derived={"ac": 14, "hp_max": 12},
    )

    results = await opportunity.resolve_opportunity_attacks(
        FakeDb({"hero-1": moving_char}),
        session=_session(enemies),
        combat=_combat({
            "hero-1": {"mobile_opportunity_safe_targets": ["goblin-1"]},
        }),
        moving_id="hero-1",
        old_pos={"x": 5, "y": 5},
        new_pos={"x": 8, "y": 5},
        positions={
            "hero-1": {"x": 5, "y": 5},
            "goblin-1": {"x": 6, "y": 5},
        },
    )

    assert results == []


@pytest.mark.asyncio
async def test_excluded_actor_does_not_make_opportunity_attack(monkeypatch):
    from services import combat_opportunity_attack_service as opportunity

    def fail_if_called(**_kwargs):
        raise AssertionError("excluded actor should not make an opportunity attack")

    monkeypatch.setattr(opportunity.svc, "resolve_melee_attack", fail_if_called)

    enemies = [{
        "id": "goblin-1",
        "name": "Goblin",
        "hp_current": 7,
        "conditions": [],
        "derived": {"attack_bonus": 4, "hp_max": 7},
    }]
    moving_char = SimpleNamespace(
        id="hero-1",
        name="Hero",
        hp_current=12,
        conditions=[],
        derived={"ac": 14, "hp_max": 12},
    )

    results = await opportunity.resolve_opportunity_attacks(
        FakeDb({"hero-1": moving_char}),
        session=_session(enemies),
        combat=_combat(),
        moving_id="hero-1",
        old_pos={"x": 5, "y": 5},
        new_pos={"x": 8, "y": 5},
        positions={
            "hero-1": {"x": 5, "y": 5},
            "goblin-1": {"x": 6, "y": 5},
        },
        excluded_actor_ids=["goblin-1"],
    )

    assert results == []


@pytest.mark.asyncio
async def test_mobile_does_not_block_unattacked_opportunity_threat(monkeypatch):
    from services import combat_opportunity_attack_service as opportunity

    attacks: list[str] = []

    def fake_attack(**kwargs):
        attacks.append(str(kwargs["attacker_derived"]["id"]))
        return FakeAttackResult()

    def save_turn_state(combat, entity_id, turn_state):
        combat.turn_states[str(entity_id)] = turn_state

    monkeypatch.setattr(opportunity.svc, "resolve_melee_attack", fake_attack)
    monkeypatch.setattr(opportunity.svc, "_build_narration", lambda *_args: "Miss")
    monkeypatch.setattr(opportunity, "save_turn_state", save_turn_state)

    enemies = [
        {
            "id": "goblin-1",
            "name": "Goblin",
            "hp_current": 7,
            "conditions": [],
            "derived": {"id": "goblin-1", "attack_bonus": 4, "hp_max": 7},
        },
        {
            "id": "orc-1",
            "name": "Orc",
            "hp_current": 15,
            "conditions": [],
            "derived": {"id": "orc-1", "attack_bonus": 5, "hp_max": 15},
        },
    ]
    moving_char = SimpleNamespace(
        id="hero-1",
        name="Hero",
        hp_current=12,
        conditions=[],
        derived={"ac": 14, "hp_max": 12},
    )
    combat = _combat({
        "hero-1": {"mobile_opportunity_safe_targets": ["goblin-1"]},
    })

    results = await opportunity.resolve_opportunity_attacks(
        FakeDb({"hero-1": moving_char}),
        session=_session(enemies),
        combat=combat,
        moving_id="hero-1",
        old_pos={"x": 5, "y": 5},
        new_pos={"x": 8, "y": 5},
        positions={
            "hero-1": {"x": 5, "y": 5},
            "goblin-1": {"x": 6, "y": 5},
            "orc-1": {"x": 5, "y": 6},
        },
    )

    assert attacks == ["orc-1"]
    assert [result["attacker"] for result in results] == ["Orc"]
    assert combat.turn_states["orc-1"]["reaction_used"] is True


@pytest.mark.asyncio
async def test_sentinel_enemy_trait_hit_stops_target_movement(monkeypatch):
    from services import combat_opportunity_attack_service as opportunity

    def save_turn_state(combat, entity_id, turn_state):
        combat.turn_states[str(entity_id)] = turn_state

    monkeypatch.setattr(opportunity.svc, "resolve_melee_attack", lambda **_kwargs: FakeHitAttackResult())
    monkeypatch.setattr(opportunity.svc, "_build_narration", lambda *_args: "Sentinel hit")
    monkeypatch.setattr(opportunity, "save_turn_state", save_turn_state)
    monkeypatch.setattr(opportunity, "flag_modified", lambda *_args, **_kwargs: None)

    enemies = [{
        "id": "sentinel-1",
        "name": "Sentinel Guard",
        "hp_current": 15,
        "conditions": [],
        "traits": [{"name": "Sentinel", "effects": {"sentinel": True}}],
        "derived": {"id": "sentinel-1", "attack_bonus": 5, "hp_max": 15},
    }]
    moving_char = SimpleNamespace(
        id="hero-1",
        name="Hero",
        hp_current=12,
        conditions=[],
        concentration=None,
        class_resources={},
        derived={"ac": 14, "hp_max": 12},
    )
    combat = _combat()

    results = await opportunity.resolve_opportunity_attacks(
        FakeDb({"hero-1": moving_char}),
        session=_session(enemies),
        combat=combat,
        moving_id="hero-1",
        old_pos={"x": 5, "y": 5},
        new_pos={"x": 8, "y": 5},
        positions={
            "hero-1": {"x": 5, "y": 5},
            "sentinel-1": {"x": 6, "y": 5},
        },
    )

    assert results[0]["result"]["movement_stop"] == {
        "type": "sentinel",
        "applied": True,
        "attacker": "Sentinel Guard",
        "target": "Hero",
        "from": {"x": 5, "y": 5},
        "attempted_to": {"x": 8, "y": 5},
        "to": {"x": 5, "y": 5},
        "movement_used_to_max": True,
    }
    assert results[0]["log"].dice_result["movement_stop"] == results[0]["result"]["movement_stop"]
    assert combat.turn_states["sentinel-1"]["reaction_used"] is True


@pytest.mark.asyncio
async def test_player_sentinel_feat_hit_stops_enemy_movement(monkeypatch):
    from services import combat_opportunity_attack_service as opportunity

    class EmptyRoster:
        def __init__(self, *_args, **_kwargs):
            pass

        async def party(self):
            return []

    def save_turn_state(combat, entity_id, turn_state):
        combat.turn_states[str(entity_id)] = turn_state

    monkeypatch.setattr(opportunity.svc, "resolve_melee_attack", lambda **_kwargs: FakeHitAttackResult())
    monkeypatch.setattr(opportunity.svc, "_build_narration", lambda *_args: "Sentinel hit")
    monkeypatch.setattr(opportunity, "save_turn_state", save_turn_state)
    monkeypatch.setattr(opportunity, "CharacterRoster", EmptyRoster)
    monkeypatch.setattr(opportunity, "flag_modified", lambda *_args, **_kwargs: None)

    moving_enemy = {
        "id": "goblin-1",
        "name": "Goblin",
        "hp_current": 7,
        "conditions": [],
        "derived": {"attack_bonus": 4, "hp_max": 7},
    }
    player = SimpleNamespace(
        id="hero-1",
        name="Sentinel Hero",
        hp_current=20,
        conditions=[],
        concentration=None,
        derived={
            "ac": 16,
            "hp_max": 20,
            "feat_effects": {"Sentinel": {"sentinel": True}},
        },
    )
    combat = _combat()

    results = await opportunity.resolve_opportunity_attacks(
        FakeDb({"hero-1": player}),
        session=_session([moving_enemy]),
        combat=combat,
        moving_id="goblin-1",
        old_pos={"x": 6, "y": 5},
        new_pos={"x": 9, "y": 5},
        positions={
            "hero-1": {"x": 5, "y": 5},
            "goblin-1": {"x": 6, "y": 5},
        },
    )

    assert results[0]["result"]["movement_stop"] == {
        "type": "sentinel",
        "applied": True,
        "attacker": "Sentinel Hero",
        "target": "Goblin",
        "from": {"x": 6, "y": 5},
        "attempted_to": {"x": 9, "y": 5},
        "to": {"x": 6, "y": 5},
        "movement_used_to_max": True,
    }
    assert results[0]["log"].dice_result["movement_stop"] == results[0]["result"]["movement_stop"]
    assert combat.turn_states["hero-1"]["reaction_used"] is True


@pytest.mark.parametrize('succeeds', [False, True])
async def test_legacy_opportunity_keeps_bless_on_successful_concentration(db_session, sample_session,
        sample_character, combat_server_dice, succeeds):
    from models import CombatState
    from services.combat_concentration_effect_service import track_concentration_condition
    from services.combat_opportunity_attack_service import resolve_opportunity_attacks
    hero = sample_character
    hero.hp_current, hero.concentration = 30, 'Bless'
    hero.conditions, hero.condition_durations = ['blessed'], {'blessed': 10}
    hero.derived = {'hp_max': 30, 'ac': 10, 'saving_throws': {'con': 0}, 'resistances': ['nonmagical_slashing']}
    track_concentration_condition(hero, 'blessed', caster_id=hero.id, spell_name='Bless', condition_preexisting=False)
    enemy = {'id': 'guard', 'name': 'Guard', 'hp_current': 20, 'derived': {'hp_max': 20,
        'attack_bonus': 5, 'damage_dice': '1d4', 'damage_type': 'slashing'}, 'conditions': []}
    sample_session.player_character_id = hero.id
    sample_session.game_state = {**sample_session.game_state, 'enemies': [enemy]}
    combat = CombatState(session_id=sample_session.id, round_number=1, current_turn_index=0,
        turn_states={}, turn_order=[{'character_id': hero.id}], entity_positions={})
    db_session.add(combat)
    await db_session.commit()
    combat_server_dice(d20=[15, 20 if succeeds else 1], damage=[3])
    result = await resolve_opportunity_attacks(db_session, sample_session, combat, hero.id,
        {'x': 5, 'y': 5}, {'x': 4, 'y': 5}, {hero.id: {'x': 5, 'y': 5}, 'guard': {'x': 6, 'y': 5}})
    assert len(result) == 1 and hero.hp_current < 30
    evidence = result[0]['result']['damage_resolution_components']
    assert evidence[0]['unverified_origin_damage'] == result[0]['result']['damage']
    assert result[0]['log'].dice_result['damage_resolution_components'] == evidence
    assert hero.concentration == ('Bless' if succeeds else None)
    assert ('blessed' in hero.conditions) is succeeds
    await db_session.commit()
    await db_session.refresh(hero)
    assert ('blessed' in hero.conditions) is succeeds
