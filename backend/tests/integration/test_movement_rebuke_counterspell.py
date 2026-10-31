"""Settled movement damage survives Rebuke counter choices and exact retries."""
import asyncio
from copy import deepcopy
from unittest.mock import Mock

import pytest

from services.combat_movement_frame_service import PENDING_MOVE
from services.gameplay_domain import read_gameplay_state
from tests.integration.test_incoming_attack_timing import incoming_battle  # noqa: F401
from tests.integration.test_movement_incoming_reactions import prepare, choice as cast_choice
from tests.integration.test_movement_defense_counterspell import arm_counters
from tests.integration.test_long_casting_counterspell import choice, prompt, react
from tests.integration.test_character_rebuke import begin as ready_begin, cross_ready  # noqa: F401

pytestmark = pytest.mark.integration


async def begin(client, db, battle, dice, *, sentinel=False, start=True):
    s, hero, combat, headers, _ = battle
    root = await prepare(db, battle, sentinel=sentinel)
    hero.known_spells = ['Hellish Rebuke']
    hero.spell_slots = {'1st': 2, '4th': 1}
    hero.class_resources = {}
    hero.equipment = {}
    await db.commit()
    dice(d20=[19], damage=[4])
    url = f'/game/combat/{s.id}'
    first = await client.post(url + '/move', headers=headers, json=root)
    assert first.status_code == 200, first.text
    first = first.json()
    assert first['pending_movement']
    peer = await arm_counters(db, s, combat, hero)
    incoming = combat.turn_states[hero.id]['pending_attack_reaction']
    cast = {**cast_choice(hero, combat, incoming, 'hellish_rebuke'), 'spell_slot_level': 4}
    raw = incoming['events'][0]['damage']
    before_hp = hero.hp_current
    if not start:
        return url, root, cast, peer, raw, before_hp
    started = await react(client, s, headers, cast)
    assert started['pending_counterspell'] and started['pending_movement'], started
    assert started['dice_roll'] is None
    if started['reaction_prompt']['caster_id'] == hero.id:
        await react(client, s, headers, choice(peer, combat, await prompt(client, s, peer, headers), 'decline'))
    return url, root, cast, peer, raw, before_hp


@pytest.mark.parametrize('reply', ['counterspell', 'decline'])
@pytest.mark.parametrize('sentinel', [False, True])
async def test_original_hit_route_and_cost_survive_counter_and_duplicate(client, db_session,
        incoming_battle, combat_server_dice, monkeypatch, reply, sentinel):
    from services import hellish_rebuke_service as rules
    rolls = Mock(wraps=rules.roll_dice)
    monkeypatch.setattr(rules, 'roll_dice', rolls)
    s, hero, combat, headers, decision = incoming_battle
    url, root, cast, peer, raw, before_hp = await begin(client, db_session, incoming_battle,
        combat_server_dice, sentinel=sentinel)
    assert rolls.call_count == 0
    for obj in (s, combat, hero): await db_session.refresh(obj)
    assert hero.hp_current == before_hp == 30 - raw
    assert hero.spell_slots == {'1st': 2, '4th': 0}
    assert combat.entity_positions[hero.id] == {'x': 6, 'y': 5}
    window = next(iter(read_gameplay_state(s).adjudication.instant_counter_windows.values()))
    assert window.cast_state['parent_kind'] == 'movement_rebuke'
    assert {k: v for k, v in window.cast_state['request'].items() if v is not None} == cast  # No server-injected target in receipt fingerprint.
    saved = (await client.post(url + '/move', headers=headers, json=root)).json()
    assert saved['pending_movement'] and saved['reaction_prompt']['trigger'] == 'spell_cast'
    combat_server_dice(d20=[1] if reply == 'counterspell' else [20], damage=[4])
    answer = choice(peer, combat, await prompt(client, s, peer, headers), reply,
        spell_slot_level=4 if reply == 'counterspell' else None)
    results = await asyncio.gather(*(client.post(url + '/reaction', headers=headers, json=answer) for _ in range(2)))
    assert all(r.status_code == 200 for r in results), [r.text for r in results]
    assert results[0].json() == results[1].json()
    done = results[0].json()
    assert not done['pending_movement'] and not done['pending_counterspell']
    damage = 20 if reply == 'counterspell' else 0
    assert done['reaction_effect']['damage_dealt'] == damage
    for obj in (s, combat, hero, peer): await db_session.refresh(obj)
    assert hero.hp_current == before_hp and hero.spell_slots == {'1st': 2, '4th': 0}
    assert peer.spell_slots['4th'] == int(reply == 'decline')
    assert s.game_state['enemies'][0]['hp_current'] == 100 - damage
    assert s.game_state['enemies'][1]['spell_slots']['3rd'] == 1
    assert combat.entity_positions[hero.id] == {'x': 6 if sentinel else 8, 'y': 5}
    assert combat.turn_states[hero.id]['movement_used'] == (0 if sentinel else 2)
    assert PENDING_MOVE not in combat.turn_states[hero.id]
    assert not read_gameplay_state(s).adjudication.instant_counter_windows
    attack = done['movement_result']['opportunity_attacks'][0]
    assert attack['damage'] == raw and attack['attack_result']['d20'] == 19
    assert (await react(client, s, headers, cast))['reaction_effect']['damage_dealt'] == damage
    assert (await client.post(url + '/move', headers=headers, json=root)).json() == done['movement_result']
    assert decision.await_count == 0


