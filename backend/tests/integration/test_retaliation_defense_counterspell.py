"""Saved weapon damage -> paid Absorb Elements -> counter -> fixed retaliation."""
import asyncio
from copy import deepcopy

import pytest

from services.combat_active_aftermath_service import FRAME
from services.combat_turn_state_service import get_turn_state, save_turn_state
from services.gameplay_domain import read_gameplay_state
from tests.integration.test_active_retaliation import (  # noqa: F401
    retaliation_battle, concentration_battle, damage_battle, hit_battle, active_battle,
    protection_battle, incoming_battle, roll_damage, choice as defense_choice)
from tests.integration.test_movement_defense_counterspell import arm_counters
from tests.integration.test_long_casting_counterspell import choice, prompt, react
from tests.integration.test_active_concentration import decision as save_choice

pytestmark = pytest.mark.integration


async def prepare(client, db, fixture, dice):
    s, _, combat, headers, ward, actor, _ = fixture
    actor.user_id = s.user_id
    await db.commit()
    dice(d20=[10, 1], damage=[8])
    hit, root = await roll_damage(client, fixture)
    peer = await arm_counters(db, s, combat, actor)
    incoming = deepcopy(get_turn_state(combat, actor.id)['pending_attack_reaction'])
    defense = defense_choice(actor, combat, incoming, 'absorb_elements')
    return root, hit, peer, incoming, defense


async def begin(client, db, fixture, dice):
    s, _, combat, headers, _, actor, _ = fixture
    root, hit, peer, incoming, defense = await prepare(client, db, fixture, dice)
    waiting = await react(client, s, headers, defense)
    assert waiting['pending_counterspell'] and waiting['pending_retaliation']
    decline = choice(peer, combat, await prompt(client, s, peer, headers), 'decline')
    await react(client, s, headers, decline)
    return root, hit, peer, incoming, defense, decline


@pytest.mark.parametrize('reply', ['counterspell', 'decline'])
@pytest.mark.parametrize('depleted', [False, True])
async def test_counter_delays_only_fixed_retaliation(client, db_session, retaliation_battle,
        combat_server_dice, reply, depleted):
    s, _, combat, headers, ward, actor, _ = retaliation_battle
    if depleted:
        ward.class_resources = {**ward.class_resources, 'temporary_hp': 1}
        await db_session.commit()
    root, hit, peer, incoming, defense, decline = await begin(
        client, db_session, retaliation_battle, combat_server_dice)
    url = f'/game/combat/{s.id}'
    for obj in (s, combat, ward, actor): await db_session.refresh(obj)
    ward_hp, temp = ward.hp_current, ward.class_resources.get('temporary_hp', 0)
    assert actor.hp_current == 30 and actor.spell_slots['1st'] == 1
    assert 'cold_resistance' not in actor.conditions
    assert get_turn_state(combat, actor.id)['reaction_used']
    original = (await client.post(url + '/damage-roll', headers=headers, json=root)).json()
    assert original['pending_counterspell'] and original['pending_retaliation']
    assert original['damage_rolls'] == hit['damage_rolls']
    assert 'pending_defense_cast' not in str(original)
    answer = choice(peer, combat, await prompt(client, s, peer, headers), reply,
        spell_slot_level=4 if reply == 'counterspell' else None)
    results = await asyncio.gather(*(client.post(url + '/reaction', headers=headers, json=answer) for _ in range(2)))
    assert results[0].status_code == results[1].status_code == 200, [r.text for r in results]
    assert results[0].json() == results[1].json()
    done = results[0].json()
    assert not done['pending_counterspell'] and not done['pending_save']
    expected = incoming['events'][0]['damage'] // (2 if reply == 'counterspell' else 1)
    assert done['reaction_effect']['retaliation']['damage'] == expected
    for obj in (s, combat, ward, actor, peer): await db_session.refresh(obj)
    assert actor.hp_current == 30 - expected and actor.spell_slots['1st'] == 1
    assert ward.hp_current == ward_hp and ward.class_resources.get('temporary_hp', 0) == temp
    assert peer.spell_slots['4th'] == int(reply != 'counterspell')
    assert bool(actor.class_resources.get('absorb_elements')) == (reply == 'counterspell')
    assert not read_gameplay_state(s).adjudication.instant_counter_windows
    assert not get_turn_state(combat, actor.id).get(FRAME)
    for body in (defense, decline, answer):
        replay = await react(client, s, headers, body)
        assert not replay['pending_counterspell'] and not replay['pending_save']
    replay = (await client.post(url + '/damage-roll', headers=headers, json=root)).json()
    assert replay['damage_rolls'] == hit['damage_rolls'] and replay['total_damage'] == hit['total_damage']
    assert replay['target_state']['retaliation']['damage'] == expected
    assert replay['turn_state']['attacks_made'] == 1


