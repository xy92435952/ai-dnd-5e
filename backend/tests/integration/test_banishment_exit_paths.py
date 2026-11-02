"""Actual action coordinators must hand off a living cast when combat ends."""
from copy import deepcopy
import json
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from sqlalchemy import select

from models import Character, CombatState
from services.banishment_continuation_service import records
from services.combat_banishment_service import begin_banishment
from services.long_casting_clock_service import enter_combat_clock, world_tick
from tests.integration.test_fighter_advanced_endpoints import fighter_battle  # noqa: F401

pytestmark = pytest.mark.integration


async def prepare(db, battle, *, mode, native='astral'):
    session, hero, combat, _ = battle
    foe = deepcopy(session.game_state['enemies'][0])
    foe['hp_current'] = 1 if mode != 'special' else 1000
    away = {'id': 'away', 'name': 'Absent sentinel', 'hp_current': 100,
        'derived': {'hp_max': 100, 'ac': 10}, 'conditions': [],
        'class_resources': {'native_plane': native}}
    session.current_scene = 'Mine entrance'
    session.game_state = {**session.game_state, 'enemies': [foe, away],
        'location_graph': {'current_location_id': 'mine', 'nodes': [], 'edges': []}}
    combat.entity_positions = {**combat.entity_positions, 'away': {'x': 7, 'y': 5}}
    caster, actor = hero.id, hero.id
    hero.concentration = 'Banishment'
    if mode in {'attack', 'spell', 'offhand', 'natural'}:
        # A living banished enemy is intentionally not a kill-all victory.
        # Use a banished party member while the last present enemy is defeated.
        absent = Character(id='away', session_id=session.id, user_id=None, is_player=False,
            name='Absent ally', race='Human', char_class='Fighter', level=1,
            ability_scores=deepcopy(hero.ability_scores), derived={'hp_max': 100, 'ac': 10},
            hp_current=100, class_resources={'native_plane': native}, conditions=[], condition_durations={})
        db.add(absent)
        session.game_state = {**session.game_state, 'enemies': [foe], 'companion_ids': ['away']}
    if mode in {'attack', 'spell'}:
        companion = Character(id=str(uuid4()), session_id=session.id, user_id=None, is_player=False,
            name='Exit guard', race='Human', char_class='Fighter', level=1,
            ability_scores=deepcopy(hero.ability_scores), derived=deepcopy(hero.derived),
            hp_current=30, equipment=deepcopy(hero.equipment), class_resources={},
            conditions=[], condition_durations={})
        db.add(companion)
        if mode == 'spell':
            from services.dnd_rules import calc_derived
            companion.char_class, companion.level = 'Wizard', 3
            companion.derived = calc_derived('Wizard', 3, companion.ability_scores)
            companion.known_spells = ['Magic Missile']
            companion.prepared_spells = ['Magic Missile']
            companion.spell_slots = {'1st': 1}
            companion.equipment = {}
        session.game_state = {**session.game_state, 'companion_ids': ['away', companion.id]}
        combat.turn_order = [{'character_id': companion.id, 'name': companion.name,
            'is_player': False, 'is_enemy': False}, *combat.turn_order]
        combat.entity_positions = {**combat.entity_positions, companion.id: {'x': 6, 'y': 4}}
        actor = companion.id
    elif mode == 'special':
        hero.concentration, hero.hp_current = None, 1
        hero.derived = {**hero.derived, 'hp_max': 1}
        foe['concentration'] = 'Banishment'
        foe['recharge_abilities'] = [{'name': 'Fire pulse', 'recharge': '5-6',
            'damage_dice': '1d6', 'damage_type': 'fire', 'available': True,
            'reach_or_range': '30 ft', 'max_targets': 1}]
        session.game_state = {**session.game_state, 'enemies': [foe, away]}
        combat.turn_order = [combat.turn_order[1], combat.turn_order[0]]
        combat.grid_data = {'_authored_objective': {'definition': {
            'id': 'escape', 'title': 'Leave the mine', 'kind': 'reach_zone',
            'resolution': 'automatic', 'cells': [{'x': 0, 'y': 0}]},
            'participant_ids': [hero.id], 'scene_id': 'mine'}}
        caster = actor = 'target'
    elif mode == 'offhand':
        hero.equipment = {'weapons': [
            {'name': 'Handaxe', 'damage': '1d6', 'damage_type': 'slashing',
                'equipped': True, 'type': 'simple_melee', 'properties': ['light']},
            {'name': 'Club', 'damage': '1d4', 'damage_type': 'bludgeoning',
                'equipped': True, 'type': 'simple_melee', 'properties': ['light']}]}
        # The real main attack below must leave the last present foe alive.
        foe['hp_current'] = 9
        session.game_state = {**session.game_state, 'enemies': [foe]}
    await db.commit()
    await begin_banishment(db, session=session, combat=combat, caster_id=caster,
        target_ids=['away'], spell_level=4, cast_id='exit-path')
    enter_combat_clock(session, combat)
    if mode == 'narrative':
        combat.turn_states = {hero.id: {'action_used': True}}
    await db.commit()
    return caster, actor


