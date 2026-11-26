"""Native delegated Fire Bolt and split Magic Missile preserve paid AI receipts."""
import os
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest

from api.auth import create_token
from api.combat.schemas import ReactionRequest
from models import User
from services.ai_counterspell_service import identity
from services.character_control_service import is_ai_controlled, set_character_control
from services.combat_command_service import combat_command_fingerprint, combat_receipt
from services.combat_death_save_service import turn_token
from services.combat_reaction_command_service import reaction_command_payload
from services.combat_reaction_service import resolve_counterspell_eligibility
from services.dnd_rules import calc_derived
from services.enemy_shield_service import enemy_shield_payment_choice
from services.gameplay_domain import read_gameplay_state, write_gameplay_state
from tests.integration.test_authoritative_combat_spells import spell_battle  # noqa: F401
from tests.integration.test_enemy_spell_shield_counters_188 import enemy_row, saved
from tests.integration.test_long_casting_counterspell import choice as counter_choice
from tests.integration.test_ready_enemy_weapon_shield_counters_189 import capture, request
from tests.integration.test_spell_hit_shield import shield_battle  # noqa: F401
from tests.integration.test_weapon_shield_counterspell_186 import recorded_dice  # noqa: F401


pytestmark = pytest.mark.integration
ALLOCATION = ['target', 'second-shield', 'target']


def facts(state, rolls):
    return {'hp': {key: row['hp_current'] for key, row in state['enemies'].items()},
            'npc_slots': {key: row['spell_slots'] for key, row in state['enemies'].items()},
            'caster_slots': state['caster_slots'], 'observer_slots': state['operator_slots'], 'dice': list(rolls)}


async def shield_choice(client, label, url, headers, caster, observer, combat, target, decision):
    board = await request(client, label, url, headers)
    incoming = board['turn_states'][observer.id]['pending_spell_reaction']
    assert incoming['trigger'] == 'spell_cast' and incoming['caster_id'] == target and incoming['spell_level'] == 1
    assert incoming['reactor_character_id'] == observer.id
    for private in ('ai_spell_continuation', 'missile_sequence', 'pending_snapshot', 'pending_defense_cast'):
        assert private not in str(board)
    assert not board['turn_states'][caster.id].get('pending_spell_reaction')
    return counter_choice(observer, combat, incoming, decision,
                          **({'spell_slot_level': 3} if decision == 'counterspell' else {}))


