"""Settled boss damage waits for Rebuke counters without rerunning its action."""
import asyncio
from copy import deepcopy

import pytest

from services.character_control_service import set_character_control
from services.combat_legendary_continuation_service import FRAME
from services.gameplay_domain import read_gameplay_state
from tests.integration.test_incoming_attack_timing import incoming_battle  # noqa: F401
from tests.integration.test_protection_style import protection_battle, choice as guard_choice  # noqa: F401
from tests.integration.test_legendary_protection import battle as legendary_battle  # noqa: F401
from tests.integration.test_legendary_defense_counterspell import battle, boss_kind, assert_boss_paid, start  # noqa: F401
from tests.integration.test_movement_defense_counterspell import arm_counters
from tests.integration.test_long_casting_counterspell import choice, prompt, react
from tests.integration.test_movement_incoming_reactions import choice as hit_choice

pytestmark = pytest.mark.integration


async def begin(client, db, fixture, intent, dice, *, guarded=True, cast_now=True):
    s, guard, combat, headers, _, ward = fixture
    ward.user_id = guard.user_id
    set_character_control(s, ward, user_id=guard.user_id)
    ward.known_spells, ward.prepared_spells = ['Hellish Rebuke'], []
    ward.spell_slots = {'1st': 2, '4th': 1}
    ward.derived = {**ward.derived, 'spell_save_dc': 17}
    ward.equipment = {}
    if not guarded: guard.equipment = {}
    s.game_state = {**s.game_state, 'enemies': [{**s.game_state['enemies'][0], 'hp_current': 100}]}
    await db.commit()
    dice(d20=[18, 18], damage=[6])
    root, first = await start(client, fixture, intent)
    guard_body = None
    if guarded:
        guard_body = guard_choice(guard, combat, first['reaction_prompt'])
        first = await react(client, s, headers, guard_body)
    peer = await arm_counters(db, s, combat, ward)
    incoming = combat.turn_states[ward.id]['pending_attack_reaction']
    assert incoming['resolution_stage'] == 'after_damage' and ward.hp_current == 24
    cast = {**hit_choice(ward, combat, incoming, 'hellish_rebuke'), 'spell_slot_level': 4}
    if cast_now:
        waiting = await react(client, s, headers, cast)
        assert waiting['pending_counterspell'] and waiting['pending_save'], waiting
        await react(client, s, headers, choice(peer, combat, await prompt(client, s, peer, headers), 'decline'))
    return root, guard_body, cast, peer


@pytest.mark.parametrize('guarded', [False, True])
@pytest.mark.parametrize('reply', ['counterspell', 'decline'])
async def test_boss_hit_and_cost_survive_rebuke_counter_once(client, db_session, battle,
        boss_window_intent, combat_server_dice, guarded, reply):
    s, guard, combat, headers, decision, ward = battle
    root, protection, cast, peer = await begin(client, db_session, battle, boss_window_intent,
        combat_server_dice, guarded=guarded)
    url = f'/game/combat/{s.id}'
    old = await client.post(url+f'/{boss_kind(s)}-action', headers=headers, json=root)
    assert old.status_code == 200 and old.json()['pending_counterspell'], old.text
    attack = old.json()['dice_result']['attack']
    await db_session.refresh(s)
    window = next(iter(read_gameplay_state(s).adjudication.instant_counter_windows.values()))
    assert window.cast_state['parent_kind'] == 'legendary_rebuke'
    combat_server_dice(d20=[1 if reply == 'counterspell' else 20], damage=[4])
    counter = choice(peer, combat, await prompt(client, s, peer, headers), reply,
        spell_slot_level=4 if reply == 'counterspell' else None)
    results = await asyncio.gather(*(client.post(url+'/reaction', headers=headers, json=counter) for _ in range(2)))
    assert all(r.status_code == 200 for r in results), [r.text for r in results]
    assert results[0].json() == results[1].json()
    done = results[0].json()
    assert not done['pending_counterspell'] and not done['pending_save']
    assert done['reaction_effect']['damage_dealt'] == (20 if reply == 'counterspell' else 0)
    for obj in (s, combat, ward, peer, guard): await db_session.refresh(obj)
    assert ward.hp_current == 24 and ward.spell_slots == {'1st': 2, '4th': 0}
    assert s.game_state['enemies'][0]['hp_current'] == (80 if reply == 'counterspell' else 100)
    assert peer.spell_slots['4th'] == int(reply == 'decline')
    assert_boss_paid(s)
    assert not combat.turn_states['enemy'].get(FRAME)
    assert not read_gameplay_state(s).adjudication.instant_counter_windows
    final = (await client.post(url+f'/{boss_kind(s)}-action', headers=headers, json=root)).json()
    assert not final['pending_save'] and final['total_damage'] == 6 and final['target_new_hp'] == 24
    assert final['dice_result']['attack'] == attack and attack['d20'] == 18
    for body in (protection, cast, counter):
        if body:
            saved = await react(client, s, headers, body)
            assert not saved.get('pending_save') and not saved.get('pending_counterspell')
    assert decision.await_count == 0


