"""Real human commands, controller changes and AI turns share one turn budget."""
import asyncio
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest

from models import SessionMember
from services.combat_turn_state_service import DEFAULT_TURN_STATE, attacks_this_turn
from tests.integration.test_fighter_advanced_endpoints import fighter_battle  # noqa: F401

pytestmark = pytest.mark.integration


async def setup(client, db, fixture, monkeypatch, *, multiplayer=False, intent='attack'):
    session, hero, combat, headers = fixture
    if multiplayer:
        session.is_multiplayer = True
        session.host_user_id = hero.user_id
        db.add(SessionMember(session_id=session.id, user_id=hero.user_id, character_id=hero.id, role='host'))
        await db.commit()
    decision = AsyncMock(return_value={'action_type': intent, 'target_id': 'target', '_planned': True})
    monkeypatch.setattr('services.ai_combat_agent.get_ai_decision', decision)
    monkeypatch.setattr('api.combat.ai_turn_attack.narrate_batch', AsyncMock(return_value=['']))
    monkeypatch.setattr('api.combat.attack_rolls.narrate_action', AsyncMock(return_value='test attack'))
    url = f'/game/combat/{session.id}'
    base = {'combat_id': combat.id, 'entity_id': hero.id, 'expected_turn_token': f'1:0:{hero.id}'}
    return url, base, decision


async def control(client, fixture, kind):
    session, hero, _, headers = fixture
    result = await client.post(f'/game/sessions/{session.id}/characters/{hero.id}/controller',
        headers=headers, json={'kind': kind, 'policy': 'automatic'})
    assert result.status_code == 200, result.text


async def attack(client, url, base, headers):
    hit = await client.post(url + '/attack-roll', headers=headers,
        json={**base, 'request_id': str(uuid4()), 'target_id': 'target', 'action_type': 'melee'})
    assert hit.status_code == 200 and hit.json()['hit'], hit.text
    damage = await client.post(url + '/damage-roll', headers=headers,
        json={'pending_attack_id': hit.json()['pending_attack_id']})
    assert damage.status_code == 200, damage.text
    return damage.json()


@pytest.mark.parametrize('multiplayer', [False, True])
@pytest.mark.parametrize('manual_attacks', [0, 1, 2])
@pytest.mark.parametrize('surge', [False, True])
async def test_handoff_spends_only_remaining_attacks_including_paid_surge(client, db_session,
        fighter_battle, monkeypatch, multiplayer, manual_attacks, surge):
    session, hero, combat, headers = fighter_battle
    url, base, decisions = await setup(client, db_session, fighter_battle, monkeypatch, multiplayer=multiplayer)
    for _ in range(manual_attacks):
        await attack(client, url, base, headers)
    if surge:
        hero.conditions, hero.condition_durations = ['poisoned'], {'poisoned': 3}
        await db_session.commit()
        response = await client.post(url + '/class-feature', headers=headers,
            json={**base, 'request_id': str(uuid4()), 'feature_name': 'action_surge'})
        assert response.status_code == 200, response.text
    await db_session.refresh(session)
    before_hp = session.game_state['enemies'][0]['hp_current']
    await control(client, fighter_battle, 'ai')
    body = {'expected_turn_token': base['expected_turn_token']}
    # The shared session queue admits exactly one caller for this turn token.
    responses = await asyncio.gather(*(client.post(url + '/ai-turn', headers=headers, json=body) for _ in range(2)))
    assert sorted(r.status_code for r in responses) == [200, 409], [r.text for r in responses]
    result = next(r.json() for r in responses if r.status_code == 200)
    await db_session.refresh(combat)
    await db_session.refresh(session)
    await db_session.refresh(hero)
    state = combat.turn_states[hero.id]
    assert attacks_this_turn(state) == (4 if surge else 2)
    assert state['action_used'] and not state.get('additional_actions_remaining')
    assert not state.get('ai_action_in_progress') and not state.get('ai_continue_turn')
    assert combat.current_turn_index == 1 and combat.round_number == 1
    assert result['damage'] == before_hp - session.game_state['enemies'][0]['hp_current']
    if manual_attacks == 2 and not surge:
        assert result['damage'] == 0 and not state.get('dodging')
    if surge:
        assert hero.condition_durations['poisoned'] == 2
    assert hero.class_resources['action_surge_remaining'] == (0 if surge else 1)
    assert decisions.await_count == (2 if surge and manual_attacks < 2 else 1)


