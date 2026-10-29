"""Released Ready rays settle actual arrivals before more rays or movement."""
import asyncio
from copy import deepcopy
from uuid import uuid4

import pytest

from models import Character
from services.character_control_service import set_character_control
from services.combat_banishment_service import begin_banishment
from services.dnd_rules import calc_derived
from tests.integration.test_authoritative_combat_spells import spell_battle  # noqa: F401
from tests.integration.test_spell_hit_shield import shield_battle  # noqa: F401
from tests.integration.test_banishment_return_ready_damage import setup
from tests.integration.test_indomitable_hazards import choice
from tests.ready_trigger_helpers import post_with_ready_release
from tests.integration.test_banishment_return_hazards import turn_hazard_battle, hazard_battle  # noqa: F401
from tests.integration.test_banishment_return_reaction_moves import (
    setup as movement_setup, maneuver_battle, trip_battle, battle, hit_to_movement,  # noqa: F401
)
from tests.integration.test_pushing_indomitable_hazards import pushing_battle, prepare_hit  # noqa: F401

pytestmark = pytest.mark.integration


@pytest.mark.parametrize('concentration_choice', [False, True])
async def test_arrival_ready_damage_waits_for_its_own_new_arrival(client, db_session,
        turn_hazard_battle, combat_server_dice, concentration_choice):
    from tests.integration.test_banishment_return_ready import prepare as arrival_ready
    from services.combat_ready_action_service import build_ready_spell_payload
    session, hero, ward, combat, _, _ = turn_hazard_battle
    url, headers, root = await arrival_ready(db_session, turn_hazard_battle, action='spell')
    ready = build_ready_spell_payload(actor_id=hero.id, actor_name=hero.name, target_id=ward.id,
        target_name=ward.name, spell_name='魔法飞弹', spell_level=1, slot_already_consumed=True,
        slot_key='1st', slots_remaining=1)
    hero.known_spells, hero.spell_slots = ['Magic Missile'], {'1st': 1}
    hero.level, hero.concentration = 9, ready['concentration_spell_name']
    hero.derived = {**calc_derived('Wizard', 9, hero.ability_scores), 'hp_max': 60}
    ward.concentration, ward.class_resources = 'Banishment', {**ward.class_resources, 'indomitable_remaining': 2 if concentration_choice else 0}
    passenger = Character(id=str(uuid4()), session_id=session.id, user_id=hero.user_id, is_player=False,
        name='Nested traveler', race='Human', char_class='Fighter', level=13, hp_current=60,
        ability_scores=deepcopy(ward.ability_scores), derived={'hp_max': 60, 'ac': 15, 'speed': 30},
        conditions=[], condition_durations={}, class_resources={'indomitable_remaining': 2, 'native_plane': 'astral'})
    db_session.add(passenger)
    session.game_state = {**session.game_state, 'companion_ids': [ward.id, passenger.id]}
    set_character_control(session, passenger, user_id=hero.user_id)
    combat.entity_positions = {**combat.entity_positions, passenger.id: {'x': 10, 'y': 8}}
    combat.turn_states = {**combat.turn_states, hero.id: {**combat.turn_states[hero.id], 'ready_action': ready}}
    combat.grid_data = {**combat.grid_data, '10_8': {'type': 'hazard', 'damage_dice': '1d6', 'damage_type': 'fire',
        'save_dc': 20, 'save_ability': 'dex', 'half_on_save': True}}
    await db_session.commit()
    first = await client.post(url+'/end-turn', headers=headers, json=root)
    assert first.status_code == 200, first.text
    # The target has returned before it can be the source of another banishment.
    for entity in (session, combat, ward):
        await db_session.refresh(entity)
    ward.concentration = 'Banishment'
    await begin_banishment(db_session, session=session, combat=combat, caster_id=ward.id,
        target_ids=[passenger.id], spell_level=4, cast_id='ready-arrival-nested')
    await db_session.commit()
    combat_server_dice(d20=[1], damage=[3])
    release = choice(hero, combat, first.json()['reaction_prompt'], 'ready_spell')
    started = await client.post(url+'/reaction', headers=headers, json=release)
    assert started.status_code == 200, started.text
    if concentration_choice:
        assert started.json()['reaction_prompt']['reactor_character_id'] == ward.id
        started = await client.post(url+'/reaction', headers=headers,
            json=choice(ward, combat, started.json()['reaction_prompt'], 'decline'))
        assert started.status_code == 200, started.text
    assert started.json()['reaction_prompt']['reactor_character_id'] == passenger.id
    await db_session.refresh(ward)
    assert ward.hp_current == 48
    combat_server_dice(d20=[15], damage=[3])
    arrival = choice(passenger, combat, started.json()['reaction_prompt'], 'decline')
    done = await client.post(url+'/reaction', headers=headers, json=arrival)
    assert done.status_code == 200 and not done.json()['reaction_prompt'], done.text
    for entity in (hero, ward, passenger):
        await db_session.refresh(entity)
    assert hero.spell_slots['1st'] == 1 and ward.hp_current == 48 and passenger.hp_current == 57
    for path, request in [('/end-turn', root), ('/reaction', release), ('/reaction', arrival)]:
        replay = await client.post(url+path, headers=headers, json=request)
        assert replay.status_code == 200 and not replay.json()['reaction_prompt'], replay.text


