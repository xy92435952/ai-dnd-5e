"""An original weapon hit survives countering its victim's new reaction spell."""
import asyncio
from copy import deepcopy
from unittest.mock import Mock

import pytest

from services.combat_active_aftermath_service import FRAME
from services.combat_turn_state_service import get_turn_state, save_turn_state
from services.gameplay_domain import read_gameplay_state
from tests.integration.test_active_after_damage import (  # noqa: F401
    after_battle, hit_battle, active_battle, protection_battle, incoming_battle, begin as attack_begin,
    prompt_for, decision, choice as damage_choice)
from tests.integration.test_movement_defense_counterspell import arm_counters
from tests.integration.test_long_casting_counterspell import choice, prompt, react

pytestmark = pytest.mark.integration


async def prepare(client, db, fixture, dice):
    s, _, combat, headers, ward, actor, _ = fixture
    url, root, hit, cast = await attack_begin(client, fixture, dice)
    ward.user_id = s.user_id
    await db.commit()
    peer = await arm_counters(db, s, combat, ward)
    return url, root, hit, cast, peer


async def begin(client, db, fixture, dice):
    s, _, combat, headers, _, _, _ = fixture
    url, root, hit, cast, peer = await prepare(client, db, fixture, dice)
    result = await react(client, s, headers, cast)
    assert result['pending_counterspell'] and result['pending_after_damage']
    decline = choice(peer, combat, await prompt(client, s, peer, headers), 'decline')
    await react(client, s, headers, decline)
    return url, root, hit, cast, peer, decline


@pytest.mark.parametrize('reply', ['counterspell', 'decline'])
async def test_no_rebuke_dice_until_counter_finishes_and_original_hit_replays(client, db_session,
        after_battle, combat_server_dice, monkeypatch, reply):
    from services import combat_reaction_spell_save_service as saves
    s, _, combat, headers, ward, actor, _ = after_battle
    url, root, hit, cast, peer = await prepare(client, db_session, after_battle, combat_server_dice)
    rolls = Mock(wraps=saves.roll_dice)
    monkeypatch.setattr(saves, 'roll_dice', rolls)
    started = await react(client, s, headers, cast)
    assert started['pending_counterspell'] and started['dice_roll'] is None
    assert rolls.call_count == 0
    for obj in (ward, actor, combat): await db_session.refresh(obj)
    assert ward.spell_slots['1st'] == 1 and actor.hp_current == 30
    assert get_turn_state(combat, ward.id)['reaction_used']
    decline = choice(peer, combat, await prompt(client, s, peer, headers), 'decline')
    await react(client, s, headers, decline)
    assert rolls.call_count == 0
    paid_hp = ward.hp_current
    combat_server_dice(d20=[1], damage=[4])
    answer = choice(peer, combat, await prompt(client, s, peer, headers), reply,
        spell_slot_level=4 if reply == 'counterspell' else None)
    replies = await asyncio.gather(*(client.post(url + '/reaction', headers=headers, json=answer) for _ in range(2)))
    assert all(r.status_code == 200 for r in replies), [r.text for r in replies]
    assert replies[0].json() == replies[1].json()
    done = replies[0].json()
    expected = 8 if reply == 'counterspell' else 0
    assert not done['pending_save'] and done['reaction_effect']['damage_dealt'] == expected
    assert rolls.call_count == int(reply == 'counterspell')
    for obj in (s, combat, ward, actor, peer): await db_session.refresh(obj)
    assert actor.hp_current == 30 - expected and ward.hp_current == paid_hp
    assert ward.spell_slots['1st'] == 1 and peer.spell_slots['4th'] == int(reply == 'decline')
    assert not read_gameplay_state(s).adjudication.instant_counter_windows
    assert not get_turn_state(combat, actor.id).get(FRAME)
    for body in (cast, decline, answer):
        saved = await react(client, s, headers, body)
        assert not saved['pending_save'] and not saved['pending_counterspell']
    original = (await client.post(url + '/damage-roll', headers=headers, json=root)).json()
    assert original['damage_rolls'] == hit['damage_rolls'] and original['total_damage'] == hit['total_damage']
    assert original['turn_state']['attacks_made'] == 1


