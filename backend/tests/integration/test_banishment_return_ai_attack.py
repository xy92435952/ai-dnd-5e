"""AI paid subattacks survive arrivals, child choices and the final turn receipt."""
import asyncio
from copy import deepcopy
from unittest.mock import Mock

import pytest

from services.combat_banishment_service import begin_banishment
from services.combat_death_save_service import turn_token
from services.dnd_rules import calc_derived
from tests.integration.test_ai_battle_master import setup_ai, maneuver_battle, trip_battle, battle  # noqa: F401
from tests.integration.test_indomitable_hazards import choice

pytestmark = pytest.mark.integration


async def setup(db, fixture, monkeypatch, *, final_hit=False):
    session, combat, hero, actor, headers, *_ = fixture
    url, body, decision = await setup_ai(db, fixture, monkeypatch, None)
    body['combat_id'] = str(combat.id)
    hero.level, hero.subclass, hero.hp_current = 13, 'Champion', 60
    hero.derived = {**calc_derived('Fighter', 13, hero.ability_scores, 'Champion'), 'hp_max': 60, 'ac': 15}
    hero.class_resources = {'indomitable_remaining': 2, 'native_plane': 'astral'}
    hero.known_spells = []
    position = deepcopy(combat.entity_positions[hero.id])
    combat.grid_data = {**combat.grid_data, f'{position["x"]}_{position["y"]}': {
        'type': 'hazard', 'label': 'AI return fire', 'damage_dice': '1d6', 'damage_type': 'fire',
        'save_dc': 12, 'save_ability': 'dex', 'no_damage_on_save': True}}
    session.game_state = {**session.game_state, 'enemies': [{**enemy,
        'concentration': 'Banishment', 'hp_current': 1 if final_hit else 100}
        for enemy in session.game_state['enemies']]}
    # A lethal hit ends this source; victory alone must not end an ally's spell.
    await begin_banishment(db, session=session, combat=combat, caster_id='target',
        target_ids=[hero.id], spell_level=4, cast_id='ai-return-test')
    await db.commit()
    return url, body, decision


@pytest.mark.parametrize('final_hit', [False, True])
async def test_ai_return_pauses_paid_hit_and_replays_final_turn(client, db_session, maneuver_battle,
        combat_server_dice, monkeypatch, final_hit):
    session, combat, hero, actor, headers, *_ = maneuver_battle
    url, body, decision = await setup(db_session, maneuver_battle, monkeypatch, final_hit=final_hit)
    before = turn_token(combat)
    combat_server_dice(d20=[15, 1, 1], damage=[3, 3, 5])
    first = await client.post(url+'/ai-turn', headers=headers, json=body)
    assert first.status_code == 200 and first.json()['reaction_prompt'], first.text
    assert first.json()['damage'] == 9 and first.json()['ai_return']
    await db_session.refresh(combat)
    assert turn_token(combat) == before and combat.turn_states[actor.id]['attacks_made'] == 1
    assert (await client.post(url+'/ai-turn', headers=headers, json=body)).json() == first.json()
    assert decision.await_count == 1
    answer = choice(hero, combat, first.json()['reaction_prompt'], 'decline')
    children = await asyncio.gather(*(client.post(url+'/reaction', headers=headers, json=answer) for _ in range(2)))
    assert all(reply.status_code == 200 for reply in children), [reply.text for reply in children]
    assert children[0].json() == children[1].json()
    assert children[0].json()['ai_turn_resumable'] and not children[0].json()['reaction_prompt']
    await db_session.refresh(hero)
    assert hero.hp_current == 55
    combat_server_dice(d20=[15], damage=[3])
    final = await client.post(url+'/ai-turn', headers=headers, json=body)
    assert final.status_code == 200, final.text
    assert final.json()['ai_return_complete'] and final.json()['damage'] == (9 if final_hit else 18)
    assert final.json()['combat_over'] == final_hit and decision.await_count == 1
    assert final.json()['attack_result'] == first.json()['attack_result']
    assert (await client.post(url+'/ai-turn', headers=headers, json=body)).json() == final.json()
    replay = await client.post(url+'/reaction', headers=headers, json=answer)
    assert replay.status_code == 200 and not replay.json()['ai_turn_resumable'], replay.text
    assert replay.json()['combat_over'] == final_hit
    await db_session.refresh(session)
    assert session.game_state['enemies'][0]['hp_current'] == (0 if final_hit else 82)
    assert '_banishment_return_command' not in str(final.json())


