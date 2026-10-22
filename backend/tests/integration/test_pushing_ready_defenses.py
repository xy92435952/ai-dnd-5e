"""Paid pushing hits recover Ready defenses and nested movement over HTTP."""
import asyncio
from copy import deepcopy
from uuid import uuid4
from unittest.mock import AsyncMock

import pytest
from tests.ready_trigger_helpers import post_with_ready_release

from models import Character
from services.character_control_service import set_character_control
from services.combat_ready_action_service import build_ready_spell_payload, build_ready_move_payload
from services.combat_ready_spell_concentration_service import build_ready_spell_concentration_name
from tests.integration.test_battle_master_trip import trip_battle, battle  # noqa: F401
from tests.integration.test_pushing_indomitable_hazards import pushing_battle, prepare_hit, HAZARD  # noqa: F401
from tests.integration.test_reaction_move_defenses import answer
from tests.integration.test_indomitable_hazards import choice

pytestmark = pytest.mark.integration


async def arm_ready(db, fixture, *, target=None, missile=False, identity='archer'):
    session, combat, _, ward, _, _, _ = fixture
    target = target or ward
    for item in (session, combat, ward):
        await db.refresh(item)
    ward.known_spells = ['Shield']
    ward.spell_slots = {'1st': 3}
    target.known_spells = ['Shield']
    target.spell_slots = {'1st': 3}
    enemy = {'id': identity, 'name': 'Ready archer', 'hp_current': 100,
        'derived': {'ac': 12, 'hp_max': 100, 'attack_bonus': 5, 'damage_dice': '1d6', 'damage_modifier': 0},
        'actions': [{'name': 'Bow', 'damage': '1d6', 'attack_bonus': 5, 'range': 60}]}
    ready = {'action_type': 'attack', 'trigger': 'target_moves', 'target_id': target.id, 'is_ranged': True}
    if missile:
        name = '魔法飞弹'
        enemy.update(level=5, known_spells=[name], spell_slots={'1st': 2}, conditions=[],
            concentration=build_ready_spell_concentration_name(name))
        ready = build_ready_spell_payload(actor_id=identity, actor_name=enemy['name'], target_id=target.id,
            target_name=target.name, spell_name=name, spell_level=1, slot_already_consumed=True,
            slot_key='1st', slots_remaining=2)
        ready['character_level'] = 5
    session.game_state = {**session.game_state, 'enemies': [*session.game_state['enemies'], enemy]}
    combat.entity_positions = {**combat.entity_positions, identity: {'x': 7, 'y': 8}}
    combat.turn_order = [*combat.turn_order, {'character_id': identity, 'is_enemy': True}]
    combat.turn_states = {**combat.turn_states, identity: {'action_used': True, 'ready_action': ready}}
    combat.grid_data = {}
    await db.commit()


