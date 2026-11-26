"""Arcane Charge admission and its continuation accept the same saved roster."""
import pytest

from tests.integration.test_arcane_charge_feather_fall_177 import (
    FEATURE, issue, native_charge, persisted, reaction, replay, snapshot, surge_then_charge_command, upload_env,  # noqa: F401
)


@pytest.mark.integration
@pytest.mark.parametrize('native_charge', ['decline'], indirect=True)
async def test_charge_fall_resumes_for_legacy_primary_without_session_fk(client, db_session, native_charge):
    b = native_charge
    assert b.session.player_character_id == b.knight.id
    b.knight.session_id = None
    await db_session.commit()
    command = await surge_then_charge_command(client, db_session, b)
    waiting = await issue(client, b, 'legacy-roster-charge', FEATURE, b.host, command)
    assert waiting['pending_damage']
    owner = await snapshot(client, b, 'legacy-roster-caster', b.guest)
    prompt = owner['turn_states'][b.rescuer.id]['pending_attack_reaction']
    decision = reaction(b, b.rescuer.id, prompt, 'decline', target=b.knight.id)
    child = await issue(client, b, 'legacy-roster-fall', '/reaction', b.guest, decision)
    assert child['target_state']['hp_current'] == 53
    assert child['target_state']['position']['z'] == 0
    terminal = await persisted(db_session, b)
    parent = await replay(client, b, 'legacy-roster-feature-replay', FEATURE, b.host, command)
    assert parent['special_action']['hazard_result']['final_damage'] == 7
    assert await replay(client, b, 'legacy-roster-fall-replay', '/reaction', b.guest, decision) == child
    assert await persisted(db_session, b) == terminal
