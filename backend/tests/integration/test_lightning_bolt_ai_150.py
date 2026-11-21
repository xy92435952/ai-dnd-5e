"""Native enemy Lightning Bolt: two human saves and the original AI turn."""
from copy import deepcopy
from datetime import datetime
from uuid import uuid4
from unittest.mock import AsyncMock, Mock

import pytest
from api.auth import create_token
from models import Character, SessionMember, User
from services.dnd_rules import calc_derived
from services.character_control_service import set_character_control
from tests.integration.test_authoritative_combat_spells import spell_battle  # noqa: F401

pytestmark = pytest.mark.integration


def assert_public(value):
    if isinstance(value, dict):
        assert not {'area_plan', 'area_cast_snapshot', 'area_sequence', 'area_cast_state',
            'save_cover', 'ai_spell_continuation'} & value.keys()
        for child in value.values():
            assert_public(child)
    elif isinstance(value, list):
        for child in value:
            assert_public(child)


async def test_enemy_lightning_two_human_saves_preserve_paid_line_and_current_driver(
        client, db_session, spell_battle, sample_user, combat_server_dice, monkeypatch):
    from services import ai_combat_agent, dnd_dice
    session, hero, combat, headers, _ = spell_battle
    session.is_multiplayer, session.host_user_id = True, sample_user.id
    scores = {'str': 10, 'dex': 10, 'con': 10, 'int': 16, 'wis': 10, 'cha': 10}
    hero.char_class, hero.subclass, hero.level, hero.hp_current = 'Fighter', None, 9, 100
    hero.ability_scores = scores
    hero.derived = {**calc_derived('Fighter', 9, scores), 'hp_max': 100}
    hero.proficient_saves = ['str', 'con']
    hero.class_resources, hero.known_spells, hero.prepared_spells = {'indomitable_remaining': 1}, [], []
    guest = User(id=str(uuid4()), username='a150-guest-'+uuid4().hex, password_hash='unused')
    defender = Character(id=str(uuid4()), session_id=session.id, user_id=guest.id, is_player=True,
        name='Second Human', race='Human', char_class='Fighter', level=9, hp_current=100,
        ability_scores=deepcopy(scores), derived=deepcopy(hero.derived),
        proficient_saves=['str', 'con'], class_resources={'indomitable_remaining': 1},
        equipment={}, known_spells=[], prepared_spells=[], spell_slots={},
        conditions=[], condition_durations={})
    db_session.add_all([guest, defender])
    await db_session.flush()
    set_character_control(session, hero, user_id=hero.user_id)
    set_character_control(session, defender, user_id=guest.id)
    db_session.add_all([
        SessionMember(session_id=session.id, user_id=sample_user.id, character_id=hero.id,
            role='host', last_seen_at=datetime.utcnow()),
        SessionMember(session_id=session.id, user_id=guest.id, character_id=defender.id,
            role='player', last_seen_at=datetime.utcnow())])
    enemy = {'id': 'target', 'name': 'Enemy Lightning Mage', 'level': 5, 'hp_current': 100,
        'equipment': {'gear': ['Component Pouch']}, 'ability_scores': scores,
        'derived': {'hp_max': 100, 'ac': 10, 'spell_save_dc': 15, 'spell_ability': 'int'},
        'known_spells': ['闪电箭'], 'spell_slots': {'3rd': 2}, 'conditions': ['poisoned'],
        'condition_durations': {'poisoned': 2}}
    ally = {'id': 'enemy-ally', 'name': 'Caster Ally', 'hp_current': 100,
        'ability_scores': {'dex': 10}, 'derived': {'hp_max': 100, 'ac': 10}}
    session.game_state = {**session.game_state, 'enemies': [enemy, ally]}
    combat.turn_order = [{'character_id': 'target', 'is_enemy': True},
        {'character_id': hero.id, 'is_player': True},
        {'character_id': defender.id, 'is_player': True},
        {'character_id': ally['id'], 'is_enemy': True}]
    combat.entity_positions = {'target': {'x': 2, 'y': 5}, hero.id: {'x': 4, 'y': 5},
        defender.id: {'x': 6, 'y': 5}, ally['id']: {'x': 5, 'y': 5}}
    await db_session.commit()
    decision = AsyncMock(return_value={'action_type': 'spell', 'action_name': '闪电箭',
        'target_id': hero.id, 'spell_level': 3, 'aoe_center': '5_5',
        'area_include_origin': False, '_planned': True})
    monkeypatch.setattr(ai_combat_agent, 'get_ai_decision', decision)
    monkeypatch.setattr(ai_combat_agent, 'calc_difficulty', lambda _: 'normal')
    monkeypatch.setattr('api.combat.ai_turn_spell.narrate_action', AsyncMock(return_value=None))
    combat_server_dice(d20=[1, 1, 20, 20], damage=[3])
    rolls = Mock(wraps=dnd_dice.random.randint)
    monkeypatch.setattr(dnd_dice.random, 'randint', rolls)
    guest_headers = {'Authorization': f'Bearer {create_token(guest.id, guest.username)}'}
    url = f'/game/combat/{session.id}'
    command = {'expected_turn_token': '1:0:target'}
    waiting = await client.post(url+'/ai-turn', headers=headers, json=command)
    assert waiting.status_code == 200 and waiting.json()['pending_save'], waiting.text
    assert_public(waiting.json())
    for row in (session, combat, hero, defender):
        await db_session.refresh(row)
    assert hero.hp_current == defender.hp_current == 100
    assert session.game_state['enemies'][0]['spell_slots']['3rd'] == 1
    assert combat.current_turn_index == 0
    count = rolls.call_count
    assert (await client.post(url+'/ai-turn', headers=headers, json=command)).status_code == 409
    assert rolls.call_count == count and decision.await_count == 1
    transferred = await client.post(f'/game/rooms/{session.id}/transfer', headers=headers,
        json={'new_host_user_id': guest.id})
    assert transferred.status_code == 200, transferred.text
    assert (await client.post(url+'/ai-turn', headers=headers, json=command)).status_code == 403
    assert (await client.post(url+'/ai-turn', headers=guest_headers, json=command)).status_code == 409
    assert rolls.call_count == count
    owners = {hero.id: headers, defender.id: guest_headers}
    choices = []
    for actor, choice in ((hero, 'decline'), (defender, 'indomitable')):
        public = (await client.get(url, headers=owners[actor.id])).json()
        assert_public(public)
        prompt = public['turn_states'][actor.id]['pending_indomitable']
        answer = {'character_id': actor.id, 'combat_id': combat.id, 'reaction_type': choice,
            'pending_reaction_id': prompt['pending_reaction_id']}
        other_headers = guest_headers if actor.id == hero.id else headers
        assert (await client.post(url+'/reaction', headers=other_headers, json=answer)).status_code == 403
        result = await client.post(url+'/reaction', headers=owners[actor.id], json=answer)
        assert result.status_code == 200, result.text
        assert_public(result.json())
        choices.append((owners[actor.id], answer))
        if actor.id == hero.id:
            assert result.json()['pending_save']
            await db_session.refresh(hero)
            await db_session.refresh(defender)
            assert hero.hp_current == defender.hp_current == 100
    assert not result.json()['pending_save']
    damage = {row['target_id']: row['damage'] for row in result.json()['target_results']}
    assert damage == {hero.id: 24, defender.id: 12, 'enemy-ally': 12}
    for row in (session, combat, hero, defender):
        await db_session.refresh(row)
    assert hero.hp_current == 76 and defender.hp_current == 88
    assert hero.class_resources['indomitable_remaining'] == 1
    assert defender.class_resources['indomitable_remaining'] == 0
    enemy, ally = session.game_state['enemies']
    assert enemy['hp_current'] == 100 and ally['hp_current'] == 88
    assert enemy['spell_slots']['3rd'] == 1 and enemy['condition_durations']['poisoned'] == 1
    assert combat.current_turn_index == 1 and combat.round_number == 1
    assert not any(ts.get('ai_spell_continuation') or ts.get('pending_indomitable')
        for ts in combat.turn_states.values())
    counts = [call.args for call in rolls.call_args_list]
    assert counts.count((1, 20)) == 4 and counts.count((1, 6)) == 8
    frozen = deepcopy((session.game_state, session.combat_revision, combat.turn_states,
        combat.current_turn_index, hero.hp_current, defender.hp_current))
    for auth, answer in choices:
        replay = await client.post(url+'/reaction', headers=auth, json=answer)
        assert replay.status_code == 200 and not replay.json()['pending_save'], replay.text
        assert_public(replay.json())
    assert (await client.post(url+'/ai-turn', headers=headers, json=command)).status_code == 403
    assert (await client.post(url+'/ai-turn', headers=guest_headers, json=command)).status_code == 409
    for row in (session, combat, hero, defender):
        await db_session.refresh(row)
    assert frozen == (session.game_state, session.combat_revision, combat.turn_states,
        combat.current_turn_index, hero.hp_current, defender.hp_current)
    assert counts == [call.args for call in rolls.call_args_list] and decision.await_count == 1
    assert not (await client.get(url, headers=guest_headers)).json()['reaction_pending']
