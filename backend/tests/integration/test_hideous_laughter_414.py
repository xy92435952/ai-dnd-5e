"""2014 Hideous Laughter: native cast, exact payment and source duration."""
from copy import deepcopy
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest

from tests.integration.test_authoritative_combat_spells import spell_battle  # noqa: F401
from tests.integration.test_burning_hands_147_acceptance import dice_spy
from tests.integration.test_instant_counterspell import counter_battle  # noqa: F401
from tests.integration.test_slow_ai_spell_delay import turn

pytestmark = pytest.mark.integration


async def setup_laughter(db, battle, intelligence, *, slots=None):
    session, caster, combat, headers, body = battle
    caster.known_spells = caster.prepared_spells = ["Tasha's Hideous Laughter"]
    caster.spell_slots = slots or {'1st': 3}
    caster.equipment = {'gear': ['Component Pouch']}
    actors = deepcopy(session.game_state['enemies'])
    actors[0].update(ability_scores={'int': intelligence, 'wis': 10}, conditions=['poisoned'])
    session.game_state = {**session.game_state, 'enemies': actors}
    await db.commit()
    return session, caster, combat, headers, {**body, 'spell_name': "Tasha's Hideous Laughter"}


async def post(client, session, headers, endpoint, body, *, status=200):
    response = await client.post(f'/game/combat/{session.id}/{endpoint}', headers=headers, json=body)
    assert response.status_code == status, response.text
    return response.json()


@pytest.mark.parametrize('intelligence, rolled', [(4, 0), (5, 1), (10, 1)])
async def test_laughter_initial_target_and_single_cast_receipt(
        client, db_session, spell_battle, combat_server_dice, monkeypatch, intelligence, rolled):
    session, caster, combat, headers, command = await setup_laughter(db_session, spell_battle, intelligence)
    monkeypatch.setattr('api.combat.spell_rolls.narrate_action', AsyncMock(return_value=None))
    combat_server_dice(d20=[2 if intelligence==5 else 20])
    dice = dice_spy(monkeypatch)
    result = await post(client, session, headers, 'spell', command)
    assert await post(client, session, headers, 'spell', command) == result
    assert sum(call.args == (1,20) for call in dice.call_args_list) == rolled
    await db_session.refresh(session)
    await db_session.refresh(caster)
    await db_session.refresh(combat)
    target = session.game_state['enemies'][0]
    assert caster.spell_slots == {'1st':2} and combat.turn_states[caster.id]['action_used']
    assert target['hp_current'] == 100 and result['damage'] == 0
    if intelligence == 5:
        assert set(target['conditions']) == {'poisoned','incapacitated','prone'}
        assert caster.concentration
        assert caster.class_resources['_concentration_instance']['expires_at_tick'] == 10
        assert target['condition_durations']['incapacitated']['duration_rounds'] == 10
    else:
        assert target['conditions'] == ['poisoned'] and not caster.concentration


@pytest.mark.parametrize('invalid', ['two_targets','out_of_range','invisible','components'])
async def test_laughter_invalid_aim_or_material_does_not_pay(
        client, db_session, spell_battle, monkeypatch, invalid):
    session, caster, combat, headers, command = await setup_laughter(db_session, spell_battle, 10, slots={'2nd':1})
    command['spell_level'] = 2
    if invalid == 'two_targets':
        command['target_ids'] = ['target', caster.id]
    elif invalid == 'out_of_range':
        combat.entity_positions = {**combat.entity_positions, 'target': {'x':6,'y':5,'z':31}}
    elif invalid == 'invisible':
        actors = deepcopy(session.game_state['enemies'])
        actors[0]['conditions'].append('invisible')
        session.game_state = {**session.game_state, 'enemies':actors}
    else:
        caster.equipment = {}
    await db_session.commit()
    dice = dice_spy(monkeypatch)
    await post(client, session, headers, 'spell', command, status=400)
    assert not [call for call in dice.call_args_list if call.args == (1,20)]
    await db_session.refresh(caster)
    await db_session.refresh(combat)
    assert caster.spell_slots == {'2nd':1} and not caster.concentration
    assert not (combat.turn_states or {}).get(caster.id, {}).get('action_used')


