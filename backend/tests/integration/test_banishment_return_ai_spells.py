"""AI casts finish their original arrivals before another ray or turn."""
import asyncio
from copy import deepcopy
from uuid import uuid4

import pytest

from models import Character
from services.character_control_service import set_character_control
from services.combat_banishment_service import begin_banishment
from services.combat_death_save_service import turn_token
from services.dnd_rules import calc_derived
from tests.integration.test_authoritative_combat_spells import spell_battle  # noqa: F401
from tests.integration.test_spell_hit_shield import shield_battle  # noqa: F401
from tests.integration.test_ai_spell_hit_shield import ai_shield_battle  # noqa: F401
from tests.integration.test_indomitable_hazards import choice

pytestmark = pytest.mark.integration


async def setup(db, battle, ai_battle, *, ally=False, mode='ray'):
    session, caster, combat, headers, _, ward = battle
    decision = ai_battle[-1]
    caster.char_class, caster.subclass, caster.level, caster.hp_current = 'Wizard', None, 9, 100
    caster.derived = {**calc_derived('Wizard', 9, caster.ability_scores), 'hp_max': 100}
    caster.known_spells = caster.prepared_spells = ['Scorching Ray', 'Magic Missile']
    caster.spell_slots = {'2nd': 2, '1st': 3}
    ward.known_spells = ['Shield'] if mode == 'shield' else ['Hellish Rebuke'] if mode == 'rebuke' else []
    ward.class_resources = {}
    if mode in {'concentration', 'single_concentration'}:
        ward.char_class, ward.level = 'Fighter', 13
        ward.derived = {**calc_derived('Fighter', 13, ward.ability_scores), 'hp_max': 100}
        ward.class_resources = {'indomitable_remaining': 2}
    set_character_control(session, ward, user_id=caster.user_id)
    passenger = Character(id=str(uuid4()), session_id=session.id, user_id=caster.user_id, is_player=False,
        name='AI cast traveler', char_class='Fighter', race='Human', level=13, hp_current=60,
        ability_scores=deepcopy(ward.ability_scores), derived={'ac': 15, 'hp_max': 60, 'speed': 30},
        conditions=[], condition_durations={}, class_resources={'indomitable_remaining': 2, 'native_plane': 'astral'})
    db.add(passenger)
    session.game_state = {**session.game_state, 'companion_ids': [ward.id, passenger.id], 'enemies': [
        {**session.game_state['enemies'][0], 'known_spells': ['灼热射线', '魔法飞弹'],
            'spell_slots': {'2nd': 2, '1st': 3}, 'concentration': 'Banishment' if ally else None}]}
    set_character_control(session, passenger, user_id=caster.user_id)
    combat.entity_positions = {**combat.entity_positions, passenger.id: {'x': 7, 'y': 5}}
    combat.turn_order = [*combat.turn_order, {'character_id': passenger.id, 'name': passenger.name}]
    source = caster.id if ally else 'target'
    if ally:
        set_character_control(session, caster, user_id=None)
        combat.turn_order = sorted(combat.turn_order, key=lambda row: row['character_id'] != caster.id)
    else:
        ward.concentration = 'Banishment'
    combat.grid_data = {'7_5': {'type': 'hazard', 'label': 'Arrival fire', 'damage_dice': '1d6',
        'damage_type': 'fire', 'save_dc': 20, 'save_ability': 'dex', 'half_on_save': True}}
    await begin_banishment(db, session=session, combat=combat, caster_id='target' if ally else ward.id,
        target_ids=[passenger.id], spell_level=4, cast_id='ai-cast-return')
    single = mode.startswith('single')
    decision.return_value.update(action_name='魔法飞弹' if single else '灼热射线',
        spell_level=1 if single else 2, target_id='target' if ally else ward.id)
    if not single:
        decision.return_value['_ray_targets'] = ['target'] * 3 if ally else [ward.id, caster.id, caster.id]
    await db.commit()
    return passenger, source, f'/game/combat/{session.id}', {'combat_id': combat.id, 'expected_turn_token': turn_token(combat)}