@pytest.mark.parametrize('spell,mode', [
    ('fire', 'decline'), ('fire', 'counter'), ('fire', 'exhausted'),
    ('missile', 'both-decline'), ('missile', 'second-counter'), ('missile', 'first-counter'),
])
async def test_delegated_bolt_and_split_missile_hold_each_paid_shield_once(
        client, db_session, shield_battle, recorded_dice, monkeypatch, spell, mode):
    session, caster, combat, headers, _, observer = shield_battle
    label = f'ally-{spell}-{mode}'
    if directory := os.environ.get('C200_EVIDENCE_DIR'):
        monkeypatch.setenv('C189_EVIDENCE_DIR', directory)
    missile = spell == 'missile'
    has_slot = mode != 'exhausted'
    first_countered = mode in {'counter', 'first-counter'}
    any_countered = first_countered or mode == 'second-counter'
    caster.char_class, caster.subclass, caster.level = 'Wizard', None, 5
    caster.ability_scores = {**caster.ability_scores, 'int': 16}
    caster.derived = calc_derived('Wizard', 5, caster.ability_scores)
    caster.known_spells = caster.prepared_spells = ['Magic Missile'] if missile else []
    caster.cantrips = [] if missile else ['Fire Bolt']
    caster.spell_slots, caster.equipment = {'1st': 2}, {}
    observer.char_class, observer.level = 'Wizard', 5
    observer.derived = calc_derived('Wizard', 5, observer.ability_scores)
    observer.known_spells = observer.prepared_spells = ['Counterspell']
    observer.equipment, observer.spell_slots = {}, {'3rd': 1}
    set_character_control(session, observer, user_id=session.user_id)
    first = enemy_row('target', 'First Shield Wizard', shield=True)
    first['spell_slots'] = {'1st': int(has_slot)}
    enemies = [first]
    positions = {caster.id: {'x': 5, 'y': 5}, observer.id: {'x': 18, 'y': 5}, 'target': {'x': 9, 'y': 8}}
    if missile:
        if first_countered:
            first['concentration'] = 'Bless'
        second = enemy_row('second-shield', 'Second Shield Wizard', shield=True)
        enemies.append(second)
        positions['second-shield'] = {'x': 9, 'y': 2}
        combat.turn_order = [*combat.turn_order,
             {'character_id': 'second-shield', 'name': second['name'], 'is_enemy': True}]
    combat.entity_positions = positions
    session.game_state = {**session.game_state, 'enemies': enemies}
    await db_session.commit()
    url = f'/game/combat/{session.id}'
    assert not is_ai_controlled(session, caster)
    controller = await request(client, f'{label}-native-controller',
        f'/game/sessions/{session.id}/characters/{caster.id}/controller', headers,
        {'kind': 'ai', 'policy': 'assist'})
    assert controller['controller']['kind'] == 'ai'
    await db_session.refresh(session)
    assert is_ai_controlled(session, caster) and not is_ai_controlled(session, observer)

    intent = {'action_type': 'spell', 'action_name': '魔法飞弹' if missile else '火焰射线',
              'spell_level': int(missile), 'target_id': 'target', '_planned': True}
    if missile:
        intent['_missile_targets'] = ALLOCATION
    plan = AsyncMock(return_value=intent)
    monkeypatch.setattr('services.ai_combat_agent.get_ai_decision', plan)
    monkeypatch.setattr('api.combat.ai_turn_attack.narrate_batch', AsyncMock(return_value=['']))
    monkeypatch.setattr('api.combat.ai_turn_spell.narrate_action', AsyncMock(return_value=None))
    rng, rolls = recorded_dice
    rng(d20=[20, 20] if missile else [10], damage=[3] if missile else [2, 4])
    initial = await saved(db_session, session, combat, caster, observer)
    assert initial['caster_slots'] == {'1st': 2} and initial['operator_slots'] == {'3rd': 1} and not rolls
    initial_dist = resolve_counterspell_eligibility(reactor=observer, caster_id=caster.id, combat=combat)
    assert initial_dist['distance_ft'] == 65 and initial_dist['reason'] == 'out_of_range'
    for target in initial['enemies']:
        rating = resolve_counterspell_eligibility(reactor=observer, caster_id=target, combat=combat)
        assert rating['distance_ft'] == 45 and rating['can_counterspell']
        attack = None if missile else {'d20': 10, 'hit': True, 'target_ac': 15, 'attack_total': 16}
        assert enemy_shield_payment_choice(session, combat, initial['enemies'][target], attack,
            magic_missile=missile) == (('1st', 1) if has_slot else None)
    original = {'combat_id': combat.id, 'expected_turn_token': turn_token(combat)}
    key = identity(str(combat.id), original['expected_turn_token'])
    opening = await request(client, f'{label}-original-ai-turn', url + '/ai-turn', headers, original)
    waiting = await saved(db_session, session, combat, caster, observer)
    score = facts(waiting, rolls)
    capture(f'{label}-observed', {**score, 'pending_counterspell': opening.get('pending_counterspell'),
        'next_turn': opening['next_turn_index'], 'planner_calls': plan.await_count})
    assert waiting['turn_states'][caster.id]['action_used'] and score['caster_slots'] == {'1st': 2 - int(missile)}
    assert score['observer_slots'] == {'3rd': 1} and plan.await_count == 1
    assert opening['actor_id'] == caster.id

    choices = []
    wait_dice = [] if missile else [(20, 10)]
    all_hp = {target: 100 for target in waiting['enemies']}
    if has_slot:
        assert opening.get('pending_counterspell') and opening.get('pending_defense'), score
        assert opening['pending_save'] and opening['next_turn_index'] == combat.current_turn_index == 0
        assert score['hp'] == all_hp and rolls == wait_dice
        assert score['npc_slots']['target'] == {'1st': 0} and waiting['turn_states']['target']['reaction_used']
        story = waiting['turn_states'][caster.id]['ai_spell_continuation']
        hit = story['hit_resolution']
        assert story['turn_token'] == original['expected_turn_token'] and hit['spell_target'] == 'target'
        if missile:
            saved_sequence = hit['missile_sequence']
            assert saved_sequence['phase'] == 'shields' and saved_sequence['index'] == 0
            assert saved_sequence['darts'] == ALLOCATION and saved_sequence['targets'] == ['target', 'second-shield']
            assert not saved_sequence.get('shared_damage') and not saved_sequence['dart_checkpoints']
            assert score['npc_slots']['second-shield'] == {'1st': 1}
        else:
            roll = hit['attack_roll']
            assert (roll['d20'], roll['attack_total'], roll['target_ac']) == (10, 16, 15) and roll['hit']
        window, = read_gameplay_state(session).adjudication.instant_counter_windows.values()
        assert window.caster_id == 'target' and window.turn_token == original['expected_turn_token']
        assert [(row.caster_id, row.side, row.spell_level) for row in window.stack] == [('target', 'enemy', 1)]
        root = combat_receipt(session, key)
        fingerprint = combat_command_fingerprint(original)
        assert root.actor_character_id == caster.id and root.combat_id == combat.id and root.fingerprint == fingerprint
        capture(f'{label}-root-link', {'key': key, 'fingerprint': fingerprint, 'target': 'target'})
        for attempt in range(2):
            assert await request(client, f'{label}-first-wait-replay-{attempt}', url + '/ai-turn',
                                 headers, original) == opening
        child = await shield_choice(client, f'{label}-first-owned-window', url, headers, caster, observer,
                                    combat, 'target', 'counterspell' if first_countered else 'decline')
        await request(client, f'{label}-forged-shield-target', url + '/reaction', headers,
                      {**child, 'target_id': str(uuid4())}, status=409)
        if mode == 'counter':
            stranger = User(id=str(uuid4()), username=f'c200-{uuid4().hex[:10]}', password_hash='unused')
            db_session.add(stranger)
            await db_session.commit()
            other = {'Authorization': f'Bearer {create_token(stranger.id, stranger.username)}'}
            await request(client, f'{label}-guest-ai', url + '/ai-turn', other, original, status=403)
            await request(client, f'{label}-guest-child', url + '/reaction', other, child, status=403)
        assert await saved(db_session, session, combat, caster, observer) == waiting and rolls == wait_dice

        if mode in {'counter', 'second-counter'}:
            state = read_gameplay_state(session)
            state.adjudication.combat_commands[key].fingerprint = '0' * 64
            write_gameplay_state(session, state)
            await db_session.commit()
            stale = await saved(db_session, session, combat, caster, observer)
            await request(client, f'{label}-forged-parent-replay', url + '/ai-turn', headers, original, status=409)
            await request(client, f'{label}-forged-parent-child', url + '/reaction', headers, child, status=409)
            assert await saved(db_session, session, combat, caster, observer) == stale and rolls == wait_dice
            state = read_gameplay_state(session)
            state.adjudication.combat_commands[key].fingerprint = fingerprint
            write_gameplay_state(session, state)
            await db_session.commit()

        child_result = await request(client, f'{label}-first-real-child', url + '/reaction', headers, child)
        choices.append(child)
        assert child_result['reaction_effect']['caster_id'] == 'target'
        assert child_result['reaction_effect']['counterspelled'] is first_countered
        if mode in {'both-decline', 'second-counter'}:
            assert child_result['pending_counterspell'] and child_result['reaction_prompt']['caster_id'] == 'second-shield'
            second_wait = await saved(db_session, session, combat, caster, observer)
            score = facts(second_wait, rolls)
            assert score['hp'] == all_hp and score['npc_slots'] == {'target': {'1st': 0}, 'second-shield': {'1st': 0}}
            assert score['caster_slots'] == {'1st': 1} and score['observer_slots'] == {'3rd': 1}
            assert 'shield_spell' in second_wait['enemies']['target']['conditions']
            assert second_wait['turn_states']['second-shield']['reaction_used']
            assert combat.current_turn_index == 0 and not rolls
            seq = second_wait['turn_states'][caster.id]['ai_spell_continuation']['hit_resolution']['missile_sequence']
            assert seq['phase'] == 'shields' and seq['index'] == 1
            assert all(seq['shield_checkpoints'][target]['offered'] for target in seq['targets'])
            assert not seq.get('shared_damage') and not seq['dart_checkpoints']
            capture(f'{label}-second-checkpoint', score)
            assert await request(client, f'{label}-exact-first-child-wait', url + '/reaction',
                                 headers, child) == child_result
            second_root = await request(client, f'{label}-original-ai-at-second', url + '/ai-turn', headers, original)
            assert second_root['reaction_prompt']['caster_id'] == 'second-shield'
            assert await request(client, f'{label}-exact-ai-at-second', url + '/ai-turn',
                                 headers, original) == second_root
            new_choice = await shield_choice(client, f'{label}-second-owned-window', url, headers, caster, observer,
                combat, 'second-shield', 'counterspell' if mode == 'second-counter' else 'decline')
            if mode == 'second-counter':
                saved_key = f"reaction:{child['pending_reaction_id']}"
                game = read_gameplay_state(session)
                saved_fp = game.adjudication.combat_commands[saved_key].fingerprint
                game.adjudication.combat_commands[saved_key].fingerprint = '0' * 64
                write_gameplay_state(session, game)
                await db_session.commit()
                stale = await saved(db_session, session, combat, caster, observer)
                await request(client, f'{label}-old-child-fingerprint', url + '/reaction', headers, new_choice, status=409)
                assert not rolls and await saved(db_session, session, combat, caster, observer) == stale
                game = read_gameplay_state(session)
                game.adjudication.combat_commands[saved_key].fingerprint = saved_fp
                write_gameplay_state(session, game)
                await db_session.commit()
            child_result = await request(client, f'{label}-second-real-child', url + '/reaction', headers, new_choice)
            choices.append(new_choice)
            assert child_result['reaction_effect']['caster_id'] == 'second-shield'
            assert child_result['reaction_effect']['counterspelled'] is (mode == 'second-counter')
        assert not child_result.get('pending_counterspell') and not child_result.get('pending_defense')
        terminal = await request(client, f'{label}-terminal-original-ai', url + '/ai-turn', headers, original)
    else:
        terminal = opening

    assert not terminal.get('pending_counterspell') and not terminal.get('pending_defense')
    assert terminal['next_turn_index'] == 1 and terminal['round_number'] == 1
    assert terminal['actor_id'] == caster.id
    dice_result = terminal['dice_result'] or {}
    detail = dice_result.get('dice') or {}
    effects = detail.get('enemy_shields') or []
    if missile:
        damages = {'both-decline': [0, 0, 0], 'second-counter': [0, 4, 0], 'first-counter': [4, 0, 4]}[mode]
        dart_rows = detail['missiles']
        assert [row['target_id'] for row in dart_rows] == ALLOCATION
        assert [row['index'] for row in dart_rows] == [1, 2, 3]
        assert [row['damage'] for row in dart_rows] == damages
        assert [bool(row.get('spell_blocked')) for row in dart_rows] == [not damage for damage in damages]
        if any(damages):
            assert detail['base_roll']['notation'] == '1d4+1' and detail['base_roll']['rolls'] == [3]
            assert detail['base_roll']['total'] == 4
        else:
            assert not detail.get('base_roll')
        expected_dice = [] if mode == 'both-decline' else [(4, 3)]
        if first_countered:
            expected_dice += [(20, 20), (20, 20)]
        hp = {'target': 100 - damages[0] - damages[2], 'second-shield': 100 - damages[1]}
        expected_effects = [('target', first_countered), ('second-shield', mode == 'second-counter')]
    else:
        blocked = mode == 'decline'
        damages = [0 if blocked else 6]
        attack = dice_result.get('attack') or terminal['attack_result']
        assert (attack['d20'], attack['attack_total'], attack['target_ac']) == (10, 16, 20 if blocked else 15)
        assert attack['hit'] is (not blocked)
        expected_dice = [(20, 10)] + ([] if blocked else [(10, 2), (10, 4)])
        hp = {'target': 100 - damages[0]}
        expected_effects = [('target', first_countered)] if has_slot else []
    assert terminal['damage'] == sum(damages) and rolls == expected_dice
    assert [(row['caster_id'], row['counterspelled']) for row in effects] == expected_effects
    assert all(row['slot_used'] == '1st' and row['slot_level'] == 1 for row in effects)
    done = await saved(db_session, session, combat, caster, observer)
    score = facts(done, rolls)
    assert score == {'hp': hp, 'npc_slots': {target: {'1st': 0} for target in hp},
        'caster_slots': {'1st': 2 - int(missile)}, 'observer_slots': {'3rd': int(not any_countered)}, 'dice': expected_dice}
    assert done['turn_states'][caster.id]['action_used'] and combat.current_turn_index == 1
    assert not done['turn_states'][caster.id].get('ai_spell_continuation')
    assert not read_gameplay_state(session).adjudication.instant_counter_windows
    assert plan.await_count == 1
    if missile and first_countered:
        assert done['enemies']['target']['concentration'] == 'Bless'
    capture(f'{label}-terminal', {**score, 'per_hit_damage': damages, 'effects': effects,
            'target_order': ALLOCATION if missile else ['target'], 'planner_calls': plan.await_count})

    if has_slot:
        for attempt in range(2):
            assert await request(client, f'{label}-terminal-ai-repeat-{attempt}', url + '/ai-turn',
                                 headers, original) == terminal
        for index, used in enumerate(choices):
            receipt = combat_receipt(session, f"reaction:{used['pending_reaction_id']}")
            assert receipt.actor_character_id == observer.id
            assert receipt.fingerprint == combat_command_fingerprint(reaction_command_payload(ReactionRequest(**used)))
            old = await request(client, f'{label}-terminal-child-{index}-first', url + '/reaction', headers, used)
            assert not old.get('pending_counterspell') and not old.get('pending_defense')
            assert old['damage'] == terminal['damage']
            assert old['dice_result']['dice'] == terminal['dice_result']['dice']
            assert await request(client, f'{label}-terminal-child-{index}-again', url + '/reaction',
                                 headers, used) == old
    else:
        await request(client, f'{label}-legacy-ai-stale', url + '/ai-turn', headers, original, status=409)
    assert await saved(db_session, session, combat, caster, observer) == done and plan.await_count == 1
