"""Native world-return Absorb casts must finish their own counter window."""
from collections import deque
from copy import deepcopy

import pytest

from services.banishment_continuation_service import LEDGER
from services.dnd_rules import calc_derived
from services.exploration_counter_context import budget
from services.gameplay_domain import read_gameplay_state, write_gameplay_state
from services.long_casting_clock_service import world_tick
from services.world_banishment_return_service import journal
from tests.integration.test_fighter_advanced_endpoints import fighter_battle  # noqa: F401
from tests.integration.test_mending_targets import companion, scene
from tests.integration.test_world_banishment_returns import command, prepare
from tests.integration.test_world_banishment_absorb_164 import public_only as old_public_only, saved_state

pytestmark = pytest.mark.integration


def public_only(value):
    old_public_only(value)
    if isinstance(value, dict):
        assert not {'_world_absorb_counterspell', 'instant_spell_id', 'pending_defense_cast', 'pending_snapshot',
            'cast_state', 'instant_counter_windows', 'exploration_reaction_clock'}.intersection(value), value
        for child in value.values():
            public_only(child)
    elif isinstance(value, list):
        for child in value:
            public_only(child)


async def complete_state(db, session, hero, peer):
    result = await saved_state(db, session, hero)
    await db.refresh(peer)
    return result, deepcopy((peer.hp_current, peer.spell_slots, peer.class_resources))


@pytest.fixture
async def world_counter(client, db_session, fighter_battle, monkeypatch):
    from services import dnd_dice

    session, hero, _, headers = fighter_battle
    key, target_id, return_id = await prepare(db_session, fighter_battle, saving=True)
    hero.char_class, hero.subclass, hero.level = 'Wizard', None, 5
    hero.ability_scores = {**hero.ability_scores, 'int': 16, 'dex': 10}
    hero.derived = {**calc_derived('Wizard', 5, hero.ability_scores), 'hp_max': 100}
    hero.hp_current = 100
    hero.known_spells = hero.prepared_spells = ['Absorb Elements']
    hero.equipment = {}
    hero.spell_slots = {'1st': 2, '3rd': 1}
    hero.class_resources = {k: v for k, v in hero.class_resources.items() if k != 'indomitable_remaining'}
    ledger = deepcopy(session.game_state[LEDGER])
    for hazard in ledger['casts'][key]['arena']['grid_data'].values():
        hazard['damage_dice'] = '2d6'
    origin = ledger['casts'][key]['cast']['targets'][target_id]['origin']
    session.game_state = {**session.game_state, LEDGER: ledger}
    await db_session.commit()
    queues, rolls = {6: deque([6, 6]), 20: deque([1])}, []

    def die(low, high):
        assert low == 1 and queues.get(high), ('unexpected die', low, high, rolls)
        value = queues[high].popleft()
        rolls.append((high, value))
        return value

    monkeypatch.setattr(dnd_dice.random, 'randint', die)
    parent = command(hero, return_id)
    first = await client.post(f'/game/sessions/{session.id}/banishment-returns', headers=headers, json=parent)
    assert first.status_code == 200 and first.json()['status'] == 'awaiting_choice', first.text
    await db_session.refresh(session)
    await db_session.refresh(hero)
    assert hero.hp_current == 100
    peer = await companion(db_session, session, hero)
    peer.name, peer.is_player, peer.user_id = 'Counter observer 165', True, session.user_id
    peer.char_class, peer.level = 'Wizard', 7
    peer.derived = calc_derived('Wizard', 7, peer.ability_scores)
    peer.known_spells = peer.prepared_spells = ['Counterspell']
    peer.spell_slots = {'3rd': 2}
    session.game_state = {**session.game_state, 'companion_ids': [peer.id]}
    # Trusted current geometry is established after the saved return has occurred.
    scene(session, hero, {hero.id: origin, peer.id: {'x': origin['x'] + 1, 'y': origin['y']}})
    await db_session.commit()
    return session, hero, peer, headers, return_id, queues, rolls, parent


async def begin_absorb(client, world_counter):
    session, hero, _, headers, _, _, _, parent = world_counter
    url = f'/game/sessions/{session.id}'
    fresh = await client.get(url, headers=headers)
    assert fresh.status_code == 200, fresh.text
    public_only(fresh.json())
    prompt = fresh.json()['game_state']['pending_exploration_reaction']
    assert prompt['type'] == 'absorb_elements'
    choice = {'prompt_id': prompt['id'], 'character_id': hero.id,
        'reaction_type': 'absorb_elements', 'spell_slot_level': 3}
    waiting = await client.post(url + '/exploration-reaction', headers=headers, json=choice)
    assert waiting.status_code == 200, waiting.text
    return url, parent, choice, waiting