@pytest.mark.parametrize('missile', [False, True])
@pytest.mark.parametrize('kind', ['shield', 'decline'])
async def test_ready_defense_preserves_paid_push_and_replays(client, db_session, pushing_battle,
        combat_server_dice, kind, missile):
    _, combat, hero, ward, headers, url, _ = pushing_battle
    damage_body = await prepare_hit(client, pushing_battle, combat_server_dice)
    await arm_ready(db_session, pushing_battle, missile=missile)
    combat_server_dice(d20=[7], damage=[3])
    first = await client.post(url + '/damage-roll', headers=headers, json=damage_body)
    assert first.status_code == 200 and first.json()['pending_pushing'], first.text
    initial = first.json()
    assert initial['pending_movement'] and initial['maneuver_effect']['distance_ft'] == 5
    await db_session.refresh(ward)
    assert ward.hp_current == 100 - initial['total_damage']
    assert (await client.post(url + '/damage-roll', headers=headers, json=damage_body)).json() == initial
    snapshot = (await client.get(url, headers=headers)).json()
    prompt = snapshot['turn_states'][ward.id]['pending_attack_reaction']
    assert 'pending_movement_continuation' not in str(snapshot)
    decision = answer(combat, ward, prompt, kind)
    a, b = await asyncio.gather(*(client.post(url + '/reaction', headers=headers, json=decision) for _ in range(2)))
    assert a.status_code == b.status_code == 200, (a.text, b.text)
    assert a.json() == b.json() and not a.json()['pending_movement']
    final = (await client.post(url + '/damage-roll', headers=headers, json=damage_body)).json()
    assert not final['pending_pushing'] and final['maneuver_effect']['distance_ft'] == 15
    assert final['damage_roll'] == initial['damage_roll'] and final['total_damage'] == initial['total_damage']
    assert final['target_state']['position'] == {'x': 5, 'y': 9}
    assert len(final['maneuver_effect']['ready_action_results']) == 1
    await db_session.refresh(ward)
    await db_session.refresh(hero)
    await db_session.refresh(combat)
    assert ward.hp_current == 100 - initial['total_damage'] - (0 if kind == 'shield' else 12 if missile else 3)
    assert ward.spell_slots == {'1st': 2 if kind == 'shield' else 3}
    assert hero.class_resources['superiority_dice_remaining'] == 2
    assert combat.turn_states[hero.id]['attacks_made'] == 1
    assert combat.turn_states[ward.id]['movement_used'] == 3
    assert combat.turn_states['archer']['reaction_used']
    assert all(not state.get('pending_movement_continuation') for state in combat.turn_states.values())
    assert 'pending_active_aftermath' not in str(a.json())


@pytest.mark.parametrize('hazard_order', ['before', 'after', 'none'])
async def test_chained_ready_and_hazard_refresh_all_child_receipts(client, db_session, pushing_battle,
        combat_server_dice, hazard_order):
    _, combat, _, ward, headers, url, _ = pushing_battle
    damage_body = await prepare_hit(client, pushing_battle, combat_server_dice)
    await arm_ready(db_session, pushing_battle, missile=True)
    await arm_ready(db_session, pushing_battle, missile=True, identity='second-caster')
    if hazard_order != 'none':
        combat.grid_data = {('5_7' if hazard_order == 'before' else '5_8'): deepcopy(HAZARD)}
        await db_session.commit()
    combat_server_dice(d20=[1], damage=[3])
    first = await client.post(url + '/damage-roll', headers=headers, json=damage_body)
    assert first.status_code == 200, first.text
    current, commands = first.json(), []
    if hazard_order == 'before':
        command = choice(ward, combat, current['reaction_prompt'])
        commands.append(command)
        combat_server_dice(d20=[18], damage=[3])
        stage = await client.post(url + '/reaction', headers=headers, json=command)
        assert stage.status_code == 200 and stage.json()['pending_pushing'], stage.text
        current = stage.json()
    for kind in ('decline', 'shield'):
        command = answer(combat, ward, current['reaction_prompt'], kind)
        commands.append(command)
        combat_server_dice(d20=[1], damage=[3])
        stage = await client.post(url + '/reaction', headers=headers, json=command)
        assert stage.status_code == 200, stage.text
        current = stage.json()
        if kind == 'decline':
            assert current['pending_pushing'] and current['pending_movement']
            assert (await client.post(url + '/reaction', headers=headers, json=command)).json() == current
    if hazard_order == 'after':
        assert current['pending_pushing'] and current['entity_positions'][ward.id] == {'x': 5, 'y': 8}
        command = choice(ward, combat, current['reaction_prompt'])
        commands.append(command)
        combat_server_dice(d20=[18], damage=[1])
        stage = await client.post(url + '/reaction', headers=headers, json=command)
        assert stage.status_code == 200, stage.text
        current = stage.json()
    assert not current['pending_pushing'] and not current['pending_movement']
    root = (await client.post(url + '/damage-roll', headers=headers, json=damage_body)).json()
    assert len(root['maneuver_effect']['ready_action_results']) == 2
    assert len(root['maneuver_effect']['hazards']) == (0 if hazard_order == 'none' else 1)
    for command in commands:
        old = (await client.post(url + '/reaction', headers=headers, json=command)).json()
        assert not old['pending_movement'] and old['maneuver_effect'] == root['maneuver_effect']
        assert old['entity_positions'][ward.id] == {'x': 5, 'y': 9}
    await db_session.refresh(ward)
    assert ward.hp_current == 100 - root['total_damage'] - 12 - (0 if hazard_order == 'none' else 1)