async def check_paid_maneuver_parent(client, db_session, fixture, combat_server_dice, parent, change='normal'):
    from services.combat_ready_action_service import build_ready_spell_payload
    session, combat, hero, ward, headers, _, _ = fixture
    url, passenger = await movement_setup(client, db_session, fixture, mode='ready', defer_hit=True)
    ready = build_ready_spell_payload(actor_id='guard', actor_name='Guard', target_id=ward.id,
        target_name=ward.name, spell_name='魔法飞弹', spell_level=1,
        slot_already_consumed=True, slot_key='1st', slots_remaining=1)
    enemies = deepcopy(session.game_state['enemies'])
    guard = next(e for e in enemies if e['id'] == 'guard')
    guard.update(known_spells=['Magic Missile'], spell_slots={'1st': 1}, level=9,
        concentration=ready['concentration_spell_name'],
        derived={**guard['derived'], 'spell_attack_bonus': 6, 'spell_save_dc': 14})
    session.game_state = {**session.game_state, 'enemies': enemies}
    combat.entity_positions = {**combat.entity_positions, 'guard': {'x': 0, 'y': 7}}
    combat.turn_states = {**combat.turn_states, 'guard': {'ready_action': ready}}
    # The push helper also verifies the victim's original Strength-save choice.
    if parent == 'pushing' or change == 'concentration':
        ward.class_resources = {**ward.class_resources, 'indomitable_remaining': 2}
    await db_session.commit()
    if parent == 'reaction':
        url, damage, move, initial = await hit_to_movement(client, fixture)
        combat_server_dice(d20=[1], damage=[3])
        first = await client.post(url+'/reaction', headers=headers, json=move)
    else:
        damage = await prepare_hit(client, fixture, combat_server_dice)
        await db_session.refresh(ward)
        ward.class_resources = {**ward.class_resources, 'indomitable_remaining': 2 if change == 'concentration' else 0}
        await db_session.commit()
        combat_server_dice(d20=[20, 1], damage=[3])
        first = await client.post(url+'/damage-roll', headers=headers, json=damage)
    assert first.status_code == 200, first.text
    if change == 'concentration':
        assert first.json()['reaction_prompt']['reactor_character_id'] == ward.id
        first = await client.post(url+'/reaction', headers=headers,
            json=choice(ward, combat, first.json()['reaction_prompt'], 'decline'))
        assert first.status_code == 200, first.text
    assert first.json()['reaction_prompt']['reactor_character_id'] == passenger.id, first.text
    await db_session.refresh(ward)
    after_first_ray = ward.hp_current
    if change in {'banished', 'displaced'}:
        for entity in (session, combat, hero, ward, passenger):
            await db_session.refresh(entity)
        if change == 'banished':
            hero.concentration = 'Banishment'
            await begin_banishment(db_session, session=session, combat=combat, caster_id=hero.id,
                target_ids=[ward.id], spell_level=4, cast_id='interrupt-ready-parent')
        else:
            combat.entity_positions = {**combat.entity_positions, ward.id: {'x': 10, 'y': 6}}
        await db_session.commit()
    combat_server_dice(d20=[15], damage=[3])
    answer = choice(passenger, combat, first.json()['reaction_prompt'], 'decline')
    done = await client.post(url+'/reaction', headers=headers, json=answer)
    assert done.status_code == 200 and not done.json()['pending_movement'], done.text
    root = await client.post(url+'/damage-roll', headers=headers, json=damage)
    assert root.status_code == 200 and not root.json()['pending_movement'], root.text
    for entity in (session, combat, hero, ward, passenger):
        await db_session.refresh(entity)
    assert ward.hp_current == after_first_ray and passenger.hp_current == 57
    if change == 'banished':
        assert ward.id not in combat.entity_positions
    elif change == 'displaced':
        assert combat.entity_positions[ward.id] == {'x': 10, 'y': 6}
    else:
        assert combat.entity_positions[ward.id] == ({'x': 3, 'y': 6} if parent == 'reaction' else {'x': 5, 'y': 9})
    assert combat.turn_states[ward.id]['movement_used'] == (25 if parent == 'reaction' else 3)
    assert hero.class_resources['superiority_dice_remaining'] == 2
    assert next(e for e in session.game_state['enemies'] if e['id'] == 'guard')['spell_slots']['1st'] == 1
    assert not combat.turn_states['guard'].get('pending_ready_spell_hit')


@pytest.mark.parametrize('change', ['normal', 'banished', 'displaced', 'concentration'])
async def test_ready_damage_return_keeps_paid_reaction_parent(client, db_session, maneuver_battle, combat_server_dice, change):
    await check_paid_maneuver_parent(client, db_session, maneuver_battle, combat_server_dice, 'reaction', change)


@pytest.mark.parametrize('change', ['normal', 'banished', 'displaced', 'concentration'])
async def test_ready_damage_return_keeps_paid_push_parent(client, db_session, pushing_battle, combat_server_dice, change):
    await check_paid_maneuver_parent(client, db_session, pushing_battle, combat_server_dice, 'pushing', change)
