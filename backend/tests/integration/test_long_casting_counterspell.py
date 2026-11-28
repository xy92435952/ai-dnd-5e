"""Persisted Counterspell stacks through the real reaction HTTP route."""
from copy import deepcopy
from uuid import uuid4

import pytest
from fastapi import HTTPException
from sqlalchemy import select

from models import GameLog
from services.dnd_rules import calc_derived
from services.gameplay_domain import read_gameplay_state
from services.long_casting_clock_service import enter_combat_clock, advance_combat_clock, leave_combat_clock
from services.combat_turn_state_service import get_turn_state, save_turn_state
from tests.integration.test_mending_executor import equip, start_request, begin, record, request, command, broken, world_tick
from tests.integration.test_fighter_advanced_endpoints import fighter_battle  # noqa: F401

pytestmark = pytest.mark.integration


async def setup(db, battle, *, defend=True, enemy_slots=None):
    s, c, combat, headers = battle
    equip(c)
    c.level = 7
    c.derived = calc_derived('Wizard', 7, c.ability_scores, None)
    c.known_spells = c.prepared_spells = ['Counterspell'] if defend else []
    c.spell_slots = {'3rd': 2, '4th': 1}
    enemies = deepcopy(s.game_state['enemies'])
    enemies[0].update(known_spells=['Counterspell'], prepared_spells=['Counterspell'],
        spell_slots=enemy_slots or {'3rd': 2}, char_class='Wizard', level=7,
        equipment={}, class_resources={}, derived={'ac': 10, 'hp_max': 1000, 'spell_ability': 'int', 'ability_modifiers': {'int': 3}})
    s.game_state = {**s.game_state, 'enemies': enemies}
    enter_combat_clock(s, combat)
    await db.commit()
    return s, c, combat, headers


async def prompt(client, s, c, headers):
    response = await client.get(f'/game/combat/{s.id}', headers=headers)
    assert response.status_code == 200, response.text
    public = response.json()
    assert 'counter_window' not in str(public) and 'target_snapshot' not in str(public)
    return public['turn_states'][c.id]['pending_spell_reaction']


def choice(c, combat, pending, kind='counterspell', **changes):
    return {'character_id': c.id, 'combat_id': combat.id, 'pending_reaction_id': pending['pending_reaction_id'],
        'target_id': pending['caster_id'], 'reaction_type': kind, **changes}


async def react(client, s, headers, payload):
    result = await client.post(f'/game/combat/{s.id}/reaction', headers=headers, json=payload)
    assert result.status_code == 200, result.text
    return result.json()


@pytest.mark.parametrize('defend', [False, True])
async def test_enemy_counterspells_real_long_cast_with_optional_counter_counterspell(client, db_session, fighter_battle, defend):
    db = db_session
    s, c, combat, headers = await setup(db, fighter_battle, defend=defend)
    req = start_request(s, c, combat)
    first = await begin(db, s, req)
    assert first['credited_rounds'] == 1 and first['awaiting_reaction'] == defend
    assert s.game_state['enemies'][0]['spell_slots']['3rd'] == 1
    assert get_turn_state(combat, 'target')['reaction_used']
    assert get_turn_state(combat, c.id)['action_used']
    assert not broken(c)[0].get('repaired')
    if defend:
        saved = await prompt(client, s, c, headers)
        payload = choice(c, combat, saved)
        result = await react(client, s, headers, payload)
        assert result['phase'] == 'casting' and not result['awaiting_reaction']
        assert await react(client, s, headers, payload) == result
        await db.refresh(c)
        await db.refresh(s)
        assert c.spell_slots['3rd'] == 1
        assert record(s, req).counter_window is None
        assert (await begin(db, s, req))['phase'] == 'casting'
    else:
        assert first['phase'] == 'interrupted' and first['interruption_reason'] == 'counterspelled'
        assert c.concentration is None and c.spell_slots['3rd'] == 2
        assert await begin(db, s, req) == first
    assert world_tick(s) == 0 and combat.current_turn_index == 0


async def test_decline_uses_no_reaction_and_duplicate_cannot_switch_choice(client, db_session, fighter_battle):
    db = db_session
    s, c, combat, headers = await setup(db, fighter_battle)
    req = start_request(s, c, combat)
    await begin(db, s, req)
    saved = await prompt(client, s, c, headers)
    payload = choice(c, combat, saved, 'decline')
    result = await react(client, s, headers, payload)
    assert result['phase'] == 'interrupted'
    assert await react(client, s, headers, payload) == result
    rejected = await client.post(f'/game/combat/{s.id}/reaction', headers=headers, json={**payload, 'reaction_type': 'counterspell'})
    assert rejected.status_code == 409
    await db.refresh(c)
    await db.refresh(combat)
    assert c.spell_slots['3rd'] == 2 and not get_turn_state(combat, c.id).get('reaction_used')


