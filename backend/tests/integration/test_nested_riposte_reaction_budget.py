"""Ready/Commander's attackers have already spent the reaction before Riposte."""
from copy import deepcopy

import pytest

from tests.integration.test_riposte_protection import prepare, cross_ready, incoming_battle  # noqa: F401
from tests.integration.test_commanders_protection import choice

pytestmark = pytest.mark.integration


@pytest.mark.parametrize('parent', ['move', 'command'])
@pytest.mark.parametrize('racial', [False, True])
async def test_nested_riposte_cannot_grant_another_reaction(client, db_session, cross_ready,
        combat_server_dice, parent, racial):
    session, hero, target, combat, body, host, guest = cross_ready
    url, original, riposte, guard = await prepare(client, db_session, cross_ready,
        combat_server_dice, parent=parent)
    await db_session.refresh(target)
    target.race, target.level = 'Tiefling', 5
    target.known_spells = ['Shield', 'Absorb Elements', 'Hellish Rebuke']
    target.spell_slots = {'1st': 2, '2nd': 2}
    await db_session.commit()
    started = await client.post(url+'/reaction', headers=host, json=riposte)
    assert started.status_code == 200, started.text
    pending = (await client.get(url, headers=guest)).json()['turn_states'][guard.id]['pending_protection']
    answer = choice(guard, combat, pending)
    combat_server_dice(d20=[15, 15], damage=[4, 3])
    done = await client.post(url+'/reaction', headers=guest, json=answer)
    assert done.status_code == 200 and not done.json()['pending_save'], done.text
    await db_session.refresh(combat)
    await db_session.refresh(target)
    assert combat.turn_states[target.id]['reaction_used']
    assert not combat.turn_states[target.id].get('pending_attack_reaction')
    assert not combat.turn_states[target.id].get('pending_spell_reaction')
    resources, hp = deepcopy(target.class_resources), target.hp_current
    fake = {'character_id': target.id, 'combat_id': combat.id, 'pending_reaction_id': 'spent-'+riposte['pending_reaction_id'],
        'reaction_type': 'hellish_rebuke', 'target_id': hero.id, 'spell_slot_level': 2 if racial else 1}
    if racial: fake['rebuke_source'] = 'infernal_legacy'
    rejected = await client.post(url+'/reaction', headers=guest, json=fake)
    assert rejected.status_code in {400, 409}, rejected.text
    await db_session.refresh(target)
    assert target.hp_current == hp and target.class_resources == resources
    assert target.spell_slots == {'1st': 2, '2nd': 2}
    for request, headers in ((riposte, host), (answer, guest)):
        replay = await client.post(url+'/reaction', headers=headers, json=request)
        assert replay.status_code == 200 and not replay.json()['pending_save'], replay.text
    requests = [('/move', body, host)] if parent == 'move' else [
        ('/maneuver', original['body'], host), ('/reaction', original['attack'], guest)]
    for endpoint, request, headers in requests:
        result = await client.post(url+endpoint, headers=headers, json=request)
        assert result.status_code == 200 and not result.json().get('pending_save') and not result.json().get('pending_movement'), result.text
