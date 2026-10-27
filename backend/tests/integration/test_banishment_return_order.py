"""Arrival consequences settle before forced start effects, exactly once."""
import asyncio
from copy import deepcopy
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from sqlalchemy import select

from models import GameLog
from services.combat_banishment_service import begin_banishment, LEDGER_KEY
from services.combat_death_save_service import turn_token
from services.combat_ready_action_service import build_ready_spell_payload
from services.combat_turn_start_effect_service import LEDGER_KEY as EFFECTS
from tests.integration.test_banishment_return_hazards import (
    turn_hazard_battle, hazard_battle, add_passenger, stage, refresh, choice, turn_request,  # noqa: F401
)

pytestmark = pytest.mark.integration


def confusion(roll=1, **options):
    return {'confused': {'remaining': 5, 'next_roll': roll, 'direction_index': 2, **options}}


async def logs(db, session):
    return list((await db.scalars(select(GameLog).where(GameLog.session_id == session.id))).all())


async def setup_move(db, battle, monkeypatch, *, ai=False, next_hazard=False, lethal=False):
    session, hero, ward, combat, _, _ = battle
    url, headers, command = await stage(db, battle)
    ward.conditions, ward.condition_durations = ['confused'], confusion()
    if lethal:
        ward.hp_current = 3
    if next_hazard:
        combat.grid_data = {**combat.grid_data, '7_2': deepcopy(combat.grid_data['1_2'])}
    decision = None
    if ai:
        combat.turn_order = [combat.turn_order[2], combat.turn_order[1], combat.turn_order[0]]
        decision = AsyncMock(return_value={'action_type': 'dodge', '_planned': True})
        monkeypatch.setattr('services.ai_combat_agent.get_ai_decision', decision)
        monkeypatch.setattr('services.ai_combat_agent.calc_difficulty', lambda _: 'normal')
        command = {'expected_turn_token': turn_token(combat), 'request_id': str(uuid4())}
    await db.commit()
    return url, headers, command, '/ai-turn' if ai else '/end-turn', decision


@pytest.mark.parametrize('ai', [False, True])
@pytest.mark.parametrize('next_hazard,lethal', [(False, False), (True, False), (False, True)])
async def test_return_contact_precedes_confusion_and_later_contact(
        client, db_session, turn_hazard_battle, combat_server_dice, monkeypatch, ai, next_hazard, lethal):
    session, _, ward, combat, _, _ = turn_hazard_battle
    url, headers, command, endpoint, decision = await setup_move(db_session, turn_hazard_battle,
        monkeypatch, ai=ai, next_hazard=next_hazard, lethal=lethal)
    combat_server_dice(d20=[1], damage=[5])
    first = await client.post(url+endpoint, headers=headers, json=command)
    assert first.status_code == 200 and first.json()['pending_save'], first.text
    await refresh(db_session, turn_hazard_battle)
    assert combat.entity_positions[ward.id] == {'x': 1, 'y': 2}
    assert not combat.turn_states[ward.id].get('confusion_turn')
    assert not combat.turn_states[ward.id]['action_used']
    assert not any((log.dice_result or {}).get('confusion') for log in await logs(db_session, session))
    assert EFFECTS not in (await client.get(url, headers=headers)).text
    token = turn_token(combat)
    request = choice(ward, combat, first.json()['reaction_prompt'], 'decline')
    combat_server_dice(d20=[1], damage=[3])
    second = await client.post(url+'/reaction', headers=headers, json=request)
    assert second.status_code == 200 and second.json()['pending_save'] == next_hazard, second.text
    await refresh(db_session, turn_hazard_battle)
    assert ward.hp_current == (0 if lethal else 55)
    assert combat.entity_positions[ward.id] == {'x': 1 if lethal else 7, 'y': 2}
    assert bool(second.json()['confusion_turn']) is (not lethal)
    if next_hazard:
        last_request = choice(ward, combat, second.json()['reaction_prompt'], 'decline')
        a, b = await asyncio.gather(*(client.post(url+'/reaction', headers=headers, json=last_request) for _ in range(2)))
        assert a.status_code == b.status_code == 200 and a.json() == b.json(), (a.text, b.text)
        assert not a.json()['pending_save'] and a.json()['turn_start_hazard']['rolled_damage'] == 3
    await refresh(db_session, turn_hazard_battle)
    assert ward.hp_current == (0 if lethal else 52 if next_hazard else 55)
    assert turn_token(combat) == token
    replay = await client.post(url+'/reaction', headers=headers, json=request)
    assert replay.status_code == 200 and not replay.json()['pending_save'], replay.text
    assert bool(replay.json()['confusion_turn']) is (not lethal)
    logged = await logs(db_session, session)
    assert sum(bool((log.dice_result or {}).get('confusion')) for log in logged) == (0 if lethal else 1)
    assert sum(bool((log.dice_result or {}).get('hazard')) for log in logged) == (2 if next_hazard else 1)
    if decision:
        assert decision.await_count == 1
    else:
        root = await client.post(url+endpoint, headers=headers, json=command)
        assert root.status_code == 200 and root.json()['confusion_turn'] == replay.json()['confusion_turn']