@pytest.mark.parametrize('invalid', ['missing_position', 'far', 'height', 'wall', 'blinded', 'invisible', 'other_plane', 'hands', 'reaction_used', 'no_spell', 'policy'])
async def test_ineligible_enemy_never_spends_or_interrupts(db_session, fighter_battle, invalid):
    db = db_session
    s, c, combat, _ = await setup(db, fighter_battle)
    enemies = deepcopy(s.game_state['enemies'])
    enemy = enemies[0]
    if invalid == 'missing_position': combat.entity_positions = {c.id: {'x': 5, 'y': 5}}
    if invalid == 'far': combat.entity_positions = {**combat.entity_positions, 'target': {'x': 18, 'y': 5}}
    if invalid == 'height': combat.entity_positions = {**combat.entity_positions, 'target': {'x': 6, 'y': 5, 'z': 61.0}}
    if invalid == 'wall': combat.grid_data = {'6_5': 'wall'}
    if invalid == 'blinded': enemy['conditions'] = ['blinded']
    if invalid == 'invisible': c.conditions = ['invisible']
    if invalid == 'other_plane': enemy['class_resources']['current_plane'] = 'ethereal'
    if invalid == 'hands': enemy['equipment'] = {'weapons': [{'name': 'Dagger', 'equipped': True}], 'shield': {'name': 'Shield'}}
    if invalid == 'reaction_used': save_turn_state(combat, 'target', {'reaction_used': True})
    if invalid == 'no_spell': enemy['known_spells'] = enemy['prepared_spells'] = []
    if invalid == 'policy': enemy['class_resources']['counterspell_policy'] = 'never'
    s.game_state = {**s.game_state, 'enemies': enemies}
    await db.commit()
    req = start_request(s, c, combat)
    result = await begin(db, s, req)
    assert result['phase'] == 'casting' and not result['awaiting_reaction']
    assert s.game_state['enemies'][0]['spell_slots']['3rd'] == 2
    assert c.spell_slots['3rd'] == 2


@pytest.mark.parametrize('lost', ['slot', 'prepared', 'hands', 'reaction', 'sight', 'caster_absent', 'concentration'])
async def test_waiting_choice_revalidates_and_keeps_decline(client, db_session, fighter_battle, lost):
    from services.long_casting_service import cancel_long_casting
    db = db_session
    s, c, combat, headers = await setup(db, fighter_battle)
    req = start_request(s, c, combat)
    await begin(db, s, req)
    saved = await prompt(client, s, c, headers)
    if lost == 'slot': c.spell_slots = {}
    if lost == 'prepared':
        from services.spell_reference_service import PREPARED_SPELLS_CONFIRMED
        c.prepared_spells = []
        c.class_resources = {**(c.class_resources or {}), PREPARED_SPELLS_CONFIRMED: True}
    if lost == 'hands': c.equipment = {**c.equipment, 'weapons': [{'name': 'Dagger', 'equipped': True}], 'shield': {'name': 'Shield'}}
    if lost == 'reaction': save_turn_state(combat, c.id, {**get_turn_state(combat, c.id), 'reaction_used': True})
    if lost == 'sight': c.conditions = ['blinded']
    if lost == 'caster_absent':
        enemies = deepcopy(s.game_state['enemies'])
        enemies[0]['class_resources']['current_plane'] = 'ethereal'
        s.game_state = {**s.game_state, 'enemies': enemies}
    if lost == 'concentration': cancel_long_casting(s, c, req.request_id)
    await db.commit()
    restored = await prompt(client, s, c, headers)
    assert restored['can_react'] and not restored['options']
    before = deepcopy((c.spell_slots, s.game_state['enemies'][0]['spell_slots']))
    rejected = await client.post(f'/game/combat/{s.id}/reaction', headers=headers, json=choice(c, combat, saved))
    assert rejected.status_code == 409, rejected.text
    result = await react(client, s, headers, choice(c, combat, saved, 'decline'))
    assert not result['awaiting_reaction']
    if lost == 'caster_absent':
        assert result['phase'] == 'casting'
    await db.refresh(s)
    await db.refresh(c)
    assert (c.spell_slots, s.game_state['enemies'][0]['spell_slots']) == before


