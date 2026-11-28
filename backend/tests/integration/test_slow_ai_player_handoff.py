"""A player can spend their own action on a spell previously declared under AI control."""
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from sqlalchemy import select

from api.auth import create_token
from models import GameLog, SessionMember, User
from services.dnd_rules import calc_derived
from tests.integration.test_authoritative_combat_spells import spell_battle  # noqa: F401
from tests.integration.test_long_casting_counterspell import choice, prompt, react
from tests.integration.test_slow_ai_spell_delay import post, turn
from tests.integration.test_slow_turn_budget_380 import slowed_fighter  # noqa: F401

pytestmark = pytest.mark.integration


@pytest.mark.parametrize('slowed_fighter', ['knight'], indirect=True)
@pytest.mark.parametrize('defense', ['none', 'decline', 'counterspell', 'return-ai'])
@pytest.mark.parametrize('retarget', [False, True])
async def test_player_finishes_the_ai_cast_and_keeps_the_remaining_turn(
        client, db_session, slowed_fighter, combat_server_dice, monkeypatch, sample_user, defense, retarget):
    session, caster, combat, headers, url, _ = slowed_fighter
    caster.char_class, caster.subclass = 'Wizard', None
    caster.derived = calc_derived('Wizard', caster.level, caster.ability_scores)
    caster.known_spells = caster.prepared_spells = ['Magic Missile', 'Counterspell']
    caster.spell_slots = {'1st': 2, '3rd': 1}
    enemies = list(session.game_state['enemies'])
    target_id = 'target'
    split = retarget and defense == 'return-ai'
    if retarget:
        target_id = 'substitute'
        enemies.append({'id': target_id, 'name': 'New recipient', 'hp_current': 100,
            'derived': {'hp_max': 100, 'ac': 10}})
        combat.entity_positions = {caster.id: {'x': 5, 'y': 5}, 'target': {'x': 7, 'y': 5},
            target_id: {'x': 4, 'y': 7}}
        if split:
            enemies.append({'id': 'scatter', 'name': 'Other recipient', 'hp_current': 100,
                'derived': {'hp_max': 100, 'ac': 10}})
            combat.entity_positions = {**combat.entity_positions, 'scatter': {'x': 3, 'y': 8}}
    if defense in {'decline', 'counterspell'}:
        enemies[-1] = {**enemies[-1], 'known_spells': ['Shield'],
            'prepared_spells': ['Shield'], 'spell_slots': {'1st': 1}}
    session.game_state = {**session.game_state, 'enemies': enemies}
    observer = User(id=str(uuid4()), username=f'slow-observer-{defense}', password_hash='unused')
    session.is_multiplayer, session.host_user_id = True, sample_user.id
    db_session.add_all([observer,
        SessionMember(session_id=session.id, user_id=sample_user.id, character_id=caster.id, role='host'),
        SessionMember(session_id=session.id, user_id=observer.id, role='spectator')])
    await db_session.commit()
    observer_headers = {'Authorization': f'Bearer {create_token(observer.id, observer.username)}'}
    decide = AsyncMock(return_value={'action_type': 'spell', 'action_name': 'Magic Missile',
        'spell_level': 1, 'target_id': 'target', '_planned': True})
    monkeypatch.setattr('services.ai_combat_agent.get_ai_decision', decide)
    monkeypatch.setattr('api.combat.ai_turn_spell.narrate_action', AsyncMock(return_value=None))
    combat_server_dice(d20=[11, 20, 20], damage=[3])
    controller_url = f'/game/sessions/{session.id}/characters/{caster.id}'
    await post(client, controller_url, headers, 'controller', {'kind': 'ai', 'policy': 'automatic'})
    original = turn(combat)
    cast = await post(client, url, headers, 'ai-turn', original)
    assert cast['spell_result']['dice']['slow_spell_delayed']
    await post(client, controller_url, headers, 'controller', {'kind': 'human'})
    await db_session.refresh(combat)
    awaiting = (await client.get(url, headers=headers)).json()['turn_states'][caster.id]['slow_spell_completions']
    assert len(awaiting) == 1 and not awaiting[0]['available']
    completion = {'pending_spell_id': awaiting[0]['pending_spell_id']}
    decide.return_value = {'action_type': 'end_turn', '_planned': True}
    await post(client, url, headers, 'ai-turn', turn(combat))
    await db_session.refresh(combat)
    expected_turn = turn(combat)
    if retarget:
        combat.grid_data = {'6_5': 'wall'}
        combat.turn_order = [*combat.turn_order,
            {'character_id': target_id, 'name': 'New recipient', 'is_enemy': True}]
        await db_session.commit()
    ready = (await client.get(url, headers=headers)).json()['turn_states'][caster.id]['slow_spell_completions']
    assert ready == [{**awaiting[0], 'available': True}]
    onlooker = await client.get(url, headers=observer_headers)
    assert completion['pending_spell_id'] not in onlooker.text
    selected = [target_id, 'scatter', target_id] if split else [target_id]
    explicit = {**completion, 'completion_target_ids': selected} if retarget else completion
    forbidden = await client.post(url + '/spell-confirm', headers=observer_headers, json=explicit)
    assert forbidden.status_code == 403, forbidden.text

    if retarget:
        blocked = await client.post(url + '/spell-confirm', headers=headers, json=completion)
        assert blocked.status_code == 400, (blocked.status_code, blocked.json().get('damage'))
        await db_session.refresh(combat)
        await db_session.refresh(caster)
        assert not combat.turn_states[caster.id]['action_used']
        assert caster.spell_slots == {'1st': 1, '3rd': 1}
        assert ready[0]['target_ids'] == ['target']
        assert ready[0]['target_allocation'] == {'kind': 'missile', 'targets': ['target'] * 3}
    answer = await post(client, url, headers, 'spell-confirm', explicit)
    if retarget:
        conflict = await client.post(url + '/spell-confirm', headers=headers, json=completion)
        assert conflict.status_code == 409, conflict.text
    completion = explicit
    if defense in {'decline', 'counterspell'}:
        assert answer['action'] == 'reaction_prompt' and answer['pending_counterspell'], answer
        assert 'ai_spell_continuation' not in (answer.get('turn_state') or {})
        own_turn_state = (await client.get(url, headers=headers)).json()['turn_states'][caster.id]
        assert own_turn_state['pending_spell']['pending_spell_id'] == completion['pending_spell_id']
        assert 'ai_spell_continuation' not in own_turn_state
        assert await post(client, url, headers, 'spell-confirm', completion) == answer
        pending = await prompt(client, session, caster, headers)
        if retarget:
            assert pending['caster_id'] == target_id
        intent = choice(caster, combat, pending, defense)
        settled = await react(client, session, headers, intent)
        assert settled.get('pending_spell_id') == completion['pending_spell_id']
        assert (await react(client, session, headers, intent)) == settled
        answer = await post(client, url, headers, 'spell-confirm', completion)
    damage = 0 if defense == 'decline' else 12
    assert answer['action'] == 'spell' and answer['damage'] == damage, answer
    assert answer['log_id'] and answer['turn_state']['action_used']
    assert await post(client, url, headers, 'spell-confirm', completion) == answer
    assert await post(client, url, headers, 'ai-turn', original) == cast
    await db_session.refresh(combat)
    await db_session.refresh(caster)
    await db_session.refresh(session)
    assert turn(combat) == expected_turn
    assert caster.spell_slots == {'1st': 1, '3rd': int(defense != 'counterspell')}
    health = {entry['id']: entry['hp_current'] for entry in session.game_state['enemies']}
    expected_health = {'target': 100, target_id: 100 - damage} if retarget else {'target': 100 - damage}
    if split:
        expected_health.update(substitute=92, scatter=96)
        assert [dart['target_id'] for dart in answer['dice_detail']['missiles']] == selected
    assert health == expected_health
    blocked = await client.post(url + '/action', headers=headers, json={**turn(combat),
        'entity_id': caster.id, 'request_id': str(uuid4()), 'action_text': 'dodge'})
    assert blocked.status_code == 400, blocked.text
    moved = await post(client, url, headers, 'move', {**turn(combat), 'entity_id': caster.id,
        'request_id': str(uuid4()), 'to_x': 4, 'to_y': 5})
    assert moved['entity_positions'][caster.id]['x'] == 4
    await db_session.refresh(combat)
    assert turn(combat) == expected_turn
    if defense == 'return-ai':
        await post(client, controller_url, headers, 'controller', {'kind': 'ai', 'policy': 'automatic'})
        await post(client, url, headers, 'ai-turn', expected_turn)
        await db_session.refresh(combat)
        assert turn(combat) != expected_turn
        assert await post(client, url, headers, 'spell-confirm', completion) == answer
        assert decide.await_count == 3
    else:
        await post(client, url, headers, 'end-turn', {**turn(combat), 'request_id': str(uuid4())})
        assert decide.await_count == 2
    logs = (await db_session.scalars(select(GameLog).where(GameLog.session_id == session.id))).all()
    assert [log.dice_result['total'] for log in logs if (log.dice_result or {}).get('slow_spell_delay_check')] == [11]
