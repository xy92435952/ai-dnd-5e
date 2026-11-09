"""The current AI driver can cast for its Character using the existing HP default.

Agathys is not an autonomous AI candidate; these are paid ordinary spell APIs,
not a mocked out-of-catalog AI decision or a new enemy spell executor.
"""
from copy import deepcopy

import pytest

from services.character_control_service import set_character_control
from tests.integration.test_agathys_pool_choice import agathys_offer, spell_battle  # noqa: F401

pytestmark = pytest.mark.integration


@pytest.mark.parametrize('route', ['direct', 'confirm'])
@pytest.mark.parametrize('previous', [3, 5, 20])
async def test_ai_controlled_character_uses_its_existing_automatic_agathys_policy(
        client, db_session, spell_battle, route, previous):
    session, caster, combat, headers, _ = spell_battle
    set_character_control(session, caster, user_id=None)
    await db_session.commit()
    response, endpoint, request, old = await agathys_offer(
        client, db_session, spell_battle, previous=previous, route=route)
    assert response.status_code == 200 and not response.json().get('pending_save'), response.text
    assert response.json().get('reaction_prompt') is None
    for row in (caster, combat, session):
        await db_session.refresh(row)
    assert caster.spell_slots == {'1st': 2}
    assert combat.turn_states[caster.id]['action_used'] is True
    assert combat.turn_states[caster.id]['reaction_used'] is True
    assert not combat.turn_states[caster.id].get('pending_temporary_hp_choice')
    assert not combat.turn_states[caster.id].get('pending_temporary_hp_resolution')
    assert not combat.turn_states[caster.id].get('pending_spell')
    if previous > 5:
        assert (caster.class_resources, caster.conditions, caster.condition_durations) == old
    else:
        assert caster.class_resources['temporary_hp'] == 5
        assert caster.class_resources['temporary_hp_source'] == 'armor_of_agathys'
        assert caster.class_resources['armor_of_agathys_damage'] == 5
        assert caster.class_resources['armor_of_agathys_spell_level'] == 1
        assert caster.condition_durations['armor_of_agathys'] == 600
    saved = deepcopy((caster.class_resources, caster.condition_durations, caster.spell_slots,
        combat.turn_states, session.combat_revision))
    replay = await client.post(f'/game/combat/{session.id}' + endpoint, headers=headers, json=request)
    assert replay.status_code == 200 and replay.json() == response.json(), replay.text
    for row in (caster, combat, session):
        await db_session.refresh(row)
    assert (caster.class_resources, caster.condition_durations, caster.spell_slots,
        combat.turn_states, session.combat_revision) == saved
