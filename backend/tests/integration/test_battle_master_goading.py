from copy import deepcopy
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest

from models import Character
from services.combat_source_maneuver_service import GOADING
from tests.integration.test_battle_master_trip import trip_battle, battle  # noqa: F401
from tests.integration.test_authoritative_boss_actions import boss_battle, boss_url  # noqa: F401

pytestmark = pytest.mark.integration


@pytest.mark.parametrize('attack_other,maneuver,hidden', [(False, 'goading', False), (True, 'goading', False), (False, 'menacing', False), (True, 'menacing', False), (True, 'menacing', True)])
async def test_source_maneuver_ai_attack_and_turn_expiry(client, db_session,
        trip_battle, monkeypatch, combat_turn_intent, attack_other, maneuver, hidden):
    session, combat, hero, headers, body, calls = trip_battle
    hero.class_resources = {**hero.class_resources, 'maneuvers_known': [maneuver, 'precision', 'rally']}
    hero.hp_current = 50
    hero.derived = {**hero.derived, 'ac': 10, 'hp_max': 50}
    ally = Character(id=str(uuid4()), session_id=session.id, is_player=False, name='Ally', race='Human',
        char_class='Fighter', level=1, hp_current=50, ability_scores=hero.ability_scores,
        derived={'ac': 10, 'hp_max': 50, 'speed': 30}, class_resources={})
    db_session.add(ally)
    state = deepcopy(session.game_state)
    state['companion_ids'] = [ally.id]
    state['enemies'][0]['actions'] = [{'name': 'Club', 'type': 'melee_attack', 'attack_bonus': 5, 'damage_dice': '1d6'}]
    session.game_state = state
    combat.turn_order = [*combat.turn_order, {'character_id': ally.id, 'is_companion': True}]
    combat.entity_positions = {**combat.entity_positions, ally.id: {'x': 6, 'y': 6}}
    await db_session.commit()
    d20s = iter([15, 1, 15, 3])
    def rng(low, high):
        calls.append(high)
        return next(d20s) if high == 20 else 3
    monkeypatch.setattr('services.dnd_dice.random.randint', rng)
    from services import ai_combat_agent
    monkeypatch.setattr(ai_combat_agent, 'get_ai_decision', AsyncMock(return_value={'action_type': 'attack',
        'action_name': 'Club', 'target_id': ally.id if attack_other else hero.id, '_planned': True}))
    monkeypatch.setattr(ai_combat_agent, 'calc_difficulty', lambda _: 'normal')
    monkeypatch.setattr('api.combat.ai_turn_attack.narrate_batch', AsyncMock(return_value=['attack']))
    condition = 'goaded' if maneuver == 'goading' else 'frightened'
    effect = f'{maneuver}_attack'
    penalized = attack_other if maneuver == 'goading' else not hidden
    url = f'/game/combat/{session.id}'
    hit = await client.post(url + '/attack-roll', headers=headers, json=body)
    assert hit.status_code == 200, hit.text
    chosen = await client.post(url + '/reaction', headers=headers, json={'character_id': hero.id,
        'combat_id': combat.id, 'target_id': 'target', 'reaction_type': f'{maneuver}_attack',
        'pending_reaction_id': hit.json()['reaction_prompt']['pending_reaction_id']})
    assert chosen.status_code == 200, chosen.text
    damage = await client.post(url + '/damage-roll', headers=headers, json={'pending_attack_id': hit.json()['pending_attack_id']})
    assert damage.status_code == 200 and damage.json()['maneuver_effect']['condition'] == condition, damage.text
    await db_session.refresh(session)
    assert session.game_state['enemies'][0]['condition_durations'][effect]['sources'][hero.id]['turn_ends'] == 2
    if hidden:
        await db_session.refresh(hero)
        hero.conditions = ['invisible']
        await db_session.commit()
    first_end = await combat_turn_intent(session.id)
    ended = await client.post(url + '/end-turn', headers=headers, json=first_end)
    assert ended.status_code == 200, ended.text
    assert (await client.post(url + '/end-turn', headers=headers, json=first_end)).json() == ended.json()
    await db_session.refresh(session)
    assert session.game_state['enemies'][0]['condition_durations'][effect]['sources'][hero.id]['turn_ends'] == 1
    enemy_turn = await client.post(url + '/ai-turn', headers=headers, json={'expected_turn_token': '1:1:target'})
    assert enemy_turn.status_code == 200, enemy_turn.text
    assert enemy_turn.json()['target_id'] == (ally.id if attack_other else hero.id)
    assert enemy_turn.json()['attack_result'].get('d20_selection') == ('disadvantage' if penalized else None)
    assert enemy_turn.json()['attack_result']['d20'] == (3 if penalized else 15)
    await db_session.refresh(session)
    assert condition in session.game_state['enemies'][0]['conditions']  # Target end is not the expiry boundary.
    monkeypatch.setattr(ai_combat_agent, 'get_ai_decision', AsyncMock(return_value={
        'action_type': 'dodge', '_planned': True}))
    companion_turn = await client.post(url + '/ai-turn', headers=headers,
        json={'expected_turn_token': f'1:2:{ally.id}'})
    assert companion_turn.status_code == 200, companion_turn.text
    assert (await client.post(url + '/end-turn', headers=headers, json=await combat_turn_intent(session.id))).status_code == 200
    await db_session.refresh(session)
    assert condition not in session.game_state['enemies'][0]['conditions']
    assert effect not in session.game_state['enemies'][0]['condition_durations']