@pytest.mark.parametrize('reaction,damage', [('counterspell', 12), ('decline', 6)])
async def test_world_absorb_paid_cast_waits_for_counter_before_original_injury(
        client, db_session, world_counter, reaction, damage):
    from services.exploration_counter_context import ExplorationCounterContext
    from services.long_casting_counterspell_service import _visible_in_range

    session, hero, peer, headers, return_id, queues, rolls, _ = world_counter
    assert _visible_in_range(session, ExplorationCounterContext(session), peer, hero) is None
    url, parent, absorb, waiting = await begin_absorb(client, world_counter)
    await db_session.refresh(hero)
    await db_session.refresh(session)
    assert hero.hp_current == 100, (
        'Paid Absorb must wait for the visible observer before original injury',
        hero.hp_current, waiting.json())
    assert hero.spell_slots == {'1st': 2, '3rd': 0}
    assert str(hero.id) in budget(session).used
    assert journal(session)['events'][return_id]['phase'] == 'awaiting_choice'
    assert world_tick(session) == 0
    assert sorted(rolls) == [(6, 6), (6, 6), (20, 1)] and not any(queues.values())

    original_hazard = deepcopy(journal(session)['events'][return_id]['hazard'])
    original_save = deepcopy(journal(session)['events'][return_id]['save'])
    fresh = await client.get(url, headers=headers)
    assert fresh.status_code == 200, fresh.text
    public_only(fresh.json())
    prompt = fresh.json()['game_state']['pending_exploration_reaction']
    assert prompt['type'] == 'counterspell' and prompt['trigger'] == 'spell_cast'
    assert prompt['reactor_character_id'] == peer.id and prompt['spell_level'] == 3
    assert [row['spell_slot_level'] for row in prompt['options']] == [3]
    before = await complete_state(db_session, session, hero, peer)
    replay = await client.post(url + '/exploration-reaction', headers=headers, json=absorb)
    assert replay.status_code == 200 and replay.json() == waiting.json(), replay.text
    changed = await client.post(url + '/exploration-reaction', headers=headers,
        json={**absorb, 'spell_slot_level': 1})
    assert changed.status_code == 409, changed.text
    wrong = await client.post(url + '/exploration-reaction', headers=headers, json={
        'prompt_id': prompt['id'], 'character_id': hero.id, 'reaction_type': 'counterspell', 'spell_slot_level': 3})
    assert wrong.status_code in {400, 403, 409}, wrong.text
    assert await complete_state(db_session, session, hero, peer) == before
    choice = {'prompt_id': prompt['id'], 'character_id': peer.id, 'reaction_type': reaction}
    if reaction == 'counterspell':
        choice['spell_slot_level'] = 3
    final = await client.post(url + '/exploration-reaction', headers=headers, json=choice)
    assert final.status_code == 200, final.text
    assert not final.json()['exploration_reaction_prompt']
    await complete_state(db_session, session, hero, peer)
    assert hero.hp_current == 100 - damage
    assert hero.spell_slots == {'1st': 2, '3rd': 0}
    assert peer.spell_slots == {'3rd': 1 if reaction == 'counterspell' else 2}
    assert set(budget(session).used) == {hero.id, *([peer.id] if reaction == 'counterspell' else [])}
    event = journal(session)['events'][return_id]
    assert event['phase'] == 'completed' and event['result']['final_damage'] == damage
    assert event['hazard'] == original_hazard and event['save'] == original_save
    assert not session.combat_active and world_tick(session) == 0
    terminal = await complete_state(db_session, session, hero, peer)
    for path, body in [('/banishment-returns', parent), ('/exploration-reaction', absorb),
            ('/exploration-reaction', choice)]:
        one = await client.post(url + path, headers=headers, json=body)
        two = await client.post(url + path, headers=headers, json=body)
        assert one.status_code == two.status_code == 200, (one.text, two.text)
        assert one.json() == two.json()
        if path == '/banishment-returns':
            assert one.json()['status'] == 'completed' and one.json()['damage'] == damage
        else:
            assert not one.json()['exploration_reaction_prompt']
        if body == choice:
            assert one.json() == final.json()
        public_only(one.json())
    last = await client.get(url, headers=headers)
    assert last.status_code == 200, last.text
    for response in [waiting, final, last]:
        public_only(response.json())
    assert await complete_state(db_session, session, hero, peer) == terminal
    assert sorted(rolls) == [(6, 6), (6, 6), (20, 1)] and not any(queues.values())