async def test_partial_attack_cannot_be_replaced_with_dodge(client, db_session, fighter_battle, monkeypatch):
    _, hero, combat, headers = fighter_battle
    url, base, _ = await setup(client, db_session, fighter_battle, monkeypatch, intent='dodge')
    await attack(client, url, base, headers)
    await control(client, fighter_battle, 'ai')
    result = await client.post(url + '/ai-turn', headers=headers, json={'expected_turn_token': base['expected_turn_token']})
    assert result.status_code == 200 and result.json()['damage'] > 0, result.text
    await db_session.refresh(combat)
    assert attacks_this_turn(combat.turn_states[hero.id]) == 2
    assert not combat.turn_states[hero.id].get('dodging')


async def test_pending_human_damage_stays_pending_across_control_change(client, db_session, fighter_battle, monkeypatch):
    session, hero, combat, headers = fighter_battle
    url, base, decision = await setup(client, db_session, fighter_battle, monkeypatch)
    hit = await client.post(url + '/attack-roll', headers=headers,
        json={**base, 'request_id': str(uuid4()), 'target_id': 'target', 'action_type': 'melee'})
    assert hit.status_code == 200, hit.text
    await control(client, fighter_battle, 'ai')
    refused = await client.post(url + '/ai-turn', headers=headers, json={'expected_turn_token': base['expected_turn_token']})
    assert refused.status_code == 409 and decision.await_count == 0, refused.text
    await db_session.refresh(combat)
    assert combat.turn_states[hero.id]['pending_attack']['pending_attack_id'] == hit.json()['pending_attack_id']
    damage = await client.post(url + '/damage-roll', headers=headers, json={'pending_attack_id': hit.json()['pending_attack_id']})
    assert damage.status_code == 200, damage.text
    done = await client.post(url + '/ai-turn', headers=headers, json={'expected_turn_token': base['expected_turn_token']})
    assert done.status_code == 200, done.text
    await db_session.refresh(combat)
    assert attacks_this_turn(combat.turn_states[hero.id]) == 2


@pytest.mark.parametrize('after_commit', [False, True])
async def test_surge_actions_rollback_together_or_commit_once(client, db_session, fighter_battle, monkeypatch, after_commit):
    from api.combat import ai_turn
    from services.state_revision_service import COMBAT_BATCH_KEY
    session, hero, combat, headers = fighter_battle
    url, base, _ = await setup(client, db_session, fighter_battle, monkeypatch)
    await attack(client, url, base, headers)
    paid = await client.post(url + '/class-feature', headers=headers,
        json={**base, 'request_id': str(uuid4()), 'feature_name': 'action_surge'})
    assert paid.status_code == 200, paid.text
    await control(client, fighter_battle, 'ai')
    await db_session.refresh(session)
    before = session.game_state['enemies'][0]['hp_current']
    original = ai_turn.commit_revisioned
    async def fault(db, session, **kwargs):
        if db.sync_session.info.get(COMBAT_BATCH_KEY):
            return await original(db, session, **kwargs)
        if after_commit:
            await original(db, session, **kwargs)
        raise RuntimeError('handoff lost response')
    monkeypatch.setattr(ai_turn, 'commit_revisioned', fault)
    body = {'expected_turn_token': base['expected_turn_token']}
    with pytest.raises(RuntimeError, match='handoff lost response'):
        await client.post(url + '/ai-turn', headers=headers, json=body)
    monkeypatch.setattr(ai_turn, 'commit_revisioned', original)
    await db_session.refresh(session)
    await db_session.refresh(combat)
    if after_commit:
        assert session.game_state['enemies'][0]['hp_current'] < before
        assert attacks_this_turn(combat.turn_states[hero.id]) == 4
    else:
        assert session.game_state['enemies'][0]['hp_current'] == before
        assert attacks_this_turn(combat.turn_states[hero.id]) == 1
        assert combat.turn_states[hero.id]['additional_actions_remaining'] == 1
    retry = await client.post(url + '/ai-turn', headers=headers, json=body)
    assert retry.status_code == (409 if after_commit else 200), retry.text
    await db_session.refresh(combat)
    assert attacks_this_turn(combat.turn_states[hero.id]) == 4