@pytest.mark.parametrize('phase', ['cast', 'counter'])
@pytest.mark.parametrize('fault', ['effect', 'before_commit', 'after_commit'])
async def test_boss_and_rebuke_commit_together(client, db_session, battle, boss_window_intent,
        combat_server_dice, monkeypatch, phase, fault):
    from sqlalchemy.ext.asyncio import AsyncSession
    from services import rebuke_counterspell_service as rules
    s, _, combat, headers, _, ward = battle
    root, protection, cast, peer = await begin(client, db_session, battle, boss_window_intent,
        combat_server_dice, cast_now=phase != 'cast')
    body = cast if phase == 'cast' else choice(peer, combat,
        await prompt(client, s, peer, headers), 'counterspell', spell_slot_level=4)
    method = 'continue_cast' if phase == 'cast' else 'resolve_cast'
    original, commit = getattr(rules, method), AsyncSession.commit
    async def fail_effect(*args, **kwargs):
        await original(*args, **kwargs)
        raise RuntimeError('Boss rebuke fault')
    async def fail_commit(db):
        if fault == 'after_commit': await commit(db)
        raise RuntimeError('Boss rebuke fault')
    monkeypatch.setattr(rules, method, fail_effect if fault == 'effect' else original)
    monkeypatch.setattr(AsyncSession, 'commit', fail_commit if fault != 'effect' else commit)
    combat_server_dice(d20=[1], damage=[4])
    with pytest.raises(RuntimeError, match='Boss rebuke fault'):
        await react(client, s, headers, body)
    monkeypatch.setattr(rules, method, original)
    monkeypatch.setattr(AsyncSession, 'commit', commit)
    for obj in (s, combat, ward, peer): await db_session.refresh(obj)
    assert ward.hp_current == 24 and ward.spell_slots['4th'] == int(phase == 'cast' and fault != 'after_commit')
    assert s.game_state['enemies'][0]['hp_current'] == (80 if phase == 'counter' and fault == 'after_commit' else 100)
    assert_boss_paid(s)
    combat_server_dice(d20=[1], damage=[4])
    done = await react(client, s, headers, body)
    if phase == 'cast':
        await react(client, s, headers, choice(peer, combat, await prompt(client, s, peer, headers), 'decline'))
        done = await react(client, s, headers, choice(peer, combat,
            await prompt(client, s, peer, headers), 'counterspell', spell_slot_level=4))
    assert not done['pending_save'] and done['reaction_effect']['damage_dealt'] == 20
    for body in (protection, cast): assert not (await react(client, s, headers, body))['pending_save']
    root = (await client.post(f'/game/combat/{s.id}/{boss_kind(s)}-action', headers=headers, json=root)).json()
    assert root['total_damage'] == 6 and not root['pending_counterspell']


