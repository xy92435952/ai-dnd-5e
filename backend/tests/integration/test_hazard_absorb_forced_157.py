"""Native forced/reaction routes retain hazard dice and the original paid parent."""
from copy import deepcopy

import pytest

from services.dnd_rules import calc_derived
from tests.integration.test_authoritative_combat_attacks import battle  # noqa: F401
from tests.integration.test_battle_master_trip import trip_battle  # noqa: F401
from tests.integration.test_pushing_indomitable_hazards import pushing_battle, prepare_hit, HAZARD  # noqa: F401
from tests.integration.test_battle_master_maneuvering import maneuver_battle  # noqa: F401
from tests.integration.test_reaction_move_indomitable_hazards import prepare_root, add_passenger
from tests.integration.test_ready_hit_maneuvers import stage, incoming_battle  # noqa: F401
from tests.integration.test_reaction_pushing import select as select_push
from tests.integration.test_authoritative_combat_spells import spell_battle  # noqa: F401
from tests.integration.test_burning_hands_area_147 import burning_battle  # noqa: F401
from tests.integration.test_thunderwave_area_148 import push_battle  # noqa: F401
from tests.integration.test_indomitable_hazards import choice
from tests.integration.test_hazard_absorb_native_156 import (
    dice_plan, private_free, public_prompt, saved_state, absorb_choice, exact_final_receipts,
)

pytestmark = pytest.mark.integration


async def allow_absorb(db, actor, *, indomitable=0):
    actor.char_class, actor.subclass, actor.level = 'Fighter', 'Eldritch Knight', 13
    actor.derived = {**calc_derived('Fighter', 13, actor.ability_scores, actor.subclass),
                     'hp_max': max(100, actor.hp_current)}
    actor.equipment = {}
    actor.known_spells, actor.prepared_spells = ['Absorb Elements'], []
    actor.spell_slots = {'1st': 2, '3rd': 1}
    actor.class_resources = {**(actor.class_resources or {}), 'indomitable_remaining': indomitable}
    actor.concentration = None
    await db.commit()


async def assert_high_payment(db, actor, combat, hp):
    await db.refresh(actor)
    await db.refresh(combat)
    assert actor.hp_current == hp
    assert actor.spell_slots == {'1st': 2, '3rd': 0}
    assert combat.turn_states[actor.id]['reaction_used']


async def hazard_window(client, url, headers, actor):
    prompt = await public_prompt(client, url, headers, actor, 'hazard_absorb')
    assert prompt['target_id'] == prompt['reactor_character_id'] == actor.id
    assert [opt['spell_slot_level'] for opt in prompt['options']
            if opt['type'] == 'absorb_elements'] == [1, 3]
    assert prompt['resolution_stage'] == 'before_damage'
    return prompt


