"""A real second Sweeping hit must finish its arrivals under the paid parent."""
import asyncio
from copy import deepcopy
from uuid import uuid4

import pytest

from models import Character
from services.character_control_service import set_character_control
from services.combat_banishment_service import begin_banishment, LEDGER_KEY
from services.combat_ready_action_service import build_ready_attack_payload
from tests.integration.test_authoritative_combat_attacks import battle  # noqa: F401
from tests.integration.test_battle_master_sweeping import sweeping_battle  # noqa: F401
from tests.integration.test_reaction_sweeping import add_secondary, ready_case, sweep_choice, incoming_battle  # noqa: F401
from tests.integration.test_indomitable_hazards import choice
from tests.integration.test_authoritative_combat_spells import spell_battle  # noqa: F401
from tests.integration.test_spell_hit_shield import shield_battle  # noqa: F401
from tests.integration.test_opportunity_precision import prepare as prepare_opportunity

pytestmark = pytest.mark.integration


async def arm_return(db, session, combat, hero, caster, *, mode='hazard', defense=False):
    passenger = Character(id=str(uuid4()), session_id=session.id, user_id=hero.user_id,
        name='Sweep traveler', race='Human', char_class='Fighter', level=13, hp_current=60,
        ability_scores=dict(str=10, dex=10, con=10, int=10, wis=10, cha=10),
        derived={'hp_max': 60, 'ac': 10, 'speed': 30}, conditions=[], condition_durations={},
        class_resources={'indomitable_remaining': 2}, equipment={})
    db.add(passenger)
    await db.flush()
    caster_id = caster if isinstance(caster, str) else caster.id
    if isinstance(caster, str):
        game = deepcopy(session.game_state)
        next(row for row in game['enemies'] if str(row['id']) == caster)['concentration'] = 'Banishment'
        session.game_state = game
    else:
        caster.concentration = 'Banishment'
        if defense:
            caster.class_resources = {**caster.class_resources, 'indomitable_remaining': 1}
    session.game_state = {**session.game_state, 'companion_ids': [*session.game_state.get('companion_ids', []), passenger.id]}
    set_character_control(session, passenger, user_id=hero.user_id)
    combat.entity_positions = {**combat.entity_positions, passenger.id: {'x': 10, 'y': 5}}
    combat.turn_order = [*combat.turn_order, {'character_id': passenger.id, 'name': passenger.name}]
    if mode in {'hazard', 'chain'}:
        combat.grid_data = {**(combat.grid_data or {}), '10_5': {'type': 'hazard', 'damage_dice': '1d6',
            'damage_type': 'fire', 'save_dc': 20, 'save_ability': 'dex', 'half_on_save': True}}
    watcher = None
    if mode in {'ready', 'chain'}:
        watcher = await add_secondary(db, session, combat, hero, {'x': 9, 'y': 5})
        watcher.equipment = {'weapons': [{'name': 'Longsword', 'equipped': True}]}
        combat.turn_states = {**combat.turn_states, watcher.id: {'reaction_used': False,
            'ready_action': build_ready_attack_payload(actor_id=watcher.id, actor_name=watcher.name,
                target_id=passenger.id, target_name=passenger.name)}}
    await begin_banishment(db, session=session, combat=combat, caster_id=caster_id,
        target_ids=[passenger.id], spell_level=4, cast_id='sweep-return')
    await db.commit()
    return passenger, watcher


async def drain(client, url, headers, combat, current, *, release=False):
    answers = []
    for _ in range(8):
        prompt = current.get('reaction_prompt')
        if not prompt:
            break
        action = 'ready_attack' if release and any(option.get('type') == 'ready_attack'
            for option in prompt.get('options', [])) else 'decline'
        answer = {'character_id': prompt['reactor_character_id'], 'combat_id': combat.id,
            'pending_reaction_id': prompt['pending_reaction_id'], 'reaction_type': action}
        if prompt.get('target_id'):
            answer['target_id'] = prompt['target_id']
        answers.append(answer)
        a, b = await asyncio.gather(*(client.post(url+'/reaction', headers=headers, json=answer) for _ in range(2)))
        assert a.status_code == b.status_code == 200 and a.json() == b.json(), (a.text, b.text)
        current = a.json()
    assert not current.get('reaction_prompt'), current
    return current, answers


