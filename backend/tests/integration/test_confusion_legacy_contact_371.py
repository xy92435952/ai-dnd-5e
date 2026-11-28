"""The saved current AI turn resumes Confusion travel before advancing initiative."""
import asyncio
from copy import deepcopy

import pytest

from services.character_control_service import set_character_control
from services.combat_banishment_service import begin_banishment
from services.combat_death_save_service import turn_token
from tests.integration.test_banishment_return_order import confusion, logs
from tests.integration.test_fighter_advanced_endpoints import fighter_battle  # noqa: F401
from tests.integration.test_indomitable_hazards import choice, hazard_battle  # noqa: F401
from tests.integration.test_turn_start_indomitable_hazards import turn_hazard_battle  # noqa: F401
from tests.integration.test_weapon_shield_counterspell_186 import recorded_dice  # noqa: F401

pytestmark = pytest.mark.integration


async def post(client, headers, url, endpoint, body):
    reply = await client.post(url + endpoint, headers=headers, json=body)
    assert reply.status_code == 200, reply.text
    return reply.json()


@pytest.mark.parametrize('lethal,next_wait', [(False, False), (True, False), (False, True)])
async def test_legacy_companion_uses_automatic_indomitable_on_crossed_hazard(
        client, db_session, turn_hazard_battle, recorded_dice, lethal, next_wait):
    session, hero, ally, combat, headers, url = turn_hazard_battle
    set_character_control(session, ally, user_id=None)
    ally.conditions, ally.condition_durations = ['confused'], confusion(end_save_d20=16)
    ally.hp_current = 3 if lethal else 60
    combat.turn_order = [combat.turn_order[1], combat.turn_order[0], combat.turn_order[2]]
    combat.entity_positions = {hero.id: {'x': 1, 'y': 5}, ally.id: {'x': 1, 'y': 2},
        combat.turn_order[2]['character_id']: {'x': 10, 'y': 10}}
    hazard = deepcopy(combat.grid_data['1_2'])
    combat.grid_data = {'3_2': hazard,
        '5_2': {**hazard, 'label': 'Second jet'},
        '7_2': {'terrain': 'hazard', 'label': 'Final fire', 'damage_type': 'fire', 'damage_dice': '1d6'}}
    if next_wait:
        combat.grid_data = {**combat.grid_data, '1_5': {**hazard, 'label': 'Next turn jet'}}
    await db_session.commit()
    queue, rolls = recorded_dice
    queue(d20=[1, 1, 1, 18, 1], damage=[5, 6, 4, 2])
    command = {'combat_id': combat.id, 'expected_turn_token': turn_token(combat)}

    opened = await post(client, headers, url, '/ai-turn', command)
    assert opened['pending_save'] is next_wait
    await db_session.refresh(combat)
    await db_session.refresh(ally)
    assert combat.current_turn_index == 1
    assert combat.entity_positions[ally.id] == {'x': 3 if lethal else 7, 'y': 2}
    assert ally.hp_current == (0 if lethal else 48)
    expected = [(6, 5), (20, 1), (20, 1)]
    if not lethal:
        expected.extend([(6, 6), (20, 1), (20, 18), (6, 4)])
    expected_cells = ['3_2'] if lethal else ['3_2', '5_2', '7_2']
    if next_wait:
        expected.extend([(6, 2), (20, 1)])
        expected_cells.append('1_5')
    assert rolls == expected
    assert ally.class_resources['indomitable_remaining'] == (1 if lethal else 0)
    assert await post(client, headers, url, '/ai-turn', command) == opened
    if next_wait:
        prompt = opened['reaction_prompt']
        assert prompt['reactor_character_id'] == hero.id
        token = turn_token(combat)
        reply = await post(client, headers, url, '/reaction', choice(hero, combat, prompt, 'decline'))
        assert not reply['pending_save']
        await db_session.refresh(combat)
        assert turn_token(combat) == token
        final = await post(client, headers, url, '/ai-turn', command)
        assert final['next_turn_index'] == 1 and not final.get('reaction_prompt')
        assert final['confusion_turn'] == opened['confusion_turn']
        assert final['confusion_end_save'] == opened['confusion_end_save']
    assert rolls == expected
    history = [row.dice_result for row in await logs(db_session, session) if row.dice_result]
    assert [row['hazard']['cell'] for row in history if 'hazard' in row] == expected_cells


