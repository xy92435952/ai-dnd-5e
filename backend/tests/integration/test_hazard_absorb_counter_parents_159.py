"""Movement-free and forced parents use the same paid environmental cast."""
from copy import deepcopy
from unittest.mock import AsyncMock

import pytest

from services.gameplay_domain import read_gameplay_state
from tests.integration.test_arcane_charge_indomitable import charge_battle  # noqa: F401
from tests.integration.test_authoritative_combat_spells import spell_battle  # noqa: F401
from tests.integration.test_burning_hands_area_147 import burning_battle  # noqa: F401
from tests.integration.test_fighter_advanced_endpoints import fighter_battle  # noqa: F401
from tests.integration.test_hazard_absorb_counterspell_159 import add_counter_pair, paid_window, state
from tests.integration.test_hazard_absorb_forced_157 import hazard_window
from tests.integration.test_hazard_absorb_return_158 import allow_absorb
from tests.integration.test_hazard_absorb_native_156 import absorb_choice, dice_plan, exact_final_receipts
from tests.integration.test_indomitable_hazards import choice, hazard_battle  # noqa: F401
from tests.integration.test_long_casting_counterspell import choice as counter_choice, prompt as counter_prompt
from tests.integration.test_pushing_indomitable_hazards import pushing_battle, prepare_hit  # noqa: F401
from tests.integration.test_battle_master_trip import trip_battle, battle  # noqa: F401
from tests.integration.test_thunderwave_area_148 import push_battle  # noqa: F401


pytestmark = pytest.mark.integration


@pytest.mark.parametrize('visible', [True, False])
async def test_arcane_landing_resolves_automated_counter_only_with_sight(
    client, db_session, charge_battle, monkeypatch, visible,
):
    session, actor, combat, headers, url, command = charge_battle
    await allow_absorb(db_session, actor)
    peer = await add_counter_pair(db_session, session, actor, combat)
    peer.spell_slots = {'3rd': 0}
    if not visible:
        combat.grid_data = {**combat.grid_data, '7_4': {'type': 'wall'}}
    await db_session.commit()
    queues, calls = dice_plan(monkeypatch, d20=[1], damage=[5, 6])
    first = await client.post(url + '/class-feature', headers=headers, json=command)
    assert first.status_code == 200, first.text
    absorb = absorb_choice(actor, combat, await hazard_window(client, url, headers, actor))
    done = await client.post(url + '/reaction', headers=headers, json=absorb)
    assert done.status_code == 200 and not done.json().get('pending_counterspell'), done.text
    hazard = done.json()['reaction_effect']['hazard']
    assert hazard['rolled_damage'] == 11 and hazard['final_damage'] == (11 if visible else 5)
    assert bool(hazard['absorb_elements'].get('counterspelled')) is visible
    for row in (session, actor, combat):
        await db_session.refresh(row)
    assert actor.hp_current == (49 if visible else 55)
    assert actor.spell_slots == {'1st': 2, '3rd': 0}
    assert session.game_state['enemies'][0]['spell_slots']['3rd'] == int(not visible)
    assert combat.turn_states[actor.id]['movement_used'] == 3
    assert combat.entity_positions[actor.id] == {'x': 8, 'y': 5}
    assert not read_gameplay_state(session).adjudication.instant_counter_windows
    await exact_final_receipts(client, db_session, url, headers, session, actor, combat,
        [('/class-feature', command), ('/reaction', absorb)])
    assert not any(queues.values()) and len(calls) == 3


async def test_countered_push_contact_settles_original_hit_and_route(
    client, db_session, pushing_battle, combat_server_dice, monkeypatch,
):
    session, combat, source, ward, headers, url, _ = pushing_battle
    await allow_absorb(db_session, ward, indomitable=2)
    peer = await add_counter_pair(db_session, session, ward, combat)
    command = await prepare_hit(client, pushing_battle, combat_server_dice)
    queues, calls = dice_plan(monkeypatch, d20=[1], damage=[3, 3, 5, 5, 6])
    attack = await client.post(url + '/damage-roll', headers=headers, json=command)
    assert attack.status_code == 200 and attack.json()['pending_movement'], attack.text
    await db_session.refresh(ward)
    after_weapon = ward.hp_current
    dex = attack.json()['reaction_prompt']
    assert dex['trigger'] == 'failed_saving_throw'
    save = choice(ward, combat, dex, 'decline')
    failed = await client.post(url + '/reaction', headers=headers, json=save)
    assert failed.status_code == 200, failed.text
    absorb = absorb_choice(ward, combat, await hazard_window(client, url, headers, ward))
    paid = await client.post(url + '/reaction', headers=headers, json=absorb)
    assert paid.status_code == 200 and paid.json()['pending_counterspell'], paid.text
    await db_session.refresh(ward)
    assert ward.hp_current == after_weapon
    parent = await client.post(url + '/damage-roll', headers=headers, json=command)
    assert parent.status_code == 200 and parent.json()['pending_counterspell'] and parent.json()['pending_movement']
    prompt = await counter_prompt(client, session, peer, headers)
    decline = counter_choice(peer, combat, prompt, 'decline')
    done = await client.post(url + '/reaction', headers=headers, json=decline)
    assert done.status_code == 200 and not done.json().get('pending_counterspell'), done.text
    assert not done.json().get('pending_movement')
    final = await client.post(url + '/damage-roll', headers=headers, json=command)
    assert final.status_code == 200 and not final.json().get('pending_counterspell'), final.text
    assert final.json()['damage_roll'] == attack.json()['damage_roll']
    injury, = final.json()['maneuver_effect']['hazards']
    assert injury['rolled_damage'] == injury['final_damage'] == 11
    assert injury['absorb_elements']['counterspelled']
    for row in (ward, combat, source, session):
        await db_session.refresh(row)
    assert ward.hp_current == after_weapon - 11 and ward.spell_slots == {'1st': 2, '3rd': 0}
    assert source.class_resources['superiority_dice_remaining'] == 2
    assert combat.entity_positions[ward.id] == {'x': 5, 'y': 9}
    assert combat.turn_states[ward.id]['movement_used'] == 3
    await exact_final_receipts(client, db_session, url, headers, session, ward, combat,
        [('/damage-roll', command), ('/reaction', save), ('/reaction', absorb), ('/reaction', decline)])
    assert not any(queues.values()) and len(calls) == 6


