"""Prove an active weapon hit keeps its original dice across Laughter save choices."""
from copy import deepcopy
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from api.auth import create_token
from models import GameLog, SessionMember, User
from services.character_control_service import set_character_control
from services.combat_concentration_effect_service import track_concentration_condition
from services.combat_turn_state_service import get_turn_state
from services.dnd_rules import calc_derived
from tests.integration.test_active_concentration import decision
from tests.integration.test_authoritative_combat_spells import spell_battle  # noqa: F401
from tests.integration.test_burning_hands_147_acceptance import dice_spy
from tests.integration.test_hideous_laughter_414 import post, setup_laughter
from tests.integration.test_laughter_damage_save_choices import BARDIC, INDOMITABLE
from tests.integration.test_mending_targets import companion
from tests.integration.test_slow_ai_spell_delay import turn

pytestmark = pytest.mark.integration


@pytest.mark.parametrize('case', ['bardic', 'both', 'decline', 'replaced', 'lost_response', 'natural_success', 'immune'])
async def test_weapon_damage_save_choices_recover_the_paid_attack(
        client, db_session, spell_battle, combat_server_dice, monkeypatch, sample_user, case):
    session, caster, combat, host, laughter = await setup_laughter(db_session, spell_battle, 10)
    caster.level = 5
    caster.ability_scores = {**caster.ability_scores, 'int': 18}
    caster.derived = calc_derived('Wizard', 5, caster.ability_scores)
    attacker, ward = [await companion(db_session, session, caster) for _ in range(2)]
    guest = User(id=str(uuid4()), username='weapon-save-guest', password_hash='test-only')
    db_session.add(guest)
    attacker.user_id, attacker.char_class = sample_user.id, 'Fighter'
    attacker.equipment = {'weapons': [{'name': 'Longsword', 'equipped': True}]}
    attacker.ability_scores = {**attacker.ability_scores, 'str': 14}
    attacker.derived = calc_derived('Fighter', attacker.level, attacker.ability_scores)
    ward.user_id, ward.is_player, ward.char_class, ward.level, ward.hp_current = guest.id, True, 'Fighter', 9, 40
    ward.ability_scores = {**ward.ability_scores, 'int': 10, 'wis': 10}
    ward.proficient_saves = []
    ward.derived = {'hp_max': 40, 'ac': 12, 'speed': 30, 'saving_throws': {'wis': 0}}
    if case == 'immune':
        ward.derived = {**ward.derived, 'immunities': ['slashing']}
    ward.conditions, ward.class_resources = ['poisoned'], {'indomitable_remaining': 0}
    session.is_multiplayer, session.host_user_id, session.room_code = True, sample_user.id, 'L490'
    session.game_state = {**session.game_state, 'companion_ids': [attacker.id, ward.id],
        'multiplayer': {'game_started': True, 'current_speaker_user_id': sample_user.id}}
    for actor, user, role in [(caster, sample_user, 'host'), (ward, guest, 'player')]:
        db_session.add(SessionMember(session_id=session.id, user_id=user.id, character_id=actor.id, role=role))
    for actor, user in [(caster, sample_user), (attacker, sample_user), (ward, guest)]:
        set_character_control(session, actor, user_id=user.id)
    source_turn, enemy_turn = combat.turn_order
    party_turns = [{'character_id': actor.id, 'name': actor.name, 'is_player': True} for actor in (attacker, ward)]
    combat.turn_order = [source_turn, *party_turns, enemy_turn]
    combat.entity_positions = {**combat.entity_positions, 'target': {'x': 2, 'y': 2},
        attacker.id: {'x': 5, 'y': 6}, ward.id: {'x': 6, 'y': 6}}
    await db_session.commit()

    owner = {'Authorization': f'Bearer {create_token(guest.id, guest.username)}'}
    url = f'/game/combat/{session.id}'
    for module in ('attack_rolls', 'spell_rolls'):
        monkeypatch.setattr(f'api.combat.{module}.narrate_action', AsyncMock(return_value=None))
    pair = {'bardic': [12, 9], 'natural_success': [18, 5], 'immune': []}.get(case, [7, 5])
    combat_server_dice(d20=[2, 16, 11, *pair, 19], damage=[4, 4])
    dice = dice_spy(monkeypatch)

    await post(client, session, host, 'spell', {**laughter, 'target_ids': [ward.id]})
    await db_session.refresh(ward)
    assert set(ward.conditions) == {'poisoned', 'prone', 'incapacitated'}
    uses_bardic = case in {'bardic', 'both', 'replaced'}
    ward.class_resources = {**ward.class_resources, 'indomitable_remaining': int(case != 'bardic')}
    if uses_bardic:
        ward.class_resources = {**ward.class_resources,
            'bardic_inspiration': {'die': 'd6', 'uses_remaining': 1, 'source_character_id': attacker.id}}
    await db_session.commit()
    await post(client, session, host, 'end-turn', {**turn(combat), 'request_id': str(uuid4())})
    await db_session.refresh(combat)
    hit = {**turn(combat), 'request_id': str(uuid4()), 'entity_id': attacker.id,
        'target_id': ward.id, 'action_type': 'melee'}
    attack = await post(client, session, host, 'attack-roll', hit)
    assert attack['hit']
    damage = {'pending_attack_id': attack['pending_attack_id']}
    waiting = await post(client, session, host, 'damage-roll', damage)
    assert waiting['total_damage'] == (0 if case == 'immune' else 6)
    assert not waiting.get('reaction_prompt')
    assert await post(client, session, host, 'damage-roll', damage) == waiting
    expected_wait = case not in {'immune', 'natural_success'}
    assert waiting['pending_save'] == waiting['pending_after_damage'] == expected_wait
    assert not waiting['pending_concentration']
    await db_session.refresh(ward)
    paid_hp = ward.hp_current
    assert paid_hp == 40 - waiting['total_damage']
    refs = [20, 20, 20, 8, *[20 for _ in pair]]
    assert [call.args[1] for call in dice.call_args_list] == refs

    async def saved_prompt(key):
        for viewer in (host, owner):
            snapshot = await client.get(url, headers=viewer)
            assert snapshot.status_code == 200
            assert all(name not in snapshot.text for name in (
                'control_save_pending', 'control_save_phase', 'pending_active_aftermath', '_condition_save_source'))
            prompt = snapshot.json()['turn_states'][ward.id].get(key)
            if viewer == host:
                assert not prompt
            else:
                assert prompt['damage_applied'] and prompt['applied_damage'] == 6
                assert 'continuation' not in prompt
        return prompt

    requests = []

    async def choose(prompt, choice, **extras):
        command = {**decision(ward, combat, prompt, choice), **extras}
        await post(client, session, host, 'reaction', command, status=403)
        await post(client, session, owner, 'reaction', {**command, 'target_id': attacker.id}, status=409)
        if case == 'lost_response':
            commit = AsyncSession.commit

            async def lose_response(db):
                await commit(db)
                raise RuntimeError('weapon save response lost')

            with monkeypatch.context() as fault:
                fault.setattr(AsyncSession, 'commit', lose_response)
                with pytest.raises(RuntimeError, match='weapon save response lost'):
                    await client.post(url+'/reaction', headers=owner, json=command)
        done = await post(client, session, owner, 'reaction', command)
        assert not done['pending_concentration']
        assert done['reaction_effect']['type'] == 'condition_damage_save_choice'
        requests.append((command, deepcopy(done['reaction_effect'])))
        return done

    if expected_wait:
        await post(client, session, host, 'end-turn', {**turn(combat), 'request_id': str(uuid4())}, status=409)
    if uses_bardic:
        prompt = await saved_prompt(BARDIC)
        assert 'save_result' not in prompt and 'save_dc' not in prompt
        if case == 'replaced':
            metadata = deepcopy(ward.condition_durations['incapacitated'])
            track_concentration_condition(ward, 'incapacitated', caster_id=caster.id,
                spell_name=metadata['spell_name'], condition_preexisting=False, previous_duration=metadata,
                had_previous_duration=True, duration_value=metadata, source_control_save=metadata, shared_time=True)
            await db_session.commit()
        done = await choose(prompt, 'bardic_spell_save')
        if case != 'replaced':
            refs.append(6)
    if case in {'both', 'decline', 'lost_response'}:
        prompt = await saved_prompt(INDOMITABLE)
        assert prompt['save_result']['advantage']
        assert {option['indomitable_die'] for option in prompt['options']} == {'used', 'other'}
        if case == 'decline':
            done = await choose(prompt, 'decline')
        else:
            done = await choose(prompt, 'indomitable', indomitable_die='other')
            refs.append(20)

    final = await post(client, session, host, 'damage-roll', damage)
    assert final == await post(client, session, host, 'damage-roll', damage)
    assert final['damage_rolls'] == waiting['damage_rolls'] and final['total_damage'] == waiting['total_damage']
    assert not final['pending_save'] and not final['pending_after_damage']
    ended = case not in {'decline', 'replaced', 'immune'}
    event = final['target_state'].get('condition_damage_save')
    if case == 'immune':
        assert event is None
    else:
        assert event['save']['advantage']
        assert event['damage'] == 6 and event['ended'] == ended
        if case == 'replaced':
            assert event['source_status'] == 'unavailable'
        if case in {'bardic', 'both'}:
            assert event['save']['bardic_inspiration']['roll'] == 4
    if requests:
        assert not done['pending_after_damage']
        assert done['target_state']['condition_damage_save'] == event
    for command, effect in requests:
        replay = await post(client, session, owner, 'reaction', command)
        assert replay['reaction_effect'] == effect and not replay['pending_after_damage']
        await post(client, session, host, 'reaction', command, status=403)
    for actor in (ward, caster, combat):
        await db_session.refresh(actor)
    assert ward.hp_current == paid_hp and bool(caster.concentration) != ended
    assert set(ward.conditions) == ({'poisoned', 'prone'} if ended else {'poisoned', 'prone', 'incapacitated'})
    assert not get_turn_state(combat, ward.id).get('reaction_used')
    assert ward.class_resources['indomitable_remaining'] == int(case not in {'bardic', 'both', 'lost_response'})
    if uses_bardic:
        assert ward.class_resources['bardic_inspiration']['uses_remaining'] == int(case == 'replaced')
    assert [call.args[1] for call in dice.call_args_list] == refs
    logs = list((await db_session.scalars(select(GameLog).where(GameLog.session_id == session.id))).all())
    assert sum((log.dice_result or {}).get('type') == 'condition_damage_save' for log in logs) == int(case != 'immune')
