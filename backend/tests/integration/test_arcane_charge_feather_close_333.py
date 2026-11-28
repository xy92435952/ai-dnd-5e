"""Ending combat closes the paid Arcane Charge Feather Fall receipts."""

from copy import deepcopy

import pytest

from services.arcane_charge_fall_service import charge_fall_frame
from services.instant_counterspell_service import windows
from services.long_casting_clock_service import finish_combat_clock
from tests.integration.test_arcane_charge_feather_fall_177 import (
    FEATURE, issue, native_charge, persisted, reaction, replay, snapshot, surge_then_charge_command,
    upload_env,  # noqa: F401
)


@pytest.mark.integration
@pytest.mark.parametrize('native_charge', ['counter-counter'], indirect=True)
async def test_paid_charge_feather_fall_replays_a_closed_feature_and_reaction(client, db_session, native_charge):
    battle = native_charge
    original = await surge_then_charge_command(client, db_session, battle)
    original_rolls = list(battle.rolls)
    started = await issue(client, battle, 'charge-with-fall', FEATURE, battle.host, original)
    assert started['pending_damage']
    view = await snapshot(client, battle, 'fall-caster-view', battle.guest)
    prompt = view['turn_states'][battle.rescuer.id]['pending_attack_reaction']
    cast = reaction(battle, battle.rescuer.id, prompt, 'feather_fall', target=battle.knight.id)
    waiting = await issue(client, battle, 'pay-feather-fall', '/reaction', battle.guest, cast)
    await persisted(db_session, battle)
    window, = windows(battle.session).values()
    enemy_id = battle.enemies['Enemy wizard']
    assert waiting['pending_counterspell'] and window.stack[-1].caster_id == enemy_id
    assert window.reactor_id == battle.backup.id and battle.rolls == original_rolls
    assert battle.rescuer.spell_slots == {'1st': 1} and battle.backup.spell_slots == {'3rd': 1}

    await finish_combat_clock(db_session, battle.session, battle.combat)
    assert charge_fall_frame(battle.combat, battle.knight.id) is None
    await db_session.delete(battle.combat)
    await db_session.commit()
    await db_session.refresh(battle.session)
    assert not battle.session.combat_active and not windows(battle.session)
    stored = deepcopy(battle.session.game_state)
    final_feature = await replay(client, battle, 'closed-charge-exact', FEATURE, battle.host, original)
    final_reaction = await replay(client, battle, 'closed-fall-exact', '/reaction', battle.guest, cast)
    assert await replay(client, battle, 'closed-charge-steady', FEATURE, battle.host, original) == final_feature
    assert await replay(client, battle, 'closed-fall-steady', '/reaction', battle.guest, cast) == final_reaction

    assert final_feature['special_action']['hazard_result']['cancelled'] and final_reaction['cancelled']
    assert final_feature['actor_state']['position'] == battle.arrival
    assert final_reaction['reaction_effect']['outcome'] == 'cancelled'
    assert final_reaction['reaction_effect']['feather_fall_descents'] == []
    for kind, response in (('charge', final_feature), ('feather fall', final_reaction)):
        assert response['combat_over'] and response['combat'] is None, kind
        assert not any(response.get(key) for key in ('pending_save', 'pending_counterspell',
            'pending_damage', 'pending_defense', 'reaction_prompt')), kind
    await db_session.refresh(battle.session)
    assert battle.session.game_state == stored and battle.rolls == original_rolls
    assert battle.knight.hp_current == 60 and battle.knight.class_resources['action_surge_remaining'] == 0
    assert battle.rescuer.spell_slots == {'1st': 1} and battle.backup.spell_slots == {'3rd': 1}
    enemy = next(row for row in battle.session.game_state['enemies'] if row['id'] == enemy_id)
    assert enemy['spell_slots']['3rd'] == 0
