"""Observe active images on authoritative world ticks and bound combat geometry."""
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest

from models import CombatState
from schemas.exploration_observer import ExplorationObserver
from schemas.gameplay import CreatureStatistics, WorldEntity, WorldEvent, WorldPatch
from schemas.physical_damage import TouchPosition
from services import exploration_npc_ruling_service as ruling
from services.combat_death_save_service import turn_token
from services.gameplay_domain import read_gameplay_state, write_gameplay_state
from services.long_casting_clock_service import enter_combat_clock, world_tick
from tests.integration.test_burning_hands_147_acceptance import dice_spy
from tests.integration.test_exploration_illusion_interaction import cast_image, observe, two_observers  # noqa: F401
from tests.integration.test_exploration_narrative_cantrips import cantrip_scene, endpoint, make_request  # noqa: F401

pytestmark = pytest.mark.integration


async def test_late_npc_reads_no_model_until_real_interval_and_examines_once(
        client, db_session, two_observers, monkeypatch, combat_server_dice):
    session, caster, visitor, owner, guest = two_observers
    state = read_gameplay_state(session)
    scene = state.world.physical_scene
    scene.positions['late'] = TouchPosition(x=8, y=5)
    state.world.entities['late'] = WorldEntity(id='late', kind='npc', name='后到守卫', location_id=scene.location_id,
        statistics=CreatureStatistics(hp_current=9), state={'present_in_scene':False, 'hostile':False},
        exploration_observer=ExplorationObserver(sight_ft=25, investigation_modifier=2))
    write_gameplay_state(session, state)
    await db_session.commit()
    model = AsyncMock(return_value='{"choices":{"1":"examine_image"}}')
    monkeypatch.setattr(ruling, 'request_reactions', model)
    combat_server_dice(d20=[13])
    dice = dice_spy(monkeypatch)
    await cast_image(client, db_session, two_observers)
    state = read_gameplay_state(session)
    effect, = state.adjudication.narrative_cantrips.values()
    assert not effect.observer_rulings and not model.await_count

    location = state.world.physical_scene.location_id
    state.world.events['guard-arrival'] = WorldEvent(id='guard-arrival', due_minute=0, description='守卫到达。',
        effects=WorldPatch(entities=[WorldEntity(id='late', kind='npc', name='后到守卫', location_id=location,
            state={'present_in_scene':True})]))
    write_gameplay_state(session, state)
    await db_session.commit()
    await observe(client, session, caster, owner)
    assert not model.await_count

    route = f'/game/sessions/{session.id}/approach'
    view = (await client.get(f'{route}/{visitor.id}', headers=guest)).json()
    command = {'request_id':str(uuid4()), 'character_id':str(visitor.id),
        'target':{'kind':'world','id':'desk'}, 'expected_world_tick':view['world_tick'],
        'expected_session_revision':view['session_revision']}
    move = await client.post(route, headers=guest, json=command)
    assert move.status_code == 200, move.text
    assert (await client.post(route, headers=guest, json=command)).json() == move.json()
    await db_session.refresh(session)
    assert world_tick(session) == 2
    effect, = read_gameplay_state(session).adjudication.narrative_cantrips.values()
    examined = effect.observer_rulings['late']
    assert examined.action_tick == 2
    assert examined.check.model_dump() == {'dc':15,'d20':13,'total':15,'discerned':True}
    assert sum(call.args == (1,20) for call in dice.call_args_list) == 1
    assert model.await_count == 1
    shared = await client.get(f'/game/sessions/{session.id}', headers=guest)
    assert shared.status_code == 200 and '后到守卫仔细辨察' in shared.text
    assert 'observer_rulings' not in shared.text and 'discerned' not in shared.text
    await db_session.refresh(session)
    next_command = make_request(session, caster, 'mage-hand', '')
    settled = await client.post(endpoint(session), headers=owner, json=next_command)
    assert settled.status_code == 200, settled.text
    assert model.await_count == 1  # The late NPC has already reacted to the image.