async def assert_arrival(db, combat, passenger, mode, *, ready_damage=0):
    await db.refresh(combat)
    await db.refresh(passenger)
    entry = combat.grid_data[LEDGER_KEY]['casts']['sweep-return']['targets'][passenger.id]
    assert entry['status'] == 'returned' and entry['return_event']['status'] == 'complete'
    assert combat.entity_positions[passenger.id] == {'x': 10, 'y': 5}
    assert passenger.hp_current == (57 if mode in {'hazard', 'chain'} else 60) - ready_damage
    assert passenger.class_resources['indomitable_remaining'] == 2


async def arm_arrival_defense(db, passenger):
    passenger.known_spells, passenger.spell_slots = ['Shield'], {'1st': 2}
    await db.commit()


async def fault_hazard(client, db, url, headers, combat, passenger, prompt, monkeypatch, dice, after):
    from services import state_revision_service
    answer = choice(passenger, combat, prompt, 'decline')
    original = state_revision_service.commit_revisioned
    async def fail(db, session, **options):
        if db.sync_session.info.get(state_revision_service.COMBAT_BATCH_KEY):
            return await original(db, session, **options)
        if after:
            await original(db, session, **options)
        raise RuntimeError('sweep arrival commit fault')
    monkeypatch.setattr(state_revision_service, 'commit_revisioned', fail)
    with pytest.raises(RuntimeError, match='sweep arrival commit fault'):
        await client.post(url+'/reaction', headers=headers, json=answer)
    monkeypatch.setattr(state_revision_service, 'commit_revisioned', original)
    await db.refresh(passenger)
    assert passenger.hp_current == (57 if after else 60)
    # The hazard dice were committed by the root, even before this choice commits.
    dice(d20=[20], damage=[1])
    result = await client.post(url+'/reaction', headers=headers, json=answer)
    assert result.status_code == 200 and not result.json().get('reaction_prompt'), result.text
    await db.refresh(passenger)
    assert passenger.hp_current == 57 and passenger.class_resources['indomitable_remaining'] == 2
    replay = await client.post(url+'/reaction', headers=headers, json=answer)
    assert replay.status_code == 200 and replay.json() == result.json(), replay.text
    return result.json()


async def transfer_hazard(client, db, session, hero, passenger, combat, url, headers, prompt, monkeypatch):
    from datetime import datetime
    from unittest.mock import AsyncMock
    from api.auth import create_token
    from models import User, SessionMember
    from services.ws_manager import ws_manager
    for obj in (session, hero, passenger): await db.refresh(obj)
    guest = User(id=str(uuid4()), username='sweep-return-guest', password_hash='unused')
    db.add(guest)
    await db.flush()
    session.is_multiplayer, session.host_user_id = True, hero.user_id
    passenger.user_id, passenger.is_player = guest.id, True
    set_character_control(session, passenger, user_id=guest.id)
    db.add_all([SessionMember(session_id=session.id, user_id=hero.user_id, character_id=hero.id,
        role='host', last_seen_at=datetime.utcnow()), SessionMember(session_id=session.id, user_id=guest.id,
        character_id=passenger.id, role='player', last_seen_at=datetime.utcnow())])
    await db.commit()
    other = {'Authorization': f'Bearer {create_token(guest.id, guest.username)}'}
    mine, host = await client.get(url, headers=other), await client.get(url, headers=headers)
    assert mine.json()['turn_states'][passenger.id]['pending_indomitable']['pending_reaction_id'] == prompt['pending_reaction_id']
    assert not host.json()['turn_states'][passenger.id].get('pending_indomitable')
    answer = choice(passenger, combat, prompt, 'decline')
    assert (await client.post(url+'/reaction', headers=headers, json=answer)).status_code == 403
    sent = AsyncMock()
    monkeypatch.setattr(ws_manager, 'send_to_user', sent)
    monkeypatch.setattr(ws_manager, 'online_users', AsyncMock(return_value=[hero.user_id, guest.id]))
    result = await client.post(url+'/reaction', headers=other, json=answer)
    assert result.status_code == 200 and not result.json().get('reaction_prompt'), result.text
    packets = [call.args[2] for call in sent.await_args_list]
    assert {call.args[1] for call in sent.await_args_list} == {hero.user_id, guest.id}
    for value in [mine.json(), host.json(), result.json(), *packets]:
        assert 'return_event_id' not in str(value) and '_banishment_return_command' not in str(value)
        assert 'pending_movement_continuation' not in str(value)
    assert all(packet['combat_revision'] == result.json()['combat_revision'] for packet in packets)
    return result.json()