@pytest.mark.parametrize('blocked', ['invisible', 'wall', 'unknown_geometry'])
async def test_unseen_world_absorb_cast_does_not_offer_counter_or_spend_observer(
        client, db_session, world_counter, blocked):
    session, hero, peer, headers, return_id, queues, rolls, _ = world_counter
    state = read_gameplay_state(session)
    if blocked == 'invisible':
        hero.conditions = [*(hero.conditions or []), 'invisible']
    elif blocked == 'wall':
        position = state.world.physical_scene.positions[peer.id]
        state.world.physical_scene.grid_data = {f'{position.x}_{position.y}': 'wall'}
    else:
        state.world.physical_scene = None
    write_gameplay_state(session, state)
    await db_session.commit()
    url, parent, absorb, done = await begin_absorb(client, world_counter)
    assert not done.json()['exploration_reaction_prompt']
    terminal = await complete_state(db_session, session, hero, peer)
    assert hero.hp_current == 94 and hero.spell_slots == {'1st': 2, '3rd': 0}
    assert peer.spell_slots == {'3rd': 2} and set(budget(session).used) == {hero.id}
    assert journal(session)['events'][return_id]['phase'] == 'completed'
    assert world_tick(session) == 0
    replay = await client.post(url + '/exploration-reaction', headers=headers, json=absorb)
    assert replay.status_code == 200 and replay.json() == done.json()
    original = await client.post(url + '/banishment-returns', headers=headers, json=parent)
    assert original.status_code == 200 and original.json()['damage'] == 6
    fresh = await client.get(url, headers=headers)
    assert fresh.status_code == 200
    for response in [done, replay, original, fresh]:
        public_only(response.json())
    assert await complete_state(db_session, session, hero, peer) == terminal
    assert sorted(rolls) == [(6, 6), (6, 6), (20, 1)] and not any(queues.values())

async def test_current_wall_revokes_paid_counter_option_but_original_decline_still_resolves(
        client, db_session, world_counter):
    session, hero, peer, headers, _, queues, rolls, _ = world_counter
    url, parent, absorb, waiting = await begin_absorb(client, world_counter)
    prompt = waiting.json()['exploration_reaction_prompt']
    assert prompt['type'] == 'counterspell' and prompt['options']
    await db_session.refresh(session)
    state = read_gameplay_state(session)
    position = state.world.physical_scene.positions[peer.id]
    state.world.physical_scene.grid_data = {f'{position.x}_{position.y}': 'wall'}
    write_gameplay_state(session, state)
    await db_session.commit()
    before = await complete_state(db_session, session, hero, peer)
    assert hero.hp_current == 100 and hero.spell_slots['3rd'] == 0
    fresh = await client.get(url, headers=headers)
    assert fresh.status_code == 200, fresh.text
    current = fresh.json()['game_state']['pending_exploration_reaction']
    assert current['id'] == prompt['id'] and not current['options']
    replay = await client.post(url + '/exploration-reaction', headers=headers, json=absorb)
    assert replay.status_code == 200, replay.text
    assert not replay.json()['exploration_reaction_prompt']['options']
    choice = {'prompt_id': prompt['id'], 'character_id': peer.id,
        'reaction_type': 'counterspell', 'spell_slot_level': 3}
    rejected = await client.post(url + '/exploration-reaction', headers=headers, json=choice)
    assert rejected.status_code == 409, rejected.text
    assert await complete_state(db_session, session, hero, peer) == before
    decline = {k: v for k, v in choice.items() if k != 'spell_slot_level'}
    decline['reaction_type'] = 'decline'
    done = await client.post(url + '/exploration-reaction', headers=headers, json=decline)
    assert done.status_code == 200 and not done.json()['exploration_reaction_prompt'], done.text
    terminal = await complete_state(db_session, session, hero, peer)
    assert hero.hp_current == 94 and peer.spell_slots == {'3rd': 2}
    assert world_tick(session) == 0 and set(budget(session).used) == {hero.id}
    second = await client.post(url + '/exploration-reaction', headers=headers, json=decline)
    assert second.status_code == 200 and second.json() == done.json()
    result = await client.post(url + '/banishment-returns', headers=headers, json=parent)
    assert result.status_code == 200 and result.json()['damage'] == 6
    for response in [waiting, fresh, replay, done, second, result]:
        public_only(response.json())
    assert await complete_state(db_session, session, hero, peer) == terminal
    assert sorted(rolls) == [(6, 6), (6, 6), (20, 1)] and not any(queues.values())

