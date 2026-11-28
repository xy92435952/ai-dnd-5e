"""Native HTTP acceptance of Slow's paid two-turn spellcasting."""
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from sqlalchemy import select

from api.auth import create_token
from models import GameLog, SessionMember, User
from services.combat_death_save_service import turn_token
from tests.integration.test_authoritative_combat_spells import spell_battle  # noqa: F401
from tests.integration.test_slow_turn_budget_380 import slowed_fighter  # noqa: F401


pytestmark = [pytest.mark.integration, pytest.mark.parametrize('slowed_fighter', ['knight'], indirect=True)]


async def finish_turn(client, url, headers, combat, db, endpoint):
    result = await client.post(f'{url}/{endpoint}', headers=headers, json={
        'combat_id': combat.id, 'expected_turn_token': turn_token(combat), 'request_id': str(uuid4()),
    })
    assert result.status_code == 200, result.text
    await db.refresh(combat)
    return result.json()


@pytest.mark.parametrize('mode', ['immediate', 'complete', 'expire', 'ray', 'direct', 'counter', 'multiplayer'])
async def test_slow_action_cast_preserves_original_payment(client, db_session, slowed_fighter,
        combat_server_dice, monkeypatch, sample_user, mode):
    session, hero, combat, headers, url, base = slowed_fighter
    ray = mode == 'ray'
    spell, level, slot = ('Scorching Ray', 2, '2nd') if ray else ('Magic Missile', 1, '1st')
    narrate = AsyncMock(return_value=None)
    monkeypatch.setattr('api.combat.spell_rolls.narrate_action', narrate)
    combat_server_dice(d20=[10 if mode == 'immediate' else 11, 20, 15, 15, 15], damage=[3])
    if mode == 'multiplayer':
        guest = User(id=str(uuid4()), username='slow-spell-observer', password_hash='unused')
        session.is_multiplayer, session.host_user_id = True, sample_user.id
        db_session.add_all([guest, SessionMember(session_id=session.id, user_id=sample_user.id, character_id=hero.id,
            role='host'), SessionMember(session_id=session.id, user_id=guest.id, role='spectator')])
        guest_headers = {'Authorization': f'Bearer {create_token(guest.id, guest.username)}'}
        await db_session.commit()
    if mode == 'counter':
        enemies = [{**session.game_state['enemies'][0], 'known_spells': ['Counterspell'],
            'prepared_spells': ['Counterspell'], 'spell_slots': {'3rd': 1}}]
        session.game_state = {**session.game_state, 'enemies': enemies}
        enemy_state = {**combat.turn_states.get('target', {}), 'reaction_used': False}
        combat.turn_states = {**combat.turn_states, 'target': enemy_state}
        await db_session.commit()
    body = {'combat_id': combat.id, 'caster_id': hero.id, 'expected_turn_token': base['expected_turn_token'],
        'request_id': str(uuid4()), 'spell_name': spell, 'spell_level': level, 'target_id': 'target'}
    original_route = '/spell' if mode == 'direct' else '/spell-confirm'
    if mode == 'direct':
        original = body
    else:
        prepared = await client.post(url + '/spell-roll', headers=headers, json=body)
        assert prepared.status_code == 200, prepared.text
        original = {'pending_spell_id': prepared.json()['pending_spell_id']}
    declared = await client.post(url + original_route, headers=headers, json=original)
    assert declared.status_code == 200, declared.text
    await db_session.refresh(hero)
    await db_session.refresh(combat)
    await db_session.refresh(session)
    assert hero.spell_slots[slot] == 1
    assert combat.turn_states[hero.id]['action_used']
    assert not combat.turn_states[hero.id].get('pending_spell')
    assert (await client.post(url + original_route, headers=headers, json=original)).json() == declared.json()
    if mode == 'counter':
        assert declared.json()['dice_detail']['counterspelled']
        assert session.game_state['enemies'][0]['spell_slots']['3rd'] == 0
        assert session.game_state['enemies'][0]['hp_current'] == 100
        assert not combat.turn_states[hero.id].get('_slow_delayed_spell')
    elif mode == 'immediate':
        assert declared.json()['damage'] == 12
        assert not declared.json()['dice_detail'].get('slow_spell_delayed')
        assert session.game_state['enemies'][0]['hp_current'] == 88
    else:
        assert declared.json()['dice_detail'] == {'slow_spell_delayed': True, 'slow_spell_roll': 11}, declared.text
        assert session.game_state['enemies'][0]['hp_current'] == 100
        assert narrate.await_count == 0
        waiting = await client.get(url, headers=headers)
        assert waiting.status_code == 200, waiting.text
        row, = waiting.json()['turn_states'][hero.id]['slow_spell_completions']
        assert '_slow_delayed_spell' not in waiting.text and '_slow_delayed_spell' not in declared.text
        assert row['available'] is False
        confirmation = {'pending_spell_id': row['pending_spell_id']}
        assert confirmation != original
        if mode == 'multiplayer':
            other = await client.get(url, headers=guest_headers)
            assert other.status_code == 200, other.text
            assert row['pending_spell_id'] not in other.text
            forbidden = await client.post(url + '/spell-confirm', headers=guest_headers, json=confirmation)
            assert forbidden.status_code == 403, forbidden.text
        too_soon = await client.post(url + '/spell-confirm', headers=headers, json=confirmation)
        assert too_soon.status_code == 409, too_soon.text

        monkeypatch.setattr('services.ai_combat_agent.get_ai_decision',
            AsyncMock(return_value={'action_type': 'end_turn', '_planned': True}))
        await finish_turn(client, url, headers, combat, db_session, 'end-turn')
        await db_session.refresh(hero)
        assert 'slowed' not in hero.conditions
        await finish_turn(client, url, headers, combat, db_session, 'ai-turn')
        ready = await client.get(url, headers=headers)
        assert ready.json()['turn_states'][hero.id]['slow_spell_completions'] == [{**row, 'available': True}]
        if mode == 'expire':
            dodge = await client.post(url + '/action', headers=headers, json={
                'combat_id': combat.id, 'expected_turn_token': turn_token(combat),
                'entity_id': hero.id, 'request_id': str(uuid4()), 'action_text': 'dodge',
            })
            assert dodge.status_code == 200, dodge.text
            no_action = await client.post(url + '/spell-confirm', headers=headers, json=confirmation)
            assert no_action.status_code == 400, no_action.text
            await finish_turn(client, url, headers, combat, db_session, 'end-turn')
            await finish_turn(client, url, headers, combat, db_session, 'ai-turn')
            expired = await client.post(url + '/spell-confirm', headers=headers, json=confirmation)
            assert expired.status_code == 404, expired.text
            await db_session.refresh(session)
            assert session.game_state['enemies'][0]['hp_current'] == 100
        else:
            final = await client.post(url + '/spell-confirm', headers=headers, json=confirmation)
            assert final.status_code == 200 and not final.json().get('cancelled'), final.text
            if ray:
                assert len(final.json()['dice_detail']['rays']) == 3
                assert final.json()['damage'] == 18
            else:
                assert final.json()['damage'] == 12
            assert final.json()['turn_state']['action_used']
            assert (await client.post(url + '/spell-confirm', headers=headers, json=confirmation)).json() == final.json()
        await db_session.refresh(hero)
        assert hero.spell_slots[slot] == 1
        assert (await client.post(url + original_route, headers=headers, json=original)).json() == declared.json()

    logs = (await db_session.scalars(select(GameLog).where(GameLog.session_id == session.id))).all()
    rolls = [log.dice_result['total'] for log in logs if (log.dice_result or {}).get('slow_spell_delay_check')]
    assert rolls == ([10] if mode == 'immediate' else [11])
