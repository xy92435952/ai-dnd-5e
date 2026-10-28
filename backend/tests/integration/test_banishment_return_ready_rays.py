"""Released Ready rays settle actual arrivals before more rays or movement."""
import asyncio
from copy import deepcopy
from uuid import uuid4

import pytest

from models import Character
from services.character_control_service import set_character_control
from services.combat_banishment_service import begin_banishment
from services.dnd_rules import calc_derived
from tests.integration.test_authoritative_combat_spells import spell_battle  # noqa: F401
from tests.integration.test_spell_hit_shield import shield_battle  # noqa: F401
from tests.integration.test_ready_scorching_ray import prepare
from tests.integration.test_indomitable_hazards import choice
from tests.ready_trigger_helpers import post_with_ready_release
from tests.integration.test_banishment_return_hazards import turn_hazard_battle, hazard_battle  # noqa: F401
from tests.integration.test_banishment_return_reaction_moves import (
    setup as movement_setup, maneuver_battle, trip_battle, battle, hit_to_movement,  # noqa: F401
)
from tests.integration.test_pushing_indomitable_hazards import pushing_battle, prepare_hit  # noqa: F401

pytestmark = pytest.mark.integration


async def setup(client, db, fixture, turn_intent, *, kind='character', mode='plain'):
    session, caster, combat, headers, _, ward = fixture
    url, body, source = await prepare(client, db, fixture, turn_intent, kind=kind)
    body['to_x'] = 6
    ward.known_spells = ['Shield'] if mode == 'shield' else ['Hellish Rebuke'] if mode == 'rebuke' else []
    ward.concentration, ward.class_resources = 'Banishment', {}
    if mode == 'concentration':
        ward.char_class, ward.level = 'Fighter', 13
        ward.derived = {**calc_derived('Fighter', 13, ward.ability_scores), 'hp_max': 100}
        ward.class_resources = {'indomitable_remaining': 2}
    set_character_control(session, ward, user_id=caster.user_id)
    passenger = Character(id=str(uuid4()), session_id=session.id, user_id=caster.user_id, is_player=False,
        name='Ready ray traveler', race='Human', char_class='Fighter', level=13, hp_current=60,
        ability_scores=deepcopy(ward.ability_scores), derived={'hp_max': 60, 'ac': 15, 'speed': 30},
        conditions=[], condition_durations={}, class_resources={'indomitable_remaining': 2, 'native_plane': 'astral'})
    db.add(passenger)
    session.game_state = {**session.game_state, 'companion_ids': [ward.id, passenger.id]}
    set_character_control(session, passenger, user_id=caster.user_id)
    combat.entity_positions = {**combat.entity_positions, passenger.id: {'x': 10, 'y': 5}}
    combat.turn_order = [*combat.turn_order, {'character_id': passenger.id, 'name': passenger.name}]
    combat.grid_data = {'10_5': {'type': 'hazard', 'label': 'Arrival fire', 'damage_dice': '1d6',
        'damage_type': 'fire', 'save_dc': 20, 'save_ability': 'dex', 'half_on_save': True}}
    await begin_banishment(db, session=session, combat=combat, caster_id=ward.id,
        target_ids=[passenger.id], spell_level=4, cast_id='ready-ray-return')
    await db.commit()
    return url, body, source, passenger


