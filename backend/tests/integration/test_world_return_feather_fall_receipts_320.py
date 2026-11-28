"""Native world return receipts preserve separate casters and the original NPC."""

from uuid import uuid4

import pytest

from schemas.gameplay import WorldEntity
from services.banishment_continuation_service import records
from services.combat_death_save_service import turn_token
from services.gameplay_domain import read_gameplay_state, write_gameplay_state
from services.long_casting_clock_service import world_tick
from services.world_banishment_return_service import journal, return_id
from services.world_state_service import current_location_id
from tests.integration.test_banishment_return_feather_fall_176 import (
    return_battle, spell_and_end_instructions, upload_env,  # noqa: F401
)

pytestmark = pytest.mark.integration


async def post(client, url, headers, body, *, status=200):
    response = await client.post(url, headers=headers, json=body)
    assert response.status_code == status, response.text
    return response.json()


async def opening_return(client, db, battle, target_id, actor_id):
    base = f'/game/sessions/{battle.session.id}'
    world = base + '/banishment-returns'
    await post(client, battle.url + '/end', battle.host,
        {'combat_id': battle.combat.id, 'request_id': str(uuid4())})
    await db.refresh(battle.session)
    key, = records(battle.session)['casts']
    identity = return_id(key, target_id)
    await post(client, world, battle.host, {'character_id': battle.caster.id, 'return_id': identity,
        'request_id': str(uuid4()), 'operation': 'end_concentration'})
    await db.refresh(battle.session)
    parent = {'character_id': actor_id, 'return_id': identity, 'request_id': str(uuid4())}
    return base, world, parent


async def visible_prompt(client, base, headers):
    response = await client.get(base, headers=headers)
    assert response.status_code == 200, response.text
    assert '_world_return_feather_fall' not in response.text
    return response.json()['game_state'].get('pending_exploration_reaction')


@pytest.mark.parametrize('return_battle', ['cast'], indirect=True)
async def test_world_fall_decline_then_second_caster_updates_original_receipts(client, db_session, return_battle):
    b = return_battle
    await spell_and_end_instructions(client, db_session, b)
    base, world, parent = await opening_return(client, db_session, b, b.victim.id, b.victim.id)
    await db_session.refresh(b.caster)
    b.caster.known_spells = b.caster.prepared_spells = ['Feather Fall']
    b.caster.spell_slots = {'1st': 1, '4th': 1}
    await db_session.commit()
    before_rolls = list(b.rolls)
    tick = world_tick(b.session)
    started = await post(client, world, b.host, parent)
    assert started['status'] == 'awaiting_choice'
    first = await visible_prompt(client, base, b.host)
    assert first['reactor_character_id'] == b.caster.id and first['max_targets'] == 1
    assert await visible_prompt(client, base, b.guest) is None
    route = base + '/exploration-reaction'
    decline = {'character_id': b.caster.id, 'reaction_type': 'decline', 'prompt_id': first['id']}
    waiting = await post(client, route, b.host, decline)
    assert waiting['pending_damage'] and not waiting['exploration_reaction_prompt']
    second = await visible_prompt(client, base, b.guest)
    assert second['reactor_character_id'] == b.rescuer.id and second['id'] != first['id']
    assert second['falling_targets'] == [{'id': b.victim.id, 'name': b.victim.name}]
    assert await visible_prompt(client, base, b.host) is None
    assert await post(client, route, b.host, decline) == waiting
    await post(client, route, b.guest, decline, status=403)
    take = {'character_id': b.rescuer.id, 'reaction_type': 'feather_fall', 'prompt_id': second['id'],
        'spell_slot_level': 1, 'target_ids': [b.victim.id]}
    await post(client, route, b.host, take, status=403)
    done = await post(client, route, b.guest, take)
    await post(client, route, b.guest, {**take, 'target_ids': [b.caster.id]}, status=409)
    final_decline = await post(client, route, b.host, decline)
    assert not final_decline['pending_damage'] and final_decline['exploration_reaction_prompt'] is None
    assert await post(client, route, b.guest, take) == done
    returned = await post(client, world, b.host, parent)
    assert returned['status'] == 'completed' and returned['damage'] == 0
    for actor in (b.session, b.caster, b.rescuer, b.victim):
        await db_session.refresh(actor)
    assert b.caster.spell_slots == {'1st': 1, '4th': 1} and b.rescuer.spell_slots == {'1st': 1}
    assert b.victim.hp_current == 30 and b.rolls == before_rolls and world_tick(b.session) == tick
    assert read_gameplay_state(b.session).world.physical_scene.positions[b.victim.id].z == 20