async def nested_setup(db, fixture, monkeypatch, *, reenter=False):
    session, combat, hero, ward, _, _, _ = fixture
    for item in (session, combat, hero, ward):
        await db.refresh(item)
    scores = dict(str=14, dex=10, con=14, int=16, wis=10, cha=10)
    carrier = Character(id=str(uuid4()), session_id=session.id, user_id=hero.user_id,
        name='Prepared mover', race='Human', char_class='Fighter', level=1, hp_current=100,
        ability_scores=scores, derived={'hp_max': 100, 'ac': 12, 'base_speed': 60}, is_player=False)
    wizard = Character(id=str(uuid4()), session_id=session.id, user_id=hero.user_id,
        name='Carried wizard', race='Human', char_class='Wizard', level=5, hp_current=100,
        ability_scores=scores, derived={'hp_max': 100, 'ac': 12, 'base_speed': 30}, is_player=False,
        conditions=['grappled'], condition_durations={'grappled': {'source_id': ward.id if reenter else carrier.id}})
    db.add_all([carrier, wizard])
    session.game_state = {**session.game_state, 'companion_ids': [ward.id, carrier.id, wizard.id]}
    set_character_control(session, wizard, user_id=hero.user_id)
    combat.entity_positions = {**combat.entity_positions, carrier.id: {'x': 9, 'y': 7},
        wizard.id: {'x': 6, 'y': 6} if reenter else {'x': 9, 'y': 8}}
    combat.turn_order = [*combat.turn_order, {'character_id': carrier.id}, {'character_id': wizard.id}]
    ready = build_ready_move_payload(actor_id=carrier.id, actor_name=carrier.name, target_id=ward.id,
        target_name=ward.name, move_from={'x': 9, 'y': 7}, move_to={'x': 7, 'y': 7}, move_distance=2)
    combat.turn_states = {**combat.turn_states, carrier.id: {'action_used': True, 'ready_action': ready}}
    if reenter:
        ward.derived = {**ward.derived, 'base_speed': 60}
        ready = build_ready_move_payload(actor_id=ward.id, actor_name=ward.name, target_id=carrier.id,
            target_name=carrier.name, move_from={'x': 5, 'y': 6}, move_to={'x': 3, 'y': 7}, move_distance=2)
        combat.turn_states = {**combat.turn_states, ward.id: {**combat.turn_states[ward.id], 'ready_action': ready}}
    await db.commit()
    await arm_ready(db, fixture, target=wizard, missile=True)
    combat.entity_positions = {**combat.entity_positions, 'archer': {'x': 1, 'y': 1}}
    await db.commit()
    oa = AsyncMock(return_value=[])
    monkeypatch.setattr('api.combat._shared._resolve_opportunity_attacks', oa)
    return carrier, wizard, oa


