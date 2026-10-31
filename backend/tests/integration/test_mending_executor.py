"""Real persistent Mending executor; no spell effect or material probes."""
import asyncio
from copy import deepcopy
from uuid import uuid4

import pytest
from fastapi import HTTPException
from sqlalchemy import select

from models import GameLog, User, SessionMember
from schemas.long_casting_command import MendingStart
from services.mending_service import start_mending, SPELL_ID
from services.gameplay_domain import read_gameplay_state, write_gameplay_state, public_gameplay_state
from services.gameplay_lock import gameplay_session_lock
from services.long_casting_clock_service import world_tick
from services.long_casting_service import cancel_long_casting
from services.character_control_service import set_character_control
from services.dnd_rules import calc_derived
from tests.integration.test_long_casting_actions import request, command, saved
from tests.integration.test_fighter_advanced_endpoints import fighter_battle  # noqa: F401

pytestmark = pytest.mark.integration


def equip(c):
    c.char_class, c.subclass, c.level = 'Wizard', None, 3
    c.derived = calc_derived('Wizard', 3, c.ability_scores, None)
    c.cantrips, c.spell_slots = [SPELL_ID], {'1st': 4, '2nd': 2}
    c.equipment = {'gold': 5, 'gear': [
        {'name': 'Lodestone', 'quantity': 2},
        {'name': 'Broken magic key', 'instance_id': 'key-1', 'quantity': 1, 'charges': 0, 'magic_lost': True,
         'physical_damage': {'version': 1, 'breaks': [
             {'id': 'split', 'description': 'One split', 'dimensions_inches': [12.0, 0.0, 0.0], 'parts_present': True},
             {'id': 'dent', 'description': 'Another break', 'dimensions_inches': [2.0, 1.0, 0.0], 'parts_present': True},
         ]}}]}


def start_request(s, c, combat=None, **changes):
    from services.combat_death_save_service import turn_token
    return MendingStart.model_validate({'request_id': str(uuid4()), 'character_id': c.id, 'spell_name': SPELL_ID,
        'target': {'item_id': 'key-1', 'break_id': 'split'}, 'mode': 'combat' if combat else 'exploration',
        **({'combat_id': combat.id, 'expected_turn_token': turn_token(combat)} if combat else {'expected_world_tick': world_tick(s)}),
        **changes})


async def begin(db, s, req, user=None):
    async with gameplay_session_lock(s.id):
        result = await start_mending(db, s, req, user_id=user or s.user_id)
        await db.commit()
        return result


def record(s, req):
    return read_gameplay_state(s).adjudication.long_castings[req.request_id]


def broken(c):
    return c.equipment['gear'][1]['physical_damage']['breaks']


async def test_real_minute_repairs_exact_break_without_slots_materials_magic_or_duplicate_log(db_session, sample_session, sample_character):
    db, s, c = db_session, sample_session, sample_character
    equip(c)
    await db.commit()
    req = start_request(s, c)
    first = await begin(db, s, req)
    assert first['phase'] == 'casting' and first['credited_rounds'] == 1 and world_tick(s) == 1
    assert await begin(db, s, req) == first
    assert not broken(c)[0].get('repaired') and c.spell_slots == {'1st': 4, '2nd': 2}
    for _ in range(9):
        final = await command(db, s, request(s, c, record(s, req)))
    await db.refresh(s)
    await db.refresh(c)
    assert final['phase'] == 'completed' and world_tick(s) == 10
    assert broken(c)[0]['repaired'] and not broken(c)[1]['repaired']
    assert c.equipment['gear'][0]['quantity'] == 2 and c.equipment['gold'] == 5
    assert c.equipment['gear'][1]['charges'] == 0 and c.equipment['gear'][1]['magic_lost']
    assert c.hp_current == 12 and c.concentration is None
    assert c.spell_slots == {'1st': 4, '2nd': 2}
    # Terminal replay needs neither the target nor knowledge/components.
    c.equipment, c.cantrips = {}, []
    await db.commit()
    replay = await begin(db, s, req)
    assert replay['result'] == final['result'] and replay['phase'] == 'completed'
    assert world_tick(s) == 10 and c.equipment == {}
    logs = (await db.scalars(select(GameLog).where(GameLog.session_id == s.id))).all()
    assert len([row for row in logs if (row.dice_result or {}).get('type') == 'mending']) == 1
    assert 'key-1' not in str(public_gameplay_state(s))


