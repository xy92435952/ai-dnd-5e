"""A readied or opportunity hit gives an ally a durable, parented movement."""
import asyncio
from copy import deepcopy

import pytest

from services.combat_movement_maneuvering_service import FRAME
from tests.integration.test_ready_precision import incoming_battle  # noqa: F401
from tests.integration.test_ready_postroll_precision import prepare, trigger
from tests.integration.test_ready_trigger_choice import choice
from tests.integration.test_reaction_sweeping import add_secondary
from tests.integration.test_reaction_pushing import battle, trip_battle, pushing_battle, maneuver_battle  # noqa: F401
from tests.integration.test_authoritative_combat_spells import spell_battle  # noqa: F401
from tests.integration.test_spell_hit_shield import shield_battle  # noqa: F401

pytestmark = pytest.mark.integration


async def setup_ready(client, db, fixture, dice, *, ranged=False, parry=False, self_mover=False, hazard=None):
    session, hero, combat, _, _ = fixture
    actor, move, url, headers = await prepare(client, db, fixture, ranged=ranged)
    actor.class_resources = {**actor.class_resources, 'maneuvers_known': ['maneuvering']}
    hero.class_resources = {'indomitable_remaining': 0}
    hero.known_spells, hero.prepared_spells, hero.spell_slots = [], [], {}
    if parry:
        hero.class_resources.update(maneuvers_known=['parry'], superiority_dice_remaining=2)
    ally = hero if self_mover else await add_secondary(db, session, combat, actor, {'x': 10, 'y': 4})
    if hazard:
        ally.class_resources = {'indomitable_remaining': 1}
        combat.grid_data = {'11_4': deepcopy(hazard)}
    if not self_mover:
        combat.turn_states = {**combat.turn_states, ally.id: {'movement_used': 3, 'action_used': True, 'bonus_action_used': True}}
    combat.turn_states = {**combat.turn_states, 'enemy': {**combat.turn_states.get('enemy', {}), 'reaction_used': True}}
    await db.commit()
    dice(d20=[17], damage=[3])
    first, release = await trigger(client, url, headers, actor, combat, move)
    prompt = first['reaction_prompt']
    assert prompt['maneuver_stage'] == 'hit'
    assert actor.id not in [option['target_id'] for option in prompt['options']]
    command = {**choice(actor, combat, prompt, 'maneuvering_attack'), 'target_id': ally.id}
    dice(d20=[1], damage=[5])
    response = await client.post(url + '/reaction', headers=headers, json=command)
    assert response.status_code == 200 and response.json()['pending_movement'], response.text
    return session, hero, actor, ally, combat, headers, url, move, release, command, response.json()


def movement_choice(ally, combat, prompt, *, decline=False, path=None):
    return {**choice(ally, combat, prompt, 'decline' if decline else 'maneuver_move'),
        **({} if decline else {'maneuver_move_path': path or [{'x': 11, 'y': 4}, {'x': 12, 'y': 4}]})}


@pytest.mark.parametrize('ranged', [False, True])
@pytest.mark.parametrize('decline', [False, True])
async def test_ready_maneuvering_choice_replays_under_original_move(client, db_session, incoming_battle, combat_server_dice, ranged, decline):
    session, hero, actor, ally, combat, headers, url, move, release, command, first = await setup_ready(
        client, db_session, incoming_battle, combat_server_dice, ranged=ranged)
    assert first['reaction_prompt']['trigger'] == 'maneuver_movement'
    await db_session.refresh(hero)
    await db_session.refresh(actor)
    await db_session.refresh(combat)
    assert hero.hp_current == 39 and actor.class_resources['superiority_dice_remaining'] == 2
    assert not combat.turn_states[ally.id].get('reaction_used')
    answer = movement_choice(ally, combat, first['reaction_prompt'], decline=decline)
    if not decline:
        preview = await client.post(url + '/reaction-move-preview', headers=headers, json=answer)
        assert preview.status_code == 200 and preview.json()['budget_ft'] == 15 and preview.json()['cost_ft'] == 10
    replies = await asyncio.gather(*(client.post(url + '/reaction', headers=headers, json=answer) for _ in range(2)))
    assert all(r.status_code == 200 for r in replies), [r.text for r in replies]
    assert replies[0].json() == replies[1].json()
    assert not replies[0].json()['pending_movement']
    await db_session.refresh(combat)
    await db_session.refresh(hero)
    assert combat.entity_positions[ally.id] == {'x': 10 if decline else 12, 'y': 4}
    assert combat.turn_states[ally.id]['movement_used'] == 3 and combat.turn_states[ally.id]['action_used']
    assert combat.turn_states[ally.id].get('reaction_used', False) == (not decline)
    assert hero.hp_current == 39 and not any(s.get(FRAME) for s in combat.turn_states.values())
    for path, body in [('/move', move), ('/reaction', release), ('/reaction', command), ('/reaction', answer)]:
        replay = await client.post(url + path, headers=headers, json=body)
        assert replay.status_code == 200 and not replay.json()['pending_movement'], replay.text


