"""Native ordinary enemy Dash binds its opportunity attack and paid Shield."""
from copy import deepcopy
import os
from uuid import uuid4

import pytest

from api.auth import create_token
from api.combat.schemas import MoveRequest, ReactionRequest
from models import User
from services.character_control_service import is_ai_controlled, set_character_control
from services.combat_command_service import combat_command_fingerprint, combat_receipt
from services.combat_evasive_service import move_command_payload
from services.combat_movement_frame_service import movement_frame
from services.combat_movement_precision_service import FRAME
from services.combat_reaction_command_service import reaction_command_payload
from services.combat_turn_state_service import save_turn_state
from services.dnd_rules import calc_derived
from services.enemy_shield_service import enemy_shield_payment_choice
from services.gameplay_domain import read_gameplay_state, write_gameplay_state
from tests.integration.test_authoritative_combat_spells import spell_battle  # noqa: F401
from tests.integration.test_long_casting_counterspell import choice as counter_choice
from tests.integration.test_opportunity_precision import choice as accept_choice, prepare
from tests.integration.test_ready_enemy_weapon_shield_counters_189 import capture, request, saved
from tests.integration.test_spell_hit_shield import shield_battle  # noqa: F401
from tests.integration.test_weapon_shield_counterspell_186 import recorded_dice  # noqa: F401


pytestmark = pytest.mark.integration


def route_facts(state, actor, observer, rolls):
    mover = state['turns']['target']
    return {'hp': state['enemy']['hp_current'], 'enemy_slots': state['enemy']['spell_slots'],
        'enemy_shield': 'shield_spell' in state['enemy']['conditions'], 'enemy_reaction_used': mover['reaction_used'],
        'position': state['positions']['target'], 'movement_used': mover['movement_used'], 'movement_max': mover['movement_max'],
        'enemy_action_used': mover['action_used'], 'actor_reaction_used': state['turns'][actor.id]['reaction_used'],
        'observer_slots': state['ally_slots'], 'observer_reaction_used': bool(state['turns'].get(observer.id, {}).get('reaction_used')),
        'dice': rolls.copy(), 'turn_index': state['turn_index']}