async def test_offturn_arrival_blocks_current_enemy_confusion_attack(
        client, db_session, turn_hazard_battle, combat_server_dice):
    session, hero, ward, combat, _, _ = turn_hazard_battle
    url, headers, command = await stage(db_session, turn_hazard_battle, current=False)
    enemy = {**session.game_state['enemies'][0], 'conditions': ['confused'],
        'condition_durations': confusion(8, attack_d20=18, target_id=hero.id)}
    session.game_state = {**session.game_state, 'enemies': [enemy]}
    combat.entity_positions = {**combat.entity_positions, 'enemy': {'x': 2, 'y': 1}}
    await db_session.commit()
    combat_server_dice(d20=[1], damage=[5])
    first = await client.post(url+'/end-turn', headers=headers, json=command)
    assert first.status_code == 200 and first.json()['pending_save'], first.text
    await refresh(db_session, turn_hazard_battle)
    assert hero.hp_current == 60 and not combat.turn_states['enemy'].get('confusion_turn')
    combat_server_dice(d20=[18], damage=[3])
    request = choice(ward, combat, first.json()['reaction_prompt'], 'decline')
    last = await client.post(url+'/reaction', headers=headers, json=request)
    assert last.status_code == 200 and not last.json()['pending_save'], last.text
    await refresh(db_session, turn_hazard_battle)
    assert hero.hp_current < 60 and ward.hp_current == 55
    assert last.json()['confusion_turn']['attack']['actor_id'] == 'enemy'
    hp = hero.hp_current
    assert (await client.post(url+'/reaction', headers=headers, json=request)).json() == last.json()
    await db_session.refresh(hero)
    assert hero.hp_current == hp
    assert sum(bool((log.dice_result or {}).get('confusion_attack')) for log in await logs(db_session, session)) == 1


async def test_expired_ready_spell_is_cleared_before_return_damage(
        client, db_session, turn_hazard_battle, combat_server_dice, monkeypatch):
    from tests.integration.test_banishment_hit_protection_recovery import forbid_roll
    session, hero, ward, combat, _, _ = turn_hazard_battle
    url, headers, command = await stage(db_session, turn_hazard_battle)
    ready = build_ready_spell_payload(actor_id=ward.id, actor_name=ward.name, target_id=hero.id,
        target_name=hero.name, spell_name='Fire Bolt')
    ward.concentration = ready['concentration_spell_name']
    combat.turn_states = {**combat.turn_states, ward.id: {'ready_action': ready}}
    await db_session.commit()
    combat_server_dice(d20=[1], damage=[5])
    first = await client.post(url+'/end-turn', headers=headers, json=command)
    assert first.status_code == 200 and first.json()['pending_save'], first.text
    assert first.json()['expired_ready_action']['concentration_ended']
    await db_session.refresh(ward)
    assert ward.concentration is None
    monkeypatch.setattr('services.dnd_dice.random.randint', forbid_roll)
    done = await client.post(url+'/reaction', headers=headers,
        json=choice(ward, combat, first.json()['reaction_prompt'], 'decline'))
    assert done.status_code == 200 and not done.json()['pending_save'], done.text
    assert not done.json().get('concentration_check')
    await refresh(db_session, turn_hazard_battle)
    assert ward.hp_current == 55 and ward.class_resources['indomitable_remaining'] == 2
    assert combat.turn_states[ward.id]['ready_action_expired']['concentration_ended']


async def test_expired_enemy_ready_spell_does_not_check_concentration_on_return(
        client, db_session, turn_hazard_battle, combat_server_dice):
    session, hero, _, combat, headers, url = turn_hazard_battle
    hero.concentration = 'Banishment'
    await begin_banishment(db_session, session=session, combat=combat, caster_id=hero.id,
        target_ids=['enemy'], spell_level=4, cast_id='enemy-ready-return')
    hero.concentration = None
    ready = build_ready_spell_payload(actor_id='enemy', actor_name='Watcher', target_id=hero.id,
        target_name=hero.name, spell_name='Fire Bolt')
    session.game_state = {**session.game_state, 'enemies': [{**session.game_state['enemies'][0],
        'concentration': ready['concentration_spell_name']}]}
    combat.turn_states = {**combat.turn_states, 'enemy': {'ready_action': ready}}
    combat.grid_data = {**combat.grid_data, '15_10': deepcopy(combat.grid_data['1_2'])}
    combat.turn_order = [combat.turn_order[0], combat.turn_order[2], combat.turn_order[1]]
    command = turn_request(combat)
    await db_session.commit()
    combat_server_dice(d20=[1], damage=[5])
    done = await client.post(url+'/end-turn', headers=headers, json=command)
    assert done.status_code == 200, done.text
    assert done.json()['expired_ready_action']['concentration_ended']
    hazard = done.json()['turn_start_hazard']['return_hazards'][0]
    assert hazard['final_damage'] == 5 and not hazard.get('concentration_check')
    await db_session.refresh(session)
    assert session.game_state['enemies'][0]['concentration'] is None


