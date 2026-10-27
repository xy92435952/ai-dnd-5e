"""Actual turn commands consume saved return contacts without replaying movement."""
import asyncio
from copy import deepcopy
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest

from services.combat_banishment_service import LEDGER_KEY, begin_banishment
from services.combat_death_save_service import turn_token
from tests.integration.test_turn_start_indomitable_hazards import (
    turn_hazard_battle, turn_request, hazard_battle, add_passenger, choice,  # noqa: F401
)

pytestmark = pytest.mark.integration


async def stage(db, battle, *, current=True, concentration=False, both=False):
    session, hero, ward, combat, headers, url = battle
    ward.class_resources = {**ward.class_resources, 'native_plane': 'astral'}
    if concentration:
        ward.concentration = 'Bless'
    state = deepcopy(session.game_state)
    state['enemies'][0]['concentration'] = 'Banishment'
    session.game_state = state
    targets = [hero.id, ward.id] if both else [ward.id]
    await begin_banishment(db, session=session, combat=combat, caster_id='enemy',
        target_ids=targets, spell_level=5 if both else 4, cast_id='return-hazard')
    state = deepcopy(session.game_state)
    state['enemies'][0]['concentration'] = None  # Lost before the next committed turn hook.
    session.game_state = state
    if both:
        combat.grid_data = {**combat.grid_data, '1_1': deepcopy(combat.grid_data['1_2'])}
        combat.turn_order = [combat.turn_order[-1], combat.turn_order[0], combat.turn_order[1]]
    elif not current:
        combat.turn_order = [combat.turn_order[0], combat.turn_order[-1], combat.turn_order[1]]
    await db.commit()
    return url, headers, turn_request(combat)


async def refresh(db, battle):
    for obj in battle[:4]:
        await db.refresh(obj)


def event(combat, target):
    return combat.grid_data[LEDGER_KEY]['casts']['return-hazard']['targets'][target.id]['return_event']


@pytest.mark.parametrize('current', [False, True])
@pytest.mark.parametrize('kind,damage,cost', [('decline', 5, 0), ('indomitable', 2, 1)])
@pytest.mark.parametrize('endpoint', ['end-turn', 'delay-turn'])
async def test_return_contact_waits_for_its_owner_then_updates_original_turn(
        client, db_session, turn_hazard_battle, combat_server_dice, current, kind, damage, cost, endpoint):
    session, hero, ward, combat, _, _ = turn_hazard_battle
    url, headers, command = await stage(db_session, turn_hazard_battle, current=current)
    combat_server_dice(d20=[1], damage=[5])
    first = await client.post(url+'/'+endpoint, headers=headers, json=command)
    assert first.status_code == 200 and first.json()['pending_save'], first.text
    await refresh(db_session, turn_hazard_battle)
    token = turn_token(combat)
    initial = deepcopy(event(combat, ward))
    assert initial['hazard_wait'] == first.json()['reaction_prompt']['pending_reaction_id']
    assert ward.hp_current == 60 and combat.entity_positions[ward.id] == {'x': 1, 'y': 2}
    assert (combat.turn_order[combat.current_turn_index]['character_id'] == ward.id) is current
    assert (await client.post(url+'/end-turn', headers=headers, json=turn_request(combat))).status_code == 409
    get = await client.get(url, headers=headers)
    assert get.status_code == 200 and initial['id'] not in get.text and 'return_event_id' not in get.text
    answer = choice(ward, combat, first.json()['reaction_prompt'], kind)
    combat_server_dice(d20=[18], damage=[1])
    a, b = await asyncio.gather(*(client.post(url+'/reaction', headers=headers, json=answer) for _ in range(2)))
    assert a.status_code == b.status_code == 200, (a.text, b.text)
    assert a.json() == b.json() and not a.json()['pending_save']
    await refresh(db_session, turn_hazard_battle)
    assert turn_token(combat) == token
    assert ward.hp_current == 60-damage and ward.class_resources['indomitable_remaining'] == 2-cost
    saved = event(combat, ward)
    assert saved['status'] == 'complete' and 'hazard_wait' not in saved
    assert saved['hazard_result']['rolled_damage'] == 5 and saved['hazard_result']['final_damage'] == damage
    assert not combat.turn_states[ward.id].get('reaction_used')
    replay = await client.post(url+'/'+endpoint, headers=headers, json=command)
    assert replay.status_code == 200 and not replay.json()['pending_save'], replay.text
    assert replay.json()['turn_start_hazard']['return_hazards'][0]['hp_after'] == 60-damage
    assert event(combat, ward)['id'] not in replay.text