@pytest.mark.parametrize('ally,mode', [(False, 'ray'), (False, 'shield'), (False, 'concentration'),
    (False, 'rebuke'), (False, 'single'), (True, 'ray'), (True, 'single')])
async def test_ai_cast_waits_for_arrivals_and_resumes_the_same_decision(client, db_session, shield_battle,
        ai_shield_battle, combat_server_dice, ally, mode):
    session, caster, combat, headers, _, ward = shield_battle
    decision = ai_shield_battle[-1]
    passenger, source, url, request = await setup(db_session, shield_battle, ai_shield_battle, ally=ally, mode=mode)
    combat_server_dice(d20=[15, 1, 1] if mode != 'single' else [1], damage=[3])
    first = await client.post(url+'/ai-turn', headers=headers, json=request)
    assert first.status_code == 200, first.text
    current, answers = first.json(), []
    if mode in {'shield', 'concentration'}:
        prompt = (await client.get(url, headers=headers)).json()['turn_states'][ward.id][
            'pending_attack_reaction' if mode == 'shield' else 'pending_indomitable']
        answer = choice(ward, combat, prompt, 'decline')
        if mode == 'shield':
            answer['target_id'] = source
        replies = await client.post(url+'/reaction', headers=headers, json=answer)
        assert replies.status_code == 200, replies.text
        current = replies.json()
        answers.append(answer)
    assert (current.get('reaction_prompt') or {}).get('reactor_character_id') == passenger.id, current
    assert current['ai_return'] and not current['ai_return_complete']
    for entity in (caster, ward, passenger, combat, session):
        await db_session.refresh(entity)
    assert turn_token(combat) == request['expected_turn_token'] and decision.await_count == 1
    assert passenger.hp_current == 60
    assert (session.game_state['enemies'][0]['hp_current'] if ally else ward.hp_current) == (88 if mode == 'single' else 94)
    assert caster.hp_current == 100
    before = await client.post(url+'/ai-turn', headers=headers, json=request)
    assert before.status_code == 200 and before.json()['reaction_prompt'] == current['reaction_prompt'], before.text
    snapshot = await client.get(url, headers=headers)
    for private in ('ai_spell_continuation', 'ray_damage', 'ray_sequence', '_banishment_return_command', 'completed_resolution'):
        assert private not in snapshot.text
    arrival = choice(passenger, combat, current['reaction_prompt'], 'decline')
    answers.append(arrival)
    combat_server_dice(d20=[15], damage=[3])
    replies = await asyncio.gather(*(client.post(url+'/reaction', headers=headers, json=arrival) for _ in range(2)))
    assert all(reply.status_code == 200 for reply in replies), [reply.text for reply in replies]
    assert replies[0].json() == replies[1].json()
    current = replies[0].json()
    if mode == 'rebuke':
        assert current['reaction_prompt']['reactor_character_id'] == ward.id, current
        answer = {**choice(ward, combat, current['reaction_prompt'], 'decline'), 'target_id': source}
        answers.append(answer)
        final = await client.post(url+'/reaction', headers=headers, json=answer)
        assert final.status_code == 200, final.text
        current = final.json()
    root = await client.post(url+'/ai-turn', headers=headers, json=request)
    assert root.status_code == 200 and root.json()['ai_return_complete'] and not root.json()['reaction_prompt'], root.text
    for entity in (caster, ward, passenger, combat, session):
        await db_session.refresh(entity)
    assert decision.await_count == 1 and passenger.hp_current == 57
    assert turn_token(combat) != request['expected_turn_token'] and not combat.turn_states[source].get('ai_spell_continuation')
    slots = caster.spell_slots if ally else session.game_state['enemies'][0]['spell_slots']
    assert slots['1st' if mode == 'single' else '2nd'] == (2 if mode == 'single' else 1)
    if mode != 'single':
        assert len(root.json()['dice_result']['dice']['rays']) == 3
        assert (session.game_state['enemies'][0]['hp_current'] if ally else caster.hp_current) == (82 if ally else 88)
    for answer in answers:
        old = await client.post(url+'/reaction', headers=headers, json=answer)
        assert old.status_code == 200 and old.json()['ai_return_complete'] and not old.json()['pending_save'], old.text