async def test_ordinary_hazard_concentration_loss_drains_new_returns_without_repeating_damage(
        client, db_session, turn_hazard_battle, combat_server_dice):
    session, _, ward, combat, _, _ = turn_hazard_battle
    url, headers, command = await stage(db_session, turn_hazard_battle, current=False)
    session.game_state = {**session.game_state, 'enemies': [{**session.game_state['enemies'][0], 'concentration': 'Banishment'}]}
    combat.grid_data = {**combat.grid_data, '15_10': deepcopy(combat.grid_data['1_2'])}
    await db_session.commit()
    combat_server_dice(d20=[1], damage=[5])
    first = await client.post(url+'/end-turn', headers=headers, json=command)
    assert first.status_code == 200 and first.json()['pending_save'], first.text
    await refresh(db_session, turn_hazard_battle)
    assert session.game_state['enemies'][0]['hp_current'] == 95 and ward.hp_current == 60
    assert combat.grid_data[EFFECTS]['ordinary_hazard_complete']
    assert combat.grid_data[LEDGER_KEY]['casts']['return-hazard']['targets'][ward.id]['return_event']['timing'] == 'command'
    request = choice(ward, combat, first.json()['reaction_prompt'], 'decline')
    done = await client.post(url+'/reaction', headers=headers, json=request)
    assert done.status_code == 200 and not done.json()['pending_save'], done.text
    await refresh(db_session, turn_hazard_battle)
    assert session.game_state['enemies'][0]['hp_current'] == 95 and ward.hp_current == 55
    assert done.json()['turn_start_hazard']['target_id'] == 'enemy'
    assert (await client.post(url+'/end-turn', headers=headers, json=command)).json()['turn_start_hazard'] == done.json()['turn_start_hazard']
    assert sum(bool((log.dice_result or {}).get('hazard')) for log in await logs(db_session, session)) == 2


async def test_confusion_attack_return_wait_does_not_repeat_the_paid_attack(
        client, db_session, turn_hazard_battle, combat_server_dice):
    session, hero, ward, combat, headers, url = turn_hazard_battle
    hero.concentration = 'Banishment'
    hero.class_resources = {**hero.class_resources, 'indomitable_remaining': 0}
    ward.class_resources = {**ward.class_resources, 'native_plane': 'astral'}
    await begin_banishment(db_session, session=session, combat=combat, caster_id=hero.id,
        target_ids=[ward.id], spell_level=4, cast_id='confusion-return')
    enemy = {**session.game_state['enemies'][0], 'conditions': ['confused'],
        'condition_durations': confusion(8, attack_d20=18, target_id=hero.id)}
    session.game_state = {**session.game_state, 'enemies': [enemy]}
    combat.entity_positions = {**combat.entity_positions, 'enemy': {'x': 2, 'y': 1}}
    combat.turn_order = [combat.turn_order[0], combat.turn_order[2], combat.turn_order[1]]
    command = turn_request(combat)
    await db_session.commit()
    # This fixture's unarmed attack is static damage; the RNG value is the contact.
    combat_server_dice(d20=[1], damage=[5])
    first = await client.post(url+'/end-turn', headers=headers, json=command)
    assert first.status_code == 200 and first.json()['pending_save'], first.text
    await refresh(db_session, turn_hazard_battle)
    assert hero.hp_current < 60 and hero.concentration is None and ward.hp_current == 60
    assert combat.grid_data[EFFECTS]['confusion_complete']
    hp, attack = hero.hp_current, deepcopy(first.json()['confusion_turn']['attack'])
    combat_server_dice(d20=[18], damage=[1])
    answer = choice(ward, combat, first.json()['reaction_prompt'], 'decline')
    done = await client.post(url+'/reaction', headers=headers, json=answer)
    assert done.status_code == 200 and not done.json()['pending_save'], done.text
    await refresh(db_session, turn_hazard_battle)
    assert hero.hp_current == hp and ward.hp_current == 55
    assert done.json()['confusion_turn']['attack'] == attack
    assert (await client.post(url+'/end-turn', headers=headers, json=command)).json()['confusion_turn']['attack'] == attack
    assert sum(bool((log.dice_result or {}).get('confusion_attack')) for log in await logs(db_session, session)) == 1


