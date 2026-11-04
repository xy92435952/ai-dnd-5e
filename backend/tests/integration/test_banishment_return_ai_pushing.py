"""AI pushes retain the paid plan while actual arrivals and human choices settle."""
import asyncio
from copy import deepcopy

import pytest

from services.combat_banishment_service import begin_banishment
from services.combat_death_save_service import turn_token
from services.dnd_rules import calc_derived
from tests.integration.test_ai_pushing import setup_push, maneuver_battle, trip_battle, battle  # noqa: F401
from tests.integration.test_indomitable_hazards import choice
from tests.integration.test_pushing_indomitable_hazards import HAZARD

pytestmark = pytest.mark.integration


async def setup(db, fixture, monkeypatch, *, origin='hazard', level=10):
    session, combat, hero, actor, headers, *_ = fixture
    url, body, decision, plan = await setup_push(db, fixture, monkeypatch, level=level)
    body['combat_id'] = str(combat.id)
    hero.level, hero.subclass, hero.hp_current = 13, 'Champion', 60
    hero.derived = {**calc_derived('Fighter', 13, hero.ability_scores, 'Champion'), 'hp_max': 60, 'ac': 15}
    hero.class_resources = {'indomitable_remaining': 2, 'native_plane': 'astral'}
    hero.known_spells = []
    position = deepcopy(combat.entity_positions[hero.id])
    point = plan['path'][0]
    combat.grid_data = {f'{position["x"]}_{position["y"]}': deepcopy(HAZARD),
        **({f'{point["x"]}_{point["y"]}': deepcopy(HAZARD)} if origin == 'hazard' else {})}
    session.game_state = {**session.game_state, 'enemies': [{**e, 'hp_current': 100,
        'concentration': 'Banishment', 'ability_scores': dict(str=10, dex=10, con=10, int=10, wis=10, cha=10)}
        for e in session.game_state['enemies']]}
    await begin_banishment(db, session=session, combat=combat, caster_id='target',
        target_ids=[hero.id], spell_level=4, cast_id='ai-push-return')
    await db.commit()
    rolls = ([15, 20] if level >= 5 else []) + [15, 1, 20, 1, 1, 1] if origin == 'hazard' else (
        ([15, 20] if level >= 5 else []) + [15, 1, 1, 1])
    return url, body, decision, plan, rolls


@pytest.mark.parametrize('origin', ['hit', 'hazard'])
@pytest.mark.parametrize('level', [3, 10])
async def test_ai_push_pauses_at_actual_arrival_and_replays_same_plan(client, db_session, maneuver_battle,
        combat_server_dice, monkeypatch, origin, level):
    session, combat, hero, actor, headers, *_ = maneuver_battle
    url, body, decision, plan, rolls = await setup(db_session, maneuver_battle, monkeypatch, origin=origin, level=level)
    combat_server_dice(d20=rolls, damage=[3])
    first = await client.post(url+'/ai-turn', headers=headers, json=body)
    assert first.status_code == 200 and first.json().get('ai_return'), first.text
    result = first.json()
    assert result['reaction_prompt']['reactor_character_id'] == hero.id
    assert result['damage'] == (12 if level == 3 else 21)
    assert result['entity_positions']['target'] == (plan['from'] if origin == 'hit' else plan['path'][0])
    assert (await client.post(url+'/ai-turn', headers=headers, json=body)).json() == result
    command = choice(hero, combat, result['reaction_prompt'], 'decline')
    one, two = await asyncio.gather(*(client.post(url+'/reaction', headers=headers, json=command) for _ in range(2)))
    assert one.status_code == two.status_code == 200, (one.text, two.text)
    assert one.json() == two.json() and one.json()['ai_turn_resumable']
    assert one.json()['maneuver_effect']['distance_ft'] == 15, one.text
    await db_session.refresh(combat)
    assert turn_token(combat) == body['expected_turn_token']
    done = await client.post(url+'/ai-turn', headers=headers, json=body)
    assert done.status_code == 200 and done.json()['ai_return_complete'], done.text
    assert done.json()['damage'] == result['damage'] and done.json()['maneuver_effect']['distance_ft'] == 15
    assert done.json()['attack_result'] == result['attack_result']
    assert (await client.post(url+'/ai-turn', headers=headers, json=body)).json() == done.json()
    replay = await client.post(url+'/reaction', headers=headers, json=command)
    assert replay.status_code == 200 and replay.json()['ai_return_complete'], replay.text
    assert replay.json()['maneuver_effect']['distance_ft'] == 15 and not replay.json()['ai_turn_resumable']
    for row in (session, combat, hero, actor):
        await db_session.refresh(row)
    assert decision.await_count == 1 and hero.hp_current == 57
    assert actor.class_resources['superiority_dice_remaining'] == 2
    assert session.game_state['enemies'][0]['hp_current'] == 100 - result['damage'] - (3 if origin == 'hazard' else 0)
    assert combat.entity_positions['target'] == plan['to']
    assert not any(state.get('pending_active_aftermath') for state in combat.turn_states.values())


