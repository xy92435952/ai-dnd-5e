"""War Magic shares authoritative AI budgets, movement and command recovery."""
import asyncio
from copy import deepcopy
from uuid import uuid4

import pytest

from services.dnd_rules import calc_derived
from services.combat_turn_state_service import DEFAULT_TURN_STATE, attacks_this_turn
from tests.integration.test_ai_control_handoff_budget import setup, control, fighter_battle  # noqa: F401
from tests.integration.test_ai_weapon_range import arm, maneuver_battle, trip_battle, battle  # noqa: F401

pytestmark = pytest.mark.integration


async def knight(client, db, fixture, monkeypatch, *, level=7, spell='火焰射线', weapon='Longbow', distance=5):
    session, hero, combat, headers = fixture
    url, base, decisions = await setup(client, db, fixture, monkeypatch)
    hero.level, hero.subclass = level, 'Eldritch Knight'
    hero.derived = calc_derived('Fighter', level, hero.ability_scores, hero.subclass)
    hero.cantrips, hero.known_spells, hero.prepared_spells = ['火焰射线'], ['魔法飞弹'], ['魔法飞弹']
    hero.spell_slots = {'1st': 2}
    hero.equipment = {'weapons': [{'name': weapon, 'equipped': True, 'ammo': 4, 'quantity': 2}]}
    hero.conditions, hero.condition_durations = ['grappled'], {'grappled': {'rounds': 3}}
    combat.entity_positions = {hero.id: {'x': 0, 'y': 5}, 'target': {'x': distance, 'y': 5}}
    decisions.return_value = {'action_type': 'spell', 'action_name': spell,
        'spell_level': 0 if spell == '火焰射线' else 1, 'target_id': 'target', '_planned': True}
    await db.commit()
    return url, base, decisions


@pytest.mark.parametrize('level,spell,bonus', [(6, '火焰射线', False), (7, '火焰射线', True),
    (10, '火焰射线', True), (17, '魔法飞弹', False), (18, '魔法飞弹', True), (20, '火焰射线', True)])
async def test_unlocks_and_single_bonus_attack_use_real_spell_and_weapon(client, db_session,
        fighter_battle, monkeypatch, level, spell, bonus):
    session, hero, combat, headers = fighter_battle
    url, base, decisions = await knight(client, db_session, fighter_battle, monkeypatch, level=level, spell=spell)
    await control(client, fighter_battle, 'ai')
    result = await client.post(url + '/ai-turn', headers=headers, json={'expected_turn_token': base['expected_turn_token']})
    assert result.status_code == 200, result.text
    value = result.json()
    assert bool(value.get('war_magic_attack')) is bonus
    await db_session.refresh(hero)
    await db_session.refresh(session)
    await db_session.refresh(combat)
    state = combat.turn_states[hero.id]
    assert hero.equipment['weapons'][0]['ammo'] == (3 if bonus else 4)
    assert bool(state.get('bonus_action_used')) is bonus
    assert state['action_used'] and attacks_this_turn(state) == 0
    assert hero.spell_slots['1st'] == (2 if spell == '火焰射线' else 1)
    assert decisions.await_count == (2 if bonus else 1)
    assert value['damage'] == 1000 - session.game_state['enemies'][0]['hp_current']
    assert bool(hero.condition_durations.get('eldritch_strike_targets')) is (bonus and level >= 10)
    if bonus:
        assert value['war_magic_attack']['attack']['hit']
    assert (await client.post(url + '/ai-turn', headers=headers, json={'expected_turn_token': base['expected_turn_token']})).status_code == 409


@pytest.mark.parametrize('weapon,distance,penalty,used', [('Dagger', 5, True, True),
    ('Dagger', 13, False, False), ('Glaive', 2, False, True), ('Longbow', 18, False, True)])
async def test_bonus_attack_respects_actual_weapon_mode_and_range(client, db_session,
        fighter_battle, monkeypatch, weapon, distance, penalty, used):
    _, hero, combat, headers = fighter_battle
    url, base, _ = await knight(client, db_session, fighter_battle, monkeypatch, weapon=weapon, distance=distance)
    await control(client, fighter_battle, 'ai')
    result = await client.post(url + '/ai-turn', headers=headers, json={'expected_turn_token': base['expected_turn_token']})
    assert result.status_code == 200, result.text
    bonus = result.json().get('war_magic_attack')
    assert bool(bonus) is used
    if bonus:
        assert bool(bonus['attack'].get('disadvantage')) is penalty
    await db_session.refresh(hero)
    await db_session.refresh(combat)
    assert bool(combat.turn_states[hero.id].get('bonus_action_used')) is used
    if weapon == 'Dagger' and used:
        assert hero.equipment['weapons'][0]['quantity'] == 1
        assert not hero.equipment['weapons'][0]['equipped']
    elif weapon == 'Glaive':
        assert hero.equipment['weapons'][0]['quantity'] == 2