async def test_last_action_waits_for_counterspell_before_repair(client, db_session, fighter_battle):
    db = db_session
    s, c, combat, headers = await setup(db, fighter_battle)
    enemies = deepcopy(s.game_state['enemies'])
    enemies[0]['class_resources']['counterspell_policy'] = 'never'
    s.game_state = {**s.game_state, 'enemies': enemies}
    await db.commit()
    req = start_request(s, c, combat)
    await begin(db, s, req)
    for current in range(2, 11):
        combat.round_number = current
        await advance_combat_clock(db, s, combat, previous_round=current - 1)
        save_turn_state(combat, c.id, {'action_used': False})
        if current == 10:
            enemies = deepcopy(s.game_state['enemies'])
            enemies[0]['class_resources'].pop('counterspell_policy')
            s.game_state = {**s.game_state, 'enemies': enemies}
        final_req = request(s, c, record(s, req), combat)
        result = await command(db, s, final_req)
    assert result['phase'] == 'ready' and result['awaiting_reaction'] and not broken(c)[0].get('repaired')
    from services.long_casting_service import finish_long_casting
    from services.long_spell_execution_service import resolve_long_spell
    with pytest.raises(HTTPException) as error:
        await finish_long_casting(db, s, c, req.request_id, resolve=resolve_long_spell)
    assert error.value.status_code == 409 and '反制' in str(error.value.detail)
    assert not broken(c)[0].get('repaired') and record(s, req).counter_window is not None
    saved = await prompt(client, s, c, headers)
    reply = await react(client, s, headers, choice(c, combat, saved))
    assert reply['phase'] == 'completed' and not reply['awaiting_reaction']
    await db.refresh(c)
    await db.refresh(s)
    assert broken(c)[0]['repaired'] and world_tick(s) == 9
    original = await command(db, s, final_req)
    assert original['phase'] == 'completed' and original['result']['repaired']
    assert not original['awaiting_reaction']


async def test_new_round_can_counter_same_long_spell_again(client, db_session, fighter_battle):
    db = db_session
    s, c, combat, headers = await setup(db, fighter_battle)
    req = start_request(s, c, combat)
    await begin(db, s, req)
    first = await prompt(client, s, c, headers)
    await react(client, s, headers, choice(c, combat, first))
    for entity in (s, c, combat): await db.refresh(entity)
    combat.round_number = 2
    await advance_combat_clock(db, s, combat, previous_round=1)
    save_turn_state(combat, c.id, {'action_used': False, 'reaction_used': False})
    save_turn_state(combat, 'target', {'reaction_used': False})
    await db.commit()
    result = await command(db, s, request(s, c, record(s, req), combat))
    assert result['awaiting_reaction'] and result['credited_rounds'] == 2
    second = await prompt(client, s, c, headers)
    assert second['pending_reaction_id'] != first['pending_reaction_id']
    assert (await react(client, s, headers, choice(c, combat, second, 'decline')))['phase'] == 'interrupted'


async def test_force_end_clears_private_stack_preserving_paid_resources(db_session, fighter_battle):
    db = db_session
    s, c, combat, _ = await setup(db, fighter_battle)
    req = start_request(s, c, combat)
    await begin(db, s, req)
    assert record(s, req).counter_window
    await leave_combat_clock(db, s, combat)
    await db.commit()
    await db.refresh(s)
    assert record(s, req).counter_window is None and record(s, req).phase == 'interrupted'
    assert 'pending_spell_reaction' not in get_turn_state(combat, c.id)
    assert s.game_state['enemies'][0]['spell_slots']['3rd'] == 1 and c.spell_slots['3rd'] == 2


@pytest.mark.parametrize('before', [False, True])
async def test_bonus_action_spell_and_long_cantrip_are_mutually_exclusive(db_session, fighter_battle, before):
    from services.combat_spell_roll_service import spell_timing_error
    db = db_session
    s, c, combat, _ = await setup(db, fighter_battle, defend=False)
    if before: save_turn_state(combat, c.id, {'bonus_spell_cast': True})
    await db.commit()
    req = start_request(s, c, combat)
    if before:
        with pytest.raises(HTTPException): await begin(db, s, req)
        await db.refresh(s)
        await db.refresh(c)
        assert req.request_id not in read_gameplay_state(s).adjudication.long_castings
        assert s.game_state['enemies'][0]['spell_slots']['3rd'] == 2
    else:
        await begin(db, s, req)
        assert spell_timing_error(get_turn_state(combat, c.id), action_cost='bonus')