@pytest.mark.parametrize('change', ['frame', 'attack', 'damage', 'return', 'marker'])
async def test_replaced_boss_frame_or_original_receipt_is_not_overwritten(client, db_session, battle,
        boss_window_intent, combat_server_dice, change):
    from services.gameplay_domain import write_gameplay_state
    from tests.integration.test_legendary_defense_counterspell import prepare_banished_traveler
    s, _, combat, headers, _, ward = battle
    if change == 'return':
        await prepare_banished_traveler(db_session, battle)
        # Preserve this concentration through the original six-point injury.
        ward.derived = {**ward.derived, 'con_save_bonus': 30}
        await db_session.commit()
    root, _, cast, peer = await begin(client, db_session, battle, boss_window_intent, combat_server_dice)
    p = await prompt(client, s, peer, headers)
    for obj in (s, combat): await db_session.refresh(obj)
    state = read_gameplay_state(s)
    window = next(iter(state.adjudication.instant_counter_windows.values()))
    key = window.cast_state['boss_receipt']['key']
    if change in {'attack', 'damage'}:
        record = state.adjudication.combat_commands[key]
        if change == 'attack': record.response['dice_result']['attack']['d20'] = 2
        else: record.response['total_damage'] = 77
        write_gameplay_state(s, state)
    elif change == 'frame':
        states = deepcopy(combat.turn_states)
        states['enemy'][FRAME]['spent']['action']['id'] = 'replacement'
        combat.turn_states = states
    elif change == 'return':
        grid = deepcopy(combat.grid_data)
        grid['_boss_return_resolution']['key'] = 'replacement'
        combat.grid_data = grid
    else:
        states = deepcopy(combat.turn_states)
        states[ward.id]['pending_defense_cast'] = {'counterspell_id': 'replacement'}
        combat.turn_states = states
    await db_session.commit()
    parent = deepcopy(read_gameplay_state(s).adjudication.combat_commands[key].response)
    frame, grid = deepcopy(combat.turn_states['enemy'][FRAME]), deepcopy(combat.grid_data)
    rejected = await client.post(f'/game/combat/{s.id}/reaction', headers=headers,
        json=choice(peer, combat, p, 'counterspell', spell_slot_level=4))
    assert rejected.status_code == 409, rejected.text
    done = await react(client, s, headers, choice(peer, combat, p, 'decline'))
    assert done['reaction_effect']['cancelled'] and not done['pending_counterspell']
    for obj in (s, combat, ward, peer): await db_session.refresh(obj)
    assert s.game_state['enemies'][0]['hp_current'] == 100 and ward.hp_current == 24
    assert ward.spell_slots['4th'] == 0 and peer.spell_slots['4th'] == 1
    assert combat.turn_states['enemy'][FRAME] == frame and combat.grid_data == grid
    assert read_gameplay_state(s).adjudication.combat_commands[key].response == parent
    assert not (await react(client, s, headers, cast))['pending_counterspell']


@pytest.mark.parametrize('never', [False, True])
async def test_ai_takeover_finishes_original_boss_without_model(client, db_session, battle,
        boss_window_intent, combat_server_dice, never):
    from services.character_control_service import reconcile_control_change
    s, _, combat, headers, decision, ward = battle
    root, protection, cast, peer = await begin(client, db_session, battle, boss_window_intent, combat_server_dice)
    for obj in (s, combat, peer): await db_session.refresh(obj)
    if never: peer.class_resources = {'counterspell_policy': 'never'}
    set_character_control(s, peer, user_id=None)
    combat_server_dice(d20=[20 if never else 1], damage=[4])
    assert await reconcile_control_change(db_session, s)
    await db_session.commit()
    for obj in (s, combat, ward, peer): await db_session.refresh(obj)
    assert ward.hp_current == 24 and peer.spell_slots['4th'] == int(never)
    assert s.game_state['enemies'][0]['hp_current'] == (100 if never else 80)
    for body in (protection, cast): assert not (await react(client, s, headers, body))['pending_save']
    assert not (await client.post(f'/game/combat/{s.id}/{boss_kind(s)}-action', headers=headers, json=root)).json()['pending_save']
    assert decision.await_count == 0