@pytest.mark.parametrize('reenter', [False, True])
@pytest.mark.parametrize('kind', ['shield', 'decline'])
async def test_nested_ready_move_returns_to_push(client, db_session, pushing_battle,
        combat_server_dice, monkeypatch, reenter, kind):
    _, combat, _, ward, headers, url, _ = pushing_battle
    damage_body = await prepare_hit(client, pushing_battle, combat_server_dice)
    carrier, wizard, oa = await nested_setup(db_session, pushing_battle, monkeypatch, reenter=reenter)
    combat_server_dice(d20=[7], damage=[3])
    start = await post_with_ready_release(client, url, '/damage-roll', headers=headers, json=damage_body)
    assert start.status_code == 200 and start.json()['pending_pushing'], start.text
    await db_session.refresh(combat)
    if reenter:
        frames = combat.turn_states[ward.id]['pending_movement_continuation']
        assert frames['depth'] == 2 and frames['outer_frames'][0]['kind'] == 'pushing'
    snapshot = (await client.get(url, headers=headers)).json()
    prompt = snapshot['turn_states'][wizard.id]['pending_attack_reaction']
    command = answer(combat, wizard, prompt, kind)
    done = await client.post(url + '/reaction', headers=headers, json=command)
    assert done.status_code == 200 and not done.json()['pending_movement'], done.text
    result = done.json()
    assert result['actor_state']['target_id'] == wizard.id
    root = (await client.post(url + '/damage-roll', headers=headers, json=damage_body)).json()
    assert root['target_state']['target_id'] == ward.id
    assert root['maneuver_effect']['distance_ft'] == (5 if reenter else 15)
    assert root['target_state']['position'] == ({'x': 3, 'y': 7} if reenter else {'x': 5, 'y': 9})
    if reenter:
        assert root['maneuver_effect']['blocked_by'] == 'interrupted'
    assert len(root['maneuver_effect']['ready_action_results']) == 1
    await db_session.refresh(wizard)
    await db_session.refresh(combat)
    assert wizard.hp_current == (100 if kind == 'shield' else 88)
    wizard_state = next(state for state in root['target_results'] if state.get('target_id') == wizard.id)
    assert wizard_state['hp_current'] == wizard.hp_current
    assert wizard_state['position'] == combat.entity_positions[wizard.id]
    assert combat.turn_states[carrier.id]['reaction_used']
    assert combat.turn_states[ward.id]['movement_used'] == 3
    assert all(not state.get('pending_movement_continuation') for state in combat.turn_states.values())
    if not reenter:
        assert all(call.kwargs['moving_id'] != ward.id for call in oa.await_args_list)
    assert 'outer_frames' not in str(result) and 'pending_active_aftermath' not in str(result)
    assert (await client.post(url + '/reaction', headers=headers, json=command)).json() == result


@pytest.mark.parametrize('stage', ['start', 'nested_child'])
@pytest.mark.parametrize('after_commit', [False, True])
async def test_push_ready_commit_recovery(client, db_session, pushing_battle, combat_server_dice,
        monkeypatch, stage, after_commit):
    from api.combat import attack_rolls
    from services import combat_pushing_move_continuation_service, state_revision_service
    _, combat, hero, ward, headers, url, _ = pushing_battle
    damage_body = await prepare_hit(client, pushing_battle, combat_server_dice)
    _, wizard, _ = await nested_setup(db_session, pushing_battle, monkeypatch, reenter=True)
    combat_server_dice(d20=[7], damage=[3])
    command, endpoint, module = damage_body, '/damage-roll', attack_rolls
    if stage == 'nested_child':
        first = await post_with_ready_release(client, url, endpoint, headers=headers, json=command)
        assert first.status_code == 200, first.text
        command = answer(combat, wizard, first.json()['reaction_prompt'])
        endpoint, module = '/reaction', combat_pushing_move_continuation_service
    commit = state_revision_service.commit_revisioned
    async def fault(db, session, **kwargs):
        if db.sync_session.info.get(state_revision_service.COMBAT_BATCH_KEY):
            return await commit(db, session, **kwargs)
        if after_commit:
            await commit(db, session, **kwargs)
        raise RuntimeError('pushing ready commit fault')
    monkeypatch.setattr(module, 'commit_revisioned', fault)
    with pytest.raises(RuntimeError, match='pushing ready commit fault'):
        await client.post(url + endpoint, headers=headers, json=command)
    monkeypatch.setattr(module, 'commit_revisioned', commit)
    recovered = await post_with_ready_release(client, url, endpoint, headers=headers, json=command)
    assert recovered.status_code == 200, recovered.text
    if stage == 'start':
        recovered = await client.post(url + '/reaction', headers=headers,
            json=answer(combat, wizard, recovered.json()['reaction_prompt']))
    assert recovered.status_code == 200 and not recovered.json()['pending_movement'], recovered.text
    root = (await client.post(url + '/damage-roll', headers=headers, json=damage_body)).json()
    await db_session.refresh(ward)
    await db_session.refresh(wizard)
    await db_session.refresh(hero)
    assert ward.hp_current == 100 - root['total_damage'] and wizard.hp_current == 100
    assert wizard.spell_slots == {'1st': 2} and hero.class_resources['superiority_dice_remaining'] == 2


