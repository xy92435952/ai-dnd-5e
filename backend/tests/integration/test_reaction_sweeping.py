"""Sweeping adds one saved superiority die to a second reaction-attack target."""
import asyncio
from copy import deepcopy
from uuid import uuid4

import pytest

from models import Character
from services.character_control_service import set_character_control
from services.combat_movement_precision_service import FRAME as HIT_FRAME
from services.combat_movement_sweeping_service import FRAME
from tests.integration.test_ready_precision import incoming_battle  # noqa: F401
from tests.integration.test_ready_postroll_precision import prepare as prepare_ready, trigger
from tests.integration.test_ready_trigger_choice import choice
from tests.integration.test_opportunity_precision import prepare as prepare_opportunity
from tests.integration.test_authoritative_combat_spells import spell_battle  # noqa: F401
from tests.integration.test_spell_hit_shield import shield_battle  # noqa: F401
from tests.integration.test_ready_hit_maneuvers import maneuver_battle, pushing_battle, trip_battle, battle  # noqa: F401

pytestmark = pytest.mark.integration


async def add_secondary(db, session, combat, actor, position, *, defense=None):
    target = Character(id=str(uuid4()), session_id=session.id, user_id=actor.user_id,
        name='Sweep target', race='Human', char_class='Fighter', subclass='Battle Master', level=10,
        hp_current=50, is_player=False, ability_scores={'str': 10, 'dex': 14, 'con': 10, 'int': 10, 'wis': 10, 'cha': 10},
        derived={'hp_max': 50, 'ac': 20, 'ability_modifiers': {'str': 0, 'dex': 2, 'con': 0}, 'proficiency_bonus': 4},
        conditions=[], class_resources={'indomitable_remaining': 0}, equipment={}, known_spells=[])
    if defense == 'shield':
        target.subclass = 'Eldritch Knight'
        target.known_spells, target.prepared_spells, target.spell_slots = ['Shield'], ['Shield'], {'1st': 1}
    if defense == 'parry':
        target.class_resources = {**target.class_resources, 'maneuvers_known': ['parry'], 'superiority_dice_remaining': 2}
    if defense == 'concentration':
        target.concentration = 'Bless'
        target.class_resources = {'indomitable_remaining': 1}
    db.add(target)
    set_character_control(session, target, user_id=session.user_id)
    session.game_state = {**session.game_state, 'companion_ids': [*session.game_state.get('companion_ids', []), target.id]}
    combat.turn_order = [*combat.turn_order, {'character_id': target.id, 'name': target.name, 'is_enemy': False}]
    combat.entity_positions = {**combat.entity_positions, target.id: position}
    return target


async def ready_case(client, db, fixture, dice, *, enemy=False, defense=None, ac=20, critical=False, primary_defense=False, ranged=False):
    session, hero, combat, _, _ = fixture
    actor, move, url, headers = await prepare_ready(client, db, fixture, ranged=ranged)
    actor.class_resources = {**actor.class_resources, 'maneuvers_known': ['sweeping']}
    hero.class_resources = {'indomitable_remaining': 0}
    if primary_defense:
        hero.class_resources.update(maneuvers_known=['parry'], superiority_dice_remaining=2)
    if enemy:
        enemies = deepcopy(session.game_state['enemies'])
        enemies[0]['derived']['ac'] = ac
        session.game_state = {**session.game_state, 'enemies': enemies}
        target = enemies[0]
        target_id = str(target['id'])
    else:
        target = await add_secondary(db, session, combat, actor, {'x': 6, 'y': 4}, defense=defense)
        target_id = target.id
        target.derived = {**target.derived, 'ac': ac}
    await db.commit()
    dice(d20=[20 if critical else 17], damage=[3, 3])
    response, release = await trigger(client, url, headers, actor, combat, move)
    return session, hero, actor, target, target_id, combat, headers, url, move, release, response


def sweep_choice(actor, combat, prompt, target_id):
    assert any(opt['type'] == 'sweeping_attack' and opt['target_id'] == target_id for opt in prompt['options'])
    return {**choice(actor, combat, prompt, 'sweeping_attack'), 'target_id': target_id}