@pytest.mark.parametrize('invalid', ['unlearned', 'wrong_spell', 'material', 'silenced', 'hands', 'quantity', 'large',
    'parts', 'missing', 'duplicate', 'repaired', 'malformed', 'clock', 'absent'])
async def test_start_rejects_without_mutating_old_concentration_or_time(db_session, sample_session, sample_character, invalid):
    from services.combat_concentration_effect_service import set_concentration_with_cleanup
    db, s, c = db_session, sample_session, sample_character
    equip(c)
    await set_concentration_with_cleanup(db, s, c, 'Bless')
    req = start_request(s, c, **({'spell_name': 'Identify'} if invalid == 'wrong_spell' else {}))
    gear = deepcopy(c.equipment['gear'])
    if invalid == 'unlearned': c.cantrips = []
    if invalid == 'material': gear[0]['quantity'] = 1
    if invalid == 'silenced': c.conditions = ['silenced']
    if invalid == 'hands': c.equipment = {**c.equipment, 'weapons': [{'name': 'Dagger', 'equipped': True}], 'shield': {'name': 'Shield'}}
    if invalid == 'quantity': gear[1]['quantity'] = 2
    if invalid == 'large': gear[1]['physical_damage']['breaks'][0]['dimensions_inches'][0] = 12.01
    if invalid == 'parts': gear[1]['physical_damage']['breaks'][0]['parts_present'] = False
    if invalid == 'missing': gear.pop(1)
    if invalid == 'duplicate': gear.append(deepcopy(gear[1]))
    if invalid == 'repaired': gear[1]['physical_damage']['breaks'][0]['repaired'] = True
    if invalid == 'malformed': gear[1]['physical_damage']['breaks'][0]['dimensions_inches'] = ['12', 0, 0]
    if invalid == 'clock': req.expected_world_tick = 9
    if invalid == 'absent': c.class_resources = {**c.class_resources, 'current_location_id': 'elsewhere'}
    c.equipment = {**c.equipment, 'gear': gear}
    await db.commit()
    before = deepcopy((s.game_state, c.concentration, c.class_resources, c.equipment, c.spell_slots))
    with pytest.raises(HTTPException):
        await start_mending(db, s, req, user_id=s.user_id)
    # Commit deliberately: failed start owns its savepoint, not only API rollback.
    await db.commit()
    await db.refresh(s)
    await db.refresh(c)
    assert (s.game_state, c.concentration, c.class_resources, c.equipment, c.spell_slots) == before


@pytest.mark.parametrize('change', ['material', 'item', 'learned', 'silenced', 'break_changed', 'absent'])
@pytest.mark.parametrize('peer', [False, True])
async def test_midcast_invalidity_stops_instead_of_hanging_and_never_repairs(db_session, sample_session, sample_character, change, peer):
    from services.exploration_interval_service import advance_exploration_interval
    db, s, c = db_session, sample_session, sample_character
    equip(c)
    await db.commit()
    req = start_request(s, c)
    await begin(db, s, req)
    gear = deepcopy(c.equipment['gear'])
    if change == 'material': gear[0]['quantity'] = 1
    if change == 'item': gear.pop(1)
    if change == 'learned': c.cantrips = []
    if change == 'silenced': c.conditions = ['silenced']
    if change == 'absent': c.class_resources = {**(c.class_resources or {}), 'current_location_id': 'elsewhere'}
    if change == 'break_changed': gear[1]['physical_damage']['breaks'][0]['description'] = 'A different split'
    c.equipment = {**c.equipment, 'gear': gear}
    await db.commit()
    if peer:
        await advance_exploration_interval(db, s, 'another-party-action')
        await db.commit()
    else:
        result = await command(db, s, request(s, c, record(s, req)))
        assert result['phase'] == 'interrupted'
    await db.refresh(s)
    await db.refresh(c)
    assert record(s, req).phase == 'interrupted' and record(s, req).credited_rounds == 1
    assert world_tick(s) == (2 if peer else 1) and c.concentration is None
    assert not (c.equipment['gear'][-1].get('physical_damage', {}).get('breaks') or [{}])[0].get('repaired')
    assert (await begin(db, s, req))['phase'] == 'interrupted'


