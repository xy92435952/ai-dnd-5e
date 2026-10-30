"""Cross-user access boundary regressions for sessions, modules, combat, and characters."""

import uuid

import pytest
from sqlalchemy import select
from sqlalchemy.orm.attributes import flag_modified

from models import Character, CombatState, Module, Session, SessionMember
from services.loot_service import discover_loot_item

pytestmark = pytest.mark.integration


async def _register(client, username, password="password"):
    response = await client.post("/auth/register", json={
        "username": username,
        "password": password,
        "display_name": username,
    })
    assert response.status_code == 200, response.text
    return response.json()


def _h(token):
    return {"Authorization": f"Bearer {token}"}


def _module(owner_id: str | None, name: str = "Private Module") -> Module:
    return Module(
        id=str(uuid.uuid4()),
        user_id=owner_id,
        name=name,
        file_path="",
        file_type="md",
        parsed_content={
            "setting": "private",
            "tone": "standard",
            "plot_summary": "private test module",
            "scenes": [{"title": "start", "description": "private opening"}],
            "npcs": [],
            "monsters": [],
            "magic_items": [],
        },
        parse_status="done",
        level_min=1,
        level_max=3,
        recommended_party_size=4,
    )


async def _private_creation_room(client, db_session):
    host = await _register(client, "creation_host")
    guest = await _register(client, "creation_guest")
    module = _module(host["user_id"])
    db_session.add(module)
    await db_session.commit()
    response = await client.post("/game/rooms/create", headers=_h(host["token"]), json={
        "module_id": module.id, "max_players": 2,
    })
    assert response.status_code == 200, response.text
    room = response.json()
    return module, host, guest, room


def _room_character_payload(module_id, session_id):
    return {
        "module_id": module_id, "room_session_id": session_id,
        "name": "Guest Fighter", "race": "Human", "char_class": "Fighter",
        "level": 1,
        "ability_scores": {"str": 15, "dex": 14, "con": 13, "int": 8, "wis": 12, "cha": 10},
        "proficient_skills": ["运动", "感知"],
    }


async def test_guest_can_create_and_claim_from_room_without_reading_private_module(client, db_session):
    module, host, guest, room = await _private_creation_room(client, db_session)
    joined = await client.post("/game/rooms/join", headers=_h(guest["token"]), json={
        "room_code": room["room_code"],
    })
    assert joined.status_code == 200, joined.text
    path = f"/game/rooms/{room['session_id']}/character-setup"
    expected = {"id": module.id, "name": module.name, "level_min": 1,
                "level_max": 3, "recommended_party_size": 4}
    from schemas.gameplay import RulesProfile
    expected['rules'] = RulesProfile().model_dump()
    for user in (host, guest):
        summary = await client.get(path, headers=_h(user["token"]))
        assert summary.status_code == 200, summary.text
        assert summary.json() == expected
    assert (await client.get(f"/modules/{module.id}", headers=_h(guest["token"]))).status_code == 403
    payload = _room_character_payload(module.id, room["session_id"])
    # Joining does not grant the solo creation path access to private modules.
    assert (await client.post("/characters/create", headers=_h(guest["token"]),
                              json={k: v for k, v in payload.items() if k != "room_session_id"})).status_code == 403
    created = await client.post("/characters/create", headers=_h(guest["token"]), json=payload)
    assert created.status_code == 200, created.text
    character_id = created.json()["id"]
    character = await db_session.get(Character, character_id)
    assert character.user_id == guest["user_id"]
    claimed = await client.post(f"/game/rooms/{room['session_id']}/claim-character",
                                headers=_h(guest["token"]), json={"character_id": character_id})
    assert claimed.status_code == 200, claimed.text
    restored = (await client.get(f"/game/rooms/{room['session_id']}", headers=_h(guest["token"]))).json()
    assert next(m for m in restored["members"] if m["user_id"] == guest["user_id"])["character_id"] == character_id


@pytest.mark.parametrize("access", ["anonymous", "outsider", "left"])
async def test_room_character_setup_and_create_require_current_membership(client, db_session, access):
    module, _host, guest, room = await _private_creation_room(client, db_session)
    if access == "left":
        joined = await client.post("/game/rooms/join", headers=_h(guest["token"]),
                                   json={"room_code": room["room_code"]})
        assert joined.status_code == 200, joined.text
        removed = await client.post(f"/game/rooms/{room['session_id']}/leave", headers=_h(guest["token"]))
        assert removed.status_code == 200, removed.text
    headers = {} if access == "anonymous" else _h(guest["token"])
    expected_status = 401 if access == "anonymous" else 403
    summary = await client.get(f"/game/rooms/{room['session_id']}/character-setup", headers=headers)
    assert summary.status_code == expected_status, summary.text
    created = await client.post("/characters/create", headers=headers,
                                json=_room_character_payload(module.id, room["session_id"]))
    assert created.status_code == expected_status, created.text
    assert (await db_session.scalars(select(Character))).all() == []