async def test_primary_defense_precedes_ally_choice(client, db_session, incoming_battle, combat_server_dice):
    _, hero, actor, ally, combat, headers, url, _, _, _, first = await setup_ready(
        client, db_session, incoming_battle, combat_server_dice, parry=True)
    assert first['reaction_prompt']['reactor_character_id'] == hero.id
    await db_session.refresh(combat)
    assert FRAME in combat.turn_states[actor.id] and FRAME not in str(first)
    assert 'pending_maneuver_move' not in combat.turn_states[ally.id]
    response = await client.post(url + '/reaction', headers=headers, json=choice(hero, combat, first['reaction_prompt'], 'decline'))
    assert response.status_code == 200 and response.json()['reaction_prompt']['reactor_character_id'] == ally.id, response.text
    response = await client.post(url + '/reaction', headers=headers,
        json=movement_choice(ally, combat, response.json()['reaction_prompt'], decline=True))
    assert response.status_code == 200 and not response.json()['pending_movement'], response.text


@pytest.mark.parametrize('hazard', [False, True])
async def test_original_mover_can_use_the_granted_reaction_move(client, db_session, incoming_battle, combat_server_dice, hazard):
    _, hero, _, ally, combat, headers, url, _, _, _, first = await setup_ready(
        client, db_session, incoming_battle, combat_server_dice, self_mover=True)
    answer = movement_choice(ally, combat, first['reaction_prompt'], path=[{'x': 7, 'y': 6}, {'x': 8, 'y': 6}])
    if hazard:
        from tests.integration.test_pushing_indomitable_hazards import HAZARD
        await db_session.refresh(combat)
        await db_session.refresh(hero)
        combat.grid_data = {'7_6': deepcopy(HAZARD)}
        hero.class_resources = {'indomitable_remaining': 1}
        await db_session.commit()
        combat_server_dice(d20=[1], damage=[4])
    response = await client.post(url + '/reaction', headers=headers, json=answer)
    if hazard:
        assert response.status_code == 200 and response.json()['pending_movement'], response.text
        combat_server_dice(d20=[20], damage=[1])
        response = await client.post(url + '/reaction', headers=headers,
            json=choice(hero, combat, response.json()['reaction_prompt'], 'indomitable'))
    assert response.status_code == 200 and not response.json()['pending_movement'], response.text
    await db_session.refresh(combat)
    assert combat.entity_positions[hero.id] == {'x': 8, 'y': 6} and combat.turn_states[hero.id]['movement_used'] == 1


