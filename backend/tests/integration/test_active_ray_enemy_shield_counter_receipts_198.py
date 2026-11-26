"""Native active rays keep the original paid cast and all target and Shield receipts."""
from uuid import uuid4
from unittest.mock import AsyncMock
import os

import pytest

from api.auth import create_token
from api.combat.schemas import ReactionRequest, SpellConfirmRequest, SpellRollRequest
from models import User
from services.combat_command_service import combat_command_fingerprint, combat_receipt
from services.combat_reaction_command_service import reaction_command_payload
from services.dnd_rules import calc_derived
from services.gameplay_domain import read_gameplay_state, write_gameplay_state
from tests.integration.test_authoritative_combat_spells import spell_battle  # noqa: F401
from tests.integration.test_enemy_spell_shield_counters_188 import enemy_row, saved
from tests.integration.test_long_casting_counterspell import choice as counter_choice
from tests.integration.test_ray_target_choice import choice as pick_ray
from tests.integration.test_ready_enemy_weapon_shield_counters_189 import capture, request
from tests.integration.test_weapon_shield_counterspell_186 import recorded_dice  # noqa: F401


pytestmark = pytest.mark.integration


def hp_and_slots(state):
    return {'hp': {key: enemy['hp_current'] for key, enemy in state['enemies'].items()},
            'slots': {key: enemy['spell_slots'] for key, enemy in state['enemies'].items()},
            'caster_slots': state['caster_slots']}


def row_facts(row):
    attack = row['attack_roll']
    dice = ((row.get('dice_detail') or {}).get('base_roll') or {}).get('rolls', [])
    return (row['target_id'], attack['d20'], attack['attack_total'], attack['target_ac'], attack['hit'], row['damage'], dice)


def public_dice(response):
    return response.get('dice_detail') or (response.get('dice_result') or {}).get('dice') or {}


async def owned_shield_prompt(client, label, url, headers, caster, target):
    board = await request(client, label, url, headers)
    prompt = board['turn_states'][caster.id]['pending_spell_reaction']
    assert prompt['trigger'] == 'spell_cast' and prompt['caster_id'] == target and prompt['spell_level'] == 1
    assert [option['spell_slot_level'] for option in prompt['options']] == [3]
    for private in ('pending_spell_hit', 'ray_sequence', 'pending_snapshot', 'enemy_spell_shield_effects'):
        assert private not in str(board)
    return prompt