@pytest.mark.parametrize('slot,roll,expected', [(3, 20, 'casting'), (3, 1, 'interrupted'), (4, None, 'casting')])
async def test_human_selects_actual_counterspell_slot(client, db_session, fighter_battle, monkeypatch, slot, roll, expected):
    def server_roll(_):
        assert roll is not None, 'An equal-or-higher slot must not roll'
        return {'rolls': [roll]}
    monkeypatch.setattr('services.long_casting_counterspell_service.roll_dice', server_roll)
    db = db_session
    s, c, combat, headers = await setup(db, fighter_battle, enemy_slots={'4th': 1})
    req = start_request(s, c, combat)
    await begin(db, s, req)
    pending = await prompt(client, s, c, headers)
    assert [option['spell_slot_level'] for option in pending['options']] == [3, 4]
    assert 'DC 14' in pending['options'][0]['effect']
    assert '自动反制' in pending['options'][1]['effect']
    result = await react(client, s, headers, choice(c, combat, pending, spell_slot_level=slot))
    await db.refresh(c)
    assert c.spell_slots[f'{slot}rd' if slot == 3 else '4th'] == (1 if slot == 3 else 0)
    assert result['phase'] == expected


async def test_third_counterspell_can_cancel_the_players_counterspell(client, db_session, fighter_battle):
    db = db_session
    s, c, combat, headers = await setup(db, fighter_battle)
    enemies = deepcopy(s.game_state['enemies'])
    enemies.append({**deepcopy(enemies[0]), 'id': 'second-mage'})
    s.game_state = {**s.game_state, 'enemies': enemies}
    combat.entity_positions = {**combat.entity_positions, 'second-mage': {'x': 7, 'y': 5}}
    await db.commit()
    req = start_request(s, c, combat)
    await begin(db, s, req)
    saved = await prompt(client, s, c, headers)
    result = await react(client, s, headers, choice(c, combat, saved))
    assert result['phase'] == 'interrupted' and not result['awaiting_reaction']
    for entity in (s, c, combat): await db.refresh(entity)
    assert c.spell_slots['3rd'] == 1
    assert [row['spell_slots']['3rd'] for row in s.game_state['enemies']] == [1, 1]
    logs = (await db.scalars(select(GameLog).where(GameLog.session_id == s.id))).all()
    events = [row.dice_result for row in logs if (row.dice_result or {}).get('type') == 'long_casting_counterspell']
    assert len(events) == 1 and len([row for row in events[0]['events'] if row['kind'] == 'paid']) == 3


@pytest.mark.parametrize('ai', [False, True])
async def test_second_party_caster_can_defend_after_first_declines(client, db_session, fighter_battle, ai):
    from tests.integration.test_mending_targets import companion
    from services.character_control_service import set_character_control
    db = db_session
    s, c, combat, headers = await setup(db, fighter_battle)
    peer = await companion(db, s, c)
    peer.char_class, peer.level = 'Wizard', 7
    peer.known_spells = peer.prepared_spells = ['Counterspell']
    peer.spell_slots = {'3rd': 1}
    s.game_state = {**s.game_state, 'companion_ids': [peer.id]}
    if not ai: set_character_control(s, peer, user_id=s.user_id)
    combat.entity_positions = {**combat.entity_positions, peer.id: {'x': 5, 'y': 6}}
    await db.commit()
    req = start_request(s, c, combat)
    await begin(db, s, req)
    first = await prompt(client, s, c, headers)
    response = await react(client, s, headers, choice(c, combat, first, 'decline'))
    assert response['awaiting_reaction']
    if not ai:
        saved = await prompt(client, s, peer, headers)
        response = await react(client, s, headers, choice(peer, combat, saved))
    assert response['awaiting_reaction'] and response['phase'] == 'casting'
    nested = await prompt(client, s, c, headers)
    assert nested['caster_id'] == peer.id and nested['spell_name'] == 'Counterspell'
    response = await react(client, s, headers, choice(c, combat, nested, 'decline'))
    assert response['phase'] == 'casting' and not response['awaiting_reaction']
    await db.refresh(peer)
    await db.refresh(c)
    assert peer.spell_slots['3rd'] == 0 and c.spell_slots['3rd'] == 2