async def test_ally_hazard_indomitable_restores_original_attack(client, db_session, incoming_battle, combat_server_dice):
    from tests.integration.test_pushing_indomitable_hazards import HAZARD
    _, hero, actor, ally, combat, headers, url, move, release, command, first = await setup_ready(
        client, db_session, incoming_battle, combat_server_dice, hazard=HAZARD)
    answer = movement_choice(ally, combat, first['reaction_prompt'])
    combat_server_dice(d20=[1], damage=[4])
    response = await client.post(url + '/reaction', headers=headers, json=answer)
    assert response.status_code == 200 and response.json()['pending_movement'], response.text
    await db_session.refresh(combat)
    await db_session.refresh(ally)
    assert combat.entity_positions[ally.id] == {'x': 11, 'y': 4} and ally.hp_current == 50
    reroll = choice(ally, combat, response.json()['reaction_prompt'], 'indomitable')
    combat_server_dice(d20=[20], damage=[1])
    response = await client.post(url + '/reaction', headers=headers, json=reroll)
    assert response.status_code == 200 and not response.json()['pending_movement'], response.text
    await db_session.refresh(combat)
    await db_session.refresh(ally)
    await db_session.refresh(hero)
    assert ally.hp_current == 48 and hero.hp_current == 39
    assert combat.entity_positions[ally.id] == {'x': 12, 'y': 4}
    for path, body in [('/move', move), ('/reaction', release), ('/reaction', command), ('/reaction', answer), ('/reaction', reroll)]:
        replay = await client.post(url + path, headers=headers, json=body)
        assert replay.status_code == 200 and not replay.json()['pending_movement'], replay.text


@pytest.mark.parametrize('mode', ['protected', 'other_enemy', 'last_enemy'])
async def test_opportunity_maneuvering_protects_only_hit_enemy_and_retains_ai_move(client, db_session, shield_battle,
        combat_turn_intent, combat_server_dice, monkeypatch, mode):
    from tests.integration.test_opportunity_precision import prepare as prepare_opportunity
    session, actor, combat, headers, url, request, decision = await prepare_opportunity(
        client, db_session, shield_battle, combat_turn_intent, monkeypatch)
    actor.class_resources = {**actor.class_resources, 'maneuvers_known': ['maneuvering']}
    ally = await add_secondary(db_session, session, combat, actor, {'x': 7, 'y': 6})
    enemies = deepcopy(session.game_state['enemies'])
    if mode == 'last_enemy':
        enemies = [{**enemies[0], 'hp_current': 1}]
    if mode == 'other_enemy':
        from tests.integration.test_reaction_move_defenses import add_opportunity_enemy
        enemy = await add_opportunity_enemy(db_session, (session, combat, None, None, None, None, None))
        enemies.append(enemy)
        combat.entity_positions = {**combat.entity_positions, enemy['id']: {'x': 8, 'y': 7}}
    session.game_state = {**session.game_state, 'enemies': enemies}
    await db_session.commit()
    first = await client.post(url + '/ai-turn', headers=headers, json=request)
    assert first.status_code == 200, first.text
    release = choice(actor, combat, first.json()['reaction_prompt'], 'opportunity_attack')
    combat_server_dice(d20=[17], damage=[3])
    first = await client.post(url + '/reaction', headers=headers, json=release)
    assert first.status_code == 200 and first.json()['reaction_prompt']['maneuver_stage'] == 'hit', first.text
    command = {**choice(actor, combat, first.json()['reaction_prompt'], 'maneuvering_attack'), 'target_id': ally.id}
    combat_server_dice(d20=[1], damage=[5])
    first = await client.post(url + '/reaction', headers=headers, json=command)
    assert first.status_code == 200 and first.json()['pending_movement'] and not first.json()['combat_over'], first.text
    answer = movement_choice(ally, combat, first.json()['reaction_prompt'], path=[{'x': 6, 'y': 6}, {'x': 5, 'y': 6}])
    combat_server_dice(d20=[17], damage=[3])
    done = await client.post(url + '/reaction', headers=headers, json=answer)
    assert done.status_code == 200 and not done.json()['pending_movement'], done.text
    if mode != 'last_enemy':
        await db_session.refresh(combat)
    await db_session.refresh(ally)
    await db_session.refresh(session)
    assert ally.hp_current == (47 if mode == 'other_enemy' else 50)
    assert done.json()['entity_positions'][ally.id] == {'x': 5, 'y': 6}
    assert bool(done.json()['combat_over']) == (mode == 'last_enemy')
    assert session.combat_active == (mode != 'last_enemy')
    if mode != 'last_enemy':
        assert not combat.turn_states.get('target', {}).get('reaction_used')
        if mode == 'other_enemy':
            assert combat.turn_states['opportunity-foe']['reaction_used']
        resumed = await client.post(url + '/ai-turn', headers=headers, json=request)
        assert resumed.status_code == 200 and decision.await_count == 1, resumed.text
    for body in (release, command, answer):
        replay = await client.post(url + '/reaction', headers=headers, json=body)
        assert replay.status_code == 200 and not replay.json()['pending_movement'], replay.text


