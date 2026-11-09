"""C2-08 Ray of Frost: admitted attacks must reduce speed only on a hit."""
from copy import deepcopy
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from fastapi import HTTPException

from models import Character
from services.combat_death_save_service import turn_token
from services.combat_turn_limits_service import calculate_entity_turn_limits
from tests.integration.test_authoritative_combat_spells import spell_battle  # noqa: F401
from tests.integration.test_spell_hit_shield import shield_battle, choice  # noqa: F401

pytestmark = pytest.mark.integration


@pytest.mark.parametrize('hit,immune', [(True, False), (False, False), (True, True)])
async def test_ray_frost_hit_speed_and_original_receipt(
        client, db_session, spell_battle, combat_server_dice, hit, immune):
    session, caster, combat, headers, original = spell_battle
    caster.cantrips = ['霜能射线']
    caster.known_spells = ['霜能射线']
    enemy = {**session.game_state['enemies'][0], 'speed': 30,
             'immunities': ['cold'] if immune else []}
    session.game_state = {**session.game_state, 'enemies': [enemy]}
    await db_session.commit()
    combat_server_dice(d20=[15 if hit else 1], damage=[3])
    body = {**original, 'spell_name': '霜能射线', 'spell_level': 0}
    url = f'/game/combat/{session.id}'
    route = 'spell-roll'
    result = await client.post(url+'/'+route, headers=headers, json=body)
    assert result.status_code == 200, result.text
    if route == 'spell-roll':
        route, body = 'spell-confirm', {'pending_spell_id': result.json()['pending_spell_id']}
        result = await client.post(url+'/'+route, headers=headers, json=body)
        assert result.status_code == 200, result.text
    for row in (session, caster, combat):
        await db_session.refresh(row)
    before = deepcopy((session.game_state, caster.spell_slots, combat.turn_states,
                       session.combat_revision))
    replay = await client.post(url+'/'+route, headers=headers, json=body)
    assert replay.status_code == 200 and replay.json() == result.json(), replay.text
    for row in (session, caster, combat):
        await db_session.refresh(row)
    assert before == (session.game_state, caster.spell_slots, combat.turn_states,
                      session.combat_revision)
    _, movement = await calculate_entity_turn_limits(db_session, session, 'target')
    assert movement == (4 if hit else 6), 'Hit must reduce speed by 10 feet, including cold immunity'
    if hit:
        from services.combat_reaction_movement_service import plan_reaction_movement
        enemy = session.game_state['enemies'][0]
        planned = await plan_reaction_movement(db_session, session=session, combat=combat,
            actor=enemy, path=[{'x': 7, 'y': 5}, {'x': 8, 'y': 5}])
        assert planned['budget_ft'] == planned['cost_ft'] == 10
        with pytest.raises(HTTPException):
            await plan_reaction_movement(db_session, session=session, combat=combat,
                actor=enemy, path=[{'x': 7, 'y': 5}, {'x': 8, 'y': 5}, {'x': 9, 'y': 5}])
    if immune or not hit:
        assert session.game_state['enemies'][0]['hp_current'] == 100


async def test_ray_frost_direct_route_requires_attack_roll_without_cost(
        client, db_session, spell_battle):
    session, caster, combat, headers, original = spell_battle
    caster.cantrips = caster.known_spells = ['霜能射线']
    await db_session.commit()
    before = deepcopy((session.game_state, caster.spell_slots, combat.turn_states,
                       session.combat_revision))
    response = await client.post(f'/game/combat/{session.id}/spell', headers=headers,
        json={**original, 'spell_name': '霜能射线', 'spell_level': 0})
    assert response.status_code == 400 and 'spell-roll' in response.text
    for row in (session, caster, combat):
        await db_session.refresh(row)
    assert before == (session.game_state, caster.spell_slots, combat.turn_states,
                      session.combat_revision)