@pytest.mark.parametrize('mode', ['enemy_hit', 'enemy_miss', 'enemy_critical', 'character_hit', 'character_miss', 'character_critical'])
async def test_ready_sweeps_second_target_without_adding_to_primary_damage(client, db_session, incoming_battle,
        combat_server_dice, mode):
    enemy, miss, critical = mode.startswith('enemy'), mode.endswith('miss'), mode.endswith('critical')
    session, hero, actor, target, target_id, combat, headers, url, move, release, response = await ready_case(
        client, db_session, incoming_battle, combat_server_dice, enemy=enemy, ac=40 if miss or critical else 20, critical=critical)
    hp = target['hp_current'] if enemy else target.hp_current
    prompt = response['reaction_prompt']
    command = sweep_choice(actor, combat, prompt, target_id)
    combat_server_dice(d20=[1], damage=[5])
    replies = await asyncio.gather(*(client.post(url + '/reaction', headers=headers, json=command) for _ in range(2)))
    assert all(r.status_code == 200 for r in replies), [r.text for r in replies]
    assert replies[0].json() == replies[1].json()
    final = replies[0].json()
    assert not final['pending_movement'] and FRAME not in str(final)
    ready = final['movement_result']['ready_action_results'][0]
    assert ready['damage'] == (9 if critical else 6)
    assert ready['sweeping_attack']['total_damage'] == (0 if miss else 5)
    assert ready['sweeping_attack']['damage_roll']['total'] == 5 and final['dice_roll']['count'] == 1
    await db_session.refresh(hero)
    await db_session.refresh(actor)
    await db_session.refresh(session)
    actual = next(e['hp_current'] for e in session.game_state['enemies'] if str(e['id']) == target_id) if enemy else None
    if not enemy:
        await db_session.refresh(target)
        actual = target.hp_current
    assert actual == hp - (0 if miss else 5) and hero.hp_current == 50 - ready['damage']
    assert actor.class_resources['superiority_dice_remaining'] == 2
    for path, payload in (('/move', move), ('/reaction', release), ('/reaction', command)):
        replay = await client.post(url + path, headers=headers, json=payload)
        assert replay.status_code == 200 and not replay.json()['pending_movement'], replay.text


@pytest.mark.parametrize('defense', ['shield', 'parry', 'concentration'])
async def test_secondary_choice_keeps_original_movement_and_primary_damage(client, db_session, incoming_battle,
        combat_server_dice, defense):
    _, hero, actor, target, target_id, combat, headers, url, move, release, response = await ready_case(
        client, db_session, incoming_battle, combat_server_dice, defense=defense)
    command = sweep_choice(actor, combat, response['reaction_prompt'], target_id)
    combat_server_dice(d20=[1], damage=[5])
    response = await client.post(url + '/reaction', headers=headers, json=command)
    assert response.status_code == 200 and response.json()['pending_movement'], response.text
    prompt = response.json()['reaction_prompt']
    assert prompt['reactor_character_id'] == target.id and FRAME not in str(response.json())
    await db_session.refresh(hero)
    await db_session.refresh(target)
    assert hero.hp_current == 44 and target.hp_current == (45 if defense == 'concentration' else 50)
    answer = choice(target, combat, prompt, 'indomitable' if defense == 'concentration' else defense)
    combat_server_dice(d20=[20], damage=[3])
    response = await client.post(url + '/reaction', headers=headers, json=answer)
    assert response.status_code == 200 and not response.json()['pending_movement'], response.text
    summary = response.json()['movement_result']['ready_action_results'][0]['sweeping_attack']
    assert summary['total_damage'] == (5 if defense == 'concentration' else 0)
    await db_session.refresh(target)
    await db_session.refresh(hero)
    await db_session.refresh(combat)
    assert target.hp_current == (45 if defense == 'concentration' else 50) and hero.hp_current == 44
    assert FRAME not in combat.turn_states[actor.id]
    if defense == 'concentration':
        assert target.concentration == 'Bless' and target.class_resources['indomitable_remaining'] == 0
    for path, payload in (('/move', move), ('/reaction', release), ('/reaction', command), ('/reaction', answer)):
        replay = await client.post(url + path, headers=headers, json=payload)
        assert replay.status_code == 200 and not replay.json()['pending_movement'], replay.text