@pytest.mark.parametrize('after_commit', [False, True])
async def test_return_confusion_sequence_recovers_commit_faults_without_replaying_effects(
        client, db_session, turn_hazard_battle, combat_server_dice, monkeypatch, after_commit):
    from services import state_revision_service
    session, _, ward, combat, _, _ = turn_hazard_battle
    url, headers, command, endpoint, _ = await setup_move(db_session, turn_hazard_battle, monkeypatch)
    combat_server_dice(d20=[1], damage=[5])
    first = await client.post(url+endpoint, headers=headers, json=command)
    assert first.status_code == 200, first.text
    answer = choice(ward, combat, first.json()['reaction_prompt'], 'decline')
    original = state_revision_service.commit_revisioned
    async def fault(db, session, **kwargs):
        if db.sync_session.info.get(state_revision_service.COMBAT_BATCH_KEY):
            return await original(db, session, **kwargs)
        if after_commit:
            await original(db, session, **kwargs)
        raise RuntimeError('turn start sequence commit fault')
    monkeypatch.setattr(state_revision_service, 'commit_revisioned', fault)
    with pytest.raises(RuntimeError, match='turn start sequence commit fault'):
        await client.post(url+'/reaction', headers=headers, json=answer)
    await refresh(db_session, turn_hazard_battle)
    assert ward.hp_current == (55 if after_commit else 60)
    assert combat.entity_positions[ward.id]['x'] == (7 if after_commit else 1)
    monkeypatch.setattr(state_revision_service, 'commit_revisioned', original)
    done = await client.post(url+'/reaction', headers=headers, json=answer)
    assert done.status_code == 200 and not done.json()['pending_save'], done.text
    await refresh(db_session, turn_hazard_battle)
    assert ward.hp_current == 55 and combat.entity_positions[ward.id] == {'x': 7, 'y': 2}
    assert sum(bool((log.dice_result or {}).get('confusion')) for log in await logs(db_session, session)) == 1
    assert (await client.post(url+'/end-turn', headers=headers, json=command)).json()['confusion_turn'] == done.json()['confusion_turn']


async def test_confusion_sequence_survives_controller_handoff_with_private_http_and_ws(
        client, db_session, turn_hazard_battle, combat_server_dice, monkeypatch):
    from datetime import datetime
    from api.auth import create_token
    from models import User, SessionMember
    from services.character_control_service import set_character_control
    from services.ws_manager import ws_manager
    session, hero, ward, combat, _, _ = turn_hazard_battle
    url, headers, command, endpoint, _ = await setup_move(db_session, turn_hazard_battle,
        monkeypatch, next_hazard=True)
    guest = User(id=str(uuid4()), username='return-order-guest', password_hash='unused')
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
    first = await client.post(url+endpoint, headers=headers, json=command)
    assert first.status_code == 200 and not first.json().get('reaction_prompt'), first.text
    snapshot = await client.get(url, headers=guest_headers)
    assert EFFECTS not in snapshot.text
    prompt = snapshot.json()['turn_states'][ward.id]['pending_indomitable']
    first_choice = choice(ward, combat, prompt, 'decline')
    assert (await client.post(url+'/reaction', headers=headers, json=first_choice)).status_code == 403
    combat_server_dice(d20=[1], damage=[3])
    second = await client.post(url+'/reaction', headers=guest_headers, json=first_choice)
    assert second.status_code == 200 and second.json()['pending_save'], second.text
    await refresh(db_session, turn_hazard_battle)
    assert ward.hp_current == 55 and combat.entity_positions[ward.id] == {'x': 7, 'y': 2}
    set_character_control(session, ward, user_id=hero.user_id)
    await db_session.commit()
    last_choice = choice(ward, combat, second.json()['reaction_prompt'], 'decline')
    assert (await client.post(url+'/reaction', headers=guest_headers, json=last_choice)).status_code == 403
    done = await client.post(url+'/reaction', headers=headers, json=last_choice)
    assert done.status_code == 200 and not done.json()['pending_save'], done.text
    await refresh(db_session, turn_hazard_battle)
    assert ward.hp_current == 52 and combat.entity_positions[ward.id] == {'x': 7, 'y': 2}
    assert (await client.post(url+'/reaction', headers=guest_headers, json=first_choice)).status_code == 403
    replay = await client.post(url+endpoint, headers=headers, json=command)
    assert replay.status_code == 200 and not replay.json()['pending_save'], replay.text
    assert replay.json()['confusion_turn'] == done.json()['confusion_turn']
    packets = [call.args[2] for call in sent.await_args_list]
    assert packets and all(EFFECTS not in str(packet) and 'return_event_id' not in str(packet) for packet in packets)
    assert sum(bool((log.dice_result or {}).get('confusion')) for log in await logs(db_session, session)) == 1