@pytest.mark.parametrize('stage', ['defense', 'counter'])
@pytest.mark.parametrize('fault', ['effect', 'before_commit', 'after_commit'])
async def test_payment_and_damage_failures_retry_once(client, db_session, retaliation_battle,
        combat_server_dice, monkeypatch, stage, fault):
    from sqlalchemy.ext.asyncio import AsyncSession
    from services import defense_counterspell_service as defense_service
    from services import combat_active_retaliation_service as retaliation_service
    s, _, combat, headers, ward, actor, _ = retaliation_battle
    if stage == 'defense':
        root, hit, peer, incoming, body = await prepare(client, db_session, retaliation_battle, combat_server_dice)
    else:
        root, hit, peer, incoming, defense, decline = await begin(client, db_session, retaliation_battle, combat_server_dice)
        body = choice(peer, combat, await prompt(client, s, peer, headers), spell_slot_level=4)
    service, method = (defense_service, 'pay_defense_spell') if stage == 'defense' else (retaliation_service, 'settle_fixed_retaliation')
    real_effect, real_commit = getattr(service, method), AsyncSession.commit
    async def fail_effect(*args, **kwargs):
        await real_effect(*args, **kwargs)
        raise RuntimeError('retaliation counter fault')
    async def fail_commit(self):
        if fault == 'after_commit': await real_commit(self)
        raise RuntimeError('retaliation counter fault')
    monkeypatch.setattr(service, method, fail_effect if fault == 'effect' else real_effect)
    monkeypatch.setattr(AsyncSession, 'commit', fail_commit if fault != 'effect' else real_commit)
    with pytest.raises(RuntimeError, match='retaliation counter fault'):
        await react(client, s, headers, body)
    monkeypatch.setattr(service, method, real_effect)
    monkeypatch.setattr(AsyncSession, 'commit', real_commit)
    for obj in (actor, ward, s, combat, peer): await db_session.refresh(obj)
    assert actor.hp_current == (25 if stage == 'counter' and fault == 'after_commit' else 30)
    assert actor.spell_slots['1st'] == (2 if stage == 'defense' and fault != 'after_commit' else 1)
    result = await react(client, s, headers, body)
    if stage == 'defense':
        assert result['pending_counterspell']
        await react(client, s, headers, choice(peer, combat, await prompt(client, s, peer, headers), 'decline'))
        result = await react(client, s, headers, choice(peer, combat, await prompt(client, s, peer, headers), spell_slot_level=4))
    assert result['reaction_effect']['retaliation']['damage'] == 5
    for obj in (actor, peer): await db_session.refresh(obj)
    assert actor.hp_current == 25 and actor.spell_slots['1st'] == 1 and peer.spell_slots['4th'] == 0


@pytest.mark.parametrize('first', ['ward', 'counter'])
async def test_both_concentration_choices_remain_with_original_attack(client, db_session,
        retaliation_battle, combat_server_dice, first):
    s, _, combat, headers, ward, actor, _ = retaliation_battle
    ward.concentration, actor.concentration = 'Web', 'Bless'
    actor.class_resources = {**actor.class_resources, 'indomitable_remaining': 1}
    await db_session.commit()
    root, hit, peer, incoming, defense, decline = await begin(client, db_session, retaliation_battle, combat_server_dice)
    url = f'/game/combat/{s.id}'
    async def finish_ward():
        view = (await client.get(url, headers=headers)).json()
        pending = view['turn_states'][ward.id]['pending_indomitable']
        combat_server_dice(d20=[20], damage=[1])
        return await react(client, s, headers, save_choice(ward, combat, pending, 'indomitable'))
    if first == 'ward':
        await finish_ward()
    combat_server_dice(d20=[1], damage=[1])
    result = await react(client, s, headers, choice(peer, combat, await prompt(client, s, peer, headers), spell_slot_level=4))
    assert result['pending_concentration']
    if first == 'counter':
        await finish_ward()
    view = (await client.get(url, headers=headers)).json()
    body = save_choice(actor, combat, view['turn_states'][actor.id]['pending_indomitable'], 'indomitable')
    combat_server_dice(d20=[20], damage=[1])
    done = await react(client, s, headers, body)
    assert not done['pending_save']
    for obj in (actor, ward): await db_session.refresh(obj)
    assert actor.concentration == 'Bless' and ward.concentration == 'Web'
    assert actor.hp_current == 25 and actor.spell_slots['1st'] == 1
    replay = await react(client, s, headers, defense)
    assert not replay['pending_save'] and not replay['pending_counterspell']
    assert replay['reaction_effect']['retaliation']['concentration_check']['indomitable']