@pytest.mark.parametrize('kind', ['character', 'enemy'])
@pytest.mark.parametrize('mode', ['plain', 'shield', 'concentration', 'rebuke'])
async def test_ready_rays_resume_after_arrival_without_repeating_move_or_spell(client, db_session,
        shield_battle, combat_turn_intent, combat_server_dice, kind, mode):
    session, caster, combat, headers, _, ward = shield_battle
    url, body, source, passenger = await setup(client, db_session, shield_battle, combat_turn_intent, kind=kind, mode=mode)
    combat_server_dice(d20=[15, 1, 1], damage=[3])
    first = await post_with_ready_release(client, url, '/move', headers=headers, json=body)
    assert first.status_code == 200, first.text
    current, answers = first.json(), []
    if mode in {'shield', 'concentration'}:
        snapshot = (await client.get(url, headers=headers)).json()
        prompt = snapshot['turn_states'][ward.id]['pending_attack_reaction' if mode == 'shield' else 'pending_indomitable']
        answer = choice(ward, combat, prompt, 'decline')
        if mode == 'shield':
            answer['target_id'] = source
        response = await client.post(url+'/reaction', headers=headers, json=answer)
        assert response.status_code == 200, response.text
        current = response.json()
        answers.append(answer)
    assert current['reaction_prompt']['reactor_character_id'] == passenger.id, current
    for entity in (ward, passenger, combat):
        await db_session.refresh(entity)
    assert ward.hp_current == 94 and passenger.hp_current == 60
    assert combat.entity_positions[ward.id] == {'x': 7, 'y': 5}
    snapshot = await client.get(url, headers=headers)
    assert 'pending_ready_spell_hit' not in snapshot.text and 'ray_damage' not in snapshot.text
    arrival = choice(passenger, combat, current['reaction_prompt'], 'decline')
    answers.append(arrival)
    combat_server_dice(d20=[15], damage=[3])
    replies = await asyncio.gather(*(client.post(url+'/reaction', headers=headers, json=arrival) for _ in range(2)))
    assert all(r.status_code == 200 for r in replies), [r.text for r in replies]
    assert replies[0].json() == replies[1].json()
    current = replies[0].json()
    if mode == 'rebuke':
        assert current['reaction_prompt']['reactor_character_id'] == ward.id
        answer = {**choice(ward, combat, current['reaction_prompt'], 'decline'), 'target_id': source}
        answers.append(answer)
        last = await client.post(url+'/reaction', headers=headers, json=answer)
        assert last.status_code == 200, last.text
        current = last.json()
    for _ in range(3):
        if not current.get('reaction_prompt'):
            break
        prompt = (await client.get(url, headers=headers)).json()['turn_states'][ward.id]['pending_attack_reaction']
        answer = {**choice(ward, combat, prompt, 'decline'), 'target_id': source}
        answers.append(answer)
        reply = await client.post(url+'/reaction', headers=headers, json=answer)
        assert reply.status_code == 200, reply.text
        current = reply.json()
    root = await client.post(url+'/move', headers=headers, json=body)
    assert root.status_code == 200 and not root.json()['pending_movement'], root.text
    ready = root.json()['ready_action_results']
    assert len(ready) == 1 and len(ready[0]['dice_detail']['rays']) == 3
    for entity in (ward, passenger, caster, combat, session):
        await db_session.refresh(entity)
    assert ward.hp_current == 82 and passenger.hp_current == 57
    assert combat.entity_positions[ward.id] == {'x': 6, 'y': 5} and combat.turn_states[ward.id]['movement_used'] == 2
    assert combat.turn_states[source]['reaction_used'] and not combat.turn_states[source].get('pending_ready_spell_hit')
    slots = caster.spell_slots if kind == 'character' else session.game_state['enemies'][0]['spell_slots']
    assert slots['2nd'] == 1
    for answer in answers:
        replay = await client.post(url+'/reaction', headers=headers, json=answer)
        assert replay.status_code == 200 and not replay.json()['pending_movement'] and not replay.json()['reaction_prompt'], replay.text
        if answer['character_id'] == ward.id:
            assert replay.json()['damage'] == 18