@pytest.mark.parametrize('change', ['absent_hazard', 'absent_concentration', 'same_name_concentration'])
async def test_return_wait_cancellation_preserves_contact_and_new_concentration(
        client, db_session, turn_hazard_battle, combat_server_dice, monkeypatch, change):
    from services.concentration_identity_service import record_concentration_transition
    from tests.integration.test_banishment_hit_protection_recovery import forbid_roll
    session, _, ward, combat, _, _ = turn_hazard_battle
    concentration = change != 'absent_hazard'
    url, headers, command = await stage(db_session, turn_hazard_battle,
        current=False, concentration=concentration)
    combat_server_dice(d20=[1], damage=[5])
    first = await client.post(url+'/end-turn', headers=headers, json=command)
    assert first.status_code == 200, first.text
    prompt = first.json()['reaction_prompt']
    earlier = None
    if concentration:
        earlier = choice(ward, combat, prompt, 'decline')
        combat_server_dice(d20=[1], damage=[1])
        second = await client.post(url+'/reaction', headers=headers, json=earlier)
        assert second.status_code == 200 and second.json()['pending_save'], second.text
        prompt = second.json()['reaction_prompt']
    await refresh(db_session, turn_hazard_battle)
    if change.startswith('absent'):
        session.game_state = {**session.game_state, 'enemies': [{**session.game_state['enemies'][0],
            'concentration': 'Banishment'}]}
        await begin_banishment(db_session, session=session, combat=combat, caster_id='enemy',
            target_ids=[ward.id], spell_level=4, cast_id='banished-again')
    else:
        record_concentration_transition(ward, 'Bless')
    await db_session.commit()
    resources, token = deepcopy(ward.class_resources), turn_token(combat)
    if change == 'absent_concentration':
        combat_server_dice(d20=[18], damage=[1])
    else:
        monkeypatch.setattr('services.dnd_dice.random.randint', forbid_roll)
    answer = choice(ward, combat, prompt)
    done = await client.post(url+'/reaction', headers=headers, json=answer)
    assert done.status_code == 200 and not done.json()['pending_save'], done.text
    await refresh(db_session, turn_hazard_battle)
    assert turn_token(combat) == token and ward.hp_current == (55 if concentration else 60)
    if change == 'absent_concentration':
        resources['indomitable_remaining'] -= 1
        assert ward.concentration == 'Bless'
    else:
        assert done.json()['cancelled'] and not done.json().get('dice_roll')
    assert ward.class_resources == resources
    assert ward.concentration == ('Bless' if concentration else None)
    assert (ward.id not in combat.entity_positions) == change.startswith('absent')
    assert event(combat, ward)['status'] == 'complete'
    assert (await client.post(url+'/reaction', headers=headers, json=answer)).json() == done.json()
    for path, request in [('/end-turn', command), *([('/reaction', earlier)] if earlier else [])]:
        replay = await client.post(url+path, headers=headers, json=request)
        assert replay.status_code == 200 and not replay.json()['pending_save'], replay.text
        hazard = replay.json()['turn_start_hazard']['return_hazards'][0]
        assert hazard['rolled_damage'] == 5 and hazard['final_damage'] == (5 if concentration else 0)


async def test_paid_return_damage_then_concentration_keeps_two_receipts(client, db_session,
        turn_hazard_battle, combat_server_dice):
    _, _, ward, combat, _, _ = turn_hazard_battle
    url, headers, command = await stage(db_session, turn_hazard_battle, current=False, concentration=True)
    combat_server_dice(d20=[1], damage=[5])
    first = await client.post(url+'/end-turn', headers=headers, json=command)
    assert first.status_code == 200, first.text
    answer = choice(ward, combat, first.json()['reaction_prompt'], 'decline')
    combat_server_dice(d20=[1], damage=[1])
    injury = await client.post(url+'/reaction', headers=headers, json=answer)
    assert injury.status_code == 200 and injury.json()['pending_save'], injury.text
    await refresh(db_session, turn_hazard_battle)
    assert ward.hp_current == 55 and ward.concentration == 'Bless'
    assert event(combat, ward)['hazard_wait'] == injury.json()['reaction_prompt']['pending_reaction_id']
    assert 'hazard_result' not in event(combat, ward)
    combat_server_dice(d20=[18], damage=[1])
    finished = await client.post(url+'/reaction', headers=headers,
        json=choice(ward, combat, injury.json()['reaction_prompt']))
    assert finished.status_code == 200 and not finished.json()['pending_save'], finished.text
    await refresh(db_session, turn_hazard_battle)
    assert ward.hp_current == 55 and ward.concentration == 'Bless'
    assert ward.class_resources['indomitable_remaining'] == 1
    assert event(combat, ward)['hazard_result']['concentration_check']['broke'] is False
    for path, request in [('/end-turn', command), ('/reaction', answer)]:
        replay = await client.post(url+path, headers=headers, json=request)
        assert replay.status_code == 200 and not replay.json()['pending_save'], replay.text
        assert replay.json()['turn_start_hazard']['return_hazards'][0]['hp_after'] == 55


