"""World return hazards preserve original dice before an Absorb choice."""
from collections import deque
from copy import deepcopy

import pytest
from sqlalchemy import select

from models import GameLog
from services.banishment_continuation_service import LEDGER, records
from services.dnd_rules import calc_derived
from services.exploration_reaction_service import pending_exploration_reaction
from services.long_casting_clock_service import world_tick
from services.world_banishment_return_service import LEDGER as JOURNAL, journal
from tests.integration.test_fighter_advanced_endpoints import fighter_battle  # noqa: F401
from tests.integration.test_world_banishment_returns import command, prepare

pytestmark = pytest.mark.integration


def public_only(value):
    if isinstance(value, dict):
        assert not {LEDGER, JOURNAL, '_world_banishment_return',
            '_world_absorb', '_world_absorb_snapshot', '_world_absorb_origin', 'world_absorb_snapshot',
            '_concentration_check', 'hazard_absorb', 'condition_sources'}.intersection(value), value
        for child in value.values():
            public_only(child)
    elif isinstance(value, list):
        for child in value:
            public_only(child)


async def saved_state(db, session, hero):
    await db.refresh(session)
    await db.refresh(hero)
    logs = list((await db.scalars(select(GameLog.id).where(GameLog.session_id == session.id))).all())
    return deepcopy((session.game_state, session.session_revision, session.combat_revision,
        session.combat_active, hero.hp_current, hero.spell_slots, hero.class_resources,
        hero.conditions, hero.condition_durations, hero.concentration, sorted(logs)))


@pytest.mark.parametrize('reaction,damage', [('absorb_elements', 6), ('decline', 12)])
async def test_world_return_absorb_keeps_original_hazard_and_exact_receipts(
        client, db_session, fighter_battle, monkeypatch, reaction, damage):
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
    arena = ledger['casts'][key]['arena']
    for hazard in arena['grid_data'].values():
        hazard['damage_dice'] = '2d6'
    session.game_state = {**session.game_state, LEDGER: ledger}
    await db_session.commit()
    queues, rolls = {6: deque([6, 6]), 20: deque([1])}, []

    def original_die(low, high):
        assert low == 1 and queues.get(high), ('unexpected die', low, high, rolls)
        value = queues[high].popleft()
        rolls.append((high, value))
        return value

    monkeypatch.setattr(dnd_dice.random, 'randint', original_die)
    url = f'/game/sessions/{session.id}'
    original = command(hero, return_id)
    first = await client.post(url + '/banishment-returns', headers=headers, json=original)
    assert first.status_code == 200, first.text
    await db_session.refresh(hero)
    assert hero.hp_current == 100 and first.json()['status'] == 'awaiting_choice', (
        'World return elemental injury must wait before HP changes', hero.hp_current, first.json())
    await db_session.refresh(session)
    event = deepcopy(journal(session)['events'][return_id])
    assert event['target_id'] == target_id and not event['result']
    assert event['save']['d20'] == 1 and not event['save']['success']
    assert records(session)['casts'][key]['cast']['targets'][target_id]['status'] == 'returned'
    assert sorted(rolls) == [(6, 6), (6, 6), (20, 1)]
    assert hero.spell_slots == {'1st': 2, '3rd': 1}
    view = await client.get(url, headers=headers)
    assert view.status_code == 200, view.text
    public_only(view.json())
    prompt = view.json()['game_state']['pending_exploration_reaction']
    assert prompt['type'] == 'absorb_elements'
    assert sorted(option['spell_slot_level'] for option in prompt['options']
        if option['type'] == 'absorb_elements') == [1, 3]
    assert prompt['id'] == pending_exploration_reaction(session)['id']
    before = await saved_state(db_session, session, hero)
    waiting_replay = await client.post(url + '/banishment-returns', headers=headers, json=original)
    assert waiting_replay.status_code == 200 and waiting_replay.json() == first.json()
    assert await saved_state(db_session, session, hero) == before
    choice = {'prompt_id': prompt['id'], 'character_id': hero.id, 'reaction_type': reaction}
    if reaction == 'absorb_elements':
        choice['spell_slot_level'] = 3
    done = await client.post(url + '/exploration-reaction', headers=headers, json=choice)
    assert done.status_code == 200, done.text
    public_only(done.json())
    assert not done.json()['exploration_reaction_prompt']
    await saved_state(db_session, session, hero)
    assert hero.hp_current == 100 - damage
    assert hero.spell_slots == {'1st': 2, '3rd': int(reaction == 'decline')}
    assert journal(session)['events'][return_id]['hazard'] == event['hazard']
    assert journal(session)['events'][return_id]['save'] == event['save']
    assert journal(session)['events'][return_id]['phase'] == 'completed'
    assert records(session)['casts'][key]['phase'] == 'finished'
    assert world_tick(session) == 0 and not session.combat_active
    terminal = await saved_state(db_session, session, hero)
    if reaction == 'absorb_elements':
        changed = await client.post(url + '/exploration-reaction', headers=headers,
            json={**choice, 'spell_slot_level': 1})
        assert changed.status_code == 409, changed.text
        assert await saved_state(db_session, session, hero) == terminal
    children = [await client.post(url + '/exploration-reaction', headers=headers, json=choice) for _ in range(2)]
    assert all(child.status_code == 200 and child.json() == done.json() for child in children)
    parents = [await client.post(url + '/banishment-returns', headers=headers, json=original) for _ in range(2)]
    assert all(parent.status_code == 200 and parent.json()['status'] == 'completed'
        and parent.json()['damage'] == damage for parent in parents)
    assert parents[0].json() == parents[1].json()
    final = await client.get(url, headers=headers)
    assert final.status_code == 200, final.text
    for response in [first, done, *children, *parents, final]:
        public_only(response.json())
    assert await saved_state(db_session, session, hero) == terminal
    assert not any(queues.values()) and sorted(rolls) == [(6, 6), (6, 6), (20, 1)]