@pytest.mark.parametrize('phase', ['cast', 'counter'])
@pytest.mark.parametrize('fault', ['effect', 'before_commit', 'after_commit'])
async def test_paid_cast_and_counter_failures_restore_single_effect(client, db_session, after_battle,
        combat_server_dice, monkeypatch, phase, fault):
    from sqlalchemy.ext.asyncio import AsyncSession
    from services import rebuke_counterspell_service as counter
    from services import combat_reaction_spell_save_service as saves
    s, _, combat, headers, ward, actor, _ = after_battle
    if phase == 'cast':
        _, _, _, body, peer = await prepare(client, db_session, after_battle, combat_server_dice)
    else:
        _, _, _, cast, peer, _ = await begin(client, db_session, after_battle, combat_server_dice)
        body = choice(peer, combat, await prompt(client, s, peer, headers), spell_slot_level=4)
    service, method = (counter, 'continue_cast') if phase == 'cast' else (saves, 'resolve_paid_character_rebuke')
    real_effect, real_commit = getattr(service, method), AsyncSession.commit
    async def fail_effect(*args, **kwargs):
        await real_effect(*args, **kwargs)
        raise RuntimeError('rebuke counter fault')
    async def fail_commit(self):
        if fault == 'after_commit': await real_commit(self)
        raise RuntimeError('rebuke counter fault')
    monkeypatch.setattr(service, method, fail_effect if fault == 'effect' else real_effect)
    monkeypatch.setattr(AsyncSession, 'commit', fail_commit if fault != 'effect' else real_commit)
    combat_server_dice(d20=[1], damage=[4])
    with pytest.raises(RuntimeError, match='rebuke counter fault'):
        await react(client, s, headers, body)
    monkeypatch.setattr(service, method, real_effect)
    monkeypatch.setattr(AsyncSession, 'commit', real_commit)
    for obj in (s, combat, ward, actor, peer): await db_session.refresh(obj)
    assert actor.hp_current == (22 if phase == 'counter' and fault == 'after_commit' else 30)
    assert ward.spell_slots['1st'] == (2 if phase == 'cast' and fault != 'after_commit' else 1)
    combat_server_dice(d20=[1], damage=[4])
    result = await react(client, s, headers, body)
    if phase == 'cast':
        await react(client, s, headers, choice(peer, combat, await prompt(client, s, peer, headers), 'decline'))
        result = await react(client, s, headers, choice(peer, combat, await prompt(client, s, peer, headers), spell_slot_level=4))
    assert result['reaction_effect']['damage_dealt'] == 8
    for obj in (ward, actor, peer): await db_session.refresh(obj)
    assert actor.hp_current == 22 and ward.spell_slots['1st'] == 1 and peer.spell_slots['4th'] == 0


@pytest.mark.parametrize('mode', ['save', 'absorb', 'concentration'])
async def test_counter_continues_saved_target_choices_and_all_receipts(client, db_session, after_battle,
        combat_server_dice, mode):
    s, _, combat, headers, ward, actor, _ = after_battle
    actor.class_resources = {'indomitable_remaining': 1, 'bardic_inspiration': {'die': 'd6', 'uses_remaining': 1}}
    if mode == 'absorb': actor.known_spells = ['Absorb Elements']
    if mode == 'concentration': actor.concentration = 'Bless'
    await db_session.commit()
    url, root, hit, cast, peer, decline = await begin(client, db_session, after_battle, combat_server_dice)
    combat_server_dice(d20=[1], damage=[4])
    counter = choice(peer, combat, await prompt(client, s, peer, headers), spell_slot_level=4)
    result = await react(client, s, headers, counter)
    assert result['pending_save'] and not result['pending_counterspell']
    pending = await prompt_for(client, url, headers, actor, 'pending_reaction_save')
    await react(client, s, headers, decision(actor, combat, pending, 'decline'))
    pending = await prompt_for(client, url, headers, actor, 'pending_indomitable')
    combat_server_dice(d20=[20 if mode == 'save' else 1], damage=[4])
    result = await react(client, s, headers, decision(actor, combat, pending, 'indomitable' if mode == 'save' else 'decline'))
    if mode == 'absorb':
        pending = await prompt_for(client, url, headers, actor)
        result = await react(client, s, headers, damage_choice(actor, combat, pending, 'absorb_elements'))
    elif mode == 'concentration':
        pending = await prompt_for(client, url, headers, actor, 'pending_indomitable')
        combat_server_dice(d20=[20])
        result = await react(client, s, headers, decision(actor, combat, pending, 'indomitable'))
    assert not result['pending_save']
    for body in (cast, decline, counter):
        replay = await react(client, s, headers, body)
        assert not replay['pending_save'] and not replay['pending_counterspell']
        assert replay['reaction_effect']['damage_dealt'] == (8 if mode == 'concentration' else 4)
    original = (await client.post(url + '/damage-roll', headers=headers, json=root)).json()
    assert original['damage_rolls'] == hit['damage_rolls']