async def active_setup(client, db, fixture, dice, *, character=False, defense=False, mode='hazard'):
    session, combat, actor, headers, attack, _ = fixture
    target = await add_secondary(db, session, combat, actor, {'x': 6, 'y': 6},
        defense='shield' if defense else None) if character else 'second'
    if character:
        target.derived = {**target.derived, 'ac': 10}
    passenger, watcher = await arm_return(db, session, combat, actor, target, mode=mode, defense=defense)
    url = f'/game/combat/{session.id}'
    dice(d20=[15], damage=[3])
    hit = await client.post(url+'/attack-roll', headers=headers, json=attack)
    assert hit.status_code == 200 and hit.json()['pending_maneuver'], hit.text
    select = sweep_choice(actor, combat, hit.json()['reaction_prompt'], target.id if character else target)
    chosen = await client.post(url+'/reaction', headers=headers, json=select)
    assert chosen.status_code == 200, chosen.text
    return url, {'pending_attack_id': hit.json()['pending_attack_id']}, select, target, passenger, watcher


@pytest.mark.parametrize('character,defense', [(False, False), (True, False), (True, True)])
@pytest.mark.parametrize('mode', ['hazard', 'ready', 'chain'])
async def test_active_sweep_second_target_returns_under_original_damage(client, db_session, sweeping_battle,
        combat_server_dice, character, defense, mode):
    session, combat, actor, headers, _, _ = sweeping_battle
    url, body, select, target, passenger, watcher = await active_setup(client, db_session,
        sweeping_battle, combat_server_dice, character=character, defense=defense, mode=mode)
    combat_server_dice(d20=[1], damage=[3])
    first = await client.post(url+'/damage-roll', headers=headers, json=body)
    assert first.status_code == 200 and first.json()['reaction_prompt'], first.text
    done, answers = await drain(client, url, headers, combat, first.json())
    assert len(answers) == (2 if mode == 'chain' else 1) + (2 if defense else 0)
    await assert_arrival(db_session, combat, passenger, mode)
    await db_session.refresh(actor)
    assert actor.class_resources['superiority_dice_remaining'] == 2
    for path, request in [('/damage-roll', body), *[('/reaction', answer) for answer in answers]]:
        replay = await client.post(url+path, headers=headers, json=request)
        assert replay.status_code == 200 and not replay.json().get('reaction_prompt'), replay.text
        assert not replay.json().get('pending_movement') and not replay.json().get('pending_after_damage')
    root = (await client.post(url+'/damage-roll', headers=headers, json=body)).json()
    assert root['sweeping_attack']['total_damage'] == 3


@pytest.mark.parametrize('character,defense', [(False, False), (True, False), (True, True)])
@pytest.mark.parametrize('mode', ['hazard', 'ready', 'chain'])
async def test_ready_sweep_second_target_returns_before_route_continues(client, db_session,
        incoming_battle, combat_server_dice, character, defense, mode):
    session, hero, actor, target, target_id, combat, headers, url, move, release, first = await ready_case(
        client, db_session, incoming_battle, combat_server_dice, enemy=not character,
        defense='shield' if defense else None)
    for obj in (session, hero, actor, combat): await db_session.refresh(obj)
    if character: await db_session.refresh(target)
    passenger, watcher = await arm_return(db_session, session, combat, hero,
        target if character else target_id, mode=mode, defense=defense)
    sweep = sweep_choice(actor, combat, first['reaction_prompt'], target_id)
    combat_server_dice(d20=[1], damage=[3])
    current = await client.post(url+'/reaction', headers=headers, json=sweep)
    assert current.status_code == 200 and current.json()['reaction_prompt'], current.text
    done, answers = await drain(client, url, headers, combat, current.json())
    assert len(answers) == (2 if mode == 'chain' else 1) + (2 if defense else 0)
    await assert_arrival(db_session, combat, passenger, mode)
    await db_session.refresh(actor)
    assert actor.class_resources['superiority_dice_remaining'] == 2
    for path, request in [('/move', move), ('/reaction', release), ('/reaction', sweep),
            *[('/reaction', answer) for answer in answers]]:
        replay = await client.post(url+path, headers=headers, json=request)
        assert replay.status_code == 200 and not replay.json().get('reaction_prompt'), replay.text
        assert not replay.json().get('pending_movement'), replay.text