@pytest.mark.parametrize('root_kind', ['normal', 'maneuver'])
@pytest.mark.parametrize('child_kind', ['hazard', 'ready'])
async def test_granted_movement_children_return_through_nested_ready_move(client, db_session, maneuver_battle,
        combat_server_dice, root_kind, child_kind):
    from models import Character
    from tests.integration.test_ready_move_defenses import setup_chain
    from tests.integration.test_ready_postroll_precision import postroll_sentry
    from tests.integration.test_pushing_indomitable_hazards import HAZARD
    session, combat, hero, _, headers, _, _ = maneuver_battle
    url, body, endpoint, ward, caster, _, _, _ = await setup_chain(client, db_session, maneuver_battle, root_kind=root_kind)
    states = deepcopy(combat.turn_states)
    states[str(caster)].pop('ready_action')
    combat.turn_states = states
    actor = await postroll_sentry(db_session, session, combat, hero, ward)
    actor.class_resources = {**actor.class_resources, 'maneuvers_known': ['maneuvering']}
    ward.class_resources = {'indomitable_remaining': 0}
    ally = await add_secondary(db_session, session, combat, actor, {'x': 12, 'y': 5})
    if child_kind == 'hazard':
        ally.class_resources = {'indomitable_remaining': 1}
        combat.grid_data = {'13_5': deepcopy(HAZARD)}
    else:
        watcher = await postroll_sentry(db_session, session, combat, hero, ally)
        combat.entity_positions = {**combat.entity_positions, watcher.id: {'x': 13, 'y': 4}}
        watcher.class_resources = {'maneuvers_known': [], 'superiority_dice_remaining': 0}
    await db_session.commit()
    response = await client.post(url + endpoint, headers=headers, json=body)
    commands, offered, child_seen = [], False, False
    for _ in range(12):
        assert response.status_code == 200, response.text
        prompt = response.json().get('reaction_prompt')
        if not prompt:
            break
        reactor = await db_session.get(Character, prompt['reactor_character_id'])
        if prompt.get('maneuver_stage') == 'hit':
            answer = {**choice(actor, combat, prompt, 'maneuvering_attack'), 'target_id': ally.id}
        elif prompt.get('trigger') == 'maneuver_movement':
            offered = True
            answer = movement_choice(ally, combat, prompt, path=[{'x': 13, 'y': 5}, {'x': 14, 'y': 5}])
        elif prompt.get('trigger', '').startswith('readied_'):
            child_seen |= offered
            answer = choice(reactor, combat, prompt, prompt['options'][0]['type'])
        else:
            child_seen |= offered
            answer = choice(reactor, combat, prompt, 'decline')
        combat_server_dice(d20=[17 if prompt.get('trigger') == 'readied_attack' else 1], damage=[5])
        response = await client.post(url + '/reaction', headers=headers, json=answer)
        commands.append(answer)
    assert offered and child_seen and response.status_code == 200 and not response.json()['pending_movement'], response.text
    await db_session.refresh(combat)
    await db_session.refresh(ally)
    assert combat.entity_positions[ally.id] == {'x': 14, 'y': 5}
    assert ally.hp_current == (45 if child_kind == 'hazard' else 42)
    assert not any(s.get(FRAME) or s.get('pending_movement_continuation') for s in combat.turn_states.values())
    for answer in commands:
        replay = await client.post(url + '/reaction', headers=headers, json=answer)
        assert replay.status_code == 200 and not replay.json()['pending_movement'], replay.text
    replay = await client.post(url + endpoint, headers=headers, json=body)
    assert replay.status_code == 200 and not replay.json().get('pending_movement'), replay.text


