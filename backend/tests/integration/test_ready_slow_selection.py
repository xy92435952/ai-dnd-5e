"""Ready Slow holds the aim and chooses the creatures on release."""
from copy import deepcopy

import pytest

from services.concentration_identity_service import concentration_expiration_tick
from services.long_casting_clock_service import world_tick
from tests.integration.test_authoritative_combat_spells import spell_battle  # noqa: F401
from tests.integration.test_ice_storm_152_acceptance import burning_battle, prepare_ice_scene, shield_battle  # noqa: F401
from tests.integration.test_slow_ai_spell_delay import post

pytestmark = pytest.mark.integration


@pytest.mark.parametrize('mode', ['selected', 'empty', 'delegated'])
async def test_ready_slow_selects_current_creatures_independently_of_the_mover(
        client, db_session, burning_battle, combat_turn_intent, combat_server_dice, mode):
    session, caster, combat, headers, _, mover = await prepare_ice_scene(db_session, burning_battle)
    caster.known_spells = caster.prepared_spells = ['Slow']
    caster.equipment = {'gear': ['Component Pouch']}
    caster.spell_slots = {'3rd': 2, '4th': 1}
    enemies = list(session.game_state['enemies'])
    enemies += [{**enemies[0], 'id': 'unchosen', 'name': 'Unchosen'},
        {**enemies[0], 'id': 'behind-wall', 'name': 'Behind wall'}]
    session.game_state = {**session.game_state, 'enemies': enemies}
    combat.entity_positions = {caster.id: {'x': 3, 'y': 5}, mover.id: {'x': 3, 'y': 8},
        'target': {'x': 15, 'y': 5}, 'unchosen': {'x': 9, 'y': 5},
        'behind-wall': {'x': 10, 'y': 7}, 'keepalive': {'x': 19, 'y': 10}}
    combat.grid_data = {'10_6': 'wall'}
    await db_session.commit()
    combat_server_dice(d20=[1])
    url = f'/game/combat/{session.id}'
    aim = '15_0_40:bottom' if mode == 'empty' else '10_5_0:bottom'
    declaration = {'entity_id': caster.id, 'action_type': 'spell', 'target_id': mover.id,
        'trigger': 'target_moves', 'trigger_match': 'any_movement', 'spell_name': 'Slow',
        'spell_level': 3, 'aoe_center': aim, 'area_include_origin': False,
        **await combat_turn_intent(session.id)}
    declared = await post(client, url, headers, 'ready-action', declaration)
    assert declared['ready_action']['aoe_center'] == aim
    assert await post(client, url, headers, 'ready-action', declaration) == declared
    await db_session.refresh(caster)
    assert caster.spell_slots == {'3rd': 1, '4th': 1}
    assert concentration_expiration_tick(caster) is None
    original_dc = caster.derived['spell_save_dc']
    caster.derived = {**caster.derived, 'spell_save_dc': 99}
    combat.entity_positions = {**combat.entity_positions, 'target': {'x': 11, 'y': 5}}
    await db_session.commit()
    await post(client, url, headers, 'end-turn', await combat_turn_intent(session.id))
    movement = {'entity_id': mover.id, 'to_x': 4, 'to_y': 8, **await combat_turn_intent(session.id)}
    if mode == 'delegated':
        await post(client, f'/game/sessions/{session.id}/characters/{caster.id}', headers,
            'controller', {'kind': 'ai', 'policy': 'automatic'})
        settled = await post(client, url, headers, 'move', movement)
        assert not settled.get('pending_movement')
        release, = settled['ready_action_results']
        assert release['applied']
        assert {row['target_id'] for row in release['target_results']} == {'target', 'unchosen'}
        assert all(row['save']['dc'] == original_dc for row in release['target_results'])
        assert await post(client, url, headers, 'move', movement) == settled
        await db_session.refresh(caster)
        assert caster.spell_slots == {'3rd': 1, '4th': 1}
        return
    waiting = await post(client, url, headers, 'move', movement)
    snapshot = await client.get(url, headers=headers)
    assert snapshot.status_code == 200, snapshot.text
    actor_state = snapshot.json()['turn_states'][caster.id]
    if mode == 'empty':
        assert not waiting.get('pending_movement') and not actor_state.get('pending_ready_trigger')
        assert actor_state.get('ready_action') and not actor_state.get('reaction_used')
        await db_session.refresh(caster)
        assert caster.spell_slots == {'3rd': 1, '4th': 1} and caster.concentration == declared['concentration_spell_name']
        return

    assert waiting.get('pending_movement'), waiting
    trigger = actor_state['pending_ready_trigger']
    selection = trigger['release_targets']
    assert trigger['target_id'] == mover.id
    assert {row['id'] for row in selection['candidates']} == {'target', 'unchosen'}
    assert selection['min_targets'] == 1 and selection['max_targets'] == 6
    assert 'required_target_id' not in selection
    answer = {'character_id': caster.id, 'combat_id': combat.id, 'reaction_type': 'ready_spell',
        'target_id': mover.id, 'pending_reaction_id': trigger['pending_reaction_id']}
    for invalid in (None, ['target', 'target'], ['behind-wall'], [mover.id], [str(i) for i in range(7)]):
        request = {**answer, **({'ready_spell_target_ids': invalid} if invalid is not None else {})}
        response = await client.post(url + '/reaction', headers=headers, json=request)
        assert response.status_code == 400, response.text
    assert await post(client, url, headers, 'move', movement) == waiting
    answer['ready_spell_target_ids'] = ['target']
    released = await post(client, url, headers, 'reaction', answer)
    assert not released.get('pending_movement')
    original_move = await post(client, url, headers, 'move', movement)
    result, = original_move['ready_action_results']
    affected, = result['target_results']
    assert result['applied'] and affected['target_id'] == 'target'
    assert affected['save']['dc'] == original_dc and not affected['save']['success']
    await db_session.refresh(caster)
    await db_session.refresh(session)
    await db_session.refresh(combat)
    actors = {actor['id']: actor for actor in session.game_state['enemies']}
    assert 'slowed' in actors['target']['conditions']
    assert 'slowed' not in actors['unchosen'].get('conditions', [])
    assert caster.spell_slots == {'3rd': 1, '4th': 1} and caster.concentration == '缓慢术'
    assert concentration_expiration_tick(caster) == world_tick(session) + 10
    assert combat.turn_states[caster.id]['reaction_used'] and not combat.turn_states[caster.id].get('ready_action')
    assert await post(client, url, headers, 'reaction', answer) == released


