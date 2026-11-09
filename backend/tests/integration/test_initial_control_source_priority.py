"""Saved application DC for currently admitted simplified control effects.

These tests do not claim Web area-entry timing, escape actions or Command words.
"""
from copy import deepcopy
from datetime import datetime
from unittest.mock import AsyncMock, Mock
from uuid import uuid4

import pytest

from api.auth import create_token
from models import Character, SessionMember, User
from services.character_control_service import set_character_control
from services.combat_concentration_effect_service import _source_map
from services.combat_death_save_service import turn_token
from services.dnd_rules import calc_derived
from tests.integration.test_authoritative_combat_spells import spell_battle  # noqa: F401

pytestmark = pytest.mark.integration


@pytest.mark.parametrize('spell_name,char_class,ability,save_ability,condition,level,rounds', [
    ('网', 'Wizard', 'int', 'dex', 'restrained', 2, 600),
    ('纠缠', 'Druid', 'wis', 'str', 'restrained', 1, 10),
    ('鬼火', 'Bard', 'cha', 'dex', 'faerie_fire', 1, 10),
    ('命令术', 'Cleric', 'wis', 'wis', 'commanded', 1, 1),
])
@pytest.mark.parametrize('route', ['spell', 'spell-roll'])
@pytest.mark.parametrize('stronger_first', [False, True])
async def test_paid_application_saves_select_dc_without_new_repeat_saves(
        client, db_session, spell_battle, combat_server_dice, monkeypatch,
        spell_name, char_class, ability, save_ability, condition, level, rounds, route, stronger_first):
    from services import ai_combat_agent, combat_repeat_save_service
    session, first, combat, headers, original = spell_battle
    slot = '2nd' if level == 2 else '1st'
    first.char_class, first.level = char_class, 5
    first.ability_scores = {**first.ability_scores, ability: 20 if stronger_first else 12}
    first.derived = calc_derived(char_class, 5, first.ability_scores)
    first.known_spells = first.prepared_spells = [spell_name]
    first.spell_slots = {slot: 2}
    scores = {**first.ability_scores, ability: 12 if stronger_first else 20}
    guest = User(id=str(uuid4()), username='initial-source-guest', password_hash='unused')
    db_session.add(guest)
    await db_session.flush()
    second = Character(id=str(uuid4()), session_id=session.id, user_id=guest.id,
        name='Second caster', race='Human', char_class=char_class, level=5, is_player=True,
        ability_scores=scores, derived=calc_derived(char_class, 5, scores), hp_current=30,
        equipment={'gear': ['Component Pouch']}, known_spells=[spell_name],
        prepared_spells=[spell_name], spell_slots={slot: 2}, conditions=[],
        condition_durations={}, class_resources={})
    db_session.add(second)
    session.is_multiplayer, session.host_user_id = True, first.user_id
    db_session.add_all([
        SessionMember(session_id=session.id, user_id=first.user_id, character_id=first.id,
            role='host', last_seen_at=datetime.utcnow()),
        SessionMember(session_id=session.id, user_id=guest.id, character_id=second.id,
            role='player', last_seen_at=datetime.utcnow())])
    owner_headers = {first.id: headers, second.id: {
        'Authorization': f'Bearer {create_token(guest.id, guest.username)}'}}
    set_character_control(session, first, user_id=first.user_id)
    set_character_control(session, second, user_id=guest.id)
    combat.turn_order = [combat.turn_order[0], {'character_id': second.id, 'is_player': True}, combat.turn_order[1]]
    combat.entity_positions = {first.id: {'x': 1, 'y': 1}, second.id: {'x': 1, 'y': 2},
                              'target': {'x': 6, 'y': 5}}
    await db_session.commit()
    decision = AsyncMock(return_value={'action_type': 'dodge', 'action_name': 'Dodge', 'reason': 'source test'})
    monkeypatch.setattr(ai_combat_agent, 'get_ai_decision', decision)
    url = f'/game/combat/{session.id}'

    async def reload():
        for row in (session, first, second, combat):
            await db_session.refresh(row)

    def private_free(response):
        assert response.status_code == 200, response.text
        for key in ('source_control_save', 'condition_instance_id', 'condition_clock'):
            assert key not in response.text

    async def end_turn(caster):
        await reload()
        private_free(await client.post(url+'/end-turn', headers=owner_headers[caster.id], json={
            'combat_id': combat.id, 'expected_turn_token': turn_token(combat), 'request_id': str(uuid4())}))
        await reload()

    async def cast(caster):
        await reload()
        combat_server_dice(d20=[1], damage=[1])
        body = {**original, 'caster_id': caster.id, 'spell_name': spell_name, 'spell_level': level,
                'aoe_center': '6,5', 'request_id': str(uuid4()), 'expected_turn_token': turn_token(combat)}
        response = await client.post(url+'/'+route, headers=owner_headers[caster.id], json=body)
        private_free(response)
        endpoint = route
        if route == 'spell-roll':
            endpoint, body = 'spell-confirm', {'pending_spell_id': response.json()['pending_spell_id']}
            response = await client.post(url+'/'+endpoint, headers=owner_headers[caster.id], json=body)
            private_free(response)
        await reload()
        saved = deepcopy((session.game_state, first.spell_slots, second.spell_slots, session.combat_revision))
        replay = await client.post(url+'/'+endpoint, headers=owner_headers[caster.id], json=body)
        private_free(replay)
        assert replay.json() == response.json()
        await reload()
        assert saved == (session.game_state, first.spell_slots, second.spell_slots, session.combat_revision)
        return endpoint, body

    await cast(first)
    await end_turn(first)
    endpoint, body = await cast(second)
    stronger, weaker = (first, second) if stronger_first else (second, first)
    enemy = session.game_state['enemies'][0]
    rows = _source_map(enemy)[condition]
    assert len(rows) == 2
    assert [row['source_control_save'] for row in rows] == [
        {'version': 1, 'effect': 'ordinary_condition', 'condition': condition,
         'save_ability': save_ability, 'save_dc': caster.derived['spell_save_dc'], 'timing': 'on_application'}
        for caster in (first, second)]
    assert enemy['condition_durations'][condition]['source_id'] == stronger.id
    assert first.spell_slots[slot] == second.spell_slots[slot] == 1
    weak_id = next(row['condition_instance_id'] for row in rows if row['caster_id'] == weaker.id)
    saved = deepcopy(session.game_state)
    private_free(await client.get(url, headers=headers))
    await reload()
    assert session.game_state == saved
    await end_turn(second)
    roller = Mock(wraps=combat_repeat_save_service.roll_saving_throw)
    monkeypatch.setattr(combat_repeat_save_service, 'roll_saving_throw', roller)
    request = {'expected_turn_token': turn_token(combat)}
    private_free(await client.post(url+'/ai-turn', headers=headers, json=request))
    await reload()
    assert roller.call_count == 0
    enemy = session.game_state['enemies'][0]
    if rounds == 1:
        assert condition not in enemy['conditions']
        assert condition not in _source_map(enemy)
    else:
        assert [row['condition_clock']['duration']['duration_rounds'] for row in _source_map(enemy)[condition]] == [rounds-1, rounds-1]
        ending = {'character_id': stronger.id, 'request_id': str(uuid4()), 'combat_id': combat.id}
        result = await client.post(url+'/concentration/end', headers=owner_headers[stronger.id], json=ending)
        private_free(result)
        await reload()
        enemy = session.game_state['enemies'][0]
        assert [row['condition_instance_id'] for row in _source_map(enemy)[condition]] == [weak_id]
        assert enemy['condition_durations'][condition]['source_id'] == weaker.id
        assert enemy['condition_durations'][condition]['duration_rounds'] == rounds-1
        saved = deepcopy((session.game_state, session.combat_revision))
        assert (await client.post(url+'/concentration/end', headers=owner_headers[stronger.id], json=ending)).json() == result.json()
        await reload()
        assert saved == (session.game_state, session.combat_revision)
    saved = deepcopy((session.game_state, first.spell_slots, second.spell_slots, combat.turn_states, session.combat_revision))
    assert (await client.post(url+'/ai-turn', headers=headers, json=request)).status_code == 409
    private_free(await client.post(url+'/'+endpoint, headers=owner_headers[second.id], json=body))
    await reload()
    assert saved == (session.game_state, first.spell_slots, second.spell_slots, combat.turn_states, session.combat_revision)
    assert roller.call_count == 0 and decision.await_count == 1
