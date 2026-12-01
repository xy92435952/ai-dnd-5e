"""Paid Magic Missile darts can pause for the damaged player’s control save."""
from copy import deepcopy
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from sqlalchemy import select

from api.auth import create_token
from models import GameLog, SessionMember, User
from services.character_control_service import set_character_control
from services.combat_concentration_effect_service import track_concentration_condition
from services.combat_turn_state_service import get_turn_state
from services.dnd_rules import calc_derived
from tests.integration.test_authoritative_combat_spells import spell_battle  # noqa: F401
from tests.integration.test_burning_hands_147_acceptance import dice_spy
from tests.integration.test_hideous_laughter_414 import post, setup_laughter
from tests.integration.test_mending_targets import companion
from tests.integration.test_slow_ai_spell_delay import turn

pytestmark = pytest.mark.integration
BARDIC = 'pending_bardic_spell_save_reaction'
INDOMITABLE = 'pending_indomitable'


@pytest.mark.parametrize('case', ['bardic', 'both', 'decline', 'replaced', 'lost_response', 'ai_parent', 'ready_parent'])
async def test_repeat_save_choices_keep_original_missile_damage_and_dice(
        client, db_session, spell_battle, combat_server_dice, monkeypatch, sample_user, case):
    session, source, combat, host, laughter = await setup_laughter(db_session, spell_battle, 10)
    source.level = 5
    source.ability_scores = {**source.ability_scores, 'int': 18}
    source.derived = calc_derived('Wizard', 5, source.ability_scores)
    attacker, ward = [await companion(db_session, session, source) for _ in range(2)]
    guest = User(id=str(uuid4()), username='laughter-damage-guest', password_hash='test-only')
    db_session.add(guest)
    attacker.user_id, attacker.char_class = sample_user.id, 'Wizard'
    attacker.known_spells = attacker.prepared_spells = ['Magic Missile']
    attacker.spell_slots, attacker.equipment = {'1st': 2}, {'gear': ['Component Pouch']}
    ward.user_id, ward.is_player, ward.name, ward.level, ward.hp_current = guest.id, True, '受伤战士', 9, 40
    ward.ability_scores = {**ward.ability_scores, 'int': 10, 'wis': 10}
    ward.proficient_saves = []
    ward.derived = {'hp_max': 40, 'ac': 12, 'speed': 30, 'saving_throws': {'wis': 0}}
    ward.conditions, ward.class_resources = ['poisoned'], {'indomitable_remaining': 0}
    session.is_multiplayer, session.host_user_id, session.room_code = True, sample_user.id, 'L489'
    session.game_state = {**session.game_state, 'companion_ids': [attacker.id, ward.id],
        'multiplayer': {'game_started': True, 'current_speaker_user_id': sample_user.id}}
    for actor, user, role in [(source, sample_user, 'host'), (ward, guest, 'player')]:
        db_session.add(SessionMember(session_id=session.id, user_id=user.id, character_id=actor.id, role=role))
    set_character_control(session, source, user_id=sample_user.id)
    set_character_control(session, attacker, user_id=sample_user.id)
    set_character_control(session, ward, user_id=guest.id)
    party_order = [{'character_id': actor.id, 'name': actor.name, 'is_player': True} for actor in (attacker, ward)]
    source_turn, enemy_turn = combat.turn_order
    combat.turn_order = ([source_turn, enemy_turn, *party_order] if case == 'ai_parent'
        else [source_turn, *party_order, enemy_turn])
    combat.entity_positions = {**combat.entity_positions, 'target': {'x': 2, 'y': 2},
        attacker.id: {'x': 5, 'y': 6}, ward.id: {'x': 6, 'y': 6}}
    await db_session.commit()
    guest_auth = {'Authorization': f'Bearer {create_token(guest.id, guest.username)}'}
    url = f'/game/combat/{session.id}'
    monkeypatch.setattr('api.combat.spell_rolls.narrate_action', AsyncMock(return_value=None))
    after = {'bardic': [12, 9], 'both': [7, 5, 19], 'decline': [7, 8, 20, 3],
        'replaced': [7, 5]}.get(case, [8, 5, 18])
    combat_server_dice(d20=[2, *after], damage=[2, 4])
    calls = dice_spy(monkeypatch)
    await post(client, session, host, 'spell', {**laughter, 'target_ids': [ward.id]})
    await db_session.refresh(ward)
    assert set(ward.conditions) == {'incapacitated', 'poisoned', 'prone'}
    ward.class_resources = {**ward.class_resources, 'indomitable_remaining': int(case != 'bardic')}
    if case in {'bardic', 'both', 'replaced'}:
        ward.class_resources = {**ward.class_resources,
            'bardic_inspiration': {'die': 'd6', 'uses_remaining': 1, 'source_character_id': attacker.id}}
    if case in {'ai_parent', 'ready_parent'}:
        from services.combat_ready_action_service import build_ready_spell_payload

        await db_session.refresh(session)
        enemy, = deepcopy(session.game_state['enemies'])
        enemy.update(char_class='Wizard', level=5, known_spells=['Magic Missile'], prepared_spells=['Magic Missile'],
            spell_slots={'1st': 1}, equipment={'gear': ['Component Pouch']})
        if case == 'ready_parent':
            ready = build_ready_spell_payload(actor_id='target', actor_name=enemy['name'], target_id=attacker.id,
                target_name=attacker.name, spell_name='魔法飞弹', spell_level=1, slot_already_consumed=True)
            ready['_release_target_ids'] = [ward.id] * 3
            enemy['concentration'] = ready['concentration_spell_name']
            combat.turn_states = {**combat.turn_states, 'target': {'ready_action': ready, 'action_used': True}}
        session.game_state = {**session.game_state, 'enemies': [enemy]}
    await db_session.commit()
    await post(client, session, host, 'end-turn', {**turn(combat), 'request_id': str(uuid4())})
    await db_session.refresh(combat)

    if case == 'ai_parent':
        decision = AsyncMock(return_value={'action_type': 'spell', 'action_name': 'Magic Missile',
            'target_id': ward.id, 'spell_level': 1, '_planned': True})
        monkeypatch.setattr('services.ai_combat_agent.get_ai_decision', decision)
        monkeypatch.setattr('api.combat.ai_turn_spell.narrate_action', AsyncMock(return_value=None))
        endpoint, missile = 'ai-turn', turn(combat)
    elif case == 'ready_parent':
        endpoint, missile = 'move', {**turn(combat), 'request_id': str(uuid4()), 'entity_id': attacker.id, 'to_x': 4, 'to_y': 6}
    else:
        endpoint = 'spell'
        missile = {**turn(combat), 'caster_id': attacker.id, 'spell_name': 'Magic Missile', 'spell_level': 1,
            'target_ids': [ward.id], 'request_id': str(uuid4())}
    waiting = await post(client, session, host, endpoint, missile)
    if case == 'ready_parent':
        assert waiting['pending_movement'], waiting
    else:
        assert waiting['pending_save'] and waiting['pending_after_damage'] and not waiting.get('pending_concentration'), waiting
    assert not waiting.get('reaction_prompt')
    await db_session.refresh(ward)
    assert ward.hp_current == 31 and 'incapacitated' in ward.conditions
    assert [call.args[1] for call in calls.call_args_list] == [20, 4, 20, 20]
    if case == 'ai_parent':
        replay_wait = await post(client, session, host, endpoint, missile)
        assert replay_wait['pending_after_damage'] and replay_wait['damage'] == 9
        assert decision.await_count == 1
        assert [call.args[1] for call in calls.call_args_list] == [20, 4, 20, 20]

    async def owner_prompt(key):
        host_view = await client.get(url, headers=host)
        assert not host_view.json()['turn_states'][ward.id].get(key)
        owner_view = await client.get(url, headers=guest_auth)
        pending = owner_view.json()['turn_states'][ward.id][key]
        for view in (host_view, owner_view):
            assert all(field not in view.text for field in ('_condition_save_source', 'control_save_phase', 'control_save_pending'))
        assert 'continuation' not in pending
        assert pending['damage_applied'] and pending['applied_damage'] == 3
        return pending

    choices = []

    async def choose(prompt, kind, die=None):
        request = {'character_id': ward.id, 'target_id': ward.id, 'combat_id': combat.id,
            'pending_reaction_id': prompt['pending_reaction_id'], 'reaction_type': kind}
        if die:
            request['indomitable_die'] = die
        unauthorized = await client.post(url+'/reaction', headers=host, json=request)
        assert unauthorized.status_code == 403, unauthorized.text
        if case == 'bardic':
            calls_before = len(calls.call_args_list)
            forged = await client.post(url+'/reaction', headers=guest_auth,
                json={**request, 'bardic_inspiration_roll': 6})
            assert forged.status_code == 422 and len(calls.call_args_list) == calls_before
            locked = await client.post(url+'/end-turn', headers=host,
                json={**turn(combat), 'request_id': str(uuid4())})
            assert locked.status_code == 409
        if case == 'lost_response':
            from sqlalchemy.ext.asyncio import AsyncSession

            commit = AsyncSession.commit

            async def lose_response(db):
                await commit(db)
                raise RuntimeError('missile aftermath response lost')

            with monkeypatch.context() as fault:
                fault.setattr(AsyncSession, 'commit', lose_response)
                with pytest.raises(RuntimeError, match='missile aftermath response lost'):
                    await client.post(url+'/reaction', headers=guest_auth, json=request)
        response = await client.post(url+'/reaction', headers=guest_auth, json=request)
        assert response.status_code == 200, response.text
        choices.append((request, response.json()))
        return response.json()

    if case in {'bardic', 'both', 'replaced'}:
        prompt = await owner_prompt(BARDIC)
        assert 'save_result' not in prompt and 'save_dc' not in prompt
        if case == 'replaced':
            metadata = deepcopy(ward.condition_durations['incapacitated'])
            track_concentration_condition(ward, 'incapacitated', caster_id=source.id,
                spell_name=metadata['spell_name'], condition_preexisting=False, previous_duration=metadata,
                had_previous_duration=True, duration_value=metadata, source_control_save=metadata, shared_time=True)
            await db_session.commit()
        done = await choose(prompt, 'bardic_spell_save')
    if case in {'both', 'decline', 'lost_response', 'ai_parent', 'ready_parent'}:
        prompt = await owner_prompt(INDOMITABLE)
        assert {option['indomitable_die'] for option in prompt['options']} == {'used', 'other'}
        assert prompt['save_result']['advantage']
        done = await choose(prompt, 'decline' if case == 'decline' else 'indomitable',
            None if case == 'decline' else 'other')
    assert not done.get('pending_save') and not done.get('pending_after_damage'), done
    final = await post(client, session, host, endpoint, missile)
    if case == 'ready_parent':
        assert not final['pending_movement']
        final, = final['ready_action_results']
    assert final['damage'] == 9 and not final.get('pending_save')
    dice = final['dice_result']['dice'] if case == 'ai_parent' else final['dice_detail']
    saves = [row.get('condition_damage_save') for row in dice['missiles']]
    assert len(saves) == 3 and saves[-1] is None
    if case == 'decline':
        assert not saves[0]['ended'] and saves[1]['ended']
    elif case == 'replaced':
        assert saves[0]['source_status'] == 'unavailable' and saves[1] is None
    else:
        assert saves[0]['ended'] and saves[1] is None
    if case in {'bardic', 'both'}:
        assert saves[0]['save']['bardic_inspiration']['roll'] == 4
    for actor in (ward, attacker, source, combat):
        await db_session.refresh(actor)
    assert ward.hp_current == 31 and attacker.spell_slots == {'1st': 2 if case in {'ai_parent', 'ready_parent'} else 1}
    if case in {'ai_parent', 'ready_parent'}:
        await db_session.refresh(session)
        enemy, = session.game_state['enemies']
        assert enemy['spell_slots'] == {'1st': int(case == 'ready_parent')}
    expected = {'poisoned', 'prone', 'incapacitated'} if case == 'replaced' else {'poisoned', 'prone'}
    assert set(ward.conditions) == expected and bool(source.concentration) == (case == 'replaced')
    if case in {'bardic', 'both', 'replaced'}:
        assert ward.class_resources['bardic_inspiration']['uses_remaining'] == int(case == 'replaced')
    assert ward.class_resources['indomitable_remaining'] == int(case in {'decline', 'replaced'})
    assert not get_turn_state(combat, ward.id).get('reaction_used')
    for request, response in choices:
        replay = await client.post(url+'/reaction', headers=guest_auth, json=request)
        assert replay.status_code == 200, replay.text
        assert replay.json()['reaction_effect']['save'] == response['reaction_effect']['save']
        if not response.get('pending_save'):
            assert replay.json() == response
    actual_faces = [call.args[1] for call in calls.call_args_list]
    assert actual_faces == {'bardic': [20, 4, 20, 20, 6], 'both': [20, 4, 20, 20, 6, 20],
        'decline': [20, 4, 20, 20, 20, 20], 'replaced': [20, 4, 20, 20]}.get(case, [20, 4, 20, 20, 20])
    logs = await db_session.scalars(select(GameLog).where(GameLog.session_id == session.id))
    assert sum((log.dice_result or {}).get('type') == 'condition_damage_save' for log in logs) == (2 if case == 'decline' else 1)