@pytest.mark.parametrize('controller,outcome', [
    ('human', 'decline'), ('human', 'counterspell'), ('human', 'exhausted'),
    ('ai', 'decline'), ('ai', 'counterspell'),
])
async def test_enemy_dash_opportunity_shield_preserves_original_roll_and_sentinel(
        client, db_session, shield_battle, combat_turn_intent, recorded_dice, monkeypatch, controller, outcome):
    _, _, _, _, _, observer = shield_battle
    can_shield = outcome != 'exhausted'
    blocked = outcome == 'decline'
    countered = outcome == 'counterspell'
    label = f'oa-{controller}-{outcome}'
    if directory := os.environ.get('C201_EVIDENCE_DIR'):
        monkeypatch.setenv('C189_EVIDENCE_DIR', directory)
    session, actor, combat, headers, url, original, plan = await prepare(
        client, db_session, shield_battle, combat_turn_intent, monkeypatch, primary=True, level=5)
    actor.class_resources = {}
    actor.feats = [{'name': 'Sentinel', 'effects': {'sentinel': True}}]
    observer.char_class, observer.subclass, observer.level = 'Wizard', None, 5
    observer.derived = calc_derived('Wizard', 5, observer.ability_scores)
    observer.known_spells = observer.prepared_spells = ['Counterspell']
    observer.equipment, observer.spell_slots = {}, {'3rd': 1}
    set_character_control(session, observer, user_id=session.user_id)
    enemies = deepcopy(session.game_state['enemies'])
    target = enemies[0]
    target.update(name='Moving Shield wizard', char_class='Wizard', level=5, equipment={}, class_resources={},
        known_spells=['Shield'], prepared_spells=['Shield'], spell_slots={'1st': int(can_shield)})
    target['derived']['ac'] = 15
    session.game_state = {**session.game_state, 'enemies': enemies}
    await db_session.commit()
    if controller == 'ai':
        handed = await request(client, f'{label}-controller', f'/game/sessions/{session.id}/characters/{actor.id}/controller',
            headers, {'kind': 'ai', 'policy': 'assist'})
        assert handed['controller']['kind'] == 'ai'
        await db_session.refresh(session)
        assert is_ai_controlled(session, actor) and not is_ai_controlled(session, observer)

    original = {**original, 'combat_id': combat.id}
    assert original['expected_turn_token'] == '1:2:target'
    set_dice, rolls = recorded_dice
    set_dice(d20=[10], damage=[3])
    initial = await saved(db_session, session, combat, actor, observer)
    assert initial['positions']['target'] == {'x': 8, 'y': 5} and initial['enemy']['hp_current'] == 100
    assert initial['ally_slots'] == {'3rd': 1} and not rolls
    assert enemy_shield_payment_choice(session, combat, initial['enemy'],
        {'d20': 10, 'hit': True, 'target_ac': 15, 'attack_total': 16}) == (('1st', 1) if can_shield else None)
    opening = await request(client, f'{label}-original-ai-dash', url+'/ai-turn', headers, original)
    stage, accept = opening, None
    if controller == 'human':
        first = await saved(db_session, session, combat, actor, observer)
        prompt = opening['reaction_prompt']
        assert opening['pending_movement'] and prompt['trigger'] == 'opportunity_attack_offer'
        assert prompt['reactor_character_id'] == actor.id and prompt['target_id'] == 'target'
        assert first['positions']['target'] == {'x': 7, 'y': 5} and first['turns']['target']['movement_used'] == 1
        assert first['turns']['target']['action_used'] and not first['turns'][actor.id]['reaction_used']
        assert first['enemy']['hp_current'] == 100 and not rolls and plan.await_count == 1
        accept = accept_choice(actor, combat, prompt, 'opportunity_attack')
        await request(client, f'{label}-false-opportunity-id', url+'/reaction', headers,
                      {**accept, 'pending_reaction_id': str(uuid4())}, status=409)
        assert await saved(db_session, session, combat, actor, observer) == first and not rolls
        stage = await request(client, f'{label}-original-opportunity-accept', url+'/reaction', headers, accept)

    paused = await saved(db_session, session, combat, actor, observer)
    phase = route_facts(paused, actor, observer, rolls)
    capture(f'{label}-observed', {**phase, 'pending_counterspell': stage.get('pending_counterspell'),
            'pending_movement': stage.get('pending_movement'), 'plan_calls': plan.await_count})
    assert plan.await_count == 1
    original_dice = [(20, 10), (8, 3)]
    child = None
    if can_shield:
        assert stage.get('pending_counterspell') and stage.get('pending_movement'), phase
        assert stage['pending_defense'] and not stage.get('pending_damage')
        assert phase == {'hp': 100, 'enemy_slots': {'1st': 0}, 'enemy_shield': False, 'enemy_reaction_used': True,
            'position': {'x': 7, 'y': 5}, 'movement_used': 1, 'movement_max': 12, 'enemy_action_used': True,
            'actor_reaction_used': True, 'observer_slots': {'3rd': 1}, 'observer_reaction_used': False,
            'dice': original_dice, 'turn_index': 2}
        stored_hit = paused['turns'][actor.id][FRAME]
        assert stored_hit['source'] == 'opportunity' and stored_hit['movement_owner_id'] == 'target'
        assert stored_hit['target_position'] == {'x': 7, 'y': 5}
        attack = stored_hit['attack_roll']
        assert (attack['d20'],attack['attack_total'],attack['target_ac']) == (10,16,15) and attack['hit']
        assert stored_hit['rolled_attack']['damage_roll']['rolls'] == [3] and stored_hit['rolled_attack']['damage'] == 6
        route = movement_frame(combat, 'target', 0)
        request_move = MoveRequest(**route['request'])
        assert route['phase'] == 'opportunity' and request_move.entity_id == 'target'
        assert request_move.request_id == paused['turns']['target']['ai_attack_continuation']['movement']['request_id']
        assert request_move.expected_turn_token == original['expected_turn_token']
        window, = read_gameplay_state(session).adjudication.instant_counter_windows.values()
        assert window.caster_id == 'target' and window.cast_state['parent_frame'] == stored_hit
        assert window.cast_state['movement_owner_id'] == 'target'
        assert [(row.caster_id,row.side,row.spell_level) for row in window.stack] == [('target','enemy',1)]

        move_key = f'move:{request_move.request_id}'
        ai_origin = f"ai-enemy-opportunity-shield-origin:{combat.id}:{original['expected_turn_token']}"
        origins = [(move_key, 'target', move_command_payload(request_move)), (ai_origin, 'target', original)]
        if accept:
            origins.append((f"reaction:{accept['pending_reaction_id']}", actor.id,
                            reaction_command_payload(ReactionRequest(**accept))))
        signatures = {identity:combat_command_fingerprint(body) for identity, _, body in origins}
        bound = {row['key']: (row['actor_id'], combat_command_fingerprint(row['payload']))
                 for row in window.cast_state['movement_receipts']}
        # The movement chain binds the saved move/acceptance. The native AI
        # origin is linked by the route and validated separately by its guard.
        assert route['opportunity_ai_origin']['key'] == ai_origin
        assert set(bound) == set(signatures) - {ai_origin}
        for identity, participant, _ in origins:
            receipt = combat_receipt(session, identity)
            assert receipt.actor_character_id == participant and receipt.combat_id == combat.id
            assert receipt.fingerprint == signatures[identity]
            if identity != ai_origin:
                assert bound[identity] == (participant, receipt.fingerprint)
        capture(f'{label}-checkpoint', {**phase,'origin_fingerprints':signatures,
                'native_acceptance': bool(accept),'saved_attack':attack,'saved_damage_roll':stored_hit['rolled_attack']['damage_roll']})

        waiting = await request(client, f'{label}-waiting-original-ai', url+'/ai-turn', headers, original)
        assert waiting['pending_movement'] and waiting['pending_counterspell'] and waiting['next_turn_index'] == 2
        assert await request(client, f'{label}-exact-waiting-original', url+'/ai-turn', headers, original) == waiting
        if accept:
            assert await request(client, f'{label}-exact-waiting-accept', url+'/reaction', headers, accept) == stage
        else:
            assert waiting == opening
        board = await request(client, f'{label}-owned-shield-prompt', url, headers)
        for private in (FRAME, 'movement_receipts', 'pending_movement_continuation'):
            assert private not in str(board) and private not in str(waiting)
        prompt = board['turn_states'][observer.id]['pending_spell_reaction']
        assert prompt['trigger'] == 'spell_cast' and prompt['caster_id'] == 'target' and prompt['spell_level'] == 1
        child = counter_choice(observer, combat, prompt, outcome,
                               **({'spell_slot_level': 3} if countered else {}))
        await request(client, f'{label}-false-shield-caster', url+'/reaction', headers,
                      {**child, 'target_id': str(uuid4())}, status=409)
        await request(client, f'{label}-false-ai-turn', url+'/ai-turn', headers,
                      {**original,'expected_turn_token':'9:2:target'}, status=409)
        if controller == 'human' and countered:
            outsider = User(id=str(uuid4()), username=f'c201-{uuid4().hex[:10]}', password_hash='unused')
            db_session.add(outsider)
            await db_session.commit()
            disallowed = {'Authorization': f'Bearer {create_token(outsider.id, outsider.username)}'}
            await request(client, f'{label}-unrelated-counter', url+'/reaction', disallowed, child, status=403)
            await request(client, f'{label}-unrelated-ai', url+'/ai-turn', disallowed, original, status=403)
        assert await saved(db_session, session, combat, actor, observer) == paused and rolls == original_dice

        if countered:
            for index, (identity, _, _) in enumerate(origins):
                state = read_gameplay_state(session)
                state.adjudication.combat_commands[identity].fingerprint = '0' * 64
                write_gameplay_state(session, state)
                await db_session.commit()
                stale = await saved(db_session, session, combat, actor, observer)
                await request(client, f'{label}-stale-origin-{index}', url+'/reaction', headers, child, status=409)
                assert await saved(db_session, session, combat, actor, observer) == stale and rolls == original_dice
                state = read_gameplay_state(session)
                state.adjudication.combat_commands[identity].fingerprint = signatures[identity]
                write_gameplay_state(session, state)
                await db_session.commit()

            forged = deepcopy(paused['turns'][actor.id])
            forged[FRAME]['attack_roll']['d20'] = 1
            save_turn_state(combat, actor.id, forged)
            await db_session.commit()
            stale = await saved(db_session, session, combat, actor, observer)
            await request(client, f'{label}-old-attack-die-changed', url+'/reaction', headers, child, status=409)
            assert await saved(db_session, session, combat, actor, observer) == stale and rolls == original_dice
            save_turn_state(combat, actor.id, paused['turns'][actor.id])
            await db_session.commit()
        answer = await request(client, f'{label}-original-shield-counter-child', url+'/reaction', headers, child)
        assert not answer.get('pending_counterspell') and not answer.get('pending_movement')
        assert answer['reaction_effect']['counterspelled'] is countered
    else:
        assert not stage.get('pending_counterspell') and not stage.get('pending_movement')

    terminal = await request(client, f'{label}-terminal-original-ai', url+'/ai-turn', headers, original)
    assert terminal['next_turn_index'] == 0 and terminal['round_number'] == 2
    assert not terminal.get('pending_counterspell') and not terminal.get('pending_movement')
    attack_result, = terminal['opportunity_attacks']
    assert attack_result['actor_id'] == actor.id and attack_result['target_id'] == 'target'
    assert attack_result['attack_result']['d20'] == 10 and attack_result['attack_result']['attack_total'] == 16
    assert attack_result['attack_result']['target_ac'] == (20 if blocked else 15)
    assert attack_result['attack_result']['hit'] is (not blocked)
    assert attack_result['damage'] == (0 if blocked else 6)
    assert bool(attack_result.get('movement_stop')) is (not blocked)
    if not blocked:
        assert attack_result['damage_roll']['rolls'] == [3] and attack_result['damage_roll']['total'] == 6
    if can_shield:
        effect = attack_result['reaction_effect']
        assert effect['source'] == 'enemy_opportunity' and effect['caster_id'] == 'target'
        assert effect['slot_used'] == '1st' and effect['slot_level'] == 1 and effect['counterspelled'] is countered
    final = await saved(db_session, session, combat, actor, observer)
    final_facts = route_facts(final, actor, observer, rolls)
    assert final_facts == {'hp': 100 if blocked else 94, 'enemy_slots': {'1st': 0}, 'enemy_shield': blocked,
        'enemy_reaction_used': can_shield, 'position': {'x': 6 if blocked else 7, 'y': 5},
        'movement_used': 2 if blocked else 1, 'movement_max': 12 if blocked else 0, 'enemy_action_used': True,
        'actor_reaction_used': False, 'observer_slots': {'3rd': int(not countered)}, 'observer_reaction_used': countered,
        'dice': original_dice, 'turn_index': 0}
    assert not read_gameplay_state(session).adjudication.instant_counter_windows
    assert FRAME not in final['turns'][actor.id] and not movement_frame(combat, 'target', 0)
    assert plan.await_count == 1
    capture(f'{label}-settled', {**final_facts,'attack':attack_result,'plan_calls':plan.await_count})

    if can_shield:
        for attempt in range(2):
            assert await request(client, f'{label}-exact-terminal-ai-{attempt}', url+'/ai-turn', headers, original) == terminal
        for name, command, participant in [('shield',child,observer), *([('accept',accept,actor)] if accept else [])]:
            row = combat_receipt(session, f"reaction:{command['pending_reaction_id']}")
            assert row.actor_character_id == participant.id
            assert row.fingerprint == combat_command_fingerprint(reaction_command_payload(ReactionRequest(**command)))
            replay = await request(client, f'{label}-terminal-{name}-first', url+'/reaction', headers, command)
            assert not replay.get('pending_movement') and not replay.get('pending_counterspell')
            saved_attack, = replay['movement_result']['opportunity_attacks']
            assert saved_attack['attack_result'] == attack_result['attack_result']
            assert saved_attack['damage'] == attack_result['damage']
            assert await request(client, f'{label}-terminal-{name}-again', url+'/reaction', headers, command) == replay
    assert await saved(db_session, session, combat, actor, observer) == final and rolls == original_dice and plan.await_count == 1
