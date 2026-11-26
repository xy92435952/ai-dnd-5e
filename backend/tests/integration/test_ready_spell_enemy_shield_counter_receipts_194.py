"""An original Ready Fire Bolt, enemy Shield, and native AI movement receipts."""
from copy import deepcopy
import os
from uuid import uuid4

import pytest

from api.auth import create_token
from api.combat.schemas import MoveRequest, ReactionRequest, ReadyActionRequest
from models import User
from services.character_control_service import set_character_control
from services.combat_command_service import combat_command_fingerprint, combat_receipt
from services.combat_death_save_service import turn_token
from services.combat_evasive_service import move_command_payload
from services.combat_movement_frame_service import movement_frame
from services.combat_reaction_command_service import reaction_command_payload
from services.combat_ready_spell_concentration_service import ready_spell_concentration_matches
from services.dnd_rules import calc_derived
from services.gameplay_domain import read_gameplay_state, write_gameplay_state
from tests.integration.test_ai_enemy_movement import setup_enemy_move
from tests.integration.test_authoritative_combat_spells import spell_battle  # noqa: F401
from tests.integration.test_long_casting_counterspell import choice as counter_choice
from tests.integration.test_ready_enemy_weapon_shield_counters_189 import capture, request, saved
from tests.integration.test_ready_trigger_choice import choice as ready_choice
from tests.integration.test_spell_hit_shield import shield_battle  # noqa: F401
from tests.integration.test_weapon_shield_counterspell_186 import recorded_dice  # noqa: F401


pytestmark = pytest.mark.integration
ORIGINAL_ATTACK = [(20, 10)]
WITH_DAMAGE = [(20, 10), (10, 3), (10, 4)]


async def open_attack(client, db_session, shield_battle, combat_turn_intent, recorded_dice, monkeypatch,
                      label, controller, can_counter):
    session, caster, combat, headers, _, observer = shield_battle
    url, ai, planner = await setup_enemy_move(client, db_session, shield_battle, combat_turn_intent, monkeypatch,
                                              'dash', ready=False)
    combat.current_turn_index = 0
    caster.char_class, caster.subclass, caster.level = 'Wizard', None, 5
    caster.ability_scores = {**caster.ability_scores, 'int': 16}
    caster.derived = calc_derived('Wizard', 5, caster.ability_scores)
    caster.equipment, caster.cantrips = {}, ['Fire Bolt']
    caster.known_spells, caster.prepared_spells = [], []
    observer.char_class, observer.level = 'Wizard', 5
    observer.derived = calc_derived('Wizard', 5, observer.ability_scores)
    observer.equipment = {}
    observer.known_spells = observer.prepared_spells = ['Counterspell'] if can_counter else []
    observer.spell_slots = {'3rd': 1} if can_counter else {}
    set_character_control(session, observer, user_id=session.user_id)
    enemies = deepcopy(session.game_state['enemies'])
    enemy = enemies[0]
    enemy.update(name='Moving Shield wizard', char_class='Wizard', level=5, equipment={}, class_resources={},
                 ability_scores={'str': 10, 'dex': 10, 'con': 10, 'int': 16, 'wis': 10, 'cha': 10},
                 known_spells=['Shield'], prepared_spells=['Shield'], spell_slots={'1st': 1})
    enemy['derived']['ac'] = 15
    session.game_state = {**session.game_state, 'enemies': enemies}
    # 65 feet from the initial Ready caster, 55 feet from Shield on the first moved square.
    combat.entity_positions = {**combat.entity_positions, observer.id: {'x': 18, 'y': 5}}
    await db_session.commit()

    rng, rolls = recorded_dice
    rng(d20=[10], damage=[3, 4])
    ready = await combat_turn_intent(session.id, {'entity_id': caster.id, 'action_type': 'spell',
        'target_id': 'target', 'trigger': 'target_moves', 'spell_name': 'Fire Bolt', 'spell_level': 0})
    declaration = await request(client, f'{label}-real-ready-fire-bolt', url + '/ready-action', headers, ready)
    initial = await saved(db_session, session, combat, caster, observer)
    hold = initial['turns'][caster.id]['ready_action']
    assert declaration['turn_state']['action_used'] and not declaration['turn_state']['reaction_used']
    assert hold['action_type'] == 'spell' and ready_spell_concentration_matches(hold, caster.concentration)
    assert initial['enemy']['hp_current'] == 100 and initial['enemy']['spell_slots'] == {'1st': 1}
    assert rolls == []
    for turn in (1, 2):
        ended = await request(client, f'{label}-end-turn-{turn}', url + '/end-turn', headers,
                              await combat_turn_intent(session.id))
        assert ended['next_turn_index'] == turn
    if controller == 'ai':
        handed = await request(client, f'{label}-actual-controller-handoff',
                               f'/game/sessions/{session.id}/characters/{caster.id}/controller',
                               headers, {'kind': 'ai', 'policy': 'assist'})
        assert handed['controller']['kind'] == 'ai'
    await db_session.refresh(combat)
    ai = {'expected_turn_token': turn_token(combat), 'combat_id': combat.id}
    assert ai['expected_turn_token'] == '1:2:target'
    root = await request(client, f'{label}-original-ai-dash', url + '/ai-turn', headers, ai)
    stage, release = root, None
    if controller == 'human':
        assert root['pending_movement'] and root['reaction_prompt']['trigger'] == 'readied_spell'
        assert root['reaction_prompt']['reactor_character_id'] == caster.id
        assert root['entity_positions']['target'] == {'x': 7, 'y': 5}
        assert not rolls
        release = ready_choice(caster, combat, root['reaction_prompt'], 'ready_spell')
        stage = await request(client, f'{label}-original-ready-spell-release', url + '/reaction', headers, release)

    return url, ai, planner, ready, declaration, root, release, stage, rolls