async def test_room_character_creation_cannot_substitute_another_module(client, db_session):
    module, host, guest, room = await _private_creation_room(client, db_session)
    other = _module(host["user_id"], "Different private module")
    db_session.add(other)
    await db_session.commit()
    joined = await client.post("/game/rooms/join", headers=_h(guest["token"]),
                               json={"room_code": room["room_code"]})
    assert joined.status_code == 200, joined.text
    response = await client.post("/characters/create", headers=_h(guest["token"]),
                                 json=_room_character_payload(other.id, room["session_id"]))
    assert response.status_code == 403, response.text
    assert (await db_session.scalars(select(Character))).all() == []


def _boundary_character(
    *,
    user_id: str,
    session_id: str,
    name: str,
    battle_master: bool = False,
) -> Character:
    subclass_effects = {}
    class_resources = {}
    if battle_master:
        subclass_effects = {
            "battle_master": True,
            "maneuvers": ["trip"],
            "superiority_die": "d8",
        }
        class_resources = {"superiority_dice_remaining": 1}

    return Character(
        id=str(uuid.uuid4()),
        user_id=user_id,
        session_id=session_id,
        name=name,
        race="Human",
        char_class="Fighter",
        level=3 if battle_master else 1,
        subclass="Battle Master" if battle_master else None,
        ability_scores={"str": 16, "dex": 14, "con": 14, "int": 14, "wis": 12, "cha": 10},
        derived={
            "hp_max": 18,
            "ac": 16,
            "initiative": 2,
            "proficiency_bonus": 2,
            "attack_bonus": 5,
            "hit_die": 8,
            "spell_save_dc": 13,
            "spell_ability": "int",
            "ability_modifiers": {"str": 3, "dex": 2, "con": 2, "int": 2, "wis": 1, "cha": 0},
            "saving_throws": {"str": 5, "con": 4},
            "subclass_effects": subclass_effects,
        },
        hp_current=18,
        proficient_skills=["Athletics"],
        proficient_saves=["str", "con"],
        spell_slots={"1st": 1},
        class_resources=class_resources,
        is_player=True,
    )


async def _seed_two_owned_combats(db_session, *, user_id: str, module_id: str):
    session_a_id = str(uuid.uuid4())
    session_b_id = str(uuid.uuid4())
    char_a = _boundary_character(
        user_id=user_id,
        session_id=session_a_id,
        name="boundary hero A",
        battle_master=True,
    )
    char_b = _boundary_character(
        user_id=user_id,
        session_id=session_b_id,
        name="boundary hero B",
    )
    session_a = Session(
        id=session_a_id,
        user_id=user_id,
        module_id=module_id,
        player_character_id=char_a.id,
        current_scene="boundary A",
        session_history="",
        game_state={
            "companion_ids": [],
            "enemies": [{
                "id": "goblin-a",
                "name": "goblin A",
                "hp_current": 9,
                "max_hp": 9,
                "derived": {"hp_max": 9, "ac": 13, "ability_modifiers": {"str": 1, "dex": 1}},
                "conditions": [],
            }],
        },
        save_name="boundary A",
        combat_active=True,
    )
    session_b = Session(
        id=session_b_id,
        user_id=user_id,
        module_id=module_id,
        player_character_id=char_b.id,
        current_scene="boundary B",
        session_history="",
        game_state={"companion_ids": [], "enemies": []},
        save_name="boundary B",
        combat_active=True,
    )
    combat_a = CombatState(
        id=str(uuid.uuid4()),
        session_id=session_a_id,
        grid_data={},
        entity_positions={
            char_a.id: {"x": 5, "y": 5},
            "goblin-a": {"x": 6, "y": 5},
        },
        turn_order=[
            {"character_id": char_a.id, "name": char_a.name, "initiative": 15, "is_player": True, "is_enemy": False},
            {"character_id": "goblin-a", "name": "goblin A", "initiative": 10, "is_player": False, "is_enemy": True},
        ],
        current_turn_index=0,
        round_number=1,
        combat_log=[],
        turn_states={},
    )
    db_session.add_all([session_a, session_b, char_a, char_b, combat_a])
    await db_session.commit()
    return session_a, char_a, combat_a, session_b, char_b