@pytest.mark.parametrize('fault_after', [False, True])
async def test_ally_move_commit_failure_keeps_paid_hit_and_one_movement(client, db_session, incoming_battle,
        combat_server_dice, monkeypatch, fault_after):
    from services import state_revision_service
    _, hero, actor, ally, combat, headers, url, _, _, _, first = await setup_ready(
        client, db_session, incoming_battle, combat_server_dice)
    answer = movement_choice(ally, combat, first['reaction_prompt'])
    commit = state_revision_service.commit_revisioned

    async def fault(db, session, **kwargs):
        if db.sync_session.info.get(state_revision_service.COMBAT_BATCH_KEY):
            return await commit(db, session, **kwargs)
        if fault_after:
            await commit(db, session, **kwargs)
        raise RuntimeError('maneuvering response lost')

    monkeypatch.setattr(state_revision_service, 'commit_revisioned', fault)
    with pytest.raises(RuntimeError, match='maneuvering response lost'):
        await client.post(url + '/reaction', headers=headers, json=answer)
    monkeypatch.setattr(state_revision_service, 'commit_revisioned', commit)
    await db_session.refresh(hero)
    await db_session.refresh(combat)
    await db_session.refresh(actor)
    assert hero.hp_current == 39 and actor.class_resources['superiority_dice_remaining'] == 2
    assert combat.entity_positions[ally.id] == {'x': 12 if fault_after else 10, 'y': 4}
    done = await client.post(url + '/reaction', headers=headers, json=answer)
    assert done.status_code == 200 and not done.json()['pending_movement'], done.text
    assert done.json() == (await client.post(url + '/reaction', headers=headers, json=answer)).json()
    await db_session.refresh(combat)
    assert combat.entity_positions[ally.id] == {'x': 12, 'y': 4}


async def test_incapacitated_beneficiary_cannot_strand_primary_defense(client, db_session, incoming_battle, combat_server_dice):
    _, hero, _, ally, combat, headers, url, _, _, _, first = await setup_ready(
        client, db_session, incoming_battle, combat_server_dice, parry=True)
    await db_session.refresh(ally)
    ally.hp_current = 0
    await db_session.commit()
    response = await client.post(url + '/reaction', headers=headers, json=choice(hero, combat, first['reaction_prompt'], 'decline'))
    assert response.status_code == 200 and not response.json()['pending_movement'], response.text
    await db_session.refresh(combat)
    assert not any(s.get(FRAME) or s.get('pending_maneuver_move') for s in combat.turn_states.values())


