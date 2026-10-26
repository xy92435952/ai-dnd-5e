"""Unapplied shared attacks close durably when either participant is absent."""
from copy import deepcopy
from datetime import datetime
from unittest.mock import Mock
from uuid import uuid4

import pytest

from services.character_control_service import set_character_control
from tests.integration.test_incoming_attack_timing import incoming_battle, ai_turn  # noqa: F401
from tests.integration.test_movement_incoming_reactions import prepare, choice
from tests.integration.test_ready_incoming_reactions import prepare_ready
from tests.integration.test_banishment_defense_recovery import mark_absent, STATUSES
from tests.integration.test_protection_style import protection_battle  # noqa: F401
from tests.integration.test_legendary_protection import battle as legendary_battle, start  # noqa: F401
from tests.integration.test_jump_landing_indomitable import landing_battle, land  # noqa: F401

pytestmark = pytest.mark.integration


async def begin(client, db, battle, dice, kind):
    session, hero, combat, headers, _ = battle
    backup = {**deepcopy(session.game_state['enemies'][0]), 'id': 'backup', 'name': 'Distant foe'}
    session.game_state = {**session.game_state, 'enemies': [*session.game_state['enemies'], backup]}
    combat.entity_positions = {**combat.entity_positions, 'backup': {'x': 19, 'y': 11}}
    body = await (prepare_ready if kind == 'ready' else prepare)(db, battle)
    hero.concentration = 'Bless'
    if kind == 'ai':
        combat.current_turn_index = 0
        combat.turn_states = {}
    if kind == 'opportunity':
        enemy = {**session.game_state['enemies'][0], 'traits': ['Sentinel']}
        session.game_state = {**session.game_state, 'enemies': [enemy, backup]}
    await db.commit()
    dice(d20=[19], damage=[6])
    url = f'/game/combat/{session.id}'
    if kind == 'ai':
        result = await ai_turn(client, battle)
    else:
        response = await client.post(url+'/move', headers=headers, json=body)
        assert response.status_code == 200, response.text
        result = response.json()
    assert any(item['type'] == 'parry' for item in result['reaction_prompt']['options'])
    return url, body, result, choice(hero, combat, result['reaction_prompt'])


@pytest.mark.parametrize('kind', ['ai', 'ready', 'opportunity'])
@pytest.mark.parametrize('who', ['source', 'target'])
@pytest.mark.parametrize('status', STATUSES)
@pytest.mark.parametrize('decline', [False, True])
@pytest.mark.parametrize('remove_position', [False, True])
async def test_saved_attack_cancels_without_cost_or_dice(client, db_session, incoming_battle,
        combat_server_dice, monkeypatch, kind, who, status, decline, remove_position):
    session, hero, combat, headers, decision = incoming_battle
    url, body, waiting, command = await begin(client, db_session, incoming_battle, combat_server_dice, kind)
    await mark_absent(db_session, session, combat, 'enemy' if who == 'source' else hero, status)
    if remove_position:
        await db_session.refresh(combat)
        positions = dict(combat.entity_positions)
        positions.pop('enemy' if who == 'source' else hero.id)
        combat.entity_positions = positions
        await db_session.commit()
    if decline: command['reaction_type'] = 'decline'
    snapshot = (await client.get(url, headers=headers)).json()
    restored = snapshot['turn_states'][hero.id]['pending_attack_reaction']
    assert restored['can_react'] and restored['options'] == []
    assert restored['pending_reaction_id'] == command['pending_reaction_id']
    rng = Mock(side_effect=AssertionError('expired hit must not roll'))
    monkeypatch.setattr('services.dnd_dice.random.randint', rng)
    response = await client.post(url+'/reaction', headers=headers, json=command)
    assert response.status_code == 200, response.text
    result = response.json()
    assert result['reaction_effect']['incoming_attack']['cancelled']
    assert result['reaction_effect']['incoming_attack']['damage'] == 0
    assert not result['reaction_prompt'] and not result.get('pending_save')
    assert (await client.post(url+'/reaction', headers=headers, json=command)).json() == result
    await db_session.refresh(hero)
    await db_session.refresh(combat)
    assert hero.hp_current == 30 and hero.concentration == 'Bless'
    assert hero.class_resources['superiority_dice_remaining'] == 4
    assert not combat.turn_states[hero.id].get('reaction_used')
    assert not combat.turn_states[hero.id].get('pending_attack_reaction')
    if kind == 'ai':
        assert combat.turn_states['enemy']['attacks_made'] == 1
        resumed = await ai_turn(client, incoming_battle)
        assert not resumed.get('reaction_prompt')
        await db_session.refresh(combat)
        assert not combat.turn_states['enemy'].get('ai_attack_continuation')
        assert decision.await_count == 1
    else:
        root = (await client.post(url+'/move', headers=headers, json=body)).json()
        assert root == result['movement_result']
        assert not root['pending_movement'] and not root['reaction_prompt']
        key = 'ready_action_results' if kind == 'ready' else 'opportunity_attacks'
        attack = root[key][0]
        assert len(root[key]) == 1 and attack['cancelled'] and attack['damage'] == 0
        assert attack['attack_result']['d20'] == 19 and not attack['attack_result']['hit']
        assert combat.turn_states['enemy']['reaction_used']
        assert not combat.turn_states[hero.id].get('pending_movement_continuation')
        if who == 'target':
            assert hero.id not in combat.entity_positions
            assert root['movement_stop']['reason'] == 'banished'
        else:
            assert combat.entity_positions[hero.id] == {'x': 6 if kind == 'ready' else 8, 'y': 5}
            assert not combat.turn_states[hero.id].get('sentinel_stop_turn_token')
        expected_cost = 1 if kind == 'ready' else 0 if who == 'target' else 2
        assert root['movement_cost'] == expected_cost
        assert combat.turn_states[hero.id]['movement_used'] == expected_cost
        assert decision.await_count == 0
    assert not rng.called