@pytest.mark.parametrize('kind', ['character', 'enemy'])
@pytest.mark.parametrize('after_commit', [False, True])
@pytest.mark.parametrize('phase', ['concentration', 'arrival'])
async def test_ready_return_commit_faults_recover_paid_rays(client, db_session, shield_battle,
        combat_turn_intent, combat_server_dice, monkeypatch, kind, after_commit, phase):
    from services import state_revision_service as boundary
    from services.state_revision_service import COMBAT_BATCH_KEY
    session, caster, combat, headers, _, ward = shield_battle
    url, body, source, passenger = await setup(client, db_session, shield_battle, combat_turn_intent,
        kind=kind, mode='concentration' if phase == 'concentration' else 'plain')
    combat_server_dice(d20=[15, 1, 1], damage=[3])
    first = await post_with_ready_release(client, url, '/move', headers=headers, json=body)
    assert first.status_code == 200, first.text
    actor = ward if phase == 'concentration' else passenger
    snapshot = (await client.get(url, headers=headers)).json()
    request = choice(actor, combat, snapshot['turn_states'][actor.id]['pending_indomitable'], 'decline')
    for entity in (caster, ward, passenger, session, combat):
        await db_session.refresh(entity)
    before = (ward.hp_current, passenger.hp_current, deepcopy(combat.turn_states),
        deepcopy(combat.entity_positions), deepcopy(session.game_state), deepcopy(caster.spell_slots))
    commit = boundary.commit_revisioned
    async def fault(db, session, **kwargs):
        if db.sync_session.info.get(COMBAT_BATCH_KEY):
            return await commit(db, session, **kwargs)
        if after_commit:
            await commit(db, session, **kwargs)
        raise RuntimeError('Ready return commit fault')
    monkeypatch.setattr(boundary, 'commit_revisioned', fault)
    combat_server_dice(d20=[1] if phase == 'concentration' else [15], damage=[3])
    with pytest.raises(RuntimeError, match='Ready return commit fault'):
        await client.post(url+'/reaction', headers=headers, json=request)
    monkeypatch.setattr(boundary, 'commit_revisioned', commit)
    for entity in (caster, ward, passenger, session, combat):
        await db_session.refresh(entity)
    if not after_commit:
        assert before == (ward.hp_current, passenger.hp_current, combat.turn_states,
            combat.entity_positions, session.game_state, caster.spell_slots)
    combat_server_dice(d20=[1] if phase == 'concentration' else [15], damage=[3])
    replies = await asyncio.gather(*(client.post(url+'/reaction', headers=headers, json=request) for _ in range(2)))
    assert all(reply.status_code == 200 for reply in replies), [reply.text for reply in replies]
    assert replies[0].json() == replies[1].json()
    if phase == 'concentration':
        combat_server_dice(d20=[15], damage=[3])
        arrival = await client.post(url+'/reaction', headers=headers,
            json=choice(passenger, combat, replies[0].json()['reaction_prompt'], 'decline'))
        assert arrival.status_code == 200, arrival.text
    done = await client.post(url+'/move', headers=headers, json=body)
    assert done.status_code == 200 and not done.json()['pending_movement'], done.text
    for entity in (caster, ward, passenger, session, combat):
        await db_session.refresh(entity)
    assert ward.hp_current == 82 and passenger.hp_current == 57 and combat.turn_states[ward.id]['movement_used'] == 2
    slots = caster.spell_slots if kind == 'character' else session.game_state['enemies'][0]['spell_slots']
    assert slots['2nd'] == 1


@pytest.mark.parametrize('kind', ['character', 'enemy'])
async def test_ready_return_rebuke_can_stop_remaining_rays(client, db_session, shield_battle,
        combat_turn_intent, combat_server_dice, kind):
    session, caster, combat, headers, _, ward = shield_battle
    url, body, source, passenger = await setup(client, db_session, shield_battle, combat_turn_intent,
        kind=kind, mode='rebuke')
    if kind == 'character':
        caster.hp_current = 1
        caster.class_resources = {**caster.class_resources, 'indomitable_remaining': 0}
    else:
        session.game_state = {**session.game_state, 'enemies': [{**session.game_state['enemies'][0], 'hp_current': 1}]}
    await db_session.commit()
    combat_server_dice(d20=[15, 1, 1], damage=[3])
    first = await post_with_ready_release(client, url, '/move', headers=headers, json=body)
    assert first.status_code == 200, first.text
    returned = await client.post(url+'/reaction', headers=headers,
        json=choice(passenger, combat, first.json()['reaction_prompt'], 'decline'))
    assert returned.status_code == 200, returned.text
    combat_server_dice(d20=[1], damage=[3])
    rebuke = {**choice(ward, combat, returned.json()['reaction_prompt'], 'hellish_rebuke'), 'target_id': source}
    done = await client.post(url+'/reaction', headers=headers, json=rebuke)
    assert done.status_code == 200 and not done.json()['reaction_prompt'], done.text
    root = await client.post(url+'/move', headers=headers, json=body)
    assert root.status_code == 200 and not root.json()['pending_movement'], root.text
    rays = root.json()['ready_action_results'][0]['dice_detail']
    assert len(rays['rays']) == 1 and rays['interrupted']['remaining_rays'] == 2
    for entity in (ward, passenger, caster, session):
        await db_session.refresh(entity)
    assert ward.hp_current == 94 and passenger.hp_current == 57 and ward.spell_slots['1st'] == 2