async def test_multiplayer_beneficiary_owns_move_and_hazard(client, db_session, incoming_battle, combat_server_dice):
    from datetime import datetime
    from uuid import uuid4
    from api.auth import create_token
    from models import User, SessionMember
    from services.character_control_service import set_character_control
    from tests.integration.test_pushing_indomitable_hazards import HAZARD
    session, hero, _, ally, combat, host, url, _, _, command, first = await setup_ready(
        client, db_session, incoming_battle, combat_server_dice, hazard=HAZARD)
    guest = User(id=str(uuid4()), username='maneuvering-ally', password_hash='unused')
    db_session.add(guest)
    await db_session.flush()
    await db_session.refresh(session)
    await db_session.refresh(ally)
    session.is_multiplayer, session.host_user_id = True, hero.user_id
    ally.user_id, ally.is_player = guest.id, True
    set_character_control(session, ally, user_id=guest.id)
    db_session.add_all([SessionMember(session_id=session.id, user_id=hero.user_id, character_id=hero.id,
        role='host', last_seen_at=datetime.utcnow()), SessionMember(session_id=session.id, user_id=guest.id,
        character_id=ally.id, role='player', last_seen_at=datetime.utcnow())])
    await db_session.commit()
    auth = {'Authorization': f'Bearer {create_token(guest.id, guest.username)}'}
    assert 'pending_maneuver_move' not in str((await client.get(url, headers=host)).json())
    view = (await client.get(url, headers=auth)).json()
    answer = movement_choice(ally, combat, view['turn_states'][ally.id]['pending_maneuver_move'])
    assert (await client.post(url + '/reaction', headers=host, json=answer)).status_code == 403
    combat_server_dice(d20=[1], damage=[4])
    response = await client.post(url + '/reaction', headers=auth, json=answer)
    assert response.status_code == 200 and response.json()['pending_movement'], response.text
    assert 'pending_indomitable' not in str((await client.get(url, headers=host)).json())
    reroll = choice(ally, combat, response.json()['reaction_prompt'], 'indomitable')
    assert (await client.post(url + '/reaction', headers=host, json=reroll)).status_code == 403
    combat_server_dice(d20=[20], damage=[1])
    done = await client.post(url + '/reaction', headers=auth, json=reroll)
    assert done.status_code == 200 and not done.json()['pending_movement'], done.text
    assert not (await client.post(url + '/reaction', headers=host, json=command)).json()['pending_movement']


async def test_granted_movement_returns_to_original_pushing_attack(client, db_session, pushing_battle, combat_server_dice):
    from models import Character
    from tests.integration.test_pushing_indomitable_hazards import prepare_hit, HAZARD
    from tests.integration.test_ready_postroll_precision import postroll_sentry
    session, combat, hero, ward, headers, url, _ = pushing_battle
    body = await prepare_hit(client, pushing_battle, combat_server_dice)
    for entity in (session, combat, hero, ward):
        await db_session.refresh(entity)
    combat.grid_data = {'13_5': deepcopy(HAZARD)}
    actor = await postroll_sentry(db_session, session, combat, hero, ward)
    actor.class_resources = {**actor.class_resources, 'maneuvers_known': ['maneuvering']}
    ward.class_resources = {'indomitable_remaining': 0}
    ally = await add_secondary(db_session, session, combat, actor, {'x': 12, 'y': 5})
    ally.class_resources = {'indomitable_remaining': 1}
    await db_session.commit()
    first = await client.post(url + '/damage-roll', headers=headers, json=body)
    response, offered, hazard_seen, commands = first, False, False, []
    for _ in range(10):
        assert response.status_code == 200, response.text
        prompt = response.json().get('reaction_prompt')
        if not prompt:
            break
        reactor = await db_session.get(Character, prompt['reactor_character_id'])
        if prompt.get('maneuver_stage') == 'hit':
            answer = {**choice(actor, combat, prompt, 'maneuvering_attack'), 'target_id': ally.id}
        elif prompt.get('trigger') == 'maneuver_movement':
            offered = True
            answer = movement_choice(ally, combat, prompt, path=[{'x': 13, 'y': 5}, {'x': 14, 'y': 5}])
        elif prompt.get('trigger') == 'readied_attack':
            answer = choice(reactor, combat, prompt)
        else:
            hazard_seen |= offered
            answer = choice(reactor, combat, prompt, 'decline')
        combat_server_dice(d20=[17 if prompt.get('trigger') == 'readied_attack' else 1], damage=[5])
        response = await client.post(url + '/reaction', headers=headers, json=answer)
        commands.append(answer)
    assert offered and hazard_seen and response.status_code == 200 and not response.json()['pending_movement'], response.text
    final = await client.post(url + '/damage-roll', headers=headers, json=body)
    assert final.status_code == 200 and not final.json()['pending_pushing'], final.text
    assert final.json()['damage_roll'] == first.json()['damage_roll'] and final.json()['total_damage'] == first.json()['total_damage']
    assert final.json()['maneuver_effect']['distance_ft'] == 15
    for answer in commands:
        replay = await client.post(url + '/reaction', headers=headers, json=answer)
        assert replay.status_code == 200 and not replay.json()['pending_movement'], replay.text