@pytest.mark.parametrize('return_battle', ['cast'], indirect=True)
@pytest.mark.parametrize('choice', ['cast', 'decline'])
async def test_known_npc_world_fall_uses_real_identity_and_original_injury(client, db_session, return_battle, choice):
    b = return_battle
    enemy_id = b.enemies['Distant guard']
    enemy, = b.session.game_state['enemies']
    world_id = enemy['source_monster_id']
    state = read_gameplay_state(b.session)
    state.world.entities[world_id] = WorldEntity(id=world_id, kind='npc', name=enemy['name'],
        location_id=current_location_id(b.session))
    write_gameplay_state(b.session, state)
    b.combat.entity_positions = {**b.combat.entity_positions, enemy_id: dict(b.origin),
        b.victim.id: {'x': 8, 'y': 5, 'z': 20}}
    await db_session.commit()
    prepared = await post(client, b.url + '/spell-roll', b.host, {
        'request_id': str(uuid4()), 'combat_id': b.combat.id, 'caster_id': b.caster.id,
        'entity_id': b.caster.id, 'expected_turn_token': turn_token(b.combat),
        'spell_name': '驱逐术', 'spell_level': 4, 'target_id': enemy_id})
    await post(client, b.url + '/spell-confirm', b.host, {'pending_spell_id': prepared['pending_spell_id']})
    base, world, parent = await opening_return(client, db_session, b, enemy_id, b.caster.id)
    tick, before_rolls = world_tick(b.session), list(b.rolls)
    b.dice[6].extend([3, 4])
    started = await post(client, world, b.host, parent)
    assert started['status'] == 'awaiting_choice'
    assert await visible_prompt(client, base, b.host) is None
    prompt = await visible_prompt(client, base, b.guest)
    assert prompt['reactor_character_id'] == b.rescuer.id and prompt['target_character_id'] == enemy_id
    assert prompt['falling_targets'] == [{'id': enemy_id, 'name': enemy['name']}]
    cast = choice == 'cast'
    body = {'character_id': b.rescuer.id, 'prompt_id': prompt['id'],
        'reaction_type': 'feather_fall' if cast else 'decline'}
    route = base + '/exploration-reaction'
    await post(client, route, b.host, body, status=403)
    done = await post(client, route, b.guest, body)
    await post(client, route, b.host, body, status=403)
    assert await post(client, route, b.guest, body) == done
    final = await post(client, world, b.host, parent)
    assert final['status'] == 'completed' and final['damage'] == (0 if cast else 7)
    for actor in (b.session, b.rescuer):
        await db_session.refresh(actor)
    idling = read_gameplay_state(b.session).world.physical_scene
    assert idling.positions[world_id].z == (20 if cast else 0) and world_tick(b.session) == tick
    actual, = [row for row in b.session.game_state['enemies'] if row['id'] == enemy_id]
    assert actual['hp_current'] == (100 if cast else 93)
    assert ('prone' in actual.get('conditions', [])) is not cast
    assert b.rescuer.spell_slots == {'1st': 1 if cast else 2}
    assert b.rolls == before_rolls + ([] if cast else [(6, 3), (6, 4)])
    assert journal(b.session)['events'][parent['return_id']]['result']['target_id'] == enemy_id