@pytest.mark.parametrize('kind', ['ai', 'ready', 'opportunity'])
@pytest.mark.parametrize('after_commit', [False, True])
async def test_cancel_and_parent_receipt_recover_commit_failure(client, db_session, incoming_battle,
        combat_server_dice, monkeypatch, kind, after_commit):
    import importlib
    session, hero, combat, headers, _ = incoming_battle
    url, body, _, command = await begin(client, db_session, incoming_battle, combat_server_dice, kind)
    await mark_absent(db_session, session, combat, hero)
    module = importlib.import_module('api.combat.reactions' if kind == 'ai' else 'services.state_revision_service')
    original = module.commit_revisioned
    async def fault(db, session, **kwargs):
        if after_commit: await original(db, session, **kwargs)
        raise RuntimeError('lost shared cancellation')
    monkeypatch.setattr(module, 'commit_revisioned', fault)
    with pytest.raises(RuntimeError, match='lost shared cancellation'):
        await client.post(url+'/reaction', headers=headers, json=command)
    monkeypatch.setattr(module, 'commit_revisioned', original)
    await db_session.refresh(combat)
    assert bool(combat.turn_states[hero.id].get('pending_attack_reaction')) == (not after_commit)
    if kind != 'ai':
        assert bool(combat.turn_states[hero.id].get('pending_movement_continuation')) == (not after_commit)
    response = await client.post(url+'/reaction', headers=headers, json=command)
    assert response.status_code == 200, response.text
    assert response.json()['reaction_effect']['incoming_attack']['cancelled']
    assert (await client.post(url+'/reaction', headers=headers, json=command)).json() == response.json()
    if kind != 'ai':
        assert (await client.post(url+'/move', headers=headers, json=body)).json() == response.json()['movement_result']
    await db_session.refresh(hero)
    assert hero.hp_current == 30 and hero.class_resources['superiority_dice_remaining'] == 4