async def test_active_pushing_original_save_high_slot_and_stale_slot_parent(
    client, db_session, pushing_battle, combat_server_dice, monkeypatch,
):
    session, combat, hero, ward, headers, url, _ = pushing_battle
    await allow_absorb(db_session, ward, indomitable=2)
    damage_body = await prepare_hit(client, pushing_battle, combat_server_dice)
    queues, calls = dice_plan(monkeypatch, d20=[1, 1], damage=[3, 3, 5, 6])
    first = await client.post(url + '/damage-roll', headers=headers, json=damage_body)
    assert first.status_code == 200 and first.json()['pending_movement'], first.text
    private_free(first.json())
    await db_session.refresh(ward)
    after_weapon = ward.hp_current
    assert after_weapon == 100 - first.json()['total_damage']
    dex = await public_prompt(client, url, headers, ward, 'failed_saving_throw')
    assert dex['save_result']['ability'] == 'dex'
    reroll = choice(ward, combat, dex, 'indomitable')
    rerolled = await client.post(url + '/reaction', headers=headers, json=reroll)
    assert rerolled.status_code == 200, rerolled.text
    prompt = await hazard_window(client, url, headers, ward)
    await db_session.refresh(ward)
    await db_session.refresh(combat)
    assert ward.hp_current == after_weapon and ward.class_resources['indomitable_remaining'] == 1
    assert combat.entity_positions[ward.id] == {'x': 5, 'y': 7}
    command = absorb_choice(ward, combat, prompt)
    # Trusted fixture change models an unavailable slot; the server cannot fall back.
    ward.spell_slots = {'1st': 2, '3rd': 0}
    await db_session.commit()
    before = await saved_state(db_session, session, ward, combat)
    rejected = await client.post(url + '/reaction', headers=headers, json=command)
    assert rejected.status_code == 409, rejected.text
    assert await saved_state(db_session, session, ward, combat) == before
    ward.spell_slots = {'1st': 2, '3rd': 1}
    await db_session.commit()
    done = await client.post(url + '/reaction', headers=headers, json=command)
    assert done.status_code == 200 and not done.json().get('pending_movement'), done.text
    await assert_high_payment(db_session, ward, combat, after_weapon - 3)
    assert combat.entity_positions[ward.id] == {'x': 5, 'y': 9}
    assert combat.turn_states[ward.id]['movement_used'] == 3
    await db_session.refresh(hero)
    assert hero.class_resources['superiority_dice_remaining'] == 2
    assert not any(queues.values()) and len(calls) == 6
    await exact_final_receipts(client, db_session, url, headers, session, ward, combat,
        [('/damage-roll', damage_body), ('/reaction', reroll), ('/reaction', command)])
    assert len(calls) == 6


async def test_movement_triggered_pushing_resumes_ready_hit_and_original_move(
    client, db_session, incoming_battle, combat_server_dice, monkeypatch,
):
    session, hero, combat, _, _ = incoming_battle
    combat.grid_data = {'7_6': deepcopy(HAZARD)}
    await db_session.commit()
    session, hero, sentry, combat, headers, url, move, release, hit_prompt = await stage(
        client, db_session, incoming_battle, combat_server_dice, 'pushing')
    await allow_absorb(db_session, hero)
    command = select_push(sentry, combat, hit_prompt)
    queues, calls = dice_plan(monkeypatch, d20=[1, 1], damage=[5, 6])
    first = await client.post(url + '/reaction', headers=headers, json=command)
    assert first.status_code == 200 and first.json()['pending_movement'], first.text
    prompt = await hazard_window(client, url, headers, hero)
    await db_session.refresh(hero)
    await db_session.refresh(combat)
    assert hero.hp_current == 39 and combat.entity_positions[hero.id] == {'x': 7, 'y': 6}
    absorb = absorb_choice(hero, combat, prompt)
    done = await client.post(url + '/reaction', headers=headers, json=absorb)
    assert done.status_code == 200 and not done.json().get('pending_movement'), done.text
    await assert_high_payment(db_session, hero, combat, 36)
    assert combat.entity_positions[hero.id] == {'x': 9, 'y': 8}
    assert combat.turn_states[hero.id]['movement_used'] == 1
    assert combat.turn_states[sentry.id]['reaction_used']
    await db_session.refresh(sentry)
    assert sentry.class_resources['superiority_dice_remaining'] == 2
    assert not any(queues.values()) and len(calls) == 4
    await exact_final_receipts(client, db_session, url, headers, session, hero, combat,
        [('/move', move), ('/reaction', release), ('/reaction', command), ('/reaction', absorb)])
    assert len(calls) == 4


