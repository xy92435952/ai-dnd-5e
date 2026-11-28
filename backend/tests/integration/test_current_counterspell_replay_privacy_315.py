"""An ordinary Counterspell receipt only carries choices from its own cast."""
from uuid import uuid4

import pytest

from services.character_control_service import set_character_control
from services.combat_command_service import combat_receipt
from services.combat_death_save_service import turn_token
from services.combat_turn_state_service import save_turn_state
from tests.integration.test_authoritative_combat_spells import spell_battle  # noqa: F401
from tests.integration.test_instant_counterspell import counter_battle, start  # noqa: F401
from tests.integration.test_long_casting_counterspell import choice, prompt, react
from tests.integration.test_mending_targets import companion


pytestmark = pytest.mark.integration


async def test_earlier_linked_reaction_receipt_does_not_adopt_unrelated_current_prompt(
        client, db_session, counter_battle):
    session, caster, combat, headers, body = counter_battle
    peer = await companion(db_session, session, caster)
    peer.char_class, peer.level = 'Wizard', 7
    peer.known_spells = peer.prepared_spells = ['Counterspell']
    peer.spell_slots = {'3rd': 2}
    caster.known_spells = caster.prepared_spells = ['Magic Missile']
    session.game_state = {**session.game_state, 'companion_ids': [peer.id],
        'enemies': [{**session.game_state['enemies'][0], 'known_spells': [], 'prepared_spells': []}]}
    set_character_control(session, peer, user_id=session.user_id)
    combat.entity_positions = {**combat.entity_positions, peer.id: {'x': 5, 'y': 6}}
    await db_session.commit()

    first, _, _ = await start(client, counter_battle)
    assert first['pending_save']
    first_prompt = await prompt(client, session, peer, headers)
    first_choice = choice(peer, combat, first_prompt, 'counterspell', spell_slot_level=3)
    settled = await react(client, session, headers, first_choice)
    assert not settled['pending_save'] and settled['damage'] == 0
    await db_session.refresh(session)
    receipt = combat_receipt(session, f"reaction:{first_choice['pending_reaction_id']}")
    assert receipt.follow_spell_receipt
    await db_session.refresh(combat)
    await db_session.refresh(peer)
    assert peer.spell_slots == {'3rd': 1}

    combat.round_number += 1
    save_turn_state(combat, caster.id, {})
    save_turn_state(combat, peer.id, {})
    await db_session.commit()
    body.update(request_id=str(uuid4()), expected_turn_token=turn_token(combat))
    second, _, _ = await start(client, counter_battle)
    assert second['pending_save']
    live = await prompt(client, session, peer, headers)
    assert live['instant_spell_id'] != first_prompt['instant_spell_id']
    replay = await react(client, session, headers, first_choice)
    assert not replay['pending_save'] and replay['damage'] == 0
    assert live['pending_reaction_id'] not in repr(replay)
    assert (replay.get('turn_state') or {}).get('pending_spell_reaction') is None
    assert await prompt(client, session, peer, headers) == live

    second_choice = choice(peer, combat, live, 'counterspell', spell_slot_level=3)
    resolved = await react(client, session, headers, second_choice)
    assert not resolved['pending_save'] and resolved['damage'] == 0
    await db_session.refresh(peer)
    assert peer.spell_slots == {'3rd': 0}