async def test_private_module_cannot_be_read_deleted_or_started_by_other_user(
    client, db_session,
):
    owner = await _register(client, "module_owner")
    other = await _register(client, "module_other")

    module = _module(owner["user_id"])
    db_session.add(module)
    await db_session.commit()

    read = await client.get(f"/modules/{module.id}", headers=_h(other["token"]))
    assert read.status_code == 403

    delete = await client.delete(f"/modules/{module.id}", headers=_h(other["token"]))
    assert delete.status_code == 403

    create_room = await client.post(
        "/game/rooms/create",
        headers=_h(other["token"]),
        json={"module_id": module.id, "save_name": "steal room", "max_players": 4},
    )
    assert create_room.status_code == 403

    create_session = await client.post(
        "/game/sessions",
        headers=_h(other["token"]),
        json={
            "module_id": module.id,
            "player_character_id": str(uuid.uuid4()),
            "companion_ids": [],
        },
    )
    assert create_session.status_code == 403

    owner_read = await client.get(f"/modules/{module.id}", headers=_h(owner["token"]))
    assert owner_read.status_code == 200, owner_read.text


async def test_private_module_cannot_be_used_for_character_or_party_generation(
    client, db_session,
):
    owner = await _register(client, "character_module_owner")
    other = await _register(client, "character_module_other")

    module = _module(owner["user_id"])
    other_character = Character(
        id=str(uuid.uuid4()),
        user_id=other["user_id"],
        name="other fighter",
        race="Human",
        char_class="Fighter",
        level=1,
        ability_scores={"str": 14, "dex": 12, "con": 13, "int": 10, "wis": 10, "cha": 10},
        derived={"hp_max": 12, "ac": 16},
        hp_current=12,
        is_player=True,
    )
    db_session.add_all([module, other_character])
    await db_session.commit()

    create_character = await client.post(
        "/characters/create",
        headers=_h(other["token"]),
        json={
            "module_id": module.id,
            "name": "stolen module hero",
            "race": "Human",
            "char_class": "Fighter",
            "level": 1,
            "ability_scores": {"str": 14, "dex": 12, "con": 13, "int": 10, "wis": 10, "cha": 10},
            "proficient_skills": ["Athletics", "Perception"],
        },
    )
    assert create_character.status_code == 403

    generate_party = await client.post(
        "/characters/generate-party",
        headers=_h(other["token"]),
        json={
            "module_id": module.id,
            "player_character_id": other_character.id,
            "party_size": 1,
        },
    )
    assert generate_party.status_code == 403


async def test_non_member_cannot_read_or_advance_multiplayer_combat(
    client, db_session, sample_module,
):
    host = await _register(client, "combat_boundary_host")
    stranger = await _register(client, "combat_boundary_stranger")

    created = (await client.post(
        "/game/rooms/create",
        headers=_h(host["token"]),
        json={"module_id": sample_module.id, "save_name": "combat boundary", "max_players": 4},
    )).json()
    session_id = created["session_id"]

    host_character = Character(
        id=str(uuid.uuid4()),
        user_id=host["user_id"],
        name="host fighter",
        race="Human",
        char_class="Fighter",
        level=1,
        ability_scores={"str": 14, "dex": 12, "con": 13, "int": 10, "wis": 10, "cha": 10},
        derived={"hp_max": 12, "ac": 16},
        hp_current=12,
        is_player=True,
        session_id=session_id,
    )
    db_session.add(host_character)
    await db_session.commit()
    claim = await client.post(
        f"/game/rooms/{session_id}/claim-character",
        headers=_h(host["token"]),
        json={"character_id": host_character.id},
    )
    assert claim.status_code == 200, claim.text

    session = await db_session.get(Session, session_id)
    session.combat_active = True
    state = dict(session.game_state or {})
    state["enemies"] = [{
        "id": "orc-1",
        "name": "orc",
        "hp_current": 9,
        "max_hp": 9,
        "derived": {"hp_max": 9, "ac": 13, "ability_modifiers": {"str": 3, "dex": 1}},
        "actions": [{"name": "axe", "type": "melee_attack", "damage_dice": "1d8", "attack_bonus": 5}],
    }]
    session.game_state = state
    flag_modified(session, "game_state")
    combat = CombatState(
        id=str(uuid.uuid4()),
        session_id=session_id,
        entity_positions={host_character.id: {"x": 5, "y": 5}, "orc-1": {"x": 6, "y": 5}},
        turn_order=[
            {"character_id": "orc-1", "name": "orc", "initiative": 16, "is_player": False, "is_enemy": True},
            {"character_id": host_character.id, "name": host_character.name, "initiative": 12, "is_player": True, "is_enemy": False},
        ],
        current_turn_index=0,
        round_number=1,
        turn_states={},
    )
    db_session.add(combat)
    await db_session.commit()

    read = await client.get(f"/game/combat/{session_id}", headers=_h(stranger["token"]))
    assert read.status_code == 403

    skill_bar = await client.get(
        f"/game/combat/{session_id}/skill-bar",
        headers=_h(stranger["token"]),
        params={"entity_id": host_character.id},
    )
    assert skill_bar.status_code == 403

    ai_turn = await client.post(f"/game/combat/{session_id}/ai-turn", headers=_h(stranger["token"]))
    assert ai_turn.status_code == 403

    no_token = await client.post(f"/game/combat/{session_id}/ai-turn")
    assert no_token.status_code == 401


