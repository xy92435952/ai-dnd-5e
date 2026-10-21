import asyncio
from uuid import uuid4

import pytest

from api.auth import create_token
from models import Character, CombatState
from services.dnd_rules import calc_derived

pytestmark = pytest.mark.integration


@pytest.fixture
async def rally_battle(db_session, sample_session, sample_character, sample_user, monkeypatch):
    hero = sample_character
    hero.level, hero.subclass = 3, 'Battle Master'
    hero.ability_scores = {**hero.ability_scores, 'cha': 14}
    hero.derived = calc_derived('Fighter', 3, hero.ability_scores, hero.subclass)
    hero.class_resources = {'superiority_dice_remaining': 4, 'maneuvers_known': ['rally', 'trip', 'precision']}
    ally = Character(id=str(uuid4()), session_id=sample_session.id, is_player=False,
        name='Companion', race='Human', char_class='Wizard', level=3,
        ability_scores=dict(hero.ability_scores), derived=calc_derived('Wizard', 3, hero.ability_scores), hp_current=10)
    sample_session.combat_active = True
    sample_session.game_state = {**sample_session.game_state, 'companion_ids': [ally.id],
        'enemies': [{'id': 'enemy', 'name': 'Enemy', 'hp_current': 30, 'derived': {'hp_max': 30}}]}
    combat = CombatState(session_id=sample_session.id, round_number=1, current_turn_index=0,
        turn_order=[{'character_id': hero.id, 'is_player': True}, {'character_id': ally.id, 'is_companion': True},
            {'character_id': 'enemy', 'is_enemy': True}],
        entity_positions={hero.id: {'x': 1, 'y': 1}, ally.id: {'x': 4, 'y': 1}, 'enemy': {'x': 5, 'y': 1}},
        turn_states={hero.id: {'action_used': True, 'attacks_made': 1, 'reaction_used': True}}, grid_data={})
    db_session.add_all([ally, combat])
    await db_session.commit()
    calls = []
    def roll(low, high):
        calls.append(high)
        return 6
    monkeypatch.setattr('services.dnd_dice.random.randint', roll)
    headers = {'Authorization': f'Bearer {create_token(sample_user.id, sample_user.username)}'}
    body = {'maneuver_name': 'rally', 'target_id': ally.id, 'request_id': str(uuid4()),
        'character_id': hero.id, 'combat_id': combat.id, 'expected_turn_token': f'1:0:{hero.id}'}
    return sample_session, hero, ally, combat, headers, body, calls


@pytest.mark.parametrize('level,previous,fault', [(3, 0, None), (10, 10, None), (18, 8, None),
    (10, 0, 'before_commit'), (10, 0, 'after_commit')])
async def test_rally_costs_bonus_action_once_keeps_larger_hp_pool_and_recovers(client, db_session, rally_battle, monkeypatch, level, previous, fault):
    session, hero, ally, combat, headers, body, calls = rally_battle
    hero.level = level
    hero.derived = calc_derived('Fighter', level, hero.ability_scores, hero.subclass)
    if previous:
        ally.class_resources = {'temporary_hp': previous, 'temporary_hp_source': 'armor_of_agathys', 'armor_of_agathys_damage': 10}
    await db_session.commit()
    url = f'/game/combat/{session.id}/maneuver'
    if fault:
        from api.combat import maneuvers
        real_commit = maneuvers.commit_revisioned
        async def fail(db, session, **kwargs):
            if fault == 'after_commit':
                await real_commit(db, session, **kwargs)
            raise RuntimeError('injected rally failure')
        monkeypatch.setattr(maneuvers, 'commit_revisioned', fail)
        with pytest.raises(RuntimeError, match='injected rally failure'):
            await client.post(url, headers=headers, json=body)
        monkeypatch.setattr(maneuvers, 'commit_revisioned', real_commit)
        await db_session.refresh(hero)
        await db_session.refresh(ally)
        await db_session.refresh(combat)
        assert hero.class_resources['superiority_dice_remaining'] == (4 if fault == 'before_commit' else 3)
        assert bool(combat.turn_states[hero.id].get('bonus_action_used')) == (fault == 'after_commit')
        assert (ally.class_resources or {}).get('temporary_hp', 0) == (0 if fault == 'before_commit' else 8)
    responses = await asyncio.gather(*(client.post(url, headers=headers, json=body) for _ in range(2)))
    assert all(r.status_code == 200 for r in responses), [r.text for r in responses]
    assert responses[0].json() == responses[1].json()
    result = responses[0].json()
    assert result['target_state']['temporary_hp_after'] == max(8, previous)
    assert result['target_state']['temporary_hp_rule'] == 'keep_higher'
    assert result['turn_state']['bonus_action_used'] and result['turn_state']['action_used']
    assert result['turn_state']['attacks_made'] == 1 and result['turn_state']['reaction_used']
    assert calls == [8 if level < 10 else 10 if level < 18 else 12] * (2 if fault == 'before_commit' else 1)
    await db_session.refresh(ally)
    await db_session.refresh(hero)
    assert ally.hp_current == 10 and hero.class_resources['superiority_dice_remaining'] == 3
    if previous:
        assert ally.class_resources['temporary_hp_source'] == 'armor_of_agathys'
        assert ally.class_resources['armor_of_agathys_damage'] == 10
    assert (await client.post(url, headers=headers, json={**body, 'request_id': str(uuid4())})).status_code == 400
    assert (await client.post(url, headers=headers, json={**body, 'target_id': hero.id})).status_code == 409
    # A committed result is available after the encounter is removed too.
    await db_session.refresh(session)
    session.combat_active = False
    await db_session.delete(combat)
    await db_session.commit()
    assert (await client.post(url, headers=headers, json=body)).json() == result


