"""Pushing reaction hits keep the paid attack and the interrupted movement."""
import asyncio
from copy import deepcopy

import pytest

from services.combat_pushing_service import plan_push
from models import Character
from tests.integration.test_ready_hit_maneuvers import stage, incoming_battle  # noqa: F401
from tests.integration.test_ready_hit_maneuvers import battle, trip_battle, pushing_battle, maneuver_battle  # noqa: F401
from tests.integration.test_opportunity_hit_maneuvers import setup as setup_opportunity
from tests.integration.test_authoritative_combat_spells import spell_battle  # noqa: F401
from tests.integration.test_spell_hit_shield import shield_battle  # noqa: F401
from tests.integration.test_ready_trigger_choice import choice

pytestmark = pytest.mark.integration


def select(actor, combat, prompt, distance=15):
    assert any(opt.get('maneuver_distance_ft') == distance for opt in prompt['options'])
    return {**choice(actor, combat, prompt, 'pushing_attack'), 'maneuver_distance_ft': distance}


@pytest.mark.parametrize('ranged', [False, True])
@pytest.mark.parametrize('distance,save', [(0, 1), (5, 1), (15, 1), (15, 20)])
async def test_ready_push_returns_to_original_move_once(client, db_session, incoming_battle, combat_server_dice, ranged, distance, save):
    session, hero, actor, combat, headers, url, move, release, prompt = await stage(
        client, db_session, incoming_battle, combat_server_dice, 'pushing', ranged=ranged)
    await db_session.refresh(combat)
    plan = plan_push(combat, source_id=actor.id, target_id=hero.id, distance_ft=distance)
    command = select(actor, combat, prompt, distance)
    combat_server_dice(d20=[save], damage=[5])
    replies = await asyncio.gather(*(client.post(url + '/reaction', headers=headers, json=command) for _ in range(2)))
    assert all(r.status_code == 200 for r in replies), [r.text for r in replies]
    assert replies[0].json() == replies[1].json()
    result = replies[0].json()
    assert not result['pending_movement'], result
    effect = result['movement_result']['ready_action_results'][0]['maneuver_effect']
    assert effect['distance_ft'] == (0 if save == 20 else plan['distance_ft'])
    await db_session.refresh(combat)
    await db_session.refresh(hero)
    await db_session.refresh(actor)
    assert hero.hp_current == 39 and actor.class_resources['superiority_dice_remaining'] == 2
    assert combat.entity_positions[hero.id] == (plan['from'] if save == 20 else plan['to'])
    assert combat.turn_states[hero.id]['movement_used'] == 1
    for path, body in [('/move', move), ('/reaction', release), ('/reaction', command)]:
        replay = await client.post(url + path, headers=headers, json=body)
        assert replay.status_code == 200 and not replay.json()['pending_movement'], replay.text


async def test_opportunity_push_cancels_untraversed_step(client, db_session, shield_battle,
        combat_turn_intent, combat_server_dice, monkeypatch):
    session, actor, combat, headers, url, request, decision, trigger, prompt = await setup_opportunity(
        client, db_session, shield_battle, combat_turn_intent, combat_server_dice, monkeypatch, 'pushing')
    await db_session.refresh(combat)
    await db_session.refresh(session)
    hp_before = session.game_state['enemies'][0]['hp_current']
    plan = plan_push(combat, source_id=actor.id, target_id=prompt['target_id'], distance_ft=15)
    command = select(actor, combat, prompt)
    combat_server_dice(d20=[1], damage=[5])
    response = await client.post(url + '/reaction', headers=headers, json=command)
    assert response.status_code == 200, response.text
    assert not response.json()['pending_movement'], response.text
    await db_session.refresh(combat)
    await db_session.refresh(session)
    assert combat.entity_positions[prompt['target_id']] == plan['to']
    assert combat.turn_states[prompt['target_id']]['movement_used'] == 1
    assert session.game_state['enemies'][0]['hp_current'] == hp_before - 11
    assert decision.await_count == 1
    resumed = await client.post(url + '/ai-turn', headers=headers, json=request)
    assert resumed.status_code == 200 and decision.await_count == 1, resumed.text


