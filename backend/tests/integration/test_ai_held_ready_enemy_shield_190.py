"""A player-declared Ready resolves after a native AI-control handoff."""
import json
import os
from pathlib import Path
from uuid import uuid4

import pytest

from api.auth import create_token
from models import User
from services.gameplay_domain import controller_for, read_gameplay_state
from tests.integration.test_long_casting_counterspell import choice as spell_choice
from tests.integration.test_ready_enemy_weapon_shield_counters_189 import (
    assert_public, configure_ready, saved, summary,
    recorded_dice, shield_battle, spell_battle,  # noqa: F401
)


pytestmark = pytest.mark.integration


def capture(label, body, *, status=None, request=None):
    if directory := os.environ.get('C190_EVIDENCE_DIR'):
        path = Path(directory)
        path.mkdir(parents=True, exist_ok=True)
        (path / f'{label}.json').write_text(json.dumps({
            'status': status, 'request': request, 'body': body}, ensure_ascii=False, indent=2) + '\n',
            encoding='utf-8', newline='\n')


async def request(client, label, url, headers, payload=None, *, status=200):
    response = (await client.get(url, headers=headers) if payload is None else
                await client.post(url, headers=headers, json=payload))
    body = response.json()
    capture(label, body, status=response.status_code, request=payload)
    assert response.status_code == status, (label, response.status_code, body)
    if status == 200:
        assert_public(body)
    return body


