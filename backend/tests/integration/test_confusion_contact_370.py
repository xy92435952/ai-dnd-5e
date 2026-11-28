"""Native turn-start Confusion pauses at the actual entered hazard square."""
import asyncio
from copy import deepcopy

import pytest

from services.combat_death_save_service import turn_token
from tests.integration.test_banishment_return_order import confusion, logs
from tests.integration.test_fighter_advanced_endpoints import fighter_battle  # noqa: F401
from tests.integration.test_indomitable_hazards import hazard_battle, choice  # noqa: F401
from tests.integration.test_turn_start_indomitable_hazards import turn_hazard_battle, turn_request  # noqa: F401
from tests.integration.test_weapon_shield_counterspell_186 import recorded_dice  # noqa: F401

pytestmark = pytest.mark.integration


@pytest.mark.parametrize('lethal', [False, True])
async def test_confusion_crossing_pauses_on_original_square(client, db_session, turn_hazard_battle,
        recorded_dice, lethal):
    session, hero, ward, combat, headers, url = turn_hazard_battle
    ward.conditions, ward.condition_durations = ['confused'], confusion()
    ward.hp_current = 3 if lethal else 60
    hazard = deepcopy(combat.grid_data['1_2'])
    combat.grid_data = {'3_2': hazard,
        '7_2': {'terrain': 'hazard', 'label': 'End fire', 'damage_type': 'fire', 'damage_dice': '1d6'}}
    combat.entity_positions = {hero.id: {'x': 1, 'y': 5}, ward.id: {'x': 1, 'y': 2},
        combat.turn_order[-1]['character_id']: {'x': 10, 'y': 10}}
    await db_session.commit()
    queue, rolls = recorded_dice
    queue(d20=[1], damage=[5, 4])
    command = turn_request(combat)
    response = await client.post(url + '/end-turn', headers=headers, json=command)
    assert response.status_code == 200, response.text
    waiting = response.json()
    assert waiting['pending_save'], waiting
    await db_session.refresh(combat)
    await db_session.refresh(ward)
    assert combat.entity_positions[ward.id] == {'x': 3, 'y': 2}
    assert ward.hp_current == (3 if lethal else 60)
    assert waiting['confusion_turn']['movement']['steps'] == 2
    assert rolls == [(6, 5), (20, 1)]
    token = turn_token(combat)
    again = await client.post(url + '/end-turn', headers=headers, json=command)
    assert again.json() == waiting
    restored = (await client.get(url, headers=headers)).json()
    prompt = restored['turn_states'][ward.id]['pending_indomitable']
    assert 'continuation' not in prompt
    assert prompt['pending_reaction_id'] == waiting['reaction_prompt']['pending_reaction_id']
    answer = choice(ward, combat, prompt, 'decline')
    replies = await asyncio.gather(*(client.post(url + '/reaction', headers=headers, json=answer) for _ in range(2)))
    assert all(reply.status_code == 200 for reply in replies), [reply.text for reply in replies]
    assert replies[0].json() == replies[1].json()
    final = replies[0].json()
    assert not final['pending_save'] and not final.get('reaction_prompt')
    await db_session.refresh(combat)
    await db_session.refresh(ward)
    assert turn_token(combat) == token
    assert combat.entity_positions.get(ward.id) == {'x': 3 if lethal else 7, 'y': 2}
    assert ward.hp_current == (0 if lethal else 51)
    assert rolls == ([(6, 5), (20, 1)] if lethal else [(6, 5), (20, 1), (6, 4)])
    replay = await client.post(url + '/end-turn', headers=headers, json=command)
    assert replay.status_code == 200 and not replay.json()['pending_save']
    assert replay.json()['confusion_turn'] == final['confusion_turn']
    history = [row.dice_result for row in await logs(db_session, session) if row.dice_result]
    assert [row['hazard']['cell'] for row in history if 'hazard' in row] == (
        ['3_2'] if lethal else ['3_2', '7_2'])


async def test_npc_confusion_counts_intermediate_and_last_contacts_once(
        client, db_session, fighter_battle, combat_turn_intent, recorded_dice):
    session, hero, combat, headers = fighter_battle
    npc = {**session.game_state['enemies'][0], 'conditions': ['confused'], 'speed': 15,
        'condition_durations': confusion()}
    session.game_state = {**session.game_state, 'enemies': [npc]}
    combat.entity_positions = {hero.id: {'x': 1, 'y': 5}, npc['id']: {'x': 1, 'y': 2}}
    combat.grid_data = {f'{x}_2': {'terrain': 'hazard', 'damage_type': 'fire',
        'damage_dice': '1d6', 'label': name} for x, name in ((2, 'Middle fire'), (4, 'End fire'))}
    await db_session.commit()
    queue, rolls = recorded_dice
    queue(damage=[4, 3])
    url = f'/game/combat/{session.id}/end-turn'
    command = await combat_turn_intent(session.id)
    opened = await client.post(url, headers=headers, json=command)
    assert opened.status_code == 200, opened.text
    await db_session.refresh(session)
    await db_session.refresh(combat)
    assert session.game_state['enemies'][0]['hp_current'] == 993
    assert combat.entity_positions[npc['id']] == {'x': 4, 'y': 2}
    assert opened.json()['turn_start_hazard']['cell'] == '4_2'
    assert (await client.post(url, headers=headers, json=command)).json() == opened.json()
    assert rolls == [(6, 4), (6, 3)]