@pytest.mark.parametrize('defense', ['shield', 'absorb_elements', 'uncanny_dodge', 'cutting_words', 'cutting_words_damage'])
@pytest.mark.parametrize('who', ['source', 'target'])
async def test_other_saved_defenses_cancel_before_spending(client, db_session, incoming_battle,
        combat_server_dice, monkeypatch, defense, who):
    session, hero, combat, headers, _ = incoming_battle
    if defense == 'absorb_elements':
        hero.known_spells = ['Absorb Elements']
        enemy = deepcopy(session.game_state['enemies'][0])
        enemy['derived']['damage_type'] = 'fire'
        session.game_state = {**session.game_state, 'enemies': [enemy]}
    elif defense == 'uncanny_dodge':
        hero.char_class, hero.level = 'Rogue', 5
    elif defense.startswith('cutting_words'):
        hero.char_class, hero.subclass, hero.level = 'Bard', 'Lore', 5
        hero.derived = {**hero.derived, 'subclass_effects': {'cutting_words': True, 'inspiration_die': 'd8'}}
    hero.class_resources = {'bardic_inspiration_remaining': 2, 'temporary_hp': 7}
    await db_session.commit()
    combat_server_dice(d20=[12], damage=[6])
    first = await ai_turn(client, incoming_battle)
    assert any(item['type'] == defense for item in first['reaction_prompt']['options'])
    await mark_absent(db_session, session, combat, 'enemy' if who == 'source' else hero)
    rng = Mock(side_effect=AssertionError('cancelled defense must not roll'))
    monkeypatch.setattr('services.dnd_dice.random.randint', rng)
    url = f'/game/combat/{session.id}'
    command = choice(hero, combat, first['reaction_prompt'], defense)
    for invalid in ({**command, 'target_id': 'unrelated'}, {**command, 'pending_reaction_id': str(uuid4())}):
        assert (await client.post(url+'/reaction', headers=headers, json=invalid)).status_code == 409
    result = await client.post(url+'/reaction', headers=headers, json=command)
    assert result.status_code == 200 and result.json()['reaction_effect']['incoming_attack']['cancelled'], result.text
    await db_session.refresh(hero)
    await db_session.refresh(combat)
    assert hero.hp_current == 30 and hero.spell_slots == {'1st': 3}
    assert hero.class_resources['temporary_hp'] == 7 and hero.class_resources['bardic_inspiration_remaining'] == 2
    assert not combat.turn_states[hero.id].get('reaction_used') and not rng.called


async def test_shared_cancellation_obeys_current_controller(client, db_session, incoming_battle,
        sample_user, combat_server_dice):
    from api.auth import create_token
    from models import User, SessionMember
    session, hero, combat, host, _ = incoming_battle
    url, body, _, command = await begin(client, db_session, incoming_battle, combat_server_dice, 'ready')
    await mark_absent(db_session, session, combat, hero)
    guest = User(id=str(uuid4()), username='incoming-defender', password_hash='unused')
    db_session.add(guest)
    await db_session.flush()
    session.is_multiplayer, session.host_user_id = True, sample_user.id
    set_character_control(session, hero, user_id=guest.id)
    db_session.add_all([SessionMember(session_id=session.id, user_id=sample_user.id, role='host', last_seen_at=datetime.utcnow()),
        SessionMember(session_id=session.id, user_id=guest.id, character_id=hero.id, role='player', last_seen_at=datetime.utcnow())])
    await db_session.commit()
    guest_headers = {'Authorization': f'Bearer {create_token(guest.id, guest.username)}'}
    host_view = (await client.get(url, headers=host)).json()
    guest_view = (await client.get(url, headers=guest_headers)).json()
    assert not host_view['turn_states'][hero.id].get('pending_attack_reaction')
    assert guest_view['turn_states'][hero.id]['pending_attack_reaction']['options'] == []
    assert 'pending_movement_continuation' not in str(host_view) + str(guest_view)
    assert (await client.post(url+'/reaction', headers=host, json=command)).status_code == 403
    result = await client.post(url+'/reaction', headers=guest_headers, json=command)
    assert result.status_code == 200 and not result.json()['pending_movement'], result.text
    await db_session.refresh(session)
    set_character_control(session, hero, user_id=sample_user.id)
    await db_session.commit()
    assert (await client.post(url+'/reaction', headers=guest_headers, json=command)).status_code == 403
    assert (await client.post(url+'/reaction', headers=host, json=command)).json() == result.json()
    assert (await client.post(url+'/move', headers=host, json=body)).json() == result.json()['movement_result']