@pytest.mark.parametrize('surge', [None, 'bonus_first', 'main_first'])
async def test_human_cast_then_ai_uses_bonus_without_overwriting_main_action(client, db_session,
        fighter_battle, monkeypatch, surge):
    _, hero, combat, headers = fighter_battle
    url, base, decisions = await knight(client, db_session, fighter_battle, monkeypatch)
    cast = await client.post(url + '/spell-roll', headers=headers, json={'request_id': str(uuid4()),
        'caster_id': hero.id, 'combat_id': combat.id, 'spell_name': '火焰射线', 'spell_level': 0,
        'target_id': 'target', 'expected_turn_token': base['expected_turn_token']})
    assert cast.status_code == 200, cast.text
    confirmed = await client.post(url + '/spell-confirm', headers=headers,
        json={'pending_spell_id': cast.json()['pending_spell_id']})
    assert confirmed.status_code == 200, confirmed.text
    if surge:
        paid = await client.post(url + '/class-feature', headers=headers,
            json={**base, 'request_id': str(uuid4()), 'feature_name': 'action_surge'})
        assert paid.status_code == 200, paid.text
    decisions.return_value = {'action_type': 'war_magic', 'target_id': 'target', '_planned': True}
    if surge:
        normal = {'action_type': 'attack', 'target_id': 'target', '_planned': True}
        decisions.side_effect = [normal, decisions.return_value] if surge == 'main_first' else [decisions.return_value, normal]
    await control(client, fighter_battle, 'ai')
    result = await client.post(url + '/ai-turn', headers=headers, json={'expected_turn_token': base['expected_turn_token']})
    assert result.status_code == 200 and result.json().get('war_magic_attack'), result.text
    await db_session.refresh(combat)
    await db_session.refresh(hero)
    state = combat.turn_states[hero.id]
    assert state['action_used'] and state['bonus_action_used'] and not state['war_magic_ready']
    assert attacks_this_turn(state) == (2 if surge else 0)
    assert hero.equipment['weapons'][0]['ammo'] == (1 if surge else 3)
    assert decisions.await_count == (2 if surge else 1)


@pytest.mark.parametrize('mode', ['bonus_used', 'low_level', 'unearned', 'charmer', 'other_plane', 'invisible'])
async def test_unavailable_or_forged_bonus_never_attacks(client, db_session, fighter_battle, monkeypatch, mode):
    session, hero, combat, headers = fighter_battle
    url, base, decisions = await knight(client, db_session, fighter_battle, monkeypatch, level=6 if mode == 'low_level' else 7)
    combat.turn_states = {hero.id: {**DEFAULT_TURN_STATE, 'action_used': True,
        'war_magic_ready': mode != 'unearned', 'bonus_action_used': mode == 'bonus_used'}}
    if mode == 'charmer':
        hero.conditions = ['charmed', 'grappled']
        hero.condition_durations = {'charmed': {'caster_id': 'target'}}
    if mode in {'other_plane', 'invisible'}:
        enemies = deepcopy(session.game_state['enemies'])
        if mode == 'other_plane': enemies[0]['class_resources'] = {'current_plane': 'ethereal'}
        else: enemies[0]['conditions'] = ['invisible']
        session.game_state = {**session.game_state, 'enemies': enemies}
    decisions.return_value = {'action_type': 'war_magic', 'target_id': 'target', '_planned': True}
    await db_session.commit()
    await control(client, fighter_battle, 'ai')
    result = await client.post(url + '/ai-turn', headers=headers, json={'expected_turn_token': base['expected_turn_token']})
    assert result.status_code == 200 and result.json()['damage'] == 0, result.text
    await db_session.refresh(hero)
    assert hero.equipment['weapons'][0]['ammo'] == 4