async def test_primary_parry_then_push(client, db_session, incoming_battle, combat_server_dice):
    session, hero, actor, combat, headers, url, move, release, prompt = await stage(client, db_session,
        incoming_battle, combat_server_dice, 'pushing', resources={'maneuvers_known': ['parry'], 'superiority_dice_remaining': 2})
    command = select(actor, combat, prompt)
    combat_server_dice(d20=[1], damage=[5])
    waiting = await client.post(url + '/reaction', headers=headers, json=command)
    assert waiting.status_code == 200 and waiting.json()['pending_movement'], waiting.text
    await db_session.refresh(combat)
    assert combat.entity_positions[hero.id] == {'x': 6, 'y': 5}
    assert 'pending_movement_push' not in str(waiting.json())
    response = await client.post(url + '/reaction', headers=headers, json=choice(hero, combat, waiting.json()['reaction_prompt'], 'decline'))
    assert response.status_code == 200 and not response.json()['pending_movement'], response.text
    await db_session.refresh(combat)
    assert combat.entity_positions[hero.id] == {'x': 9, 'y': 8}
    assert not any(state.get('pending_movement_push') for state in combat.turn_states.values())


@pytest.mark.parametrize('kind', ['save', 'concentration'])
async def test_push_hazard_choice_returns_to_ready_attack(client, db_session, incoming_battle, combat_server_dice, kind):
    from tests.integration.test_pushing_indomitable_hazards import HAZARD
    session, hero, combat, _, _ = incoming_battle
    hazard = deepcopy(HAZARD)
    if kind == 'concentration':
        hazard.pop('save_dc')
        hero.concentration = 'Bless'
    combat.grid_data = {'7_6': hazard}
    await db_session.commit()
    session, hero, actor, combat, headers, url, move, release, prompt = await stage(client, db_session,
        incoming_battle, combat_server_dice, 'pushing', resources={'indomitable_remaining': 1})
    if kind == 'concentration':
        hero.concentration = 'Bless'
        await db_session.commit()
    command = select(actor, combat, prompt)
    combat_server_dice(d20=[1, 20, 1] if kind == 'concentration' else [1, 1], damage=[5, 4])
    first = await client.post(url + '/reaction', headers=headers, json=command)
    assert first.status_code == 200 and first.json()['pending_movement'], first.text
    save_command = choice(hero, combat, first.json()['reaction_prompt'], 'decline')
    waiting = await client.post(url + '/reaction', headers=headers, json=save_command)
    assert waiting.status_code == 200 and waiting.json()['pending_movement'], waiting.text
    await db_session.refresh(combat)
    await db_session.refresh(hero)
    assert combat.entity_positions[hero.id] == {'x': 7, 'y': 6}
    assert hero.hp_current == (39 if kind == 'save' else 35)
    assert 'movement_depth' not in str(waiting.json()['reaction_prompt'])
    hazard_command = choice(hero, combat, waiting.json()['reaction_prompt'], 'indomitable')
    combat_server_dice(d20=[20], damage=[1])
    done = await client.post(url + '/reaction', headers=headers, json=hazard_command)
    assert done.status_code == 200 and not done.json()['pending_movement'], done.text
    await db_session.refresh(combat)
    await db_session.refresh(hero)
    assert combat.entity_positions[hero.id] == {'x': 9, 'y': 8}
    assert hero.hp_current == (37 if kind == 'save' else 35)
    assert hero.class_resources['indomitable_remaining'] == 0
    if kind == 'concentration':
        assert hero.concentration == 'Bless'
    effect = done.json()['movement_result']['ready_action_results'][0]['maneuver_effect']
    assert effect['distance_ft'] == 15 and len(effect['hazards']) == 1
    assert not any(state.get('pending_movement_continuation') for state in combat.turn_states.values())
    for path, body in [('/move', move), ('/reaction', release), ('/reaction', command), ('/reaction', save_command), ('/reaction', hazard_command)]:
        replay = await client.post(url + path, headers=headers, json=body)
        assert replay.status_code == 200 and not replay.json()['pending_movement'], replay.text