@pytest.mark.parametrize('handoff', [False, True])
async def test_nested_guest_choice_is_private_and_follows_control(client, db_session, pushing_battle,
        combat_server_dice, monkeypatch, handoff):
    from datetime import datetime
    from api.auth import create_token
    from models import User, SessionMember
    from services.ws_manager import ws_manager
    session, combat, hero, _, host, url, _ = pushing_battle
    damage_body = await prepare_hit(client, pushing_battle, combat_server_dice)
    _, wizard, _ = await nested_setup(db_session, pushing_battle, monkeypatch)
    guest = User(id=str(uuid4()), username='pushing-ready-guest', password_hash='unused')
    db_session.add(guest)
    await db_session.flush()
    session.is_multiplayer, session.host_user_id = True, hero.user_id
    wizard.user_id, wizard.is_player = guest.id, True
    set_character_control(session, wizard, user_id=guest.id)
    db_session.add_all([SessionMember(session_id=session.id, user_id=hero.user_id, character_id=hero.id,
        role='host', last_seen_at=datetime.utcnow()), SessionMember(session_id=session.id, user_id=guest.id,
        character_id=wizard.id, role='player', last_seen_at=datetime.utcnow())])
    await db_session.commit()
    guest_auth = {'Authorization': f'Bearer {create_token(guest.id, guest.username)}'}
    sent = AsyncMock()
    monkeypatch.setattr(ws_manager, 'send_to_user', sent)
    monkeypatch.setattr(ws_manager, 'online_users', AsyncMock(return_value=[hero.user_id, guest.id]))
    combat_server_dice(d20=[7], damage=[3])
    start = await client.post(url + '/damage-roll', headers=host, json=damage_body)
    assert start.status_code == 200 and start.json()['pending_pushing'], start.text
    assert start.json()['reaction_prompt'] is None
    events = [(call.args[1], call.args[2]) for call in sent.await_args_list]
    assert events and all('pending_movement_continuation' not in str(data) and 'outer_frames' not in str(data)
        for _, data in events)
    assert all('pending_attack_reaction' not in str(data) for uid, data in events if uid == hero.user_id)
    snapshot = (await client.get(url, headers=guest_auth)).json()
    prompt = snapshot['turn_states'][wizard.id]['pending_attack_reaction']
    command = answer(combat, wizard, prompt)
    assert (await client.post(url + '/reaction', headers=host, json=command)).status_code == 403
    if handoff:
        await db_session.refresh(session)
        set_character_control(session, wizard, user_id=hero.user_id)
        await db_session.commit()
        assert (await client.post(url + '/reaction', headers=guest_auth, json=command)).status_code == 403
    done = await client.post(url + '/reaction', headers=host if handoff else guest_auth, json=command)
    assert done.status_code == 200 and not done.json()['pending_pushing'], done.text
    assert done.json()['actor_state']['target_id'] == wizard.id
    assert not (await client.post(url + '/damage-roll', headers=host, json=damage_body)).json()['pending_movement']