@pytest.mark.parametrize('boss_battle', ['legendary'], indirect=True)
@pytest.mark.parametrize('same_source', [False, True])
async def test_legendary_attack_obeys_goading(client, db_session, boss_battle, combat_server_dice, same_source):
    from services.combat_source_maneuver_service import apply_goading
    session, hero, combat, headers, _, intent = boss_battle
    await db_session.refresh(session)
    await db_session.refresh(combat)
    state = deepcopy(session.game_state)
    apply_goading(state['enemies'][0], source_id=hero.id if same_source else 'another-fighter', combat=combat)
    session.game_state = state
    await db_session.commit()
    combat_server_dice(d20=[16, 2], damage=[4])
    result = await client.post(boss_url(boss_battle), headers=headers, json=intent)
    assert result.status_code == 200, result.text
    await db_session.refresh(hero)
    assert hero.hp_current == (16 if same_source else 20)
    replay = await client.post(boss_url(boss_battle), headers=headers, json=intent)
    assert replay.json() == result.json()


@pytest.mark.parametrize('ending', ['manual', 'victory'])
@pytest.mark.parametrize('maneuver', ['goading', 'menacing'])
async def test_combat_end_clears_character_and_enemy_goading(client, db_session, trip_battle, ending, maneuver):
    from services.combat_source_maneuver_service import apply_goading, apply_menacing
    session, combat, hero, headers, body, _ = trip_battle
    apply = apply_goading if maneuver == 'goading' else apply_menacing
    condition = 'goaded' if maneuver == 'goading' else 'frightened'
    effect = f'{maneuver}_attack'
    state = deepcopy(session.game_state)
    apply(hero, source_id='target', combat=combat)
    apply(state['enemies'][0], source_id=hero.id, combat=combat)
    if ending == 'victory':
        state['enemies'][0]['hp_current'] = 1
        hero.class_resources = {**hero.class_resources, 'maneuvers_known': ['rally']}
    session.game_state = state
    await db_session.commit()
    url = f'/game/combat/{session.id}'
    if ending == 'manual':
        result = await client.post(url + '/end', headers=headers)
    else:
        hit = await client.post(url + '/attack-roll', headers=headers, json=body)
        assert hit.status_code == 200, hit.text
        result = await client.post(url + '/damage-roll', headers=headers,
            json={'pending_attack_id': hit.json()['pending_attack_id']})
        assert result.json()['combat_over'], result.text
        assert condition not in result.json()['target_state']['conditions']
    assert result.status_code == 200, result.text
    await db_session.refresh(hero)
    await db_session.refresh(session)
    assert condition not in hero.conditions and effect not in hero.condition_durations
    assert condition not in session.game_state['enemies'][0]['conditions']

