"""Ready pays once, can be countered at declaration, and only then holds magic."""
import asyncio
from copy import deepcopy
from uuid import uuid4

import pytest

from services.combat_turn_state_service import get_turn_state
from services.gameplay_domain import read_gameplay_state
from tests.integration.test_authoritative_combat_spells import spell_battle  # noqa: F401
from tests.integration.test_instant_counterspell import counter_battle  # noqa: F401
from tests.integration.test_long_casting_counterspell import choice, prompt, react
from tests.integration.test_stoneskin import internal_stoneskin  # noqa: F401
from tests.integration.test_spell_hit_shield import shield_battle  # noqa: F401

pytestmark = pytest.mark.integration


def command(c, combat, **extra):
    return {'entity_id': c.id, 'combat_id': combat.id, 'expected_turn_token': f'1:0:{c.id}',
        'target_id': 'target', 'action_type': 'spell', 'spell_name': 'Magic Missile', 'spell_level': 1,
        'request_id': str(uuid4()), **extra}


async def declare(client, battle, body=None):
    s, c, combat, headers, _ = battle
    body = body or command(c, combat)
    result = await client.post(f'/game/combat/{s.id}/ready-action', headers=headers, json=body)
    assert result.status_code == 200, result.text
    return result.json(), body


@pytest.mark.parametrize('reply', ['counterspell', 'decline'])
async def test_ready_counter_chain_pays_and_replays_once(client, db_session, counter_battle, reply):
    s, c, combat, headers, _ = counter_battle
    first, body = await declare(client, counter_battle)
    assert first['pending_save'] and first['ready_action'] is None
    assert 'pending_ready_cast' not in str(first) and 'cast_state' not in str(first)
    for obj in (s, c, combat): await db_session.refresh(obj)
    assert c.spell_slots['1st'] == 2 and c.concentration.startswith('准备法术:')
    assert s.game_state['enemies'][0]['spell_slots']['3rd'] == 1
    assert not get_turn_state(combat, c.id).get('ready_action')
    saved = await prompt(client, s, c, headers)
    assert '反应恢复前将无法释放准备法术' in saved['context']
    payload = choice(c, combat, saved, reply, spell_slot_level=4 if reply == 'counterspell' else None)
    a, b = await asyncio.gather(*(client.post(f'/game/combat/{s.id}/reaction', headers=headers, json=payload) for _ in range(2)))
    assert a.status_code == b.status_code == 200, (a.text, b.text)
    assert a.json() == b.json()
    result = a.json()
    assert not result['pending_save'] and bool(result['ready_action']) == (reply == 'counterspell')
    for obj in (s, c, combat): await db_session.refresh(obj)
    assert bool(c.concentration) == (reply == 'counterspell')
    assert c.spell_slots == {'1st': 2, '2nd': 2, '3rd': 2, '4th': int(reply != 'counterspell')}
    assert s.game_state['enemies'][0]['hp_current'] == 100
    assert not read_gameplay_state(s).adjudication.instant_counter_windows
    assert not get_turn_state(combat, c.id).get('pending_ready_cast')
    old, _ = await declare(client, counter_battle, body)
    assert not old['pending_save'] and old['ready_action'] == result['ready_action']
    assert old['dice_result']['counterspelled'] == (reply == 'decline')
    bad = await client.post(f'/game/combat/{s.id}/ready-action', headers=headers, json={**body, 'spell_level': 2})
    assert bad.status_code == 409


async def test_automatic_counter_removes_hold_without_restoring_old_concentration(client, db_session, counter_battle):
    s, c, combat, _, _ = counter_battle
    c.known_spells = c.prepared_spells = ['Magic Missile']
    c.concentration = 'Bless'
    await db_session.commit()
    result, _ = await declare(client, counter_battle)
    assert not result['pending_save'] and result['dice_result']['counterspelled']
    for obj in (s, c, combat): await db_session.refresh(obj)
    assert c.concentration is None and c.spell_slots['1st'] == 2
    assert get_turn_state(combat, c.id)['action_used'] and not get_turn_state(combat, c.id).get('ready_action')