@pytest.mark.parametrize('phase', ['initial', 'child', 'finish'])
@pytest.mark.parametrize('after_commit', [False, True])
async def test_ai_return_faults_preserve_paid_attack_and_original_receipt(client, db_session, maneuver_battle,
        combat_server_dice, monkeypatch, phase, after_commit):
    from api.combat import ai_turn, ai_turn_attack
    from services import state_revision_service
    session, combat, hero, actor, headers, *_ = maneuver_battle
    url, body, decision = await setup(db_session, maneuver_battle, monkeypatch)
    rolls = Mock(wraps=ai_turn_attack.svc.resolve_melee_attack)
    monkeypatch.setattr(ai_turn_attack.svc, 'resolve_melee_attack', rolls)
    combat_server_dice(d20=[15, 1, 1], damage=[3, 3, 5])
    answer = None
    if phase != 'initial':
        waiting = await client.post(url+'/ai-turn', headers=headers, json=body)
        assert waiting.status_code == 200, waiting.text
        answer = choice(hero, combat, waiting.json()['reaction_prompt'], 'decline')
    if phase == 'finish':
        assert (await client.post(url+'/reaction', headers=headers, json=answer)).status_code == 200
        combat_server_dice(d20=[15], damage=[3])
    module = state_revision_service if phase == 'child' else ai_turn
    commit = module.commit_revisioned
    async def fault(db, session, **kwargs):
        if after_commit:
            await commit(db, session, **kwargs)
        raise RuntimeError('AI return response fault')
    monkeypatch.setattr(module, 'commit_revisioned', fault)
    endpoint, request = ('/reaction', answer) if phase == 'child' else ('/ai-turn', body)
    with pytest.raises(RuntimeError, match='AI return response fault'):
        await client.post(url+endpoint, headers=headers, json=request)
    monkeypatch.setattr(module, 'commit_revisioned', commit)
    if not after_commit and phase != 'child':
        combat_server_dice(d20=[15, 1, 1] if phase == 'initial' else [15], damage=[3, 3, 5])
    replay = await client.post(url+endpoint, headers=headers, json=request)
    assert replay.status_code == 200, replay.text
    if phase == 'initial':
        answer = choice(hero, combat, replay.json()['reaction_prompt'], 'decline')
        assert (await client.post(url+'/reaction', headers=headers, json=answer)).status_code == 200
    if phase != 'finish':
        combat_server_dice(d20=[15], damage=[3])
        replay = await client.post(url+'/ai-turn', headers=headers, json=body)
    assert replay.status_code == 200 and replay.json()['damage'] == 18, replay.text
    assert rolls.call_count == (3 if not after_commit and phase != 'child' else 2)
    assert decision.await_count == (2 if not after_commit and phase == 'initial' else 1)
    await db_session.refresh(hero)
    await db_session.refresh(session)
    assert hero.hp_current == 55 and session.game_state['enemies'][0]['hp_current'] == 82