async def test_room_member_can_only_control_ai_character_on_that_ai_turn(
    client, db_session, sample_module,
):
    host = await _register(client, "ai_turn_guard_host")
    session_id = str(uuid.uuid4())
    host_character = _boundary_character(
        user_id=host["user_id"],
        session_id=session_id,
        name="host guard fighter",
    )
    ai_character = Character(
        id=str(uuid.uuid4()),
        user_id=None,
        session_id=session_id,
        name="AI guard companion",
        race="Human",
        char_class="Fighter",
        level=1,
        ability_scores={"str": 14, "dex": 12, "con": 13, "int": 10, "wis": 10, "cha": 10},
        derived={"hp_max": 12, "ac": 15, "initiative": 1},
        hp_current=12,
        is_player=False,
    )
    session = Session(
        id=session_id,
        user_id=host["user_id"],
        module_id=sample_module.id,
        player_character_id=host_character.id,
        current_scene="AI turn guard",
        session_history="",
        game_state={"multiplayer": {"current_speaker_user_id": host["user_id"]}},
        save_name="AI turn guard",
        is_multiplayer=True,
        room_code="246824",
        host_user_id=host["user_id"],
        max_players=4,
        combat_active=True,
    )
    member = SessionMember(
        session_id=session_id,
        user_id=host["user_id"],
        role="host",
        character_id=host_character.id,
    )
    combat = CombatState(
        id=str(uuid.uuid4()),
        session_id=session_id,
        entity_positions={
            host_character.id: {"x": 1, "y": 1},
            ai_character.id: {"x": 5, "y": 5},
        },
        turn_order=[
            {
                "character_id": host_character.id,
                "name": host_character.name,
                "initiative": 16,
                "is_player": True,
                "is_enemy": False,
            },
            {
                "character_id": ai_character.id,
                "name": ai_character.name,
                "initiative": 12,
                "is_player": False,
                "is_enemy": False,
            },
        ],
        current_turn_index=0,
        round_number=1,
        turn_states={},
    )
    db_session.add_all([session, member, host_character, ai_character, combat])
    await db_session.commit()

    out_of_turn = await client.post(
        f"/game/combat/{session_id}/move",
        headers=_h(host["token"]),
        json={"entity_id": ai_character.id, "to_x": 6, "to_y": 5},
    )
    assert out_of_turn.status_code == 403
    assert "不是你的回合" in out_of_turn.text
    await db_session.refresh(combat)
    assert combat.entity_positions[ai_character.id] == {"x": 5, "y": 5}

    combat.current_turn_index = 1
    await db_session.commit()
    on_turn = await client.post(
        f"/game/combat/{session_id}/move",
        headers=_h(host["token"]),
        json={"entity_id": ai_character.id, "to_x": 6, "to_y": 5},
    )
    assert on_turn.status_code == 200, on_turn.text
    await db_session.refresh(combat)
    assert combat.entity_positions[ai_character.id] == {"x": 6, "y": 5}


async def test_user_cannot_mutate_another_users_character_inventory(
    client, db_session, sample_user, sample_character,
):
    intruder = await _register(client, "inventory_intruder")
    sample_character.equipment = {"gold": 51, "gear": []}
    await db_session.commit()

    response = await client.post(
        f"/characters/{sample_character.id}/shop/buy",
        headers=_h(intruder["token"]),
        json={
            "item_name": "Healing Potion",
            "item_category": "gear",
            "quantity": 1,
        },
    )
    assert response.status_code == 403
    await db_session.refresh(sample_character)
    assert sample_character.equipment["gold"] == 51
    assert sample_character.equipment["gear"] == []