@pytest.mark.parametrize('phase', ['initial', 'return', 'finish'])
@pytest.mark.parametrize('after_commit', [False, True])
async def test_ai_push_return_faults_keep_paid_dice_and_original_turn(client, db_session, maneuver_battle,
        combat_server_dice, monkeypatch, phase, after_commit):
    from unittest.mock import Mock
    from api.combat import ai_turn, ai_turn_attack
    from services import state_revision_service
    session, combat, hero, actor, headers, *_ = maneuver_battle
    url, body, decision, plan, rolls = await setup(db_session, maneuver_battle, monkeypatch)
    attack_rolls = Mock(wraps=ai_turn_attack.svc.resolve_melee_attack)
    monkeypatch.setattr(ai_turn_attack.svc, 'resolve_melee_attack', attack_rolls)
    combat_server_dice(d20=rolls, damage=[3])
    answer = None
    if phase != 'initial':
        waiting = await client.post(url+'/ai-turn', headers=headers, json=body)
        assert waiting.status_code == 200, waiting.text
        answer = choice(hero, combat, waiting.json()['reaction_prompt'], 'decline')
    if phase == 'finish':
        assert (await client.post(url+'/reaction', headers=headers, json=answer)).status_code == 200
    module = state_revision_service if phase == 'return' else ai_turn
    original = module.commit_revisioned
    async def fault(db, session, **options):
        if after_commit:
            await original(db, session, **options)
        raise RuntimeError('AI push return fault')
    monkeypatch.setattr(module, 'commit_revisioned', fault)
    endpoint, payload = ('/reaction', answer) if phase == 'return' else ('/ai-turn', body)
    with pytest.raises(RuntimeError, match='AI push return fault'):
        await client.post(url+endpoint, headers=headers, json=payload)
    monkeypatch.setattr(module, 'commit_revisioned', original)
    if phase == 'initial' and not after_commit:
        combat_server_dice(d20=rolls, damage=[3])
    replay = await client.post(url+endpoint, headers=headers, json=payload)
    assert replay.status_code == 200, replay.text
    if phase == 'initial':
        answer = choice(hero, combat, replay.json()['reaction_prompt'], 'decline')
        assert (await client.post(url+'/reaction', headers=headers, json=answer)).status_code == 200
    if phase != 'finish':
        replay = await client.post(url+'/ai-turn', headers=headers, json=body)
    assert replay.status_code == 200 and replay.json()['ai_return_complete'], replay.text
    assert replay.json()['damage'] == 21 and replay.json()['maneuver_effect']['distance_ft'] == 15
    assert (await client.post(url+'/ai-turn', headers=headers, json=body)).json() == replay.json()
    assert attack_rolls.call_count == (4 if phase == 'initial' and not after_commit else 2)
    assert decision.await_count == (2 if phase == 'initial' and not after_commit else 1)
    for row in (session, combat, hero, actor):
        await db_session.refresh(row)
    assert hero.hp_current == 57 and actor.class_resources['superiority_dice_remaining'] == 2
    assert session.game_state['enemies'][0]['hp_current'] == 76
    assert combat.entity_positions['target'] == plan['to']