async def test_thunderwave_declines_original_thunder_then_absorbs_push_hazard_fire(
    client, db_session, push_battle, monkeypatch,
):
    session, caster, combat, headers, body, ward = push_battle
    await allow_absorb(db_session, ward)
    queues, calls = dice_plan(monkeypatch, d20=[1, 1, 1], damage=[4, 4, 6])
    url = f'/game/combat/{session.id}'
    first = await client.post(url + '/spell', headers=headers, json=body)
    assert first.status_code == 200, first.text
    snapshot = await client.get(url, headers=headers)
    assert snapshot.status_code == 200, snapshot.text
    private_free(snapshot.json())
    prompt = snapshot.json()['turn_states'][ward.id]['pending_attack_reaction']
    assert prompt['trigger'] != 'hazard_absorb'
    original_decline = choice(ward, combat, prompt, 'decline')
    continued = await client.post(url + '/reaction', headers=headers, json=original_decline)
    assert continued.status_code == 200, continued.text
    hazard = await hazard_window(client, url, headers, ward)
    await db_session.refresh(ward)
    await db_session.refresh(combat)
    await db_session.refresh(session)
    assert ward.hp_current == 92 and session.game_state['enemies'][0]['hp_current'] == 92
    assert combat.entity_positions[ward.id] == {'x': 4, 'y': 5}
    assert combat.entity_positions['target'] == {'x': 3, 'y': 6}
    absorb = absorb_choice(ward, combat, hazard)
    done = await client.post(url + '/reaction', headers=headers, json=absorb)
    assert done.status_code == 200 and not done.json().get('pending_movement'), done.text
    await assert_high_payment(db_session, ward, combat, 89)
    assert combat.entity_positions[ward.id] == {'x': 5, 'y': 5}
    assert combat.entity_positions['target'] == {'x': 5, 'y': 8}
    assert combat.turn_states[ward.id]['movement_used'] == 3
    await db_session.refresh(caster)
    assert caster.spell_slots['1st'] == 2
    assert not any(queues.values()) and len(calls) == 6
    await exact_final_receipts(client, db_session, url, headers, session, ward, combat,
        [('/spell', body), ('/reaction', original_decline), ('/reaction', absorb)])
    assert len(calls) == 6


async def test_maneuver_reaction_move_dragged_passenger_uses_own_absorb_reaction(
    client, db_session, maneuver_battle, combat_server_dice, monkeypatch,
):
    session, combat, hero, carrier, headers, _, _ = maneuver_battle
    url, endpoint, move, damage_body = await prepare_root(client, db_session, maneuver_battle)
    passenger = await add_passenger(db_session, maneuver_battle)
    await allow_absorb(db_session, passenger)
    combat.grid_data = {'4_7': deepcopy(HAZARD)}
    await db_session.commit()
    queues, calls = dice_plan(monkeypatch, d20=[1], damage=[6])
    first = await client.post(url + endpoint, headers=headers, json=move)
    assert first.status_code == 200 and first.json()['pending_movement'], first.text
    prompt = await hazard_window(client, url, headers, passenger)
    await db_session.refresh(carrier)
    await db_session.refresh(passenger)
    await db_session.refresh(combat)
    assert carrier.hp_current == passenger.hp_current == 60
    assert combat.turn_states[carrier.id]['reaction_used']
    assert not combat.turn_states[passenger.id].get('reaction_used')
    assert combat.entity_positions[passenger.id] == {'x': 4, 'y': 7}
    absorb = absorb_choice(passenger, combat, prompt)
    done = await client.post(url + '/reaction', headers=headers, json=absorb)
    assert done.status_code == 200 and not done.json().get('pending_movement'), done.text
    await assert_high_payment(db_session, passenger, combat, 57)
    assert combat.entity_positions[carrier.id] == {'x': 3, 'y': 6}
    assert combat.entity_positions[passenger.id] == {'x': 3, 'y': 7}
    assert combat.turn_states[carrier.id]['movement_used'] == 25
    assert combat.turn_states[carrier.id]['reaction_used']
    await db_session.refresh(carrier)
    await db_session.refresh(hero)
    assert carrier.hp_current == 60 and hero.class_resources['superiority_dice_remaining'] == 2
    assert not any(queues.values()) and len(calls) == 2
    await exact_final_receipts(client, db_session, url, headers, session, passenger, combat,
        [(endpoint, move), ('/damage-roll', damage_body), ('/reaction', absorb)])
    assert len(calls) == 2