async def test_multiplayer_character_write_endpoints_are_owner_or_ai_driver_only(
    client, db_session, sample_module,
):
    host = await _register(client, "write_boundary_host")
    guest = await _register(client, "write_boundary_guest")
    session_id = str(uuid.uuid4())
    module_content = {
        **(sample_module.parsed_content or {}),
        "key_rewards": ["25 gp"],
    }
    sample_module.parsed_content = module_content
    flag_modified(sample_module, "parsed_content")

    def make_character(
        *,
        user_id: str | None,
        name: str,
        is_player: bool,
        equipment: dict,
    ) -> Character:
        return Character(
            id=str(uuid.uuid4()),
            user_id=user_id,
            session_id=session_id,
            name=name,
            race="Human",
            char_class="Fighter",
            level=1,
            ability_scores={"str": 14, "dex": 12, "con": 13, "int": 10, "wis": 10, "cha": 10},
            derived={"hp_max": 12, "ac": 16, "initiative": 1},
            hp_current=12,
            proficient_skills=[],
            proficient_saves=["str", "con"],
            equipment=equipment,
            is_player=is_player,
        )

    host_character = make_character(
        user_id=host["user_id"],
        name="write boundary host",
        is_player=True,
        equipment={"gold": 100, "gear": []},
    )
    host_character.hp_current = 0
    host_character.death_saves = {"successes": 1, "failures": 1, "stable": False}
    guest_character = make_character(
        user_id=guest["user_id"],
        name="write boundary guest",
        is_player=True,
        equipment={
            "gold": 100,
            "gear": [{"name": "Healer's Kit", "consumable": True, "uses": 3}],
        },
    )
    ai_companion = make_character(
        user_id=None,
        name="write boundary ai",
        is_player=False,
        equipment={"gold": 100, "gear": []},
    )
    unclaimed_character = make_character(
        user_id=None,
        name="write boundary unclaimed",
        is_player=True,
        equipment={"gold": 100, "gear": []},
    )
    game_state = discover_loot_item(
        {"multiplayer": {"current_speaker_user_id": host["user_id"]}},
        module_content,
        loot_id="loot_gold_0",
    )
    session = Session(
        id=session_id,
        user_id=host["user_id"],
        module_id=sample_module.id,
        player_character_id=host_character.id,
        current_scene="write boundary",
        session_history="",
        game_state=game_state,
        save_name="write boundary",
        is_multiplayer=True,
        room_code="WRITE1",
        host_user_id=host["user_id"],
        max_players=4,
    )
    db_session.add_all([
        session,
        SessionMember(
            session_id=session_id,
            user_id=host["user_id"],
            role="host",
            character_id=host_character.id,
        ),
        SessionMember(
            session_id=session_id,
            user_id=guest["user_id"],
            role="player",
            character_id=guest_character.id,
        ),
        host_character,
        guest_character,
        ai_companion,
        unclaimed_character,
    ])
    await db_session.commit()

    guest_headers = _h(guest["token"])
    host_headers = _h(host["token"])

    ai_buy_denied = await client.post(
        f"/characters/{ai_companion.id}/shop/buy",
        headers=guest_headers,
        json={"item_name": "Healing Potion", "item_category": "gear", "quantity": 1},
    )
    assert ai_buy_denied.status_code == 403

    from tests.integration.test_inventory_endpoints import _command_request
    target_use = await _command_request(client, "post",
        f"/characters/{guest_character.id}/use-item",
        headers=guest_headers,
        json={"item_name": "Healer's Kit", "target_character_id": host_character.id},
    )
    assert target_use.status_code == 200, target_use.text

    unclaimed_exhaustion_denied = await client.patch(
        f"/characters/{unclaimed_character.id}/exhaustion",
        headers=guest_headers,
        json={"change": 1},
    )
    assert unclaimed_exhaustion_denied.status_code == 403

    ai_loot_denied = await client.post(
        f"/game/sessions/{session_id}/loot/claim",
        headers=guest_headers,
        json={"character_id": ai_companion.id, "loot_id": "loot_gold_0"},
    )
    assert ai_loot_denied.status_code == 403

    await db_session.refresh(ai_companion)
    await db_session.refresh(guest_character)
    await db_session.refresh(host_character)
    await db_session.refresh(unclaimed_character)
    await db_session.refresh(session)
    assert ai_companion.equipment["gold"] == 100
    assert guest_character.equipment["gear"][0]["uses"] == 2
    assert host_character.death_saves == {"successes": 0, "failures": 0, "stable": True}
    assert unclaimed_character.condition_durations in (None, {})
    assert session.game_state["loot_pool"]["items"][0]["status"] == "available"

    own_buy = await _command_request(client, "post",
        f"/characters/{guest_character.id}/shop/buy",
        headers=guest_headers,
        json={"item_name": "Healing Potion", "item_category": "gear", "quantity": 1},
    )
    assert own_buy.status_code == 200, own_buy.text

    driver_ai_buy = await _command_request(client, "post",
        f"/characters/{ai_companion.id}/shop/buy",
        headers=host_headers,
        json={"item_name": "Healing Potion", "item_category": "gear", "quantity": 1},
    )
    assert driver_ai_buy.status_code == 200, driver_ai_buy.text

    driver_unclaimed_exhaustion = await client.patch(
        f"/characters/{unclaimed_character.id}/exhaustion",
        headers=host_headers,
        json={"change": 1},
    )
    assert driver_unclaimed_exhaustion.status_code == 403, driver_unclaimed_exhaustion.text
    claimed = await client.post(
        f"/game/rooms/{session_id}/claim-character", headers=host_headers,
        json={"character_id": unclaimed_character.id},
    )
    assert claimed.status_code == 200, claimed.text
    claimed_exhaustion = await client.patch(
        f"/characters/{unclaimed_character.id}/exhaustion", headers=host_headers,
        json={"change": 1},
    )
    assert claimed_exhaustion.status_code == 409, claimed_exhaustion.text

    driver_ai_loot = await client.post(
        f"/game/sessions/{session_id}/loot/claim",
        headers=host_headers,
        json={"character_id": ai_companion.id, "loot_id": "loot_gold_0"},
    )
    assert driver_ai_loot.status_code == 200, driver_ai_loot.text

    await db_session.refresh(guest_character)
    await db_session.refresh(ai_companion)
    await db_session.refresh(unclaimed_character)
    await db_session.refresh(session)
    assert guest_character.equipment["gold"] == 50
    assert [item["name"] for item in guest_character.equipment["gear"]] == [
        "Healer's Kit",
        "Healing Potion",
    ]
    assert ai_companion.equipment["gold"] == 75
    assert [item["name"] for item in ai_companion.equipment["gear"]] == ["Healing Potion"]
    assert not (unclaimed_character.condition_durations or {}).get("exhaustion_level")
    loot = session.game_state["loot_pool"]["items"][0]
    assert loot["status"] == "claimed"
    assert loot["claimed_by_character_id"] == ai_companion.id