async def test_ready_from_peer_clock_finishes_without_extra_interval_and_cannot_override_executor(db_session, sample_session, sample_character):
    from services.exploration_interval_service import advance_exploration_interval
    from unittest.mock import AsyncMock
    db, s, c = db_session, sample_session, sample_character
    equip(c)
    await db.commit()
    req = start_request(s, c)
    await begin(db, s, req)
    for i in range(9): await advance_exploration_interval(db, s, f'peer:{i}')
    await db.commit()
    assert record(s, req).phase == 'ready' and world_tick(s) == 10
    assert not broken(c)[0].get('repaired')
    fake = AsyncMock(return_value={'forged': True})
    final = await command(db, s, request(s, c, record(s, req)), resolve=fake)
    assert final['phase'] == 'completed' and final['result']['repaired'] and world_tick(s) == 10
    fake.assert_not_awaited()


async def test_same_request_cannot_switch_equivalent_alias_or_break(db_session, sample_session, sample_character):
    db, s, c = db_session, sample_session, sample_character
    equip(c)
    await db.commit()
    req = start_request(s, c)
    await begin(db, s, req)
    for update in ({'spell_name': 'Mending'}, {'target': req.target.model_copy(update={'break_id': 'dent'})}):
        with pytest.raises(HTTPException, match='同一施法请求'):
            await begin(db, s, req.model_copy(update=update))
    assert world_tick(s) == 1 and not broken(c)[0].get('repaired')


@pytest.mark.parametrize('stage', ['start_before', 'final_before', 'final_after', 'executor'])
async def test_transaction_faults_preserve_item_time_and_exactly_once_result(db_session, sample_session, sample_character, monkeypatch, stage):
    from sqlalchemy.ext.asyncio import AsyncSession
    from services.long_casting_action_service import resolve_long_casting_step
    db, s, c = db_session, sample_session, sample_character
    equip(c)
    await db.commit()
    req = start_request(s, c)
    if stage != 'start_before':
        await begin(db, s, req)
        for _ in range(8): await command(db, s, request(s, c, record(s, req)))
        step = request(s, c, record(s, req))
    original_commit = AsyncSession.commit
    async def commit_fault(current):
        if stage == 'final_after': await original_commit(current)
        raise RuntimeError('synthetic delivery/commit fault')
    if stage == 'executor':
        from services.long_spell_execution_service import resolve_long_spell
        async def effect_fault(*args):
            await resolve_long_spell(*args)
            raise RuntimeError('after physical repair but before receipt')
        monkeypatch.setattr('services.long_spell_execution_service.resolve_long_spell', effect_fault)
    else:
        monkeypatch.setattr(AsyncSession, 'commit', commit_fault)
    with pytest.raises(RuntimeError):
        if stage == 'start_before': await begin(db, s, req)
        else:
            await resolve_long_casting_step(db, s, step, user_id=s.user_id)
            await db.commit()
    await db.rollback()
    monkeypatch.undo()
    await db.refresh(s)
    await db.refresh(c)
    assert world_tick(s) == (0 if stage == 'start_before' else 10 if stage == 'final_after' else 9)
    assert bool(broken(c)[0].get('repaired')) == (stage == 'final_after')
    if stage == 'start_before':
        await begin(db, s, req)
        assert record(s, req).credited_rounds == 1 and world_tick(s) == 1
    else:
        final = await command(db, s, step)
        assert final['phase'] == 'completed' and broken(c)[0]['repaired'] and world_tick(s) == 10
        assert await command(db, s, step) == final


async def test_rule_invalidation_during_final_interval_is_terminal_with_time_preserved(db_session, sample_session, sample_character, monkeypatch):
    from services.long_casting_action_service import advance_exploration_interval
    db, s, c = db_session, sample_session, sample_character
    equip(c)
    await db.commit()
    req = start_request(s, c)
    await begin(db, s, req)
    for _ in range(8): await command(db, s, request(s, c, record(s, req)))
    async def changed_at_boundary(*args, **kwargs):
        timing = await advance_exploration_interval(*args, **kwargs)
        gear = deepcopy(c.equipment['gear'])
        gear[0]['quantity'] = 1
        c.equipment = {**c.equipment, 'gear': gear}
        return timing
    monkeypatch.setattr('services.long_casting_action_service.advance_exploration_interval', changed_at_boundary)
    final = await command(db, s, request(s, c, record(s, req)))
    await db.refresh(s)
    await db.refresh(c)
    assert final['phase'] == 'interrupted' and final['result']['status'] == 'interrupted'
    assert world_tick(s) == 10 and not broken(c)[0].get('repaired') and c.concentration is None
    assert (await begin(db, s, req))['phase'] == 'interrupted'