async def watcher(db, fixture, *, target_id, position):
    from uuid import uuid4
    from models import Character
    from services.character_control_service import set_character_control
    from services.combat_ready_action_service import build_ready_attack_payload
    session, combat, hero, actor, *_ = fixture
    source = Character(id=str(uuid4()), user_id=hero.user_id, session_id=session.id, name='Watcher',
        char_class='Fighter', level=1, race='Human', hp_current=30, is_player=False,
        ability_scores=deepcopy(actor.ability_scores), derived=calc_derived('Fighter', 1, actor.ability_scores),
        equipment={'weapons': [{'name': 'Longsword', 'equipped': True}]})
    db.add(source)
    session.game_state = {**session.game_state, 'companion_ids': [*session.game_state['companion_ids'], source.id]}
    set_character_control(session, source, user_id=hero.user_id)
    combat.turn_order = [*combat.turn_order, {'character_id': source.id, 'is_enemy': False}]
    combat.entity_positions = {**combat.entity_positions, source.id: position}
    combat.turn_states = {**combat.turn_states, source.id: {'ready_action': build_ready_attack_payload(
        actor_id=source.id, actor_name=source.name, target_id=target_id, target_name='Chosen target', is_ranged=False)}}
    await db.commit()
    return source


@pytest.mark.parametrize('return_first', [False, True])
@pytest.mark.parametrize('fault_stage', [None, 'before', 'after'])
async def test_ai_push_ready_and_return_hand_off_in_both_orders(client, db_session, maneuver_battle,
        combat_server_dice, monkeypatch, return_first, fault_stage):
    session, combat, hero, _, headers, *_ = maneuver_battle
    url, body, decision, plan, rolls = await setup(db_session, maneuver_battle, monkeypatch, origin='hit')
    source = await watcher(db_session, maneuver_battle, target_id='target', position={'x': 8, 'y': 5})
    combat_server_dice(d20=rolls if return_first else [15, 20, 15, 1, 20], damage=[3])
    first = await client.post(url+'/ai-turn', headers=headers, json=body)
    assert first.status_code == 200, first.text
    current, commands = first.json(), []
    for reactor in ((hero, source) if return_first else (source, hero)):
        assert current['reaction_prompt']['reactor_character_id'] == reactor.id, current
        command = choice(reactor, combat, current['reaction_prompt'], 'decline' if reactor == hero else 'ready_attack')
        commands.append(command)
        if reactor == source:
            combat_server_dice(d20=[15, 1, 1], damage=[3])
            if fault_stage:
                from services import combat_pushing_move_continuation_service as child
                original = child.commit_revisioned
                async def fail(db, session, **options):
                    if fault_stage == 'after':
                        await original(db, session, **options)
                    raise RuntimeError('AI push Ready child fault')
                monkeypatch.setattr(child, 'commit_revisioned', fail)
                with pytest.raises(RuntimeError, match='AI push Ready child fault'):
                    await client.post(url+'/reaction', headers=headers, json=command)
                monkeypatch.setattr(child, 'commit_revisioned', original)
                if fault_stage == 'before':
                    combat_server_dice(d20=[15, 1, 1], damage=[3])
        reply = await client.post(url+'/reaction', headers=headers, json=command)
        assert reply.status_code == 200, reply.text
        current = reply.json()
        assert (await client.post(url+'/reaction', headers=headers, json=command)).json() == current
        if reactor == hero and return_first:
            assert not current['ai_turn_resumable'] and current['pending_movement'], current
            saved = await client.post(url+'/ai-turn', headers=headers, json=body)
            assert saved.status_code == 200 and saved.json()['reaction_prompt']['reactor_character_id'] == source.id, saved.text
    assert current['ai_turn_resumable'] and not current['reaction_prompt'], current
    done = await client.post(url+'/ai-turn', headers=headers, json=body)
    assert done.status_code == 200 and done.json()['damage'] == 21 and done.json()['ai_return_complete'], done.text
    assert done.json()['maneuver_effect']['distance_ft'] == 15
    for command in commands:
        replay = await client.post(url+'/reaction', headers=headers, json=command)
        assert replay.status_code == 200 and not replay.json()['reaction_prompt'], replay.text
        assert replay.json()['ai_return_complete'] and replay.json()['maneuver_effect']['distance_ft'] == 15, replay.text
    await db_session.refresh(session)
    await db_session.refresh(combat)
    assert session.game_state['enemies'][0]['hp_current'] == 73
    assert combat.entity_positions['target'] == plan['to'] and decision.await_count == 1