async def test_ray_frost_waits_for_original_caster_start_not_target_end(
        client, db_session, spell_battle, combat_server_dice, monkeypatch):
    from services import ai_combat_agent
    session, caster, combat, headers, original = spell_battle
    caster.cantrips = caster.known_spells = ['霜能射线']
    witness = Character(id=str(uuid4()), session_id=session.id, user_id=caster.user_id,
        name='Clock witness', race='Human', char_class='Fighter', level=1,
        is_player=True, ability_scores=caster.ability_scores, derived=caster.derived,
        hp_current=30, conditions=[], condition_durations={}, class_resources={})
    db_session.add(witness)
    combat.turn_order = [*combat.turn_order, {'character_id': witness.id, 'is_player': True}]
    combat.entity_positions = {**combat.entity_positions, witness.id: {'x': 1, 'y': 1}}
    await db_session.commit()
    decision = AsyncMock(return_value={'action_type': 'dodge', 'action_name': 'Dodge',
        'reason': 'isolated caster clock test'})
    monkeypatch.setattr(ai_combat_agent, 'get_ai_decision', decision)
    combat_server_dice(d20=[15], damage=[3])
    url = f'/game/combat/{session.id}'
    rolled = await client.post(url+'/spell-roll', headers=headers,
        json={**original, 'spell_name': '霜能射线', 'spell_level': 0})
    assert rolled.status_code == 200, rolled.text
    confirmed = await client.post(url+'/spell-confirm', headers=headers,
        json={'pending_spell_id': rolled.json()['pending_spell_id']})
    assert confirmed.status_code == 200, confirmed.text

    async def reload():
        await db_session.refresh(session)
        await db_session.refresh(combat)

    async def end():
        await reload()
        response = await client.post(url+'/end-turn', headers=headers, json={
            'combat_id': combat.id, 'expected_turn_token': turn_token(combat),
            'request_id': str(uuid4())})
        assert response.status_code == 200, response.text
        await reload()

    await end()
    assert combat.turn_states['target']['movement_max'] == 4
    advanced = await client.post(url+'/ai-turn', headers=headers,
        json={'expected_turn_token': turn_token(combat)})
    assert advanced.status_code == 200, advanced.text
    await reload()
    assert combat.turn_order[combat.current_turn_index]['character_id'] == witness.id
    assert (await calculate_entity_turn_limits(db_session, session, 'target'))[1] == 4
    before_get = deepcopy((session.game_state, combat.turn_states))
    assert (await client.get(url, headers=headers)).status_code == 200
    await reload()
    assert before_get == (session.game_state, combat.turn_states)
    await end()
    assert combat.turn_order[combat.current_turn_index]['character_id'] == caster.id
    assert (await calculate_entity_turn_limits(db_session, session, 'target'))[1] == 6
    assert decision.await_count == 1


@pytest.mark.parametrize('defense', ['shield', 'decline'])
async def test_ready_frost_restores_original_move_budget_only_after_final_hit(
        client, db_session, shield_battle, combat_server_dice, defense):
    from tests.ready_trigger_helpers import post_with_ready_release
    from services.combat_turn_state_service import add_dash_movement
    from services.ray_of_frost_service import sources
    session, caster, combat, headers, _, ward = shield_battle
    caster.cantrips = ['霜能射线']
    combat.entity_positions = {**combat.entity_positions, ward.id: {'x': 8, 'y': 5}}
    await db_session.commit()
    url = f'/game/combat/{session.id}'
    ready = await client.post(url+'/ready-action', headers=headers, json={
        'entity_id': caster.id, 'action_type': 'spell', 'target_id': ward.id,
        'trigger': 'target_moves', 'spell_name': '霜能射线', 'spell_level': 0,
        'expected_turn_token': turn_token(combat)})
    assert ready.status_code == 200, ready.text
    ended = await client.post(url+'/end-turn', headers=headers, json={
        'combat_id': combat.id, 'expected_turn_token': turn_token(combat), 'request_id': str(uuid4())})
    assert ended.status_code == 200, ended.text
    await db_session.refresh(combat)
    # A genuine stored current-turn Dash allowance; the release must reduce both
    # speed allowances and preserve the one step already paid by its parent move.
    state = dict(combat.turn_states[ward.id])
    add_dash_movement(state)
    combat.turn_states = {**combat.turn_states, ward.id: state}
    await db_session.commit()
    combat_server_dice(d20=[10], damage=[3])
    move = {'entity_id': ward.id, 'to_x': 7, 'to_y': 5, 'combat_id': combat.id,
            'expected_turn_token': turn_token(combat), 'request_id': str(uuid4())}
    waiting = await post_with_ready_release(client, url, '/move', headers=headers, json=move)
    assert waiting.status_code == 200 and waiting.json()['pending_movement'], waiting.text
    await db_session.refresh(ward)
    await db_session.refresh(combat)
    assert not sources(ward) and combat.turn_states[ward.id]['movement_max'] == 12
    snapshot = (await client.get(url, headers=headers)).json()
    prompt = snapshot['turn_states'][ward.id]['pending_attack_reaction']
    request = choice(ward, combat, prompt, defense)
    result = await client.post(url+'/reaction', headers=headers, json=request)
    assert result.status_code == 200 and not result.json()['pending_movement'], result.text
    for row in (session, ward, caster, combat):
        await db_session.refresh(row)
    assert bool(sources(ward)) == (defense == 'decline')
    assert combat.turn_states[ward.id]['movement_used'] == 1
    assert combat.turn_states[ward.id]['movement_max'] == (8 if defense == 'decline' else 12)
    before = deepcopy((session.game_state, ward.class_resources, ward.hp_current,
                       combat.turn_states, session.combat_revision))
    assert (await client.post(url+'/reaction', headers=headers, json=request)).json() == result.json()
    replay_move = await client.post(url+'/move', headers=headers, json=move)
    assert replay_move.status_code == 200 and replay_move.json() == result.json()['movement_result']
    public = await client.get(url, headers=headers)
    assert public.status_code == 200
    for row in sources(ward):
        assert row['condition_instance_id'] not in public.text
    for key in ('ray_frost_clock', 'condition_sources'):
        assert key not in result.text and key not in public.text
    for row in (session, ward, combat):
        await db_session.refresh(row)
    assert before == (session.game_state, ward.class_resources, ward.hp_current,
                      combat.turn_states, session.combat_revision)