@pytest.mark.parametrize('reason', ['missing_intent', 'stale_turn', 'wrong_battle', 'self', 'enemy', 'absent',
    'bonus_spent', 'empty_dice', 'unknown', 'unconscious', 'deaf_blind', 'opaque_deaf', 'invisible_silenced', 'incapacitated'])
async def test_invalid_rally_does_not_spend_or_roll(client, db_session, rally_battle, reason):
    session, hero, ally, combat, headers, body, calls = rally_battle
    if reason == 'missing_intent':
        body.pop('request_id')
    if reason == 'stale_turn':
        body['expected_turn_token'] = '0:0:stale'
    if reason == 'wrong_battle':
        body['combat_id'] = 'another'
    if reason in {'self', 'enemy', 'absent'}:
        body['target_id'] = {'self': hero.id, 'enemy': 'enemy', 'absent': 'missing'}[reason]
    if reason == 'bonus_spent':
        combat.turn_states = {hero.id: {'bonus_action_used': True}}
    if reason == 'empty_dice':
        hero.class_resources = {**hero.class_resources, 'superiority_dice_remaining': 0}
    if reason == 'unknown':
        hero.class_resources = {**hero.class_resources, 'maneuvers_known': ['trip']}
    if reason == 'unconscious':
        ally.conditions = ['unconscious']
    if reason == 'deaf_blind':
        ally.conditions = ['deafened', 'blinded']
    if reason == 'opaque_deaf':
        ally.conditions, combat.grid_data = ['deafened'], {'2_1': 'wall'}
    if reason == 'invisible_silenced':
        hero.conditions = ['invisible', 'silenced']
    if reason == 'incapacitated':
        hero.conditions = ['incapacitated']
    await db_session.commit()
    original_resources, original_state = dict(hero.class_resources), dict(combat.turn_states)
    response = await client.post(f'/game/combat/{session.id}/maneuver', headers=headers, json=body)
    assert response.status_code in {400, 409, 422}, response.text
    assert calls == []
    await db_session.refresh(hero)
    await db_session.refresh(combat)
    assert hero.class_resources == original_resources and combat.turn_states == original_state


@pytest.mark.parametrize('actor_conditions,target_conditions,grid', [([], ['blinded'], {}),
    (['silenced'], ['deafened'], {}), ([], [], {'2_1': 'wall'}),
    ([], [], {'2_1': {'blocks_sound': True}})])
async def test_rally_needs_either_sight_or_hearing_not_both(client, db_session, rally_battle, actor_conditions, target_conditions, grid):
    session, hero, ally, combat, headers, body, calls = rally_battle
    hero.conditions, ally.conditions, combat.grid_data = actor_conditions, target_conditions, grid
    await db_session.commit()
    result = await client.post(f'/game/combat/{session.id}/maneuver', headers=headers, json=body)
    assert result.status_code == 200, result.text
    assert calls == [8]


async def test_rally_targets_another_players_character_but_only_actor_owner_can_submit_or_replay(client, db_session, rally_battle, sample_user):
    from models import SessionMember, User
    from services.character_control_service import set_character_control
    session, hero, ally, combat, headers, body, calls = rally_battle
    guest = User(id=str(uuid4()), username='rally-guest', password_hash='not-a-login-password')
    db_session.add(guest)
    await db_session.flush()
    session.is_multiplayer, session.host_user_id = True, sample_user.id
    session.game_state = {**session.game_state, 'companion_ids': []}
    ally.is_player, ally.user_id = True, guest.id
    db_session.add_all([SessionMember(session_id=session.id, user_id=sample_user.id, character_id=hero.id, role='host'),
        SessionMember(session_id=session.id, user_id=guest.id, character_id=ally.id, role='player')])
    await db_session.commit()
    guest_headers = {'Authorization': f'Bearer {create_token(guest.id, guest.username)}'}
    url = f'/game/combat/{session.id}/maneuver'
    assert (await client.post(url, headers=guest_headers, json=body)).status_code == 403
    first = await client.post(url, headers=headers, json=body)
    assert first.status_code == 200, first.text
    snapshot = (await client.get(f'/game/combat/{session.id}', headers=guest_headers)).json()
    assert snapshot['entities'][ally.id]['temporary_hp'] == 8
    assert (await client.post(url, headers=guest_headers, json=body)).status_code == 403
    await db_session.refresh(session)
    set_character_control(session, hero, user_id=guest.id)
    await db_session.commit()
    assert (await client.post(url, headers=headers, json=body)).status_code == 403
    assert (await client.post(url, headers=guest_headers, json=body)).json() == first.json()
    assert calls == [8]


async def test_negative_charisma_cannot_remove_existing_temporary_hp(client, db_session, rally_battle, monkeypatch):
    session, hero, ally, combat, headers, body, _ = rally_battle
    hero.ability_scores = {**hero.ability_scores, 'cha': 6}
    hero.derived = calc_derived('Fighter', 3, hero.ability_scores, hero.subclass)
    ally.class_resources = {'temporary_hp': 4, 'temporary_hp_source': 'another'}
    await db_session.commit()
    monkeypatch.setattr('services.dnd_dice.random.randint', lambda low, high: 1)
    response = await client.post(f'/game/combat/{session.id}/maneuver', headers=headers, json=body)
    assert response.status_code == 200, response.text
    assert response.json()['charisma_modifier'] == -2
    await db_session.refresh(ally)
    assert ally.class_resources['temporary_hp'] == 4 and ally.hp_current == 10