async def test_new_controller_owns_cast_counter_and_replays(client, db_session, battle,
        boss_window_intent, combat_server_dice, sample_user):
    from datetime import datetime
    from uuid import uuid4
    from api.auth import create_token
    from models import User, SessionMember
    s, guard, combat, headers, _, ward = battle
    root, _, cast, peer = await begin(client, db_session, battle, boss_window_intent, combat_server_dice)
    p = await prompt(client, s, peer, headers)
    for obj in (s, combat, ward, peer): await db_session.refresh(obj)
    guest = User(id=str(uuid4()), username='boss-rebuke-guest', password_hash='unused')
    db_session.add(guest)
    await db_session.flush()
    s.is_multiplayer, s.host_user_id = True, sample_user.id
    db_session.add_all([SessionMember(session_id=s.id, user_id=sample_user.id, role='host', last_seen_at=datetime.utcnow()),
        SessionMember(session_id=s.id, user_id=guest.id, role='player', last_seen_at=datetime.utcnow())])
    for actor in (ward, peer): set_character_control(s, actor, user_id=guest.id)
    await db_session.commit()
    guest_headers = {'Authorization': f'Bearer {create_token(guest.id, guest.username)}'}
    counter = choice(peer, combat, p, 'counterspell', spell_slot_level=4)
    url = f'/game/combat/{s.id}'
    assert p['pending_reaction_id'] not in (await client.get(url, headers=headers)).text
    for body in (cast, counter): assert (await client.post(url+'/reaction', headers=headers, json=body)).status_code == 403
    combat_server_dice(d20=[1], damage=[4])
    done = await react(client, s, guest_headers, counter)
    assert not done['pending_save'] and done['reaction_effect']['damage_dealt'] == 20
    for body in (cast, counter):
        assert not (await react(client, s, guest_headers, body))['pending_save']
        assert (await client.post(url+'/reaction', headers=headers, json=body)).status_code == 403
    assert not (await client.post(url+f'/{boss_kind(s)}-action', headers=headers, json=root)).json()['pending_save']


@pytest.mark.parametrize('who', ['source', 'target'])
async def test_banished_boss_or_defender_closes_only_unsettled_rebuke(client, db_session, battle,
        boss_window_intent, combat_server_dice, monkeypatch, who):
    from tests.integration.test_banishment_defense_recovery import mark_absent
    from tests.integration.test_banishment_hit_protection_recovery import remove_position, forbid_roll
    s, _, combat, headers, _, ward = battle
    root, protection, cast, peer = await begin(client, db_session, battle, boss_window_intent, combat_server_dice)
    p = await prompt(client, s, peer, headers)
    await mark_absent(db_session, s, combat, 'enemy' if who == 'source' else ward)
    await remove_position(db_session, combat, 'enemy' if who == 'source' else ward.id)
    if who == 'target': monkeypatch.setattr('services.dnd_dice.random.randint', forbid_roll)
    else: combat_server_dice(d20=[1], damage=[4])
    done = await react(client, s, headers, choice(peer, combat, p, 'decline'))
    assert not done['pending_save'] and not done['pending_counterspell']
    for obj in (s, ward, combat): await db_session.refresh(obj)
    assert ward.hp_current == 24 and s.game_state['enemies'][0]['hp_current'] == 100
    assert ward.spell_slots['4th'] == 0 and not combat.turn_states['enemy'].get(FRAME)
    for body in (protection, cast): assert not (await react(client, s, headers, body))['pending_save']
    final = (await client.post(f'/game/combat/{s.id}/{boss_kind(s)}-action', headers=headers, json=root)).json()
    assert not final['pending_save'] and final['total_damage'] == 6


