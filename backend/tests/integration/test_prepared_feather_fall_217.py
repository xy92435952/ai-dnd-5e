"""A Wizard's real, confirmed preparation controls a combat Feather Fall."""

from uuid import uuid4

import pytest

from services.character_preparation_service import grant_preparation
from services.combat_death_save_service import turn_token
from services.gameplay_domain import read_gameplay_state, write_gameplay_state
from services.spell_reference_service import PREPARED_SPELLS_CONFIRMED
from tests.integration.test_combat_feather_fall_169 import authored_combat_drop, upload_env  # noqa: F401
from tests.integration.test_ready_enemy_weapon_shield_counters_189 import request


@pytest.mark.integration
@pytest.mark.parametrize('mode,prepared,offered', [
    ('empty', [], False),
    ('another-spell', ['Mage Armor'], False),
    ('feather-fall', ['Feather Fall'], True),
    ('legacy', [], True),
])
async def test_actual_authored_drop_uses_wizard_preparation(
        client, db_session, authored_combat_drop, mode, prepared, offered):
    session, actor, combat, headers, _, rolls = authored_combat_drop
    await db_session.refresh(session)
    actor.known_spells = ['Feather Fall', 'Mage Armor']
    actor.prepared_spells = []
    if mode != 'legacy':
        # Set up the same post-long-rest preparation window as the Shield
        # regression, before any fall or combat action is made.
        session.combat_active = False
        state = read_gameplay_state(session)
        grant_preparation(state, actor, 'long_rest')
        write_gameplay_state(session, state)
    await db_session.commit()
    if mode != 'legacy':
        path = f'/characters/{actor.id}/prepared-spells'
        update = {'prepared_spells': prepared, 'request_id': str(uuid4()),
                  'expected_session_revision': session.session_revision}
        response = await client.patch(path, headers=headers, json=update)
        assert response.status_code == 200, response.text
        assert response.json()['prepared_spells'] == prepared
        replay = await client.patch(path, headers=headers, json=update)
        assert replay.status_code == 200 and replay.json() == response.json()
        await db_session.refresh(session)
        await db_session.refresh(actor)
        assert (actor.class_resources or {}).get(PREPARED_SPELLS_CONFIRMED) is True
        session.combat_active = True
        await db_session.commit()
    else:
        assert (actor.class_resources or {}).get(PREPARED_SPELLS_CONFIRMED) is not True

    url = f'/game/combat/{session.id}'
    move = {'entity_id': actor.id, 'to_x': 2, 'to_y': 1, 'request_id': str(uuid4()),
            'combat_id': combat.id, 'expected_turn_token': turn_token(combat)}
    result = await request(client, f'wizard-feather-{mode}-move', url + '/move', headers, move)
    await db_session.refresh(actor)
    await db_session.refresh(combat)
    assert bool(result.get('pending_movement')) is offered, result
    assert actor.spell_slots == {'1st': 2}
    if offered:
        prompt = result['reaction_prompt']
        assert prompt['trigger'] == 'fall_damage'
        assert any(choice['type'] == 'feather_fall' for choice in prompt['available_reactions'])
        assert actor.hp_current == 30 and combat.entity_positions[actor.id]['z'] == 20
        decision = {'character_id': actor.id, 'combat_id': combat.id,
            'pending_reaction_id': prompt['pending_reaction_id'], 'reaction_type': 'feather_fall'}
        resolved = await request(client, f'wizard-feather-{mode}-cast', url + '/reaction', headers, decision)
        assert not resolved.get('pending_movement')
        repeat = await request(client, f'wizard-feather-{mode}-cast-replay', url + '/reaction', headers, decision)
        assert repeat == resolved
    else:
        assert not result.get('reaction_prompt')
        repeat = await request(client, f'wizard-feather-{mode}-move-replay', url + '/move', headers, move)
        assert repeat == result

    await db_session.refresh(actor)
    await db_session.refresh(combat)
    assert actor.known_spells == ['Feather Fall', 'Mage Armor'] and actor.prepared_spells == prepared
    assert actor.spell_slots == {'1st': 1 if offered else 2}
    assert combat.entity_positions[actor.id] == {'x': 2, 'y': 1, 'z': 20 if offered else 0}
    assert bool(combat.turn_states[actor.id].get('reaction_used')) is offered
    assert actor.hp_current == (30 if offered else 23) and ('prone' in actor.conditions) is not offered
    assert rolls == [(20, 18), (20, 1)] + ([] if offered else [(6, 3), (6, 4)])