async def test_push_pauses_for_another_ready_attack_and_its_defense(client, db_session, incoming_battle, combat_server_dice):
    from tests.integration.test_ready_postroll_precision import postroll_sentry, prepare, trigger
    session, hero, combat, _, _ = incoming_battle
    actor, move, url, headers = await prepare(client, db_session, incoming_battle)
    actor.class_resources = {**actor.class_resources, 'maneuvers_known': ['pushing']}
    hero.class_resources = {'indomitable_remaining': 0}
    hero.known_spells, hero.prepared_spells, hero.spell_slots = [], [], {}
    sentry = await postroll_sentry(db_session, session, combat, hero, hero)
    sentry.equipment = {'weapons': [{'name': 'Longsword', 'equipped': True}]}
    sentry.class_resources = {'maneuvers_known': [], 'superiority_dice_remaining': 0, 'indomitable_remaining': 0}
    states = deepcopy(combat.turn_states)
    states[sentry.id]['ready_action'].update(is_ranged=False, trigger_match='enters_reach')
    combat.turn_states = states
    combat.entity_positions = {**combat.entity_positions, sentry.id: {'x': 8, 'y': 6}}
    await db_session.commit()
    combat_server_dice(d20=[17], damage=[3])
    first, release = await trigger(client, url, headers, actor, combat, move)
    prompt = first['reaction_prompt']
    combat_server_dice(d20=[1], damage=[5])
    response = await client.post(url + '/reaction', headers=headers, json=select(actor, combat, prompt))
    assert response.status_code == 200 and response.json()['pending_movement'], response.text
    await db_session.refresh(combat)
    await db_session.refresh(hero)
    assert hero.hp_current == 39 and combat.entity_positions[hero.id] == {'x': 7, 'y': 6}
    prompt = response.json()['reaction_prompt']
    assert prompt['reactor_character_id'] == sentry.id and prompt['trigger'] == 'readied_attack'
    # A defense appears after the nested release, not before the original push.
    hero.class_resources = {**hero.class_resources, 'maneuvers_known': ['parry'], 'superiority_dice_remaining': 2}
    await db_session.commit()
    command = choice(sentry, combat, prompt)
    combat_server_dice(d20=[17], damage=[3])
    response = await client.post(url + '/reaction', headers=headers, json=command)
    assert response.status_code == 200 and response.json()['pending_movement'], response.text
    defense = choice(hero, combat, response.json()['reaction_prompt'], 'decline')
    response = await client.post(url + '/reaction', headers=headers, json=defense)
    assert response.status_code == 200 and not response.json()['pending_movement'], response.text
    await db_session.refresh(hero)
    await db_session.refresh(combat)
    assert hero.hp_current == 33 and combat.entity_positions[hero.id] == {'x': 9, 'y': 8}
    effect = response.json()['movement_result']['ready_action_results'][0]['maneuver_effect']
    assert effect['distance_ft'] == 15 and len(effect['ready_action_results']) == 1
    for path, body in [('/move', move), ('/reaction', release), ('/reaction', command), ('/reaction', defense)]:
        replay = await client.post(url + path, headers=headers, json=body)
        assert replay.status_code == 200 and not replay.json()['pending_movement'], replay.text


async def finish_push_choices(client, db, url, headers, combat, response, dice):
    commands, effects = [], []
    for _ in range(10):
        assert response.status_code == 200, response.text
        prompt = response.json().get('reaction_prompt')
        if not prompt:
            break
        reactor = await db.get(Character, prompt['reactor_character_id'])
        if prompt.get('maneuver_stage') == 'hit':
            body = select(reactor, combat, prompt)
            effects.append('push')
        elif prompt.get('trigger', '').startswith('readied_'):
            body = choice(reactor, combat, prompt, prompt['options'][0]['type'])
        else:
            body = choice(reactor, combat, prompt, 'decline')
        dice(d20=[17 if prompt.get('trigger') == 'readied_attack' else 1], damage=[5])
        response = await client.post(url + '/reaction', headers=headers, json=body)
        commands.append(body)
    assert effects == ['push'] and response.status_code == 200 and not response.json().get('pending_movement'), response.text
    for body in commands:
        replay = await client.post(url + '/reaction', headers=headers, json=body)
        assert replay.status_code == 200 and not replay.json().get('pending_movement'), replay.text
    return response.json()