def state_summary(state, caster, observer, rolls):
    enemy_turn = state['turns']['target']
    return {'hp': state['enemy']['hp_current'], 'enemy_slots': state['enemy']['spell_slots'],
            'shield': 'shield_spell' in state['enemy']['conditions'], 'position': state['positions']['target'],
            'movement_used': enemy_turn['movement_used'], 'movement_max': enemy_turn['movement_max'],
            'enemy_action_used': enemy_turn['action_used'], 'enemy_reaction_used': enemy_turn['reaction_used'],
            'caster_slots': state['attacker_slots'], 'caster_reaction_used': state['turns'][caster.id]['reaction_used'],
            'observer_slots': state['ally_slots'], 'observer_reaction_used': state['turns'][observer.id]['reaction_used'],
            'dice': rolls.copy()}


@pytest.mark.parametrize('controller,decision', [
    ('human', 'counterspell'), ('human', 'decline'), ('ai', 'counterspell'), ('ai', 'automatic'),
])
async def test_ready_fire_bolt_preserves_native_enemy_shield_and_original_ai_receipts(
        client, db_session, shield_battle, combat_turn_intent, recorded_dice, monkeypatch, controller, decision):
    session, caster, combat, headers, _, observer = shield_battle
    label = f'{controller}-{decision}'
    if directory := os.environ.get('C194_EVIDENCE_DIR'):
        monkeypatch.setenv('C189_EVIDENCE_DIR', directory)
    can_counter = decision != 'automatic'
    url, ai, planner, declaration_body, declared, opening, release, stage, rolls = await open_attack(
        client, db_session, shield_battle, combat_turn_intent, recorded_dice, monkeypatch, label, controller, can_counter)
    declarations_key = f"ready:{declaration_body['request_id']}"
    declarations_hash = combat_command_fingerprint(ReadyActionRequest(**declaration_body).model_dump(exclude_none=True))
    declaration = combat_receipt(session, declarations_key)
    assert declaration.actor_character_id == caster.id and declaration.fingerprint == declarations_hash
    assert declaration.response['turn_state']['action_used'] and not declaration.response['turn_state']['reaction_used']
    assert planner.await_count == 1
    child_command, child, move_receipt_key = None, None, None
    if can_counter:
        assert stage.get('pending_counterspell') and stage['pending_movement']
        assert stage['pending_defense'] and not stage.get('pending_damage')
        waiting = await saved(db_session, session, combat, caster, observer)
        first = state_summary(waiting, caster, observer, rolls)
        capture(f'{label}-waiting-state', first)
        assert first == {'hp': 100, 'enemy_slots': {'1st': 0}, 'shield': False, 'position': {'x': 7, 'y': 5},
            'movement_used': 1, 'movement_max': 12, 'enemy_action_used': True, 'enemy_reaction_used': True,
            'caster_slots': {'1st': 3}, 'caster_reaction_used': True, 'observer_slots': {'3rd': 1},
            'observer_reaction_used': False, 'dice': ORIGINAL_ATTACK}
        assert waiting['turn_index'] == 2 and caster.concentration is None
        frame = movement_frame(combat, 'target', 0)
        move = MoveRequest(**frame['request'])
        assert move.entity_id == 'target' and move.combat_id == combat.id
        assert move.expected_turn_token == ai['expected_turn_token']
        assert move.request_id == waiting['turns']['target']['ai_attack_continuation']['movement']['request_id']
        move_receipt_key = f'move:{move.request_id}'
        ai_origin = f"ai-enemy-ready-spell-origin:{combat.id}:{ai['expected_turn_token']}"
        declaration_payload = ReadyActionRequest(**declaration_body).model_dump(exclude_none=True)
        origins = [(declarations_key, caster.id, declaration_payload),
                   (move_receipt_key, 'target', move_command_payload(move)), (ai_origin, 'target', ai)]
        if release:
            origins.append((f"reaction:{release['pending_reaction_id']}", caster.id,
                            reaction_command_payload(ReactionRequest(**release))))
        fingerprints = {key: combat_command_fingerprint(payload) for key, _, payload in origins}
        window, = read_gameplay_state(session).adjudication.instant_counter_windows.values()
        assert [(frame.caster_id, frame.side, frame.spell_level) for frame in window.stack] == [('target', 'enemy', 1)]
        bound = {p['key']: (p['actor_id'], combat_command_fingerprint(p['payload']))
                 for p in window.cast_state['movement_receipts']}
        for key, actor, _ in origins:
            persisted = combat_receipt(session, key)
            assert persisted.actor_character_id == actor and persisted.combat_id == combat.id
            assert bound[key] == (actor, fingerprints[key]) and persisted.fingerprint == fingerprints[key]
            if key != declarations_key:
                assert persisted.response['pending_movement']
        capture(f'{label}-bound-fingerprints', fingerprints)
        paused = await request(client, f'{label}-paused-ai-exact', url + '/ai-turn', headers, ai)
        assert paused['pending_movement'] and paused['pending_counterspell']
        assert paused['next_turn_index'] == 2 and move.request_id not in str(paused)
        if controller == 'ai':
            assert paused == opening
        assert await request(client, f'{label}-paused-ai-repeat', url + '/ai-turn', headers, ai) == paused
        if release:
            assert await request(client, f'{label}-exact-paused-ready-release', url + '/reaction', headers, release) == stage
        board = await request(client, f'{label}-reload-shield', url, headers)
        own = board['turn_states'][observer.id]['pending_spell_reaction']
        assert own['trigger'] == 'spell_cast' and own['caster_id'] == 'target' and own['spell_level'] == 1
        assert board['entities']['target']['hp_current'] == 100
        assert 'pending_ready_spell_hit' not in str(board) and 'movement_receipts' not in str(board)
        child_command = counter_choice(observer, combat, own, decision,
                                       **({'spell_slot_level': 3} if decision == 'counterspell' else {}))
        for field in ('target_id', 'pending_reaction_id'):
            await request(client, f'{label}-forged-{field}', url + '/reaction', headers,
                          {**child_command, field: str(uuid4())}, status=409)
        await request(client, f'{label}-stale-ai-token', url + '/ai-turn', headers,
                      {**ai, 'expected_turn_token': '90:2:target'}, status=409)
        await request(client, f'{label}-forged-prepared-spell', url + '/ready-action', headers,
                      {**declaration_body, 'spell_name': 'Ray of Frost'}, status=409)
        if label == 'human-counterspell':
            stranger = User(id=str(uuid4()), username=f'c194-{uuid4().hex[:10]}', password_hash='unused')
            db_session.add(stranger)
            await db_session.commit()
            outsider = {'Authorization': f'Bearer {create_token(stranger.id, stranger.username)}'}
            await request(client, f'{label}-outsider-ai', url + '/ai-turn', outsider, ai, status=403)
            await request(client, f'{label}-outsider-counter', url + '/reaction', outsider, child_command, status=403)
        assert await saved(db_session, session, combat, caster, observer) == waiting and rolls == ORIGINAL_ATTACK

        if decision == 'counterspell':
            for number, (key, _, _) in enumerate(origins):
                state = read_gameplay_state(session)
                state.adjudication.combat_commands[key].fingerprint = '0' * 64
                write_gameplay_state(session, state)
                await db_session.commit()
                stale = await saved(db_session, session, combat, caster, observer)
                await request(client, f'{label}-stale-saved-receipt-{number}', url + '/reaction', headers,
                              child_command, status=409)
                assert await saved(db_session, session, combat, caster, observer) == stale and rolls == ORIGINAL_ATTACK
                state = read_gameplay_state(session)
                state.adjudication.combat_commands[key].fingerprint = fingerprints[key]
                write_gameplay_state(session, state)
                await db_session.commit()
        child = await request(client, f'{label}-actual-counter-child', url + '/reaction', headers, child_command)
        assert child['reaction_effect']['counterspelled'] is (decision == 'counterspell')
        assert not child.get('pending_counterspell') and not child.get('pending_movement')
        child_key = f"reaction:{child_command['pending_reaction_id']}"
        await db_session.refresh(session)
        record = combat_receipt(session, child_key)
        assert record.actor_character_id == observer.id
        assert record.fingerprint == combat_command_fingerprint(reaction_command_payload(ReactionRequest(**child_command)))
        terminal = await request(client, f'{label}-terminal-ai', url + '/ai-turn', headers, ai)
    else:
        assert not stage.get('pending_counterspell') and not stage.get('pending_movement')
        terminal = opening
    assert terminal['next_turn_index'] == 0 and not terminal.get('pending_counterspell') and not terminal.get('pending_movement')
    (ready,) = terminal['ready_action_results']
    hit = decision == 'counterspell'
    roll = ready['attack_result']
    assert roll['d20'] == 10 and roll['attack_total'] == 16 and roll['hit'] is hit
    assert roll['target_ac'] == (15 if hit else 20) and ready['damage'] == (7 if hit else 0)
    assert ready['actor_id'] == caster.id and ready['target_id'] == 'target' and ready['spell_level'] == 0
    assert ready['turn_state']['reaction_used']
    assert ready['actor_state']['concentration'] is None
    effect = ready['reaction_effect']
    assert effect['caster_id'] == 'target' and effect['slot_used'] == '1st' and effect['slot_level'] == 1
    assert effect['type'] == 'shield' and effect['source'] == 'enemy_ready_spell'
    assert effect['counterspelled'] is hit and effect['hit_blocked'] is not hit
    if hit:
        assert ready['dice_detail']['base_roll']['rolls'] == [3, 4]
        assert ready['dice_detail']['base_roll']['total'] == 7
        (fee,) = [event for event in effect['counterspell_events'] if event['kind'] == 'paid']
        assert fee['caster_id'] == observer.id and fee['slot_level'] == 3
    if child:
        nested, = child['movement_result']['ready_action_results']
        assert nested['attack_result'] == roll and nested['damage'] == ready['damage']

    settled = await saved(db_session, session, combat, caster, observer)
    facts = state_summary(settled, caster, observer, rolls)
    capture(f'{label}-terminal-state', facts)
    assert facts == {'hp': 93 if hit else 100, 'enemy_slots': {'1st': 0}, 'shield': not hit,
        'position': {'x': 6, 'y': 5}, 'movement_used': 2, 'movement_max': 12,
        'enemy_action_used': True, 'enemy_reaction_used': True, 'caster_slots': {'1st': 3}, 'caster_reaction_used': False,
        'observer_slots': {'3rd': int(not hit)} if can_counter else {}, 'observer_reaction_used': hit,
        'dice': WITH_DAMAGE if hit else ORIGINAL_ATTACK}
    assert not read_gameplay_state(session).adjudication.instant_counter_windows
    assert not movement_frame(combat, 'target', 0) and caster.concentration is None
    assert not settled['turns'][caster.id].get('ready_action')
    ai_key = f"ai-enemy-ready-shield:{combat.id}:{ai['expected_turn_token']}"
    ai_receipt = combat_receipt(session, ai_key)
    assert ai_receipt.actor_character_id == 'target'
    assert ai_receipt.fingerprint == combat_command_fingerprint(ai)
    if move_receipt_key:
        recorded_move = combat_receipt(session, move_receipt_key)
        assert recorded_move.fingerprint == fingerprints[move_receipt_key]
        assert not recorded_move.response.get('pending_movement')
        assert recorded_move.response['ready_action_results'][0]['attack_result'] == roll
    repeated = [('ai', '/ai-turn', ai, terminal), ('declaration', '/ready-action', declaration_body, declared)]
    if child:
        repeated.append(('counter', '/reaction', child_command, child))
    if release:
        finish = await request(client, f'{label}-terminal-ready-release', url + '/reaction', headers, release)
        assert not finish.get('pending_movement')
        repeated.append(('release', '/reaction', release, finish))
    for title, route, body, expected in repeated:
        for index in range(2):
            assert await request(client, f'{label}-exact-terminal-{title}-{index}', url + route, headers, body) == expected
    assert await saved(db_session, session, combat, caster, observer) == settled and planner.await_count == 1