async def test_two_returns_after_actual_ai_turn_preserve_first_damage_and_no_new_decision(
        client, db_session, turn_hazard_battle, combat_server_dice, monkeypatch):
    _, hero, ward, combat, _, _ = turn_hazard_battle
    url, headers, _ = await stage(db_session, turn_hazard_battle, both=True)
    decision = AsyncMock(return_value={'action_type': 'dodge', '_planned': True})
    monkeypatch.setattr('services.ai_combat_agent.get_ai_decision', decision)
    monkeypatch.setattr('services.ai_combat_agent.calc_difficulty', lambda _: 'normal')
    command = {'expected_turn_token': turn_token(combat), 'request_id': str(uuid4())}
    combat_server_dice(d20=[1], damage=[5])
    first = await client.post(url+'/ai-turn', headers=headers, json=command)
    assert first.status_code == 200 and first.json()['pending_save'], first.text
    assert first.json()['reaction_prompt']['reactor_character_id'] == hero.id
    await db_session.refresh(combat)
    assert event(combat, ward)['hazard']['label'] == 'Fire jet'
    combat.grid_data = {**combat.grid_data, '1_2': {'type': 'hazard', 'label': 'Changed terrain',
        'damage_dice': '9d6', 'damage_type': 'cold'}}
    await db_session.commit()
    first_answer = choice(hero, combat, first.json()['reaction_prompt'], 'decline')
    combat_server_dice(d20=[1], damage=[3])
    second = await client.post(url+'/reaction', headers=headers, json=first_answer)
    assert second.status_code == 200 and second.json()['pending_save'], second.text
    assert second.json()['reaction_prompt']['reactor_character_id'] == ward.id
    assert '等待专注豁免' not in second.json()['narration']
    await refresh(db_session, turn_hazard_battle)
    assert hero.hp_current == 55 and ward.hp_current == 60
    combat_server_dice(d20=[18], damage=[1])
    last = await client.post(url+'/reaction', headers=headers,
        json=choice(ward, combat, second.json()['reaction_prompt'], 'decline'))
    assert last.status_code == 200 and not last.json()['pending_save'], last.text
    await refresh(db_session, turn_hazard_battle)
    assert hero.hp_current == 55 and ward.hp_current == 57
    assert [r['rolled_damage'] for r in last.json()['turn_start_hazard']['return_hazards']] == [5, 3]
    assert event(combat, ward)['hazard_result']['label'] == 'Fire jet'
    assert event(combat, ward)['hazard_result']['damage_dice'] == '1d6'
    assert event(combat, hero)['status'] == event(combat, ward)['status'] == 'complete'
    replay = await client.post(url+'/reaction', headers=headers, json=first_answer)
    assert replay.status_code == 200 and not replay.json()['pending_save'], replay.text
    assert (await client.post(url+'/ai-turn', headers=headers, json=command)).status_code == 409
    assert decision.await_count == 1