async def test_arrival_ready_ray_waits_for_its_own_new_arrival(client, db_session,
        turn_hazard_battle, combat_server_dice):
    from tests.integration.test_banishment_return_ready import prepare as arrival_ready
    from services.combat_ready_action_service import build_ready_spell_payload
    session, hero, ward, combat, _, _ = turn_hazard_battle
    url, headers, root = await arrival_ready(db_session, turn_hazard_battle, action='spell')
    ready = build_ready_spell_payload(actor_id=hero.id, actor_name=hero.name, target_id=ward.id,
        target_name=ward.name, spell_name='灼热射线', spell_level=2, slot_already_consumed=True,
        slot_key='2nd', slots_remaining=1)
    hero.known_spells, hero.spell_slots = ['Scorching Ray'], {'2nd': 1}
    hero.level, hero.concentration = 9, ready['concentration_spell_name']
    hero.derived = {**calc_derived('Wizard', 9, hero.ability_scores), 'hp_max': 60}
    ward.concentration, ward.class_resources = 'Banishment', {**ward.class_resources, 'indomitable_remaining': 0}
    passenger = Character(id=str(uuid4()), session_id=session.id, user_id=hero.user_id, is_player=False,
        name='Nested traveler', race='Human', char_class='Fighter', level=13, hp_current=60,
        ability_scores=deepcopy(ward.ability_scores), derived={'hp_max': 60, 'ac': 15, 'speed': 30},
        conditions=[], condition_durations={}, class_resources={'indomitable_remaining': 2, 'native_plane': 'astral'})
    db_session.add(passenger)
    session.game_state = {**session.game_state, 'companion_ids': [ward.id, passenger.id]}
    set_character_control(session, passenger, user_id=hero.user_id)
    combat.entity_positions = {**combat.entity_positions, passenger.id: {'x': 10, 'y': 8}}
    combat.turn_states = {**combat.turn_states, hero.id: {**combat.turn_states[hero.id], 'ready_action': ready}}
    combat.grid_data = {**combat.grid_data, '10_8': {'type': 'hazard', 'damage_dice': '1d6', 'damage_type': 'fire',
        'save_dc': 20, 'save_ability': 'dex', 'half_on_save': True}}
    await db_session.commit()
    first = await client.post(url+'/end-turn', headers=headers, json=root)
    assert first.status_code == 200, first.text
    # The target has returned before it can be the source of another banishment.
    for entity in (session, combat, ward):
        await db_session.refresh(entity)
    ward.concentration = 'Banishment'
    await begin_banishment(db_session, session=session, combat=combat, caster_id=ward.id,
        target_ids=[passenger.id], spell_level=4, cast_id='ready-arrival-nested')
    await db_session.commit()
    combat_server_dice(d20=[15, 1, 1], damage=[3])
    release = choice(hero, combat, first.json()['reaction_prompt'], 'ready_spell')
    started = await client.post(url+'/reaction', headers=headers, json=release)
    assert started.status_code == 200, started.text
    assert started.json()['reaction_prompt']['reactor_character_id'] == passenger.id
    await db_session.refresh(ward)
    assert ward.hp_current == 54
    combat_server_dice(d20=[15], damage=[3])
    arrival = choice(passenger, combat, started.json()['reaction_prompt'], 'decline')
    done = await client.post(url+'/reaction', headers=headers, json=arrival)
    assert done.status_code == 200 and not done.json()['reaction_prompt'], done.text
    for entity in (hero, ward, passenger):
        await db_session.refresh(entity)
    assert hero.spell_slots['2nd'] == 1 and ward.hp_current == 42 and passenger.hp_current == 57
    for path, request in [('/end-turn', root), ('/reaction', release), ('/reaction', arrival)]:
        replay = await client.post(url+path, headers=headers, json=request)
        assert replay.status_code == 200 and not replay.json()['reaction_prompt'], replay.text