async def test_user_cannot_start_singleplayer_session_with_another_users_character(
    client, db_session, sample_user, sample_module, sample_character,
):
    intruder = await _register(client, "session_character_intruder")

    response = await client.post(
        "/game/sessions",
        headers=_h(intruder["token"]),
        json={
            "module_id": sample_module.id,
            "player_character_id": sample_character.id,
            "companion_ids": [],
        },
    )
    assert response.status_code == 403


async def test_user_cannot_submit_action_to_another_users_singleplayer_session(
    client, sample_session,
):
    intruder = await _register(client, "action_intruder")

    response = await client.post(
        "/game/action",
        headers=_h(intruder["token"]),
        json={
            "session_id": sample_session.id,
            "action_text": "open the locked door",
        },
    )
    assert response.status_code == 403


async def test_user_cannot_attack_or_smite_in_another_users_singleplayer_combat(combat_smite_intent, combat_server_dice,
    client, db_session, sample_session, sample_character,
):
    intruder = await _register(client, "combat_action_intruder")

    sample_character.char_class = "Paladin"

    sample_character.level = max(2, sample_character.level)
    sample_character.spell_slots = {"1st": 1}
    sample_session.combat_active = True
    sample_session.game_state = {
        **(sample_session.game_state or {}),
        "enemies": [{
            "id": "skeleton-1",
            "name": "skeleton",
            "hp_current": 9,
            "max_hp": 9,
            "derived": {"hp_max": 9, "ac": 13, "ability_modifiers": {"dex": 1}},
        }],
    }
    flag_modified(sample_session, "game_state")
    combat = CombatState(
        id=str(uuid.uuid4()),
        session_id=sample_session.id,
        entity_positions={
            sample_character.id: {"x": 5, "y": 5},
            "skeleton-1": {"x": 6, "y": 5},
        },
        turn_order=[
            {"character_id": sample_character.id, "name": sample_character.name, "initiative": 16, "is_player": True, "is_enemy": False},
            {"character_id": "skeleton-1", "name": "skeleton", "initiative": 10, "is_player": False, "is_enemy": True},
        ],
        current_turn_index=0,
        round_number=1,
        turn_states={},
    )
    db_session.add(combat)
    await db_session.commit()

    attack = await client.post(
        f"/game/combat/{sample_session.id}/action",
        headers=_h(intruder["token"]),
        json={"action_text": "attack", "target_id": "skeleton-1"},
    )
    assert attack.status_code == 403

    combat_server_dice(damage=[4])
    smite = await client.post(
        f"/game/combat/{sample_session.id}/smite",
        headers=_h(intruder["token"]),
        json=await combat_smite_intent(sample_session.id, {'slot_level': 1, 'target_id': 'skeleton-1'}),
    )
    assert smite.status_code == 403

    await db_session.refresh(sample_character)
    assert sample_character.spell_slots["1st"] == 1