async def assert_handoff(db, session, *, combat_id, caster, remaining=9):
    await db.refresh(session)
    row, = records(session)['casts'].values()
    assert not session.combat_active
    assert row['combat_id'] == combat_id and row['cast_id'] == 'exit-path'
    assert row['cast']['caster_id'] == caster and row['phase'] == 'active'
    assert row['clock'] == {'remaining_rounds': remaining, 'last_world_tick': 10 - remaining}
    assert row['cast']['targets']['away']['status'] == 'active'
    assert row['cast']['targets']['away']['origin'] == {'x': 7, 'y': 5}
    absent = await db.get(Character, 'away')
    if absent:
        await db.refresh(absent)
        assert absent.hp_current == 100
    else:
        assert records(session)['actors']['away']['actor']['hp_current'] == 100
    assert world_tick(session) == 10 - remaining
    actor = await db.get(Character, caster)
    if actor:
        await db.refresh(actor)
        assert actor.concentration == 'Banishment'
    else:
        assert records(session)['actors'][caster]['actor']['concentration'] == 'Banishment'
    return deepcopy(session.game_state)


def mock_ai(monkeypatch, mode, hero_id):
    decision = AsyncMock(return_value={'action_type': mode,
        'target_id': hero_id if mode == 'special' else 'target',
        'action_name': {'special': 'Fire pulse', 'spell': 'Magic Missile'}.get(mode, 'Longsword'),
        'spell_level': 1, 'reason': 'finish encounter'})
    monkeypatch.setattr('services.ai_combat_agent.get_ai_decision', decision)
    monkeypatch.setattr('api.combat.ai_turn_attack.narrate_batch', AsyncMock(return_value=['The final blow.']))
    monkeypatch.setattr('api.combat.ai_turn_spell.narrate_action', AsyncMock(return_value='The final spell.'))
    return decision


@pytest.mark.parametrize('mode', ['attack', 'spell', 'special'])
@pytest.mark.parametrize('native', ['material', 'astral'])
async def test_real_ai_exit_keeps_cast_and_replays_without_second_turn(
        client, db_session, fighter_battle, monkeypatch, mode, native):
    session, hero, combat, headers = fighter_battle
    caster, actor = await prepare(db_session, fighter_battle, mode=mode, native=native)
    decision = mock_ai(monkeypatch, mode, hero.id)
    body = {'combat_id': combat.id, 'expected_turn_token': f'1:0:{actor}'}
    url = f'/game/combat/{session.id}/ai-turn'
    first = await client.post(url, headers=headers, json=body)
    assert first.status_code == 200 and first.json()['combat_over'], first.text
    assert first.json()['outcome'] == ('objective_failed' if mode == 'special' else 'victory')
    assert decision.await_count == 1
    before = await assert_handoff(db_session, session, combat_id=body['combat_id'], caster=caster)
    assert await db_session.scalar(select(CombatState).where(CombatState.session_id == session.id)) is None
    replay = await client.post(url, headers=headers, json=body)
    assert replay.status_code == 200 and replay.json() == first.json(), replay.text
    await db_session.refresh(session)
    assert session.game_state == before and decision.await_count == 1
    if mode == 'spell':
        companion = await db_session.get(Character, actor)
        await db_session.refresh(companion)
        assert companion.spell_slots['1st'] == 0