async def check_paid_maneuver_parent(client, db_session, fixture, combat_server_dice, parent, change='normal'):
    from services.combat_ready_action_service import build_ready_spell_payload
    session, combat, hero, ward, headers, _, _ = fixture
    url, passenger = await movement_setup(client, db_session, fixture, mode='ready', defer_hit=True)
    ready = build_ready_spell_payload(actor_id='guard', actor_name='Guard', target_id=ward.id,
        target_name=ward.name, spell_name='灼热射线', spell_level=2,
        slot_already_consumed=True, slot_key='2nd', slots_remaining=1)
    enemies = deepcopy(session.game_state['enemies'])
    guard = next(e for e in enemies if e['id'] == 'guard')
    guard.update(known_spells=['Scorching Ray'], spell_slots={'2nd': 1}, level=9,
        concentration=ready['concentration_spell_name'],
        derived={**guard['derived'], 'spell_attack_bonus': 6, 'spell_save_dc': 14})
    session.game_state = {**session.game_state, 'enemies': enemies}
    combat.entity_positions = {**combat.entity_positions, 'guard': {'x': 0, 'y': 7}}
    combat.turn_states = {**combat.turn_states, 'guard': {'ready_action': ready}}
    # The push helper also verifies the victim's original Strength-save choice.
    if parent == 'pushing':
        ward.class_resources = {**ward.class_resources, 'indomitable_remaining': 2}
    await db_session.commit()
    if parent == 'reaction':
        url, damage, move, initial = await hit_to_movement(client, fixture)
        combat_server_dice(d20=[15, 1, 1], damage=[3])
        first = await client.post(url+'/reaction', headers=headers, json=move)
    else:
        damage = await prepare_hit(client, fixture, combat_server_dice)
        await db_session.refresh(ward)
        ward.class_resources = {**ward.class_resources, 'indomitable_remaining': 0}
        await db_session.commit()
        combat_server_dice(d20=[20, 15, 1, 1], damage=[3])
        first = await client.post(url+'/damage-roll', headers=headers, json=damage)
    assert first.status_code == 200, first.text
    assert first.json()['reaction_prompt']['reactor_character_id'] == passenger.id, first.text
    await db_session.refresh(ward)
    after_first_ray = ward.hp_current
    if change != 'normal':
        for entity in (session, combat, hero, ward, passenger):
            await db_session.refresh(entity)
        if change == 'banished':
            hero.concentration = 'Banishment'
            await begin_banishment(db_session, session=session, combat=combat, caster_id=hero.id,
                target_ids=[ward.id], spell_level=4, cast_id='interrupt-ready-parent')
        else:
            combat.entity_positions = {**combat.entity_positions, ward.id: {'x': 10, 'y': 6}}
        await db_session.commit()
    combat_server_dice(d20=[15], damage=[3])
    answer = choice(passenger, combat, first.json()['reaction_prompt'], 'decline')
    done = await client.post(url+'/reaction', headers=headers, json=answer)
    assert done.status_code == 200 and not done.json()['pending_movement'], done.text
    root = await client.post(url+'/damage-roll', headers=headers, json=damage)
    assert root.status_code == 200 and not root.json()['pending_movement'], root.text
    for entity in (session, combat, hero, ward, passenger):
        await db_session.refresh(entity)
    assert ward.hp_current == after_first_ray-(0 if change == 'banished' else 12) and passenger.hp_current == 57
    if change == 'banished':
        assert ward.id not in combat.entity_positions
    elif change == 'displaced':
        assert combat.entity_positions[ward.id] == {'x': 10, 'y': 6}
    else:
        assert combat.entity_positions[ward.id] == ({'x': 3, 'y': 6} if parent == 'reaction' else {'x': 5, 'y': 9})
    assert combat.turn_states[ward.id]['movement_used'] == (25 if parent == 'reaction' else 3)
    assert hero.class_resources['superiority_dice_remaining'] == 2
    assert next(e for e in session.game_state['enemies'] if e['id'] == 'guard')['spell_slots']['2nd'] == 1
    assert not combat.turn_states['guard'].get('pending_ready_spell_hit')


@pytest.mark.parametrize('change', ['normal', 'banished', 'displaced'])
async def test_ready_ray_return_keeps_paid_reaction_parent(client, db_session, maneuver_battle, combat_server_dice, change):
    await check_paid_maneuver_parent(client, db_session, maneuver_battle, combat_server_dice, 'reaction', change)


@pytest.mark.parametrize('change', ['normal', 'banished', 'displaced'])
async def test_ready_ray_return_keeps_paid_push_parent(client, db_session, pushing_battle, combat_server_dice, change):
    await check_paid_maneuver_parent(client, db_session, pushing_battle, combat_server_dice, 'pushing', change)