@pytest.mark.parametrize('root_kind', ['normal', 'maneuver'])
@pytest.mark.parametrize('hazard', [False, True])
async def test_push_returns_through_nested_ready_move(client, db_session, maneuver_battle, combat_server_dice, root_kind, hazard):
    from tests.integration.test_ready_move_defenses import setup_chain
    from tests.integration.test_ready_postroll_precision import postroll_sentry
    session, combat, hero, _, headers, _, _ = maneuver_battle
    url, body, endpoint, ward, caster, carrier, path, _ = await setup_chain(client, db_session,
        maneuver_battle, root_kind=root_kind)
    states = deepcopy(combat.turn_states)
    states[str(caster)].pop('ready_action')
    combat.turn_states = states
    actor = await postroll_sentry(db_session, session, combat, hero, ward)
    actor.class_resources = {**actor.class_resources, 'maneuvers_known': ['pushing']}
    ward.class_resources = {'indomitable_remaining': 0}
    if hazard:
        from types import SimpleNamespace
        from tests.integration.test_pushing_indomitable_hazards import HAZARD
        from services.character_control_service import set_character_control
        ward.char_class, ward.subclass, ward.level = 'Fighter', 'Champion', 10
        ward.class_resources = {'indomitable_remaining': 1}
        set_character_control(session, ward, user_id=hero.user_id)
        offset = {axis: combat.entity_positions[ward.id][axis] - combat.entity_positions[carrier.id][axis] for axis in ('x', 'y')}
        first_point = {axis: path[0][axis] + offset[axis] for axis in ('x', 'y')}
        plan = plan_push(SimpleNamespace(entity_positions={**combat.entity_positions, ward.id: first_point}, grid_data={}),
            source_id=actor.id, target_id=ward.id, distance_ft=15)
        landing = plan['path'][0]
        combat.grid_data = {f"{landing['x']}_{landing['y']}": deepcopy(HAZARD)}
    hp_before = ward.hp_current
    await db_session.commit()
    first = await client.post(url + endpoint, headers=headers, json=body)
    await finish_push_choices(client, db_session, url, headers, combat, first, combat_server_dice)
    await db_session.refresh(combat)
    await db_session.refresh(ward)
    assert 'grappled' not in (ward.conditions or [])
    assert ward.hp_current == hp_before - 13 - (5 if hazard else 0)
    assert not any(s.get('pending_movement_continuation') or s.get('pending_movement_push') for s in combat.turn_states.values())
    replay = await client.post(url + endpoint, headers=headers, json=body)
    assert replay.status_code == 200 and not replay.json().get('pending_movement'), replay.text


@pytest.mark.parametrize('hazard', [False, True])
async def test_nested_reaction_push_returns_to_original_push_damage(client, db_session, pushing_battle, combat_server_dice, hazard):
    from tests.integration.test_pushing_indomitable_hazards import prepare_hit
    from tests.integration.test_ready_postroll_precision import postroll_sentry
    session, combat, hero, ward, headers, url, _ = pushing_battle
    body = await prepare_hit(client, pushing_battle, combat_server_dice)
    for entity in (session, combat, hero, ward):
        await db_session.refresh(entity)
    combat.grid_data = {}
    actor = await postroll_sentry(db_session, session, combat, hero, ward)
    actor.class_resources = {**actor.class_resources, 'maneuvers_known': ['pushing']}
    ward.class_resources = {'indomitable_remaining': int(hazard)}
    if hazard:
        from tests.integration.test_pushing_indomitable_hazards import HAZARD
        # The first push enters (5, 7); the readied hit then pushes diagonally
        # from the sentry at (2, 5), crossing (6, 8) under the same mover twice.
        combat.grid_data = {'6_8': deepcopy(HAZARD)}
    await db_session.commit()
    first = await client.post(url + '/damage-roll', headers=headers, json=body)
    await finish_push_choices(client, db_session, url, headers, combat, first, combat_server_dice)
    final = await client.post(url + '/damage-roll', headers=headers, json=body)
    assert final.status_code == 200 and not final.json()['pending_pushing'], final.text
    assert final.json()['damage_roll'] == first.json()['damage_roll']
    assert final.json()['total_damage'] == first.json()['total_damage']
    assert final.json()['maneuver_effect']['blocked_by'] == 'interrupted'


@pytest.mark.parametrize('fault_after', [False, True])
async def test_saved_push_survives_defense_commit_failure(client, db_session, incoming_battle, combat_server_dice, monkeypatch, fault_after):
    from services import state_revision_service
    session, hero, actor, combat, headers, url, move, release, prompt = await stage(client, db_session,
        incoming_battle, combat_server_dice, 'pushing', resources={'maneuvers_known': ['parry'], 'superiority_dice_remaining': 2})
    command = select(actor, combat, prompt)
    combat_server_dice(d20=[1], damage=[5])
    response = await client.post(url + '/reaction', headers=headers, json=command)
    assert response.status_code == 200, response.text
    answer = choice(hero, combat, response.json()['reaction_prompt'], 'decline')
    commit = state_revision_service.commit_revisioned

    async def fault(db, session, **kwargs):
        if db.sync_session.info.get(state_revision_service.COMBAT_BATCH_KEY):
            return await commit(db, session, **kwargs)
        if fault_after:
            await commit(db, session, **kwargs)
        raise RuntimeError('pushing response lost')

    monkeypatch.setattr(state_revision_service, 'commit_revisioned', fault)
    with pytest.raises(RuntimeError, match='pushing response lost'):
        await client.post(url + '/reaction', headers=headers, json=answer)
    monkeypatch.setattr(state_revision_service, 'commit_revisioned', commit)
    await db_session.refresh(hero)
    await db_session.refresh(combat)
    assert hero.hp_current == (39 if fault_after else 50)
    assert combat.entity_positions[hero.id] == ({'x': 9, 'y': 8} if fault_after else {'x': 6, 'y': 5})
    combat_server_dice(d20=[20], damage=[1])
    done = await client.post(url + '/reaction', headers=headers, json=answer)
    assert done.status_code == 200 and not done.json()['pending_movement'], done.text
    assert done.json() == (await client.post(url + '/reaction', headers=headers, json=answer)).json()
    await db_session.refresh(hero)
    await db_session.refresh(actor)
    assert hero.hp_current == 39 and actor.class_resources['superiority_dice_remaining'] == 2


