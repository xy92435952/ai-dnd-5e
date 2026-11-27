"""An ordinary Shove replays its contest while a different enemy defends against Fireball."""
from copy import deepcopy
import os
from uuid import uuid4

import pytest

from api.auth import create_token
from api.combat.schemas import GrappleShoveRequest, ReactionRequest, ReadyActionRequest
from models import User
from services.combat_command_service import combat_command_fingerprint
from services.combat_movement_frame_service import movement_frame
from services.combat_reaction_command_service import reaction_command_payload
from services.combat_reaction_service import resolve_counterspell_eligibility
from services.combat_ready_spell_concentration_service import ready_spell_concentration_matches
from services.combat_turn_command_service import turn_command_key, turn_command_payload
from services.gameplay_domain import read_gameplay_state, write_gameplay_state
from tests.integration.test_battle_master_maneuvering import battle, maneuver_battle, trip_battle  # noqa: F401
from tests.integration.test_counterspell_check_210 import origin
from tests.integration.test_fireball_149_acceptance import assert_public, dictionaries
from tests.integration.test_long_casting_counterspell import choice as counter_choice
from tests.integration.test_maneuver_drag_enemy_shield_counter_receipts_192 import battle_state
from tests.integration.test_ordinary_shove_ready_spell_receipts_208 import (
    BACKUP, DESTINATION, ORIGIN, SHOVER, THIRD, hp, prepare_casters, slots,
)
from tests.integration.test_ready_enemy_weapon_shield_counters_189 import capture, request
from tests.integration.test_ready_trigger_choice import choice as ready_choice
from tests.integration.test_weapon_shield_counterspell_186 import recorded_dice  # noqa: F401


pytestmark = pytest.mark.integration
TARGETS = ['target', 'backup']
CONTEST = [(20, 19), (20, 1)]
FIRE_DICE = [1, 2, 3, 4, 4, 3, 2, 5]
ALL_DICE = [*CONTEST, (20, 4), (20, 17), *((6, value) for value in FIRE_DICE)]