@pytest.mark.parametrize('targeting,mode', [
    ('planned', 'decline'), ('planned', 'counterspell'),
    ('sequential', 'decline'), ('sequential', 'counterspell'),
    ('planned', 'double'), ('planned', 'exhausted'),
])
async def test_active_ray_resumes_its_exact_paid_confirm_and_each_target(
        client, db_session, spell_battle, recorded_dice, monkeypatch, targeting, mode):
    session, caster, combat, headers, body = spell_battle
    label = f'active-{targeting}-{mode}'
    if directory := os.environ.get('C198_EVIDENCE_DIR'):
        monkeypatch.setenv('C189_EVIDENCE_DIR', directory)
    sequential = targeting == 'sequential'
    double = mode == 'double'
    has_slot = mode != 'exhausted'
    countered = mode in {'counterspell', 'double'}
    blocked = mode == 'decline'
    caster.char_class, caster.subclass, caster.level = 'Wizard', None, 5
    caster.ability_scores = {**caster.ability_scores, 'int': 16}
    caster.derived = calc_derived('Wizard', 5, caster.ability_scores)
    caster.known_spells = caster.prepared_spells = ['Scorching Ray', 'Counterspell']
    caster.spell_slots = {'2nd': 2, '3rd': 1}
    caster.equipment = {}
    first_enemy = enemy_row('target', 'First Ray Target', shield=True)
    second_enemy = enemy_row('second-shield', 'Second Ray Shield Wizard', shield=True)
    second_enemy['spell_slots'] = {'1st': int(has_slot)}
    session.game_state = {**session.game_state, 'enemies': [first_enemy, second_enemy]}
    combat.entity_positions = {**combat.entity_positions,
        'target': {'x': 7, 'y': 5}, 'second-shield': {'x': 9, 'y': 8}}
    combat.turn_order = [*combat.turn_order,
        {'character_id': 'second-shield', 'name': second_enemy['name'], 'is_enemy': True}]
    await db_session.commit()
    monkeypatch.setattr('api.combat.spell_rolls.narrate_action', AsyncMock(return_value=None))

    rng, rolls = recorded_dice
    first_d20 = 10 if double else 14
    rng(d20=[first_d20, 10, 14], damage=[2, 3, 4, 5, 1, 6])
    url = f'/game/combat/{session.id}'
    split = ['target', 'second-shield', 'target']
    body.update(spell_name='Scorching Ray', spell_level=2, ray_targeting=targeting,
                target_ids=['target'] if sequential else split)
    proposed = await request(client, f'{label}-real-roll', url + '/spell-roll', headers, body)
    assert 'ray_sequence' not in str(proposed)
    declared = await saved(db_session, session, combat, caster, caster)
    assert not rolls and declared['caster_slots'] == {'2nd': 2, '3rd': 1}
    assert hp_and_slots(declared)['hp'] == {'target': 100, 'second-shield': 100}
    roll_key = f"spell-roll:{body['request_id']}"
    roll_receipt = combat_receipt(session, roll_key)
    assert roll_receipt.actor_character_id == caster.id
    roll_payload = SpellRollRequest(**body).model_dump(exclude={
        'd20_value', 'second_d20_value', 'spell_damage_type', 'area_include_origin', 'area_face_offset_ft'})
    assert roll_receipt.fingerprint == combat_command_fingerprint(roll_payload)
    assert await request(client, f'{label}-exact-unpaid-roll', url + '/spell-roll', headers, body) == proposed
    assert await saved(db_session, session, combat, caster, caster) == declared and not rolls

    confirm = {'pending_spell_id': proposed['pending_spell_id']}
    confirm_key = f"spell-confirm:{confirm['pending_spell_id']}"
    confirm_payload = SpellConfirmRequest(**confirm).model_dump(exclude={'damage_values', 'bardic_inspiration_roll'})
    begun = await request(client, f'{label}-original-confirm', url + '/spell-confirm', headers, confirm)
    stage = begun
    selection = None
    selection_key = None
    first_rolls = [(20, 14), (6, 2), (6, 3)]
    if sequential:
        prompt = begun['reaction_prompt']
        assert prompt['trigger'] == 'ray_target_choice' and prompt['ray_progress'] == {'current': 2, 'total': 3}
        assert 'second-shield' in {option['target_id'] for option in prompt['options']}
        first_done = await saved(db_session, session, combat, caster, caster)
        assert first_done['caster_slots'] == {'2nd': 1, '3rd': 1}
        assert first_done['turn_states'][caster.id]['action_used'] and not first_done['turn_states'][caster.id]['reaction_used']
        assert hp_and_slots(first_done)['hp'] == {'target': 95, 'second-shield': 100}
        assert rolls == first_rolls
        assert await request(client, f'{label}-waiting-confirm-at-second-target', url + '/spell-confirm',
                             headers, confirm) == begun
        bogus = pick_ray(caster, combat, prompt, 'ray_target', 'not-in-combat')
        await request(client, f'{label}-invalid-second-target', url + '/reaction', headers, bogus, status=409)
        assert await saved(db_session, session, combat, caster, caster) == first_done and rolls == first_rolls
        selection = pick_ray(caster, combat, prompt, 'ray_target', 'second-shield')
        selection_key = f"reaction:{selection['pending_reaction_id']}"
        stage = await request(client, f'{label}-original-second-selection', url + '/reaction', headers, selection)

    paused = await saved(db_session, session, combat, caster, caster)
    assert paused['caster_slots'] == {'2nd': 1, '3rd': 1}
    assert paused['turn_states'][caster.id]['action_used'] and not paused['turn_states'][caster.id]['reaction_used']
    receipt = combat_receipt(session, confirm_key)
    assert receipt.actor_character_id == caster.id and receipt.fingerprint == combat_command_fingerprint(confirm_payload)
    fingerprints = {confirm_key: receipt.fingerprint, roll_key: roll_receipt.fingerprint}
    if selection:
        selected = combat_receipt(session, selection_key)
        assert selected.actor_character_id == caster.id and selected.combat_id == combat.id
        assert selected.fingerprint == combat_command_fingerprint(reaction_command_payload(ReactionRequest(**selection)))
        fingerprints[selection_key] = selected.fingerprint
    capture(f'{label}-observed', {**hp_and_slots(paused), 'pending_counterspell': stage.get('pending_counterspell'),
        'focus': (stage.get('reaction_prompt') or {}).get('caster_id'), 'dice': list(rolls),
        'confirm_key': confirm_key, 'selection_key': selection_key, 'source_fingerprints': fingerprints})

    child_commands = []
    third = None
    if has_slot:
        assert stage.get('pending_counterspell'), hp_and_slots(paused)
        assert stage['pending_defense'] and stage['pending_save'] and not stage.get('pending_damage')
        target = 'target' if double else 'second-shield'
        checkpoint_rolls = [(20, 10)] if double else first_rolls + [(20, 10)]
        assert rolls == checkpoint_rolls
        assert hp_and_slots(paused)['hp'] == {'target': 100 if double else 95, 'second-shield': 100}
        assert hp_and_slots(paused)['slots'] == {
            'target': {'1st': int(not double)}, 'second-shield': {'1st': int(double)}}
        assert paused['turn_states'][target]['reaction_used']
        pending = paused['turn_states'][caster.id]['pending_spell']
        saved_attack = pending['attack_roll']
        seq = pending['ray_sequence']
        assert seq['index'] == (0 if double else 1)
        assert seq['targets'][seq['index']] == target
        assert (saved_attack['d20'], saved_attack['attack_total'], saved_attack['target_ac']) == (10, 16, 15)
        assert saved_attack['hit'] and not saved_attack['disadvantage']
        checkpoint_first = [] if double else [row_facts(r) for r in seq['results']]
        assert checkpoint_first == ([] if double else [('target', 14, 20, 15, True, 5, [2, 3])])
        window, = read_gameplay_state(session).adjudication.instant_counter_windows.values()
        assert window.caster_id == target and window.pending_snapshot == pending
        assert [(row.caster_id, row.side, row.spell_level) for row in window.stack] == [(target, 'enemy', 1)]
        assert window.cast_state['origin']['receipt_key'] == confirm_key
        capture(f'{label}-checkpoint', {**hp_and_slots(paused), 'attack': saved_attack, 'first': checkpoint_first,
            'target': target, 'ray_index_zero_based': seq['index'], 'dice': list(rolls), 'origin_fingerprints': fingerprints})

        current_confirm = await request(client, f'{label}-pending-confirm', url + '/spell-confirm', headers, confirm)
        assert current_confirm['pending_counterspell'] and current_confirm['reaction_prompt']['caster_id'] == target
        assert await request(client, f'{label}-exact-pending-confirm', url + '/spell-confirm', headers, confirm) == current_confirm
        if selection:
            assert await request(client, f'{label}-exact-pending-selection', url + '/reaction', headers, selection) == stage
            await request(client, f'{label}-changed-second-target', url + '/reaction', headers,
                          {**selection, 'target_id': 'target'}, status=409)
        ward = await owned_shield_prompt(client, f'{label}-paid-shield-board', url, headers, caster, target)
        kind = 'decline' if blocked or double else 'counterspell'
        child_command = counter_choice(caster, combat, ward, kind,
            **({'spell_slot_level': 3} if kind == 'counterspell' else {}))
        await request(client, f'{label}-wrong-shield-target', url + '/reaction', headers,
                      {**child_command, 'target_id': 'second-shield' if double else 'target'}, status=409)
        if targeting == 'sequential' and countered:
            other = User(id=str(uuid4()), username=f'c198-{uuid4().hex[:10]}', password_hash='unused')
            db_session.add(other)
            await db_session.commit()
            outside = {'Authorization': f'Bearer {create_token(other.id, other.username)}'}
            await request(client, f'{label}-unauthorized-operator', url + '/reaction', outside, child_command, status=403)
        assert await saved(db_session, session, combat, caster, caster) == paused and rolls == checkpoint_rolls

        if mode == 'counterspell':
            for index, (key, fingerprint) in enumerate(fingerprints.items()):
                state = read_gameplay_state(session)
                state.adjudication.combat_commands[key].fingerprint = '0' * 64
                write_gameplay_state(session, state)
                await db_session.commit()
                tampered = await saved(db_session, session, combat, caster, caster)
                await request(client, f'{label}-mismatched-paid-receipt-{index}', url + '/reaction',
                              headers, child_command, status=409)
                assert await saved(db_session, session, combat, caster, caster) == tampered and rolls == checkpoint_rolls
                state = read_gameplay_state(session)
                state.adjudication.combat_commands[key].fingerprint = fingerprint
                write_gameplay_state(session, state)
                await db_session.commit()

        child = await request(client, f'{label}-original-shield-choice', url + '/reaction', headers, child_command)
        child_commands.append(child_command)
        assert child['reaction_effect']['caster_id'] == target
        assert child['reaction_effect']['counterspelled'] is (kind == 'counterspell')
        assert child['reaction_effect']['hit_blocked'] is (kind == 'decline')
        if double:
            assert child['pending_counterspell'] and child['reaction_prompt']['caster_id'] == 'second-shield'
            second_waiting = await saved(db_session, session, combat, caster, caster)
            assert hp_and_slots(second_waiting) == {'hp': {'target': 100, 'second-shield': 100},
                'slots': {'target': {'1st': 0}, 'second-shield': {'1st': 0}}, 'caster_slots': {'2nd': 1, '3rd': 1}}
            assert rolls == [(20, 10), (20, 10)] and not second_waiting['turn_states'][caster.id]['reaction_used']
            assert 'shield_spell' in second_waiting['enemies']['target']['conditions']
            assert second_waiting['turn_states']['second-shield']['reaction_used']
            capture(f'{label}-second-paid-shield-checkpoint', {**hp_and_slots(second_waiting), 'dice': list(rolls)})
            assert await request(client, f'{label}-exact-first-decline', url + '/reaction',
                                 headers, child_command) == child
            ward = await owned_shield_prompt(client, f'{label}-second-paid-shield-board', url, headers, caster, 'second-shield')
            next_command = counter_choice(caster, combat, ward, 'counterspell', spell_slot_level=3)
            child = await request(client, f'{label}-original-second-shield-choice', url + '/reaction', headers, next_command)
            child_commands.append(next_command)
            assert child['reaction_effect']['caster_id'] == 'second-shield' and child['reaction_effect']['counterspelled']

        assert not child.get('pending_counterspell')
        if sequential:
            upcoming = child['reaction_prompt']
            assert upcoming['trigger'] == 'ray_target_choice' and upcoming['ray_progress'] == {'current': 3, 'total': 3}
            before_third = await saved(db_session, session, combat, caster, caster)
            assert hp_and_slots(before_third)['hp'] == {'target': 95, 'second-shield': 100 if blocked else 91}
            expected_prefix = first_rolls + [(20, 10)] + ([] if blocked else [(6, 4), (6, 5)])
            assert rolls == expected_prefix
            capture(f'{label}-before-third', {**hp_and_slots(before_third), 'dice': list(rolls),
                    'raw_prompt_id': upcoming['pending_reaction_id']})
            current = await request(client, f'{label}-original-confirm-at-third', url + '/spell-confirm', headers, confirm)
            assert current['reaction_prompt']['pending_reaction_id'] == upcoming['pending_reaction_id']
            previous = await request(client, f'{label}-second-selection-at-third', url + '/reaction', headers, selection)
            assert previous['reaction_prompt']['pending_reaction_id'] == upcoming['pending_reaction_id']
            assert await request(client, f'{label}-shield-choice-at-third', url + '/reaction', headers, child_command) == child
            bogus_third = pick_ray(caster, combat, upcoming, 'ray_target', 'not-in-combat')
            await request(client, f'{label}-invalid-third-target', url + '/reaction', headers, bogus_third, status=409)
            assert await saved(db_session, session, combat, caster, caster) == before_third and rolls == expected_prefix
            third = pick_ray(caster, combat, upcoming, 'ray_target', 'target')
            await request(client, f'{label}-original-third-selection', url + '/reaction', headers, third)

    terminal = await request(client, f'{label}-terminal-confirm', url + '/spell-confirm', headers, confirm)
    assert not terminal.get('pending_counterspell') and not terminal.get('pending_save')
    dice_detail = public_dice(terminal)
    terminal_rays = dice_detail['rays']
    if blocked:
        expected_rays = [('target', 14, 20, 15, True, 5, [2, 3]),
                         ('second-shield', 10, 16, 20, False, 0, []),
                         ('target', 14, 20, 15, True, 9, [4, 5])]
    elif double:
        expected_rays = [('target', 10, 16, 20, False, 0, []),
                         ('second-shield', 10, 16, 15, True, 5, [2, 3]),
                         ('target', 14, 20, 20, True, 9, [4, 5])]
    else:
        expected_rays = [('target', 14, 20, 15, True, 5, [2, 3]),
                         ('second-shield', 10, 16, 15, True, 9, [4, 5]),
                         ('target', 14, 20, 15, True, 7, [1, 6])]
    assert [row_facts(row) for row in terminal_rays] == expected_rays
    assert [row['index'] for row in terminal_rays] == [1, 2, 3]
    expected_rolls = [die for row in expected_rays for die in [(20, row[1])] + [(6, value) for value in row[6]]]
    assert terminal['damage'] == sum(row[5] for row in expected_rays) and rolls == expected_rolls
    effects = dice_detail.get('enemy_shields', [])
    expected_effects = []
    if double:
        expected_effects.append((1, 'target', True, False))
    if has_slot:
        expected_effects.append((2, 'second-shield', blocked, countered))
    assert [(row['ray_index'], row['caster_id'], row['hit_blocked'], row['counterspelled'])
            for row in effects] == expected_effects
    assert all(row['slot_used'] == '1st' and row['slot_level'] == 1 for row in effects)
    if countered:
        paid, = [event for event in effects[-1]['counterspell_events'] if event['kind'] == 'paid']
        assert paid['caster_id'] == caster.id and paid['slot_level'] == 3
    done = await saved(db_session, session, combat, caster, caster)
    assert hp_and_slots(done) == {'hp': {
        'target': 91 if double else 86 if blocked else 88, 'second-shield': 100 if blocked else 95 if double else 91},
        'slots': {'target': {'1st': int(not double)}, 'second-shield': {'1st': 0}},
        'caster_slots': {'2nd': 1, '3rd': int(not countered)}}
    assert done['turn_states'][caster.id]['action_used']
    assert bool(done['turn_states'][caster.id]['reaction_used']) is countered
    assert not done['turn_states'][caster.id].get('pending_spell')
    assert not read_gameplay_state(session).adjudication.instant_counter_windows
    assert ('shield_spell' in done['enemies']['target']['conditions']) is double
    assert ('shield_spell' in done['enemies']['second-shield']['conditions']) is blocked
    capture(f'{label}-terminal', {**hp_and_slots(done), 'dice': list(rolls), 'rays': terminal_rays, 'effects': effects})

    exact = [('roll', '/spell-roll', body, proposed), ('confirm', '/spell-confirm', confirm, terminal)]
    if selection:
        exact.append(('second-selection', '/reaction', selection, None))
    if third:
        exact.append(('third-selection', '/reaction', third, None))
    exact += [(f'shield-{index + 1}', '/reaction', child_command, None)
              for index, child_command in enumerate(child_commands)]
    for name, endpoint, payload, expected in exact:
        old = await request(client, f'{label}-exact-terminal-{name}-first', url + endpoint, headers, payload)
        assert not old.get('pending_counterspell')
        if expected is not None:
            assert old == expected
        else:
            assert public_dice(old)['rays'] == terminal_rays
            key = f"reaction:{payload['pending_reaction_id']}"
            child_receipt = combat_receipt(session, key)
            assert child_receipt.actor_character_id == caster.id
            assert child_receipt.fingerprint == combat_command_fingerprint(reaction_command_payload(ReactionRequest(**payload)))
        assert await request(client, f'{label}-exact-terminal-{name}-again', url + endpoint, headers, payload) == old
    assert await saved(db_session, session, combat, caster, caster) == done and rolls == expected_rolls