@pytest.mark.parametrize('accept', [False, True])
async def test_ai_return_ready_and_shield_finish_before_remaining_attack(client, db_session, maneuver_battle,
        combat_server_dice, monkeypatch, accept):
    from uuid import uuid4
    from models import Character
    from services.combat_ready_action_service import build_ready_attack_payload
    session, combat, hero, actor, headers, *_ = maneuver_battle
    url, body, _ = await setup(db_session, maneuver_battle, monkeypatch)
    watcher = Character(id=str(uuid4()), user_id=hero.user_id, session_id=session.id, name='Watcher',
        char_class='Fighter', level=1, race='Human', hp_current=30, is_player=True,
        ability_scores=deepcopy(actor.ability_scores), derived=calc_derived('Fighter', 1, actor.ability_scores),
        equipment={'weapons': [{'name': 'Longsword', 'equipped': True}]})
    db_session.add(watcher)
    session.game_state = {**session.game_state, 'companion_ids': [*session.game_state['companion_ids'], watcher.id]}
    combat.turn_order = [*combat.turn_order, {'character_id': watcher.id, 'is_player': True}]
    # Hero's actual return is the original (5,5) cell in this fixture.
    combat.entity_positions = {**combat.entity_positions, watcher.id: {'x': 4, 'y': 5}}
    combat.turn_states = {**combat.turn_states, hero.id: {'reaction_used': False}, watcher.id: {
        'ready_action': build_ready_attack_payload(actor_id=watcher.id, actor_name=watcher.name,
            target_id=hero.id, target_name=hero.name, is_ranged=False)}}
    hero.known_spells, hero.spell_slots = ['Shield'], {'1st': 2}
    await db_session.commit()
    combat_server_dice(d20=[15, 1, 1], damage=[3, 3, 5])
    first = await client.post(url+'/ai-turn', headers=headers, json=body)
    assert first.status_code == 200, first.text
    arrival = choice(hero, combat, first.json()['reaction_prompt'], 'decline')
    second = await client.post(url+'/reaction', headers=headers, json=arrival)
    assert second.status_code == 200 and second.json()['reaction_prompt'], second.text
    launch = choice(watcher, combat, second.json()['reaction_prompt'], 'ready_attack' if accept else 'decline')
    combat_server_dice(d20=[10], damage=[3])
    third = await client.post(url+'/reaction', headers=headers, json=launch)
    assert third.status_code == 200, third.text
    answers = [arrival, launch]
    if accept:
        assert third.json()['reaction_prompt'], third.text
        shield = choice(hero, combat, third.json()['reaction_prompt'], 'shield')
        answers.append(shield)
        third = await client.post(url+'/reaction', headers=headers, json=shield)
        assert third.status_code == 200, third.text
    assert third.json()['ai_turn_resumable'] and not third.json()['reaction_prompt'], third.text
    await db_session.refresh(combat)
    assert turn_token(combat) == body['expected_turn_token'] and combat.turn_states[actor.id]['attacks_made'] == 1
    combat_server_dice(d20=[15], damage=[3])
    done = await client.post(url+'/ai-turn', headers=headers, json=body)
    assert done.status_code == 200 and done.json()['damage'] == 18, done.text
    for answer in answers:
        replay = await client.post(url+'/reaction', headers=headers, json=answer)
        assert replay.status_code == 200 and replay.json()['ai_return_complete'], replay.text
        assert not replay.json()['reaction_prompt'] and not replay.json()['ai_turn_resumable']
    await db_session.refresh(hero)
    assert hero.hp_current == 55 and hero.spell_slots['1st'] == (1 if accept else 2)