@pytest.mark.parametrize('mode', ['keep', 'decline', 'replaced'])
async def test_nonray_concentration_retains_damage_and_does_not_consume_obsolete_choice(
        client, db_session, shield_battle, ai_shield_battle, combat_server_dice, mode):
    session, caster, combat, headers, _, ward = shield_battle
    passenger, source, url, root = await setup(db_session, shield_battle, ai_shield_battle, mode='single_concentration')
    combat_server_dice(d20=[1], damage=[3])
    first = await client.post(url+'/ai-turn', headers=headers, json=root)
    assert first.status_code == 200 and first.json()['pending_concentration'], first.text
    await db_session.refresh(ward)
    assert ward.hp_current == 88 and ward.concentration == 'Banishment'
    snapshot = await client.get(url, headers=headers)
    prompt = snapshot.json()['turn_states'][ward.id]['pending_indomitable']
    assert prompt['damage_applied'] and prompt['applied_damage'] == 12
    answer = choice(ward, combat, prompt, 'decline' if mode == 'decline' else 'indomitable')
    if mode == 'replaced':
        ward.concentration = 'Bless'
        from services.concentration_identity_service import record_concentration_transition
        record_concentration_transition(ward, 'Bless')
        await db_session.commit()
    combat_server_dice(d20=[1 if mode == 'decline' else 20], damage=[3])
    replies = await asyncio.gather(*(client.post(url+'/reaction', headers=headers, json=answer) for _ in range(2)))
    assert all(r.status_code == 200 for r in replies), [r.text for r in replies]
    assert replies[0].json() == replies[1].json()
    result = replies[0].json()
    if mode == 'decline':
        assert result['reaction_prompt']['reactor_character_id'] == passenger.id
        final = await client.post(url+'/reaction', headers=headers,
            json=choice(passenger, combat, result['reaction_prompt'], 'decline'))
        assert final.status_code == 200, final.text
        replay = await client.post(url+'/ai-turn', headers=headers, json=root)
        assert replay.status_code == 200 and replay.json()['ai_return_complete'], replay.text
    for entity in (ward, caster, combat, session):
        await db_session.refresh(entity)
    assert ward.hp_current == 88 and ward.class_resources['indomitable_remaining'] == (1 if mode == 'keep' else 2)
    assert ward.concentration == {'keep': 'Banishment', 'decline': None, 'replaced': 'Bless'}[mode]
    assert session.game_state['enemies'][0]['spell_slots']['1st'] == 2
    assert ai_shield_battle[-1].await_count == 1 and turn_token(combat) != root['expected_turn_token']
    replay = await client.post(url+'/reaction', headers=headers, json=answer)
    assert replay.status_code == 200 and not replay.json()['pending_save'], replay.text


