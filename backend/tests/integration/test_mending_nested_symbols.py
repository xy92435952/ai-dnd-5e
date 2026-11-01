"""Stable physical attachments, exact repair and atomic fragment consumption."""
import asyncio
from copy import deepcopy

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm.attributes import flag_modified

from models import GameLog
from schemas.gameplay import WorldEntity
from schemas.physical_damage import PhysicalPart
from services.gameplay_domain import read_gameplay_state, write_gameplay_state
from services.inventory_trade_service import transfer_item
from services.long_casting_clock_service import world_tick, enter_combat_clock
from services.weapon_bond_service import plane_of
from services.world_state_service import current_location_id
from tests.integration.test_long_casting_player import player_cast, view, body, post  # noqa: F401
from tests.integration.test_mending_executor import equip
from tests.integration.test_mending_fragments import begin, finish
from tests.integration.test_mending_targets import companion, scene
from tests.integration.test_holy_symbol import command, send
from tests.integration.test_fighter_advanced_endpoints import fighter_battle  # noqa: F401
from tests.integration.test_ai_long_casting import ai, mock_enemy_turn
from tests.integration.test_long_casting_handoff import control, reload

pytestmark = pytest.mark.integration
TARGET = {'item_id': 'symbol-1', 'break_id': 'split'}


def attach(c):
    equipment = deepcopy(c.equipment)
    symbol = {**equipment['gear'].pop(), 'name': 'Holy Symbol', 'instance_id': 'symbol-1', 'held': False}
    equipment['shield'] = {'name': 'Shield', 'instance_id': 'shield-1', 'quantity': 1,
        'equipped': False, 'ac_bonus': 2, 'charges': 0, 'holy_symbol': symbol,
        'physical_damage': deepcopy(symbol['physical_damage'])}
    c.equipment = equipment


@pytest.fixture
async def mounted(db_session, player_cast):
    s, c, h = player_cast
    attach(c)
    await db_session.commit()
    return s, c, h


def repaired(item):
    return bool(item['physical_damage']['breaks'][0].get('repaired'))


def ground(s, c, shield):
    s.game_state = {**s.game_state, 'ground_items': [{'id': 'ground-shield', 'item': shield,
        'status': 'available', 'holder': 'ground', 'location_id': current_location_id(s), 'plane': plane_of(c, s)}]}
    scene(s, c, {'ground-shield': {'x': 6, 'y': 5}})


@pytest.mark.parametrize('target_id', ['symbol-1', 'shield-1'])
async def test_exact_child_or_parent_only_and_all_original_commands_replay(client, db_session, mounted, target_id):
    s, c, h = mounted
    initial = await view(client, *mounted)
    assert len(initial['targets']) == 4
    assert any(row['name'] == 'Holy Symbol（Shield上）' for row in initial['targets'])
    before = deepcopy(c.equipment)
    target = {**TARGET, 'item_id': target_id}
    req, first = await begin(client, mounted, target)
    requests = [('start', req, first)]
    for _ in range(9):
        req = body(c, await view(client, *mounted), casting_id=first['casting_id'])
        result = await post(client, s, h, 'continue', req)
        requests.append(('continue', req, result))
    assert result['phase'] == 'completed'
    await reload(db_session, s, c)
    expected = deepcopy(before)
    selected = expected['shield']['holy_symbol'] if target_id == 'symbol-1' else expected['shield']
    # PhysicalDamage canonicalizes the untouched fracture defaults, too.
    from schemas.physical_damage import PhysicalDamage
    damage = PhysicalDamage.model_validate(selected['physical_damage'])
    damage.breaks[0].repaired = True
    selected['physical_damage'] = damage.model_dump(mode='json')
    assert c.equipment == expected and world_tick(s) == 10
    for kind, req, receipt in requests:
        replay = await post(client, s, h, kind, req)
        if kind == 'start': assert replay['phase'] == 'completed'
        else: assert replay == {**receipt, 'session_revision': result['session_revision']}
    await reload(db_session, s, c)
    assert c.equipment == expected and world_tick(s) == 10
    assert c.spell_slots == {'1st': 4, '2nd': 2} and not c.concentration
    logs = list(await db_session.scalars(select(GameLog).where(GameLog.session_id == s.id)))
    assert sum((log.dice_result or {}).get('type') == 'mending' for log in logs) == 1


