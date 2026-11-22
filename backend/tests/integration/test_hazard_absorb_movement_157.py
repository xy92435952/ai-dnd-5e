"""A dragged passenger protects only its saved injury within a paid Ready route."""
from collections import deque
from copy import deepcopy

import pytest
from sqlalchemy import select

from models import GameLog
from services.combat_move_continuation_service import PENDING_MOVE
from services.dnd_rules import calc_derived
from tests.integration.test_authoritative_combat_attacks import battle  # noqa: F401
from tests.integration.test_battle_master_trip import trip_battle  # noqa: F401
from tests.integration.test_battle_master_maneuvering import maneuver_battle  # noqa: F401
from tests.integration.test_reaction_move_indomitable_hazards import prepare_root, add_passenger
from tests.integration.test_indomitable_hazards import choice
from tests.ready_trigger_helpers import post_with_ready_release

pytestmark = pytest.mark.integration


def public_only(value, path='response'):
    if isinstance(value, dict):
        private = {'hazard_absorb', 'continuation', 'completed_hazard', 'hazard_receipts',
                   'movement_depth', 'pending_active_aftermath', 'pushing_progress'}.intersection(value)
        assert not private, (path, private)
        for key, item in value.items():
            public_only(item, f'{path}.{key}')
    elif isinstance(value, list):
        for index, item in enumerate(value):
            public_only(item, f'{path}[{index}]')


async def mechanical_state(db, session, combat, *actors):
    for obj in (session, combat, *actors):
        await db.refresh(obj)
    logs = list((await db.scalars(select(GameLog.id).where(GameLog.session_id == session.id)
                                 .order_by(GameLog.id))).all())
    return deepcopy((combat.turn_states, combat.entity_positions,
        [(a.hp_current, a.spell_slots, a.class_resources, a.conditions, a.condition_durations) for a in actors], logs))


def exact_dice(monkeypatch):
    # The existing route first provokes one missed opportunity attack, then
    # the carrier and passenger each roll their original hazard save.
    queues = {'d20': deque([1, 1, 1]), 'damage': deque([6, 6, 6, 6])}
    calls = []
    def roll(low, high):
        key = 'd20' if high == 20 else 'damage'
        assert queues[key], f'Unexpected reroll {high}: {calls}'
        value = queues[key].popleft()
        assert low <= value <= high
        calls.append((high, value))
        return value
    monkeypatch.setattr('services.dnd_dice.random.randint', roll)
    return queues, calls