@pytest.mark.parametrize('invalid', ['distance', 'resource', 'position'])
async def test_invalid_push_cannot_spend_or_hurt(client, db_session, incoming_battle, combat_server_dice, invalid):
    session, hero, actor, combat, headers, url, _, _, prompt = await stage(client, db_session,
        incoming_battle, combat_server_dice, 'pushing')
    command = select(actor, combat, prompt)
    if invalid == 'distance':
        command['maneuver_distance_ft'] = 10.5
    elif invalid == 'resource':
        await db_session.refresh(actor)
        actor.class_resources = {**actor.class_resources, 'superiority_dice_remaining': 0}
    else:
        await db_session.refresh(combat)
        combat.entity_positions = {**combat.entity_positions, hero.id: {'x': 9, 'y': 10}}
    await db_session.commit()
    rejected = await client.post(url + '/reaction', headers=headers, json=command)
    assert rejected.status_code in {409, 422}, rejected.text
    await db_session.refresh(hero)
    await db_session.refresh(actor)
    assert hero.hp_current == 50 and actor.class_resources['superiority_dice_remaining'] == (0 if invalid == 'resource' else 3)


async def test_multiplayer_push_and_hazard_choices_remain_private(client, db_session, incoming_battle, combat_server_dice):
    from datetime import datetime
    from uuid import uuid4
    from api.auth import create_token
    from models import User, SessionMember
    from services.character_control_service import set_character_control
    from tests.integration.test_pushing_indomitable_hazards import HAZARD
    session, hero, actor, combat, host, url, _, _, prompt = await stage(client, db_session,
        incoming_battle, combat_server_dice, 'pushing', resources={'indomitable_remaining': 1})
    guest = User(id=str(uuid4()), username='pushing-attacker', password_hash='unused')
    db_session.add(guest)
    await db_session.flush()
    await db_session.refresh(session)
    await db_session.refresh(combat)
    await db_session.refresh(actor)
    combat.grid_data = {'7_6': deepcopy(HAZARD)}
    session.is_multiplayer, session.host_user_id = True, hero.user_id
    actor.user_id, actor.is_player = guest.id, True
    set_character_control(session, actor, user_id=guest.id)
    db_session.add_all([SessionMember(session_id=session.id, user_id=hero.user_id, character_id=hero.id,
        role='host', last_seen_at=datetime.utcnow()), SessionMember(session_id=session.id, user_id=guest.id,
        character_id=actor.id, role='player', last_seen_at=datetime.utcnow())])
    await db_session.commit()
    auth = {'Authorization': f'Bearer {create_token(guest.id, guest.username)}'}
    command = select(actor, combat, prompt)
    assert (await client.post(url + '/reaction', headers=host, json=command)).status_code == 403
    combat_server_dice(d20=[1, 1], damage=[5, 4])
    response = await client.post(url + '/reaction', headers=auth, json=command)
    assert response.status_code == 200 and response.json()['reaction_prompt'] is None, response.text
    for index in range(2):
        view = (await client.get(url, headers=host)).json()
        prompt = view['turn_states'][hero.id]['pending_indomitable']
        assert 'pending_indomitable' not in str((await client.get(url, headers=auth)).json())
        assert 'pending_movement_push' not in str(view) and 'outer_frames' not in str(view)
        answer = choice(hero, combat, prompt, 'decline' if index == 0 else 'indomitable')
        assert (await client.post(url + '/reaction', headers=auth, json=answer)).status_code == 403
        if index:
            combat_server_dice(d20=[20], damage=[1])
        response = await client.post(url + '/reaction', headers=host, json=answer)
        assert response.status_code == 200, response.text
    assert not response.json()['pending_movement']
    await db_session.refresh(hero)
    await db_session.refresh(combat)
    assert hero.hp_current == 37 and combat.entity_positions[hero.id] == {'x': 9, 'y': 8}
    assert not (await client.post(url + '/reaction', headers=auth, json=command)).json()['pending_movement']