@pytest.mark.parametrize('placement', ['stowed', 'worn_visible', 'shield'])
async def test_actual_symbol_command_can_relocate_target_midcast_without_repairing_old_path(client, db_session, mounted, placement):
    s, c, h = mounted
    if placement == 'shield':
        await send(client, c, h, await command(client, c, h, 'stowed', 'shield'))
    original, first = await begin(client, mounted, TARGET)
    req = await command(client, c, h, placement, 'gear' if placement == 'shield' else 'shield')
    receipt = await send(client, c, h, req)
    assert (await finish(client, mounted, first))['phase'] == 'completed'
    await reload(db_session, s, c)
    item = c.equipment['shield']['holy_symbol'] if placement == 'shield' else next(
        row for row in c.equipment['gear'] if row.get('instance_id') == 'symbol-1')
    assert repaired(item) and not repaired(c.equipment['shield'])
    before = deepcopy(c.equipment)
    assert await send(client, c, h, req) == receipt
    assert (await post(client, s, h, 'start', original))['phase'] == 'completed'
    await reload(db_session, s, c)
    assert c.equipment == before and world_tick(s) == 10


@pytest.mark.parametrize('holder', ['companion', 'enemy', 'ground'])
async def test_current_carrier_is_used_after_midcast_whole_shield_transfer(client, db_session, mounted, holder):
    s, c, h = mounted
    _, first = await begin(client, mounted, TARGET)
    await reload(db_session, s, c)
    moved = transfer_item(c.equipment, {}, item_name='Shield', item_category='shield')
    c.equipment = moved['source_equipment']
    equipment = moved['target_equipment']
    equipment['shield']['exposed'] = True
    if holder == 'companion':
        peer = await companion(db_session, s, c)
        peer.equipment = equipment
        s.game_state = {**s.game_state, 'companion_ids': [peer.id]}
        scene(s, c, {peer.id: {'x': 5, 'y': 6}})
    elif holder == 'enemy':
        s.game_state = {**s.game_state, 'enemies': [{'id': 'guard', 'name': 'Guard', 'hp_current': 10,
            'conditions': [], 'equipment': equipment}]}
        scene(s, c, {'guard': {'x': 5, 'y': 6}})
    else:
        ground(s, c, equipment['shield'])
    await db_session.commit()
    assert not (await view(client, *mounted))['continue_disabled_reason']
    assert (await finish(client, mounted, first))['phase'] == 'completed'
    await reload(db_session, s, c)
    if holder == 'companion':
        await db_session.refresh(peer)
        shield = peer.equipment['shield']
    elif holder == 'enemy': shield = s.game_state['enemies'][0]['equipment']['shield']
    else: shield = s.game_state['ground_items'][0]['item']
    assert repaired(shield['holy_symbol']) and not repaired(shield)
    assert not c.equipment.get('shield') and world_tick(s) == 10


@pytest.mark.parametrize('cause', ['parent_stack', 'parent_bool', 'child_stack', 'parent_inaccessible',
    'child_inaccessible', 'duplicate_top', 'duplicate_parent', 'duplicate_ground', 'private', 'far', 'invisible'])
async def test_ambiguous_or_unreachable_child_is_private_and_free_to_reject(client, db_session, mounted, cause):
    s, c, h = mounted
    eq = deepcopy(c.equipment)
    shield = eq['shield']
    child = shield['holy_symbol']
    if cause == 'parent_stack': shield['quantity'] = 2
    if cause == 'parent_bool': shield['quantity'] = True
    if cause == 'child_stack': child['quantity'] = 2
    if cause == 'parent_inaccessible': shield['inaccessible'] = True
    if cause == 'child_inaccessible': child['inaccessible'] = True
    if cause == 'duplicate_top': eq['gear'].append(deepcopy(child))
    if cause == 'duplicate_parent': shield['instance_id'] = child['instance_id']
    if cause == 'duplicate_ground': ground(s, c, deepcopy(shield))
    if cause in ('private', 'far', 'invisible'):
        peer = await companion(db_session, s, c)
        peer.equipment = {'shield': eq.pop('shield')}
        if cause != 'private': peer.equipment['shield']['exposed'] = True
        if cause == 'invisible': peer.conditions = ['invisible']
        s.game_state = {**s.game_state, 'companion_ids': [peer.id]}
        scene(s, c, {peer.id: {'x': 12 if cause == 'far' else 6, 'y': 5}})
    c.equipment = eq
    flag_modified(c, 'equipment')
    await db_session.commit()
    current = await view(client, *mounted)
    assert TARGET not in [row['target'] for row in current['targets']]
    req = body(c, current, spell_name='Mending', target=TARGET)
    response = await client.post(f'/game/sessions/{s.id}/casting/start', headers=h, json=req)
    assert response.status_code == 409 and 'Holy Symbol' not in response.text
    await reload(db_session, s, c)
    assert world_tick(s) == 0 and not c.concentration