async def test_objective_after_ai_turn_waits_for_return_before_rewards(client, db_session, maneuver_battle,
        combat_server_dice, monkeypatch):
    session, combat, hero, actor, headers, *_ = maneuver_battle
    url, body, decision = await setup(db_session, maneuver_battle, monkeypatch, final_hit=True)
    combat.grid_data = {**combat.grid_data, '_authored_objective': {'scene_id': 'ai-return-objective',
        'participant_ids': [actor.id], 'reward_content': {'key_rewards': ['20 gp']},
        'definition': {'id': 'hold', 'title': '守住出口', 'kind': 'hold_rounds', 'rounds': 1,
            'resolution': 'automatic', 'reward_ids': ['loot_gold_0']}}}
    await db_session.commit()
    combat_server_dice(d20=[15, 1], damage=[3, 3, 5])
    first = await client.post(url+'/ai-turn', headers=headers, json=body)
    assert first.status_code == 200 and first.json()['reaction_prompt'], first.text
    assert not first.json()['combat_over'] and not first.json()['ai_return_complete']
    await db_session.refresh(session)
    await db_session.refresh(combat)
    assert not session.game_state.get('last_encounter_result')
    # Source death pauses the paid hit before advancing this AI turn.
    assert turn_token(combat) == body['expected_turn_token']
    answer = choice(hero, combat, first.json()['reaction_prompt'], 'decline')
    done = await client.post(url+'/reaction', headers=headers, json=answer)
    assert done.status_code == 200 and done.json()['ai_turn_resumable'], done.text
    # Returning precedes the next turn. Its distinct turn-start hazard must
    # still run; succeed here so the objective can settle after that boundary.
    combat_server_dice(d20=[20], damage=[5])
    final = await client.post(url+'/ai-turn', headers=headers, json=body)
    assert final.status_code == 200 and final.json()['combat_over'] and final.json()['damage'] == 9, final.text
    assert final.json()['outcome'] == 'objective_success' and final.json()['ai_return_complete']
    await db_session.refresh(session)
    assert session.game_state['last_encounter_result']['reward_ids'] == ['loot_gold_0']
    assert decision.await_count == 1
    await db_session.refresh(hero)
    assert hero.hp_current == 55


async def test_ai_return_driver_handoff_keeps_private_children_and_paid_plan(client, db_session, maneuver_battle,
        combat_server_dice, monkeypatch):
    from datetime import datetime, timedelta
    from uuid import uuid4
    from unittest.mock import AsyncMock
    from api.auth import create_token
    from models import User, SessionMember
    from services.ws_manager import ws_manager
    session, combat, hero, actor, headers, *_ = maneuver_battle
    url, body, decision = await setup(db_session, maneuver_battle, monkeypatch)
    guest = User(id=str(uuid4()), username=f'ai-return-{uuid4()}', password_hash='unused')
    db_session.add(guest)
    session.is_multiplayer, session.host_user_id = True, hero.user_id
    now = datetime.utcnow()
    host = SessionMember(session_id=session.id, user_id=hero.user_id, character_id=hero.id,
        role='host', last_seen_at=now)
    db_session.add_all([host, SessionMember(session_id=session.id, user_id=guest.id, role='player', last_seen_at=now)])
    await db_session.commit()
    guest_headers = {'Authorization': f'Bearer {create_token(guest.id, guest.username)}'}
    sent = AsyncMock()
    monkeypatch.setattr(ws_manager, 'send_to_user', sent)
    monkeypatch.setattr(ws_manager, 'online_users', AsyncMock(return_value=[hero.user_id, guest.id]))
    combat_server_dice(d20=[15, 1, 1], damage=[3, 3, 5])
    first = await client.post(url+'/ai-turn', headers=headers, json=body)
    assert first.status_code == 200, first.text
    answer = choice(hero, combat, first.json()['reaction_prompt'], 'decline')
    host.last_seen_at = now-timedelta(minutes=10)
    await db_session.commit()
    assert (await client.post(url+'/ai-turn', headers=headers, json=body)).status_code == 403
    replay = await client.post(url+'/ai-turn', headers=guest_headers, json=body)
    assert replay.status_code == 200 and not replay.json()['reaction_prompt'], replay.text
    assert replay.json()['banishment_return']['pending_reaction_id'] is None
    assert answer['pending_reaction_id'] not in replay.text
    assert (await client.post(url+'/reaction', headers=guest_headers, json=answer)).status_code == 403
    assert (await client.post(url+'/reaction', headers=headers, json=answer)).status_code == 200
    combat_server_dice(d20=[15], damage=[3])
    final = await client.post(url+'/ai-turn', headers=guest_headers, json=body)
    assert final.status_code == 200 and final.json()['damage'] == 18, final.text
    assert decision.await_count == 1
    packets = [call.args[2] for call in sent.await_args_list]
    assert any(packet.get('banishment_return') for packet in packets)
    assert all('_banishment_return_command' not in str(packet) and 'return_summary' not in str(packet)
        and 'return_event_id' not in str(packet) for packet in packets)