@pytest.mark.parametrize('after_commit', [False, True])
@pytest.mark.parametrize('phase', ['cast', 'arrival', 'concentration', 'nonray_arrival'])
async def test_ai_return_command_commit_faults_recover_once(client, db_session, shield_battle,
        ai_shield_battle, combat_server_dice, monkeypatch, after_commit, phase):
    import importlib
    from services.state_revision_service import COMBAT_BATCH_KEY
    session, caster, combat, headers, _, ward = shield_battle
    mode = 'single_concentration' if phase == 'concentration' else 'single' if phase == 'nonray_arrival' else 'ray'
    passenger, source, url, root = await setup(db_session, shield_battle, ai_shield_battle, mode=mode)
    combat_server_dice(d20=[15, 1, 1] if mode == 'ray' else [1], damage=[3])
    endpoint, request, module_name = '/ai-turn', root, 'api.combat.ai_turn'
    if phase != 'cast':
        first = await client.post(url+endpoint, headers=headers, json=request)
        assert first.status_code == 200, first.text
        request = choice(ward if phase == 'concentration' else passenger, combat, first.json()['reaction_prompt'], 'decline')
        endpoint = '/reaction'
        module_name = 'services.combat_ai_spell_save_decision_service' if phase == 'concentration' else 'services.state_revision_service'
    module = importlib.import_module(module_name)
    commit = module.commit_revisioned
    for entity in (caster, ward, passenger, session, combat):
        await db_session.refresh(entity)
    before = (caster.hp_current, ward.hp_current, passenger.hp_current, deepcopy(session.game_state), deepcopy(combat.turn_states))
    async def fault(db, session, **kwargs):
        if db.sync_session.info.get(COMBAT_BATCH_KEY):
            return await commit(db, session, **kwargs)
        if after_commit:
            await commit(db, session, **kwargs)
        raise RuntimeError('AI return lost response')
    monkeypatch.setattr(module, 'commit_revisioned', fault)
    combat_server_dice(d20=[15, 1, 1] if phase == 'cast' else [1] if phase == 'concentration' else [15], damage=[3])
    with pytest.raises(RuntimeError, match='AI return lost response'):
        await client.post(url+endpoint, headers=headers, json=request)
    monkeypatch.setattr(module, 'commit_revisioned', commit)
    for entity in (caster, ward, passenger, session, combat):
        await db_session.refresh(entity)
    if not after_commit:
        assert before == (caster.hp_current, ward.hp_current, passenger.hp_current, session.game_state, combat.turn_states)
    combat_server_dice(d20=[15, 1, 1] if phase == 'cast' else [1] if phase == 'concentration' else [15], damage=[3])
    replies = await asyncio.gather(*(client.post(url+endpoint, headers=headers, json=request) for _ in range(2)))
    assert all(r.status_code == 200 for r in replies), [r.text for r in replies]
    assert replies[0].json() == replies[1].json()
    if phase in {'cast', 'concentration'}:
        combat_server_dice(d20=[15], damage=[3])
        arrived = await client.post(url+'/reaction', headers=headers,
            json=choice(passenger, combat, replies[0].json()['reaction_prompt'], 'decline'))
        assert arrived.status_code == 200, arrived.text
    final = await client.post(url+'/ai-turn', headers=headers, json=root)
    assert final.status_code == 200 and final.json()['ai_return_complete'] and not final.json()['reaction_prompt'], final.text
    for entity in (caster, ward, passenger, session):
        await db_session.refresh(entity)
    assert passenger.hp_current == 57 and ward.hp_current == (94 if mode == 'ray' else 88)
    assert session.game_state['enemies'][0]['spell_slots']['2nd' if mode == 'ray' else '1st'] == (1 if mode == 'ray' else 2)
    assert caster.hp_current == (88 if mode == 'ray' else 100)
    assert ai_shield_battle[-1].await_count == (2 if phase == 'cast' and not after_commit else 1)


@pytest.mark.parametrize('automatic', [False, True])
async def test_ai_return_then_rebuke_stops_rays_and_preserves_victory_arrivals(client, db_session, shield_battle,
        ai_shield_battle, combat_server_dice, automatic):
    session, caster, combat, headers, _, ward = shield_battle
    passenger, source, url, root = await setup(db_session, shield_battle, ai_shield_battle, mode='rebuke')
    session.game_state = {**session.game_state, 'enemies': [{**session.game_state['enemies'][0], 'hp_current': 1}]}
    if automatic:
        passenger.class_resources = {**passenger.class_resources, 'indomitable_remaining': 0}
    await db_session.commit()
    combat_server_dice(d20=[15, 1, 1], damage=[3])
    first = await client.post(url+'/ai-turn', headers=headers, json=root)
    assert first.status_code == 200, first.text
    current = first.json()
    if not automatic:
        returned = await client.post(url+'/reaction', headers=headers,
            json=choice(passenger, combat, current['reaction_prompt'], 'decline'))
        assert returned.status_code == 200, returned.text
        current = returned.json()
    assert current['reaction_prompt']['reactor_character_id'] == ward.id
    combat_server_dice(d20=[1], damage=[3])
    answer = {**choice(ward, combat, current['reaction_prompt'], 'hellish_rebuke'), 'target_id': source}
    done = await client.post(url+'/reaction', headers=headers, json=answer)
    assert done.status_code == 200 and done.json()['combat_over'], done.text
    final = await client.post(url+'/ai-turn', headers=headers, json=root)
    assert final.status_code == 200 and final.json()['ai_return_complete'] and final.json()['combat_over'], final.text
    assert len(final.json()['dice_result']['dice']['rays']) == 1 and len(final.json()['banishment_return']['hazards']) == 1
    for entity in (caster, ward, passenger, session):
        await db_session.refresh(entity)
    assert caster.hp_current == 100 and ward.hp_current == 94 and passenger.hp_current == 57
    assert ward.spell_slots['1st'] == 2 and session.game_state['enemies'][0]['hp_current'] == 0
    assert ai_shield_battle[-1].await_count == 1