async def test_primary_defense_finishes_before_secondary_defense(client, db_session, incoming_battle, combat_server_dice):
    _, hero, actor, target, target_id, combat, headers, url, move, release, first = await ready_case(
        client, db_session, incoming_battle, combat_server_dice, defense='shield', primary_defense=True)
    command = sweep_choice(actor, combat, first['reaction_prompt'], target_id)
    combat_server_dice(d20=[1], damage=[5])
    response = await client.post(url + '/reaction', headers=headers, json=command)
    assert response.status_code == 200, response.text
    assert response.json()['reaction_prompt']['reactor_character_id'] == hero.id
    await db_session.refresh(hero)
    await db_session.refresh(target)
    assert hero.hp_current == 50 and target.hp_current == 50
    primary = choice(hero, combat, response.json()['reaction_prompt'], 'decline')
    response = await client.post(url + '/reaction', headers=headers, json=primary)
    assert response.status_code == 200, response.text
    assert response.json()['reaction_prompt']['reactor_character_id'] == target.id
    await db_session.refresh(hero)
    await db_session.refresh(target)
    assert hero.hp_current == 44 and target.hp_current == 50
    secondary = choice(target, combat, response.json()['reaction_prompt'], 'shield')
    response = await client.post(url + '/reaction', headers=headers, json=secondary)
    assert response.status_code == 200 and not response.json()['pending_movement'], response.text
    ready = response.json()['movement_result']['ready_action_results'][0]
    assert ready['damage'] == 6 and ready['sweeping_attack']['total_damage'] == 0
    for original in (release, command, primary, secondary):
        replay = await client.post(url + '/reaction', headers=headers, json=original)
        assert replay.status_code == 200 and not replay.json()['pending_movement'], replay.text


async def test_secondary_shield_does_not_block_original_natural_twenty(client, db_session, incoming_battle, combat_server_dice):
    _, hero, actor, target, target_id, combat, headers, url, _, _, first = await ready_case(
        client, db_session, incoming_battle, combat_server_dice, defense='shield', critical=True, ac=40)
    combat_server_dice(d20=[1], damage=[5])
    response = await client.post(url + '/reaction', headers=headers,
        json=sweep_choice(actor, combat, first['reaction_prompt'], target_id))
    assert response.status_code == 200 and response.json()['pending_movement'], response.text
    response = await client.post(url + '/reaction', headers=headers,
        json=choice(target, combat, response.json()['reaction_prompt'], 'shield'))
    assert response.status_code == 200 and not response.json()['pending_movement'], response.text
    await db_session.refresh(hero)
    await db_session.refresh(target)
    assert hero.hp_current == 41 and target.hp_current == 45 and target.spell_slots['1st'] == 0


