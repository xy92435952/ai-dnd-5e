"""One committed turn advance waits for a different actor's paid defense and CON."""
from copy import deepcopy
import json
import os
from pathlib import Path

import pytest

from services.combat_death_save_service import turn_token
from services.gameplay_domain import read_gameplay_state
from tests.integration.test_indomitable_hazards import hazard_battle, add_passenger, choice  # noqa: F401
from tests.integration.test_turn_start_indomitable_hazards import turn_hazard_battle  # noqa: F401
from tests.integration.test_banishment_return_hazards import stage, event
from tests.integration.test_hazard_absorb_return_158 import allow_absorb, window
from tests.integration.test_hazard_absorb_native_156 import dice_plan, absorb_choice, public_prompt
from tests.integration.test_hazard_absorb_counterspell_159 import (
    add_counter_pair, paid_window, counter_choice, safe_counter, assert_terminal_replays,
)

pytestmark = pytest.mark.integration


def capture(name, response):
    if folder := os.environ.get('B_NATIVE_ARTIFACT_DIR'):
        target = Path(folder)
        target.mkdir(parents=True, exist_ok=True)
        (target / f'{name}.json').write_bytes(response.content)


async def test_end_turn_return_counter_then_concentration_updates_all_original_receipts(
    client, db_session, turn_hazard_battle, monkeypatch,
):
    session, caster, ward, combat, headers, url = turn_hazard_battle
    await allow_absorb(db_session, ward, indomitable=2, concentration='Bless')
    url, headers, command = await stage(db_session, turn_hazard_battle, current=False, concentration=True)
    peer = await add_counter_pair(db_session, session, ward, combat)
    queues, calls = dice_plan(monkeypatch, d20=[1, 1, 20], damage=[6, 6])

    first = await client.post(url + '/end-turn', headers=headers, json=command)
    capture('first-turn-save', first)
    assert first.status_code == 200 and first.json()['pending_save'], first.text
    dex_prompt = await public_prompt(client, url, headers, ward, 'failed_saving_throw')
    assert dex_prompt['save_result']['ability'] == 'dex'
    decline = choice(ward, combat, dex_prompt, 'decline')
    chosen = await client.post(url + '/reaction', headers=headers, json=decline)
    assert chosen.status_code == 200, chosen.text
    absorb = absorb_choice(ward, combat, await window(client, url, headers, ward))
    counter = await paid_window(client, db_session, session, ward, peer, combat, headers, url,
        absorb, ('/end-turn', command))
    capture('paid-counter-get', await client.get(url, headers=headers))
    token = turn_token(combat)
    assert combat.turn_order[combat.current_turn_index]['character_id'] == 'enemy' != ward.id
    original = deepcopy(event(combat, ward))
    assert original['hazard_wait'] == counter['instant_spell_id']
    assert original['hazard_wait'] != counter['pending_reaction_id']
    replay_turn = await client.post(url + '/end-turn', headers=headers, json=command)
    capture('paid-original-turn', replay_turn)
    assert replay_turn.status_code == 200, replay_turn.text
    assert replay_turn.json()['pending_damage'] and replay_turn.json()['pending_counterspell']
    assert replay_turn.json()['pending_save'] is False
    assert replay_turn.json()['turn_start_hazard']['pending_reaction_id'] == counter['instant_spell_id']
    safe_counter(replay_turn.json())

    answer = counter_choice(peer, combat, counter, 'counterspell', spell_slot_level=3)
    con_wait = await client.post(url + '/reaction', headers=headers, json=answer)
    capture('counter-final-concentration-wait', con_wait)
    assert con_wait.status_code == 200 and con_wait.json()['pending_save'], con_wait.text
    assert not con_wait.json().get('pending_counterspell') and not con_wait.json().get('pending_damage')
    con_prompt = await public_prompt(client, url, headers, ward, 'failed_saving_throw')
    assert con_prompt['save_result']['ability'] == 'con'
    for obj in (session, ward, peer, combat):
        await db_session.refresh(obj)
    assert ward.hp_current == 54 and ward.spell_slots == {'1st': 2, '3rd': 0}
    assert peer.spell_slots == {'3rd': 0} and ward.class_resources['indomitable_remaining'] == 2
    assert turn_token(combat) == token and event(combat, ward)['id'] == original['id']
    assert event(combat, ward)['hazard_wait'] == con_prompt['pending_reaction_id']
    con_answer = choice(ward, combat, con_prompt, 'indomitable')
    done = await client.post(url + '/reaction', headers=headers, json=con_answer)
    capture('final-concentration', done)
    assert done.status_code == 200 and not done.json().get('pending_save'), done.text
    safe_counter(done.json())
    for obj in (session, ward, peer, combat):
        await db_session.refresh(obj)
    assert ward.hp_current == 54 and ward.concentration == 'Bless'
    assert ward.class_resources['indomitable_remaining'] == 1
    assert ward.class_resources['absorb_elements']['damage_dice'] == '3d6'
    assert ward.spell_slots == {'1st': 2, '3rd': 0} and peer.spell_slots == {'3rd': 0}
    assert turn_token(combat) == token and event(combat, ward)['id'] == original['id']
    assert event(combat, ward)['status'] == 'complete' and 'hazard_wait' not in event(combat, ward)
    assert event(combat, ward)['hazard_result']['rolled_damage'] == 12
    assert event(combat, ward)['hazard_result']['final_damage'] == 6
    assert not read_gameplay_state(session).adjudication.instant_counter_windows
    assert not any(queues.values()) and len(calls) == 5
    commands = [('/end-turn', command), ('/reaction', decline), ('/reaction', absorb),
        ('/reaction', answer), ('/reaction', con_answer)]
    await assert_terminal_replays(client, db_session, session, ward, peer, combat, headers, url, commands)
    final_turn = await client.post(url + '/end-turn', headers=headers, json=command)
    capture('final-original-turn', final_turn)
    assert final_turn.json()['turn_start_hazard']['return_hazards'][0]['hp_after'] == 54
    assert len(calls) == 5
    if folder := os.environ.get('B_NATIVE_ARTIFACT_DIR'):
        (Path(folder) / 'commands-and-dice.json').write_text(json.dumps({
            'commands': commands, 'dice': calls}, ensure_ascii=False, indent=2), encoding='utf-8')
