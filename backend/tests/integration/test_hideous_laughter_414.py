"""2014 Hideous Laughter: native cast, exact payment and source duration."""
from copy import deepcopy
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest

from tests.integration.test_authoritative_combat_spells import spell_battle  # noqa: F401
from tests.integration.test_burning_hands_147_acceptance import dice_spy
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
    moved = {**request,'to_x':6,'to_y':6,'request_id':str(uuid4())}
    result = await post(client, session, headers, 'move', moved)
    assert not result['stood_up'] and result['stand_up_cost']==0
    assert result['movement_used']==3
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