@pytest.mark.parametrize('who', ['source', 'target'])
async def test_applied_damage_survives_absence_during_movement_aftermath(client, db_session, incoming_battle,
        combat_server_dice, monkeypatch, who):
    session, hero, combat, headers, _ = incoming_battle
    body = await prepare(db_session, incoming_battle)
    hero.known_spells, hero.spell_slots = ['Hellish Rebuke'], {'1st': 1}
    await db_session.commit()
    combat_server_dice(d20=[19], damage=[6])
    url = f'/game/combat/{session.id}'
    first = (await client.post(url+'/move', headers=headers, json=body)).json()
    after = await client.post(url+'/reaction', headers=headers,
        json=choice(hero, combat, first['reaction_prompt'], 'decline'))
    assert after.status_code == 200, after.text
    assert after.json()['reaction_prompt']['resolution_stage'] == 'after_damage'
    await db_session.refresh(hero)
    paid_hp = hero.hp_current
    assert paid_hp < 30
    await mark_absent(db_session, session, combat, 'enemy' if who == 'source' else hero)
    rng = Mock(side_effect=AssertionError('already applied damage must not repeat'))
    monkeypatch.setattr('services.dnd_dice.random.randint', rng)
    command = choice(hero, combat, after.json()['reaction_prompt'], 'decline')
    result = await client.post(url+'/reaction', headers=headers, json=command)
    assert result.status_code == 200 and not result.json()['pending_movement'], result.text
    await db_session.refresh(hero)
    assert hero.hp_current == paid_hp and hero.spell_slots['1st'] == 1 and not rng.called
    root = (await client.post(url+'/move', headers=headers, json=body)).json()
    assert root['opportunity_attacks'][0]['damage'] == 30 - paid_hp
    assert not root['reaction_prompt']


@pytest.mark.parametrize('attack', [False, True])
async def test_shared_settlement_does_not_cancel_ongoing_non_attack_damage(db_session, incoming_battle,
        monkeypatch, attack):
    from services.combat_incoming_attack_service import capture_incoming_hit, settle_incoming_hit
    session, hero, combat, _, _ = incoming_battle
    hero.concentration, hero.known_spells = None, []
    await db_session.commit()
    pending = capture_incoming_hit(hero, attacker_id='enemy', attacker_name='Source',
        attack_roll={'hit': True}, damage=4, damage_type='cold', is_ranged=False)
    pending['is_attack'] = attack
    await mark_absent(db_session, session, combat, hero)
    rng = Mock(side_effect=AssertionError('no new dice'))
    monkeypatch.setattr('services.dnd_dice.random.randint', rng)
    result = await settle_incoming_hit(db_session, session, combat, hero, pending)
    assert result['damage'] == (0 if attack else 4)
    assert hero.hp_current == (30 if attack else 26)
    assert not result['reaction_prompt'] and not rng.called


async def test_absent_mover_keeps_completed_legs_hazard_and_evasive_cost(client, db_session,
        incoming_battle, combat_server_dice, monkeypatch):
    session, hero, combat, headers, _ = incoming_battle
    body = await prepare(db_session, incoming_battle, evasive=True)
    combat.entity_positions = {hero.id: {'x': 1, 'y': 5}, 'enemy': {'x': 4, 'y': 6}}
    combat.grid_data = {'2_5': {'terrain': 'hazard', 'damage_dice': '1d4'}}
    body['to_x'] = 7
    await db_session.commit()
    combat_server_dice(d20=[19], damage=[2, 1, 5])
    url = f'/game/combat/{session.id}'
    first = (await client.post(url+'/move', headers=headers, json=body)).json()
    assert first['pending_movement'] and first['movement_used'] == 4
    await db_session.refresh(hero)
    hp, dice_remaining = hero.hp_current, hero.class_resources['superiority_dice_remaining']
    assert hp < 30 and dice_remaining == 3
    await mark_absent(db_session, session, combat, hero)
    rng = Mock(side_effect=AssertionError('completed squares must not repeat'))
    monkeypatch.setattr('services.dnd_dice.random.randint', rng)
    result = await client.post(url+'/reaction', headers=headers,
        json=choice(hero, combat, first['reaction_prompt']))
    assert result.status_code == 200, result.text
    final = result.json()['movement_result']
    assert final['movement_used'] == final['movement_cost'] == 4 and len(final['movement_path']) == 4
    assert final['hazard_results'] == first['hazard_results']
    assert final['movement']['evasive_footwork']['ended']
    assert final['opportunity_attacks'][0]['cancelled'] and hero.id not in final['entity_positions']
    assert (await client.post(url+'/move', headers=headers, json=body)).json() == final
    await db_session.refresh(hero)
    assert hero.hp_current == hp and hero.class_resources['superiority_dice_remaining'] == dice_remaining
    assert not rng.called