async def test_ai_push_arrival_ready_shield_keeps_paid_parent(client, db_session, maneuver_battle,
        combat_server_dice, monkeypatch):
    _, combat, hero, _, headers, *_ = maneuver_battle
    url, body, decision, _, rolls = await setup(db_session, maneuver_battle, monkeypatch)
    source = await watcher(db_session, maneuver_battle, target_id=hero.id, position={'x': 4, 'y': 5})
    hero.known_spells, hero.spell_slots = ['Shield'], {'1st': 1}
    combat.turn_states = {**combat.turn_states, hero.id: {'reaction_used': False}}
    await db_session.commit()
    combat_server_dice(d20=rolls, damage=[3])
    first = await client.post(url+'/ai-turn', headers=headers, json=body)
    assert first.status_code == 200, first.text
    arrival = choice(hero, combat, first.json()['reaction_prompt'], 'decline')
    ready = await client.post(url+'/reaction', headers=headers, json=arrival)
    assert ready.status_code == 200, ready.text
    launch = choice(source, combat, ready.json()['reaction_prompt'], 'ready_attack')
    combat_server_dice(d20=[10], damage=[3])
    hit = await client.post(url+'/reaction', headers=headers, json=launch)
    assert hit.status_code == 200, hit.text
    shield = choice(hero, combat, hit.json()['reaction_prompt'], 'shield')
    done = await client.post(url+'/reaction', headers=headers, json=shield)
    assert done.status_code == 200 and done.json()['ai_turn_resumable'], done.text
    final = await client.post(url+'/ai-turn', headers=headers, json=body)
    assert final.status_code == 200 and final.json()['maneuver_effect']['distance_ft'] == 15, final.text
    for command in (arrival, launch, shield):
        replay = await client.post(url+'/reaction', headers=headers, json=command)
        assert replay.status_code == 200 and replay.json()['ai_return_complete'], replay.text
    await db_session.refresh(hero)
    assert hero.hp_current == 57 and hero.spell_slots['1st'] == 0 and decision.await_count == 1


@pytest.mark.parametrize('objective', [False, True])
async def test_ai_push_return_finishes_before_combat_cleanup(client, db_session, maneuver_battle,
        combat_server_dice, monkeypatch, objective):
    from sqlalchemy import select
    from models import CombatState
    session, combat, hero, _, headers, *_ = maneuver_battle
    url, body, decision, _, rolls = await setup(db_session, maneuver_battle, monkeypatch, origin='hit')
    if objective:
        combat.grid_data = {**combat.grid_data, '_authored_objective': {'scene_id': 'ai-push-return',
            'participant_ids': [hero.id], 'reward_content': {'key_rewards': ['20 gp']},
            'definition': {'id': 'reach', 'title': '抵达出口', 'kind': 'reach_zone', 'cells': [{'x': 5, 'y': 5}],
                'resolution': 'automatic', 'reward_ids': ['loot_gold_0']}}}
    else:
        session.game_state = {**session.game_state, 'enemies': [{**e, 'hp_current': 21} for e in session.game_state['enemies']]}
    await db_session.commit()
    combat_server_dice(d20=rolls, damage=[3])
    first = await client.post(url+'/ai-turn', headers=headers, json=body)
    assert first.status_code == 200 and not first.json()['combat_over'], first.text
    await db_session.refresh(session)
    assert session.combat_active and not session.game_state.get('last_encounter_result')
    answer = choice(hero, combat, first.json()['reaction_prompt'], 'decline')
    returned = await client.post(url+'/reaction', headers=headers, json=answer)
    assert returned.status_code == 200 and returned.json()['maneuver_effect']['distance_ft'] == 15, returned.text
    done = await client.post(url+'/ai-turn', headers=headers, json=body)
    assert done.status_code == 200 and done.json()['combat_over'], done.text
    assert done.json()['outcome'] == ('objective_success' if objective else 'victory')
    assert done.json()['damage'] == 21 and decision.await_count == 1
    assert (await client.post(url+'/ai-turn', headers=headers, json=body)).json() == done.json()
    replay = await client.post(url+'/reaction', headers=headers, json=answer)
    assert replay.status_code == 200 and replay.json()['combat_over'] and replay.json()['ai_return_complete'], replay.text
    assert await db_session.scalar(select(CombatState).where(CombatState.id == combat.id)) is None