@pytest.mark.parametrize('fault_after', [False, True])
async def test_secondary_commit_failure_cannot_repeat_primary_or_secondary_damage(client, db_session,
        incoming_battle, combat_server_dice, monkeypatch, fault_after):
    from services import state_revision_service
    _, hero, actor, target, target_id, combat, headers, url, _, _, first = await ready_case(
        client, db_session, incoming_battle, combat_server_dice, defense='parry')
    combat_server_dice(d20=[1], damage=[5])
    command = sweep_choice(actor, combat, first['reaction_prompt'], target_id)
    response = await client.post(url + '/reaction', headers=headers, json=command)
    answer = choice(target, combat, response.json()['reaction_prompt'], 'decline')
    commit = state_revision_service.commit_revisioned

    async def fault(db, session, **kwargs):
        if db.sync_session.info.get(state_revision_service.COMBAT_BATCH_KEY):
            return await commit(db, session, **kwargs)
        if fault_after:
            await commit(db, session, **kwargs)
        raise RuntimeError('sweeping response lost')

    monkeypatch.setattr(state_revision_service, 'commit_revisioned', fault)
    with pytest.raises(RuntimeError, match='sweeping response lost'):
        await client.post(url + '/reaction', headers=headers, json=answer)
    monkeypatch.setattr(state_revision_service, 'commit_revisioned', commit)
    await db_session.refresh(hero)
    await db_session.refresh(target)
    assert hero.hp_current == 44 and target.hp_current == (45 if fault_after else 50)
    combat_server_dice(d20=[20], damage=[1])
    response = await client.post(url + '/reaction', headers=headers, json=answer)
    assert response.status_code == 200 and not response.json()['pending_movement'], response.text
    assert (await client.post(url + '/reaction', headers=headers, json=answer)).json() == response.json()
    await db_session.refresh(hero)
    await db_session.refresh(target)
    assert hero.hp_current == 44 and target.hp_current == 45


@pytest.mark.parametrize('change', ['position', 'resource', 'target'])
async def test_invalid_secondary_choice_is_rejected_before_primary_damage(client, db_session, incoming_battle,
        combat_server_dice, change):
    _, hero, actor, target, target_id, combat, headers, url, _, _, first = await ready_case(
        client, db_session, incoming_battle, combat_server_dice)
    command = sweep_choice(actor, combat, first['reaction_prompt'], target_id)
    await db_session.refresh(actor)
    await db_session.refresh(combat)
    if change == 'position':
        combat.entity_positions = {**combat.entity_positions, target.id: {'x': 18, 'y': 10}}
    if change == 'resource':
        actor.class_resources = {**actor.class_resources, 'superiority_dice_remaining': 0}
    if change == 'target':
        command['target_id'] = hero.id
    await db_session.commit()
    response = await client.post(url + '/reaction', headers=headers, json=command)
    assert response.status_code == 409, response.text
    await db_session.refresh(hero)
    await db_session.refresh(target)
    assert hero.hp_current == 50 and target.hp_current == 50


@pytest.mark.parametrize('mode', ['enemy', 'shield', 'concentration', 'last_enemy'])
async def test_opportunity_sweep_finishes_both_targets_before_original_ai_movement(client, db_session,
        shield_battle, combat_turn_intent, combat_server_dice, monkeypatch, mode):
    session, actor, combat, headers, url, request, decision = await prepare_opportunity(client, db_session,
        shield_battle, combat_turn_intent, monkeypatch)
    actor.class_resources = {**actor.class_resources, 'maneuvers_known': ['sweeping']}
    enemies = deepcopy(session.game_state['enemies'])
    if mode == 'enemy':
        secondary = enemies[1]
        secondary['derived']['ac'] = 20
        target_id, hp = str(secondary['id']), secondary['hp_current']
        combat.entity_positions = {**combat.entity_positions, target_id: {'x': 7, 'y': 6}}
        combat.turn_order = [*combat.turn_order, {'character_id': target_id, 'name': secondary['name'], 'is_enemy': True}]
    else:
        secondary = await add_secondary(db_session, session, combat, actor, {'x': 7, 'y': 6},
            defense='shield' if mode == 'last_enemy' else mode)
        target_id, hp = secondary.id, secondary.hp_current
    if mode == 'last_enemy':
        enemies = enemies[:1]
        enemies[0]['hp_current'] = 5
    session.game_state = {**session.game_state, 'enemies': enemies}
    await db_session.commit()
    first = await client.post(url + '/ai-turn', headers=headers, json=request)
    assert first.status_code == 200, first.text
    release = choice(actor, combat, first.json()['reaction_prompt'], 'opportunity_attack')
    combat_server_dice(d20=[17], damage=[3, 3])
    hit = await client.post(url + '/reaction', headers=headers, json=release)
    assert hit.status_code == 200, hit.text
    command = sweep_choice(actor, combat, hit.json()['reaction_prompt'], target_id)
    combat_server_dice(d20=[1], damage=[5])
    response = await client.post(url + '/reaction', headers=headers, json=command)
    assert response.status_code == 200, response.text
    if mode != 'enemy':
        assert response.json()['pending_movement'] and not response.json()['combat_over']
        await db_session.refresh(session)
        assert session.game_state['enemies'][0]['hp_current'] == (0 if mode == 'last_enemy' else 94)
        prompt = response.json()['reaction_prompt']
        assert prompt['reactor_character_id'] == target_id
        combat_server_dice(d20=[20], damage=[1])
        answer = choice(secondary, combat, prompt, 'indomitable' if mode == 'concentration' else 'decline')
        response = await client.post(url + '/reaction', headers=headers, json=answer)
        assert response.status_code == 200, response.text
    assert not response.json()['pending_movement']
    await db_session.refresh(session)
    await db_session.refresh(actor)
    if mode == 'enemy':
        assert session.game_state['enemies'][1]['hp_current'] == hp - 5
    else:
        await db_session.refresh(secondary)
        assert secondary.hp_current == hp - 5
    assert actor.class_resources['superiority_dice_remaining'] == 2
    for original in (release, command):
        replay = await client.post(url + '/reaction', headers=headers, json=original)
        assert replay.status_code == 200 and not replay.json()['pending_movement'], replay.text
    if mode == 'last_enemy':
        assert response.json()['combat_over'] and not session.combat_active
    else:
        done = await client.post(url + '/ai-turn', headers=headers, json=request)
        assert done.status_code == 200 and decision.await_count == 1, done.text