@pytest.mark.parametrize('mode', ['attack', 'spell', 'special'])
@pytest.mark.parametrize('after_commit', [False, True])
async def test_ai_exit_commit_fault_recovers_damage_clock_and_receipt_together(
        client, db_session, fighter_battle, monkeypatch, mode, after_commit):
    import api.combat.ai_turn as route
    session, hero, combat, headers = fighter_battle
    caster, actor = await prepare(db_session, fighter_battle, mode=mode)
    decision = mock_ai(monkeypatch, mode, hero.id)
    body = {'combat_id': combat.id, 'expected_turn_token': f'1:0:{actor}'}
    url = f'/game/combat/{session.id}/ai-turn'
    original = route.commit_revisioned
    async def fault(db, save, **kwargs):
        if after_commit:
            await original(db, save, **kwargs)
        raise RuntimeError('AI exit response interrupted')
    monkeypatch.setattr(route, 'commit_revisioned', fault)
    with pytest.raises(RuntimeError, match='AI exit response interrupted'):
        await client.post(url, headers=headers, json=body)
    monkeypatch.setattr(route, 'commit_revisioned', original)
    await db_session.refresh(session)
    await db_session.refresh(hero)
    assert bool(records(session)['casts']) is after_commit
    assert world_tick(session) == int(after_commit)
    assert session.combat_active is (not after_commit)
    if mode == 'special':
        assert hero.hp_current == (0 if after_commit else 1)
    else:
        assert hero.hp_current > 0
    target = next(e for e in session.game_state['enemies'] if e['id'] == 'target')
    if mode in {'attack', 'spell'}:
        assert target['hp_current'] == (0 if after_commit else 1)
    if mode == 'spell':
        companion = await db_session.get(Character, actor)
        await db_session.refresh(companion)
        assert companion.spell_slots['1st'] == (0 if after_commit else 1)
    result = await client.post(url, headers=headers, json=body)
    assert result.status_code == 200 and result.json()['combat_over'], result.text
    before = await assert_handoff(db_session, session, combat_id=body['combat_id'], caster=caster)
    assert (await client.post(url, headers=headers, json=body)).json() == result.json()
    await db_session.refresh(session)
    assert session.game_state == before
    assert decision.await_count == (1 if after_commit else 2)
    if mode == 'spell':
        await db_session.refresh(companion)
        assert companion.spell_slots['1st'] == 0


@pytest.mark.parametrize('mode', ['attack', 'special'])
async def test_ai_exit_replay_uses_current_driver_and_character_controller(
        client, db_session, fighter_battle, monkeypatch, mode):
    from api.auth import create_token
    from models import User, SessionMember
    from services.character_control_service import set_character_control
    session, hero, combat, headers = fighter_battle
    _, actor = await prepare(db_session, fighter_battle, mode=mode)
    decision = mock_ai(monkeypatch, mode, hero.id)
    guest = User(id=str(uuid4()), username='exit-driver', password_hash='unused')
    db_session.add(guest)
    session.is_multiplayer, session.host_user_id = True, session.user_id
    db_session.add_all([SessionMember(session_id=session.id, user_id=session.user_id,
        character_id=hero.id, role='host'), SessionMember(session_id=session.id, user_id=guest.id, role='player')])
    await db_session.commit()
    auth = {'Authorization': f'Bearer {create_token(guest.id, guest.username)}'}
    body = {'combat_id': combat.id, 'expected_turn_token': f'1:0:{actor}'}
    url = f'/game/combat/{session.id}/ai-turn'
    first = await client.post(url, headers=headers, json=body)
    assert first.status_code == 200 and first.json()['combat_over'], first.text
    assert (await client.post(url, headers=auth, json=body)).status_code == 403
    await db_session.refresh(session)
    session.host_user_id = guest.id
    await db_session.commit()
    assert (await client.post(url, headers=headers, json=body)).status_code == 403
    current = await client.post(url, headers=auth, json=body)
    assert current.status_code == 200 and current.json()['combat_over'], current.text
    if mode == 'attack':
        companion = await db_session.get(Character, actor)
        set_character_control(session, companion, user_id=session.user_id)
        await db_session.commit()
        # Driver authority cannot recover a character now held by someone else.
        assert (await client.post(url, headers=auth, json=body)).status_code == 403
    assert decision.await_count == 1
    snapshot = await client.get(f'/game/sessions/{session.id}', headers=auth)
    assert snapshot.status_code == 200 and 'ai-exit:' not in snapshot.text


@pytest.mark.parametrize('expired', [False, True])
async def test_old_ai_exit_receipt_cannot_replace_new_encounter_or_reexecute_when_expired(
        client, db_session, fighter_battle, monkeypatch, expired):
    from services.combat_ai_exit_receipt_service import identity
    from services.gameplay_domain import read_gameplay_state, write_gameplay_state
    session, hero, combat, headers = fighter_battle
    _, actor = await prepare(db_session, fighter_battle, mode='attack')
    decision = mock_ai(monkeypatch, 'attack', hero.id)
    body = {'combat_id': combat.id, 'expected_turn_token': f'1:0:{actor}'}
    url = f'/game/combat/{session.id}/ai-turn'
    first = await client.post(url, headers=headers, json=body)
    assert first.status_code == 200 and first.json()['combat_over'], first.text
    await db_session.refresh(session)
    replacement = CombatState(session_id=session.id, round_number=1, current_turn_index=0,
        turn_order=[{'character_id': hero.id, 'name': hero.name, 'is_player': True}],
        turn_states={}, entity_positions={hero.id: {'x': 1, 'y': 1}}, grid_data={})
    db_session.add(replacement)
    session.combat_active = True
    if expired:
        state = read_gameplay_state(session)
        state.adjudication.combat_commands[identity(body['combat_id'], body['expected_turn_token'])].response = None
        write_gameplay_state(session, state)
    await db_session.commit()
    before = deepcopy(session.game_state)
    replay = await client.post(url, headers=headers, json=body)
    assert replay.status_code == (409 if expired else 200), replay.text
    if not expired:
        assert replay.json() == first.json()
    await db_session.refresh(session)
    await db_session.refresh(replacement)
    assert session.game_state == before and session.combat_active
    assert replacement.entity_positions == {hero.id: {'x': 1, 'y': 1}}
    assert decision.await_count == 1