@pytest.mark.parametrize('fault', ['effect', 'before_commit', 'after_commit'])
async def test_counterspell_faults_and_original_http_retry_do_not_double_pay(client, db_session, fighter_battle, monkeypatch, fault):
    from sqlalchemy.ext.asyncio import AsyncSession
    from services import long_casting_counterspell_service as service
    db = db_session
    s, c, combat, headers = await setup(db, fighter_battle)
    req = start_request(s, c, combat)
    await begin(db, s, req)
    saved = await prompt(client, s, c, headers)
    payload = choice(c, combat, saved)
    url, actor_id = f'/game/combat/{s.id}/reaction', c.id
    real_advance, real_commit = service._advance, AsyncSession.commit
    async def fail_effect(*args, **kwargs):
        await real_advance(*args, **kwargs)
        raise RuntimeError('injected after stack effect')
    async def fail_commit(instance):
        if fault == 'after_commit': await real_commit(instance)
        raise RuntimeError('injected commit boundary')
    with monkeypatch.context() as patch:
        if fault == 'effect': patch.setattr(service, '_advance', fail_effect)
        else: patch.setattr(AsyncSession, 'commit', fail_commit)
        # ASGITransport propagates server exceptions in this test client.
        with pytest.raises(RuntimeError, match='injected'):
            await client.post(url, headers=headers, json=payload)
    await db.rollback()
    for entity in (s, c, combat): await db.refresh(entity)
    assert c.spell_slots['3rd'] == (1 if fault == 'after_commit' else 2)
    assert bool(record(s, req).counter_window) == (fault != 'after_commit')
    result = await react(client, s, headers, payload)
    assert result['phase'] == 'casting' and not result['awaiting_reaction']
    assert await react(client, s, headers, payload) == result
    await db.refresh(c)
    assert c.id == actor_id and c.spell_slots['3rd'] == 1


async def test_counterspell_choice_and_receipt_follow_current_multiplayer_controller(client, db_session, fighter_battle, sample_user):
    from datetime import datetime
    from api.auth import create_token
    from models import User, SessionMember
    from services.character_control_service import set_character_control
    db = db_session
    s, c, combat, headers = await setup(db, fighter_battle)
    guest = User(id=str(uuid4()), username='counterspell-controller', password_hash='unused')
    db.add(guest)
    await db.flush()
    s.is_multiplayer, s.host_user_id = True, sample_user.id
    host_seat = SessionMember(session_id=s.id, user_id=sample_user.id, character_id=c.id, role='host', last_seen_at=datetime.utcnow())
    guest_seat = SessionMember(session_id=s.id, user_id=guest.id, role='player', last_seen_at=datetime.utcnow())
    db.add_all([host_seat, guest_seat])
    await db.commit()
    req = start_request(s, c, combat)
    await begin(db, s, req)
    saved = await prompt(client, s, c, headers)
    set_character_control(s, c, user_id=guest.id)
    host_seat.character_id, guest_seat.character_id = None, c.id
    await db.commit()
    payload = choice(c, combat, saved)
    guest_headers = {'Authorization': f'Bearer {create_token(guest.id, guest.username)}'}
    before = await client.get(f'/game/combat/{s.id}', headers=headers)
    assert saved['pending_reaction_id'] not in str(before.json())
    rejected = await client.post(f'/game/combat/{s.id}/reaction', headers=headers, json=payload)
    assert rejected.status_code == 403
    result = await react(client, s, guest_headers, payload)
    assert result['phase'] == 'casting'
    rejected = await client.post(f'/game/combat/{s.id}/reaction', headers=headers, json=payload)
    assert rejected.status_code == 403
    assert await react(client, s, guest_headers, payload) == result


async def test_human_policy_never_does_not_hide_manual_choice(client, db_session, fighter_battle):
    s, c, combat, headers = await setup(db_session, fighter_battle)
    c.class_resources = {**c.class_resources, 'counterspell_policy': 'never'}
    await db_session.commit()
    req = start_request(s, c, combat)
    assert (await begin(db_session, s, req))['awaiting_reaction']
    saved = await prompt(client, s, c, headers)
    assert (await react(client, s, headers, choice(c, combat, saved)))['phase'] == 'casting'