async def arm_nested_sweep(db, session, combat, hero, primary, first_point, reserved):
    from tests.integration.test_ready_postroll_precision import postroll_sentry
    actor = await postroll_sentry(db, session, combat, hero, primary)
    actor.equipment = {'weapons': [{'name': 'Longsword', 'equipped': True}]}
    actor.class_resources = {**actor.class_resources, 'maneuvers_known': ['sweeping']}
    states = deepcopy(combat.turn_states)
    states[actor.id]['ready_action']['is_ranged'] = False
    combat.turn_states = states
    occupied = [*combat.entity_positions.values(), *reserved]
    options = [{'x': first_point['x'] + x, 'y': first_point['y'] + y}
        for x in (-1, 0, 1) for y in (-1, 0, 1) if x or y]
    origin = next(p for p in options if p not in occupied)
    secondary_pos = next(p for p in options if p != origin and p not in occupied
        and max(abs(p['x'] - origin['x']), abs(p['y'] - origin['y'])) <= 1)
    combat.entity_positions = {**combat.entity_positions, actor.id: origin}
    secondary = await add_secondary(db, session, combat, actor, secondary_pos, defense='shield')
    await db.commit()
    return actor, secondary


async def finish_nested_sweep(client, db, url, headers, combat, actor, secondary, first, dice):
    assert first.status_code == 200, first.text
    release = choice(actor, combat, first.json()['reaction_prompt'])
    dice(d20=[17], damage=[3])
    response = await client.post(url + '/reaction', headers=headers, json=release)
    commands, sweep_seen, secondary_seen = [release], False, False
    for _ in range(10):
        assert response.status_code == 200 and FRAME not in str(response.json()), response.text
        prompt = response.json().get('reaction_prompt')
        if not prompt:
            break
        if prompt.get('maneuver_stage') == 'hit':
            command = sweep_choice(actor, combat, prompt, secondary.id)
            sweep_seen = True
        else:
            reactor = await db.get(Character, prompt['reactor_character_id'])
            secondary_seen |= reactor.id == secondary.id
            command = choice(reactor, combat, prompt, 'decline')
        dice(d20=[1], damage=[5])
        response = await client.post(url + '/reaction', headers=headers, json=command)
        commands.append(command)
    assert sweep_seen and secondary_seen and not response.json()['pending_movement'], response.text
    for command in commands:
        replay = await client.post(url + '/reaction', headers=headers, json=command)
        assert replay.status_code == 200 and not replay.json()['pending_movement'], replay.text
    await db.refresh(secondary)
    assert secondary.hp_current == 45