@pytest.mark.parametrize('after_commit', [False, True])
async def test_spell_and_bonus_attack_commit_together_once(client, db_session, fighter_battle, monkeypatch, after_commit):
    from api.combat import ai_turn
    from services.state_revision_service import COMBAT_BATCH_KEY
    session, hero, combat, headers = fighter_battle
    url, base, _ = await knight(client, db_session, fighter_battle, monkeypatch, level=18, spell='魔法飞弹')
    await control(client, fighter_battle, 'ai')
    original = ai_turn.commit_revisioned
    async def fault(db, session, **kwargs):
        if db.sync_session.info.get(COMBAT_BATCH_KEY):
            return await original(db, session, **kwargs)
        if after_commit:
            await original(db, session, **kwargs)
        raise RuntimeError('war magic lost response')
    monkeypatch.setattr(ai_turn, 'commit_revisioned', fault)
    body = {'expected_turn_token': base['expected_turn_token']}
    with pytest.raises(RuntimeError, match='war magic lost response'):
        await client.post(url + '/ai-turn', headers=headers, json=body)
    monkeypatch.setattr(ai_turn, 'commit_revisioned', original)
    await db_session.refresh(hero)
    await db_session.refresh(session)
    assert hero.spell_slots['1st'] == (1 if after_commit else 2)
    assert hero.equipment['weapons'][0]['ammo'] == (3 if after_commit else 4)
    if not after_commit:
        assert session.game_state['enemies'][0]['hp_current'] == 1000
    responses = await asyncio.gather(*(client.post(url + '/ai-turn', headers=headers, json=body) for _ in range(2)))
    assert sorted(r.status_code for r in responses) == ([409, 409] if after_commit else [200, 409])
    await db_session.refresh(hero)
    assert hero.equipment['weapons'][0]['ammo'] == 3 and hero.spell_slots['1st'] == 1


@pytest.mark.parametrize('handoff', [False, True])
async def test_spell_then_bonus_approach_resumes_after_ready_and_driver_change(client, db_session,
        maneuver_battle, monkeypatch, combat_server_dice, handoff):
    from datetime import datetime, timedelta
    from api.auth import create_token
    from models import SessionMember, User
    from services.combat_ready_action_service import build_ready_attack_payload
    session, combat, hero, actor, headers, _, _ = maneuver_battle
    url, body, decisions = await arm(db_session, maneuver_battle, monkeypatch, distance=15, mobile=True)
    actor.level, actor.subclass = 18, 'Eldritch Knight'
    actor.derived = calc_derived('Fighter', 18, actor.ability_scores, actor.subclass)
    actor.cantrips, actor.known_spells, actor.prepared_spells = [], ['魔法飞弹'], ['魔法飞弹']
    actor.spell_slots, actor.class_resources = {'1st': 2}, {}
    decisions.return_value = {'action_type': 'spell', 'action_name': '魔法飞弹', 'spell_level': 1,
        'target_id': 'target', '_planned': True}
    hero.class_resources = {}
    combat.entity_positions = {**combat.entity_positions, hero.id: {'x': 2, 'y': 6}}
    states = deepcopy(combat.turn_states)
    states[hero.id].update(reaction_used=False, ready_action=build_ready_attack_payload(
        actor_id=hero.id, actor_name=hero.name, target_id=actor.id, target_name=actor.name))
    combat.turn_states = states
    await db_session.commit()
    combat_server_dice(d20=[15], damage=[3])
    waiting = await client.post(url + '/ai-turn', headers=headers, json=body)
    assert waiting.status_code == 200 and waiting.json()['pending_movement'], waiting.text
    await db_session.refresh(actor)
    await db_session.refresh(combat)
    assert actor.spell_slots['1st'] == 1 and actor.equipment['weapons'][0]['quantity'] == 1
    assert combat.turn_states[actor.id]['action_used'] and not combat.turn_states[actor.id]['bonus_action_used']
    prompt = waiting.json()['reaction_prompt']
    answer = {'character_id': hero.id, 'combat_id': combat.id, 'reaction_type': 'ready_attack',
        'pending_reaction_id': prompt['pending_reaction_id'], 'target_id': actor.id}
    released = await client.post(url + '/reaction', headers=headers, json=answer)
    assert released.status_code == 200 and not released.json()['pending_movement'], released.text
    assert (await client.post(url + '/reaction', headers=headers, json=answer)).json() == released.json()
    operator = headers
    if handoff:
        guest = User(id=str(uuid4()), username=f'war-magic-{uuid4()}', password_hash='unused')
        db_session.add(guest)
        session.is_multiplayer, session.host_user_id = True, hero.user_id
        now = datetime.utcnow()
        db_session.add_all([SessionMember(session_id=session.id, user_id=hero.user_id, character_id=hero.id,
            role='host', last_seen_at=now - timedelta(minutes=10)),
            SessionMember(session_id=session.id, user_id=guest.id, role='player', last_seen_at=now)])
        await db_session.commit()
        operator = {'Authorization': f'Bearer {create_token(guest.id, guest.username)}'}
        assert (await client.post(url + '/ai-turn', headers=headers, json=body)).status_code == 403
    assert (await client.get(url, headers=operator)).status_code == 200
    done = await client.post(url + '/ai-turn', headers=operator, json=body)
    assert done.status_code == 200 and done.json()['war_magic_attack']['damage'] == 6, done.text
    await db_session.refresh(actor)
    await db_session.refresh(combat)
    assert actor.spell_slots['1st'] == 1 and not actor.equipment['weapons']
    assert attacks_this_turn(combat.turn_states[actor.id]) == 0
    assert actor.hp_current == 21 and decisions.await_count == 2
    assert (await client.post(url + '/ai-turn', headers=operator, json=body)).status_code == 409