@pytest.mark.parametrize('after_commit', [False, True])
async def test_return_hazard_commit_fault_preserves_original_contact(client, db_session,
        turn_hazard_battle, combat_server_dice, monkeypatch, after_commit):
    from services import state_revision_service
    _, _, ward, combat, _, _ = turn_hazard_battle
    url, headers, command = await stage(db_session, turn_hazard_battle)
    combat_server_dice(d20=[1], damage=[5])
    first = await client.post(url+'/end-turn', headers=headers, json=command)
    assert first.status_code == 200, first.text
    answer = choice(ward, combat, first.json()['reaction_prompt'])
    original = state_revision_service.commit_revisioned
    async def fail(db, session, **kwargs):
        if db.sync_session.info.get(state_revision_service.COMBAT_BATCH_KEY):
            return await original(db, session, **kwargs)
        if after_commit:
            await original(db, session, **kwargs)
        raise RuntimeError('return contact commit fault')
    monkeypatch.setattr(state_revision_service, 'commit_revisioned', fail)
    combat_server_dice(d20=[18], damage=[1])
    with pytest.raises(RuntimeError, match='return contact commit fault'):
        await client.post(url+'/reaction', headers=headers, json=answer)
    await refresh(db_session, turn_hazard_battle)
    assert ward.hp_current == (58 if after_commit else 60)
    monkeypatch.setattr(state_revision_service, 'commit_revisioned', original)
    combat_server_dice(d20=[18], damage=[1])
    done = await client.post(url+'/reaction', headers=headers, json=answer)
    assert done.status_code == 200 and not done.json()['pending_save'], done.text
    await refresh(db_session, turn_hazard_battle)
    assert ward.hp_current == 58 and ward.class_resources['indomitable_remaining'] == 1
    assert event(combat, ward)['hazard_result']['rolled_damage'] == 5


@pytest.mark.parametrize('next_wait', [False, True])
async def test_return_chain_then_different_current_actor_hazard_refreshes_both_waits(
        client, db_session, turn_hazard_battle, combat_server_dice, next_wait):
    from models import Character, GameLog
    from sqlalchemy import select
    from services.character_control_service import set_character_control
    session, hero, ward, combat, _, _ = turn_hazard_battle
    url, headers, command = await stage(db_session, turn_hazard_battle, current=False)
    # The next actor is a separate human, not the return target.
    other = Character(id=str(uuid4()), session_id=session.id, user_id=hero.user_id,
        is_player=False, name='Next hero', race='Human', char_class='Fighter', level=13,
        ability_scores=deepcopy(hero.ability_scores), derived=deepcopy(hero.derived), hp_current=60,
        class_resources={'indomitable_remaining': 2 if next_wait else 0}, conditions=[])
    db_session.add(other)
    session.game_state = {**session.game_state, 'companion_ids': [ward.id, other.id]}
    set_character_control(session, other, user_id=hero.user_id)
    combat.turn_order = [combat.turn_order[0], {'character_id': other.id, 'name': other.name,
        'is_player': True}, *combat.turn_order[1:]]
    combat.entity_positions = {**combat.entity_positions, other.id: {'x': 4, 'y': 4}}
    combat.grid_data = {**combat.grid_data, '4_4': deepcopy(combat.grid_data['1_2'])}
    await db_session.commit()
    combat_server_dice(d20=[1], damage=[5])
    first = await client.post(url+'/end-turn', headers=headers, json=command)
    assert first.status_code == 200, first.text
    answer = choice(ward, combat, first.json()['reaction_prompt'], 'decline')
    combat_server_dice(d20=[1], damage=[3])
    second = await client.post(url+'/reaction', headers=headers, json=answer)
    assert second.status_code == 200 and second.json()['pending_save'] == next_wait, second.text
    await refresh(db_session, turn_hazard_battle)
    await db_session.refresh(other)
    assert ward.hp_current == 55 and other.hp_current == (60 if next_wait else 57)
    if next_wait:
        assert second.json()['reaction_prompt']['reactor_character_id'] == other.id
        assert '等待专注豁免' not in second.json()['narration']
        combat_server_dice(d20=[18], damage=[1])
        last = await client.post(url+'/reaction', headers=headers,
            json=choice(other, combat, second.json()['reaction_prompt'], 'decline'))
        assert last.status_code == 200 and not last.json()['pending_save'], last.text
    await refresh(db_session, turn_hazard_battle)
    await db_session.refresh(other)
    assert ward.hp_current == 55 and other.hp_current == 57 and hero.hp_current == 60
    logs = (await db_session.scalars(select(GameLog).where(GameLog.session_id == session.id))).all()
    contacts = [(log.dice_result or {}).get('hazard', {}).get('target_id') for log in logs]
    assert contacts.count(ward.id) == contacts.count(other.id) == 1
    for path, request in [('/end-turn', command), ('/reaction', answer)]:
        response = await client.post(url+path, headers=headers, json=request)
        assert response.status_code == 200 and not response.json()['pending_save'], response.text
        assert response.json()['turn_start_hazard']['rolled_damage'] == 3
        assert response.json()['turn_start_hazard']['return_hazards'][0]['rolled_damage'] == 5