@pytest.mark.parametrize('kind', ['character', 'enemy'])
async def test_ready_rays_finish_automatic_arrival_in_same_command(client, db_session, shield_battle,
        combat_turn_intent, combat_server_dice, kind):
    session, caster, combat, headers, _, ward = shield_battle
    url, body, source, passenger = await setup(client, db_session, shield_battle, combat_turn_intent, kind=kind)
    passenger.class_resources = {**passenger.class_resources, 'indomitable_remaining': 0}
    await db_session.commit()
    combat_server_dice(d20=[15, 1, 1, 15], damage=[3])
    done = await post_with_ready_release(client, url, '/move', headers=headers, json=body)
    assert done.status_code == 200 and not done.json()['pending_movement'], done.text
    for entity in (ward, passenger, combat):
        await db_session.refresh(entity)
    assert ward.hp_current == 82 and passenger.hp_current == 57
    assert combat.entity_positions[ward.id] == {'x': 6, 'y': 5}
    assert not combat.turn_states[source].get('pending_ready_spell_hit')


@pytest.mark.parametrize('kind', ['character', 'enemy'])
@pytest.mark.parametrize('subject', ['caster', 'target'])
@pytest.mark.parametrize('change', ['falls', 'banished'])
async def test_ready_return_finishes_paid_ray_when_participant_interrupted(client, db_session, shield_battle,
        combat_turn_intent, combat_server_dice, kind, subject, change):
    session, caster, combat, headers, _, ward = shield_battle
    url, body, source, passenger = await setup(client, db_session, shield_battle, combat_turn_intent, kind=kind)
    combat_server_dice(d20=[15, 1, 1], damage=[3])
    first = await post_with_ready_release(client, url, '/move', headers=headers, json=body)
    assert first.status_code == 200, first.text
    for entity in (ward, caster, passenger, session, combat):
        await db_session.refresh(entity)
    if change == 'banished':
        if kind == 'character':
            new_source = 'target'
            session.game_state = {**session.game_state, 'enemies': [{**session.game_state['enemies'][0],
                'concentration': 'Banishment'}]}
        else:
            caster.concentration = 'Banishment'
            new_source = caster.id
        await begin_banishment(db_session, session=session, combat=combat, caster_id=new_source,
            target_ids=[ward.id if subject == 'target' else source], spell_level=4, cast_id='interrupt-ready')
    elif subject == 'target':
        ward.hp_current = 0
    elif kind == 'character':
        caster.hp_current = 0
    else:
        session.game_state = {**session.game_state, 'enemies': [{**session.game_state['enemies'][0], 'hp_current': 0}]}
    await db_session.commit()
    answer = choice(passenger, combat, first.json()['reaction_prompt'], 'decline')
    done = await client.post(url+'/reaction', headers=headers, json=answer)
    assert done.status_code == 200 and not done.json()['reaction_prompt'], done.text
    root = await client.post(url+'/move', headers=headers, json=body)
    assert root.status_code == 200 and not root.json()['pending_movement'], root.text
    for entity in (ward, passenger):
        await db_session.refresh(entity)
    assert ward.hp_current == (0 if subject == 'target' and change == 'falls' else 94) and passenger.hp_current == 57
    if not done.json().get('combat_over'):
        await db_session.refresh(combat)
        assert not combat.turn_states[source].get('pending_ready_spell_hit')