async def test_same_owner_cannot_mix_combat_actor_or_target_ids_between_sessions(
    combat_turn_intent,     combat_attack_intent, combat_server_dice, client, db_session, sample_module,
):
    owner = await _register(client, "same_owner_combat_boundary")
    session_a, char_a, _combat_a, _session_b, char_b = await _seed_two_owned_combats(
        db_session,
        user_id=owner["user_id"],
        module_id=sample_module.id,
    )
    headers = _h(owner["token"])

    skill_bar = await client.get(
        f"/game/combat/{session_a.id}/skill-bar",
        headers=headers,
        params={"entity_id": char_b.id},
    )
    assert skill_bar.status_code == 403

    condition = await client.post(
        f"/game/combat/{session_a.id}/condition/add",
        headers=headers,
        json={"entity_id": char_b.id, "condition": "poisoned", "is_enemy": False},
    )
    assert condition.status_code == 403

    combat_server_dice(d20=[15])
    attack_target = await client.post(
        f"/game/combat/{session_a.id}/attack-roll",
        headers=headers,
        json=await combat_attack_intent(session_a.id, {"entity_id": char_a.id, "target_id": char_b.id, "action_type": "melee"}),
    )
    assert attack_target.status_code == 403

    combat_server_dice(d20=[15])
    attack_actor = await client.post(
        f"/game/combat/{session_a.id}/attack-roll",
        headers=headers,
        json=await combat_attack_intent(session_a.id, {"entity_id": char_b.id, "target_id": "goblin-a", "action_type": "melee"}),
    )
    assert attack_actor.status_code == 403

    spell_target = await client.post(
        f"/game/combat/{session_a.id}/spell-roll",
        headers=headers,
        json=await combat_attack_intent(session_a.id, {"caster_id": char_a.id, "spell_name": "魔法飞弹", "spell_level": 1, "target_id": char_b.id}),
    )
    assert spell_target.status_code == 403

    spell_actor = await client.post(
        f"/game/combat/{session_a.id}/spell-roll",
        headers=headers,
        json=await combat_attack_intent(session_a.id, {"caster_id": char_b.id, "spell_name": "魔法飞弹", "spell_level": 1, "target_id": "goblin-a"}),
    )
    assert spell_actor.status_code == 403

    direct_spell = await client.post(
        f"/game/combat/{session_a.id}/spell",
        headers=headers,
        json=await combat_attack_intent(session_a.id, {"caster_id": char_a.id, "spell_name": "魔法飞弹", "spell_level": 1, "target_id": char_b.id}),
    )
    assert direct_spell.status_code == 403

    predict_target = await client.post(
        f"/game/combat/{session_a.id}/predict",
        headers=headers,
        json={"attacker_id": char_a.id, "target_id": char_b.id, "action_key": "atk"},
    )
    assert predict_target.status_code == 403

    predict_actor = await client.post(
        f"/game/combat/{session_a.id}/predict",
        headers=headers,
        json={"attacker_id": char_b.id, "target_id": "goblin-a", "action_key": "atk"},
    )
    assert predict_actor.status_code == 403

    grapple = await client.post(
        f"/game/combat/{session_a.id}/grapple-shove",
        headers=headers,
        json=await combat_turn_intent(session_a.id, {"action_type": "grapple", "target_id": char_b.id}),
    )
    assert grapple.status_code == 403

    maneuver = await client.post(
        f"/game/combat/{session_a.id}/maneuver",
        headers=headers,
        json={"maneuver_name": "trip", "target_id": char_b.id},
    )
    # Retired standalone hit maneuver rejects before resolving any target.
    assert maneuver.status_code == 400, maneuver.text

    await db_session.refresh(char_a)
    await db_session.refresh(char_b)
    assert char_a.spell_slots["1st"] == 1
    assert char_a.class_resources["superiority_dice_remaining"] == 1
    assert char_b.conditions in (None, [])