async def test_push_enemy_can_wait_on_third_party_ready_move(client, db_session, pushing_battle,
        combat_server_dice, monkeypatch):
    _, combat, hero, _, headers, url, body = pushing_battle
    combat_server_dice(d20=[19], damage=[3])
    rolled = await client.post(url + '/attack-roll', headers=headers, json={**body, 'target_id': 'target'})
    assert rolled.status_code == 200, rolled.text
    combat_server_dice(d20=[1], damage=[3])
    selected = await client.post(url + '/reaction', headers=headers, json={
        'character_id': hero.id, 'combat_id': combat.id, 'reaction_type': 'pushing_attack',
        'target_id': 'target', 'maneuver_distance_ft': 15,
        'pending_reaction_id': rolled.json()['reaction_prompt']['pending_reaction_id']})
    assert selected.status_code == 200, selected.text
    carrier, wizard, _ = await nested_setup(db_session, pushing_battle, monkeypatch)
    state = deepcopy(combat.turn_states[carrier.id])
    state['ready_action']['target_id'] = 'target'
    combat.turn_states = {**combat.turn_states, carrier.id: state}
    await db_session.commit()
    damage_body = {'pending_attack_id': rolled.json()['pending_attack_id']}
    combat_server_dice(d20=[7], damage=[3])
    start = await post_with_ready_release(client, url, '/damage-roll', headers=headers, json=damage_body)
    assert start.status_code == 200 and start.json()['pending_pushing'], start.text
    done = await client.post(url + '/reaction', headers=headers,
        json=answer(combat, wizard, start.json()['reaction_prompt']))
    assert done.status_code == 200 and not done.json()['pending_pushing'], done.text
    root = (await client.post(url + '/damage-roll', headers=headers, json=damage_body)).json()
    assert root['target_state']['target_id'] == 'target' and root['target_state']['is_enemy']
    assert root['target_state']['position'] == {'x': 9, 'y': 5}
    assert done.json()['actor_state']['target_id'] == wizard.id


async def test_ready_parry_then_concentration_indomitable(client, db_session, pushing_battle, combat_server_dice):
    from services.dnd_rules import calc_derived
    session, combat, _, ward, headers, url, _ = pushing_battle
    damage_body = await prepare_hit(client, pushing_battle, combat_server_dice)
    await arm_ready(db_session, pushing_battle)
    ward.subclass = 'Battle Master'
    ward.derived = {**calc_derived('Fighter', 13, ward.ability_scores, ward.subclass), 'ac': 10}
    ward.class_resources = {**ward.class_resources, 'maneuvers_known': ['parry'], 'superiority_dice_remaining': 2}
    ward.concentration = 'Bless'
    combat.entity_positions = {**combat.entity_positions, 'archer': {'x': 6, 'y': 8}}
    state = deepcopy(combat.turn_states['archer'])
    state['ready_action']['is_ranged'] = False
    combat.turn_states = {**combat.turn_states, 'archer': state}
    enemies = deepcopy(session.game_state['enemies'])
    enemies[-1]['actions'] = [{'name': 'Sword', 'type': 'melee_attack', 'damage_dice': '1d6',
        'damage_type': 'slashing', 'attack_bonus': 5, 'range': 5}]
    session.game_state = {**session.game_state, 'enemies': enemies}
    await db_session.commit()
    combat_server_dice(d20=[18, 7], damage=[5])
    first = await client.post(url + '/damage-roll', headers=headers, json=damage_body)
    assert first.status_code == 200 and first.json()['pending_damage'], first.text
    original_choice = answer(combat, ward, first.json()['reaction_prompt'], 'decline')
    ready = await client.post(url + '/reaction', headers=headers, json=original_choice)
    assert ready.status_code == 200 and ready.json()['pending_pushing'], ready.text
    combat_server_dice(d20=[1], damage=[1])
    parry_choice = answer(combat, ward, ready.json()['reaction_prompt'], 'parry')
    concentration = await client.post(url + '/reaction', headers=headers, json=parry_choice)
    assert concentration.status_code == 200 and concentration.json()['pending_pushing'], concentration.text
    assert concentration.json()['reaction_prompt']['trigger'] == 'failed_saving_throw'
    combat_server_dice(d20=[18], damage=[1])
    done = await client.post(url + '/reaction', headers=headers,
        json=choice(ward, combat, concentration.json()['reaction_prompt']))
    assert done.status_code == 200 and not done.json()['pending_pushing'], done.text
    root = (await client.post(url + '/damage-roll', headers=headers, json=damage_body)).json()
    await db_session.refresh(ward)
    assert ward.hp_current == 100 - root['total_damage'] - 4
    assert ward.concentration == 'Bless' and ward.class_resources['indomitable_remaining'] == 1
    assert ward.class_resources['superiority_dice_remaining'] == 1
    for command in (original_choice, parry_choice):
        old = (await client.post(url + '/reaction', headers=headers, json=command)).json()
        assert not old['pending_movement'] and old['maneuver_effect'] == root['maneuver_effect']
        if command == parry_choice:
            saved = root['maneuver_effect']['ready_action_results'][0]['incoming_attack']['concentration_check']
            assert old['reaction_effect']['incoming_attack']['concentration_check'] == saved
            assert old['dice_result']['incoming_attack']['concentration_check'] == saved