@pytest.mark.parametrize('mode', ['counter', 'decline', 'automatic', 'enemy-counter-counter'])
async def test_held_ready_after_ai_handoff_uses_original_dash_and_auto_release(
        client, db_session, shield_battle, combat_turn_intent, recorded_dice, monkeypatch, mode):
    session, attacker, combat, headers, _, ally = shield_battle
    if directory := os.environ.get('C190_EVIDENCE_DIR'):
        monkeypatch.setenv('C189_EVIDENCE_DIR', directory)
    url, ai, declaration, decision = await configure_ready(client, db_session, shield_battle,
        combat_turn_intent, monkeypatch, mode)
    original = await saved(db_session, session, combat, attacker, ally)
    assert controller_for(session, attacker).kind == 'human'
    ready = original['turns'][attacker.id]['ready_action']
    assert ready['target_id'] == 'target' and ready['action_type'] == 'attack'
    assert original['turns'][attacker.id]['action_used'] and not original['turns'][attacker.id]['reaction_used']
    control = f'/game/sessions/{session.id}/characters/{attacker.id}/controller'
    changed = await request(client, f'{mode}-actual-handoff', control, headers, {'kind': 'ai', 'policy': 'assist'})
    assert changed['character_id'] == attacker.id and changed['controller']['kind'] == 'ai'
    handed = await saved(db_session, session, combat, attacker, ally)
    assert handed['turns'][attacker.id]['ready_action'] == ready
    assert handed['positions']['target'] == {'x': 8, 'y': 5}
    assert not handed['turns'][attacker.id]['reaction_used']
    assert controller_for(session, ally).kind == 'human'

    set_dice, rolls = recorded_dice
    set_dice(d20=[10], damage=[3])
    first = await request(client, f'{mode}-original-ai', url + '/ai-turn', headers, ai)
    assert decision.await_count == 1 and rolls == [(20, 10), (8, 3)]
    child = None
    if mode == 'automatic':
        assert not first.get('pending_movement') and not first.get('pending_counterspell')
        terminal = first
    else:
        assert first.get('pending_counterspell') and first['pending_movement'], first
        before = await saved(db_session, session, combat, attacker, ally)
        phase = summary(before, attacker, ally, rolls)
        capture(f'{mode}-waiting-paid-state', phase)
        assert phase == {'enemy_hp': 100, 'enemy_slots': {'1st': 0}, 'enemy_shield': False,
            'enemy_action_used': True, 'enemy_reaction_used': True, 'movement_used': 2, 'movement_max': 12,
            'position': {'x': 6, 'y': 5}, 'attacker_reaction_used': True, 'ally_reaction_used': False,
            'ally_slots': {'3rd': 1}, 'attacker_slots': {'1st': 3}, 'dice': [(20, 10), (8, 3)]}
        assert before['turn_index'] == 2
        (fallback,) = read_gameplay_state(session).adjudication.instant_counter_windows.values()
        assert [(frame.caster_id, frame.side, frame.spell_level) for frame in fallback.stack] == [('target', 'enemy', 1)]
        board = await request(client, f'{mode}-reload-waiting', url, headers)
        own = board['turn_states'][ally.id]['pending_spell_reaction']
        assert own['trigger'] == 'spell_cast' and own['caster_id'] == 'target' and own['spell_level'] == 1
        assert board['entities']['target']['hp_current'] == 100
        for index in range(2):
            assert await request(client, f'{mode}-waiting-ai-replay-{index + 1}', url + '/ai-turn', headers, ai) == first
        for label, altered in (
            ('wrong-ai-combat', {**ai, 'combat_id': str(uuid4())}),
            ('wrong-ai-token', {**ai, 'expected_turn_token': '90:2:target'}),
        ):
            await request(client, f'{mode}-{label}', url + '/ai-turn', headers, altered, status=409)
        counter = mode != 'decline'
        child = spell_choice(ally, combat, own, 'counterspell' if counter else 'decline',
                             **({'spell_slot_level': 3} if counter else {}))
        await request(client, f'{mode}-wrong-shield-id', url + '/reaction', headers,
                      {**child, 'target_id': str(uuid4())}, status=409)
        if mode == 'counter':
            stranger = User(id=str(uuid4()), username=f'c190-{uuid4().hex[:10]}', password_hash='unused')
            db_session.add(stranger)
            await db_session.commit()
            outsider = {'Authorization': f'Bearer {create_token(stranger.id, stranger.username)}'}
            await request(client, 'counter-outsider-ai-denied', url + '/ai-turn', outsider, ai, status=403)
            await request(client, 'counter-outsider-child-denied', url + '/reaction', outsider, child, status=403)
        assert await saved(db_session, session, combat, attacker, ally) == before
        assert decision.await_count == 1 and rolls == [(20, 10), (8, 3)]

        finished = await request(client, f'{mode}-actual-counter-child', url + '/reaction', headers, child)
        assert not finished.get('pending_counterspell') and not finished.get('pending_movement')
        assert finished['reaction_effect']['counterspelled'] == (mode == 'counter')
        terminal = await request(client, f'{mode}-first-terminal-ai', url + '/ai-turn', headers, ai)
    assert not terminal.get('pending_movement') and not terminal.get('pending_counterspell')
    (result,) = terminal['ready_action_results']
    blocked = mode != 'counter'
    roll = result['attack_result']
    assert roll['d20'] == 10 and roll['attack_total'] == 17 and roll['hit'] is (not blocked)
    assert roll['target_ac'] == (20 if blocked else 15)
    assert result['damage'] == (0 if blocked else 6)
    assert result['turn_state']['reaction_used'] and result['reaction_effect']['hit_blocked'] is blocked
    if not blocked:
        assert result['damage_roll']['rolls'] == [3] and result['damage_roll']['total'] == 6
    reached = await saved(db_session, session, combat, attacker, ally)
    opened = summary(reached, attacker, ally, rolls)
    capture(f'{mode}-summary', opened)
    assert opened == {'enemy_hp': 100 if blocked else 94, 'enemy_slots': {'1st': 0}, 'enemy_shield': blocked,
        'enemy_action_used': True, 'enemy_reaction_used': True, 'movement_used': 2, 'movement_max': 12,
        'position': {'x': 6, 'y': 5}, 'attacker_reaction_used': mode == 'enemy-counter-counter',
        'ally_reaction_used': mode in {'counter', 'enemy-counter-counter'},
        'ally_slots': {} if mode == 'automatic' else {'3rd': int(mode == 'decline')},
        'attacker_slots': {'1st': 3}, 'dice': [(20, 10), (8, 3)]}
    assert terminal['next_turn_index'] == reached['turn_index'] == (3 if mode == 'enemy-counter-counter' else 0)
    assert 'ready_action' not in reached['turns'][attacker.id]
    assert controller_for(session, attacker).kind == 'ai'
    assert not read_gameplay_state(session).adjudication.instant_counter_windows
    if mode == 'enemy-counter-counter':
        assert reached['game_state']['enemies'][1]['spell_slots'] == {'3rd': 0}
        (fee,) = [event for event in result['reaction_effect']['counterspell_events']
                  if event['kind'] == 'paid' and event['caster_id'] == 'backup']
        assert fee['slot_key'] == '3rd' and fee['slot_level'] == 3
        capture('enemy-counter-counter-backup-payment', fee)
    for index in range(2):
        assert await request(client, f'{mode}-terminal-ai-replay-{index + 1}', url + '/ai-turn', headers, ai) == terminal
        if child is not None:
            assert await request(client, f'{mode}-terminal-child-replay-{index + 1}', url + '/reaction', headers, child) == finished
    assert await saved(db_session, session, combat, attacker, ally) == reached
    assert decision.await_count == 1 and rolls == [(20, 10), (8, 3)]