async def test_enemy_turn_end_laughter_save_ends_spell_and_preserves_prone(
        client, db_session, spell_battle, combat_server_dice, monkeypatch):
    session, caster, combat, headers, command = await setup_laughter(db_session, spell_battle, 10)
    monkeypatch.setattr('api.combat.spell_rolls.narrate_action', AsyncMock(return_value=None))
    monkeypatch.setattr('services.ai_combat_agent.get_ai_decision',
        AsyncMock(return_value={'action_type':'end_turn','_planned':True}))
    combat_server_dice(d20=[2, 20])
    dice = dice_spy(monkeypatch)
    await post(client, session, headers, 'spell', command)
    await post(client, session, headers, 'end-turn', {**turn(combat), 'request_id':str(uuid4())})
    await db_session.refresh(combat)
    assert combat.turn_order[combat.current_turn_index]['character_id']=='target'
    from services.combat_repeat_save_service import has_repeat_save
    await db_session.refresh(session)
    actor=session.game_state['enemies'][0]
    assert has_repeat_save(actor, combat=combat, entity_id='target'), actor.get('condition_durations')
    request = turn(combat)
    result = await post(client, session, headers, 'ai-turn', request)
    assert await post(client, session, headers, 'ai-turn', request) == result
    assert len(result['condition_end_saves']) == 1 and result['condition_end_saves'][0]['ended']
    await db_session.refresh(session)
    await db_session.refresh(caster)
    assert set(session.game_state['enemies'][0]['conditions']) == {'poisoned','prone'}, {key:result.get(key) for key in ('action','condition_end_saves','round_number','narration')}
    assert not caster.concentration
    assert sum(call.args == (1,20) for call in dice.call_args_list) == 2


async def test_laughter_player_can_crawl_but_cannot_stand_or_jump(
        client, db_session, spell_battle, combat_server_dice, monkeypatch, sample_user):
    from services.character_control_service import set_character_control
    from tests.integration.test_mending_targets import companion

    session, caster, combat, headers, command = await setup_laughter(db_session, spell_battle, 10)
    actor = await companion(db_session, session, caster)
    actor.is_player, actor.user_id = True, sample_user.id
    set_character_control(session, actor, user_id=sample_user.id)
    session.game_state = {**session.game_state, 'companion_ids':[actor.id]}
    combat.turn_order = [combat.turn_order[0],
        {'character_id':actor.id, 'name':actor.name, 'is_player':True}, combat.turn_order[1]]
    combat.entity_positions = {**combat.entity_positions, actor.id:{'x':5,'y':6}}
    combat.grid_data = {'6_6':'difficult'}
    await db_session.commit()
    monkeypatch.setattr('api.combat.spell_rolls.narrate_action', AsyncMock(return_value=None))
    combat_server_dice(d20=[2,20])
    await post(client, session, headers, 'spell', {**command,'target_ids':[actor.id]})
    await db_session.refresh(actor)
    assert set(actor.conditions) == {'incapacitated','prone'}
    await post(client, session, headers, 'end-turn', {**turn(combat),'request_id':str(uuid4())})
    await db_session.refresh(combat)
    assert combat.turn_order[combat.current_turn_index]['character_id']==actor.id
    request = {**turn(combat),'entity_id':actor.id}
    await post(client, session, headers, 'move',
        {**request,'to_x':5,'to_y':6,'request_id':str(uuid4())},status=400)
    await post(client, session, headers, 'move',
        {**request,'to_x':6,'to_y':6,'request_id':str(uuid4()),'jump_mode':'standing'},status=400)
    moved = {**request,'to_x':7,'to_y':6,'request_id':str(uuid4())}
    result = await post(client, session, headers, 'move', moved)
    assert not result['stood_up'] and result['stand_up_cost']==0
    assert result['x']==7 and result['movement_used']==5
    assert await post(client, session, headers, 'move', moved)==result
    await db_session.refresh(actor)
    await db_session.refresh(combat)
    assert set(actor.conditions)=={'incapacitated','prone'}
    reply = await post(client, session, headers, 'end-turn', {**turn(combat),'request_id':str(uuid4())})
    assert reply['condition_end_saves'][0]['ended']
    await db_session.refresh(actor)
    await db_session.refresh(caster)
    assert actor.conditions==['prone'] and not caster.concentration