async def test_ai_push_automatic_arrival_does_not_leave_a_fake_wait(client, db_session, maneuver_battle,
        combat_server_dice, monkeypatch):
    _, _, hero, _, headers, *_ = maneuver_battle
    url, body, decision, _, rolls = await setup(db_session, maneuver_battle, monkeypatch)
    hero.class_resources = {**hero.class_resources, 'indomitable_remaining': 0}
    await db_session.commit()
    combat_server_dice(d20=rolls, damage=[3])
    first = await client.post(url+'/ai-turn', headers=headers, json=body)
    assert first.status_code == 200 and not first.json()['reaction_prompt'], first.text
    assert first.json()['ai_turn_resumable'] and not first.json()['pending_movement']
    done = await client.post(url+'/ai-turn', headers=headers, json=body)
    assert done.status_code == 200 and done.json()['ai_return_complete'] and done.json()['damage'] == 21, done.text
    assert decision.await_count == 1


async def test_ai_push_driver_and_reactor_handoff_preserve_private_progress(client, db_session, maneuver_battle,
        combat_server_dice, monkeypatch):
    from datetime import datetime, timedelta
    from uuid import uuid4
    from unittest.mock import AsyncMock
    from api.auth import create_token
    from models import User, SessionMember
    from services.character_control_service import set_character_control
    from services.ws_manager import ws_manager
    session, combat, hero, _, headers, *_ = maneuver_battle
    url, body, decision, _, rolls = await setup(db_session, maneuver_battle, monkeypatch)
    guest = User(id=str(uuid4()), username=f'ai-push-return-{uuid4()}', password_hash='unused')
    db_session.add(guest)
    session.is_multiplayer, session.host_user_id = True, hero.user_id
    now = datetime.utcnow()
    host = SessionMember(session_id=session.id, user_id=hero.user_id, character_id=hero.id, role='host', last_seen_at=now)
    db_session.add_all([host, SessionMember(session_id=session.id, user_id=guest.id, role='player', last_seen_at=now)])
    await db_session.commit()
    guest_headers = {'Authorization': f'Bearer {create_token(guest.id, guest.username)}'}
    sent = AsyncMock()
    monkeypatch.setattr(ws_manager, 'send_to_user', sent)
    monkeypatch.setattr(ws_manager, 'online_users', AsyncMock(return_value=[hero.user_id, guest.id]))
    combat_server_dice(d20=rolls, damage=[3])
    first = await client.post(url+'/ai-turn', headers=headers, json=body)
    assert first.status_code == 200, first.text
    answer = choice(hero, combat, first.json()['reaction_prompt'], 'decline')
    host.last_seen_at = now - timedelta(minutes=10)
    await db_session.commit()
    assert (await client.post(url+'/ai-turn', headers=headers, json=body)).status_code == 403
    hidden = await client.post(url+'/ai-turn', headers=guest_headers, json=body)
    assert hidden.status_code == 200 and not hidden.json()['reaction_prompt'], hidden.text
    assert hidden.json()['banishment_return']['pending_reaction_id'] is None
    assert answer['pending_reaction_id'] not in hidden.text
    assert (await client.post(url+'/reaction', headers=guest_headers, json=answer)).status_code == 403
    await db_session.refresh(session)
    hero.is_player = False
    set_character_control(session, hero, user_id=guest.id)
    await db_session.commit()
    assert (await client.post(url+'/reaction', headers=headers, json=answer)).status_code == 403
    returned = await client.post(url+'/reaction', headers=guest_headers, json=answer)
    assert returned.status_code == 200 and returned.json()['ai_turn_resumable'], returned.text
    done = await client.post(url+'/ai-turn', headers=guest_headers, json=body)
    assert done.status_code == 200 and done.json()['damage'] == 21 and decision.await_count == 1, done.text
    packets = [call.args[2] for call in sent.await_args_list]
    assert packets and any(packet.get('banishment_return') for packet in packets)
    for packet in [first.json(), hidden.json(), returned.json(), done.json(), *packets]:
        assert all(key not in str(packet) for key in ('_banishment_return_command', 'attack_aftermath',
            'ai_push', 'attack_pending', 'pushing_progress', 'return_summary', 'child_receipts'))