@pytest.mark.parametrize('fault', ['effect', 'before_commit', 'after_commit'])
async def test_ready_resolution_faults_restore_same_declaration(client, db_session, counter_battle, monkeypatch, fault):
    from sqlalchemy.ext.asyncio import AsyncSession
    from services import ready_counterspell_service as service
    s, c, combat, headers, _ = counter_battle
    _, body = await declare(client, counter_battle)
    payload = choice(c, combat, await prompt(client, s, c, headers), spell_slot_level=4)
    real_continue, real_commit = service.continue_cast, AsyncSession.commit
    async def fail_effect(*args, **kwargs):
        await real_continue(*args, **kwargs)
        raise RuntimeError('injected failure')
    async def fail_commit(instance):
        if fault == 'after_commit': await real_commit(instance)
        raise RuntimeError('injected failure')
    with monkeypatch.context() as patch:
        if fault == 'effect': patch.setattr(service, 'continue_cast', fail_effect)
        else: patch.setattr(AsyncSession, 'commit', fail_commit)
        with pytest.raises(RuntimeError, match='injected'):
            await client.post(f'/game/combat/{s.id}/reaction', headers=headers, json=payload)
    await db_session.rollback()
    for obj in (s, c, combat): await db_session.refresh(obj)
    assert c.spell_slots['4th'] == int(fault != 'after_commit')
    assert bool(get_turn_state(combat, c.id).get('ready_action')) == (fault == 'after_commit')
    done = await react(client, s, headers, payload)
    assert done['ready_action'] and not done['pending_save']
    old, _ = await declare(client, counter_battle, body)
    assert old['ready_action'] == done['ready_action']
    await db_session.refresh(c)
    assert c.spell_slots['1st'] == 2 and c.spell_slots['4th'] == 0


@pytest.mark.parametrize('fault', ['before_commit', 'after_commit'])
async def test_initial_ready_payment_fault_is_recoverable(client, db_session, counter_battle, monkeypatch, fault):
    from sqlalchemy.ext.asyncio import AsyncSession
    s, c, combat, headers, _ = counter_battle
    body = command(c, combat)
    real = AsyncSession.commit
    async def fail(instance):
        if fault == 'after_commit': await real(instance)
        raise RuntimeError('injected failure')
    with monkeypatch.context() as patch:
        patch.setattr(AsyncSession, 'commit', fail)
        with pytest.raises(RuntimeError, match='injected'):
            await client.post(f'/game/combat/{s.id}/ready-action', headers=headers, json=body)
    await db_session.rollback()
    for obj in (s, c, combat): await db_session.refresh(obj)
    assert c.spell_slots['1st'] == (2 if fault == 'after_commit' else 3)
    waiting, _ = await declare(client, counter_battle, body)
    assert waiting['pending_save']
    await db_session.refresh(c)
    assert c.spell_slots['1st'] == 2


async def test_waiting_ready_blocks_turn_and_other_actions(client, counter_battle):
    s, c, combat, headers, _ = counter_battle
    await declare(client, counter_battle)
    for path, body in [('end-turn', {'combat_id': combat.id, 'expected_turn_token': f'1:0:{c.id}', 'request_id': str(uuid4())}),
            ('action', {'action_text': 'dodge'}), ('move', {'entity_id': c.id, 'to_x': 4, 'to_y': 5})]:
        result = await client.post(f'/game/combat/{s.id}/{path}', headers=headers, json=body)
        assert result.status_code == 409, (path, result.text)


@pytest.mark.parametrize('replacement', [False, True])
async def test_lost_hold_offers_free_close_without_erasing_replacement(client, db_session, counter_battle, replacement):
    from services.combat_concentration_effect_service import set_concentration_with_cleanup
    s, c, combat, headers, _ = counter_battle
    await declare(client, counter_battle)
    saved = await prompt(client, s, c, headers)
    for obj in (s, c, combat): await db_session.refresh(obj)
    await set_concentration_with_cleanup(db_session, s, c, 'Bless' if replacement else None)
    await db_session.commit()
    current = await prompt(client, s, c, headers)
    assert current['options'] == []
    invalid = await client.post(f'/game/combat/{s.id}/reaction', headers=headers, json=choice(c, combat, saved))
    assert invalid.status_code == 409
    result = await react(client, s, headers, choice(c, combat, saved, 'decline'))
    assert result['dice_result']['cancelled'] and not result['ready_action']
    for obj in (s, c, combat): await db_session.refresh(obj)
    assert c.concentration == ('Bless' if replacement else None) and c.spell_slots['3rd'] == 2
    assert not get_turn_state(combat, c.id).get('pending_ready_cast')


@pytest.mark.parametrize('never', [False, True])
async def test_ai_handoff_finishes_ready_declaration(client, db_session, counter_battle, never):
    from services.character_control_service import set_character_control, reconcile_control_change
    s, c, combat, _, _ = counter_battle
    await declare(client, counter_battle)
    for obj in (s, c, combat): await db_session.refresh(obj)
    if never: c.class_resources = {**(c.class_resources or {}), 'counterspell_policy': 'never'}
    set_character_control(s, c, user_id=None)
    assert await reconcile_control_change(db_session, s)
    await db_session.commit()
    assert not read_gameplay_state(s).adjudication.instant_counter_windows
    assert bool(get_turn_state(combat, c.id).get('ready_action')) == (not never)
    assert c.spell_slots['3rd'] == (2 if never else 1)