async def test_move_bonus_and_reaction_budgets_survive_handoff(client, db_session, fighter_battle, monkeypatch):
    session, hero, combat, headers = fighter_battle
    url, base, _ = await setup(client, db_session, fighter_battle, monkeypatch)
    hero.hp_current -= 20
    combat.entity_positions = {hero.id: {'x': 1, 'y': 5}, 'target': {'x': 13, 'y': 5}}
    combat.turn_states = {hero.id: {**DEFAULT_TURN_STATE, 'reaction_used': True}}
    await db_session.commit()
    moved = await client.post(url + '/move', headers=headers,
        json={**base, 'request_id': str(uuid4()), 'to_x': 3, 'to_y': 5})
    assert moved.status_code == 200, moved.text
    healed = await client.post(url + '/class-feature', headers=headers,
        json={**base, 'request_id': str(uuid4()), 'feature_name': 'second_wind'})
    assert healed.status_code == 200, healed.text
    await control(client, fighter_battle, 'ai')
    result = await client.post(url + '/ai-turn', headers=headers, json={'expected_turn_token': base['expected_turn_token']})
    assert result.status_code == 200, result.text
    await db_session.refresh(combat)
    await db_session.refresh(hero)
    state = combat.turn_states[hero.id]
    assert state['bonus_action_used'] and state['reaction_used']
    assert state['movement_used'] == 6 and combat.entity_positions[hero.id] == {'x': 7, 'y': 5}
    assert result.json()['damage'] == 0 and hero.class_resources['second_wind_used']


@pytest.mark.parametrize('mode', ['spent_spell', 'partial_attack', 'surge_spell_then_attack'])
async def test_eldritch_knight_spells_share_the_inherited_action_budget(client, db_session,
        fighter_battle, monkeypatch, mode):
    from services.dnd_rules import calc_derived
    session, hero, combat, headers = fighter_battle
    url, base, decisions = await setup(client, db_session, fighter_battle, monkeypatch)
    hero.level, hero.subclass = 7, 'Eldritch Knight'
    hero.derived = calc_derived('Fighter', 7, hero.ability_scores, hero.subclass)
    hero.known_spells, hero.prepared_spells, hero.cantrips = ['魔法飞弹'], ['魔法飞弹'], []
    hero.spell_slots = {'1st': 2}
    await db_session.commit()
    spell = {'action_type': 'spell', 'action_name': '魔法飞弹', 'spell_level': 1,
        'target_id': 'target', '_planned': True}
    if mode == 'spent_spell':
        cast = await client.post(url + '/spell', headers=headers, json={
            'request_id': str(uuid4()), 'combat_id': combat.id, 'caster_id': hero.id,
            'spell_name': '魔法飞弹', 'spell_level': 1, 'target_id': 'target',
            'expected_turn_token': base['expected_turn_token']})
        assert cast.status_code == 200, cast.text
    elif mode == 'partial_attack':
        await attack(client, url, base, headers)
        decisions.return_value = spell
    else:
        paid = await client.post(url + '/class-feature', headers=headers,
            json={**base, 'request_id': str(uuid4()), 'feature_name': 'action_surge'})
        assert paid.status_code == 200, paid.text
        decisions.side_effect = [spell, {'action_type': 'attack', 'target_id': 'target', '_planned': True}]
    await db_session.refresh(session)
    hp_before = session.game_state['enemies'][0]['hp_current']
    await control(client, fighter_battle, 'ai')
    result = await client.post(url + '/ai-turn', headers=headers, json={'expected_turn_token': base['expected_turn_token']})
    assert result.status_code == 200, result.text
    await db_session.refresh(combat)
    await db_session.refresh(hero)
    await db_session.refresh(session)
    assert hero.spell_slots['1st'] == (2 if mode == 'partial_attack' else 1)
    assert result.json()['damage'] == hp_before - session.game_state['enemies'][0]['hp_current']
    assert attacks_this_turn(combat.turn_states[hero.id]) == (0 if mode == 'spent_spell' else 2)
    if mode == 'spent_spell':
        assert result.json()['damage'] == 0 and not combat.turn_states[hero.id].get('dodging')
    assert decisions.await_count == (2 if mode == 'surge_spell_then_attack' else 1)