@pytest.mark.parametrize('fault', [None, 'before_commit', 'after_commit'])
async def test_rebuke_breaks_boss_concentration_then_returns_traveler_once(client, db_session, battle,
        boss_window_intent, combat_server_dice, monkeypatch, fault):
    from sqlalchemy.ext.asyncio import AsyncSession
    from services.combat_banishment_service import LEDGER_KEY
    from tests.integration.test_legendary_defense_counterspell import prepare_banished_traveler
    s, _, combat, headers, _, ward = battle
    traveler = await prepare_banished_traveler(db_session, battle, caster_id='enemy')
    root, protection, cast, peer = await begin(client, db_session, battle, boss_window_intent, combat_server_dice)
    counter = choice(peer, combat, await prompt(client, s, peer, headers), 'counterspell', spell_slot_level=4)
    combat_server_dice(d20=[1, 1, 1], damage=[4])
    if fault:
        commit = AsyncSession.commit
        async def fail_commit(db):
            if fault == 'after_commit': await commit(db)
            raise RuntimeError('Rebuke return commit fault')
        monkeypatch.setattr(AsyncSession, 'commit', fail_commit)
        with pytest.raises(RuntimeError, match='Rebuke return commit fault'):
            await react(client, s, headers, counter)
        monkeypatch.setattr(AsyncSession, 'commit', commit)
        for obj in (s, combat, peer, traveler): await db_session.refresh(obj)
        committed = fault == 'after_commit'
        assert peer.spell_slots['4th'] == int(not committed)
        assert s.game_state['enemies'][0]['hp_current'] == (80 if committed else 100)
        assert s.game_state['enemies'][0].get('concentration') == (None if committed else 'Banishment')
        assert (traveler.id in combat.entity_positions) == committed
        assert traveler.hp_current == 60
        combat_server_dice(d20=[1, 1, 1], damage=[4])
    waiting = await react(client, s, headers, counter)
    assert waiting['pending_save'] and not waiting['pending_counterspell'], waiting
    p = waiting['reaction_prompt']
    assert p['reactor_character_id'] == traveler.id and p['trigger'] == 'failed_saving_throw'
    for body in (protection, cast, counter): assert (await react(client, s, headers, body))['pending_save']
    hazard = hit_choice(traveler, combat, p, 'decline')
    done = await react(client, s, headers, hazard)
    assert not done['pending_save'] and not done['pending_counterspell']
    for body in (protection, cast, counter, hazard):
        replay = await react(client, s, headers, body)
        assert not replay['pending_save'] and not replay['pending_counterspell']
    for obj in (s, combat, ward, traveler): await db_session.refresh(obj)
    assert ward.hp_current == 24 and traveler.hp_current == 56
    assert traveler.class_resources['indomitable_remaining'] == 2
    assert combat.entity_positions[traveler.id] == {'x': 10, 'y': 8}
    assert combat.grid_data[LEDGER_KEY]['casts']['legendary-counter-return']['targets'][traveler.id]['return_event']['status'] == 'complete'
    assert not combat.grid_data.get('_boss_return_resolution') and not combat.turn_states['enemy'].get(FRAME)
    final = (await client.post(f'/game/combat/{s.id}/{boss_kind(s)}-action', headers=headers, json=root)).json()
    assert final['total_damage'] == 6 and not final['pending_save'] and len(final['banishment_return']['hazards']) == 1
    assert_boss_paid(s)


@pytest.mark.parametrize('mode', ['no_counters', 'legacy_kind', 'legendary_resistance'])
async def test_boss_rebuke_legacy_and_save_boundaries(client, db_session, battle, boss_window_intent,
        combat_server_dice, mode):
    s, _, combat, headers, _, ward = battle
    root, protection, cast, peer = await begin(client, db_session, battle, boss_window_intent,
        combat_server_dice, cast_now=False)
    if mode == 'no_counters':
        peer.known_spells = peer.prepared_spells = []
        s.game_state = {**s.game_state, 'enemies': [{**e, 'known_spells': []} for e in s.game_state['enemies']]}
    elif mode == 'legacy_kind' and boss_kind(s) == 'legendary':
        states = deepcopy(combat.turn_states)
        states['enemy'][FRAME].pop('kind', None)
        combat.turn_states = states
    elif mode == 'legendary_resistance':
        s.game_state = {**s.game_state, 'enemies': [
            {**e, 'legendary_resistances': 3, 'legendary_resistances_remaining': 3} if e['id'] == 'enemy' else e
            for e in s.game_state['enemies']]}
    await db_session.commit()
    combat_server_dice(d20=[1], damage=[4])
    done = await react(client, s, headers, cast)
    if mode != 'no_counters':
        await react(client, s, headers, choice(peer, combat, await prompt(client, s, peer, headers), 'decline'))
        done = await react(client, s, headers, choice(peer, combat,
            await prompt(client, s, peer, headers), 'counterspell', spell_slot_level=4))
    damage = 10 if mode == 'legendary_resistance' else 20
    assert done['reaction_effect']['damage_dealt'] == damage and not done['pending_save']
    for obj in (s, combat, ward): await db_session.refresh(obj)
    boss = s.game_state['enemies'][0]
    assert boss['hp_current'] == 100 - damage and ward.hp_current == 24 and ward.spell_slots['4th'] == 0
    if mode == 'legendary_resistance': assert boss['legendary_resistances_remaining'] == 2
    for body in (protection, cast): assert not (await react(client, s, headers, body))['pending_save']
    final = (await client.post(f'/game/combat/{s.id}/{boss_kind(s)}-action', headers=headers, json=root)).json()
    assert not final['pending_save'] and final['total_damage'] == 6 and not combat.turn_states['enemy'].get(FRAME)
    assert_boss_paid(s)