async def test_laughter_initial_ai_cast_uses_same_source_and_original_turn_receipt(
        client, db_session, spell_battle, combat_server_dice, monkeypatch):
    session, caster, combat, headers, _ = await setup_laughter(db_session, spell_battle, 5)
    url = f'/game/sessions/{session.id}/characters/{caster.id}/controller'
    response = await client.post(url, headers=headers, json={'kind':'ai','policy':'automatic'})
    assert response.status_code == 200, response.text
    decide = AsyncMock(return_value={'action_type':'spell','action_name':"Tasha's Hideous Laughter",
        'target_id':'target','spell_level':1,'_planned':True})
    monkeypatch.setattr('services.ai_combat_agent.get_ai_decision', decide)
    monkeypatch.setattr('api.combat.ai_turn_spell.narrate_action', AsyncMock(return_value=None))
    combat_server_dice(d20=[2])
    dice = dice_spy(monkeypatch)
    request = turn(combat)
    result = await post(client, session, headers, 'ai-turn', request)
    assert await post(client, session, headers, 'ai-turn', request)==result
    assert decide.await_count==1
    await db_session.refresh(session)
    await db_session.refresh(caster)
    assert set(session.game_state['enemies'][0]['conditions']) == {'poisoned','prone','incapacitated'}
    assert caster.spell_slots == {'1st':2} and caster.concentration
    assert sum(call.args == (1,20) for call in dice.call_args_list)==1