async def test_ready_protection_then_shield_keeps_original_dice(client, db_session, pushing_battle, combat_server_dice):
    from services.dnd_rules import calc_derived
    session, combat, hero, ward, headers, url, _ = pushing_battle
    damage_body = await prepare_hit(client, pushing_battle, combat_server_dice)
    await arm_ready(db_session, pushing_battle)
    scores = dict(str=14, dex=10, con=14, int=10, wis=10, cha=10)
    guard = Character(id=str(uuid4()), session_id=session.id, user_id=hero.user_id,
        name='Shield guardian', race='Human', char_class='Fighter', level=1, hp_current=20, is_player=False,
        ability_scores=scores, fighting_style='Protection',
        derived=calc_derived('Fighter', 1, scores, fighting_style='Protection'),
        equipment={'shield': {'name': 'Shield', 'equipped': True}})
    db_session.add(guard)
    session.game_state = {**session.game_state, 'companion_ids': [ward.id, guard.id]}
    set_character_control(session, guard, user_id=hero.user_id)
    combat.entity_positions = {**combat.entity_positions, guard.id: {'x': 4, 'y': 7}}
    combat.turn_order = [*combat.turn_order, {'character_id': guard.id}]
    await db_session.commit()
    combat_server_dice(d20=[19], damage=[3])
    start = await post_with_ready_release(client, url, '/damage-roll', headers=headers, json=damage_body)
    assert start.status_code == 200 and start.json()['pending_pushing'], start.text
    prompt = start.json()['reaction_prompt']
    assert prompt['trigger'] == 'ally_attack_declared'
    command = answer(combat, guard, prompt, 'protection')
    combat_server_dice(d20=[12, 7], damage=[3])
    protected = await client.post(url + '/reaction', headers=headers, json=command)
    assert protected.status_code == 200 and protected.json()['pending_pushing'], protected.text
    assert protected.json()['dice_roll']['result'] == 7 and protected.json()['dice_roll']['count'] == 2
    done = await client.post(url + '/reaction', headers=headers,
        json=answer(combat, ward, protected.json()['reaction_prompt']))
    assert done.status_code == 200 and not done.json()['pending_movement'], done.text
    earlier = (await client.post(url + '/reaction', headers=headers, json=command)).json()
    assert not earlier['pending_pushing'] and not earlier['awaiting_attack']
    assert earlier['actor_state']['target_id'] == guard.id
    assert earlier['maneuver_effect'] == done.json()['maneuver_effect']
    assert earlier['dice_roll'] == protected.json()['dice_roll']
    root = (await client.post(url + '/damage-roll', headers=headers, json=damage_body)).json()
    assert len(root['maneuver_effect']['ready_action_results']) == 1
    await db_session.refresh(ward)
    assert ward.hp_current == 100 - root['total_damage']