@pytest.mark.parametrize('save_choice', ['indomitable', 'decline'])
async def test_ready_character_retains_guest_save_after_counter(client, db_session, cross_ready,
        combat_server_dice, save_choice):
    s, hero, attacker, combat, root, host, guest = cross_ready
    url, first, cast = await ready_begin(client, db_session, cross_ready, combat_server_dice)
    peer = await arm_counters(db_session, s, combat, hero)
    hero.spell_slots = {'1st': 2, '4th': 1}
    await db_session.commit()
    cast['spell_slot_level'] = 4
    started = await react(client, s, host, cast)
    assert started['pending_movement'] and started['pending_counterspell']
    await react(client, s, host, choice(peer, combat, await prompt(client, s, peer, host), 'decline'))
    combat_server_dice(d20=[1], damage=[4])
    counter = choice(peer, combat, await prompt(client, s, peer, host), 'counterspell', spell_slot_level=4)
    waiting = await react(client, s, host, counter)
    assert waiting['pending_movement'] and waiting['pending_save']
    guest_state = (await client.get(url, headers=guest)).json()['turn_states'][attacker.id]
    save = guest_state['pending_indomitable']
    answer = cast_choice(attacker, combat, save, save_choice)
    assert (await client.post(url + '/reaction', headers=host, json=answer)).status_code == 403
    combat_server_dice(d20=[20], damage=[4])
    done = await react(client, s, guest, answer)
    assert not done['pending_movement']
    for obj in (hero, attacker, combat): await db_session.refresh(obj)
    assert attacker.hp_current == (20 if save_choice == 'indomitable' else 10)
    assert hero.spell_slots == {'1st': 2, '4th': 0}
    assert combat.turn_states[attacker.id]['attacks_made'] == 2
    assert combat.turn_states[attacker.id]['reaction_used']
    assert PENDING_MOVE not in combat.turn_states[hero.id]
    assert not (await client.post(url + '/move', headers=host, json=root)).json()['pending_movement']
    assert not (await react(client, s, host, cast))['pending_save']
    assert not (await react(client, s, host, counter))['pending_save']


@pytest.mark.parametrize('phase', ['cast', 'counter'])
@pytest.mark.parametrize('fault', ['effect', 'before_commit', 'after_commit'])
async def test_atomic_movement_and_rebuke_receipts_after_failures(client, db_session, incoming_battle,
        combat_server_dice, monkeypatch, phase, fault):
    from sqlalchemy.ext.asyncio import AsyncSession
    from services import rebuke_counterspell_service as rules
    s, hero, combat, headers, _ = incoming_battle
    url, root, cast, peer, raw, before_hp = await begin(client, db_session, incoming_battle,
        combat_server_dice, start=phase != 'cast')
    body = cast if phase == 'cast' else choice(peer, combat,
        await prompt(client, s, peer, headers), 'counterspell', spell_slot_level=4)
    method = 'continue_cast' if phase == 'cast' else 'resolve_paid_enemy_rebuke'
    original, commit = getattr(rules, method), AsyncSession.commit
    async def fail_effect(*args, **kwargs):
        await original(*args, **kwargs)
        raise RuntimeError('movement rebuke fault')
    async def fail_commit(self):
        if fault == 'after_commit': await commit(self)
        raise RuntimeError('movement rebuke fault')
    monkeypatch.setattr(rules, method, fail_effect if fault == 'effect' else original)
    monkeypatch.setattr(AsyncSession, 'commit', fail_commit if fault != 'effect' else commit)
    combat_server_dice(d20=[1], damage=[4])
    with pytest.raises(RuntimeError, match='movement rebuke fault'):
        await react(client, s, headers, body)
    monkeypatch.setattr(rules, method, original)
    monkeypatch.setattr(AsyncSession, 'commit', commit)
    for obj in (s, combat, hero, peer): await db_session.refresh(obj)
    committed = fault == 'after_commit'
    assert hero.hp_current == before_hp
    assert hero.spell_slots['4th'] == int(phase == 'cast' and not committed)
    assert s.game_state['enemies'][0]['hp_current'] == (80 if phase == 'counter' and committed else 100)
    assert combat.entity_positions[hero.id]['x'] == (8 if phase == 'counter' and committed else 6)
    combat_server_dice(d20=[1], damage=[4])
    done = await react(client, s, headers, body)
    if phase == 'cast':
        await react(client, s, headers, choice(peer, combat, await prompt(client, s, peer, headers), 'decline'))
        done = await react(client, s, headers, choice(peer, combat,
            await prompt(client, s, peer, headers), 'counterspell', spell_slot_level=4))
    assert done['reaction_effect']['damage_dealt'] == 20 and not done['pending_movement']
    for obj in (s, combat, hero, peer): await db_session.refresh(obj)
    assert hero.hp_current == before_hp and hero.spell_slots['4th'] == peer.spell_slots['4th'] == 0
    assert s.game_state['enemies'][0]['hp_current'] == 80
    assert combat.entity_positions[hero.id]['x'] == 8
    assert (await client.post(url + '/move', headers=headers, json=root)).json() == done['movement_result']