@pytest.mark.parametrize('root_kind', ['normal', 'maneuver'])
async def test_secondary_defense_returns_through_nested_ready_movement(client, db_session, maneuver_battle,
        combat_server_dice, root_kind):
    from tests.integration.test_ready_move_defenses import setup_chain
    session, combat, hero, _, headers, _, _ = maneuver_battle
    url, body, endpoint, ward, caster, carrier, path, _ = await setup_chain(client, db_session, maneuver_battle, root_kind=root_kind)
    states = deepcopy(combat.turn_states)
    states[str(caster)].pop('ready_action')
    combat.turn_states = states
    offset = {axis: combat.entity_positions[ward.id][axis] - combat.entity_positions[carrier.id][axis] for axis in ('x', 'y')}
    ward_path = [{axis: p[axis] + offset[axis] for axis in ('x', 'y')} for p in path]
    actor, secondary = await arm_nested_sweep(db_session, session, combat, hero, ward, ward_path[0], [*path, *ward_path])
    first = await client.post(url + endpoint, headers=headers, json=body)
    await finish_nested_sweep(client, db_session, url, headers, combat, actor, secondary, first, combat_server_dice)
    await db_session.refresh(combat)
    assert not any(s.get('pending_movement_continuation') or s.get(FRAME) for s in combat.turn_states.values())
    replay = await client.post(url + endpoint, headers=headers, json=body)
    assert replay.status_code == 200 and not replay.json().get('pending_movement'), replay.text


async def test_secondary_defense_returns_to_original_pushing_damage(client, db_session, pushing_battle, combat_server_dice):
    from tests.integration.test_pushing_indomitable_hazards import prepare_hit
    from services.combat_pushing_service import plan_push
    session, combat, hero, ward, headers, url, _ = pushing_battle
    body = await prepare_hit(client, pushing_battle, combat_server_dice)
    for entity in (session, combat, hero, ward):
        await db_session.refresh(entity)
    combat.grid_data = {}
    path = plan_push(combat, source_id=hero.id, target_id=ward.id, distance_ft=15)['path']
    actor, secondary = await arm_nested_sweep(db_session, session, combat, hero, ward, path[0], path)
    first = await client.post(url + '/damage-roll', headers=headers, json=body)
    await finish_nested_sweep(client, db_session, url, headers, combat, actor, secondary, first, combat_server_dice)
    final = (await client.post(url + '/damage-roll', headers=headers, json=body)).json()
    assert not final['pending_pushing'] and final['maneuver_effect']['distance_ft'] == 15
    assert final['damage_roll'] == first.json()['damage_roll'] and final['total_damage'] == first.json()['total_damage']


async def test_sweeping_is_not_offered_on_a_readied_ranged_attack(client, db_session, incoming_battle, combat_server_dice):
    _, hero, actor, target, _, _, _, _, _, _, response = await ready_case(
        client, db_session, incoming_battle, combat_server_dice, ranged=True)
    assert not response['pending_movement'] and response['reaction_prompt'] is None
    await db_session.refresh(actor)
    await db_session.refresh(hero)
    await db_session.refresh(target)
    assert actor.class_resources['superiority_dice_remaining'] == 3 and hero.hp_current == 44 and target.hp_current == 50