@pytest.mark.parametrize('immune', [False, True])
async def test_enemy_ai_frost_actual_spell_and_original_source_expiry(
        client, db_session, spell_battle, combat_server_dice, monkeypatch, immune):
    from services import ai_combat_agent
    from services.ray_of_frost_service import sources
    session, hero, combat, headers, _ = spell_battle
    hero.hp_current = 100
    hero.derived = {**hero.derived, 'hp_max': 100, 'immunities': ['cold'] if immune else []}
    hero.known_spells = hero.cantrips = []
    enemy = {**session.game_state['enemies'][0], 'level': 5,
        'known_spells': ['霜能射线'], 'spell_slots': {}, 'conditions': [],
        'derived': {'hp_max': 100, 'ac': 10, 'spell_attack_bonus': 6, 'spell_save_dc': 14}}
    session.game_state = {**session.game_state, 'enemies': [enemy]}
    combat.current_turn_index = 1
    combat.entity_positions = {hero.id: {'x': 5, 'y': 5}, 'target': {'x': 8, 'y': 5}}
    await db_session.commit()
    decision = AsyncMock(return_value={'action_type': 'spell', 'action_name': '霜能射线',
        'target_id': hero.id, 'reason': 'fixed AI caster clock', '_planned': True})
    monkeypatch.setattr(ai_combat_agent, 'get_ai_decision', decision)
    monkeypatch.setattr(ai_combat_agent, 'calc_difficulty', lambda _: 'normal')
    combat_server_dice(d20=[15], damage=[3])
    url = f'/game/combat/{session.id}'
    response = await client.post(url+'/ai-turn', headers=headers,
        json={'expected_turn_token': turn_token(combat)})
    assert response.status_code == 200, response.text
    for row in (hero, session, combat):
        await db_session.refresh(row)
    assert len(sources(hero)) == 1 and sources(hero)[0]['caster_id'] == 'target'
    assert combat.turn_states[hero.id]['movement_max'] == 4
    assert hero.hp_current == (100 if immune else 94)
    source_id = sources(hero)[0]['condition_instance_id']
    assert source_id not in response.text and 'ray_frost_clock' not in response.text
    ended = await client.post(url+'/end-turn', headers=headers, json={
        'combat_id': combat.id, 'expected_turn_token': turn_token(combat), 'request_id': str(uuid4())})
    assert ended.status_code == 200, ended.text
    await db_session.refresh(hero)
    assert not sources(hero)
    assert (await calculate_entity_turn_limits(db_session, session, hero.id))[1] == 6
    assert decision.await_count == 1