async def test_enemy_return_uses_frozen_contact_once_and_keeps_it_alive(client, db_session,
        turn_hazard_battle, combat_server_dice):
    session, hero, _, combat, headers, url = turn_hazard_battle
    hero.concentration = 'Banishment'
    await begin_banishment(db_session, session=session, combat=combat, caster_id=hero.id,
        target_ids=['enemy'], spell_level=4, cast_id='enemy-return')
    hero.concentration = None
    combat.grid_data = {**combat.grid_data, '15_10': deepcopy(combat.grid_data['1_2'])}
    combat.turn_order = [combat.turn_order[0], combat.turn_order[-1], combat.turn_order[1]]
    command = turn_request(combat)
    await db_session.commit()
    combat_server_dice(d20=[1], damage=[5])
    first = await client.post(url+'/end-turn', headers=headers, json=command)
    assert first.status_code == 200 and not first.json().get('pending_save'), first.text
    await refresh(db_session, turn_hazard_battle)
    enemy = session.game_state['enemies'][0]
    assert enemy['hp_current'] == 95 and not enemy.get('dead')
    recorded = combat.grid_data[LEDGER_KEY]['casts']['enemy-return']['targets']['enemy']['return_event']
    assert recorded['hazard_result']['rolled_damage'] == 5 and recorded['status'] == 'complete'
    assert (await client.post(url+'/end-turn', headers=headers, json=command)).json() == first.json()
    await db_session.refresh(session)
    assert session.game_state['enemies'][0]['hp_current'] == 95


async def test_last_enemy_death_waits_for_return_concentration_before_cleanup(
        client, db_session, turn_hazard_battle, combat_server_dice):
    from services.combat_outcome_service import check_and_cleanup_combat_outcome
    from services.combat_service import CombatService
    session, hero, ward, combat, headers, url = turn_hazard_battle
    hero.concentration, ward.concentration = 'Banishment', 'Bless'
    ward.class_resources = {**ward.class_resources, 'native_plane': 'astral'}
    session.game_state = {**session.game_state, 'enemies': [{**session.game_state['enemies'][0], 'hp_current': 1}]}
    await begin_banishment(db_session, session=session, combat=combat, caster_id=hero.id,
        target_ids=['enemy', ward.id], spell_level=5, cast_id='return-hazard')
    hero.concentration = None
    combat.grid_data = {**combat.grid_data, '15_10': deepcopy(combat.grid_data['1_2'])}
    command = turn_request(combat)
    await db_session.commit()
    combat_server_dice(d20=[1], damage=[5])
    first = await client.post(url+'/end-turn', headers=headers, json=command)
    assert first.status_code == 200 and first.json()['pending_save'], first.text
    answer = choice(ward, combat, first.json()['reaction_prompt'], 'decline')
    combat_server_dice(d20=[1], damage=[1])
    second = await client.post(url+'/reaction', headers=headers, json=answer)
    assert second.status_code == 200 and second.json()['pending_save'], second.text
    await refresh(db_session, turn_hazard_battle)
    assert session.game_state['enemies'][0]['hp_current'] == 0 and ward.hp_current == 55
    assert combat.turn_states[ward.id]['pending_indomitable']['continuation']['kind'] == 'concentration'
    over, _ = await check_and_cleanup_combat_outcome(db_session, session=session, session_id=session.id,
        enemies=session.game_state['enemies'], check_combat_over=CombatService().check_combat_over)
    assert not over and session.combat_active and combat not in db_session.deleted
    await db_session.commit()
    combat_server_dice(d20=[18], damage=[1])
    done = await client.post(url+'/reaction', headers=headers,
        json=choice(ward, combat, second.json()['reaction_prompt']))
    assert done.status_code == 200 and done.json()['combat_over'], done.text
    assert not done.json()['pending_save'] and done.json()['combat'] is None
    await db_session.refresh(ward)
    assert ward.hp_current == 55 and ward.concentration == 'Bless'
    for path, body in [('/end-turn', command), ('/reaction', answer)]:
        replay = await client.post(url+path, headers=headers, json=body)
        assert replay.status_code == 200 and replay.json()['combat_over'], replay.text
        assert len(replay.json()['turn_start_hazard']['return_hazards']) == 2