async def test_primary_paralysis_critical_does_not_auto_hit_secondary(client, db_session, maneuver_battle, combat_server_dice):
    from tests.integration.test_ready_move_defenses import setup_chain
    session, combat, hero, _, headers, _, _ = maneuver_battle
    url, body, endpoint, ward, caster, carrier, path, _ = await setup_chain(client, db_session, maneuver_battle)
    states = deepcopy(combat.turn_states)
    states[str(caster)].pop('ready_action')
    combat.turn_states = states
    ward.conditions = [*ward.conditions, 'paralyzed']
    ward.class_resources = {**ward.class_resources, 'indomitable_remaining': 0}
    offset = {axis: combat.entity_positions[ward.id][axis] - combat.entity_positions[carrier.id][axis] for axis in ('x', 'y')}
    ward_path = [{axis: p[axis] + offset[axis] for axis in ('x', 'y')} for p in path]
    actor, target = await arm_nested_sweep(db_session, session, combat, hero, ward, ward_path[0], [*path, *ward_path])
    target.known_spells, target.prepared_spells, target.spell_slots = [], [], {}
    target.derived = {**target.derived, 'ac': 40}
    await db_session.commit()
    first = await client.post(url + endpoint, headers=headers, json=body)
    assert first.status_code == 200, first.text
    combat_server_dice(d20=[17, 17], damage=[3, 3])
    waiting = await client.post(url + '/reaction', headers=headers, json=choice(actor, combat, first.json()['reaction_prompt']))
    assert waiting.status_code == 200, waiting.text
    prompt = waiting.json()['reaction_prompt']
    assert prompt['attack_result']['is_crit'] and prompt['attack_result']['forced_crit']
    combat_server_dice(d20=[1], damage=[5])
    response = await client.post(url + '/reaction', headers=headers, json=sweep_choice(actor, combat, prompt, target.id))
    for _ in range(6):
        assert response.status_code == 200, response.text
        reaction = response.json().get('reaction_prompt')
        if not reaction:
            break
        defender = await db_session.get(Character, reaction['reactor_character_id'])
        response = await client.post(url + '/reaction', headers=headers, json=choice(defender, combat, reaction, 'decline'))
    assert response.status_code == 200 and not response.json()['pending_movement'], response.text
    await db_session.refresh(target)
    assert target.hp_current == 50


async def test_secondary_defender_controls_only_its_private_choice(client, db_session, incoming_battle, combat_server_dice):
    from datetime import datetime
    from api.auth import create_token
    from models import User, SessionMember
    session, hero, actor, target, target_id, combat, host, url, _, _, first = await ready_case(
        client, db_session, incoming_battle, combat_server_dice, defense='shield')
    guest = User(id=str(uuid4()), username='sweeping-defender', password_hash='unused')
    db_session.add(guest)
    await db_session.flush()
    await db_session.refresh(session)
    await db_session.refresh(target)
    session.is_multiplayer, session.host_user_id = True, hero.user_id
    target.user_id, target.is_player = guest.id, True
    set_character_control(session, target, user_id=guest.id)
    db_session.add_all([SessionMember(session_id=session.id, user_id=hero.user_id, character_id=hero.id,
        role='host', last_seen_at=datetime.utcnow()), SessionMember(session_id=session.id, user_id=guest.id,
        character_id=target.id, role='player', last_seen_at=datetime.utcnow())])
    await db_session.commit()
    auth = {'Authorization': f'Bearer {create_token(guest.id, guest.username)}'}
    command = sweep_choice(actor, combat, first['reaction_prompt'], target_id)
    combat_server_dice(d20=[1], damage=[5])
    response = await client.post(url + '/reaction', headers=host, json=command)
    assert response.status_code == 200 and response.json()['pending_movement'], response.text
    assert response.json()['reaction_prompt'] is None and FRAME not in str(response.json())
    snapshot = (await client.get(url, headers=host)).json()
    assert 'pending_attack_reaction' not in str(snapshot) and FRAME not in str(snapshot)
    guest_view = (await client.get(url, headers=auth)).json()
    assert FRAME not in str(guest_view)
    prompt = guest_view['turn_states'][target.id]['pending_attack_reaction']
    answer = choice(target, combat, prompt, 'decline')
    assert (await client.post(url + '/reaction', headers=host, json=answer)).status_code == 403
    response = await client.post(url + '/reaction', headers=auth, json=answer)
    assert response.status_code == 200 and not response.json()['pending_movement'], response.text
    await db_session.refresh(hero)
    await db_session.refresh(target)
    assert hero.hp_current == 44 and target.hp_current == 45
    assert not (await client.post(url + '/reaction', headers=host, json=command)).json()['pending_movement']