@pytest.mark.parametrize('change', ['parent', 'parent_effect', 'marker', 'end', 'downed', 'target_left'])
async def test_stale_parent_and_force_end_do_not_damage_new_event(client, db_session, after_battle,
        combat_server_dice, change):
    from services.long_casting_clock_service import leave_combat_clock
    s, _, combat, headers, ward, actor, _ = after_battle
    _, _, _, cast, peer, _ = await begin(client, db_session, after_battle, combat_server_dice)
    pending = await prompt(client, s, peer, headers)
    for obj in (s, combat, actor, ward): await db_session.refresh(obj)
    if change == 'end':
        await leave_combat_clock(db_session, s, combat)
        await db_session.commit()
    else:
        if change in {'parent', 'parent_effect'}:
            state = get_turn_state(combat, actor.id)
            if change == 'parent': state[FRAME]['pending']['pending_attack_id'] = 'replacement'
            else: state[FRAME]['after_damage_events'][0]['damage'] += 1
            save_turn_state(combat, actor.id, state)
        elif change == 'marker':
            state = get_turn_state(combat, ward.id)
            state['pending_defense_cast'] = {'counterspell_id': 'replacement'}
            save_turn_state(combat, ward.id, state)
        elif change == 'target_left':
            actor.session_id = None
        else:
            ward.conditions = ['unconscious']
        await db_session.commit()
        done = await react(client, s, headers, choice(peer, combat, pending, 'decline'))
        assert done['reaction_effect']['cancelled']
        if change == 'target_left': assert done['target_state'] is None
    for obj in (s, combat, actor, ward, peer): await db_session.refresh(obj)
    assert actor.hp_current == 30 and ward.spell_slots['1st'] == 1 and peer.spell_slots['4th'] == 1
    assert not read_gameplay_state(s).adjudication.instant_counter_windows
    if change == 'parent': assert get_turn_state(combat, actor.id)[FRAME]['pending']['pending_attack_id'] == 'replacement'
    if change == 'marker': assert get_turn_state(combat, ward.id)['pending_defense_cast']['counterspell_id'] == 'replacement'


@pytest.mark.parametrize('never', [False, True])
async def test_ai_takes_over_saved_counter_without_new_attack(client, db_session, after_battle, combat_server_dice, never):
    from services.character_control_service import set_character_control, reconcile_control_change
    s, _, combat, headers, ward, actor, _ = after_battle
    _, _, _, cast, peer, _ = await begin(client, db_session, after_battle, combat_server_dice)
    for obj in (s, combat, actor, peer): await db_session.refresh(obj)
    if never: peer.class_resources = {'counterspell_policy': 'never'}
    set_character_control(s, peer, user_id=None)
    combat_server_dice(d20=[1], damage=[4])
    assert await reconcile_control_change(db_session, s)
    await db_session.commit()
    assert actor.hp_current == (30 if never else 22)
    assert peer.spell_slots['4th'] == int(never)
    assert not (await react(client, s, headers, cast))['pending_save']


async def test_paid_rebuke_uses_original_dc_without_requiring_new_resources(client, db_session,
        after_battle, combat_server_dice):
    s, _, combat, headers, ward, actor, _ = after_battle
    ward.derived = {**ward.derived, 'spell_save_dc': 17}
    await db_session.commit()
    _, _, _, cast, peer, _ = await begin(client, db_session, after_battle, combat_server_dice)
    await db_session.refresh(ward)
    ward.derived = {**ward.derived, 'spell_save_dc': 5}
    ward.known_spells, ward.prepared_spells, ward.spell_slots = [], [], {'1st': 0}
    ward.conditions = ['silenced']
    await db_session.commit()
    combat_server_dice(d20=[10], damage=[4])
    result = await react(client, s, headers, choice(peer, combat, await prompt(client, s, peer, headers), spell_slot_level=4))
    assert result['reaction_effect']['save']['dc'] == 17 and result['reaction_effect']['damage_dealt'] == 8
    assert (await react(client, s, headers, cast))['remaining_slots']['1st'] == 0


async def test_current_controller_owns_saved_cast_and_counter(client, db_session, after_battle,
        combat_server_dice, sample_user):
    from datetime import datetime
    from uuid import uuid4
    from models import User, SessionMember
    from api.auth import create_token
    from services.character_control_service import set_character_control
    s, _, combat, headers, ward, actor, _ = after_battle
    url, root, _, cast, peer, _ = await begin(client, db_session, after_battle, combat_server_dice)
    user = User(id=str(uuid4()), username='rebuke-counter-guest', password_hash='unused')
    db_session.add(user)
    await db_session.flush()
    for obj in (s, ward, peer): await db_session.refresh(obj)
    s.is_multiplayer, s.host_user_id = True, sample_user.id
    db_session.add_all([
        SessionMember(session_id=s.id, user_id=sample_user.id, character_id=actor.id, role='host', last_seen_at=datetime.utcnow()),
        SessionMember(session_id=s.id, user_id=user.id, role='player', last_seen_at=datetime.utcnow())])
    set_character_control(s, ward, user_id=user.id)
    set_character_control(s, peer, user_id=user.id)
    await db_session.commit()
    guest = {'Authorization': f'Bearer {create_token(user.id, user.username)}'}
    assert (await client.post(url + '/reaction', headers=headers, json=cast)).status_code == 403
    assert not (await client.get(url, headers=headers)).json()['turn_states'][peer.id].get('pending_spell_reaction')
    body = choice(peer, combat, await prompt(client, s, peer, guest), spell_slot_level=4)
    assert (await client.post(url + '/reaction', headers=headers, json=body)).status_code == 403
    combat_server_dice(d20=[1], damage=[4])
    result = await react(client, s, guest, body)
    assert result['reaction_effect']['damage_dealt'] == 8
    assert not (await react(client, s, guest, cast))['pending_save']
    assert (await client.post(url + '/damage-roll', headers=guest, json=root)).status_code == 403
    saved = await client.post(url + '/damage-roll', headers=headers, json=root)
    assert saved.status_code == 200 and not saved.json()['pending_save']