@pytest.mark.parametrize('change', ['position', 'turn', 'wrong_target', 'lost_slot'])
async def test_ready_parent_validation_precedes_resources(client, db_session, pushing_battle,
        combat_server_dice, change):
    _, combat, _, ward, headers, url, _ = pushing_battle
    damage_body = await prepare_hit(client, pushing_battle, combat_server_dice)
    await arm_ready(db_session, pushing_battle)
    combat_server_dice(d20=[7], damage=[3])
    first = await client.post(url + '/damage-roll', headers=headers, json=damage_body)
    assert first.status_code == 200 and first.json()['pending_pushing'], first.text
    command = answer(combat, ward, first.json()['reaction_prompt'])
    await db_session.refresh(combat)
    await db_session.refresh(ward)
    paid_hp = ward.hp_current
    if change == 'position':
        combat.entity_positions = {**combat.entity_positions, ward.id: {'x': 4, 'y': 7}}
    elif change == 'turn':
        combat.round_number += 1
    elif change == 'lost_slot':
        ward.spell_slots = {'1st': 0}
    else:
        command['target_id'] = 'target'
    await db_session.commit()
    failed = await client.post(url + '/reaction', headers=headers, json=command)
    assert failed.status_code in {400, 409}, failed.text
    await db_session.refresh(ward)
    await db_session.refresh(combat)
    assert ward.hp_current == paid_hp and not combat.turn_states[ward.id]['reaction_used']
    assert ward.spell_slots == {'1st': 0 if change == 'lost_slot' else 3}
    if change in {'lost_slot', 'wrong_target'}:
        command = answer(combat, ward, first.json()['reaction_prompt'], 'decline')
        resumed = await client.post(url + '/reaction', headers=headers, json=command)
        assert resumed.status_code == 200 and not resumed.json()['pending_movement'], resumed.text


async def test_missed_ready_attack_can_riposte_before_push_continues(client, db_session, pushing_battle, combat_server_dice):
    from services.dnd_rules import calc_derived
    session, combat, _, ward, headers, url, _ = pushing_battle
    damage_body = await prepare_hit(client, pushing_battle, combat_server_dice)
    await arm_ready(db_session, pushing_battle)
    ward.subclass = 'Battle Master'
    ward.derived = {**calc_derived('Fighter', 13, ward.ability_scores, ward.subclass), 'ac': 10}
    ward.class_resources = {**ward.class_resources, 'maneuvers_known': ['riposte'], 'superiority_dice_remaining': 2}
    ward.equipment = {'weapons': [{'name': 'Longsword', 'equipped': True, 'damage': '1d8', 'damage_type': 'slashing'}]}
    combat.entity_positions = {**combat.entity_positions, 'archer': {'x': 6, 'y': 8}}
    state = deepcopy(combat.turn_states['archer'])
    state['ready_action']['is_ranged'] = False
    combat.turn_states = {**combat.turn_states, 'archer': state}
    enemies = deepcopy(session.game_state['enemies'])
    enemies[-1]['actions'] = [{'name': 'Sword', 'type': 'melee_attack', 'damage_dice': '1d6',
        'damage_type': 'slashing', 'attack_bonus': 5, 'range': 5}]
    session.game_state = {**session.game_state, 'enemies': enemies}
    await db_session.commit()
    combat_server_dice(d20=[1], damage=[3])
    start = await post_with_ready_release(client, url, '/damage-roll', headers=headers, json=damage_body)
    assert start.status_code == 200 and start.json()['pending_pushing'], start.text
    assert start.json()['reaction_prompt']['trigger'] == 'melee_attack_missed'
    combat_server_dice(d20=[19], damage=[3])
    command = answer(combat, ward, start.json()['reaction_prompt'], 'riposte')
    done = await client.post(url + '/reaction', headers=headers, json=command)
    assert done.status_code == 200 and not done.json()['pending_pushing'], done.text
    root = (await client.post(url + '/damage-roll', headers=headers, json=damage_body)).json()
    await db_session.refresh(session)
    enemy = next(item for item in session.game_state['enemies'] if item['id'] == 'archer')
    state = next(item for item in root['target_results'] if item.get('target_id') == 'archer')
    assert state['hp_current'] == enemy['hp_current'] < 100
    assert root['target_state']['position'] == {'x': 5, 'y': 9}
    assert (await client.post(url + '/reaction', headers=headers, json=command)).json() == done.json()