async def test_force_end_closes_ready_without_refund(client, db_session, counter_battle):
    from services.long_casting_clock_service import leave_combat_clock
    s, c, combat, _, _ = counter_battle
    _, body = await declare(client, counter_battle)
    for obj in (s, c, combat): await db_session.refresh(obj)
    await leave_combat_clock(db_session, s, combat)
    s.combat_active = False
    await db_session.commit()
    replay, _ = await declare(client, counter_battle, body)
    assert not replay['pending_save'] and not replay['ready_action']
    await db_session.refresh(c)
    assert c.spell_slots['1st'] == 2 and c.concentration is None


async def test_countered_ready_stoneskin_consumes_material_once(client, db_session, counter_battle, internal_stoneskin):
    s, c, combat, headers, _ = counter_battle
    c.known_spells = c.prepared_spells = ['Stoneskin', 'Counterspell']
    c.spell_slots = {'3rd': 2, '4th': 2}
    c.equipment = {'gear': [{'name': 'Diamond Dust (100 gp)', 'quantity': 2}], 'gold': 123}
    enemies = deepcopy(s.game_state['enemies'])
    enemies[0]['spell_slots'] = {'4th': 1}
    s.game_state = {**s.game_state, 'enemies': enemies}
    await db_session.commit()
    result, body = await declare(client, counter_battle, command(c, combat,
        spell_name='Stoneskin', spell_level=4, target_id=c.id))
    assert result['pending_save']
    await react(client, s, headers, choice(c, combat, await prompt(client, s, c, headers), 'decline'))
    await declare(client, counter_battle, body)
    await db_session.refresh(c)
    assert c.spell_slots['4th'] == 1 and c.equipment['gear'][0]['quantity'] == 1
    assert c.equipment['gold'] == 123 and not c.concentration


async def test_ready_release_has_no_second_counter_window_or_payment(client, db_session, shield_battle,
        combat_turn_intent, combat_server_dice):
    from tests.ready_trigger_helpers import post_with_ready_release
    s, c, combat, headers, _, ward = shield_battle
    c.known_spells = c.prepared_spells = ['Magic Missile']
    ward.known_spells = ward.prepared_spells = []
    ward.spell_slots = {'3rd': 2}
    await db_session.commit()
    declared = await client.post(f'/game/combat/{s.id}/ready-action', headers=headers,
        json=command(c, combat, target_id=ward.id))
    assert declared.status_code == 200 and declared.json()['ready_action'], declared.text
    ended = await client.post(f'/game/combat/{s.id}/end-turn', headers=headers, json=await combat_turn_intent(s.id))
    assert ended.status_code == 200, ended.text
    for obj in (s, c, combat, ward): await db_session.refresh(obj)
    # A countercaster becomes eligible only after the actual declaration.
    ward.known_spells = ward.prepared_spells = ['Counterspell']
    await db_session.commit()
    before_slots = deepcopy(c.spell_slots)
    combat_server_dice(damage=[3])
    body = {'entity_id': ward.id, 'to_x': 7, 'to_y': 5, 'combat_id': combat.id,
        'expected_turn_token': f'1:1:{ward.id}', 'request_id': str(uuid4())}
    result = await post_with_ready_release(client, f'/game/combat/{s.id}', '/move', headers=headers, json=body)
    assert result.status_code == 200 and not result.json()['pending_movement'], result.text
    assert result.json()['ready_action_results'][0]['damage'] > 0
    for obj in (s, c, combat, ward): await db_session.refresh(obj)
    assert c.spell_slots == before_slots and ward.spell_slots['3rd'] == 2
    assert not read_gameplay_state(s).adjudication.instant_counter_windows
    assert c.concentration is None and get_turn_state(combat, c.id)['reaction_used']
    replay = await client.post(f'/game/combat/{s.id}/move', headers=headers, json=body)
    assert replay.json() == result.json()