async def test_start_and_terminal_replay_follow_current_multiplayer_control(db_session, sample_session, sample_character, sample_user):
    from datetime import datetime
    db, s, c = db_session, sample_session, sample_character
    equip(c)
    guest = User(id=str(uuid4()), username='mending-controller', password_hash='unused')
    db.add(guest)
    await db.flush()
    s.is_multiplayer, s.host_user_id = True, sample_user.id
    seats=[SessionMember(session_id=s.id,user_id=sample_user.id,character_id=c.id,role='host',last_seen_at=datetime.utcnow()),
           SessionMember(session_id=s.id,user_id=guest.id,role='player',last_seen_at=datetime.utcnow())]
    db.add_all(seats)
    await db.commit()
    req = start_request(s, c)
    await begin(db, s, req)
    set_character_control(s, c, user_id=guest.id)
    seats[0].character_id, seats[1].character_id = None, c.id
    await db.commit()
    with pytest.raises(HTTPException) as exc: await begin(db, s, req, user=sample_user.id)
    assert exc.value.status_code == 403
    assert (await begin(db, s, req, user=guest.id))['phase'] == 'casting'
    for _ in range(9): await command(db, s, request(s, c, record(s, req)), user_id=guest.id)
    with pytest.raises(HTTPException) as exc: await begin(db, s, req, user=sample_user.id)
    assert exc.value.status_code == 403
    assert (await begin(db, s, req, user=guest.id))['result']['repaired']


async def test_combat_start_pays_one_action_and_action_surge_cannot_accelerate(db_session, fighter_battle):
    from services.combat_turn_state_service import get_turn_state, save_turn_state
    db = db_session
    s, c, combat, _ = fighter_battle
    equip(c)
    c.char_class, c.subclass = 'Fighter', 'Eldritch Knight'
    c.derived = calc_derived(c.char_class, 3, c.ability_scores, c.subclass)
    save_turn_state(combat, c.id, {'action_used': False, 'additional_actions_remaining': 1})
    await db.commit()
    req = start_request(s, c, combat)
    result = await begin(db, s, req)
    assert result['credited_rounds'] == 1 and world_tick(s) == 0
    assert not get_turn_state(combat, c.id)['action_used']
    with pytest.raises(HTTPException, match='本轮已经'):
        await command(db, s, request(s, c, record(s, req), combat))
    assert not broken(c)[0].get('repaired')


async def test_cancelled_start_never_resurrects_and_new_attempt_has_distinct_hold(db_session, sample_session, sample_character):
    db, s, c = db_session, sample_session, sample_character
    equip(c)
    await db.commit()
    req = start_request(s, c)
    await begin(db, s, req)
    hold = record(s, req).concentration_instance_id
    cancel_long_casting(s, c, req.request_id)
    await db.commit()
    assert (await begin(db, s, req))['phase'] == 'interrupted'
    new = start_request(s, c)
    await begin(db, s, new)
    assert record(s, new).concentration_instance_id != hold and world_tick(s) == 2


@pytest.mark.parametrize('bucket', ['gear', 'weapons', 'armor', 'shield'])
@pytest.mark.parametrize('reference', ['Mending', 'legacy'])
async def test_real_item_categories_and_saved_known_alias_with_ai_control(db_session, sample_session, sample_character, bucket, reference):
    db, s, c = db_session, sample_session, sample_character
    equip(c)
    item = deepcopy(c.equipment['gear'].pop())
    if bucket in ('armor', 'shield'): item['equipped'] = False
    if bucket == 'gear': c.equipment['gear'].append(item)
    elif bucket == 'weapons': c.equipment[bucket] = [item]
    else: c.equipment[bucket] = item
    c.cantrips = ['Mending'] if reference == 'Mending' else ['旧档修补']
    if reference == 'legacy':
        c.class_resources = {**(c.class_resources or {}), 'spell_identity_record': {
            'version': 1, 'bindings': {'旧档修补': SPELL_ID}}}
    set_character_control(s, c, user_id=None)
    await db.commit()
    req = start_request(s, c, spell_name=c.cantrips[0])
    await begin(db, s, req)
    for _ in range(9): await command(db, s, request(s, c, record(s, req)))
    await db.refresh(c)
    item = c.equipment[bucket][-1] if bucket in ('gear', 'weapons') else c.equipment[bucket]
    assert item['physical_damage']['breaks'][0]['repaired']
    assert item['charges'] == 0 and item['magic_lost']


