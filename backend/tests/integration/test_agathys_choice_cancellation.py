"""A paid pool decision cannot leave a blocking orphan after its cast cancels."""
from copy import deepcopy

import pytest

from tests.integration.test_agathys_pool_choice import agathys_offer, spell_battle  # noqa: F401

pytestmark = pytest.mark.integration


@pytest.mark.parametrize('route', ['direct', 'confirm'])
async def test_saved_absent_caster_can_close_paid_choice_without_changing_its_old_pool(
        client, db_session, spell_battle, route):
    session, caster, combat, headers, _ = spell_battle
    offered, endpoint, cast_request, _ = await agathys_offer(
        client, db_session, spell_battle, previous=5, route=route)
    prompt = offered.json()['reaction_prompt']
    await db_session.refresh(caster)
    # Trusted persisted absence, not a new cast or client-selected position.
    caster.class_resources = {**caster.class_resources, 'banishment': {
        'combat_id': str(combat.id), 'cast_id': 'saved-away-cast', 'status': 'active'}}
    await db_session.commit()
    old = deepcopy((caster.class_resources, caster.conditions, caster.condition_durations))
    answer = {'character_id': caster.id, 'target_id': caster.id, 'combat_id': str(combat.id),
        'pending_reaction_id': prompt['pending_reaction_id'], 'reaction_type': 'decline'}
    url = f'/game/combat/{session.id}'
    response = await client.post(url + '/reaction', headers=headers, json=answer)
    assert response.status_code == 200, response.text
    assert response.json()['dice_detail']['cancelled']
    await db_session.refresh(caster)
    await db_session.refresh(combat)
    assert caster.spell_slots == {'1st': 2}
    assert combat.turn_states[caster.id]['action_used'] is True
    assert combat.turn_states[caster.id]['reaction_used'] is True
    assert (caster.class_resources, caster.conditions, caster.condition_durations) == old
    assert not combat.turn_states[caster.id].get('pending_spell')
    assert not combat.turn_states[caster.id].get('pending_temporary_hp_choice')
    assert not combat.turn_states[caster.id].get('pending_temporary_hp_resolution')
    snapshot = await client.get(url, headers=headers)
    assert snapshot.status_code == 200 and not snapshot.json()['reaction_pending'], snapshot.text
    revision = snapshot.json()['combat_revision']
    repeated = await client.post(url + '/reaction', headers=headers, json=answer)
    assert repeated.status_code == 200 and repeated.json() == response.json(), repeated.text
    original = await client.post(url + endpoint, headers=headers, json=cast_request)
    assert original.status_code == 200 and original.json()['dice_detail']['cancelled'], original.text
    await db_session.refresh(caster)
    await db_session.refresh(session)
    assert caster.spell_slots == {'1st': 2} and session.combat_revision == revision