@pytest.mark.parametrize('mode', ['decline', 'counterspell', 'exhausted'])
async def test_direct_shove_ready_fireball_pauses_for_separate_enemy_absorb(
        client, db_session, maneuver_battle, combat_turn_intent, recorded_dice, monkeypatch, mode):
    if directory := os.environ.get('C224_EVIDENCE_DIR'):
        monkeypatch.setenv('C189_EVIDENCE_DIR', directory)
    session, combat, hero, shover, headers, _, _ = maneuver_battle
    url = f'/game/combat/{session.id}'
    holder, observer, _ = await prepare_casters(
        db_session, maneuver_battle, 'Fireball', 3,
        sequential=False, has_shield=False, multiplayer=False, dual=False, occupied=False)
    holder.spell_slots = {'3rd': 1}
    holder.equipment = {'gear': ['Component Pouch']}
    combat.entity_positions = {**combat.entity_positions, holder.id: {'x': 4, 'y': 4},
                               observer.id: {'x': 17, 'y': 6}}
    enemies = deepcopy(session.game_state['enemies'])
    defender_slots = {'1st': int(mode != 'exhausted'), '3rd': int(mode != 'exhausted')}
    for enemy in enemies:
        enemy.update(known_spells=[], prepared_spells=[], spell_slots={})
    defender = next(enemy for enemy in enemies if enemy['id'] == 'backup')
    defender.update(known_spells=['Absorb Elements'], prepared_spells=['Absorb Elements'],
                    spell_slots=defender_slots)
    session.game_state = {**session.game_state, 'enemies': enemies}
    outsider = User(id=str(uuid4()), username=f'c224-{uuid4().hex[:10]}', password_hash='unused')
    db_session.add(outsider)
    await db_session.commit()
    outsider_headers = {'Authorization': f'Bearer {create_token(outsider.id, outsider.username)}'}
    assert not resolve_counterspell_eligibility(reactor=observer, caster_id=holder.id, combat=combat)['can_counterspell']
    assert resolve_counterspell_eligibility(reactor=observer, caster_id='backup', combat=combat)['can_counterspell']

    async def native(label, route='', body=None, *, identity=headers, status=200):
        result = await request(client, f'{mode}-{label}', url + route, identity, body, status=status)
        if status == 200:
            assert_public(result)
            private = {'movement_receipts', 'enemy_ready_area_absorb', 'area_absorb_origins',
                       'area_absorb_roll_origin', 'enemy_absorb_target_absent'}
            for row in dictionaries(result):
                assert not private.intersection(row), private.intersection(row)
        return result

    async def snapshot():
        result = await battle_state(db_session, maneuver_battle)
        await db_session.refresh(holder)
        await db_session.refresh(observer)
        return {**result, 'held_slots': deepcopy(holder.spell_slots), 'concentration': holder.concentration,
                'observer_slots': deepcopy(observer.spell_slots)}

    def assert_contest(data):
        result = data.get('shove_result') or data
        assert result['request_id'] == shove['request_id']
        assert result['actor_id'] == shover.id and result['target_id'] == 'target'
        assert result['success'] and result['condition_result']['applied']
        assert result['attacker_roll']['d20'] == 19 and result['target_roll']['d20'] == 1
        return result

    rng, rolls = recorded_dice
    rng(d20=[19, 1, 4, 17], damage=FIRE_DICE)
    declaration = await combat_turn_intent(session.id, {'entity_id': holder.id, 'action_type': 'spell',
        'target_id': 'target', 'trigger': 'target_moves', 'spell_name': 'Fireball', 'spell_level': 3,
        'aoe_center': '12_6'})
    held = await native('original-ready', '/ready-action', declaration)
    armed = await snapshot()
    assert ready_spell_concentration_matches(armed['turns'][holder.id]['ready_action'], holder.concentration)
    assert held['turn_state']['action_used'] and not held['turn_state']['reaction_used']
    assert armed['held_slots'] == {'3rd': 0} and not rolls
    assert armed['positions']['target'] == ORIGIN
    passed = await native('end-before-shove', '/end-turn', await combat_turn_intent(session.id))
    assert passed['next_turn_index'] == 1
    shove = await combat_turn_intent(session.id, {'action_type': 'shove', 'shove_type': 'push', 'target_id': 'target'})
    moved = await native('original-shove', '/grapple-shove', shove)
    assert_contest(moved)
    first = await snapshot()
    assert first['positions']['target'] == DESTINATION and first['positions'][shover.id] == SHOVER
    assert first['positions']['backup'] == BACKUP and first['positions']['third'] == THIRD
    assert hp(first) == {'target': 100, 'backup': 100, 'third': 100}
    assert first['turns'][shover.id]['attacks_made'] == 1 and rolls == CONTEST
    assert not first['turns'].get('target', {}).get('movement_used', 0)
    assert await native('exact-before-ready-release', '/grapple-shove', shove) == moved
    capture(f'{mode}-observed-shove', {'contest': list(rolls), 'position': first['positions']['target'],
        'pending_movement': bool(moved.get('pending_movement')), 'prompt': moved.get('reaction_prompt')})
    assert moved['pending_movement'] and moved['reaction_prompt']['trigger'] == 'readied_spell'
    assert moved['reaction_prompt']['target_id'] == 'target' and moved['reaction_prompt']['reactor_character_id'] == holder.id
    frame = movement_frame(combat, 'target', 0)
    assert frame['kind'] == 'shove' and frame['phase'] == 'ready'
    release = ready_choice(holder, combat, moved['reaction_prompt'], 'ready_spell')
    stage = await native('original-release', '/reaction', release)
    frozen = await snapshot()
    original_shove = GrappleShoveRequest(**shove)
    anchors = [
        (turn_command_key(original_shove), shover.id, turn_command_payload(original_shove, 'grapple_shove')),
        (f"ready:{declaration['request_id']}", holder.id, ReadyActionRequest(**declaration).model_dump(exclude_none=True)),
        (f"reaction:{release['pending_reaction_id']}", holder.id, reaction_command_payload(ReactionRequest(**release))),
    ]
    fingerprints = {key: origin(session, combat, key, actor, payload) for key, actor, payload in anchors}
    capture(f'{mode}-observed-release', {'hp': hp(frozen), 'slots': slots(frozen), 'dice': list(rolls),
        'pending_counterspell': bool(stage.get('pending_counterspell')), 'original_fingerprints': fingerprints,
        'position': frozen['positions']['target'], 'attacks_made': frozen['turns'][shover.id]['attacks_made']})
    assert frozen['turns'][holder.id]['reaction_used'] and frozen['concentration'] is None
    assert frozen['held_slots'] == {'3rd': 0} and rolls == ALL_DICE
    assert await native('exact-first-release', '/reaction', release) == stage
    assert await snapshot() == frozen and rolls == ALL_DICE
    counter, final_child, saves = None, stage, None
    if mode != 'exhausted':
        assert stage.get('pending_counterspell') and stage['pending_movement'] and stage['pending_defense'], stage
        assert hp(frozen) == {'target': 100, 'backup': 100, 'third': 100}
        assert slots(frozen) == {'target': {}, 'backup': {'1st': 0, '3rd': 1}, 'third': {}}
        assert frozen['turns']['backup']['reaction_used']
        assert not frozen['turns'].get('target', {}).get('reaction_used')
        assert not frozen['turns'].get(observer.id, {}).get('reaction_used')
        assert frozen['observer_slots'] == {'3rd': 1}
        assert frozen['positions']['target'] == DESTINATION and frozen['turns'][shover.id]['attacks_made'] == 1
        window, = read_gameplay_state(session).adjudication.instant_counter_windows.values()
        assert window.caster_id == 'backup' and window.cast_state['movement_owner_id'] == 'target'
        assert window.cast_state['damage_key'] == 'area_damage'
        assert [(row.caster_id, row.side, row.spell_level) for row in window.stack] == [('backup', 'enemy', 1)]
        pending = window.cast_state['parent_frame']['context']['pending']
        area = pending['area_sequence']
        assert area['targets'] == TARGETS and area['index'] == 1 and area['results'] == []
        assert area['shared_damage']['raw'] == 24 and area['shared_damage']['dice']['base_roll']['rolls'] == FIRE_DICE
        saves = pending['save_resolution']['phase']['results']
        assert [(saves[key]['d20'], saves[key]['success']) for key in TARGETS] == [(4, False), (17, True)]
        assert pending['area_damage']['save_result'] == saves['backup'] and not pending['area_damage'].get('application')
        assert {binding['key']: combat_command_fingerprint(binding['payload'])
                for binding in window.cast_state['movement_receipts']} == fingerprints
        parent = await native('same-shove-waiting', '/grapple-shove', shove)
        assert_contest(parent)
        assert parent['pending_counterspell'] and parent['pending_movement']
        assert await native('same-shove-waiting-again', '/grapple-shove', shove) == parent
        board = await native('authorized-counter-board')
        prompt = board['turn_states'][observer.id]['pending_spell_reaction']
        assert prompt['caster_id'] == 'backup' and prompt['reactor_character_id'] == observer.id
        assert prompt['trigger'] == 'spell_cast' and prompt['spell_name'] in {'Absorb Elements', '吸收元素'}
        assert [item['spell_slot_level'] for item in prompt['options']] == [3]
        counter = counter_choice(observer, combat, prompt, mode,
                                 **({'spell_slot_level': 3} if mode == 'counterspell' else {}))
        await native('wrong-mover-as-defender', '/reaction', {**counter, 'target_id': 'target'}, status=409)
        await native('outside-session', '/reaction', counter, identity=outsider_headers, status=403)
        await native('changed-shove', '/grapple-shove', {**shove, 'shove_type': 'prone'}, status=409)
        assert await snapshot() == frozen and rolls == ALL_DICE
        if mode == 'counterspell':
            for key, clean in fingerprints.items():
                domain = read_gameplay_state(session)
                domain.adjudication.combat_commands[key].fingerprint = '0' * 64
                write_gameplay_state(session, domain)
                await db_session.commit()
                corrupt = await snapshot()
                await native(f'bad-{key.split(":")[0]}-fingerprint', '/reaction', counter, status=409)
                assert await snapshot() == corrupt and rolls == ALL_DICE
                domain = read_gameplay_state(session)
                domain.adjudication.combat_commands[key].fingerprint = clean
                write_gameplay_state(session, domain)
                await db_session.commit()
        final_child = await native('original-counter-choice', '/reaction', counter)

    terminal = await native('terminal-shove', '/grapple-shove', shove)
    assert_contest(terminal)
    assert not terminal.get('pending_counterspell') and not terminal.get('pending_movement')
    assert not final_child.get('pending_counterspell') and not final_child.get('pending_movement')
    assert terminal['attacker_roll'] == moved['attacker_roll'] and terminal['target_roll'] == moved['target_roll']
    (ready,) = terminal['ready_action_results']
    assert ready['actor_id'] == holder.id and ready['target_id'] == 'target' and ready['turn_state']['reaction_used']
    assert ready['actor_state']['concentration'] is None
    assert ready['dice_detail']['base_roll']['rolls'] == FIRE_DICE and ready['dice_detail']['base_roll']['total'] == 24
    inner = ready['target_results']
    assert [entry['target_id'] for entry in inner] == TARGETS
    if saves:
        assert [entry['save'] for entry in inner] == [saves[key] for key in TARGETS]
    damage = [24, 6 if mode == 'decline' else 12]
    assert [(entry['save']['ability'], entry['save']['d20'], entry['save']['success'], entry['damage'])
        for entry in inner] == [('dex', 4, False, damage[0]), ('dex', 17, True, damage[1])]
    assert ready['damage'] == sum(damage)
    if counter:
        effect, = ready['dice_detail']['enemy_absorptions']
        assert ready['reaction_effect'] == effect
        assert (effect['type'], effect['source'], effect['reactor_id'], effect['slot_used']) == (
            'absorb_elements', 'enemy_ready_spell', 'backup', '1st')
        assert effect['counterspelled'] is (mode == 'counterspell') and not effect['cancelled']
        assert (effect['original_damage'], effect['reduced_damage'], effect['damage_prevented']) == (
            12, damage[1], 12 - damage[1])
        child_root = assert_contest(final_child)
        assert child_root['ready_action_results'][0]['reaction_effect'] == effect
    else:
        assert not ready.get('reaction_effect') and not ready['dice_detail'].get('enemy_absorptions')
    final = await snapshot()
    assert hp(final) == {'target': 76, 'backup': 100 - damage[1], 'third': 100}
    assert slots(final) == {'target': {}, 'backup': {**defender_slots, '1st': 0}, 'third': {}}
    assert final['positions'][shover.id] == SHOVER and final['positions']['target'] == DESTINATION
    assert final['positions']['backup'] == BACKUP and final['positions']['third'] == THIRD
    assert final['turns'][shover.id]['attacks_made'] == 1 and not final['turns'][shover.id]['reaction_used']
    assert not final['turns'].get('target', {}).get('movement_used', 0)
    assert final['observer_slots'] == {'3rd': int(mode != 'counterspell')}
    assert bool(final['turns'].get(observer.id, {}).get('reaction_used')) is (mode == 'counterspell')
    assert final['held_slots'] == {'3rd': 0} and final['concentration'] is None
    assert not movement_frame(combat, 'target', 0) and not read_gameplay_state(session).adjudication.instant_counter_windows
    release_terminal = await native('terminal-release', '/reaction', release)
    assert not release_terminal.get('pending_counterspell') and not release_terminal.get('pending_movement')
    if counter:
        origin(session, combat, f"reaction:{counter['pending_reaction_id']}", observer.id,
               reaction_command_payload(ReactionRequest(**counter)))
    for attempt in (1, 2):
        assert await native(f'exact-terminal-shove-{attempt}', '/grapple-shove', shove) == terminal
        assert await native(f'exact-terminal-release-{attempt}', '/reaction', release) == release_terminal
        assert await native(f'exact-original-ready-{attempt}', '/ready-action', declaration) == held
        if counter:
            assert await native(f'exact-terminal-counter-{attempt}', '/reaction', counter) == final_child
    assert await snapshot() == final and rolls == ALL_DICE
    capture(f'{mode}-observed-terminal', {'hp': hp(final), 'slots': slots(final), 'dice': list(rolls),
        'position': final['positions']['target'], 'attacks_made': final['turns'][shover.id]['attacks_made'],
        'original_saves': [entry['save']['d20'] for entry in inner],
        'effects': ready['dice_detail'].get('enemy_absorptions', [])})