@pytest.mark.parametrize('character', [False, True])
async def test_opportunity_sweep_returns_then_resumes_original_ai_route(client, db_session,
        shield_battle, combat_turn_intent, combat_server_dice, monkeypatch, character):
    session, actor, combat, headers, url, body, decision = await prepare_opportunity(client, db_session,
        shield_battle, combat_turn_intent, monkeypatch)
    actor.class_resources = {**actor.class_resources, 'maneuvers_known': ['sweeping']}
    if character:
        secondary = await add_secondary(db_session, session, combat, actor, {'x': 7, 'y': 6}, defense='shield')
        identity = secondary.id
    else:
        enemies = deepcopy(session.game_state['enemies'])
        secondary = enemies[1]
        secondary['derived']['ac'] = 20
        identity = str(secondary['id'])
        session.game_state = {**session.game_state, 'enemies': enemies}
        combat.entity_positions = {**combat.entity_positions, identity: {'x': 7, 'y': 6}}
        combat.turn_order = [*combat.turn_order, {'character_id': identity, 'name': secondary['name'], 'is_enemy': True}]
    passenger, watcher = await arm_return(db_session, session, combat, shield_battle[1],
        secondary if character else identity, mode='chain', defense=character)
    # The arrival guard must not create a separate opportunity on the initial route.
    combat.entity_positions = {**combat.entity_positions, watcher.id: {'x': 11, 'y': 5}}
    await db_session.commit()
    first = await client.post(url+'/ai-turn', headers=headers, json=body)
    assert first.status_code == 200, first.text
    assert first.json()['reaction_prompt']['reactor_character_id'] == actor.id
    release = choice(actor, combat, first.json()['reaction_prompt'], 'opportunity_attack')
    release['target_id'] = first.json()['reaction_prompt']['target_id']
    combat_server_dice(d20=[17], damage=[3])
    hit = await client.post(url+'/reaction', headers=headers, json=release)
    assert hit.status_code == 200, hit.text
    sweep = sweep_choice(actor, combat, hit.json()['reaction_prompt'], identity)
    combat_server_dice(d20=[1], damage=[3])
    current = await client.post(url+'/reaction', headers=headers, json=sweep)
    assert current.status_code == 200 and current.json()['reaction_prompt'], current.text
    done, answers = await drain(client, url, headers, combat, current.json())
    await assert_arrival(db_session, combat, passenger, 'chain')
    for answer in [release, sweep, *answers]:
        replay = await client.post(url+'/reaction', headers=headers, json=answer)
        assert replay.status_code == 200 and not replay.json().get('reaction_prompt'), replay.text
        assert not replay.json().get('pending_movement'), replay.text
    continued = await client.post(url+'/ai-turn', headers=headers, json=body)
    assert continued.status_code == 200 and decision.await_count == 1, continued.text
    await db_session.refresh(actor)
    assert actor.class_resources['superiority_dice_remaining'] == 2


async def test_active_sweep_arrival_ready_attack_and_defense_keep_original_damage(client, db_session,
        sweeping_battle, combat_server_dice):
    _, combat, actor, headers, _, _ = sweeping_battle
    url, body, _, _, passenger, watcher = await active_setup(client, db_session,
        sweeping_battle, combat_server_dice, mode='chain')
    await arm_arrival_defense(db_session, passenger)
    combat_server_dice(d20=[1, 1, 15], damage=[3])
    first = await client.post(url+'/damage-roll', headers=headers, json=body)
    assert first.status_code == 200, first.text
    final, answers = await drain(client, url, headers, combat, first.json(), release=True)
    assert len(answers) == 3
    await assert_arrival(db_session, combat, passenger, 'chain', ready_damage=3)
    assert combat.turn_states[watcher.id]['reaction_used']
    root = await client.post(url+'/damage-roll', headers=headers, json=body)
    assert root.status_code == 200 and not root.json()['reaction_prompt'], root.text
    assert root.json()['sweeping_attack']['total_damage'] == 3
    for answer in answers:
        replay = await client.post(url+'/reaction', headers=headers, json=answer)
        assert replay.status_code == 200 and not replay.json()['reaction_prompt'], replay.text
        assert not replay.json().get('pending_movement')


async def test_movement_sweep_arrival_ready_attack_and_defense_keep_original_route(client, db_session,
        incoming_battle, combat_server_dice):
    session, hero, actor, _, target_id, combat, headers, url, move, release, first = await ready_case(
        client, db_session, incoming_battle, combat_server_dice, enemy=True)
    for obj in (session, hero, actor, combat): await db_session.refresh(obj)
    passenger, watcher = await arm_return(db_session, session, combat, hero, target_id, mode='chain')
    await arm_arrival_defense(db_session, passenger)
    sweep = sweep_choice(actor, combat, first['reaction_prompt'], target_id)
    combat_server_dice(d20=[1, 1, 15], damage=[3])
    current = await client.post(url+'/reaction', headers=headers, json=sweep)
    assert current.status_code == 200, current.text
    final, answers = await drain(client, url, headers, combat, current.json(), release=True)
    assert len(answers) == 3
    await assert_arrival(db_session, combat, passenger, 'chain', ready_damage=3)
    for path, body in [('/move', move), ('/reaction', release), ('/reaction', sweep),
            *[('/reaction', answer) for answer in answers]]:
        replay = await client.post(url+path, headers=headers, json=body)
        assert replay.status_code == 200 and not replay.json().get('reaction_prompt'), replay.text
        assert not replay.json().get('pending_movement')


