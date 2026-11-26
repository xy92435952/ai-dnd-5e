"""Native NPC Shield continues the same paid Ready weapon and AI Dash."""
from copy import deepcopy
import json
import os
from pathlib import Path
from uuid import uuid4

import pytest
from sqlalchemy import select

from api.auth import create_token
from models import GameLog, User
from services.character_control_service import set_character_control
from services.gameplay_domain import read_gameplay_state
from tests.integration.test_ai_enemy_movement import setup_enemy_move
from tests.integration.test_authoritative_combat_spells import spell_battle  # noqa: F401
from tests.integration.test_long_casting_counterspell import choice as spell_choice
from tests.integration.test_ready_trigger_choice import choice as ready_choice
from tests.integration.test_spell_hit_shield import shield_battle  # noqa: F401
from tests.integration.test_weapon_shield_counterspell_186 import recorded_dice  # noqa: F401


pytestmark = pytest.mark.integration


def capture(label, body, *, status=None, request=None):
    if directory := os.environ.get('C189_EVIDENCE_DIR'):
        path = Path(directory)
        path.mkdir(parents=True, exist_ok=True)
        (path / f'{label}.json').write_text(json.dumps({
            'status': status, 'request': request, 'body': body}, ensure_ascii=False, indent=2) + '\n',
            encoding='utf-8', newline='\n')


def assert_public(body):
    if isinstance(body, dict):
        private = {'pending_defense_cast', 'pending_snapshot', 'cast_state', 'instant_counter_windows',
                   'pending_movement_continuation', 'pending_movement_attack', 'ai_attack_continuation',
                   'pending_ready_enemy_weapon_shield', 'pending_enemy_ready_shield'}
        assert not private.intersection(body), sorted(private.intersection(body))
        for child in body.values():
            assert_public(child)
    elif isinstance(body, list):
        for child in body:
            assert_public(child)


async def request(client, label, url, headers, payload=None, *, status=200):
    response = (await client.get(url, headers=headers) if payload is None else
                await client.post(url, headers=headers, json=payload))
    body = response.json()
    capture(label, body, status=response.status_code, request=payload)
    assert response.status_code == status, (label, response.status_code, body)
    if status == 200:
        assert_public(body)
    return body


async def configure_ready(client, db, battle, combat_turn_intent, monkeypatch, mode):
    from services.dnd_rules import calc_derived

    session, attacker, combat, headers, _, ally = battle
    url, ai, decision = await setup_enemy_move(client, db, battle, combat_turn_intent, monkeypatch,
                                              'dash', ready=False)
    combat.current_turn_index = 0
    attacker.equipment = {'weapons': [{'name': 'Longsword', 'equipped': True}]}
    ally.char_class, ally.level = 'Wizard', 7
    ally.derived = calc_derived('Wizard', 7, ally.ability_scores)
    ally.known_spells = ally.prepared_spells = [] if mode == 'automatic' else ['Counterspell']
    ally.spell_slots = {} if mode == 'automatic' else {'3rd': 1}
    set_character_control(session, ally, user_id=session.user_id)
    enemies = deepcopy(session.game_state['enemies'])
    wizard = enemies[0]
    wizard.update(char_class='Wizard', level=5, equipment={}, class_resources={}, known_spells=['Shield'],
                  prepared_spells=['Shield'], spell_slots={'1st': 1})
    wizard['derived']['ac'] = 15
    session.game_state = {**session.game_state, 'enemies': enemies}
    combat.entity_positions = {**combat.entity_positions, ally.id: {'x': 6, 'y': 6}}
    if mode == 'enemy-counter-counter':
        backup = enemies[1]
        backup.update(char_class='Wizard', level=7, known_spells=['Counterspell'],
                      prepared_spells=['Counterspell'], spell_slots={'3rd': 1}, conditions=[],
                      equipment={}, class_resources={})
        combat.entity_positions = {**combat.entity_positions, backup['id']: {'x': 7, 'y': 7}}
        combat.turn_order = [*combat.turn_order, {'character_id': backup['id'], 'name': backup['name'],
                                                 'is_enemy': True}]
    await db.commit()
    declaration = {'entity_id': attacker.id, 'action_type': 'attack', 'target_id': wizard['id'],
        'trigger': 'target_moves', 'combat_id': combat.id, 'expected_turn_token': f'1:0:{attacker.id}',
        'request_id': str(uuid4())}
    declared = await request(client, f'{mode}-ready-declaration', url + '/ready-action', headers, declaration)
    assert declared['turn_state']['action_used'] and not declared['turn_state']['reaction_used']
    for index in range(2):
        ended = await request(client, f'{mode}-end-friendly-turn-{index + 1}', url + '/end-turn', headers,
                              await combat_turn_intent(session.id))
        assert ended['next_turn_index'] == index + 1
    await db.refresh(combat)
    assert combat.turn_order[combat.current_turn_index]['character_id'] == 'target'
    assert combat.entity_positions['target'] == {'x': 8, 'y': 5}
    return url, {**ai, 'combat_id': combat.id}, declaration, decision