@pytest.mark.parametrize('return_first', [False, True])
async def test_surged_ai_spells_keep_earlier_action_damage_and_budget(client, db_session, shield_battle,
        ai_shield_battle, combat_server_dice, return_first):
    from services.combat_turn_state_service import DEFAULT_TURN_STATE
    session, caster, combat, headers, _, ward = shield_battle
    passenger, source, url, root = await setup(db_session, shield_battle, ai_shield_battle, ally=True)
    caster.char_class, caster.subclass, caster.level = 'Fighter', 'Eldritch Knight', 17
    caster.derived = {**calc_derived('Fighter', 17, caster.ability_scores, 'Eldritch Knight'), 'hp_max': 100}
    combat.turn_states = {caster.id: {**DEFAULT_TURN_STATE, 'additional_actions_remaining': 1}}
    session.game_state = {**session.game_state, 'enemies': [*session.game_state['enemies'],
        {'id': 'guard', 'name': 'Guard', 'hp_current': 100, 'derived': {'hp_max': 100, 'ac': 10}, 'conditions': []}]}
    combat.entity_positions = {**combat.entity_positions, 'guard': {'x': 6, 'y': 7}}
    decision = ai_shield_battle[-1]
    decision.side_effect = [
        {'action_type': 'spell', 'action_name': '魔法飞弹', 'spell_level': 1,
            'target_id': 'target' if return_first else 'guard', '_planned': True},
        {'action_type': 'spell', 'action_name': '灼热射线', 'spell_level': 2,
            'target_id': 'target', '_ray_targets': ['target']*3, '_planned': True}]
    await db_session.commit()
    combat_server_dice(d20=[1, 1] if return_first else [15, 1, 1], damage=[3])
    first = await client.post(url+'/ai-turn', headers=headers, json=root)
    assert first.status_code == 200, first.text
    assert first.json()['reaction_prompt']['reactor_character_id'] == passenger.id
    combat_server_dice(d20=[15], damage=[3])
    arrived = await client.post(url+'/reaction', headers=headers,
        json=choice(passenger, combat, first.json()['reaction_prompt'], 'decline'))
    assert arrived.status_code == 200, arrived.text
    final = await client.post(url+'/ai-turn', headers=headers, json=root)
    assert final.status_code == 200 and final.json()['ai_return_complete'], final.text
    assert final.json()['damage'] == 30
    for entity in (caster, session, combat):
        await db_session.refresh(entity)
    assert caster.spell_slots == {'1st': 2, '2nd': 1} and decision.await_count == 2
    assert sum(100 - e['hp_current'] for e in session.game_state['enemies']) == 30
    assert turn_token(combat) != root['expected_turn_token']
    assert (await client.post(url+'/ai-turn', headers=headers, json=root)).json()['damage'] == 30