@pytest.mark.parametrize('change', ['route', 'roll', 'marker', 'end'])
async def test_stale_frame_never_resumes_or_overwrites_replacement(client, db_session, incoming_battle,
        combat_server_dice, change):
    from services.combat_turn_state_service import get_turn_state, save_turn_state
    s, hero, combat, headers, _ = incoming_battle
    _, root, cast, peer, raw, before_hp = await begin(client, db_session, incoming_battle, combat_server_dice)
    p = await prompt(client, s, peer, headers)
    for obj in (s, combat): await db_session.refresh(obj)
    state = get_turn_state(combat, hero.id)
    if change == 'route': state[PENDING_MOVE]['request']['to_x'] += 1
    if change == 'roll': state[PENDING_MOVE]['opportunities'][0]['result']['raw_damage'] += 1
    if change == 'marker': state['pending_defense_cast'] = {'counterspell_id': 'replacement'}
    save_turn_state(combat, hero.id, state)
    if change == 'end':
        from services.long_casting_clock_service import leave_combat_clock
        await leave_combat_clock(db_session, s, combat)
        s.combat_active = False
    await db_session.commit()
    if change != 'end':
        done = await react(client, s, headers, choice(peer, combat, p, 'decline'))
        assert done['reaction_effect']['cancelled']
    saved = await react(client, s, headers, cast)
    assert saved['reaction_effect']['cancelled'] and not saved['pending_counterspell']
    for obj in (s, combat, hero, peer): await db_session.refresh(obj)
    assert hero.hp_current == before_hp and hero.spell_slots['4th'] == 0 and peer.spell_slots['4th'] == 1
    assert s.game_state['enemies'][0]['hp_current'] == 100
    assert combat.entity_positions[hero.id]['x'] == 6
    if change == 'route': assert combat.turn_states[hero.id][PENDING_MOVE]['request']['to_x'] == root['to_x'] + 1
    if change == 'marker': assert combat.turn_states[hero.id]['pending_defense_cast']['counterspell_id'] == 'replacement'


@pytest.mark.parametrize('never', [False, True])
async def test_ai_counter_takeover_resumes_same_movement(client, db_session, incoming_battle,
        combat_server_dice, never):
    from services.character_control_service import set_character_control, reconcile_control_change
    s, hero, combat, headers, decision = incoming_battle
    _, _, cast, peer, raw, before_hp = await begin(client, db_session, incoming_battle, combat_server_dice)
    for obj in (s, combat, peer): await db_session.refresh(obj)
    if never: peer.class_resources = {'counterspell_policy': 'never'}
    set_character_control(s, peer, user_id=None)
    combat_server_dice(d20=[20 if never else 1], damage=[4])
    assert await reconcile_control_change(db_session, s)
    await db_session.commit()
    for obj in (s, combat, hero, peer): await db_session.refresh(obj)
    assert hero.hp_current == before_hp and combat.entity_positions[hero.id]['x'] == 8
    assert peer.spell_slots['4th'] == int(never)
    assert s.game_state['enemies'][0]['hp_current'] == (100 if never else 80)
    assert not (await react(client, s, headers, cast))['pending_movement']
    assert decision.await_count == 0