async def saved(db, session, combat, attacker, ally):
    for record in (session, combat, attacker, ally):
        await db.refresh(record)
    logs = (await db.scalars(select(GameLog.id).where(GameLog.session_id == session.id))).all()
    return deepcopy({'enemy': session.game_state['enemies'][0], 'game_state': session.game_state,
        'combat_revision': session.combat_revision, 'turns': combat.turn_states, 'positions': combat.entity_positions,
        'ally_slots': ally.spell_slots, 'attacker_slots': attacker.spell_slots, 'logs': sorted(logs),
        'turn_order': combat.turn_order, 'turn_index': combat.current_turn_index})


def summary(state, attacker, ally, rolls):
    enemy_turn = state['turns']['target']
    return {'enemy_hp': state['enemy']['hp_current'], 'enemy_slots': state['enemy']['spell_slots'],
        'enemy_shield': 'shield_spell' in state['enemy']['conditions'], 'enemy_action_used': enemy_turn['action_used'],
        'enemy_reaction_used': bool(enemy_turn['reaction_used']), 'movement_used': enemy_turn['movement_used'],
        'movement_max': enemy_turn['movement_max'], 'position': state['positions']['target'],
        'attacker_reaction_used': bool(state['turns'][attacker.id]['reaction_used']),
        'ally_reaction_used': bool(state['turns'][ally.id]['reaction_used']),
        'ally_slots': state['ally_slots'], 'attacker_slots': state['attacker_slots'], 'dice': list(rolls)}