async def test_absence_after_landing_preserves_landing_and_cancels_unapplied_hazard(client, db_session,
        landing_battle, combat_server_dice, monkeypatch):
    session, hero, combat, headers, url, body = landing_battle
    defense, pending = await land(client, landing_battle, combat_server_dice)
    assert pending['movement_result']['movement']['jump']['landed']
    await db_session.refresh(hero)
    hp_after_attack = hero.hp_current
    resources_before = deepcopy(hero.class_resources)
    await mark_absent(db_session, session, combat, hero)
    rng = Mock(side_effect=AssertionError('landing and hazard dice must not repeat'))
    monkeypatch.setattr('services.dnd_dice.random.randint', rng)
    decision = choice(hero, combat, pending['reaction_prompt'], 'decline')
    result = await client.post(url+'/reaction', headers=headers, json=decision)
    assert result.status_code == 200, result.text
    final = result.json()['movement_result']
    assert not final['pending_save'] and not final['pending_movement']
    assert final['movement_cost'] == final['movement_used'] == 5
    assert final['movement']['jump']['landed'] and not final['movement']['jump']['in_flight']
    hazard = final['hazard_result']
    assert hazard['damage'] == 0 and hazard['cancelled'] and not hazard['applied']
    assert hazard['rolled_damage'] == 5 and hazard['damage_roll']['rolls'] == [5]
    assert hero.id not in final['entity_positions']
    assert final['opportunity_attacks'] == pending['movement_result']['opportunity_attacks']
    await db_session.refresh(hero)
    assert hero.hp_current == hp_after_attack
    assert {key: value for key, value in hero.class_resources.items() if key != 'banishment'} == resources_before
    assert not rng.called
    assert (await client.post(url+'/move', headers=headers, json=body)).json() == final
    assert (await client.post(url+'/reaction', headers=headers, json=defense)).json()['movement_result'] == final


@pytest.mark.parametrize('change', ['turn', 'position'])
async def test_absence_does_not_authorize_an_unrelated_movement_frame(client, db_session, incoming_battle,
        combat_server_dice, change):
    session, hero, combat, headers, _ = incoming_battle
    url, _, _, command = await begin(client, db_session, incoming_battle, combat_server_dice, 'ready')
    await mark_absent(db_session, session, combat, hero)
    await db_session.refresh(combat)
    if change == 'turn': combat.round_number += 1
    else: combat.entity_positions = {**combat.entity_positions, hero.id: {'x': 9, 'y': 9}}
    await db_session.commit()
    result = await client.post(url+'/reaction', headers=headers, json=command)
    assert result.status_code == 409, result.text
    await db_session.refresh(combat)
    assert combat.turn_states[hero.id]['pending_attack_reaction']