@pytest.mark.parametrize('mode', ['ray', 'single_concentration'])
async def test_ai_return_uses_current_controller_for_http_and_ws(client, db_session, shield_battle,
        ai_shield_battle, combat_server_dice, monkeypatch, mode):
    from datetime import datetime
    from unittest.mock import AsyncMock
    from api.auth import create_token
    from models import User, SessionMember
    from services.ws_manager import ws_manager
    session, caster, combat, headers, _, ward = shield_battle
    passenger, source, url, root = await setup(db_session, shield_battle, ai_shield_battle, mode=mode)
    actor = ward if mode == 'single_concentration' else passenger
    guest = User(id=str(uuid4()), username='ai-return-guest', password_hash='unused')
    db_session.add(guest)
    await db_session.flush()
    session.is_multiplayer, session.host_user_id = True, caster.user_id
    actor.user_id, actor.is_player = guest.id, True
    set_character_control(session, actor, user_id=guest.id)
    db_session.add_all([SessionMember(session_id=session.id, user_id=caster.user_id, character_id=caster.id,
        role='host', last_seen_at=datetime.utcnow()), SessionMember(session_id=session.id, user_id=guest.id,
        character_id=actor.id, role='player', last_seen_at=datetime.utcnow())])
    await db_session.commit()
    guest_headers = {'Authorization': f'Bearer {create_token(guest.id, guest.username)}'}
    sent = AsyncMock()
    monkeypatch.setattr(ws_manager, 'send_to_user', sent)
    monkeypatch.setattr(ws_manager, 'online_users', AsyncMock(return_value=[caster.user_id, guest.id]))
    combat_server_dice(d20=[15, 1, 1] if mode == 'ray' else [1], damage=[3])
    first = await client.post(url+'/ai-turn', headers=headers, json=root)
    assert first.status_code == 200 and first.json()['pending_save'] and not first.json()['reaction_prompt'], first.text
    mine = await client.get(url, headers=guest_headers)
    answer = choice(actor, combat, mine.json()['turn_states'][actor.id]['pending_indomitable'], 'decline')
    assert (await client.post(url+'/reaction', headers=headers, json=answer)).status_code == 403
    for entity in (session, actor):
        await db_session.refresh(entity)
    set_character_control(session, actor, user_id=caster.user_id)
    await db_session.commit()
    assert (await client.post(url+'/reaction', headers=guest_headers, json=answer)).status_code == 403
    combat_server_dice(d20=[15] if mode == 'ray' else [1], damage=[3])
    done = await client.post(url+'/reaction', headers=headers, json=answer)
    assert done.status_code == 200, done.text
    if mode != 'ray':
        assert done.json()['reaction_prompt']['reactor_character_id'] == passenger.id
        done = await client.post(url+'/reaction', headers=headers,
            json=choice(passenger, combat, done.json()['reaction_prompt'], 'decline'))
    assert done.status_code == 200 and not done.json()['reaction_prompt'], done.text
    packets = [call.args[2] for call in sent.await_args_list]
    assert packets and any(packet.get('reaction_prompt') for packet in packets)
    for packet in [first.json(), mine.json(), done.json(), *packets]:
        for private in ('_concentration_instance', '_banishment_return_command', 'return_event_id',
                'ai_spell_continuation', 'ray_damage', 'damage_concentration', 'return_prefix'):
            assert private not in str(packet)


@pytest.mark.parametrize('mode', ['ray', 'single'])
async def test_ai_spell_resumes_after_return_ready_move(client, db_session, shield_battle,
        ai_shield_battle, combat_server_dice, mode):
    from services.combat_ready_action_service import build_ready_move_payload
    session, caster, combat, headers, _, ward = shield_battle
    passenger, source, url, root = await setup(db_session, shield_battle, ai_shield_battle, mode=mode)
    combat.turn_states = {ward.id: {'ready_action': build_ready_move_payload(
        actor_id=ward.id, actor_name=ward.name, target_id=passenger.id, target_name=passenger.name,
        move_from={'x': 6, 'y': 5}, move_to={'x': 6, 'y': 4}, move_distance=1)}}
    await db_session.commit()
    combat_server_dice(d20=[15, 1, 1] if mode == 'ray' else [1], damage=[3])
    first = await client.post(url+'/ai-turn', headers=headers, json=root)
    assert first.status_code == 200, first.text
    arrival = choice(passenger, combat, first.json()['reaction_prompt'], 'decline')
    second = await client.post(url+'/reaction', headers=headers, json=arrival)
    assert second.status_code == 200, second.text
    assert second.json()['reaction_prompt']['reactor_character_id'] == ward.id
    launch = choice(ward, combat, second.json()['reaction_prompt'], 'ready_move')
    combat_server_dice(d20=[15], damage=[3])
    third = await client.post(url+'/reaction', headers=headers, json=launch)
    assert third.status_code == 200 and not third.json()['reaction_prompt'], third.text
    await db_session.refresh(combat)
    assert combat.entity_positions[ward.id] == {'x': 6, 'y': 4}
    for endpoint, request in [('/ai-turn', root), ('/reaction', arrival), ('/reaction', launch)]:
        replay = await client.post(url+endpoint, headers=headers, json=request)
        assert replay.status_code == 200 and replay.json()['ai_return_complete'], replay.text
        assert replay.json()['banishment_return']['ready_action_results']