@pytest.mark.parametrize('handoff', [False, True])
async def test_return_wait_uses_current_controller_and_private_http_ws(
        client, db_session, turn_hazard_battle, combat_server_dice, monkeypatch, handoff):
    from datetime import datetime
    from api.auth import create_token
    from models import User, SessionMember
    from services.character_control_service import set_character_control
    from services.ws_manager import ws_manager
    session, hero, ward, combat, _, _ = turn_hazard_battle
    url, headers, command = await stage(db_session, turn_hazard_battle, current=False)
    guest = User(id=str(uuid4()), username='return-hazard-guest', password_hash='unused')
    db_session.add(guest)
    await db_session.flush()
    session.is_multiplayer, session.host_user_id = True, hero.user_id
    ward.user_id, ward.is_player = guest.id, True
    set_character_control(session, ward, user_id=guest.id)
    db_session.add_all([SessionMember(session_id=session.id, user_id=hero.user_id, character_id=hero.id,
        role='host', last_seen_at=datetime.utcnow()), SessionMember(session_id=session.id, user_id=guest.id,
        character_id=ward.id, role='player', last_seen_at=datetime.utcnow())])
    await db_session.commit()
    guest_headers = {'Authorization': f'Bearer {create_token(guest.id, guest.username)}'}
    sent = AsyncMock()
    monkeypatch.setattr(ws_manager, 'send_to_user', sent)
    monkeypatch.setattr(ws_manager, 'online_users', AsyncMock(return_value=[hero.user_id, guest.id]))
    combat_server_dice(d20=[1], damage=[5])
    first = await client.post(url+'/end-turn', headers=headers, json=command)
    assert first.status_code == 200 and first.json().get('reaction_prompt') is None, first.text
    packets = [(call.args[1], call.args[2]) for call in sent.await_args_list]
    assert packets
    assert all('pending_indomitable' not in str(data) for uid, data in packets if uid == hero.user_id)
    assert all('continuation' not in str(data) and 'return_event_id' not in str(data) for _, data in packets)
    prompt = (await client.get(url, headers=guest_headers)).json()['turn_states'][ward.id]['pending_indomitable']
    request = choice(ward, combat, prompt, 'decline')
    assert (await client.post(url+'/reaction', headers=headers, json=request)).status_code == 403
    if handoff:
        await db_session.refresh(session)
        set_character_control(session, ward, user_id=hero.user_id)
        await db_session.commit()
        assert (await client.post(url+'/reaction', headers=guest_headers, json=request)).status_code == 403
    owner = headers if handoff else guest_headers
    done = await client.post(url+'/reaction', headers=owner, json=request)
    assert done.status_code == 200 and not done.json()['pending_save'], done.text
    assert 'class_resources' not in str(done.json()['turn_start_hazard']['return_hazards'])
    assert (await client.post(url+'/reaction', headers=owner, json=request)).json() == done.json()
    assert (await client.post(url+'/reaction', headers=guest_headers if handoff else headers, json=request)).status_code == 403
    replay = await client.post(url+'/end-turn', headers=headers, json=command)
    assert replay.status_code == 200 and not replay.json()['pending_save'], replay.text
    await refresh(db_session, turn_hazard_battle)
    assert ward.hp_current == 55 and ward.class_resources['indomitable_remaining'] == 2


@pytest.mark.parametrize('change', ['position', 'event', 'wait'])
async def test_invalid_return_binding_rolls_back_without_spending(
        client, db_session, turn_hazard_battle, combat_server_dice, change):
    _, _, ward, combat, _, _ = turn_hazard_battle
    url, headers, command = await stage(db_session, turn_hazard_battle)
    combat_server_dice(d20=[1], damage=[5])
    first = await client.post(url+'/end-turn', headers=headers, json=command)
    assert first.status_code == 200, first.text
    await db_session.refresh(combat)
    if change == 'position':
        combat.entity_positions = {**combat.entity_positions, ward.id: {'x': 4, 'y': 4}}
    else:
        grid = deepcopy(combat.grid_data)
        row = grid[LEDGER_KEY]['casts']['return-hazard']['targets'][ward.id]['return_event']
        row['id' if change == 'event' else 'hazard_wait'] = 'other'
        combat.grid_data = grid
    await db_session.commit()
    combat_server_dice(d20=[18], damage=[1])
    denied = await client.post(url+'/reaction', headers=headers,
        json=choice(ward, combat, first.json()['reaction_prompt']))
    assert denied.status_code == 409, denied.text
    await db_session.refresh(ward)
    assert ward.hp_current == 60 and ward.class_resources['indomitable_remaining'] == 2
