"""Fighter growth must survive real HTTP commands, JSON reload and replay."""
import asyncio
from uuid import uuid4

import pytest

from api.auth import create_token
from models import CombatState, SessionMember
from services.dnd_rules import calc_derived

pytestmark = pytest.mark.integration


@pytest.fixture
async def fighter_battle(db_session, sample_character, sample_session, sample_user, combat_server_dice):
    hero, session = sample_character, sample_session
    hero.level = 5
    hero.subclass = 'Champion'
    hero.derived = calc_derived('Fighter', 5, hero.ability_scores, hero.subclass)
    hero.hp_current = hero.derived['hp_max']
    hero.equipment = {'weapons': [{'name': 'Longsword', 'damage': '1d8', 'type': 'melee'}]}
    hero.class_resources = {'action_surge_remaining': 1}
    session.combat_active = True
    session.game_state = {**session.game_state, 'enemies': [{'id': 'target', 'name': 'Training giant',
        'hp_current': 1000, 'derived': {'hp_max': 1000, 'ac': 10}, 'conditions': []}]}
    combat = CombatState(session_id=session.id, round_number=1, current_turn_index=0,
        turn_order=[{'character_id': hero.id, 'name': hero.name, 'is_player': True},
                    {'character_id': 'target', 'name': 'Training giant', 'is_enemy': True}],
        turn_states={}, entity_positions={hero.id: {'x': 5, 'y': 5}, 'target': {'x': 6, 'y': 5}}, grid_data={})
    db_session.add(combat)
    await db_session.commit()
    combat_server_dice(d20=[12] * 12, damage=[4] * 12)
    headers = {'Authorization': f'Bearer {create_token(sample_user.id, sample_user.username)}'}
    return session, hero, combat, headers


@pytest.mark.parametrize('multiplayer', [False, True])
@pytest.mark.parametrize('surge_after_attacks', [0, 1, 2])
async def test_surge_at_any_action_boundary_allows_exactly_four_attacks(client, db_session, fighter_battle,
        sample_user, combat_turn_intent, multiplayer, surge_after_attacks):
    session, hero, combat, headers = fighter_battle
    if multiplayer:
        session.is_multiplayer = True
        session.host_user_id = sample_user.id
        db_session.add(SessionMember(session_id=session.id, user_id=sample_user.id, character_id=hero.id, role='host'))
        await db_session.commit()
    url = f'/game/combat/{session.id}'
    base = {'combat_id': combat.id, 'entity_id': hero.id, 'expected_turn_token': f'1:0:{hero.id}'}
    async def attack():
        result = await client.post(url + '/attack-roll', headers=headers,
            json={**base, 'request_id': str(uuid4()), 'target_id': 'target', 'action_type': 'melee'})
        assert result.status_code == 200, result.text
        assert result.json()['hit']
        damage_body = {'pending_attack_id': result.json()['pending_attack_id']}
        damage = await client.post(url + '/damage-roll', headers=headers, json=damage_body)
        assert damage.status_code == 200, damage.text
        repeat = await client.post(url + '/damage-roll', headers=headers, json=damage_body)
        assert repeat.json() == damage.json()
        return damage
    for _ in range(surge_after_attacks):
        await attack()
    surge = {**base, 'request_id': str(uuid4()), 'feature_name': 'action_surge'}
    first, repeated = await asyncio.gather(*(client.post(url + '/class-feature', headers=headers, json=surge) for _ in range(2)))
    assert first.status_code == repeated.status_code == 200, (first.text, repeated.text)
    assert first.json() == repeated.json()
    await db_session.refresh(hero)
    assert hero.class_resources['action_surge_remaining'] == 0
    snapshot = await client.get(url, headers=headers)
    assert snapshot.status_code == 200
    state = snapshot.json()['turn_states'][hero.id]
    assert state['additional_actions_remaining'] == (0 if surge_after_attacks == 2 else 1)
    for _ in range(4 - surge_after_attacks):
        await attack()
    exhausted = await client.post(url + '/attack-roll', headers=headers,
        json={**base, 'request_id': str(uuid4()), 'target_id': 'target', 'action_type': 'melee'})
    assert exhausted.status_code == 400, exhausted.text
    delay = await client.post(url + '/delay-turn', headers=headers, json=await combat_turn_intent(session.id))
    assert delay.status_code == 400, delay.text
    replay = await client.post(url + '/class-feature', headers=headers, json=surge)
    assert replay.json() == first.json()
    current = (await client.get(url, headers=headers)).json()['turn_states'][hero.id]
    assert current['action_used'] and current['additional_actions_remaining'] == 0
    assert current['attacks_made'] == 2 and current['attacks_previous_actions'] == 2


async def test_survivor_turn_transition_is_persisted_and_replay_does_not_heal_twice(client, db_session,
        fighter_battle, combat_turn_intent):
    session, hero, combat, headers = fighter_battle
    hero.level = 18
    hero.derived = {**hero.derived, 'hp_max': 100}
    hero.hp_current = 30
    combat.turn_order = [combat.turn_order[0]]
    combat.current_turn_index = 0
    await db_session.commit()
    body = await combat_turn_intent(session.id)
    url = f'/game/combat/{session.id}'
    first = await client.post(url + '/end-turn', headers=headers, json=body)
    assert first.status_code == 200, first.text
    assert first.json()['turn_start_recovery']['healing'] == 7
    await db_session.refresh(hero)
    assert hero.hp_current == 37
    retry = await client.post(url + '/end-turn', headers=headers, json=body)
    assert retry.json() == first.json()
    snapshot = (await client.get(url, headers=headers)).json()
    assert snapshot['entities'][hero.id]['hp_current'] == 37
    await db_session.refresh(hero)
    assert hero.hp_current == 37