@pytest.mark.parametrize('native', ['material', 'astral'])
async def test_natural_language_http_final_attack_replays_without_reparsing(
        client, db_session, fighter_battle, monkeypatch, native):
    session, hero, combat, headers = fighter_battle
    caster, _ = await prepare(db_session, fighter_battle, mode='natural', native=native)
    parser = AsyncMock(return_value={'actions': [{'type': 'attack', 'target_id': 'target'}],
        'narrative_hint': 'final strike', '_fallback': False})
    monkeypatch.setattr('services.action_parser.parse_combat_action', parser)
    monkeypatch.setattr('services.input_guard.classify_player_input', AsyncMock(return_value={
        'verdict': 'in_game', 'reason': 'test', 'refusal': ''}))
    body = {'session_id': session.id, 'character_id': hero.id, 'action_text': 'I strike the last guard.',
        'idempotency_key': str(uuid4()), 'combat_id': combat.id, 'expected_turn_token': f'1:0:{hero.id}'}
    first = await client.post('/game/action', headers=headers, json=body)
    assert first.status_code == 200 and first.json()['combat_ended'], first.text
    before = await assert_handoff(db_session, session, combat_id=body['combat_id'], caster=caster)
    replay = await client.post('/game/action', headers=headers, json=body)
    assert replay.status_code == 200 and replay.json() == first.json(), replay.text
    await db_session.refresh(session)
    assert session.game_state == before and parser.await_count == 1


@pytest.mark.parametrize('native', ['material', 'astral'])
async def test_public_offhand_exit_retains_cast_and_single_bonus_cost(
        client, db_session, fighter_battle, native):
    session, hero, combat, headers = fighter_battle
    caster, _ = await prepare(db_session, fighter_battle, mode='offhand', native=native)
    body = {'combat_id': combat.id, 'expected_turn_token': f'1:0:{hero.id}',
        'entity_id': hero.id, 'target_id': 'target', 'request_id': str(uuid4()), 'action_text': 'attack'}
    url = f'/game/combat/{session.id}/action'
    main = await client.post(url, headers=headers, json={**body, 'weapon_name': 'Handaxe'})
    assert main.status_code == 200 and not main.json()['combat_over'], main.text
    body.update(request_id=str(uuid4()), is_offhand=True)
    first = await client.post(url, headers=headers, json=body)
    assert first.status_code == 200 and first.json()['combat_over'], first.text
    assert first.json()['turn_state']['bonus_action_used'] is True
    before = await assert_handoff(db_session, session, combat_id=body['combat_id'], caster=caster)
    replay = await client.post(url, headers=headers, json=body)
    assert replay.status_code == 200 and replay.json() == first.json(), replay.text
    await db_session.refresh(session)
    assert session.game_state == before


@pytest.mark.parametrize('native', ['material', 'astral'])
async def test_narrative_coordinator_exit_keeps_world_source(
        db_session, fighter_battle, sample_module, sample_user, monkeypatch, native):
    from services.game_exploration_service import execute_exploration_action
    session, hero, combat, _ = fighter_battle
    caster, _ = await prepare(db_session, fighter_battle, mode='narrative', native=native)
    dm = AsyncMock(return_value={'success': True, 'result': json.dumps({
        'action_type': 'combat_end', 'narrative': 'The guard accepts a truce.',
        'state_delta': {'combat_end': True, 'combat_end_result': 'truce'},
        'needs_check': {'required': False}, 'player_choices': [], 'companion_reactions': ''})})
    monkeypatch.setattr('services.langgraph_client.langgraph_client.call_dm_agent', dm)
    answer = await execute_exploration_action(db=db_session, session=session, module=sample_module,
        characters=[hero], actor=hero, actor_user_id=sample_user.id,
        action_text='I accept the truce.', combat_state=combat)
    assert answer['combat_ended'] and answer['combat_end_result'] == 'truce'
    assert dm.await_count == 1
    await assert_handoff(db_session, session, combat_id=combat.id, caster=caster)
    # This legacy coordinator retains a closed CombatState. It cannot own time.
    from services.long_casting_clock_service import leave_combat_clock
    before = deepcopy(session.game_state)
    assert await leave_combat_clock(db_session, session, combat) == 0
    assert session.game_state == before