@pytest.mark.parametrize('kind', ['enemy', 'character', 'immune', 'enemy_low_hp', 'enemy_lost_response'])
async def test_laughter_damage_save_uses_one_advantage_pair_per_positive_missile(
        client, db_session, spell_battle, combat_server_dice, monkeypatch, sample_user, kind):
    from sqlalchemy import select
    from models import GameLog
    from services.character_control_service import set_character_control
    from services.dnd_character_rules import set_temporary_hp
    from tests.integration.test_mending_targets import companion

    session, caster, combat, headers, command = await setup_laughter(db_session, spell_battle, 10)
    striker = await companion(db_session, session, caster)
    striker.is_player, striker.user_id, striker.char_class = True, sample_user.id, 'Wizard'
    striker.known_spells = striker.prepared_spells = ['魔法飞弹']
    striker.spell_slots = {'1st': 2}
    striker.equipment = {'gear': ['Component Pouch']}
    set_character_control(session, striker, user_id=sample_user.id)
    combat.turn_order = [combat.turn_order[0],
        {'character_id': striker.id, 'name': striker.name, 'is_player': True}, combat.turn_order[1]]
    combat.entity_positions = {**combat.entity_positions, striker.id: {'x': 5, 'y': 6}}
    target = None
    if kind == 'character':
        target = await companion(db_session, session, caster)
        target.ability_scores = {**target.ability_scores, 'int': 10}
        target.conditions = ['poisoned']
        combat.turn_order = [*combat.turn_order, {'character_id': target.id, 'name': target.name}]
        combat.entity_positions = {**combat.entity_positions, target.id: {'x': 6, 'y': 6}}
    enemies = deepcopy(session.game_state['enemies'])
    if kind == 'immune':
        enemies[0]['immunities'] = ['force']
    if kind == 'enemy_low_hp':
        enemies[0]['hp_current'] = 2
    victim = target if target is not None else enemies[0]
    target_id = target.id if target is not None else enemies[0]['id']
    initial_hp = target.hp_current if target is not None else enemies[0]['hp_current']
    set_temporary_hp(victim, 6, source='test')
    session.game_state = {**session.game_state, 'enemies': enemies,
        'companion_ids': [striker.id, *([target.id] if target is not None else [])]}
    await db_session.commit()

    monkeypatch.setattr('api.combat.spell_rolls.narrate_action', AsyncMock(return_value=None))
    combat_server_dice(d20=[2, 2, 4, 3, 20], damage=[2])
    dice = dice_spy(monkeypatch)
    applied = await post(client, session, headers, 'spell', {**command, 'target_ids': [target_id]})
    await db_session.refresh(target if target is not None else session)
    initial_target_conditions = target.conditions if target is not None else session.game_state['enemies'][0]['conditions']
    assert 'incapacitated' in initial_target_conditions, applied
    await post(client, session, headers, 'end-turn', {**turn(combat), 'request_id': str(uuid4())})
    await db_session.refresh(combat)
    missile = {**turn(combat), 'caster_id': striker.id, 'spell_name': '魔法飞弹',
        'spell_level': 1, 'target_ids': [target_id], 'request_id': str(uuid4())}
    if kind == 'enemy_lost_response':
        from api.combat import spell_rolls
        original_commit = spell_rolls.commit_revisioned
        commits = []

        async def lose_confirm_response(*args, **kwargs):
            await original_commit(*args, **kwargs)
            commits.append(1)
            if len(commits) == 2:
                raise RuntimeError('lost missile result after commit')

        with monkeypatch.context() as fault:
            fault.setattr(spell_rolls, 'commit_revisioned', lose_confirm_response)
            with pytest.raises(RuntimeError, match='lost missile result'):
                await post(client, session, headers, 'spell', missile)
        await db_session.refresh(session)
        assert session.game_state['enemies'][0]['hp_current'] == 97
    result = await post(client, session, headers, 'spell', missile)
    assert result['damage'] == (0 if kind == 'immune' else 9)
    assert await post(client, session, headers, 'spell', missile) == result
    for actor in (session, caster, striker, *([target] if target is not None else [])):
        await db_session.refresh(actor)
    victim = target if target is not None else session.game_state['enemies'][0]
    from services.combat_core_spell_service import field
    assert field(victim, 'hp_current') == max(0, initial_hp - (0 if kind == 'immune' else 3))
    assert striker.spell_slots == {'1st': 1} and caster.spell_slots == {'1st': 2}
    assert sum(call.args == (1, 4) for call in dice.call_args_list) == 1
    logs = await db_session.scalars(select(GameLog).where(GameLog.session_id == session.id).order_by(GameLog.created_at))
    saves = [row.dice_result for row in logs
        if (row.dice_result or {}).get('type') == 'condition_damage_save']
    if kind == 'immune':
        assert sum(c.args == (1, 20) for c in dice.call_args_list) == 1
        assert not saves and caster.concentration and 'incapacitated' in field(victim, 'conditions')
    else:
        assert sorted((row['save']['d20'], row['save']['other_roll'], row['ended']) for row in saves) == [
            (4, 2, False), (20, 3, True)]
        assert all(row['save']['advantage'] and row['save']['ability'] == 'wis'
            and row['actor_id'] == target_id and '_condition_save_source' not in row for row in saves)
        assert [dart.get('condition_damage_save') for dart in result['dice_detail']['missiles']] == [
            next(row for row in saves if not row['ended']), next(row for row in saves if row['ended']), None]
        assert sum(c.args == (1, 20) for c in dice.call_args_list) == 5
        assert not caster.concentration and set(field(victim, 'conditions')) == {'poisoned', 'prone'}


async def test_laughter_damage_save_on_hidden_enemy_does_not_add_public_dice(
        client, db_session, spell_battle, combat_server_dice, monkeypatch):
    from sqlalchemy import select
    from models import GameLog
    from services.combat_enemy_damage_service import apply_enemy_injury

    session, caster, combat, headers, command = await setup_laughter(db_session, spell_battle, 10)
    monkeypatch.setattr('api.combat.spell_rolls.narrate_action', AsyncMock(return_value=None))
    combat_server_dice(d20=[2, 3, 20])
    dice = dice_spy(monkeypatch)
    await post(client, session, headers, 'spell', command)
    await db_session.refresh(session)
    await db_session.refresh(caster)
    assert caster.concentration
    enemies = deepcopy(session.game_state['enemies'])
    enemy = enemies[0]
    assert 'incapacitated' in enemy['conditions']
    enemy['conditions'].append('hidden')

    settled = await apply_enemy_injury(db_session, session=session, enemy=enemy, enemies=enemies,
        combat=combat, damage=3)
    await db_session.commit()
    await db_session.refresh(session)
    await db_session.refresh(caster)
    assert not caster.concentration
    assert set(session.game_state['enemies'][0]['conditions']) == {'prone', 'poisoned', 'hidden'}
    assert 'condition_damage_save' not in settled['target_state']
    assert sum(c.args == (1, 20) for c in dice.call_args_list) == 3
    logs = await db_session.scalars(select(GameLog).where(GameLog.session_id == session.id))
    assert not any((row.dice_result or {}).get('type') == 'condition_damage_save' for row in logs)