async def test_ten_combat_actions_complete_and_missed_turn_interrupts_later_attempt(db_session, fighter_battle):
    from services.combat_turn_state_service import save_turn_state
    from services.long_casting_clock_service import enter_combat_clock, advance_combat_clock
    from services.long_casting_action_service import finish_long_casting_turn
    db = db_session
    s, c, combat, _ = fighter_battle
    equip(c)
    enter_combat_clock(s, combat)
    await db.commit()
    req = start_request(s, c, combat)
    await begin(db, s, req)
    for current in range(2, 11):
        previous = combat.round_number
        combat.round_number = current
        await advance_combat_clock(db, s, combat, previous_round=previous)
        save_turn_state(combat, c.id, {'action_used': False, 'attacks_made': 0})
        result = await command(db, s, request(s, c, record(s, req), combat))
    assert result['phase'] == 'completed' and broken(c)[0]['repaired'] and not broken(c)[1]['repaired']
    assert world_tick(s) == 9 and c.concentration is None
    combat.round_number = 11
    await advance_combat_clock(db, s, combat, previous_round=10)
    save_turn_state(combat, c.id, {'action_used': False, 'attacks_made': 0})
    new = start_request(s, c, combat, target={'item_id': 'key-1', 'break_id': 'dent'})
    await begin(db, s, new)
    combat.round_number = 12
    await advance_combat_clock(db, s, combat, previous_round=11)
    await finish_long_casting_turn(db, s, combat, c.id)
    await db.commit()
    assert record(s, new).phase == 'interrupted' and not broken(c)[1]['repaired']


async def test_two_session_concurrent_final_command_has_single_repair_and_log(db_session, sample_session, sample_character):
    from sqlalchemy.ext.asyncio import async_sessionmaker
    from models import Session, Character
    db, s, c = db_session, sample_session, sample_character
    equip(c)
    await db.commit()
    req = start_request(s, c)
    await begin(db, s, req)
    for _ in range(8): await command(db, s, request(s, c, record(s, req)))
    step = request(s, c, record(s, req))
    maker = async_sessionmaker(db.bind, expire_on_commit=False)
    async def submit():
        async with maker() as other:
            async with gameplay_session_lock(s.id):
                fresh = await other.get(Session, s.id)
                from services.long_casting_action_service import resolve_long_casting_step
                result = await resolve_long_casting_step(other, fresh, step, user_id=s.user_id)
                await other.commit()
                return result
    first, second = await asyncio.gather(submit(), submit())
    assert first == second and first['phase'] == 'completed'
    async with maker() as other:
        fresh = await other.get(Session, s.id)
        actor = await other.get(Character, c.id)
        assert world_tick(fresh) == 10 and broken(actor)[0]['repaired']
        logs = (await other.scalars(select(GameLog).where(GameLog.session_id == s.id))).all()
        assert len([x for x in logs if (x.dice_result or {}).get('type') == 'mending']) == 1


async def test_original_start_detail_expires_without_reviving_or_leaking_private_target(db_session, sample_session, sample_character):
    from services.long_casting_service import _save, TERMINAL_DETAIL_LIMIT
    db, s, c = db_session, sample_session, sample_character
    equip(c)
    await db.commit()
    req = start_request(s, c)
    await begin(db, s, req)
    for _ in range(9): await command(db, s, request(s, c, record(s, req)))
    template = record(s, req)
    # Only retention fixture rows are cloned. The original effect above is real.
    for i in range(TERMINAL_DETAIL_LIMIT):
        row = template.model_copy(deep=True, update={'id': f'retention-fixture-{i}'})
        _save(s, row)
    await db.commit()
    archived = record(s, req)
    assert archived.receipt_evicted and archived.execution is None and archived.target_ids == []
    with pytest.raises(HTTPException, match='详细回执已过期'):
        await begin(db, s, req)
    assert world_tick(s) == 10 and broken(c)[0]['repaired']
