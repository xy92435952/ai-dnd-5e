"""Spell commands persist server outcomes and resume without a second cost."""
import asyncio
from uuid import uuid4

import pytest

from api.auth import create_token
from models import CombatState

pytestmark = pytest.mark.integration


@pytest.fixture
async def spell_battle(db_session, sample_session, sample_character, sample_user, combat_server_dice):
    sample_session.combat_active = True
    sample_session.game_state = {**sample_session.game_state, "enemies": [{
        "id": "target", "name": "Target", "hp_current": 100, "derived": {"hp_max": 100, "ac": 10}}]}
    sample_character.char_class = "Wizard"
    sample_character.spell_slots = {"1st": 3}
    combat = CombatState(session_id=sample_session.id, round_number=1, current_turn_index=0,
        turn_order=[{"character_id": sample_character.id, "is_player": True}, {"character_id": "target", "is_enemy": True}],
        entity_positions={sample_character.id: {"x": 5, "y": 5}, "target": {"x": 6, "y": 5}}, turn_states={})
    db_session.add(combat)
    await db_session.commit()
    combat_server_dice(d20=[15], damage=[3])
    headers = {"Authorization": f"Bearer {create_token(sample_user.id, sample_user.username)}"}
    body = {"caster_id": sample_character.id, "target_ids": ["target"], "spell_name": "魔法飞弹", "spell_level": 1,
        "combat_id": combat.id, "expected_turn_token": f"1:0:{sample_character.id}", "request_id": str(uuid4())}
    return sample_session, sample_character, combat, headers, body


async def test_prepare_confirm_concurrent_retry_costs_once(client, db_session, spell_battle):
    session, caster, combat, headers, body = spell_battle
    url = f"/game/combat/{session.id}"
    a, b = await asyncio.gather(*(client.post(url + "/spell-roll", headers=headers, json=body) for _ in range(2)))
    assert a.status_code == b.status_code == 200, (a.text, b.text)
    assert a.json() == b.json()
    await db_session.refresh(caster)
    await db_session.refresh(session)
    assert caster.spell_slots == {"1st": 3}
    assert session.game_state["enemies"][0]["hp_current"] == 100
    snapshot = await client.get(url, headers=headers)
    assert snapshot.json()["turn_states"][caster.id]["pending_spell"]["combat_id"] == combat.id
    payload = {"pending_spell_id": a.json()["pending_spell_id"]}
    c, d = await asyncio.gather(*(client.post(url + "/spell-confirm", headers=headers, json=payload) for _ in range(2)))
    assert c.status_code == d.status_code == 200, (c.text, d.text)
    assert c.json() == d.json()
    await db_session.refresh(caster)
    await db_session.refresh(session)
    assert caster.spell_slots == {"1st": 2}
    assert session.game_state["enemies"][0]["hp_current"] == 100 - c.json()["damage"]
    assert session.combat_revision == 2


async def test_pending_spell_blocks_overwrite_and_turn_advance(combat_turn_intent, client, spell_battle):
    session, _, _, headers, body = spell_battle
    url = f"/game/combat/{session.id}"
    first = await client.post(url + "/spell-roll", headers=headers, json=body)
    assert first.status_code == 200, first.text
    for route, payload in [("spell-roll", {**body, "request_id": str(uuid4())}), ("end-turn", await combat_turn_intent(session.id)),
                           ("ai-turn", {}), ("action", {"action_text": "dodge"}),
                           ("move", {"entity_id": body["caster_id"], "to_x": 4, "to_y": 5})]:
        response = await client.post(url + "/" + route, headers=headers, json=payload)
        assert response.status_code == 409, (route, response.text)
    narrative = await client.post("/game/action", headers=headers, json={"session_id": session.id, "action_text": "attack"})
    assert narrative.status_code == 409


@pytest.mark.parametrize("field", ["d20_value", "second_d20_value"])
async def test_spell_rejects_client_dice(client, spell_battle, field):
    session, _, _, headers, body = spell_battle
    result = await client.post(f"/game/combat/{session.id}/spell-roll", headers=headers, json={**body, field: 20})
    assert result.status_code == 422


async def test_spell_confirmation_rejects_client_damage_and_stale_battle(client, spell_battle):
    session, _, _, headers, body = spell_battle
    url = f"/game/combat/{session.id}"
    stale = await client.post(url + "/spell-roll", headers=headers, json={**body, "combat_id": "previous"})
    assert stale.status_code == 409
    prepared = await client.post(url + "/spell-roll", headers=headers, json=body)
    assert prepared.status_code == 200, prepared.text
    forged = await client.post(url + "/spell-confirm", headers=headers,
        json={"pending_spell_id": prepared.json()["pending_spell_id"], "damage_values": [99]})
    assert forged.status_code == 422


async def test_direct_spell_reuses_both_receipts(client, db_session, spell_battle):
    session, caster, _, headers, body = spell_battle
    url = f"/game/combat/{session.id}/spell"
    first = await client.post(url, headers=headers, json=body)
    assert first.status_code == 200, first.text
    retry = await client.post(url, headers=headers, json=body)
    assert retry.status_code == 200 and retry.json() == first.json()
    await db_session.refresh(caster)
    assert caster.spell_slots == {"1st": 2}


async def test_winning_spell_receipt_survives_combat_cleanup(client, db_session, spell_battle):
    session, caster, _, headers, body = spell_battle
    session.game_state = {**session.game_state, "enemies": [{
        "id": "target", "name": "Target", "hp_current": 1, "derived": {"hp_max": 1, "ac": 10}}]}
    await db_session.commit()
    url = f"/game/combat/{session.id}"
    prepared = await client.post(url + "/spell-roll", headers=headers, json=body)
    assert prepared.status_code == 200, prepared.text
    payload = {"pending_spell_id": prepared.json()["pending_spell_id"]}
    result = await client.post(url + "/spell-confirm", headers=headers, json=payload)
    assert result.status_code == 200 and result.json()["combat_over"], result.text
    replay = await client.post(url + "/spell-confirm", headers=headers, json=payload)
    assert replay.status_code == 200 and replay.json() == result.json()
    await db_session.refresh(caster)
    await db_session.refresh(session)
    assert caster.spell_slots == {"1st": 2} and not session.combat_active


async def test_spell_receipts_cannot_be_reused_for_a_different_intent(client, spell_battle):
    session, _, _, headers, body = spell_battle
    url = f"/game/combat/{session.id}"
    prepared = await client.post(url + "/spell-roll", headers=headers, json=body)
    assert prepared.status_code == 200, prepared.text
    changed = await client.post(url + "/spell-roll", headers=headers, json={**body, "spell_level": 2})
    assert changed.status_code == 409
    payload = {"pending_spell_id": prepared.json()["pending_spell_id"]}
    confirmed = await client.post(url + "/spell-confirm", headers=headers, json=payload)
    assert confirmed.status_code == 200, confirmed.text
    changed = await client.post(url + "/spell-confirm", headers=headers,
        json={**payload, "use_bardic_inspiration": True, "bardic_target_id": body["caster_id"]})
    assert changed.status_code == 409