@pytest.mark.parametrize('mode', ['release', 'decline', 'out_of_range', 'behind_wall', 'intelligence_4', 'save_success'])
async def test_laughter_ready_release_uses_live_target_and_original_payment(
        client, db_session, spell_battle, combat_server_dice, monkeypatch, sample_user, mode):
    from services.character_control_service import set_character_control
    from services.combat_turn_state_service import get_turn_state
    from tests.integration.test_mending_targets import companion

    session, caster, combat, headers, _ = await setup_laughter(db_session, spell_battle, 10)
    mover = await companion(db_session, session, caster)
    mover.is_player, mover.user_id = True, sample_user.id
    mover.ability_scores = {**mover.ability_scores, 'int': 4 if mode == 'intelligence_4' else 10, 'wis': 10}
    mover.derived = {**mover.derived, 'saving_throws': {'wis': 0}}
    set_character_control(session, mover, user_id=sample_user.id)
    session.game_state = {**session.game_state, 'companion_ids': [mover.id]}
    combat.turn_order = [combat.turn_order[0],
        {'character_id': mover.id, 'name': mover.name, 'is_player': True}, combat.turn_order[1]]
    destination = 12 if mode == 'out_of_range' else 11
    combat.entity_positions = {**combat.entity_positions, mover.id: {'x': destination + 1, 'y': 5}}
    if mode == 'behind_wall':
        combat.grid_data = {'8_5': 'wall'}
    await db_session.commit()

    combat_server_dice(d20=[20 if mode == 'save_success' else 2])
    spy = dice_spy(monkeypatch)
    ready = {**turn(combat), 'request_id': str(uuid4()), 'entity_id': caster.id, 'action_type': 'spell',
        'target_id': mover.id, 'trigger': 'target_moves', 'trigger_match': 'any_movement',
        'spell_name': "Tasha's Hideous Laughter", 'spell_level': 1}
    declaration = await post(client, session, headers, 'ready-action', ready)
    assert declaration['ready_action'] and not spy.call_args_list
    await db_session.refresh(caster)
    assert caster.spell_slots == {'1st': 2} and caster.concentration.startswith('准备法术:')
    await post(client, session, headers, 'end-turn', {**turn(combat), 'request_id': str(uuid4())})
    await db_session.refresh(combat)
    move = {**turn(combat), 'request_id': str(uuid4()), 'entity_id': mover.id, 'to_x': destination, 'to_y': 5}
    opened = await post(client, session, headers, 'move', move)
    assert opened['pending_movement'] and not spy.call_args_list, opened
    state = (await client.get(f'/game/combat/{session.id}', headers=headers)).json()['turn_states']
    prompt = state[caster.id]['pending_ready_trigger']
    answer = {'character_id': caster.id, 'combat_id': str(combat.id), 'target_id': mover.id,
        'pending_reaction_id': prompt['pending_reaction_id'],
        'reaction_type': 'decline' if mode == 'decline' else 'ready_spell'}
    resolved = await post(client, session, headers, 'reaction', answer)
    finished = await post(client, session, headers, 'move', move)
    assert await post(client, session, headers, 'reaction', answer) == resolved
    assert await post(client, session, headers, 'ready-action', ready) == declaration
    assert await post(client, session, headers, 'move', move) == finished
    for row in (caster, mover, combat):
        await db_session.refresh(row)
    outcome, = finished['ready_action_results']
    assert caster.spell_slots == {'1st': 2}
    assert combat.entity_positions[mover.id] == {'x': destination, 'y': 5}
    assert sum(call.args == (1, 20) for call in spy.call_args_list) == int(mode in {'release', 'save_success'})
    state = get_turn_state(combat, caster.id)
    if mode == 'release':
        assert outcome['applied'] and state['reaction_used']
        assert {'incapacitated', 'prone'} <= set(mover.conditions)
        assert caster.concentration and '准备法术' not in caster.concentration
        assert caster.class_resources['_concentration_instance']['expires_at_tick'] == 10
    elif mode == 'decline':
        assert outcome['reason'] == 'declined_trigger' and not state.get('reaction_used')
        assert caster.concentration.startswith('准备法术:') and state['ready_action']
    elif mode in {'intelligence_4', 'save_success'}:
        assert outcome['applied'] and state['reaction_used']
        assert outcome['concentration_ended'] and not outcome.get('concentration_started')
        assert not mover.conditions and not caster.concentration
    else:
        assert not outcome['applied'] and not state.get('reaction_used')
        assert not mover.conditions and not caster.concentration