async def test_enemy_held_slow_uses_the_original_cube_and_dc(
        client, db_session, burning_battle, combat_turn_intent, combat_server_dice):
    from services.combat_area_cast_service import capture_area_cast
    from services.combat_ready_action_service import build_ready_spell_payload
    from services.combat_ready_spell_concentration_service import build_ready_spell_concentration_name
    from services.spell_service import spell_service

    session, hero, combat, headers, _, mover = await prepare_ice_scene(db_session, burning_battle)
    enemies = deepcopy(session.game_state['enemies'])
    enemy = enemies[0]
    known = {'hp_max': 100, 'ac': 10, 'spell_save_dc': 16, 'spell_ability': 'int'}
    enemy.update(level=5, spell_slots={'3rd': 1}, derived=known,
        concentration=build_ready_spell_concentration_name('Slow'))
    held = build_ready_spell_payload(actor_id='target', actor_name=enemy['name'],
        target_id=mover.id, target_name=mover.name, spell_name='Slow', spell_level=3,
        trigger_match='any_movement', slot_already_consumed=True, slot_key='3rd', slots_remaining=1)
    held.update(area_spell_policy=1, aoe_center='10_5_0:bottom', area_include_origin=False,
        area_cast_snapshot=capture_area_cast(enemy, spell_service.get('缓慢术'), 3, known))
    enemy['derived'] = {**known, 'spell_save_dc': 99}
    session.game_state = {**session.game_state, 'enemies': enemies}
    combat.entity_positions = {'target': {'x': 2, 'y': 5}, hero.id: {'x': 11, 'y': 5},
        mover.id: {'x': 15, 'y': 5}, 'keepalive': {'x': 19, 'y': 10}}
    combat.turn_states = {'target': {'action_used': True, 'ready_action': held}}
    combat.current_turn_index = 1
    await db_session.commit()
    combat_server_dice(d20=[1])
    url = f'/game/combat/{session.id}'
    movement = {'entity_id': mover.id, 'to_x': 16, 'to_y': 5, **await combat_turn_intent(session.id)}
    done = await post(client, url, headers, 'move', movement)
    result, = done['ready_action_results']
    gate, = result['target_results']
    assert result['applied'] and gate['target_id'] == hero.id
    assert gate['save']['dc'] == 16 and not gate['save']['success']
    assert await post(client, url, headers, 'move', movement) == done
    await db_session.refresh(hero)
    await db_session.refresh(session)
    await db_session.refresh(combat)
    assert 'slowed' in hero.conditions and session.game_state['enemies'][0]['spell_slots'] == {'3rd': 1}
    assert combat.turn_states['target']['reaction_used']


async def test_counterspell_interrupts_ready_slow_before_any_target_save(
        client, db_session, burning_battle, combat_turn_intent, combat_server_dice, monkeypatch):
    from services.combat_turn_state_service import get_turn_state
    from tests.integration.test_confusion_counterspell_377 import counter_enemy, d20_draws, dice_spy

    session, caster, combat, headers, _, mover = await prepare_ice_scene(db_session, burning_battle)
    caster.known_spells = caster.prepared_spells = ['Slow']
    caster.equipment = {'gear': ['Component Pouch']}
    caster.spell_slots = {'3rd': 2}
    enemies = deepcopy(session.game_state['enemies'])
    counter_enemy(enemies[0])
    session.game_state = {**session.game_state, 'enemies': enemies}
    await db_session.commit()
    combat_server_dice(d20=[1])
    rolls = dice_spy(monkeypatch)
    url = f'/game/combat/{session.id}'
    body = {'entity_id': caster.id, 'action_type': 'spell', 'target_id': mover.id,
        'trigger': 'target_moves', 'trigger_match': 'any_movement', 'spell_name': 'Slow',
        'spell_level': 3, 'aoe_center': '10_5_0:bottom', 'area_include_origin': True,
        **await combat_turn_intent(session.id)}
    cancelled = await post(client, url, headers, 'ready-action', body)
    assert not cancelled.get('ready_action') and not cancelled.get('pending_save')
    assert await post(client, url, headers, 'ready-action', body) == cancelled
    await db_session.refresh(caster)
    await db_session.refresh(combat)
    await db_session.refresh(session)
    state = get_turn_state(combat, caster.id)
    assert state['action_used'] and not state.get('ready_action')
    assert caster.spell_slots == {'3rd': 1} and caster.concentration is None
    assert session.game_state['enemies'][0]['spell_slots'] == {'4th': 1}
    assert not d20_draws(rolls)