@pytest.mark.parametrize('who', ['source', 'secondary'])
async def test_secondary_sweep_cancellation_keeps_paid_primary_hit(client, db_session, incoming_battle,
        combat_server_dice, monkeypatch, who):
    from tests.integration.test_reaction_sweeping import ready_case, sweep_choice, FRAME
    session, hero, actor, target, target_id, combat, headers, url, move, release, first = await ready_case(
        client, db_session, incoming_battle, combat_server_dice, defense='parry')
    command = sweep_choice(actor, combat, first['reaction_prompt'], target_id)
    combat_server_dice(d20=[1], damage=[5])
    waiting = await client.post(url+'/reaction', headers=headers, json=command)
    assert waiting.status_code == 200 and waiting.json()['pending_movement'], waiting.text
    await mark_absent(db_session, session, combat, actor if who == 'source' else target)
    rng = Mock(side_effect=AssertionError('primary hit and sweep die must not repeat'))
    monkeypatch.setattr('services.dnd_dice.random.randint', rng)
    answer = choice(target, combat, waiting.json()['reaction_prompt'])
    response = await client.post(url+'/reaction', headers=headers, json=answer)
    assert response.status_code == 200 and not response.json()['pending_movement'], response.text
    ready = response.json()['movement_result']['ready_action_results'][0]
    assert ready['damage'] == 6 and ready['sweeping_attack']['total_damage'] == 0
    assert not ready['sweeping_attack']['hit'] and not ready['sweeping_attack']['awaiting_damage']
    await db_session.refresh(hero)
    await db_session.refresh(target)
    await db_session.refresh(actor)
    await db_session.refresh(combat)
    assert hero.hp_current == 44 and target.hp_current == 50
    assert actor.class_resources['superiority_dice_remaining'] == 2
    assert target.class_resources['superiority_dice_remaining'] == 2
    assert FRAME not in combat.turn_states[actor.id] and not rng.called
    for path, payload in (('/move', move), ('/reaction', release), ('/reaction', command), ('/reaction', answer)):
        replay = await client.post(url+path, headers=headers, json=payload)
        assert replay.status_code == 200 and not replay.json()['pending_movement'], replay.text


@pytest.mark.parametrize('who', ['source', 'target'])
@pytest.mark.parametrize('status', STATUSES)
@pytest.mark.parametrize('decline', [False, True])
async def test_legendary_rolled_hit_updates_boss_and_guard_receipts(client, db_session, legendary_battle,
        boss_window_intent, combat_server_dice, monkeypatch, who, status, decline):
    session, guard, combat, headers, _, ward = legendary_battle
    set_character_control(session, ward, user_id=guard.user_id)
    ward.known_spells, ward.spell_slots = ['Shield'], {'1st': 3}
    await db_session.commit()
    body, first = await start(client, legendary_battle, boss_window_intent)
    guard_command = choice(guard, combat, first['reaction_prompt'], 'protection')
    combat_server_dice(d20=[12, 12], damage=[6])
    url = f'/game/combat/{session.id}'
    response = await client.post(url+'/reaction', headers=headers, json=guard_command)
    assert response.status_code == 200, response.text
    waiting = response.json()
    assert waiting['reaction_prompt']['resolution_stage'] == 'before_damage'
    await mark_absent(db_session, session, combat, 'enemy' if who == 'source' else ward, status)
    rng = Mock(side_effect=AssertionError('cancelled legendary hit must not roll'))
    monkeypatch.setattr('services.dnd_dice.random.randint', rng)
    command = choice(ward, combat, waiting['reaction_prompt'], 'decline' if decline else 'shield')
    response = await client.post(url+'/reaction', headers=headers, json=command)
    assert response.status_code == 200, response.text
    assert (await client.post(url+'/reaction', headers=headers, json=command)).json() == response.json()
    root = (await client.post(url+'/legendary-action', headers=headers, json=body)).json()
    assert root['resolution'] == 'interrupted' and root['total_damage'] == 0 and not root['hit']
    assert not root['reaction_prompt'] and not root['pending_save']
    assert root['dice_result']['attack'] == waiting['legendary_action']['attack']
    guard_replay = (await client.post(url+'/reaction', headers=headers, json=guard_command)).json()
    assert guard_replay['legendary_action'] == root['dice_result']
    assert not guard_replay['reaction_prompt'] and not guard_replay['pending_save']
    await db_session.refresh(ward)
    await db_session.refresh(session)
    assert ward.hp_current == 30 and ward.spell_slots['1st'] == 3
    assert session.game_state['enemies'][0]['legendary_action_uses_remaining'] == 2
    assert not rng.called
