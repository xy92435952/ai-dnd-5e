"""Exercise the real JWT boundary, including rejected requests' persisted state."""
from copy import deepcopy

import pytest
from sqlalchemy import func, select

from api.auth import create_token
from models import CombatState, GameLog, SessionMember


ENDPOINTS = [
    ("action", {"action_text": "冲刺"}),
    ("class-feature", {"feature_name": "second_wind"}),
    ("grapple-shove", {"action_type": "grapple", "target_id": "enemy"}),
    ("grapple-escape", {}),
    ("reaction", {"reaction_type": "decline"}),
]


@pytest.mark.integration
@pytest.mark.parametrize("endpoint,payload", ENDPOINTS)
@pytest.mark.parametrize("multiplayer", [False, True], ids=["solo", "room"])
@pytest.mark.parametrize("identity,status", [
    ("anonymous", 401), ("invalid", 401), ("outsider", 403),
])
async def test_combat_writes_reject_unauthorized_without_mutation(
    client, db_session, sample_session, sample_character, sample_user, combat_turn_intent,
    endpoint, payload, multiplayer, identity, status,
):
    sample_session.combat_active = True
    sample_session.is_multiplayer = multiplayer
    if multiplayer:
        db_session.add(SessionMember(
            session_id=sample_session.id, user_id=sample_user.id,
            character_id=sample_character.id, role="host",
        ))
    combat = CombatState(
        session_id=sample_session.id,
        turn_order=[{"character_id": sample_character.id, "is_player": True}],
        turn_states={},
    )
    db_session.add(combat)
    await db_session.commit()
    before_game = deepcopy(sample_session.game_state)
    before_hp = sample_character.hp_current
    before_resources = deepcopy(sample_character.class_resources)
    headers = {}
    if identity == "invalid":
        headers["Authorization"] = "Bearer invalid-token"
    elif identity == "outsider":
        headers["Authorization"] = f"Bearer {create_token('outsider', 'outsider')}"

    if endpoint == "reaction":
        # Exercise authorization with the current, structurally valid command schema.
        payload = {**payload, "character_id": sample_character.id,
                   "combat_id": str(combat.id), "pending_reaction_id": "unavailable-trigger"}
    if endpoint in {"grapple-shove", "grapple-escape"}:
        payload = await combat_turn_intent(sample_session.id, payload)

    response = await client.post(
        f"/game/combat/{sample_session.id}/{endpoint}", json=payload, headers=headers,
    )

    assert response.status_code == status, response.text
    await db_session.refresh(sample_session)
    await db_session.refresh(sample_character)
    await db_session.refresh(combat)
    assert sample_session.session_revision == sample_session.combat_revision == 0
    assert sample_session.game_state == before_game
    assert sample_character.hp_current == before_hp
    assert sample_character.class_resources == before_resources
    assert combat.turn_states == {}
    assert await db_session.scalar(select(func.count()).select_from(GameLog)) == 0


@pytest.mark.integration
@pytest.mark.parametrize("multiplayer", [False, True], ids=["solo", "room"])
async def test_owner_can_dash_and_persist_action(
    client, db_session, sample_session, sample_character, sample_user, multiplayer,
):
    sample_session.combat_active = True
    sample_session.is_multiplayer = multiplayer
    if multiplayer:
        db_session.add(SessionMember(
            session_id=sample_session.id, user_id=sample_user.id,
            character_id=sample_character.id, role="host",
        ))
    combat = CombatState(
        session_id=sample_session.id,
        turn_order=[{"character_id": sample_character.id, "is_player": True}],
        turn_states={},
    )
    db_session.add(combat)
    await db_session.commit()
    token = create_token(sample_user.id, sample_user.username)

    response = await client.post(
        f"/game/combat/{sample_session.id}/action",
        json={"action_text": "冲刺"}, headers={"Authorization": f"Bearer {token}"},
    )

    assert response.status_code == 200, response.text
    await db_session.refresh(combat)
    await db_session.refresh(sample_session)
    assert combat.turn_states[sample_character.id]["action_used"] is True
    assert sample_session.combat_revision == 1