async def test_ai_push_in_second_action_preserves_first_action_and_paid_surge(client, db_session,
        maneuver_battle, combat_server_dice, monkeypatch):
    session, combat, hero, actor, headers, *_ = maneuver_battle
    url, body, decision, _, _ = await setup(db_session, maneuver_battle, monkeypatch, origin='hit')
    combat.turn_states = {**combat.turn_states, actor.id: {**combat.turn_states[actor.id],
        'additional_actions_remaining': 1, 'action_surge_used_this_turn': True}}
    actor.class_resources = {**actor.class_resources, 'action_surge_remaining': 0}
    decision.side_effect = [{**decision.return_value, 'attack_maneuver': None}, deepcopy(decision.return_value)]
    await db_session.commit()
    combat_server_dice(d20=[15, 20, 15, 20, 15, 20, 15, 1, 1, 1], damage=[3])
    first = await client.post(url+'/ai-turn', headers=headers, json=body)
    assert first.status_code == 200 and first.json()['damage'] == 39, first.text
    answer = choice(hero, combat, first.json()['reaction_prompt'], 'decline')
    returned = await client.post(url+'/reaction', headers=headers, json=answer)
    assert returned.status_code == 200 and returned.json()['ai_turn_resumable'], returned.text
    done = await client.post(url+'/ai-turn', headers=headers, json=body)
    assert done.status_code == 200 and done.json()['damage'] == 39, done.text
    first_attack_text = first.json()['narration'].split('\n')[0].split(' | ')[0]
    assert done.json()['narration'].count(first_attack_text) == 3, done.json()['narration']
    assert decision.await_count == 2 and done.json()['maneuver_effect']['distance_ft'] == 15
    await db_session.refresh(session)
    await db_session.refresh(actor)
    assert session.game_state['enemies'][0]['hp_current'] == 61
    assert actor.class_resources['action_surge_remaining'] == 0 and actor.class_resources['superiority_dice_remaining'] == 2


async def test_ai_push_return_move_relocates_target_and_stops_remaining_path(client, db_session, maneuver_battle,
        combat_server_dice, monkeypatch):
    from services.combat_ready_action_service import build_ready_move_payload
    _, combat, hero, _, headers, *_ = maneuver_battle
    url, body, decision, plan, rolls = await setup(db_session, maneuver_battle, monkeypatch)
    combat.turn_states = {**combat.turn_states, 'target': {'reaction_used': False, 'movement_max': 30,
        'ready_action': build_ready_move_payload(actor_id='target', actor_name='Enemy', target_id=hero.id,
            target_name=hero.name, move_from=plan['path'][0], move_to={'x': 7, 'y': 5}, move_distance=1)}}
    await db_session.commit()
    combat_server_dice(d20=rolls, damage=[3])
    first = await client.post(url+'/ai-turn', headers=headers, json=body)
    assert first.status_code == 200, first.text
    answer = choice(hero, combat, first.json()['reaction_prompt'], 'decline')
    returned = await client.post(url+'/reaction', headers=headers, json=answer)
    assert returned.status_code == 200 and returned.json()['ai_turn_resumable'], returned.text
    done = await client.post(url+'/ai-turn', headers=headers, json=body)
    assert done.status_code == 200 and done.json()['maneuver_effect']['distance_ft'] == 5, done.text
    assert done.json()['maneuver_effect']['blocked_by'] == 'interrupted'
    assert done.json()['entity_positions']['target'] == {'x': 7, 'y': 5} and decision.await_count == 1