async def test_multiplayer_controller_change_preserves_ready_and_reaction_permissions(client, db_session,
        counter_battle, sample_user):
    from datetime import datetime
    from api.auth import create_token
    from models import User, SessionMember
    from services.character_control_service import set_character_control
    s, c, combat, headers, _ = counter_battle
    guest = User(id=str(uuid4()), username='ready-counter-controller', password_hash='unused')
    db_session.add(guest)
    await db_session.flush()
    s.is_multiplayer, s.host_user_id = True, sample_user.id
    host_seat = SessionMember(session_id=s.id, user_id=sample_user.id, character_id=c.id,
        role='host', last_seen_at=datetime.utcnow())
    guest_seat = SessionMember(session_id=s.id, user_id=guest.id, role='player', last_seen_at=datetime.utcnow())
    db_session.add_all([host_seat, guest_seat])
    await db_session.commit()
    _, body = await declare(client, counter_battle)
    saved = await prompt(client, s, c, headers)
    for obj in (s, c, combat): await db_session.refresh(obj)
    set_character_control(s, c, user_id=guest.id)
    host_seat.character_id, guest_seat.character_id = None, c.id
    await db_session.commit()
    guest_headers = {'Authorization': f'Bearer {create_token(guest.id, guest.username)}'}
    snapshot = (await client.get(f'/game/combat/{s.id}', headers=headers)).json()
    assert saved['pending_reaction_id'] not in str(snapshot)
    assert 'pending_ready_cast' not in str(snapshot) and 'cast_state' not in str(snapshot)
    payload = choice(c, combat, saved, spell_slot_level=4)
    for route, request in [('reaction', payload), ('ready-action', body)]:
        denied = await client.post(f'/game/combat/{s.id}/{route}', headers=headers, json=request)
        assert denied.status_code == 403, denied.text
    done = await react(client, s, guest_headers, payload)
    assert done['ready_action']
    replay = await client.post(f'/game/combat/{s.id}/ready-action', headers=guest_headers, json=body)
    assert replay.status_code == 200 and replay.json()['ready_action'] == done['ready_action']


async def test_ready_cantrip_is_countered_before_any_attack_and_spends_no_root_slot(client, db_session, counter_battle, monkeypatch):
    from unittest.mock import Mock
    s, c, combat, headers, _ = counter_battle
    c.cantrips = ['Fire Bolt']
    c.known_spells = c.prepared_spells = ['Counterspell']
    await db_session.commit()
    attack = Mock(side_effect=AssertionError('Ready declaration must not roll an attack'))
    monkeypatch.setattr('services.combat_spell_prepare_service.roll_spell_attack', attack)
    result, _ = await declare(client, counter_battle, command(c, combat, spell_name='Fire Bolt', spell_level=0))
    assert result['pending_save']
    await react(client, s, headers, choice(c, combat, await prompt(client, s, c, headers), 'decline'))
    await db_session.refresh(c)
    assert c.spell_slots == {'1st': 3, '2nd': 2, '3rd': 2, '4th': 1}
    assert c.concentration is None and not attack.called


async def test_old_window_cannot_remove_newer_ready_command(client, db_session, counter_battle):
    from services.combat_ready_spell_concentration_service import set_ready_spell_concentration_hold
    from services.combat_turn_state_service import save_turn_state
    s, c, combat, headers, _ = counter_battle
    await declare(client, counter_battle)
    saved = await prompt(client, s, c, headers)
    for obj in (s, c, combat): await db_session.refresh(obj)
    await set_ready_spell_concentration_hold(db_session, s, c, spell_name='Fire Bolt', caster_id=c.id)
    state = get_turn_state(combat, c.id)
    state['pending_ready_cast'] = {'counterspell_id': 'newer-command'}
    state['ready_action'] = {'action_type': 'spell', 'spell_name': 'Fire Bolt'}
    save_turn_state(combat, c.id, state)
    await db_session.commit()
    closed = await react(client, s, headers, choice(c, combat, saved, 'decline'))
    assert closed['dice_result']['cancelled']
    for obj in (s, c, combat): await db_session.refresh(obj)
    assert get_turn_state(combat, c.id)['pending_ready_cast']['counterspell_id'] == 'newer-command'
    assert get_turn_state(combat, c.id)['ready_action']['spell_name'] == 'Fire Bolt'
    assert 'Fire Bolt' in c.concentration


async def test_evicted_ready_receipt_rejects_reexecution(client, db_session, counter_battle):
    from services.gameplay_domain import write_gameplay_state
    s, c, combat, headers, _ = counter_battle
    _, body = await declare(client, counter_battle)
    await react(client, s, headers, choice(c, combat, await prompt(client, s, c, headers), 'decline'))
    await db_session.refresh(s)
    state = read_gameplay_state(s)
    state.adjudication.combat_commands[f"ready:{body['request_id']}"].response = None
    write_gameplay_state(s, state)
    await db_session.commit()
    replay = await client.post(f'/game/combat/{s.id}/ready-action', headers=headers, json=body)
    assert replay.status_code == 409
    await db_session.refresh(c)
    assert c.spell_slots['1st'] == 2 and c.concentration is None