@pytest.mark.parametrize('cause', ['missing', 'new_break', 'duplicate'])
async def test_changed_child_ends_without_a_new_time_payment(client, db_session, mounted, cause):
    s, c, h = mounted
    original, first = await begin(client, mounted, TARGET)
    await reload(db_session, s, c)
    eq = deepcopy(c.equipment)
    child = eq['shield']['holy_symbol']
    if cause == 'missing': eq['shield'].pop('holy_symbol')
    if cause == 'new_break': child['physical_damage']['breaks'][0]['description'] = 'Different split'
    if cause == 'duplicate': eq['gear'].append(deepcopy(child))
    c.equipment = eq
    await db_session.commit()
    current = await view(client, *mounted)
    result = await post(client, s, h, 'continue', body(c, current, casting_id=first['casting_id']))
    assert result['phase'] == 'interrupted'
    assert (await post(client, s, h, 'start', original))['phase'] == 'interrupted'
    await reload(db_session, s, c)
    assert world_tick(s) == 1 and not c.concentration


async def test_carrier_must_be_accessible_again_at_completion(client, db_session, mounted):
    s, c, h = mounted
    _, first = await begin(client, mounted, TARGET)
    await reload(db_session, s, c)
    c.equipment = {**c.equipment, 'shield': {**c.equipment['shield'], 'inaccessible': True}}
    await db_session.commit()
    # As for ordinary targets, touch is checked at the start and final action.
    result = await finish(client, mounted, first)
    assert result['phase'] == 'interrupted'
    await reload(db_session, s, c)
    assert world_tick(s) == 10 and not repaired(c.equipment['shield']['holy_symbol'])


def fragment(s, target, item_id):
    state = read_gameplay_state(s)
    state.world.entities['fragment-1'] = WorldEntity(id='fragment-1', kind='object', name='Exact fragment',
        location_id=current_location_id(s), physical_part=PhysicalPart(target=target, item_id=item_id, weight_lb=0.1))
    write_gameplay_state(s, state)


@pytest.mark.parametrize('location', ['gear', 'nested', 'ground_nested', 'enemy_nested'])
async def test_joining_consumes_only_exact_fragment_and_preserves_its_carrier(client, db_session, mounted, location):
    s, c, h = mounted
    eq = deepcopy(c.equipment)
    # A child fragment can repair its own carrier without deleting that carrier.
    target = TARGET if location == 'gear' else {**TARGET, 'item_id': 'shield-1'}
    target_item = eq['shield']['holy_symbol'] if location == 'gear' else eq['shield']
    fracture = target_item['physical_damage']['breaks'][0]
    fracture.update(parts_present=False, required_part_ids=['fragment-1'])
    if location == 'gear':
        part = {'name': 'Exact fragment', 'instance_id': 'piece-1', 'quantity': 1, 'physical_part_id': 'fragment-1'}
        eq['gear'].append(part)
    else:
        part = eq['shield']['holy_symbol']
        part['physical_part_id'] = 'fragment-1'
    if location == 'ground_nested':
        ground(s, c, eq.pop('shield'))
    elif location == 'enemy_nested':
        s.game_state = {**s.game_state, 'enemies': [{'id': 'guard', 'hp_current': 10,
            'equipment': {'shield': {**eq.pop('shield'), 'exposed': True}}}]}
        scene(s, c, {'guard': {'x': 6, 'y': 5}})
    c.equipment = eq
    fragment(s, target, part['instance_id'])
    await db_session.commit()
    original, first = await begin(client, mounted, target)
    assert (await finish(client, mounted, first))['phase'] == 'completed'
    await reload(db_session, s, c)
    if location == 'ground_nested': shield = s.game_state['ground_items'][0]['item']
    elif location == 'enemy_nested': shield = s.game_state['enemies'][0]['equipment']['shield']
    else: shield = c.equipment['shield']
    assert repaired(shield['holy_symbol'] if location == 'gear' else shield)
    if location == 'gear': assert len(c.equipment['gear']) == 1
    else: assert 'holy_symbol' not in shield
    assert shield['instance_id'] == 'shield-1' and shield['ac_bonus'] == 2
    assert read_gameplay_state(s).world.entities['fragment-1'].physical_part.joined
    before = deepcopy((s.game_state, c.equipment))
    assert (await post(client, s, h, 'start', original))['phase'] == 'completed'
    await reload(db_session, s, c)
    assert (s.game_state, c.equipment) == before


async def test_parent_cannot_be_consumed_as_its_own_childs_fragment(client, db_session, mounted):
    s, c, h = mounted
    eq = deepcopy(c.equipment)
    eq['shield']['physical_part_id'] = 'fragment-1'
    eq['shield']['holy_symbol']['physical_damage']['breaks'][0].update(parts_present=False, required_part_ids=['fragment-1'])
    c.equipment = eq
    fragment(s, TARGET, 'shield-1')
    await db_session.commit()
    current = await view(client, *mounted)
    assert TARGET not in [row['target'] for row in current['targets']]
    response = await client.post(f'/game/sessions/{s.id}/casting/start', headers=h,
        json=body(c, current, spell_name='Mending', target=TARGET))
    assert response.status_code == 409
    await reload(db_session, s, c)
    assert c.equipment == eq and world_tick(s) == 0