async def test_laughter_ready_countered_before_any_target_roll(
        client, db_session, counter_battle, monkeypatch):
    from tests.integration.test_ready_counterspell import command, declare

    session, caster, combat, _, _ = counter_battle
    caster.known_spells = caster.prepared_spells = ["Tasha's Hideous Laughter"]
    caster.ability_scores = {**caster.ability_scores, 'int': 16}
    enemies = deepcopy(session.game_state['enemies'])
    enemies[0]['ability_scores'] = {'int': 10, 'wis': 10}
    session.game_state = {**session.game_state, 'enemies': enemies}
    await db_session.commit()
    dice = dice_spy(monkeypatch)
    ready = command(caster, combat, spell_name="Tasha's Hideous Laughter")
    resolved, _ = await declare(client, counter_battle, ready)
    replay, _ = await declare(client, counter_battle, ready)
    assert resolved == replay and resolved['dice_result']['counterspelled']
    assert not resolved['ready_action'] and not dice.call_args_list
    for row in (caster, combat, session):
        await db_session.refresh(row)
    assert caster.spell_slots['1st'] == 2 and not caster.concentration
    assert session.game_state['enemies'][0]['spell_slots'] == {'3rd': 1}
    assert not session.game_state['enemies'][0].get('conditions')


@pytest.mark.parametrize('case', [
    'affected', 'saved', 'immune', 'out_of_range', 'wall', 'unpaid', 'broken_hold',
    'partial_route', 'rollback', 'lost_response',
])
async def test_laughter_saved_enemy_ready_uses_current_aim_without_recasting(
        client, db_session, spell_battle, combat_server_dice, monkeypatch, case):
    from services.combat_ready_action_service import build_ready_spell_payload
    from services.combat_ready_spell_concentration_service import build_ready_spell_concentration_name
    from services.combat_turn_state_service import get_turn_state

    session, mover, combat, headers, _ = spell_battle
    spell_name = '塔莎狂笑术'
    marker = build_ready_spell_concentration_name(spell_name)
    mover.ability_scores = {**mover.ability_scores, 'int': 4 if case == 'immune' else 10, 'wis': 10}
    mover.derived = {**mover.derived, 'saving_throws': {'wis': 0}}
    mover.proficient_saves = []
    mover.conditions = ['poisoned']
    mover.known_spells = mover.prepared_spells = ['Counterspell']
    mover.spell_slots = {'3rd': 1}
    saved = build_ready_spell_payload(actor_id='target', actor_name='Readying mage', target_id=mover.id,
        target_name=mover.name, spell_name=spell_name, spell_level=2,
        trigger_match='any_movement', slot_already_consumed=case != 'unpaid',
        concentration_spell_name=marker)
    combat.turn_states = {'target': {'action_used': True, 'ready_action': saved}}
    start, destination = (14, 13) if case == 'out_of_range' else (13, 12)
    combat.entity_positions = {'target': {'x': 6, 'y': 5}, mover.id: {'x': start, 'y': 5}}
    if case == 'wall':
        combat.grid_data = {'9_5': 'wall'}
    enemy = {**session.game_state['enemies'][0], 'name': 'Readying mage', 'level': 5,
        'derived': {'hp_max': 100, 'ac': 10, 'spell_save_dc': 15},
        'ability_scores': {'int': 16, 'wis': 10}, 'spell_slots': {'2nd': int(case == 'unpaid')},
        'concentration': '祝福术' if case == 'broken_hold' else marker}
    session.game_state = {**session.game_state, 'enemies': [enemy]}
    await db_session.commit()
    expected_hp = mover.hp_current
    retained = case in {'affected', 'partial_route', 'rollback', 'lost_response'}
    rolled = retained or case == 'saved'
    naturals = [3, 4] if case == 'rollback' else [20 if case == 'saved' else 3]
    combat_server_dice(d20=naturals)
    dice = dice_spy(monkeypatch)
    command = {**turn(combat), 'request_id': str(uuid4()), 'entity_id': mover.id,
        'to_x': 10 if case == 'partial_route' else destination, 'to_y': 5}
    url = f'/game/combat/{session.id}'
    if case in {'rollback', 'lost_response'}:
        from sqlalchemy.ext.asyncio import AsyncSession

        original_commit = AsyncSession.commit

        async def interrupt(db):
            if case == 'lost_response':
                await original_commit(db)
            raise RuntimeError('interrupted ready movement transaction')

        with monkeypatch.context() as fail:
            fail.setattr(AsyncSession, 'commit', interrupt)
            with pytest.raises(RuntimeError, match='interrupted ready movement transaction'):
                await client.post(url + '/move', headers=headers, json=command)
        for row in (session, combat, mover):
            await db_session.refresh(row)
        assert (combat.entity_positions[mover.id]['x'] == destination) is (case == 'lost_response')
        assert ('incapacitated' in mover.conditions) is (case == 'lost_response')
        assert bool(get_turn_state(combat, 'target').get('ready_action')) is (case == 'rollback')
        caster_concentration = session.game_state['enemies'][0]['concentration']
        assert caster_concentration == (marker if case == 'rollback' else spell_name)

    response = await client.post(url + '/move', headers=headers, json=command)
    assert response.status_code == 200, response.text
    result = response.json()
    assert not result.get('pending_counterspell') and not result.get('pending_movement')
    effect, = result['ready_action_results']
    for row in (session, combat, mover):
        await db_session.refresh(row)
    enemy, = session.game_state['enemies']
    state = get_turn_state(combat, 'target')
    released = retained or case in {'saved', 'immune'}
    assert effect['applied'] is released
    assert bool(state.get('reaction_used')) is released and not state.get('ready_action')
    assert enemy['spell_slots'] == {'2nd': int(case == 'unpaid')} and mover.spell_slots == {'3rd': 1}
    assert mover.hp_current == expected_hp
    assert combat.entity_positions[mover.id] == {'x': destination, 'y': 5}
    if case == 'partial_route':
        assert result['movement_stop'] == {'reason': 'incapacitated', 'to': {'x': 12, 'y': 5}}
        assert result['movement_used'] == 1
    assert sum(call.args == (1, 20) for call in dice.call_args_list) == int(rolled) + int(case == 'rollback')
    if retained:
        assert effect['concentration_started'] and not effect.get('concentration_ended')
        assert effect['save_result']['dc'] == 15 and not effect['save_result']['success']
        assert enemy['concentration'] == spell_name
        assert enemy['class_resources']['_concentration_instance']['expires_at_tick'] == 10
        assert set(mover.conditions) == {'poisoned', 'prone', 'incapacitated'}
    else:
        assert not effect.get('concentration_started')
        assert enemy['concentration'] == ('祝福术' if case == 'broken_hold' else None)
        assert mover.conditions == ['poisoned']
        if case == 'broken_hold':
            assert effect['reason'] == 'concentration_lost'
        if released:
            assert effect['concentration_ended'] and effect['concentration_spell_name'] == marker
        if case == 'immune':
            assert not effect.get('save_result')
        elif case == 'saved':
            assert effect['save_result']['success']
    prior = deepcopy((session.game_state, session.session_revision, combat.turn_states, combat.entity_positions))
    replay = await client.post(url + '/move', headers=headers, json=command)
    assert replay.status_code == 200 and replay.content == response.content
    await db_session.refresh(session)
    await db_session.refresh(combat)
    assert prior == (session.game_state, session.session_revision, combat.turn_states, combat.entity_positions)
    assert sum(call.args == (1, 20) for call in dice.call_args_list) == int(rolled) + int(case == 'rollback')