@pytest.mark.parametrize('mode', ['counter', 'decline', 'automatic', 'enemy-counter-counter'])
async def test_enemy_shield_on_readied_weapon_finishes_original_dash_and_replays(
        client, db_session, shield_battle, combat_turn_intent, recorded_dice, monkeypatch, mode):
    session, attacker, combat, headers, _, ally = shield_battle
    url, ai, declaration, decision = await configure_ready(client, db_session, shield_battle,
        combat_turn_intent, monkeypatch, mode)
    set_dice, rolls = recorded_dice
    set_dice(d20=[10], damage=[3])
    first = await request(client, f'{mode}-original-ai-dash', url + '/ai-turn', headers, ai)
    assert first['pending_movement'] and first['reaction_prompt']['trigger'] == 'readied_attack'
    assert first['reaction_prompt']['target_id'] == 'target' and first['ready_action_results'][0]['awaiting_attack']
    assert decision.await_count == 1 and not rolls
    release = ready_choice(attacker, combat, first['reaction_prompt'])
    before = await saved(db_session, session, combat, attacker, ally)
    assert before['enemy']['hp_current'] == 100 and before['enemy']['spell_slots'] == {'1st': 1}
    assert before['turns']['target']['action_used'] and not before['turns'][attacker.id]['reaction_used']
    await request(client, f'{mode}-forged-ready-release', url + '/reaction', headers,
                  {**release, 'pending_reaction_id': str(uuid4())}, status=409)
    assert await saved(db_session, session, combat, attacker, ally) == before

    staged = await request(client, f'{mode}-original-ready-release', url + '/reaction', headers, release)
    if mode == 'automatic':
        assert not staged.get('pending_counterspell') and not staged.get('pending_movement')
        child = None
    else:
        assert staged.get('pending_counterspell') and staged['pending_movement'], staged
        paid = await saved(db_session, session, combat, attacker, ally)
        phase = summary(paid, attacker, ally, rolls)
        capture(f'{mode}-waiting-paid-state', phase)
        assert phase['enemy_hp'] == 100 and phase['enemy_slots'] == {'1st': 0} and not phase['enemy_shield']
        assert phase['enemy_reaction_used'] and phase['attacker_reaction_used'] and phase['enemy_action_used']
        assert not phase['ally_reaction_used'] and phase['ally_slots'] == {'3rd': 1}
        assert phase['position'] == before['positions']['target'] and phase['movement_used'] == before['turns']['target']['movement_used']
        assert phase['movement_max'] == 12 and rolls == [(20, 10), (8, 3)]
        (window,) = read_gameplay_state(session).adjudication.instant_counter_windows.values()
        assert [(frame.caster_id, frame.side, frame.spell_level) for frame in window.stack] == [('target', 'enemy', 1)]
        board = await request(client, f'{mode}-resume-board', url, headers)
        prompt = board['turn_states'][ally.id]['pending_spell_reaction']
        assert prompt['trigger'] == 'spell_cast' and prompt['caster_id'] == 'target' and prompt['spell_level'] == 1
        assert board['entities']['target']['hp_current'] == 100
        waiting_ai = await request(client, f'{mode}-waiting-ai-replay', url + '/ai-turn', headers, ai)
        assert waiting_ai['pending_movement'] and waiting_ai['pending_counterspell']
        assert waiting_ai['reaction_prompt']['pending_reaction_id'] == prompt['pending_reaction_id']
        assert await request(client, f'{mode}-waiting-ai-repeat', url + '/ai-turn', headers, ai) == waiting_ai
        await request(client, f'{mode}-wrong-ai-combat', url + '/ai-turn', headers,
                      {**ai, 'combat_id': str(uuid4())}, status=409)
        await request(client, f'{mode}-wrong-ai-turn', url + '/ai-turn', headers,
                      {**ai, 'expected_turn_token': '90:2:target'}, status=409)
        assert await saved(db_session, session, combat, attacker, ally) == paid
        cast_counterspell = mode != 'decline'
        child = spell_choice(ally, combat, prompt, 'counterspell' if cast_counterspell else 'decline',
                            **({'spell_slot_level': 3} if cast_counterspell else {}))
        await request(client, f'{mode}-incorrect-counter-target', url + '/reaction', headers,
                      {**child, 'target_id': str(uuid4())}, status=409)
        if mode == 'counter':
            outsider = User(id=str(uuid4()), username=f'c189-{uuid4().hex[:10]}', password_hash='unused')
            db_session.add(outsider)
            await db_session.commit()
            auth = {'Authorization': f'Bearer {create_token(outsider.id, outsider.username)}'}
            await request(client, 'counter-outsider-forbidden', url + '/reaction', auth, child, status=403)
        replay = await request(client, f'{mode}-release-waiting-replay', url + '/reaction', headers, release)
        assert replay == staged
        assert await saved(db_session, session, combat, attacker, ally) == paid and rolls == [(20, 10), (8, 3)]
        done = await request(client, f'{mode}-original-counter-child', url + '/reaction', headers, child)
        assert not done.get('pending_movement') and not done.get('pending_counterspell')
        assert done['reaction_effect']['counterspelled'] is (mode == 'counter')

    terminal = await request(client, f'{mode}-terminal-original-ai', url + '/ai-turn', headers, ai)
    (ready,) = terminal['ready_action_results']
    blocked = mode != 'counter'
    roll = ready['attack_result']
    assert roll['d20'] == 10 and roll['attack_total'] == 17 and roll['hit'] is (not blocked)
    assert roll['target_ac'] == (20 if blocked else 15)
    assert ready['damage'] == (0 if blocked else 6)
    assert ready['turn_state']['reaction_used']
    if not blocked:
        assert ready['damage_roll']['rolls'] == [3] and ready['damage_roll']['total'] == 6
    final = await saved(db_session, session, combat, attacker, ally)
    outcome = summary(final, attacker, ally, rolls)
    capture(f'{mode}-summary', outcome)
    assert outcome == {'enemy_hp': 100 if blocked else 94, 'enemy_slots': {'1st': 0},
        'enemy_shield': blocked, 'enemy_action_used': True, 'enemy_reaction_used': True,
        'movement_used': 2, 'movement_max': 12, 'position': {'x': 6, 'y': 5},
        'attacker_reaction_used': mode == 'enemy-counter-counter',
        'ally_reaction_used': mode in {'counter', 'enemy-counter-counter'},
        'ally_slots': {} if mode == 'automatic' else {'3rd': int(mode == 'decline')}, 'attacker_slots': {'1st': 3},
        'dice': [(20, 10), (8, 3)]}
    assert terminal['next_turn_index'] == final['turn_index'] == (3 if mode == 'enemy-counter-counter' else 0)
    if mode == 'enemy-counter-counter':
        assert final['game_state']['enemies'][1]['spell_slots'] == {'3rd': 0}
        assert not final['turns']['backup']['reaction_used']
        backup_payments = [event for event in done['reaction_effect']['counterspell_events']
                           if event['caster_id'] == 'backup' and event['kind'] == 'paid']
        (payment,) = backup_payments
        assert payment['slot_key'] == '3rd' and payment['slot_level'] == 3
        capture('enemy-counter-counter-backup', {'slots': final['game_state']['enemies'][1]['spell_slots'],
            'new_turn_reaction_used': final['turns']['backup']['reaction_used'], 'payment': payment})
    assert not read_gameplay_state(session).adjudication.instant_counter_windows
    assert decision.await_count == 1
    for item, command in [('release', release), *([('counter', child)] if child else [])]:
        recovered = await request(client, f'{mode}-terminal-{item}-replay', url + '/reaction', headers, command)
        assert not recovered.get('pending_movement') and not recovered.get('pending_counterspell')
        assert await request(client, f'{mode}-terminal-{item}-repeat', url + '/reaction', headers, command) == recovered
    assert await request(client, f'{mode}-terminal-ai-repeat', url + '/ai-turn', headers, ai) == terminal
    assert await saved(db_session, session, combat, attacker, ally) == final and rolls == [(20, 10), (8, 3)]