async def test_independent_equal_frost_sources_restore_latest_without_stacking(db_session, spell_battle):
    """The private source API, not two alleged HTTP casts, drives this overlap fixture."""
    from services.ray_of_frost_service import apply_ray_of_frost_hit, sources, expire_ray_of_frost_source
    from services.combat_concentration_effect_service import _source_map
    from services.spell_service import SPELL_REGISTRY
    session, caster, combat, _, _ = spell_battle
    enemies = session.game_state['enemies']
    spell = SPELL_REGISTRY['霜能射线']
    for source in (caster.id, 'other-original-caster'):
        await apply_ray_of_frost_hit(db_session, session=session, combat=combat,
            target_id='target', enemies=enemies, caster_id=source,
            spell_name='霜能射线', spell=spell)
    session.game_state = {**session.game_state, 'enemies': enemies}
    from sqlalchemy.orm.attributes import flag_modified
    flag_modified(session, 'game_state')
    await db_session.commit()
    await db_session.refresh(session)
    rows = sources(session.game_state['enemies'][0])
    assert len(rows) == 2 and len({r['condition_instance_id'] for r in rows}) == 2
    from services.dispel_magic_service import spell_sources, apply_dispel_magic
    target = session.game_state['enemies'][0]
    assert spell_sources(target) == []
    before_dispel = deepcopy(target)
    dispelled = await apply_dispel_magic(db_session, caster=caster, target=target,
        spell_level=3, spell_mod=3,
        roller=lambda _: (_ for _ in ()).throw(AssertionError('instantaneous consequence rolled')))
    assert dispelled.dice_detail['dispel_results'] == [] and target == before_dispel
    assert [r['condition_projection'] for r in rows] == [False, True]
    assert (await calculate_entity_turn_limits(db_session, session, 'target'))[1] == 4
    preserved = rows[0]['condition_instance_id']
    combat.round_number = 2
    combat.turn_order = [{'character_id': 'other-original-caster', 'is_enemy': True}, *combat.turn_order]
    await expire_ray_of_frost_source(db_session, session, combat, source_id='other-original-caster')
    rows = sources(session.game_state['enemies'][0])
    assert [r['condition_instance_id'] for r in rows] == [preserved]
    assert rows[0]['condition_projection']
    assert (await calculate_entity_turn_limits(db_session, session, 'target'))[1] == 4
    combat.current_turn_index = 1
    await expire_ray_of_frost_source(db_session, session, combat, source_id=caster.id)
    assert not _source_map(session.game_state['enemies'][0]).get('ray_of_frost')
    assert (await calculate_entity_turn_limits(db_session, session, 'target'))[1] == 6


@pytest.mark.parametrize('after_commit', [False, True])
async def test_frost_source_hp_budget_commit_and_original_confirm_recovery(
        client, db_session, spell_battle, combat_server_dice, monkeypatch, after_commit):
    from sqlalchemy.ext.asyncio import AsyncSession
    from services.ray_of_frost_service import sources
    session, caster, combat, headers, original = spell_battle
    caster.cantrips = caster.known_spells = ['霜能射线']
    await db_session.commit()
    url = f'/game/combat/{session.id}'
    combat_server_dice(d20=[15], damage=[3])
    prepared = await client.post(url+'/spell-roll', headers=headers,
        json={**original, 'spell_name': '霜能射线', 'spell_level': 0})
    assert prepared.status_code == 200, prepared.text
    body = {'pending_spell_id': prepared.json()['pending_spell_id']}
    original_commit = AsyncSession.commit
    async def fail_once(db):
        if after_commit:
            await original_commit(db)
        raise RuntimeError('frost actual commit fault')
    monkeypatch.setattr(AsyncSession, 'commit', fail_once)
    with pytest.raises(RuntimeError, match='frost actual commit fault'):
        await client.post(url+'/spell-confirm', headers=headers, json=body)
    monkeypatch.setattr(AsyncSession, 'commit', original_commit)
    await db_session.refresh(session)
    await db_session.refresh(combat)
    target = session.game_state['enemies'][0]
    assert len(sources(target)) == int(after_commit)
    assert target['hp_current'] == (97 if after_commit else 100)
    original_source_id = sources(target)[0]['condition_instance_id'] if after_commit else None
    result = await client.post(url+'/spell-confirm', headers=headers, json=body)
    assert result.status_code == 200, result.text
    await db_session.refresh(session)
    await db_session.refresh(combat)
    target = session.game_state['enemies'][0]
    assert len(sources(target)) == 1 and target['hp_current'] == 97
    assert combat.turn_states['target']['movement_max'] == 4
    if original_source_id:
        assert sources(target)[0]['condition_instance_id'] == original_source_id
    before = deepcopy((session.game_state, combat.turn_states, session.combat_revision))
    assert (await client.post(url+'/spell-confirm', headers=headers, json=body)).json() == result.json()
    assert (await client.get(url, headers=headers)).status_code == 200
    await db_session.refresh(session)
    await db_session.refresh(combat)
    assert before == (session.game_state, combat.turn_states, session.combat_revision)