async def test_two_world_observers_counter_each_other_and_restore_paid_absorb_once(
        client, db_session, world_counter):
    session, hero, peer, headers, return_id, queues, rolls, _ = world_counter
    second = await companion(db_session, session, hero)
    second.name, second.is_player, second.user_id = 'Second counter observer 165', True, session.user_id
    second.char_class, second.level = 'Wizard', 7
    second.derived = calc_derived('Wizard', 7, second.ability_scores)
    second.known_spells = second.prepared_spells = ['Counterspell']
    second.spell_slots = {'3rd': 2}
    session.game_state = {**session.game_state, 'companion_ids': [peer.id, second.id]}
    state = read_gameplay_state(session)
    point = state.world.physical_scene.positions[hero.id]
    scene(session, hero, {hero.id: point.model_dump(),
        peer.id: {'x': point.x + 1, 'y': point.y},
        second.id: {'x': point.x, 'y': point.y + 1}})
    await db_session.commit()
    url, parent, absorb, first = await begin_absorb(client, world_counter)
    prompt = first.json()['exploration_reaction_prompt']
    observers = {peer.id: peer, second.id: second}
    assert prompt['type'] == 'counterspell' and prompt['reactor_character_id'] in observers
    counter_one = {'prompt_id': prompt['id'], 'character_id': prompt['reactor_character_id'],
        'reaction_type': 'counterspell', 'spell_slot_level': 3}
    waiting = await client.post(url + '/exploration-reaction', headers=headers, json=counter_one)
    assert waiting.status_code == 200, waiting.text
    await db_session.refresh(hero)
    assert hero.hp_current == 100 and hero.spell_slots == {'1st': 2, '3rd': 0}
    prompt_two = waiting.json()['exploration_reaction_prompt']
    assert prompt_two['type'] == 'counterspell' and prompt_two['spell_level'] == 3
    assert prompt_two['reactor_character_id'] in observers and prompt_two['reactor_character_id'] != counter_one['character_id']
    assert prompt_two['caster_id'] == counter_one['character_id']
    assert prompt_two['id'] != prompt['id']
    for actor in observers.values():
        await db_session.refresh(actor)
        assert actor.spell_slots == {'3rd': 1 if actor.id == counter_one['character_id'] else 2}
    wait_state = await complete_state(db_session, session, hero, peer)
    wait_second = deepcopy(second.spell_slots)
    replay_wait = await client.post(url + '/exploration-reaction', headers=headers, json=counter_one)
    assert replay_wait.status_code == 200 and replay_wait.json() == waiting.json()
    assert await complete_state(db_session, session, hero, peer) == wait_state
    await db_session.refresh(second)
    assert second.spell_slots == wait_second
    counter_two = {'prompt_id': prompt_two['id'], 'character_id': prompt_two['reactor_character_id'],
        'reaction_type': 'counterspell', 'spell_slot_level': 3}
    done = await client.post(url + '/exploration-reaction', headers=headers, json=counter_two)
    assert done.status_code == 200 and not done.json()['exploration_reaction_prompt'], done.text
    terminal = await complete_state(db_session, session, hero, peer)
    await db_session.refresh(second)
    terminal_second = deepcopy((second.hp_current, second.spell_slots, second.class_resources))
    assert hero.hp_current == 94 and hero.spell_slots == {'1st': 2, '3rd': 0}
    assert peer.spell_slots == second.spell_slots == {'3rd': 1}
    assert set(budget(session).used) == {hero.id, peer.id, second.id}
    assert journal(session)['events'][return_id]['result']['final_damage'] == 6
    assert world_tick(session) == 0 and not session.combat_active
    for path, body in [('/banishment-returns', parent), ('/exploration-reaction', absorb),
            ('/exploration-reaction', counter_one), ('/exploration-reaction', counter_two)]:
        one = await client.post(url + path, headers=headers, json=body)
        two = await client.post(url + path, headers=headers, json=body)
        assert one.status_code == two.status_code == 200, (one.text, two.text)
        assert one.json() == two.json()
        if path == '/banishment-returns':
            assert one.json()['status'] == 'completed' and one.json()['damage'] == 6
        else:
            assert not one.json()['exploration_reaction_prompt']
        if body == counter_two:
            assert one.json() == done.json()
        public_only(one.json())
    fresh = await client.get(url, headers=headers)
    assert fresh.status_code == 200
    for response in [first, waiting, replay_wait, done, fresh]:
        public_only(response.json())
    assert await complete_state(db_session, session, hero, peer) == terminal
    await db_session.refresh(second)
    assert (second.hp_current, second.spell_slots, second.class_resources) == terminal_second
    assert sorted(rolls) == [(6, 6), (6, 6), (20, 1)] and not any(queues.values())