@pytest.mark.parametrize('changed_parent', [False, True])
async def test_ready_dragged_passenger_absorb_keeps_paid_route_and_original_receipts(
        client, db_session, maneuver_battle, monkeypatch, changed_parent):
    session, combat, hero, carrier, headers, _, _ = maneuver_battle
    url, endpoint, body, _ = await prepare_root(client, db_session, maneuver_battle, 'ready')
    passenger = await add_passenger(db_session, maneuver_battle)
    for actor in (carrier, passenger):
        actor.subclass = 'Eldritch Knight'
        actor.derived = {**calc_derived('Fighter', 13, actor.ability_scores, 'Eldritch Knight'),
                         'base_speed': 60 if actor.id == carrier.id else 30}
        actor.equipment = {}
        actor.known_spells, actor.prepared_spells = ['Absorb Elements'], []
        actor.spell_slots = {'1st': 2, '3rd': 1}
        actor.class_resources = {'indomitable_remaining': 0 if actor.id == carrier.id else 1}
    combat.grid_data = {key: {**cell, 'damage_dice': '2d8'} for key, cell in combat.grid_data.items()}
    await db_session.commit()
    queues, calls = exact_dice(monkeypatch)
    start = await post_with_ready_release(client, url, endpoint, headers=headers, json=body)
    assert start.status_code == 200, start.text
    first = start.json()
    assert first['pending_movement'] and first['reaction_prompt']['reactor_character_id'] == passenger.id
    assert first['reaction_prompt']['trigger'] == 'failed_saving_throw'
    await db_session.refresh(carrier)
    await db_session.refresh(passenger)
    await db_session.refresh(combat)
    assert carrier.hp_current == 48 and passenger.hp_current == 60
    assert combat.turn_states[carrier.id]['reaction_used']
    save_request = choice(passenger, combat, first['reaction_prompt'], 'decline')
    waiting = await client.post(url + '/reaction', headers=headers, json=save_request)
    assert waiting.status_code == 200, waiting.text
    assert waiting.json().get('pending_movement'), waiting.text
    prompt = waiting.json().get('reaction_prompt') or {}
    assert prompt.get('trigger') == 'hazard_absorb', waiting.text
    assert prompt['reactor_character_id'] == passenger.id and prompt['movement_owner_id'] == carrier.id
    public_only(waiting.json())
    view = await client.get(url, headers=headers)
    assert view.status_code == 200, view.text
    public_only(view.json())
    assert view.json()['turn_states'][passenger.id]['pending_attack_reaction']['pending_reaction_id'] == prompt['pending_reaction_id']
    absorb_request = choice(passenger, combat, prompt, 'absorb_elements', target_id=passenger.id, spell_slot_level=3)
    if changed_parent:
        await db_session.refresh(combat)
        original = deepcopy(combat.turn_states)
        corrupt = deepcopy(original)
        frame = corrupt[carrier.id][PENDING_MOVE]
        index = frame['ready_trigger_index']
        assert frame['step']['triggers'][index]['target_id'] == passenger.id
        frame['step']['triggers'][index]['target_id'] = hero.id
        combat.turn_states = corrupt
        await db_session.commit()
        before = await mechanical_state(db_session, session, combat, carrier, passenger)
        rejected = await client.post(url + '/reaction', headers=headers, json=absorb_request)
        assert rejected.status_code == 409, rejected.text
        assert await mechanical_state(db_session, session, combat, carrier, passenger) == before
        combat.turn_states = original
        await db_session.commit()
    done = await client.post(url + '/reaction', headers=headers, json=absorb_request)
    assert done.status_code == 200, done.text
    final = done.json()
    assert not final['pending_movement'] and not final.get('pending_save') and not final.get('pending_damage')
    public_only(final)
    await db_session.refresh(carrier)
    await db_session.refresh(passenger)
    await db_session.refresh(combat)
    assert carrier.hp_current == 48 and passenger.hp_current == 54
    assert carrier.spell_slots == {'1st': 2, '3rd': 1}
    assert passenger.spell_slots == {'1st': 2, '3rd': 0}
    assert passenger.class_resources['indomitable_remaining'] == 1
    assert combat.entity_positions[hero.id] == {'x': 5, 'y': 4}
    assert combat.entity_positions[carrier.id] == {'x': 3, 'y': 6}
    assert combat.entity_positions[passenger.id] == {'x': 3, 'y': 7}
    assert combat.turn_states[hero.id]['movement_used'] == 1
    assert combat.turn_states[carrier.id]['movement_used'] == 25
    assert combat.turn_states[passenger.id]['reaction_used']
    assert all(PENDING_MOVE not in state for state in combat.turn_states.values())
    settled = await mechanical_state(db_session, session, combat, carrier, passenger)
    for request in (save_request, absorb_request):
        response = await client.post(url + '/reaction', headers=headers, json=request)
        assert response.status_code == 200, response.text
        assert not response.json()['pending_movement'] and not response.json().get('pending_damage')
        assert response.json().get('reaction_prompt') is None
        public_only(response.json())
        assert (await client.post(url + '/reaction', headers=headers, json=request)).json() == response.json()
    parent = await client.post(url + endpoint, headers=headers, json=body)
    assert parent.status_code == 200 and not parent.json()['pending_movement'], parent.text
    public_only(parent.json())
    movement = parent.json()['ready_action_results'][0]
    assert movement['cost_ft'] == 10
    assert [(h['target_id'], h['rolled_damage'], h['final_damage']) for h in movement['hazards']] == [
        (carrier.id, 12, 12), (passenger.id, 12, 6)]
    assert await mechanical_state(db_session, session, combat, carrier, passenger) == settled
    assert len(calls) == 7 and not queues['d20'] and not queues['damage']