async def test_missed_bonus_attack_still_spends_bonus_and_ammunition(client, db_session,
        fighter_battle, monkeypatch, combat_server_dice):
    _, hero, combat, headers = fighter_battle
    url, base, _ = await knight(client, db_session, fighter_battle, monkeypatch, level=18, spell='魔法飞弹')
    combat_server_dice(d20=[1], damage=[4])
    await control(client, fighter_battle, 'ai')
    result = await client.post(url + '/ai-turn', headers=headers, json={'expected_turn_token': base['expected_turn_token']})
    assert result.status_code == 200, result.text
    bonus = result.json()['war_magic_attack']
    assert not bonus['attack']['hit'] and bonus['damage'] == 0
    await db_session.refresh(hero)
    await db_session.refresh(combat)
    assert hero.equipment['weapons'][0]['ammo'] == 3
    assert combat.turn_states[hero.id]['bonus_action_used'] and not combat.turn_states[hero.id]['war_magic_ready']


async def test_two_action_spells_and_surge_still_allow_only_one_bonus_weapon_attack(client, db_session,
        fighter_battle, monkeypatch):
    session, hero, combat, headers = fighter_battle
    url, base, decisions = await knight(client, db_session, fighter_battle, monkeypatch, level=18, spell='魔法飞弹')
    paid = await client.post(url + '/class-feature', headers=headers,
        json={**base, 'request_id': str(uuid4()), 'feature_name': 'action_surge'})
    assert paid.status_code == 200, paid.text
    spell = decisions.return_value
    decisions.side_effect = [spell, spell, {'action_type': 'war_magic', 'target_id': 'target', '_planned': True}]
    await control(client, fighter_battle, 'ai')
    result = await client.post(url + '/ai-turn', headers=headers, json={'expected_turn_token': base['expected_turn_token']})
    assert result.status_code == 200 and result.json()['war_magic_attack']['damage'] > 0, result.text
    await db_session.refresh(hero)
    await db_session.refresh(combat)
    await db_session.refresh(session)
    assert hero.spell_slots['1st'] == 0 and hero.equipment['weapons'][0]['ammo'] == 3
    assert attacks_this_turn(combat.turn_states[hero.id]) == 0
    assert not combat.turn_states[hero.id]['additional_actions_remaining']
    assert decisions.await_count == 3
    assert result.json()['damage'] == 1000 - session.game_state['enemies'][0]['hp_current']


async def test_spell_finishing_the_encounter_does_not_attack_a_dead_target(client, db_session,
        fighter_battle, monkeypatch):
    session, hero, _, headers = fighter_battle
    url, base, decisions = await knight(client, db_session, fighter_battle, monkeypatch, level=18, spell='魔法飞弹')
    enemies = deepcopy(session.game_state['enemies'])
    enemies[0]['hp_current'] = 1
    session.game_state = {**session.game_state, 'enemies': enemies}
    await db_session.commit()
    await control(client, fighter_battle, 'ai')
    result = await client.post(url + '/ai-turn', headers=headers, json={'expected_turn_token': base['expected_turn_token']})
    assert result.status_code == 200 and result.json()['combat_over'], result.text
    assert not result.json().get('war_magic_attack')
    await db_session.refresh(hero)
    assert hero.equipment['weapons'][0]['ammo'] == 4 and decisions.await_count == 1