async def test_legacy_confusion_pauses_for_hazard_after_its_caster_loses_banishment(
        client, db_session, turn_hazard_battle, recorded_dice):
    session, hero, ally, combat, headers, url = turn_hazard_battle
    set_character_control(session, ally, user_id=None)
    ally.conditions, ally.condition_durations = ['confused'], confusion(end_save_d20=16)
    ally.concentration = 'Banishment'
    ally.class_resources = {**ally.class_resources, 'indomitable_remaining': 0}
    hero.class_resources = {**hero.class_resources, 'native_plane': 'astral'}
    combat.turn_order = [combat.turn_order[1], combat.turn_order[2], combat.turn_order[0]]
    combat.entity_positions = {hero.id: {'x': 1, 'y': 5}, ally.id: {'x': 1, 'y': 2},
        combat.turn_order[1]['character_id']: {'x': 10, 'y': 10}}
    fire = {'terrain': 'hazard', 'damage_type': 'fire', 'damage_dice': '1d6'}
    combat.grid_data = {'3_2': {**fire, 'label': 'First flame'}, '7_2': {**fire, 'label': 'Last flame'},
        '1_5': deepcopy(combat.grid_data['1_2'])}
    await begin_banishment(db_session, session=session, combat=combat, caster_id=ally.id,
        target_ids=[hero.id], spell_level=4, cast_id='confusion-legacy-return')
    await db_session.commit()
    queue, rolls = recorded_dice
    queue(d20=[1, 1, 18], damage=[5, 6, 4])
    original = turn_token(combat)
    command = {'combat_id': combat.id, 'expected_turn_token': original}

    opened = await post(client, headers, url, '/ai-turn', command)
    assert opened['pending_save'] and opened['turn_start_hazard']['trigger'] == 'banishment_returns', opened
    prompt = opened['reaction_prompt']
    assert prompt['reactor_character_id'] == hero.id
    await db_session.refresh(combat)
    await db_session.refresh(ally)
    await db_session.refresh(hero)
    assert opened['next_turn_index'] == 0 and turn_token(combat) == original
    assert combat.entity_positions[ally.id] == {'x': 3, 'y': 2}
    assert ally.concentration is None and ally.hp_current == 55 and hero.hp_current == 60
    assert rolls == [(6, 5), (20, 1), (6, 6), (20, 1)]
    assert await post(client, headers, url, '/ai-turn', command) == opened
    snapshot = (await client.get(url, headers=headers)).json()
    saved = snapshot['turn_states'][hero.id]['pending_indomitable']
    assert 'continuation' not in saved and saved['pending_reaction_id'] == prompt['pending_reaction_id']

    selected = choice(hero, combat, prompt)
    a, b = await asyncio.gather(*(post(client, headers, url, '/reaction', selected) for _ in range(2)))
    assert a == b and not a['pending_save'] and not a.get('reaction_prompt')
    await db_session.refresh(combat)
    await db_session.refresh(ally)
    await db_session.refresh(hero)
    assert combat.current_turn_index == 1 and turn_token(combat) != original
    assert combat.entity_positions[ally.id] == {'x': 7, 'y': 2}
    assert ally.hp_current == 51 and hero.hp_current == 57
    assert hero.class_resources['indomitable_remaining'] == 1
    replay = await post(client, headers, url, '/ai-turn', command)
    assert replay['next_turn_index'] == 1 and not replay.get('reaction_prompt')
    assert replay['confusion_turn']['movement'] == a['confusion_turn']['movement']
    assert replay['confusion_end_save'] == a['confusion_end_save']
    assert replay['confusion_end_save']['save']['d20'] == 16
    assert replay['turn_start_hazard']['return_hazards'][0]['final_damage'] == 3
    assert await post(client, headers, url, '/ai-turn', command) == replay
    assert await post(client, headers, url, '/reaction', selected) == a
    assert rolls == [(6, 5), (20, 1), (6, 6), (20, 1), (20, 18), (6, 4)]
    history = [row.dice_result for row in await logs(db_session, session) if row.dice_result]
    assert [row['hazard']['cell'] for row in history if 'hazard' in row] == ['3_2', '1_5', '7_2']
    assert sum(row.get('type') == 'confusion_end_save' for row in history) == 1


async def test_legacy_npc_confusion_crosses_hazards_and_replays_current_turn(
        client, db_session, fighter_battle, recorded_dice):
    session, hero, combat, headers = fighter_battle
    npc = {**session.game_state['enemies'][0], 'conditions': ['confused'], 'speed': 15,
        'condition_durations': confusion(end_save_d20=16)}
    session.game_state = {**session.game_state, 'enemies': [npc]}
    combat.turn_order = list(reversed(combat.turn_order))
    combat.entity_positions = {hero.id: {'x': 1, 'y': 5}, npc['id']: {'x': 1, 'y': 2}}
    combat.grid_data = {f'{x}_2': {'terrain': 'hazard', 'damage_type': 'fire',
        'damage_dice': '1d6', 'label': 'Midway fire'} for x in (2, 3)}
    await db_session.commit()
    queue, rolls = recorded_dice
    queue(damage=[4, 3])
    url = f'/game/combat/{session.id}/ai-turn'
    command = {'combat_id': combat.id, 'expected_turn_token': turn_token(combat)}
    opened = await client.post(url, headers=headers, json=command)
    assert opened.status_code == 200, opened.text
    await db_session.refresh(session)
    await db_session.refresh(combat)
    assert session.game_state['enemies'][0]['hp_current'] == 993
    assert combat.entity_positions[npc['id']] == {'x': 4, 'y': 2}
    assert combat.current_turn_index == 1
    assert opened.json()['confusion_end_save']['save']['d20'] == 16
    replay = await client.post(url, headers=headers, json=command)
    assert replay.status_code == 200 and replay.json() == opened.json(), replay.text
    assert rolls == [(6, 4), (6, 3)]