@pytest.mark.parametrize('kind', ['character', 'enemy'])
async def test_ready_return_choice_follows_current_operator_and_hides_cast_frame(client, db_session,
        shield_battle, combat_turn_intent, combat_server_dice, monkeypatch, kind):
    from datetime import datetime
    from unittest.mock import AsyncMock
    from api.auth import create_token
    from models import User, SessionMember
    from services.ws_manager import ws_manager
    session, caster, combat, headers, _, ward = shield_battle
    url, body, source, passenger = await setup(client, db_session, shield_battle, combat_turn_intent, kind=kind)
    guest = User(id=str(uuid4()), username='ready-return-guest', password_hash='unused')
    db_session.add(guest)
    await db_session.flush()
    session.is_multiplayer, session.host_user_id = True, caster.user_id
    passenger.user_id, passenger.is_player = guest.id, True
    set_character_control(session, passenger, user_id=guest.id)
    db_session.add_all([SessionMember(session_id=session.id, user_id=caster.user_id, character_id=caster.id,
        role='host', last_seen_at=datetime.utcnow()), SessionMember(session_id=session.id, user_id=guest.id,
        character_id=passenger.id, role='player', last_seen_at=datetime.utcnow())])
    await db_session.commit()
    guest_headers = {'Authorization': f'Bearer {create_token(guest.id, guest.username)}'}
    sent = AsyncMock()
    monkeypatch.setattr(ws_manager, 'send_to_user', sent)
    monkeypatch.setattr(ws_manager, 'online_users', AsyncMock(return_value=[caster.user_id, guest.id]))
    combat_server_dice(d20=[15, 1, 1], damage=[3])
    first = await post_with_ready_release(client, url, '/move', headers=headers, json=body)
    assert first.status_code == 200 and first.json()['pending_movement'] and not first.json()['reaction_prompt'], first.text
    mine = await client.get(url, headers=guest_headers)
    answer = choice(passenger, combat, mine.json()['turn_states'][passenger.id]['pending_indomitable'], 'decline')
    assert (await client.post(url+'/reaction', headers=headers, json=answer)).status_code == 403
    for entity in (session, passenger):
        await db_session.refresh(entity)
    set_character_control(session, passenger, user_id=caster.user_id)
    await db_session.commit()
    assert (await client.post(url+'/reaction', headers=guest_headers, json=answer)).status_code == 403
    combat_server_dice(d20=[15], damage=[3])
    done = await client.post(url+'/reaction', headers=headers, json=answer)
    assert done.status_code == 200 and not done.json()['pending_movement'], done.text
    packets = [call.args[2] for call in sent.await_args_list]
    assert packets and any(answer['pending_reaction_id'] in str(packet) for packet in packets)
    for packet in [first.json(), mine.json(), done.json(), *packets]:
        for private in ('pending_ready_spell_hit', 'ray_sequence', 'ray_damage', 'return_event_id', '_banishment_return_command'):
            assert private not in str(packet)


@pytest.mark.parametrize('kind', ['character', 'enemy'])
async def test_ready_return_finishes_rays_before_displaced_route_stops(client, db_session,
        shield_battle, combat_turn_intent, combat_server_dice, kind):
    from services.combat_ready_action_service import build_ready_move_payload
    from services.combat_turn_state_service import DEFAULT_TURN_STATE
    session, caster, combat, headers, _, ward = shield_battle
    url, body, source, passenger = await setup(client, db_session, shield_battle, combat_turn_intent, kind=kind)
    combat.turn_states = {**combat.turn_states, ward.id: {**DEFAULT_TURN_STATE, **combat.turn_states.get(ward.id, {}),
        'ready_action': build_ready_move_payload(actor_id=ward.id, actor_name=ward.name,
            target_id=passenger.id, target_name=passenger.name, move_from={'x': 7, 'y': 5},
            move_to={'x': 7, 'y': 4}, move_distance=1)}}
    await db_session.commit()
    combat_server_dice(d20=[15, 1, 1], damage=[3])
    first = await post_with_ready_release(client, url, '/move', headers=headers, json=body)
    assert first.status_code == 200, first.text
    arrival = await client.post(url+'/reaction', headers=headers,
        json=choice(passenger, combat, first.json()['reaction_prompt'], 'decline'))
    assert arrival.status_code == 200 and arrival.json()['reaction_prompt']['trigger'] == 'readied_move', arrival.text
    combat_server_dice(d20=[15], damage=[3])
    done = await client.post(url+'/reaction', headers=headers,
        json=choice(ward, combat, arrival.json()['reaction_prompt'], 'ready_move'))
    assert done.status_code == 200 and not done.json()['pending_movement'], done.text
    root = await client.post(url+'/move', headers=headers, json=body)
    assert root.status_code == 200 and not root.json()['pending_movement'], root.text
    for entity in (ward, passenger, combat):
        await db_session.refresh(entity)
    assert ward.hp_current == 82 and passenger.hp_current == 57
    assert combat.entity_positions[ward.id] == {'x': 7, 'y': 4}
    assert not combat.turn_states[source].get('pending_ready_spell_hit')
