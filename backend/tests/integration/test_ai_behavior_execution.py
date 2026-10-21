"""Run the real planner and executors, with only external narration stubbed."""
from types import SimpleNamespace
from unittest.mock import AsyncMock
import pytest
from api.auth import create_token
from api.combat._shared import _combat_turn_token
from models import Character, CombatState, SessionMember


def auth(user):
    return {'Authorization': f'Bearer {create_token(user.id, user.username)}'}


async def multiplayer(db, session, user, hero):
    session.is_multiplayer = True
    session.host_user_id = user.id
    db.add(SessionMember(session_id=session.id, user_id=user.id, character_id=hero.id, role='host'))


@pytest.mark.parametrize('is_multiplayer', [False, True])
async def test_downed_ally_is_healed_once_and_recovers_after_read(client, db_session, sample_session,
        sample_character, sample_user, monkeypatch, is_multiplayer):
    from services import ai_combat_agent
    from api.combat import ai_turn_spell
    monkeypatch.setattr(ai_combat_agent, 'get_llm', lambda **kw: SimpleNamespace(ainvoke=AsyncMock(side_effect=TimeoutError())))
    monkeypatch.setattr(ai_turn_spell, 'narrate_action', AsyncMock(return_value='同伴施法救援。'))
    session, hero = sample_session, sample_character
    hero.hp_current = 0
    hero.conditions = ['unconscious']
    hero.death_saves = {'successes': 1, 'failures': 1}
    priest = Character(id='priest', name='救援牧师', race='Human', char_class='Cleric', level=3,
        session_id=session.id, is_player=False, hp_current=18,
        ability_scores=hero.ability_scores, derived={**hero.derived, 'hp_max': 18, 'spell_save_dc': 13},
        known_spells=[], prepared_spells=['治愈之语'], cantrips=[], spell_slots={'1st': 1}, equipment={})
    db_session.add(priest)
    session.combat_active = True
    session.game_state = {**session.game_state, 'companion_ids': [priest.id], 'enemies': [
        {'id': 'foe', 'name': '敌人', 'hp_current': 100, 'hp_max': 100, 'ac': 12}]}
    if is_multiplayer:
        await multiplayer(db_session, session, sample_user, hero)
    combat = CombatState(session_id=session.id, current_turn_index=0, round_number=1,
        grid_data={}, turn_states={},
        turn_order=[{'character_id': priest.id, 'name': priest.name, 'is_player': False},
                    {'character_id': hero.id, 'name': hero.name, 'is_player': True},
                    {'character_id': 'foe', 'name': '敌人', 'is_enemy': True}],
        entity_positions={priest.id: {'x': 2, 'y': 4}, hero.id: {'x': 4, 'y': 4}, 'foe': {'x': 9, 'y': 4}})
    db_session.add(combat)
    await db_session.commit()
    token = _combat_turn_token(combat, combat.turn_order[0])
    url = f'/game/combat/{session.id}'
    response = await client.post(url+'/ai-turn', headers=auth(sample_user), json={'expected_turn_token': token})
    assert response.status_code == 200, response.text
    await db_session.refresh(hero)
    await db_session.refresh(priest)
    await db_session.refresh(combat)
    assert hero.hp_current > 0 and 'unconscious' not in hero.conditions
    assert priest.spell_slots['1st'] == 0
    assert combat.current_turn_index == 1
    assert combat.turn_states[priest.id]['bonus_action_used']
    healed = hero.hp_current
    for _ in range(2):
        read = await client.get(url, headers=auth(sample_user))
        assert read.status_code == 200, read.text
    stale = await client.post(url+'/ai-turn', headers=auth(sample_user), json={'expected_turn_token': token})
    assert stale.status_code == 409, stale.text
    await db_session.refresh(hero)
    assert hero.hp_current == healed


@pytest.mark.parametrize('is_multiplayer', [False, True])
async def test_retreat_changes_position_spends_movement_and_restores(client, db_session, sample_session,
        sample_character, sample_user, is_multiplayer):
    session, hero = sample_session, sample_character
    enemy = {'id': 'raider', 'name': '负伤盗匪', 'hp_current': 3, 'hp_max': 20, 'speed': 30,
        'derived': {'hp_max': 20, 'ac': 12}, 'conditions': [], 'ai_behavior': {'archetype': 'raider'}}
    session.combat_active = True
    session.game_state = {**session.game_state, 'enemies': [enemy]}
    if is_multiplayer:
        await multiplayer(db_session, session, sample_user, hero)
    combat = CombatState(session_id=session.id, current_turn_index=0, round_number=1,
        grid_data={'4_4': 'hazard', '5_3': 'wall'}, turn_states={},
        turn_order=[{'character_id': 'raider', 'name': enemy['name'], 'is_enemy': True},
                    {'character_id': hero.id, 'name': hero.name, 'is_player': True}],
        entity_positions={'raider': {'x': 6, 'y': 4}, hero.id: {'x': 7, 'y': 4}})
    db_session.add(combat)
    await db_session.commit()
    token = _combat_turn_token(combat, combat.turn_order[0])
    url = f'/game/combat/{session.id}'
    response = await client.post(url+'/ai-turn', headers=auth(sample_user), json={'expected_turn_token': token})
    assert response.status_code == 200, response.text
    await db_session.refresh(combat)
    assert combat.entity_positions['raider'] != {'x': 6, 'y': 4}
    state = combat.turn_states['raider']
    assert state['action_used'] and state['disengaged']
    assert 0 < state['movement_used'] <= state['movement_max']
    for _ in range(2):
        read = await client.get(url, headers=auth(sample_user))
        assert read.status_code == 200, read.text
        assert read.json()['entity_positions'] == combat.entity_positions
        assert 'ai_behavior' not in read.text and 'guard_position' not in read.text
    retry = await client.post(url+'/ai-turn', headers=auth(sample_user), json={'expected_turn_token': token})
    assert retry.status_code == 409


async def test_planned_movement_revalidates_blocked_destination_and_triggers_ready(db_session, sample_session, monkeypatch):
    from services.combat_ai_planned_movement import move_after_disengage
    from services import combat_ready_action_service
    ready = AsyncMock(return_value=[{'result': 'readied-action'}])
    monkeypatch.setattr(combat_ready_action_service, 'resolve_ready_actions_for_movement', ready)
    enemy = {'id': 'foe', 'conditions': ['prone']}
    sample_session.game_state = {**sample_session.game_state, 'enemies': [enemy]}
    combat = CombatState(session_id=sample_session.id, entity_positions={'foe': {'x': 5, 'y': 5}},
        grid_data={'4_5': 'wall'}, turn_states={'foe': {'movement_max': 6, 'movement_used': 0,
            'action_used': True, 'disengaged': True}})
    db_session.add(combat)
    args = dict(db=db_session, session=sample_session, combat=combat, actor_id='foe', enemy=enemy,
                character=None, decision={'_planned': True, '_destination': {'x': 3, 'y': 5}})
    assert await move_after_disengage(**args) == {}
    assert combat.entity_positions['foe'] == {'x': 5, 'y': 5}
    assert enemy['conditions'] == ['prone']
    ready.assert_not_awaited()
    combat.grid_data = {'4_5': 'difficult'}
    result = await move_after_disengage(**args)
    assert result['moved']
    assert combat.turn_states['foe']['movement_used'] == 6  # stand 3 + terrain path 3
    assert enemy['conditions'] == []
    ready.assert_awaited_once()