@pytest.mark.parametrize('invalid', ['identity', 'combat', 'target', 'unavailable_slot'])
async def test_changed_reaction_intent_is_rejected_before_cost(client, db_session, fighter_battle, invalid):
    s, c, combat, headers = await setup(db_session, fighter_battle)
    await begin(db_session, s, start_request(s, c, combat))
    saved = await prompt(client, s, c, headers)
    changes = {'identity': {'pending_reaction_id': 'obsolete'}, 'combat': {'combat_id': 'previous-combat'},
        'target': {'target_id': c.id}, 'unavailable_slot': {'spell_slot_level': 9}}[invalid]
    response = await client.post(f'/game/combat/{s.id}/reaction', headers=headers,
        json=choice(c, combat, saved, **changes))
    assert response.status_code == 409, response.text
    await db_session.refresh(c)
    await db_session.refresh(combat)
    assert c.spell_slots == {'3rd': 2, '4th': 1}
    assert not get_turn_state(combat, c.id).get('reaction_used')
    assert (await prompt(client, s, c, headers))['pending_reaction_id'] == saved['pending_reaction_id']


async def test_pending_counterspell_blocks_end_turn_and_new_casting_action(client, db_session, fighter_battle):
    from services.combat_death_save_service import turn_token
    s, c, combat, headers = await setup(db_session, fighter_battle)
    req = start_request(s, c, combat)
    await begin(db_session, s, req)
    response = await client.post(f'/game/combat/{s.id}/end-turn', headers=headers, json={
        'request_id': str(uuid4()), 'combat_id': combat.id, 'expected_turn_token': turn_token(combat)})
    assert response.status_code == 409, response.text
    with pytest.raises(HTTPException) as error:
        await command(db_session, s, request(s, c, record(s, req), combat))
    assert error.value.status_code == 409
    await db_session.refresh(combat)
    assert combat.current_turn_index == 0 and record(s, req).credited_rounds == 1
    assert (await begin(db_session, s, req))['awaiting_reaction']


async def test_concurrent_http_retries_and_cold_read_have_one_payment_and_log(client, db_session, fighter_battle):
    import asyncio
    from sqlalchemy.ext.asyncio import async_sessionmaker
    from models import Session, Character, CombatState
    s, c, combat, headers = await setup(db_session, fighter_battle)
    req = start_request(s, c, combat)
    await begin(db_session, s, req)
    saved = await prompt(client, s, c, headers)
    payload = choice(c, combat, saved, spell_slot_level=4)
    # The app dependency creates an independent DB session for every request.
    first, second = await asyncio.gather(react(client, s, headers, payload), react(client, s, headers, payload))
    assert first == second and first['phase'] == 'casting'
    maker = async_sessionmaker(db_session.bind, expire_on_commit=False)
    async with maker() as fresh:
        session = await fresh.get(Session, s.id)
        actor = await fresh.get(Character, c.id)
        board = await fresh.get(CombatState, combat.id)
        assert actor.spell_slots == {'3rd': 2, '4th': 0}
        assert session.game_state['enemies'][0]['spell_slots']['3rd'] == 1
        assert record(session, req).counter_window is None and record(session, req).credited_rounds == 1
        assert 'pending_spell_reaction' not in get_turn_state(board, c.id)
        logs = (await fresh.scalars(select(GameLog).where(GameLog.session_id == s.id))).all()
        assert len([row for row in logs if (row.dice_result or {}).get('type') == 'long_casting_counterspell']) == 1
        assert not (await begin(fresh, session, req))['awaiting_reaction']


async def test_departed_root_can_be_closed_by_remaining_reactor_without_mutating_old_sheet(client, db_session, fighter_battle):
    from tests.integration.test_mending_targets import companion
    from services.character_control_service import set_character_control
    s, c, combat, headers = await setup(db_session, fighter_battle, defend=False)
    peer = await companion(db_session, s, c)
    peer.char_class, peer.level = 'Wizard', 7
    peer.known_spells = peer.prepared_spells = ['Counterspell']
    peer.spell_slots = {'3rd': 1}
    s.game_state = {**s.game_state, 'companion_ids': [peer.id]}
    set_character_control(s, peer, user_id=s.user_id)
    combat.entity_positions = {**combat.entity_positions, peer.id: {'x': 5, 'y': 6}}
    await db_session.commit()
    req = start_request(s, c, combat)
    await begin(db_session, s, req)
    saved = await prompt(client, s, peer, headers)
    c.session_id = None
    before = deepcopy(c.concentration)
    await db_session.commit()
    restored = await prompt(client, s, peer, headers)
    assert restored['can_react'] and not restored['options']
    response = await react(client, s, headers, choice(peer, combat, saved, 'decline'))
    assert response['phase'] == 'interrupted' and not response['awaiting_reaction']
    for entity in (s, c, peer): await db_session.refresh(entity)
    assert c.concentration == before and peer.spell_slots['3rd'] == 1
    assert record(s, req).interruption_reason == 'missing_caster'