@pytest.mark.parametrize('return_battle', ['cast'], indirect=True)
async def test_world_fall_paid_counter_failure_rolls_back_and_reoffers_original_drop(
        client, db_session, return_battle, monkeypatch):
    from models import GameLog
    from sqlalchemy import select
    from services import world_banishment_return_reaction as reactions
    from services.exploration_counter_context import budget
    from services.exploration_reaction_service import pending_exploration_reaction

    b = return_battle
    await spell_and_end_instructions(client, db_session, b)
    enemy, = b.session.game_state['enemies']
    enemy = {**enemy, 'char_class': 'Wizard', 'known_spells': ['Counterspell'],
        'prepared_spells': ['Counterspell'], 'spell_slots': {'3rd': 1},
        'derived': {**enemy['derived'], 'spell_ability': 'int', 'ability_modifiers': {'int': 3}}}
    b.session.game_state = {**b.session.game_state, 'enemies': [enemy]}
    state = read_gameplay_state(b.session)
    world_id = enemy['source_monster_id']
    state.world.entities[world_id] = WorldEntity(id=world_id, kind='npc', name=enemy['name'],
        location_id=current_location_id(b.session))
    write_gameplay_state(b.session, state)
    b.combat.entity_positions = {**b.combat.entity_positions, enemy['id']: {'x': 8, 'y': 5, 'z': 20}}
    await db_session.commit()
    base, world, parent = await opening_return(client, db_session, b, b.victim.id, b.victim.id)
    await db_session.refresh(b.caster)
    b.caster.known_spells = b.caster.prepared_spells = ['Feather Fall']
    await db_session.commit()
    initial_tick, original_rolls = world_tick(b.session), list(b.rolls)
    opened = await post(client, world, b.host, parent)
    assert opened['status'] == 'awaiting_choice'
    first = await visible_prompt(client, base, b.host)
    assert first['reactor_character_id'] == b.caster.id
    assert [row['spell_slot_level'] for row in first['options']] == [4]
    answer = {'character_id': b.caster.id, 'reaction_type': 'feather_fall', 'prompt_id': first['id'],
        'spell_slot_level': 4}
    route = base + '/exploration-reaction'
    commit = reactions.commit_revisioned

    async def abort(*_args, **_kwargs):
        raise RuntimeError('world fall child before commit')

    b.dice[20].extend([11, 11])
    monkeypatch.setattr(reactions, 'commit_revisioned', abort)
    with pytest.raises(RuntimeError, match='world fall child before commit'):
        await client.post(route, headers=b.host, json=answer)
    monkeypatch.setattr(reactions, 'commit_revisioned', commit)
    for entity in (b.session, b.caster, b.victim, b.rescuer):
        await db_session.refresh(entity)
    assert b.caster.spell_slots == {'4th': 1} and b.rescuer.spell_slots == {'1st': 2}
    assert b.session.game_state['enemies'][0]['spell_slots'] == {'3rd': 1}
    assert not budget(b.session).used and pending_exploration_reaction(b.session)['id'] == first['id']
    assert b.victim.hp_current == 30 and world_tick(b.session) == initial_tick

    guarded = await post(client, route, b.host, answer)
    assert guarded['reaction_effect']['slot_level_number'] == 4 and guarded['reaction_effect']['counterspelled']
    assert guarded['pending_damage'] and not guarded['exploration_reaction_prompt']
    second = await visible_prompt(client, base, b.guest)
    assert second['reactor_character_id'] == b.rescuer.id and second['target_character_id'] == b.victim.id
    await post(client, route, b.guest, answer, status=403)
    final_answer = {'character_id': b.rescuer.id, 'reaction_type': 'feather_fall', 'prompt_id': second['id']}
    done = await post(client, route, b.guest, final_answer)
    assert not done['pending_damage'] and done['reaction_effect']['outcome'] == 'resolved'
    replay = await post(client, route, b.host, answer)
    assert not replay['pending_damage'] and replay['reaction_effect'] == guarded['reaction_effect']
    assert await post(client, route, b.guest, final_answer) == done
    returned = await post(client, world, b.host, parent)
    assert returned['status'] == 'completed' and returned['damage'] == 0
    for entity in (b.session, b.caster, b.victim, b.rescuer):
        await db_session.refresh(entity)
    assert world_tick(b.session) == initial_tick and b.victim.hp_current == 30
    assert b.caster.spell_slots == {'4th': 0} and b.rescuer.spell_slots == {'1st': 1}
    assert b.session.game_state['enemies'][0]['spell_slots'] == {'3rd': 0}
    assert b.rolls == original_rolls + [(20, 11), (20, 11)]  # one aborted transaction, one committed
    logs = await db_session.scalars(select(GameLog).where(GameLog.session_id == b.session.id))
    counter, = [row.dice_result for row in logs if (row.dice_result or {}).get('type') == 'instant_counterspell']
    check, = [event for event in counter['events'] if event['kind'] == 'resolved']
    assert (check['dc'], check['d20'], check['success']) == (14, 11, True)