@pytest.mark.parametrize('keep_concentration', [False, True])
async def test_area_spell_checks_each_paid_target_once_and_refreshes_earlier_choices(client, db_session,
        shield_battle, ai_shield_battle, combat_server_dice, keep_concentration):
    session, caster, combat, headers, _, ward = shield_battle
    passenger, source, url, root = await setup(db_session, shield_battle, ai_shield_battle, mode='single_concentration')
    caster.char_class, caster.level, caster.concentration = 'Fighter', 13, 'Bless'
    caster.derived = {**calc_derived('Fighter', 13, caster.ability_scores), 'hp_max': 100}
    caster.class_resources = {'indomitable_remaining': 2}
    session.game_state = {**session.game_state, 'enemies': [{**session.game_state['enemies'][0],
        'equipment': {'gear': ['Component Pouch']},
        'known_spells': ['火球术'], 'spell_slots': {'3rd': 1}}]}
    ai_shield_battle[-1].return_value = {'action_type': 'spell', 'action_name': '火球术',
        'spell_level': 3, 'target_id': ward.id, '_planned': True}
    await db_session.commit()
    combat_server_dice(d20=[1], damage=[3])
    response = await client.post(url+'/ai-turn', headers=headers, json=root)
    answers, concentration_owners, save_owners = [], [], []
    actors = {x.id: x for x in (caster, ward, passenger)}
    for _ in range(6):
        assert response.status_code == 200, response.text
        snapshot = (await client.get(url, headers=headers)).json()
        pending = next(((actor_id, ts['pending_indomitable']) for actor_id, ts in snapshot['turn_states'].items()
            if ts.get('pending_indomitable')), None)
        if not pending:
            break
        owner, prompt = pending
        await db_session.refresh(combat)
        raw = combat.turn_states[owner]['pending_indomitable']
        kind = raw['continuation']['kind']
        if kind == 'concentration':
            concentration_owners.append(owner)
            for entity in (caster, ward):
                await db_session.refresh(entity)
                assert entity.hp_current == 76
        elif kind == 'spell_save':
            save_owners.append(owner)
        answer = choice(actors[owner], combat, prompt, 'indomitable' if keep_concentration and kind == 'concentration' else 'decline')
        answers.append(answer)
        combat_server_dice(d20=[20, 1] if keep_concentration and kind == 'concentration' else [1], damage=[3])
        response = await client.post(url+'/reaction', headers=headers, json=answer)
    assert not response.json()['pending_save'] and not response.json()['reaction_prompt'], response.text
    assert set(concentration_owners) == set(save_owners) == {caster.id, ward.id}
    for entity in (caster, ward, passenger, session, combat):
        await db_session.refresh(entity)
    assert caster.hp_current == ward.hp_current == 76 and passenger.hp_current == (60 if keep_concentration else 57)
    assert caster.class_resources['indomitable_remaining'] == ward.class_resources['indomitable_remaining'] == (1 if keep_concentration else 2)
    assert session.game_state['enemies'][0]['spell_slots']['3rd'] == 0 and ai_shield_battle[-1].await_count == 1
    assert turn_token(combat) != root['expected_turn_token']
    for answer in answers:
        replay = await client.post(url+'/reaction', headers=headers, json=answer)
        assert replay.status_code == 200 and not replay.json()['pending_save'] and not replay.json()['reaction_prompt'], replay.text