async def test_unavailable_bonus_spell_never_falls_back_to_free_main_attack(client, db_session,
        fighter_battle, monkeypatch):
    session, hero, combat, headers = fighter_battle
    url, base, decisions = await setup(client, db_session, fighter_battle, monkeypatch)
    await attack(client, url, base, headers)
    await attack(client, url, base, headers)
    decisions.return_value = {'action_type': 'spell', 'action_name': '治愈之语', 'spell_level': 1,
        'target_id': hero.id, '_planned': True}
    await control(client, fighter_battle, 'ai')
    result = await client.post(url + '/ai-turn', headers=headers, json={'expected_turn_token': base['expected_turn_token']})
    assert result.status_code == 200 and result.json()['damage'] == 0, result.text
    await db_session.refresh(combat)
    assert attacks_this_turn(combat.turn_states[hero.id]) == 2


@pytest.mark.parametrize('bonus_used', [False, True])
async def test_automatic_rage_pays_only_an_available_bonus_action(client, db_session, fighter_battle,
        monkeypatch, bonus_used):
    from services.dnd_rules import calc_derived
    session, hero, combat, headers = fighter_battle
    url, base, _ = await setup(client, db_session, fighter_battle, monkeypatch)
    hero.char_class, hero.subclass = 'Barbarian', 'Berserker'
    hero.derived = calc_derived('Barbarian', 5, hero.ability_scores, hero.subclass)
    hero.class_resources = {'rage_remaining': 2}
    combat.turn_states = {hero.id: {**DEFAULT_TURN_STATE, 'bonus_action_used': bonus_used}}
    await db_session.commit()
    await control(client, fighter_battle, 'ai')
    result = await client.post(url + '/ai-turn', headers=headers, json={'expected_turn_token': base['expected_turn_token']})
    assert result.status_code == 200, result.text
    await db_session.refresh(hero)
    await db_session.refresh(combat)
    assert hero.class_resources.get('raging', False) is (not bonus_used)
    assert hero.class_resources['rage_remaining'] == (2 if bonus_used else 1)
    assert combat.turn_states[hero.id]['bonus_action_used']


async def test_first_turn_bookkeeping_does_not_cap_mobile_fighters_speed(client, db_session,
        fighter_battle, monkeypatch):
    from services.combat_death_save_service import record_turn_start
    session, hero, combat, headers = fighter_battle
    url, base, _ = await setup(client, db_session, fighter_battle, monkeypatch)
    hero.feats = ['Mobile']
    combat.entity_positions = {hero.id: {'x': 1, 'y': 5}, 'target': {'x': 16, 'y': 5}}
    record_turn_start(combat, hero)
    await db_session.commit()
    await control(client, fighter_battle, 'ai')
    result = await client.post(url + '/ai-turn', headers=headers, json={'expected_turn_token': base['expected_turn_token']})
    assert result.status_code == 200, result.text
    await db_session.refresh(combat)
    assert combat.turn_states[hero.id]['movement_used'] == 8
    assert combat.entity_positions[hero.id] == {'x': 9, 'y': 5}
