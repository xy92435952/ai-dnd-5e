"""The project DC ruling applies to real paid casts and their saved sources."""
from copy import deepcopy
from unittest.mock import AsyncMock, Mock
from uuid import uuid4

import pytest

from models import Character, User, SessionMember
from api.auth import create_token
from services.combat_concentration_effect_service import _source_map
from services.combat_death_save_service import turn_token
from services.dnd_rules import calc_derived
from tests.integration.test_authoritative_combat_spells import spell_battle  # noqa: F401

pytestmark = pytest.mark.integration


@pytest.mark.parametrize('route', ['spell', 'spell-roll'])
@pytest.mark.parametrize('stronger_first', [False, True])
async def test_paid_blindness_uses_highest_dc_then_restores_timed_lower_source(
        client, db_session, spell_battle, combat_server_dice, monkeypatch, route, stronger_first):
    from services import ai_combat_agent, combat_repeat_save_service
    from services.character_control_service import set_character_control
    session, first, combat, headers, original = spell_battle
    first.level = 5
    first.ability_scores = {**first.ability_scores, 'int': 20 if stronger_first else 12}
    first.derived = calc_derived('Wizard', 5, first.ability_scores)
    first.known_spells = first.prepared_spells = ['失明/耳聋']
    first.spell_slots = {'2nd': 2}
    scores = {**first.ability_scores, 'int': 12 if stronger_first else 20}
    guest = User(id=str(uuid4()), username='source-priority-guest', password_hash='unused')
    db_session.add(guest)
    await db_session.flush()
    second = Character(id=str(uuid4()), session_id=session.id, user_id=guest.id,
        name='Second wizard', race='Human', char_class='Wizard', level=5, is_player=True,
        ability_scores=scores, derived=calc_derived('Wizard', 5, scores), hp_current=30,
        equipment={'gear': ['Component Pouch']}, known_spells=['失明/耳聋'],
        prepared_spells=['失明/耳聋'], spell_slots={'2nd': 2}, conditions=[],
        condition_durations={}, class_resources={})
    db_session.add(second)
    from datetime import datetime
    session.is_multiplayer, session.host_user_id = True, first.user_id
    db_session.add_all([
        SessionMember(session_id=session.id, user_id=first.user_id, character_id=first.id,
            role='host', last_seen_at=datetime.utcnow()),
        SessionMember(session_id=session.id, user_id=guest.id, character_id=second.id,
            role='player', last_seen_at=datetime.utcnow())])
    guest_headers = {'Authorization': f'Bearer {create_token(guest.id, guest.username)}'}
    owner_headers = {first.id: headers, second.id: guest_headers}
    set_character_control(session, first, user_id=first.user_id)
    set_character_control(session, second, user_id=guest.id)
    combat.turn_order = [combat.turn_order[0], {'character_id': second.id, 'is_player': True}, combat.turn_order[1]]
    combat.entity_positions = {**combat.entity_positions, second.id: {'x': 5, 'y': 6}}
    await db_session.commit()
    decision = AsyncMock(return_value={'action_type': 'dodge', 'action_name': 'Dodge', 'reason': 'source priority test'})
    monkeypatch.setattr(ai_combat_agent, 'get_ai_decision', decision)
    url = f'/game/combat/{session.id}'

    async def reload():
        for row in (session, first, second, combat):
            await db_session.refresh(row)

    async def end_turn(caster):
        await reload()
        response = await client.post(url+'/end-turn', headers=owner_headers[caster.id], json={
            'combat_id': combat.id, 'expected_turn_token': turn_token(combat), 'request_id': str(uuid4())})
        assert response.status_code == 200, response.text
        await reload()

    async def cast(caster):
        await reload()
        combat_server_dice(d20=[1], damage=[1])
        body = {**original, 'caster_id': caster.id, 'spell_name': '失明/耳聋', 'spell_level': 2,
                'request_id': str(uuid4()), 'expected_turn_token': turn_token(combat)}
        response = await client.post(url+'/'+route, headers=owner_headers[caster.id], json=body)
        assert response.status_code == 200, response.text
        endpoint = route
        if route == 'spell-roll':
            endpoint, body = 'spell-confirm', {'pending_spell_id': response.json()['pending_spell_id']}
            response = await client.post(url+'/'+endpoint, headers=owner_headers[caster.id], json=body)
            assert response.status_code == 200, response.text
        await reload()
        saved = deepcopy((session.game_state, first.spell_slots, second.spell_slots))
        assert (await client.post(url+'/'+endpoint, headers=owner_headers[caster.id], json=body)).json() == response.json()
        await reload()
        assert saved == (session.game_state, first.spell_slots, second.spell_slots)
        return endpoint, body

    await cast(first)
    await end_turn(first)
    endpoint, body = await cast(second)
    stronger, weaker = (first, second) if stronger_first else (second, first)
    enemy = session.game_state['enemies'][0]
    assert enemy['condition_durations']['blinded']['save_dc'] == stronger.derived['spell_save_dc']
    assert enemy['condition_durations']['blinded']['caster_id'] == stronger.id
    rows = _source_map(enemy)['blinded']
    assert [row['condition_clock']['duration']['save_dc'] for row in rows] == [
        first.derived['spell_save_dc'], second.derived['spell_save_dc']]
    weak_id = next(row['condition_instance_id'] for row in rows if row['caster_id'] == weaker.id)
    assert first.spell_slots['2nd'] == second.spell_slots['2nd'] == 1
    saved = deepcopy(session.game_state)
    public = await client.get(url, headers=headers)
    assert public.status_code == 200 and 'condition_instance_id' not in public.text
    await reload()
    assert session.game_state == saved
    await end_turn(second)
    roller = Mock(wraps=combat_repeat_save_service.roll_saving_throw)
    monkeypatch.setattr(combat_repeat_save_service, 'roll_saving_throw', roller)
    combat_server_dice(d20=[20], damage=[1])
    request = {'expected_turn_token': turn_token(combat)}
    response = await client.post(url+'/ai-turn', headers=headers, json=request)
    assert response.status_code == 200, response.text
    assert roller.call_count == 1
    assert roller.call_args.args[2] == stronger.derived['spell_save_dc']
    await reload()
    enemy = session.game_state['enemies'][0]
    assert [row['condition_instance_id'] for row in _source_map(enemy)['blinded']] == [weak_id]
    assert enemy['condition_durations']['blinded']['save_dc'] == weaker.derived['spell_save_dc']
    assert enemy['condition_durations']['blinded']['duration_rounds'] == 9
    saved = deepcopy((session.game_state, first.spell_slots, second.spell_slots, combat.turn_states))
    assert (await client.post(url+'/ai-turn', headers=headers, json=request)).status_code == 409
    assert (await client.post(url+'/'+endpoint, headers=guest_headers, json=body)).status_code == 200
    await reload()
    assert saved == (session.game_state, first.spell_slots, second.spell_slots, combat.turn_states)
    assert roller.call_count == 1 and decision.await_count == 1