@pytest.mark.parametrize('after', [False, True])
async def test_active_sweep_return_choice_commit_fault(client, db_session, sweeping_battle,
        combat_server_dice, monkeypatch, after):
    _, combat, actor, headers, _, _ = sweeping_battle
    url, body, _, _, passenger, _ = await active_setup(client, db_session, sweeping_battle, combat_server_dice)
    combat_server_dice(d20=[1], damage=[3])
    first = await client.post(url+'/damage-roll', headers=headers, json=body)
    assert first.status_code == 200, first.text
    await fault_hazard(client, db_session, url, headers, combat, passenger, first.json()['reaction_prompt'],
        monkeypatch, combat_server_dice, after)
    root = await client.post(url+'/damage-roll', headers=headers, json=body)
    assert root.status_code == 200 and not root.json()['reaction_prompt'], root.text
    assert root.json()['damage'] == first.json()['damage'] and root.json()['sweeping_attack']['total_damage'] == 3
    await db_session.refresh(actor)
    assert actor.class_resources['superiority_dice_remaining'] == 2


@pytest.mark.parametrize('after', [False, True])
async def test_movement_sweep_return_choice_commit_fault(client, db_session, incoming_battle,
        combat_server_dice, monkeypatch, after):
    session, hero, actor, _, target_id, combat, headers, url, move, release, first = await ready_case(
        client, db_session, incoming_battle, combat_server_dice, enemy=True)
    for obj in (session, hero, actor, combat): await db_session.refresh(obj)
    passenger, _ = await arm_return(db_session, session, combat, hero, target_id)
    sweep = sweep_choice(actor, combat, first['reaction_prompt'], target_id)
    combat_server_dice(d20=[1], damage=[3])
    current = await client.post(url+'/reaction', headers=headers, json=sweep)
    assert current.status_code == 200, current.text
    await fault_hazard(client, db_session, url, headers, combat, passenger, current.json()['reaction_prompt'],
        monkeypatch, combat_server_dice, after)
    root = await client.post(url+'/move', headers=headers, json=move)
    assert root.status_code == 200 and not root.json()['reaction_prompt'], root.text
    assert not root.json()['pending_movement']
    await db_session.refresh(actor)
    assert actor.class_resources['superiority_dice_remaining'] == 2


async def test_active_sweep_arrival_control_transfer(client, db_session, sweeping_battle,
        combat_server_dice, monkeypatch):
    session, combat, actor, headers, _, _ = sweeping_battle
    url, body, _, _, passenger, _ = await active_setup(client, db_session, sweeping_battle, combat_server_dice)
    combat_server_dice(d20=[1], damage=[3])
    first = await client.post(url+'/damage-roll', headers=headers, json=body)
    assert first.status_code == 200, first.text
    await transfer_hazard(client, db_session, session, actor, passenger, combat, url, headers,
        first.json()['reaction_prompt'], monkeypatch)
    root = await client.post(url+'/damage-roll', headers=headers, json=body)
    assert root.status_code == 200 and not root.json()['reaction_prompt'], root.text
    await assert_arrival(db_session, combat, passenger, 'hazard')


async def test_movement_sweep_arrival_control_transfer(client, db_session, incoming_battle,
        combat_server_dice, monkeypatch):
    session, hero, actor, _, target_id, combat, headers, url, move, release, first = await ready_case(
        client, db_session, incoming_battle, combat_server_dice, enemy=True)
    for obj in (session, hero, actor, combat): await db_session.refresh(obj)
    passenger, _ = await arm_return(db_session, session, combat, hero, target_id)
    sweep = sweep_choice(actor, combat, first['reaction_prompt'], target_id)
    combat_server_dice(d20=[1], damage=[3])
    current = await client.post(url+'/reaction', headers=headers, json=sweep)
    assert current.status_code == 200, current.text
    await transfer_hazard(client, db_session, session, hero, passenger, combat, url, headers,
        current.json()['reaction_prompt'], monkeypatch)
    root = await client.post(url+'/move', headers=headers, json=move)
    assert root.status_code == 200 and not root.json()['reaction_prompt'], root.text
    await assert_arrival(db_session, combat, passenger, 'hazard')
