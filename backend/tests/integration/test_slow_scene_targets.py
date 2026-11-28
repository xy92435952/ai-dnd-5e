"""Delayed Fire Bolt and Blight finish against trusted scene targets."""
from copy import deepcopy
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest

from services.combat_turn_state_service import get_turn_state
from services.dnd_rules import calc_derived
from services.gameplay_domain import read_gameplay_state, write_gameplay_state
from tests.integration.test_authoritative_combat_spells import spell_battle  # noqa: F401
from tests.integration.test_blight_151_acceptance import bind_garden
from tests.integration.test_fire_bolt_145 import spy_dice
from tests.integration.test_fire_bolt_objects_145 import OBJECT, object_battle
from tests.integration.test_slow_ai_spell_delay import post, turn
from tests.integration.test_slow_turn_budget_380 import slowed_fighter  # noqa: F401

pytestmark = pytest.mark.integration
SHRUB = 'c151-shrub'
ORCHID = 'c151-magic-plant'


@pytest.mark.parametrize(('origin', 'scene_target', 'd20', 'expected_damage'), [
    ('ai-handoff', OBJECT, [15], 6),
    ('ai-handoff', OBJECT, [1], 0),
    ('ai-private', OBJECT, [15], 6),
    ('ai-handoff', SHRUB, [], 0),
    ('ai-handoff', ORCHID, [20, 20], 16),
    ('player', SHRUB, [], 0),
    ('player-handoff', OBJECT, [15], 6),
])
async def test_delayed_scene_target_rechecks_and_uses_the_paid_receipt(
        client, db_session, slowed_fighter, combat_server_dice, monkeypatch, origin, scene_target, d20, expected_damage):
    session, caster, combat, headers, url, _ = slowed_fighter
    fire_bolt = scene_target == OBJECT
    name, level = ('Fire Bolt', 0) if fire_bolt else ('Blight', 4)
    if fire_bolt:
        await object_battle(db_session, (session, caster, combat, headers, {}))
    else:
        await bind_garden(db_session, session, combat)
    caster.char_class, caster.subclass, caster.level = 'Wizard', None, 7
    caster.derived = calc_derived('Wizard', caster.level, caster.ability_scores)
    caster.known_spells = caster.prepared_spells = [name] if level else []
    caster.cantrips = [] if level else [name]
    caster.spell_slots = {'4th': 2} if level else {}
    combat.entity_positions = {caster.id: {'x': 5, 'y': 5}, 'target': {'x': 5, 'y': 2}}
    if origin == 'ai-private':
        world = read_gameplay_state(session)
        world.world.entities[OBJECT].visibility = world.world.entities[OBJECT].visibility.model_copy(
            update={'scope': 'characters', 'character_ids': [caster.id]})
        write_gameplay_state(session, world)
    await db_session.commit()
    decisions = AsyncMock(return_value={'action_type': 'spell', 'action_name': name, 'target_id': 'target',
        'spell_level': level, '_planned': True})
    monkeypatch.setattr('services.ai_combat_agent.get_ai_decision', decisions)
    monkeypatch.setattr('api.combat.ai_turn_spell.narrate_action', AsyncMock(return_value=None))
    monkeypatch.setattr('api.combat.spell_rolls.narrate_action', AsyncMock(return_value=None))
    combat_server_dice(d20=[11, 20], damage=[3])
    control_url = f'/game/sessions/{session.id}/characters/{caster.id}'
    if origin.startswith('ai-'):
        await post(client, control_url, headers, 'controller', {'kind': 'ai', 'policy': 'automatic'})
        declaration, request = 'ai-turn', turn(combat)
    else:
        proposed = await post(client, url, headers, 'spell-roll', {**turn(combat), 'caster_id': caster.id,
            'request_id': str(uuid4()), 'spell_name': name, 'spell_level': level,
            'target_ids': [scene_target if origin == 'player-handoff' else 'target']})
        declaration, request = 'spell-confirm', {'pending_spell_id': proposed['pending_spell_id']}
    result = await post(client, url, headers, declaration, request)
    assert (result.get('dice_detail') or result['spell_result']['dice'])['slow_spell_delayed']
    if origin.startswith('ai-'):
        await post(client, control_url, headers, 'controller', {'kind': 'human'})
    else:
        await db_session.refresh(combat)
        await post(client, url, headers, 'end-turn', {**turn(combat), 'request_id': str(uuid4())})
    if origin == 'player-handoff':
        await post(client, control_url, headers, 'controller', {'kind': 'ai', 'policy': 'automatic'})
    decisions.return_value = {'action_type': 'end_turn', '_planned': True}
    await db_session.refresh(combat)
    await post(client, url, headers, 'ai-turn', turn(combat))
    await db_session.refresh(combat)
    await db_session.refresh(session)
    await db_session.refresh(caster)
    combat.grid_data = {**combat.grid_data, '5_4': 'wall'}
    before = deepcopy(session.game_state['enemies'])
    if origin.startswith('ai-') and fire_bolt:
        caster.level = 17
        caster.derived = {**caster.derived, 'spell_attack_bonus': -20}
    await db_session.commit()
    held, = get_turn_state(combat, caster.id)['_slow_delayed_spell']
    complete = {'pending_spell_id': held['completion_id']}
    slots = {'4th': 1} if level else {}
    combat_server_dice(d20=d20, damage=[3])
    rolls = spy_dice(monkeypatch)
    if origin != 'player-handoff':
        frozen = deepcopy(combat.turn_states)
        blocked = await client.post(url+'/spell-confirm', headers=headers, json=complete)
        invalid = await client.post(url+'/spell-confirm', headers=headers, json={
            **complete, 'completion_target_ids': ['missing-world-object']})
        assert blocked.status_code == invalid.status_code == 400
        await db_session.refresh(combat)
        await db_session.refresh(caster)
        assert combat.turn_states == frozen and caster.spell_slots == slots
        assert rolls.call_count == 0
        complete['completion_target_ids'] = [scene_target]
        completion_route = 'spell-confirm'
    else:
        complete, completion_route = turn(combat), 'ai-turn'
    done = await post(client, url, headers, completion_route, complete)
    if origin == 'ai-private':
        assert scene_target not in str(done) and '木箱' not in str(done)
        assert done['target_state'] is None and done['damage'] == 0
        owned = await client.get(url, headers=headers)
        assert next(row for row in owned.json()['objects'] if row['id'] == OBJECT)['hp_current'] == 24
    else:
        assert done['target_state']['target_kind'] == ('object' if fire_bolt else 'plant'), done
        assert done['target_id'] == scene_target and done['damage'] == expected_damage
    await db_session.refresh(session)
    await db_session.refresh(combat)
    await db_session.refresh(caster)
    world = read_gameplay_state(session).world.entities[scene_target]
    assert caster.spell_slots == slots and session.game_state['enemies'] == before
    assert not get_turn_state(combat, caster.id).get('_slow_delayed_spell')
    if fire_bolt:
        assert world.object_combat.hp_current == 30 - expected_damage
        assert world.object_combat.burning is bool(expected_damage)
    elif scene_target == SHRUB:
        assert world.plant.withered
    else:
        assert world.plant.hp_current == 84
    expected_rolls = [(1, 20)] * len(d20) + ([(1, 10)] * 2 if fire_bolt and expected_damage else [])
    assert [call.args for call in rolls.call_args_list] == expected_rolls
    assert await post(client, url, headers, completion_route, complete) == done
    assert await post(client, url, headers, declaration, request) == result
    assert [call.args for call in rolls.call_args_list] == expected_rolls
    for private in ('fire_bolt_object_plan', 'blight_plant_snapshot', '_slow_scene_application_id'):
        assert private not in str(done)