@pytest.mark.parametrize('trusted, movement', [(True, 'walk'), (False, 'walk'), (True, 'reaction')])
async def test_bound_combat_movement_and_real_exit_keep_personal_illusion_state(
        client, db_session, two_observers, trusted, movement):
    session, caster, visitor, owner, guest = two_observers
    state = read_gameplay_state(session)
    scene = state.world.physical_scene
    for identity in ['desk','badge']:
        scene.positions.pop(identity, None)
    if movement == 'reaction':
        scene.positions[str(visitor.id)] = TouchPosition(x=6, y=5)
    scene.positions['sentry'] = TouchPosition(x=14, y=9)
    state.world.entities['sentry'] = WorldEntity(id='sentry',kind='npc',name='远处守卫',location_id=scene.location_id)
    write_gameplay_state(session, state)
    await db_session.commit()
    await cast_image(client, db_session, two_observers)

    state = read_gameplay_state(session)
    scene = state.world.physical_scene
    enemy = {'id':'enemy-sentry', 'source_monster_id':'sentry', 'name':'远处守卫', 'hp_current':13,'hp_max':13,
        'ac':12, 'conditions':[], 'is_enemy':True}
    session.game_state = {**session.game_state, 'enemies':[enemy]}
    positions = {key: value.model_dump() for key,value in scene.positions.items() if key != 'sentry'}
    positions[enemy['id']] = scene.positions['sentry'].model_dump()
    grid = dict(scene.grid_data)
    if not trusted:
        grid.pop('3_4')
    combat = CombatState(session_id=session.id, grid_data=grid, entity_positions=positions,
        turn_order=[{'character_id':str(visitor.id),'name':visitor.name,'is_player':True,'is_enemy':False,'initiative':14},
            {'character_id':str(caster.id),'name':caster.name,'is_player':True,'is_enemy':False,'initiative':12},
            {'character_id':enemy['id'],'name':enemy['name'],'is_player':False,'is_enemy':True,'initiative':10}],
        current_turn_index=0, round_number=1)
    db_session.add(combat)
    await db_session.flush()
    session.combat_active = True
    enter_combat_clock(session, combat)
    await db_session.commit()

    snapshot = await observe(client, session, visitor, guest)
    assert bool(snapshot.get('observed_images')) is trusted
    if movement == 'walk':
        command = {'request_id':str(uuid4()),'combat_id':str(combat.id),'entity_id':str(visitor.id),
            'expected_turn_token':turn_token(combat),'to_x':7,'to_y':5}
        route = f'/game/combat/{session.id}/move'
        response = await client.post(route, headers=guest, json=command)
        assert response.status_code == 200, response.text
        replay = await client.post(route, headers=guest, json=command)
        assert replay.json() == response.json()
        assert 'discerned_by' not in response.text
    else:
        from services.combat_reaction_movement_service import execute_reaction_movement

        # The reaction runs during the other combatant's turn.
        combat.current_turn_index = 1
        move = await execute_reaction_movement(db_session, session=session, combat=combat, actor=visitor,
            path=[{'x':7,'y':5}], protected_target_id=enemy['id'])
        assert move['distance_ft'] == 5 and combat.turn_states[str(visitor.id)]['reaction_used']
        assert 'discerned_by' not in move
        await db_session.commit()
    await db_session.refresh(session)
    effect, = read_gameplay_state(session).adjudication.narrative_cantrips.values()
    assert (str(visitor.id) in effect.discerned_by) is trusted
    assert world_tick(session) == 1
    after_move = await observe(client, session, visitor, guest)
    if trusted:
        assert after_move['observed_images'][0]['faint']
        other = await observe(client, session, caster, owner)
        assert not other['observed_images'][0]['faint']

    response = await client.post(f'/game/combat/{session.id}/end', headers=owner,
        json={'request_id':str(uuid4()),'combat_id':str(combat.id)})
    assert response.status_code == 200, response.text
    await db_session.refresh(session)
    assert not session.combat_active and world_tick(session) == 2
    final = await observe(client, session, visitor, guest)
    assert bool(final.get('observed_images')) is trusted
    if trusted:
        assert final['observed_images'][0]['faint']
        assert final['observed_images'][0]['id'] == snapshot['observed_images'][0]['id']
        assert final['world_tick'] == 2

async def test_late_npc_has_one_examination_action_for_two_images_in_one_interval(
        client, db_session, two_observers, monkeypatch, combat_server_dice):
    session, caster, visitor, owner, guest = two_observers
    visitor.char_class, visitor.cantrips, visitor.equipment = 'Wizard', ['Minor Illusion'], {'gear': ['Component Pouch']}
    state = read_gameplay_state(session)
    scene = state.world.physical_scene
    scene.positions['late'] = TouchPosition(x=8, y=5)
    state.world.entities['late'] = WorldEntity(id='late', kind='npc', name='守卫', location_id=scene.location_id,
        statistics=CreatureStatistics(hp_current=9), state={'present_in_scene':False, 'hostile':False},
        exploration_observer=ExplorationObserver(sight_ft=25, investigation_modifier=2))
    write_gameplay_state(session, state)
    await db_session.commit()
    model = AsyncMock(return_value='{"choices":{"1":"examine_image"}}')
    monkeypatch.setattr(ruling, 'request_reactions', model)
    combat_server_dice(d20=[13])
    dice = dice_spy(monkeypatch)
    await cast_image(client, db_session, two_observers)
    second = {**make_request(session, visitor, 'minor-illusion', ''), 'illusion_mode':'image'}
    response = await client.post(endpoint(session), headers=guest, json=second)
    assert response.status_code == 200, response.text
    await db_session.refresh(session)
    state = read_gameplay_state(session)
    state.world.entities['late'].state['present_in_scene'] = True
    write_gameplay_state(session, state)
    await db_session.commit()
    route = f'/game/sessions/{session.id}/approach'
    view = (await client.get(f'{route}/{visitor.id}', headers=guest)).json()
    command = {'request_id':str(uuid4()), 'character_id':str(visitor.id),
        'target':{'kind':'world','id':'desk'}, 'expected_world_tick':view['world_tick'],
        'expected_session_revision':view['session_revision']}
    move = await client.post(route, headers=guest, json=command)
    assert move.status_code == 200, move.text
    await db_session.refresh(session)
    results = read_gameplay_state(session).adjudication.narrative_cantrips
    first = results[f'{caster.id}:minor-illusion'].observer_rulings['late']
    next_image = results[f'{visitor.id}:minor-illusion'].observer_rulings['late']
    assert first.option_id == 'examine_image' and first.action_tick == 3 and first.check.discerned
    assert next_image.option_id == 'watch_image' and next_image.selection == 'forced_by_scene'
    assert next_image.check is None and next_image.action_tick is None
    assert model.await_count == 1 and sum(call.args == (1,20) for call in dice.call_args_list) == 1