@pytest.mark.parametrize('never', [False, True])
async def test_counter_control_to_ai_finishes_once(client, db_session, retaliation_battle, combat_server_dice, never):
    from services.character_control_service import set_character_control, reconcile_control_change
    s, _, combat, headers, ward, actor, _ = retaliation_battle
    _, _, peer, _, defense, _ = await begin(client, db_session, retaliation_battle, combat_server_dice)
    for obj in (s, combat, actor, peer): await db_session.refresh(obj)
    if never: peer.class_resources = {'counterspell_policy': 'never'}
    set_character_control(s, peer, user_id=None)
    assert await reconcile_control_change(db_session, s)
    await db_session.commit()
    assert actor.hp_current == (20 if never else 25)
    assert peer.spell_slots['4th'] == int(never) and actor.spell_slots['1st'] == 1
    assert not read_gameplay_state(s).adjudication.instant_counter_windows
    assert not (await react(client, s, headers, defense))['pending_counterspell']


@pytest.mark.parametrize('change', ['parent', 'marker', 'end'])
async def test_replaced_parent_or_force_end_never_repeats_damage(client, db_session, retaliation_battle,
        combat_server_dice, change):
    from services.long_casting_clock_service import leave_combat_clock
    s, _, combat, headers, ward, actor, _ = retaliation_battle
    _, _, peer, _, defense, _ = await begin(client, db_session, retaliation_battle, combat_server_dice)
    saved = await prompt(client, s, peer, headers)
    for obj in (s, combat, actor): await db_session.refresh(obj)
    if change == 'end':
        await leave_combat_clock(db_session, s, combat)
        await db_session.commit()
    else:
        state = get_turn_state(combat, actor.id)
        if change == 'parent':
            state[FRAME]['pending']['pending_attack_id'] = 'replacement'
        else:
            state['pending_defense_cast'] = {'counterspell_id': 'replacement'}
        save_turn_state(combat, actor.id, state)
        await db_session.commit()
        assert not (await prompt(client, s, peer, headers))['options']
        done = await react(client, s, headers, choice(peer, combat, saved, 'decline'))
        assert done['reaction_effect']['cancelled']
    for obj in (s, combat, actor, peer): await db_session.refresh(obj)
    assert actor.hp_current == 30 and actor.spell_slots['1st'] == 1
    assert peer.spell_slots['4th'] == 1 and not read_gameplay_state(s).adjudication.instant_counter_windows
    if change == 'parent': assert get_turn_state(combat, actor.id)[FRAME]['pending']['pending_attack_id'] == 'replacement'
    if change == 'marker': assert get_turn_state(combat, actor.id)['pending_defense_cast']['counterspell_id'] == 'replacement'


async def test_current_controller_owns_defense_and_counter_replays(client, db_session, retaliation_battle, combat_server_dice, sample_user):
    from datetime import datetime
    from uuid import uuid4
    from models import User, SessionMember
    from api.auth import create_token
    from services.character_control_service import set_character_control
    s, _, combat, headers, ward, actor, _ = retaliation_battle
    root, _, peer, _, defense, _ = await begin(client, db_session, retaliation_battle, combat_server_dice)
    user = User(id=str(uuid4()), username='counter-retaliation-guest', password_hash='unused')
    db_session.add(user)
    await db_session.flush()
    for obj in (s, actor, peer): await db_session.refresh(obj)
    s.is_multiplayer, s.host_user_id = True, sample_user.id
    db_session.add_all([
        SessionMember(session_id=s.id, user_id=sample_user.id, character_id=ward.id, role='host', last_seen_at=datetime.utcnow()),
        SessionMember(session_id=s.id, user_id=user.id, role='player', last_seen_at=datetime.utcnow())])
    set_character_control(s, actor, user_id=user.id)
    set_character_control(s, peer, user_id=user.id)
    await db_session.commit()
    guest = {'Authorization': f'Bearer {create_token(user.id, user.username)}'}
    url = f'/game/combat/{s.id}'
    assert (await client.post(url + '/reaction', headers=headers, json=defense)).status_code == 403
    view = (await client.get(url, headers=headers)).json()
    assert not view['turn_states'][peer.id].get('pending_spell_reaction')
    body = choice(peer, combat, await prompt(client, s, peer, guest), spell_slot_level=4)
    assert (await client.post(url + '/reaction', headers=headers, json=body)).status_code == 403
    done = await react(client, s, guest, body)
    assert done['reaction_effect']['retaliation']['damage'] == 5
    assert not (await react(client, s, guest, defense))['pending_save']
    assert (await client.post(url + '/damage-roll', headers=headers, json=root)).status_code == 403
    replay = await client.post(url + '/damage-roll', headers=guest, json=root)
    assert replay.status_code == 200 and not replay.json()['pending_retaliation']