async def test_pending_combat_confirm_steps_reject_cross_session_targets(
    combat_server_dice, client, db_session, sample_module,
):
    owner = await _register(client, "same_owner_pending_boundary")
    session_a, char_a, combat_a, _session_b, char_b = await _seed_two_owned_combats(
        db_session,
        user_id=owner["user_id"],
        module_id=sample_module.id,
    )
    pending_attack_id = str(uuid.uuid4())
    pending_spell_id = str(uuid.uuid4())
    combat_a.turn_states = {
        char_a.id: {
            "attacks_made": 1,
            "pending_attack": {
                "pending_attack_id": pending_attack_id,
                "attacker_id": char_a.id,
                "target_id": char_b.id,
                "target_name": char_b.name,
                "target_is_enemy": False,
                "hit": True,
                "is_crit": False,
                "is_ranged": False,
                "hit_die": 8,
                "dmg_mod": 3,
                "attack_roll": {
                    "d20": 15,
                    "attack_bonus": 5,
                    "attack_total": 20,
                    "target_ac": 16,
                    "hit": True,
                    "is_crit": False,
                    "is_fumble": False,
                },
            },
            "pending_spell": {
                "pending_spell_id": pending_spell_id,
                "caster_id": char_a.id,
                "spell_name": "魔法飞弹",
                "spell_level": 1,
                "target_ids": [char_b.id],
                "is_cantrip": False,
                "is_aoe": False,
                "spell_type": "damage",
            },
        }
    }
    pending_spell = combat_a.turn_states[char_a.id].pop("pending_spell")
    await db_session.commit()

    headers = _h(owner["token"])
    combat_server_dice(damage=[4])
    damage = await client.post(
        f"/game/combat/{session_a.id}/damage-roll",
        headers=headers,
        json={"pending_attack_id": pending_attack_id},
    )
    assert damage.status_code == 403

    # Isolate the spell boundary: unfinished attacks intentionally block other
    # mutations now, so remove only this synthetic invalid pending attack.
    await db_session.refresh(combat_a)
    turn_states = {key: dict(value) for key, value in combat_a.turn_states.items()}
    turn_states[char_a.id].pop("pending_attack")
    turn_states[char_a.id]["pending_spell"] = pending_spell
    combat_a.turn_states = turn_states
    await db_session.commit()
    combat_server_dice(damage=[1, 1, 1])
    confirm = await client.post(
        f"/game/combat/{session_a.id}/spell-confirm",
        headers=headers,
        json={"pending_spell_id": pending_spell_id},
    )
    assert confirm.status_code == 403

    await db_session.refresh(char_a)
    await db_session.refresh(char_b)
    assert char_a.spell_slots["1st"] == 1
    assert char_b.hp_current == 18


async def test_multiplayer_session_delete_endpoint_does_not_bypass_room_lifecycle(
    client, db_session, sample_module,
):
    host = await _register(client, "delete_boundary_host")
    guest = await _register(client, "delete_boundary_guest")

    created = (await client.post(
        "/game/rooms/create",
        headers=_h(host["token"]),
        json={"module_id": sample_module.id, "save_name": "delete boundary", "max_players": 4},
    )).json()
    session_id = created["session_id"]
    join = await client.post(
        "/game/rooms/join",
        headers=_h(guest["token"]),
        json={"room_code": created["room_code"]},
    )
    assert join.status_code == 200, join.text

    response = await client.delete(
        f"/game/sessions/{session_id}",
        headers=_h(host["token"]),
    )
    assert response.status_code == 400

    session = await db_session.get(Session, session_id)
    assert session is not None
    assert session.is_multiplayer is True
    assert session.room_code == created["room_code"]

    members = await db_session.execute(
        select(SessionMember).where(SessionMember.session_id == session_id)
    )
    assert len(list(members.scalars().all())) == 2