@pytest.mark.parametrize('cleanup', [False, True])
async def test_ai_cast_returns_ended_sources_and_retains_live_source_after_victory(client, db_session,
        shield_battle, ai_shield_battle, combat_server_dice, cleanup):
    session, caster, combat, headers, _, ward = shield_battle
    passenger, source, url, root = await setup(db_session, shield_battle, ai_shield_battle, ally=cleanup)
    second = Character(id=str(uuid4()), session_id=session.id, user_id=caster.user_id, is_player=False,
        name='Second AI traveler', race='Human', char_class='Fighter', level=13, hp_current=60,
        ability_scores=deepcopy(ward.ability_scores), derived={'hp_max': 60, 'ac': 15, 'speed': 30},
        conditions=[], condition_durations={}, class_resources={'indomitable_remaining': 2, 'native_plane': 'astral'})
    db_session.add(second)
    caster.concentration = 'Banishment'
    session.game_state = {**session.game_state, 'companion_ids': [ward.id, passenger.id, second.id],
        'enemies': [{**session.game_state['enemies'][0], 'hp_current': 1 if cleanup else 100}]}
    set_character_control(session, second, user_id=caster.user_id)
    combat.entity_positions = {**combat.entity_positions, second.id: {'x': 8, 'y': 5}}
    combat.turn_order = [*combat.turn_order, {'character_id': second.id, 'name': second.name}]
    combat.grid_data = {**combat.grid_data, '8_5': deepcopy(combat.grid_data['7_5'])}
    await begin_banishment(db_session, session=session, combat=combat, caster_id=caster.id,
        target_ids=[second.id], spell_level=4, cast_id='second-ai-return')
    await db_session.commit()
    combat_server_dice(d20=[15, 1, 1], damage=[3])
    first = await client.post(url+'/ai-turn', headers=headers, json=root)
    assert first.status_code == 200, first.text
    arrival = choice(passenger, combat, first.json()['reaction_prompt'], 'decline')
    combat_server_dice(d20=[15, 1, 1], damage=[3])
    middle = await client.post(url+'/reaction', headers=headers, json=arrival)
    assert middle.status_code == 200, middle.text
    if cleanup:
        # Enemy death ends its source; victory does not end the surviving
        # caster's separate Banishment. That source must transfer to the world.
        from services.banishment_continuation_service import records
        from services.long_casting_clock_service import world_tick
        assert middle.json()['reaction_prompt'] is None and middle.json()['combat_over'], middle.text
        for entity in (caster, passenger, second, session):
            await db_session.refresh(entity)
        assert passenger.hp_current == 57 and second.hp_current == 60 and caster.hp_current == 100
        assert caster.concentration == 'Banishment' and not session.combat_active
        row, = records(session)['casts'].values()
        assert row['phase'] == 'active' and row['cast_id'] == 'second-ai-return'
        assert row['cast']['caster_id'] == caster.id and row['cast']['targets'][second.id]['status'] == 'active'
        assert row['clock']['remaining_rounds'] == 10 - world_tick(session)
        saved = deepcopy(records(session))
        for endpoint, request in [('/ai-turn', root), ('/reaction', arrival)]:
            replay = await client.post(url+endpoint, headers=headers, json=request)
            assert replay.status_code == 200 and replay.json()['ai_return_complete'], replay.text
            assert {entry['target_id'] for entry in replay.json()['banishment_return']['hazards']} == {passenger.id}
        await db_session.refresh(session)
        assert records(session) == saved and ai_shield_battle[-1].await_count == 1
        return
    assert middle.json()['reaction_prompt']['reactor_character_id'] == second.id and not middle.json()['combat_over']
    next_choice = choice(second, combat, middle.json()['reaction_prompt'], 'decline')
    combat_server_dice(d20=[15], damage=[3])
    done = await client.post(url+'/reaction', headers=headers, json=next_choice)
    assert done.status_code == 200 and done.json()['combat_over'] is cleanup, done.text
    for endpoint, request in [('/ai-turn', root), ('/reaction', arrival), ('/reaction', next_choice)]:
        replay = await client.post(url+endpoint, headers=headers, json=request)
        assert replay.status_code == 200 and replay.json()['ai_return_complete'], replay.text
        assert {row['target_id'] for row in replay.json()['banishment_return']['hazards']} == {passenger.id, second.id}
    for entity in (caster, passenger, second):
        await db_session.refresh(entity)
    assert passenger.hp_current == second.hp_current == 57 and caster.hp_current == (100 if cleanup else 88)
    assert ai_shield_battle[-1].await_count == 1