async def test_finished_ai_return_receipt_cannot_change_a_new_combat(client, db_session, maneuver_battle,
        combat_server_dice, monkeypatch):
    from uuid import uuid4
    from models import CombatState
    session, combat, hero, actor, headers, *_ = maneuver_battle
    url, body, _ = await setup(db_session, maneuver_battle, monkeypatch, final_hit=True)
    combat_server_dice(d20=[15, 1], damage=[3, 3, 5])
    first = await client.post(url+'/ai-turn', headers=headers, json=body)
    assert first.status_code == 200, first.text
    answer = choice(hero, combat, first.json()['reaction_prompt'], 'decline')
    assert (await client.post(url+'/reaction', headers=headers, json=answer)).status_code == 200
    done = await client.post(url+'/ai-turn', headers=headers, json=body)
    assert done.status_code == 200 and done.json()['combat_over'], done.text
    await db_session.refresh(session)
    fresh = CombatState(id=str(uuid4()), session_id=session.id, turn_order=deepcopy(combat.turn_order),
        current_turn_index=2, round_number=1, entity_positions={}, turn_states={}, grid_data={})
    db_session.add(fresh)
    session.combat_active = True
    await db_session.commit()
    assert (await client.post(url+'/ai-turn', headers=headers, json=body)).json() == done.json()
    await db_session.refresh(fresh)
    await db_session.refresh(session)
    assert fresh.current_turn_index == 2 and fresh.turn_states == {} and session.combat_active
    assert (await client.post(url+'/ai-turn', headers=headers, json={**body, 'combat_id': 'missing'})).status_code == 409


async def test_ai_return_in_second_action_keeps_first_action_and_paid_surge(client, db_session, maneuver_battle,
        combat_server_dice, monkeypatch):
    session, combat, hero, actor, headers, *_ = maneuver_battle
    url, body, decision = await setup(db_session, maneuver_battle, monkeypatch)
    combat.turn_states = {**combat.turn_states, actor.id: {**combat.turn_states[actor.id],
        'additional_actions_remaining': 1, 'action_surge_used_this_turn': True}}
    actor.class_resources = {**actor.class_resources, 'action_surge_remaining': 0}
    await db_session.commit()
    combat_server_dice(d20=[15, 20, 15, 20, 15, 1, 1], damage=[3, 3, 3, 3, 3, 3, 5])
    first = await client.post(url+'/ai-turn', headers=headers, json=body)
    assert first.status_code == 200 and first.json()['reaction_prompt'], first.text
    assert first.json()['damage'] == 27 and decision.await_count == 2
    answer = choice(hero, combat, first.json()['reaction_prompt'], 'decline')
    child = await client.post(url+'/reaction', headers=headers, json=answer)
    assert child.status_code == 200 and child.json()['ai_turn_resumable'], child.text
    combat_server_dice(d20=[15], damage=[3])
    final = await client.post(url+'/ai-turn', headers=headers, json=body)
    assert final.status_code == 200 and final.json()['damage'] == 36, final.text
    assert decision.await_count == 2
    assert (await client.post(url+'/ai-turn', headers=headers, json=body)).json() == final.json()
    await db_session.refresh(session)
    await db_session.refresh(actor)
    await db_session.refresh(combat)
    assert session.game_state['enemies'][0]['hp_current'] == 64
    assert actor.class_resources['action_surge_remaining'] == 0
    assert combat.turn_states[actor.id]['attacks_previous_actions'] == 2