async def test_thunderwave_push_receipt_transitions_through_contact_counterspell(
    client, db_session, push_battle, monkeypatch,
):
    session, caster, combat, headers, command, ward = push_battle
    await allow_absorb(db_session, ward)
    queues, calls = dice_plan(monkeypatch, d20=[1, 1, 1], damage=[4, 4, 6])
    url = f'/game/combat/{session.id}'
    first = await client.post(url + '/spell', headers=headers, json=command)
    assert first.status_code == 200, first.text
    initial = (await client.get(url, headers=headers)).json()['turn_states'][ward.id]['pending_attack_reaction']
    decline = choice(ward, combat, initial, 'decline')
    moved = await client.post(url + '/reaction', headers=headers, json=decline)
    assert moved.status_code == 200, moved.text
    hazard = await hazard_window(client, url, headers, ward)
    # Let witnesses enter the fixture only after the original Thunderwave resolves.
    for row in (session, combat):
        await db_session.refresh(row)
    enemies, positions = deepcopy(session.game_state['enemies']), deepcopy(combat.entity_positions)
    peer = await add_counter_pair(db_session, session, ward, combat)
    enemies[0].update({key: deepcopy(session.game_state['enemies'][0][key]) for key in (
        'char_class', 'level', 'equipment', 'class_resources', 'known_spells', 'prepared_spells',
        'spell_slots', 'ability_scores', 'derived')})
    session.game_state = {**session.game_state, 'enemies': enemies}
    combat.entity_positions = {**positions, peer.id: combat.entity_positions[peer.id]}
    await db_session.commit()
    absorb = absorb_choice(ward, combat, hazard)
    paid = await client.post(url + '/reaction', headers=headers, json=absorb)
    assert paid.status_code == 200 and paid.json()['pending_counterspell'], paid.text
    await db_session.refresh(ward)
    assert ward.hp_current == 92 and ward.spell_slots == {'1st': 2, '3rd': 0}
    parent = await client.post(url + '/spell', headers=headers, json=command)
    assert parent.status_code == 200 and parent.json()['pending_counterspell'], parent.text
    prompt = await counter_prompt(client, session, peer, headers)
    answer = counter_choice(peer, combat, prompt, 'counterspell', spell_slot_level=3)
    done = await client.post(url + '/reaction', headers=headers, json=answer)
    assert done.status_code == 200 and not done.json().get('pending_counterspell'), done.text
    for row in (ward, combat, caster):
        await db_session.refresh(row)
    assert ward.hp_current == 89 and combat.entity_positions[ward.id] == {'x': 5, 'y': 5}
    assert combat.entity_positions['target'] == {'x': 5, 'y': 8} and caster.spell_slots['1st'] == 2
    await exact_final_receipts(client, db_session, url, headers, session, ward, combat,
        [('/spell', command), ('/reaction', decline), ('/reaction', absorb), ('/reaction', answer)])
    assert not any(queues.values()) and len(calls) == 6


async def test_counter_retry_after_receipt_failure_keeps_only_original_payment(
    client, db_session, hazard_battle, monkeypatch,
):
    from services import instant_counterspell_service
    session, ward, combat, headers, move = hazard_battle
    await allow_absorb(db_session, ward)
    peer = await add_counter_pair(db_session, session, ward, combat)
    queues, calls = dice_plan(monkeypatch, d20=[1], damage=[6, 6])
    url = f'/game/combat/{session.id}'
    first = await client.post(url + '/move', headers=headers, json=move)
    assert first.status_code == 200, first.text
    absorb = absorb_choice(ward, combat, await hazard_window(client, url, headers, ward))
    prompt = await paid_window(client, db_session, session, ward, peer, combat, headers, url, absorb, ('/move', move))
    answer = counter_choice(peer, combat, prompt, 'counterspell', spell_slot_level=3)
    before = await state(db_session, session, ward, peer, combat)
    original = instant_counterspell_service.remember_choices
    with monkeypatch.context() as patch:
        patch.setattr(instant_counterspell_service, 'remember_choices',
            AsyncMock(side_effect=RuntimeError('counter receipt write failed')))
        with pytest.raises(RuntimeError, match='counter receipt write failed'):
            await client.post(url + '/reaction', headers=headers, json=answer)
    assert instant_counterspell_service.remember_choices is original
    assert await state(db_session, session, ward, peer, combat) == before
    retry = await client.post(url + '/reaction', headers=headers, json=answer)
    assert retry.status_code == 200 and not retry.json().get('pending_counterspell'), retry.text
    await db_session.refresh(ward)
    await db_session.refresh(peer)
    assert ward.hp_current == 54 and ward.spell_slots == {'1st': 2, '3rd': 0}
    assert peer.spell_slots == {'3rd': 0}
    await exact_final_receipts(client, db_session, url, headers, session, ward, combat,
        [('/move', move), ('/reaction', absorb), ('/reaction', answer)])
    assert not any(queues.values()) and len(calls) == 3