@pytest.mark.parametrize('fault', ['before', 'after'])
async def test_last_action_commit_fault_preserves_single_repair_and_original_request(client, db_session, mounted, monkeypatch, fault):
    s, c, h = mounted
    _, first = await begin(client, mounted, TARGET)
    for _ in range(8):
        await post(client, s, h, 'continue', body(c, await view(client, *mounted), casting_id=first['casting_id']))
    final = body(c, await view(client, *mounted), casting_id=first['casting_id'])
    commit = AsyncSession.commit
    async def fail(instance):
        if fault == 'after': await commit(instance)
        raise RuntimeError('nested repair commit fault')
    with monkeypatch.context() as patch:
        patch.setattr(AsyncSession, 'commit', fail)
        with pytest.raises(RuntimeError, match='nested repair'):
            await post(client, s, h, 'continue', final)
    await reload(db_session, s, c)
    assert world_tick(s) == (9 if fault == 'before' else 10)
    assert repaired(c.equipment['shield']['holy_symbol']) == (fault == 'after')
    results = await asyncio.gather(*(post(client, s, h, 'continue', final) for _ in range(2)))
    assert results[0] == results[1] and results[0]['phase'] == 'completed'
    await reload(db_session, s, c)
    assert world_tick(s) == 10 and repaired(c.equipment['shield']['holy_symbol'])
    assert not repaired(c.equipment['shield'])


async def test_real_ai_turns_finish_original_nested_target_and_human_recovers_receipt(client, db_session, fighter_battle, monkeypatch):
    s, c, combat, h = fighter_battle
    equip(c)
    attach(c)
    enter_combat_clock(s, combat)
    await db_session.commit()
    decision = mock_enemy_turn(monkeypatch, c.id)
    original, first = await begin(client, (s, c, h), TARGET)
    await control(client, s, c, h)
    for number in range(1, 11):
        req, result = await ai(client, db_session, s, combat, h)
        assert result['spell_result']['credited_rounds'] == number
        assert (await ai(client, db_session, s, combat, h, req))[1] == result
        await ai(client, db_session, s, combat, h)
    await control(client, s, c, h, 'human')
    assert (await post(client, s, h, 'start', original))['phase'] == 'completed'
    await reload(db_session, s, c)
    assert repaired(c.equipment['shield']['holy_symbol']) and not repaired(c.equipment['shield'])
    assert world_tick(s) == 10 and decision.await_count == 10


async def test_formal_room_leave_and_claim_preserve_nested_target_and_receipt_permissions(client, db_session, mounted, sample_user):
    from datetime import datetime
    from uuid import uuid4
    from api.auth import create_token
    from models import User, SessionMember
    s, c, guest_headers = mounted
    host = User(id=str(uuid4()), username='nested-host', password_hash='unused')
    db_session.add(host)
    await db_session.flush()
    s.is_multiplayer, s.host_user_id, s.room_code = True, host.id, 'NEST69'
    s.game_state = {**s.game_state, 'multiplayer': {'game_started': True, 'current_speaker_user_id': sample_user.id}}
    db_session.add_all([SessionMember(session_id=s.id, user_id=host.id, role='host', last_seen_at=datetime.utcnow()),
        SessionMember(session_id=s.id, user_id=sample_user.id, character_id=c.id, role='player', last_seen_at=datetime.utcnow())])
    await db_session.commit()
    host_headers = {'Authorization': 'Bearer ' + create_token(host.id, host.username)}
    original, first = await begin(client, mounted, TARGET)
    denied = await client.get(f'/game/sessions/{s.id}/casting/{c.id}', headers=host_headers)
    assert denied.status_code == 403 and 'Holy Symbol' not in denied.text
    left = await client.post(f'/game/rooms/{s.id}/leave', headers=guest_headers)
    assert left.status_code == 200, left.text
    claimed = await client.post(f'/game/rooms/{s.id}/claim-character', headers=host_headers, json={'character_id': c.id})
    assert claimed.status_code == 200, claimed.text
    assert (await post(client, s, host_headers, 'start', original))['credited_rounds'] == 1
    assert (await finish(client, (s, c, host_headers), first))['phase'] == 'completed'
    denied = await client.post(f'/game/sessions/{s.id}/casting/start', headers=guest_headers, json=original)
    assert denied.status_code == 403 and 'Holy Symbol' not in denied.text
    await reload(db_session, s, c)
    assert world_tick(s) == 10 and repaired(c.equipment['shield']['holy_symbol'])
    assert not repaired(c.equipment['shield'])