async def test_immediate_ready_move_changes_range_before_next_ai_subattack(client, db_session, maneuver_battle,
        combat_server_dice, monkeypatch):
    from services.combat_ready_action_service import build_ready_move_payload
    session, combat, hero, actor, headers, *_ = maneuver_battle
    url, body, decision = await setup(db_session, maneuver_battle, monkeypatch)
    hero.class_resources = {**hero.class_resources, 'indomitable_remaining': 0}
    start = combat.entity_positions['target']
    end = {'x': start['x']+3, 'y': start['y']}
    ready = build_ready_move_payload(actor_id='target', actor_name='Target', target_id=hero.id,
        target_name=hero.name, move_from=start, move_to=end, move_distance=3)
    combat.turn_states = {**combat.turn_states, actor.id: {**combat.turn_states[actor.id], 'reaction_used': True},
        'target': {'reaction_used': False, 'ready_action': ready}}
    await db_session.commit()
    combat_server_dice(d20=[15, 1, 20], damage=[3])
    final = await client.post(url+'/ai-turn', headers=headers, json=body)
    assert final.status_code == 200 and not final.json()['reaction_prompt'], final.text
    assert final.json()['ai_return_complete'] and final.json()['damage'] == 9
    assert final.json()['entity_positions']['target'] == end
    assert decision.await_count == 1
    assert (await client.post(url+'/ai-turn', headers=headers, json=body)).json() == final.json()
    await db_session.refresh(session)
    assert session.game_state['enemies'][0]['hp_current'] == 91


async def test_enemy_ai_objective_failure_transfers_active_npc_without_premature_return(client, db_session, maneuver_battle,
        combat_server_dice, monkeypatch):
    session, combat, hero, actor, headers, *_ = maneuver_battle
    url, _, decision = await setup_ai(db_session, maneuver_battle, monkeypatch, None)
    hero.level, hero.hp_current, actor.hp_current = 1, 1, 0
    hero.derived = {**calc_derived('Fighter', 1, hero.ability_scores), 'hp_max': 10, 'ac': 10}
    hero.class_resources, hero.known_spells = {}, []
    combat.current_turn_index = 1
    decision.return_value = {'action_type': 'attack', 'target_id': hero.id, '_planned': True}
    source = {**session.game_state['enemies'][0], 'concentration': 'Banishment'}
    passenger = {'id': 'passenger', 'name': 'Returned NPC', 'hp_current': 30,
        'derived': {'hp_max': 30, 'ac': 12}, 'conditions': [], 'class_resources': {'native_plane': 'astral'}}
    session.game_state = {**session.game_state, 'enemies': [source, passenger]}
    combat.entity_positions = {**combat.entity_positions, passenger['id']: {'x': 10, 'y': 8}}
    combat.round_number = 2
    combat.grid_data = {'10_8': {'type': 'hazard', 'damage_dice': '1d6', 'damage_type': 'fire'},
        '_authored_objective': {'scene_id': 'enemy-return-objective', 'participant_ids': [hero.id],
            'definition': {'id': 'reach', 'title': '抵达出口', 'kind': 'reach_zone',
                'cells': [{'x': 19, 'y': 11}], 'deadline_round': 1, 'resolution': 'automatic'}}}
    await begin_banishment(db_session, session=session, combat=combat, caster_id='target',
        target_ids=[passenger['id']], spell_level=4, cast_id='enemy-end-return')
    await db_session.commit()
    body = {'combat_id': str(combat.id), 'expected_turn_token': turn_token(combat)}
    combat_server_dice(d20=[15], damage=[5])
    done = await client.post(url+'/ai-turn', headers=headers, json=body)
    assert done.status_code == 200 and done.json()['outcome'] == 'objective_failed', done.text
    assert not done.json().get('banishment_return')
    assert (await client.post(url+'/ai-turn', headers=headers, json=body)).json() == done.json()
    await db_session.refresh(session)
    assert not session.combat_active
    assert session.game_state['last_encounter_result']['reason'] == 'deadline'
    await db_session.refresh(hero)
    assert hero.hp_current == 0 and hero.death_saves['failures'] == 0
    from services.banishment_continuation_service import records
    row, = records(session)['casts'].values()
    assert row['phase'] == 'active' and row['clock']['remaining_rounds'] == 9
    assert row['cast']['targets'][passenger['id']]['status'] == 'active'
    assert row['arena']['grid_data']['10_8']['damage_dice'] == '1d6'
    assert records(session)['actors'][passenger['id']]['actor']['hp_current'] == 30
    assert next(e for e in session.game_state['enemies'] if e['id'] == passenger['id'])['hp_current'] == 30
