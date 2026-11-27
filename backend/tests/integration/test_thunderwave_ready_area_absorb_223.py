"""A genuine Thunderwave push and a distinct enemy's defense keep both original spells."""
from copy import deepcopy
import os
from uuid import uuid4

import pytest

from api.auth import create_token
from api.combat.schemas import ReactionRequest, ReadyActionRequest, SpellConfirmRequest, SpellRollRequest
from models import User
from services.combat_command_service import combat_command_fingerprint
from services.combat_death_save_service import turn_token
from services.combat_movement_frame_service import movement_frame
from services.combat_reaction_command_service import reaction_command_payload
from services.combat_reaction_service import resolve_counterspell_eligibility
from services.combat_ready_spell_concentration_service import ready_spell_concentration_matches
from services.dnd_rules import calc_derived
from services.gameplay_domain import read_gameplay_state, write_gameplay_state
from tests.integration.test_authoritative_combat_spells import spell_battle  # noqa: F401
from tests.integration.test_banishment_pushing_aftermath import human_ready_source
from tests.integration.test_burning_hands_area_147 import burning_battle  # noqa: F401
from tests.integration.test_counterspell_check_210 import origin
from tests.integration.test_fireball_149_acceptance import assert_public, dictionaries
from tests.integration.test_long_casting_counterspell import choice as counter_choice
from tests.integration.test_ready_enemy_weapon_shield_counters_189 import capture, request
from tests.integration.test_ready_trigger_choice import choice as ready_choice
from tests.integration.test_thunderwave_area_148 import push_battle  # noqa: F401
from tests.integration.test_thunderwave_readied_fire_bolt_shield_counter_receipts_202 import mechanics_snapshot
from tests.integration.test_weapon_shield_counterspell_186 import recorded_dice  # noqa: F401


pytestmark = pytest.mark.integration
MOVER = 'target'
ABSORBER = 'still-archive-warden'
TARGETS = [MOVER, ABSORBER]
WAVE_DICE = [(20, 20), (20, 1), (8, 5), (8, 7)]
FIRE_DICE = [1, 2, 3, 4, 4, 3, 2, 5]
ALL_DICE = [*WAVE_DICE, (20, 4), (20, 17), *((6, value) for value in FIRE_DICE)]


def native_facts(state):
    enemies = {row['id']: row for row in state['game']['enemies']}
    return {'hp': [enemies[key]['hp_current'] for key in TARGETS],
            'slots': [enemies[key]['spell_slots'] for key in TARGETS],
            'positions': [state['positions'][key] for key in TARGETS],
            'reaction_used': [bool(state['turns'].get(key, {}).get('reaction_used')) for key in TARGETS],
            'fire_resistance': ['fire_resistance' in enemies[key]['conditions'] for key in TARGETS],
            'wave_slots': state['caster_slots'], 'held_slots': state['hold_slots'],
            'observer_slots': state['observer_slots'], 'sentinel_hp': state['sentinel_hp']}


@pytest.mark.parametrize('mode', ['decline', 'counterspell', 'both', 'exhausted'])
async def test_native_thunderwave_retains_the_paid_ready_fireball_while_its_other_target_absorbs(
        client, db_session, push_battle, combat_turn_intent, recorded_dice, monkeypatch, mode):
    if directory := os.environ.get('C223_EVIDENCE_DIR'):
        monkeypatch.setenv('C189_EVIDENCE_DIR', directory)
    session, caster, combat, headers, spell_body, sentinel = push_battle
    url = f'/game/combat/{session.id}'
    holder = await human_ready_source(db_session, session, combat, identity=str(uuid4()))
    observer = await human_ready_source(db_session, session, combat, identity=str(uuid4()))
    for actor in (holder, observer):
        actor.char_class, actor.subclass, actor.level = 'Wizard', None, 5
        actor.ability_scores = {**actor.ability_scores, 'int': 16}
        actor.derived = calc_derived('Wizard', 5, actor.ability_scores)
        actor.equipment, actor.conditions, actor.class_resources = {}, [], {}
    holder.name = 'Readied Fireball Wizard'
    holder.known_spells = holder.prepared_spells = ['Fireball']
    holder.spell_slots = {'3rd': 1}
    holder.equipment = {'gear': ['Component Pouch']}
    observer.name = 'Counterspell Observer'
    observer.known_spells = observer.prepared_spells = ['Counterspell']
    observer.spell_slots = {'3rd': 1}
    caster.known_spells = caster.prepared_spells = ['Thunderwave']
    caster.spell_slots = {'1st': 3}
    sentinel.class_resources = {'indomitable_remaining': 0}

    mover = deepcopy(session.game_state['enemies'][0])
    mover.update(name='Pushed scout', size='Medium', equipment={}, class_resources={}, conditions=[],
        condition_durations={}, immunities=['thunder'], concentration=None, known_spells=[], prepared_spells=[],
        spell_slots={}, ability_scores=dict(str=10, dex=10, con=10, int=10, wis=10, cha=10))
    slots = {'1st': int(mode != 'exhausted'), '3rd': int(mode != 'exhausted')}
    if mode == 'both':
        mover.update(char_class='Wizard', level=5, known_spells=['Absorb Elements'],
                     prepared_spells=['Absorb Elements'], spell_slots=deepcopy(slots))
    absorber = {**deepcopy(mover), 'id': ABSORBER, 'name': 'Still archive warden', 'hp_current': 100,
        'char_class': 'Wizard', 'level': 5, 'immunities': [], 'known_spells': ['Absorb Elements'],
        'prepared_spells': ['Absorb Elements'], 'spell_slots': slots}
    session.game_state = {**session.game_state, 'enemies': [mover, absorber]}
    combat.grid_data = {}
    combat.entity_positions = {
        caster.id: {'x': 2, 'y': 5}, sentinel.id: {'x': 3, 'y': 6}, MOVER: {'x': 3, 'y': 5},
        ABSORBER: {'x': 10, 'y': 5}, holder.id: {'x': 3, 'y': 10}, observer.id: {'x': 16, 'y': 5},
    }
    combat.turn_order = [*combat.turn_order, {'character_id': ABSORBER, 'name': absorber['name'], 'is_enemy': True},
        {'character_id': observer.id, 'name': observer.name},
        {'character_id': holder.id, 'name': holder.name, 'is_player': True}]
    combat.current_turn_index = len(combat.turn_order) - 1
    outsider = User(id=str(uuid4()), username=f'c223-{uuid4().hex[:10]}', password_hash='unused')
    db_session.add(outsider)
    await db_session.commit()
    outsider_headers = {'Authorization': f'Bearer {create_token(outsider.id, outsider.username)}'}
    for friend in (caster, holder):
        assert not resolve_counterspell_eligibility(reactor=observer, caster_id=friend.id, combat=combat)['can_counterspell']
    assert resolve_counterspell_eligibility(reactor=observer, caster_id=ABSORBER, combat=combat)['can_counterspell']

    async def native(label, route='', payload=None, *, identity=headers, status=200):
        result = await request(client, f'{mode}-{label}', url + route, identity, payload, status=status)
        if status == 200:
            assert_public(result)
            for row in dictionaries(result):
                private = {'movement_receipts', 'enemy_ready_area_absorb', 'area_absorb_origins',
                           'area_absorb_roll_origin', 'enemy_absorb_target_absent'}
                assert not private.intersection(row), private.intersection(row)
        return result

    def original_wave(result):
        rows = result['target_results']
        assert [row['target_id'] for row in rows] == [sentinel.id, MOVER]
        assert [(row['save']['ability'], row['save']['d20'], row['save']['success'], row['damage'])
                for row in rows] == [('con', 20, True, 6), ('con', 1, False, 0)]
        detail = result.get('dice_detail') or result['dice_result']['dice']
        assert detail['base_roll']['rolls'] == [5, 7]
        return rows[-1]

    rng, rolls = recorded_dice
    rng(d20=[20, 1, 4, 17], damage=[5, 7, *FIRE_DICE])
    declaration = await combat_turn_intent(session.id, {'entity_id': holder.id, 'action_type': 'spell',
        'target_id': MOVER, 'trigger': 'target_moves', 'trigger_match': 'any_movement',
        'spell_name': 'Fireball', 'spell_level': 3, 'aoe_center': '8_5'})
    held = await native('original-ready', '/ready-action', declaration)
    assert held['turn_state']['action_used'] and not held['turn_state']['reaction_used'] and not rolls
    await db_session.refresh(combat)
    await db_session.refresh(holder)
    assert ready_spell_concentration_matches(combat.turn_states[holder.id]['ready_action'], holder.concentration)
    assert holder.spell_slots == {'3rd': 0}
    passed = await native('end-before-wave', '/end-turn', await combat_turn_intent(session.id))
    assert passed['next_turn_index'] == 0
    await db_session.refresh(combat)
    proposal = {**spell_body, 'expected_turn_token': turn_token(combat), 'request_id': str(uuid4()),
        'area_face_offset_ft': 5}
    proposed = await native('original-wave-proposal', '/spell-roll', proposal)
    assert not rolls
    confirm = {'pending_spell_id': proposed['pending_spell_id']}
    opened = await native('original-wave-confirm', '/spell-confirm', confirm)
    first_leg = original_wave(opened)['forced_movement']
    assert opened['pending_movement'] and not opened.get('pending_counterspell')
    assert first_leg['path'] == [{'x': 4, 'y': 5}]
    first = await mechanics_snapshot(db_session, push_battle, holder, observer)
    assert native_facts(first) == {'hp': [100, 100], 'slots': [mover['spell_slots'], slots],
        'positions': [{'x': 4, 'y': 5}, {'x': 10, 'y': 5}], 'reaction_used': [False, False],
        'fire_resistance': [False, False], 'wave_slots': {'1st': 2}, 'held_slots': {'3rd': 0},
        'observer_slots': {'3rd': 1}, 'sentinel_hp': 94}
    assert rolls == WAVE_DICE
    frame = movement_frame(combat, MOVER, 0)
    assert frame['kind'] == 'area_push' and frame['source']['caster_id'] == caster.id
    trigger_board = await native('held-trigger-board')
    trigger = trigger_board['turn_states'][holder.id]['pending_ready_trigger']
    assert trigger['target_id'] == MOVER and trigger['trigger'] == 'readied_spell'
    assert await native('exact-before-release-wave', '/spell-confirm', confirm) == opened
    release = ready_choice(holder, combat, trigger, 'ready_spell')
    stage = await native('original-release', '/reaction', release)
    paused = await mechanics_snapshot(db_session, push_battle, holder, observer)
    observed = native_facts(paused)
    anchor_payloads = [
        (f"ready:{declaration['request_id']}", holder.id, ReadyActionRequest(**declaration).model_dump(exclude_none=True)),
        (f"spell-roll:{proposal['request_id']}", caster.id, SpellRollRequest(**proposal).model_dump(
            exclude={'d20_value', 'second_d20_value', 'ray_targeting', 'spell_damage_type'})),
        (f"spell-confirm:{confirm['pending_spell_id']}", caster.id, SpellConfirmRequest(**confirm).model_dump(
            exclude={'damage_values', 'bardic_inspiration_roll'})),
        (f"reaction:{release['pending_reaction_id']}", holder.id, reaction_command_payload(ReactionRequest(**release))),
    ]
    origins = {key: origin(session, combat, key, actor, payload) for key, actor, payload in anchor_payloads}
    capture(f'{mode}-observed-release', {**observed, 'rolls': list(rolls), 'original_fingerprints': origins,
        'pending_counterspell': bool(stage.get('pending_counterspell')),
        'pending_movement': bool(stage.get('pending_movement'))})
    assert paused['turns'][holder.id]['reaction_used'] and paused['hold_concentration'] is None
    assert rolls == ALL_DICE
    assert await native('exact-first-release', '/reaction', release) == stage
    assert await mechanics_snapshot(db_session, push_battle, holder, observer) == paused and rolls == ALL_DICE
    choices = []
    settled = stage
    stored_saves = None
    eligible = [] if mode == 'exhausted' else TARGETS if mode == 'both' else [ABSORBER]
    for defender in eligible:
        paused = await mechanics_snapshot(db_session, push_battle, holder, observer)
        observed = native_facts(paused)
        assert settled.get('pending_counterspell') and settled['pending_movement'] and settled['pending_defense'], settled
        expected_paid = [key in eligible[:len(choices) + 1] for key in TARGETS]
        expected_slots = [({**slot, '1st': 0} if paid else slot) for slot, paid in
                          zip([mover['spell_slots'], slots], expected_paid, strict=True)]
        assert observed == {'hp': [100, 100], 'slots': expected_slots,
            'positions': [{'x': 4, 'y': 5}, {'x': 10, 'y': 5}], 'reaction_used': expected_paid,
            'fire_resistance': [bool(choices), False], 'wave_slots': {'1st': 2}, 'held_slots': {'3rd': 0},
            'observer_slots': {'3rd': 1}, 'sentinel_hp': 94}
        (window,) = read_gameplay_state(session).adjudication.instant_counter_windows.values()
        assert window.caster_id == defender and window.cast_state['movement_owner_id'] == MOVER
        assert window.cast_state['damage_key'] == 'area_damage'
        assert [(frame.caster_id, frame.side, frame.spell_level) for frame in window.stack] == [(defender, 'enemy', 1)]
        pending = window.cast_state['parent_frame']['context']['pending']
        area = pending['area_sequence']
        assert area['targets'] == TARGETS and area['index'] == TARGETS.index(defender) and area['results'] == []
        assert area['shared_damage']['raw'] == 24 and area['shared_damage']['dice']['base_roll']['rolls'] == FIRE_DICE
        saves = pending['save_resolution']['phase']['results']
        assert pending['area_damage']['save_result'] == saves[defender] and not pending['area_damage'].get('application')
        if stored_saves is not None:
            assert saves == stored_saves
        stored_saves = saves
        assert [(stored_saves[key]['d20'], stored_saves[key]['success']) for key in TARGETS] == [(4, False), (17, True)]
        bound = {row['key']: combat_command_fingerprint(row['payload'])
                 for row in window.cast_state['movement_receipts']}
        assert all(bound.get(key) == value for key, value in origins.items())
        parent = await native(f'same-wave-waiting-{defender}', '/spell-confirm', confirm)
        waiting_path = original_wave(parent)['forced_movement']
        assert parent['pending_counterspell'] and parent['pending_movement']
        assert waiting_path['path'] == [{'x': 4, 'y': 5}]
        assert await native(f'same-wave-waiting-again-{defender}', '/spell-confirm', confirm) == parent
        board = await native(f'authorized-counter-board-{defender}')
        prompt = board['turn_states'][observer.id]['pending_spell_reaction']
        assert prompt['caster_id'] == defender and prompt['reactor_character_id'] == observer.id
        assert prompt['trigger'] == 'spell_cast' and prompt['spell_name'] in {'Absorb Elements', '吸收元素'}
        assert prompt['spell_level'] == 1 and [option['spell_slot_level'] for option in prompt['options']] == [3]
        verify_before_payment = dict(origins) if mode == 'counterspell' else {}
        if choices:
            earlier = await native('earlier-choice-at-second-window', '/reaction', choices[0])
            assert earlier == settled and earlier['reaction_prompt'] == prompt
            recovered = await native('original-release-at-second-window', '/reaction', release)
            assert recovered['reaction_prompt'] == prompt and recovered['pending_counterspell']
            earlier_key = f"reaction:{choices[0]['pending_reaction_id']}"
            earlier_fp = origin(session, combat, earlier_key, observer.id,
                                reaction_command_payload(ReactionRequest(**choices[0])))
            assert bound[earlier_key] == earlier_fp
            verify_before_payment[earlier_key] = earlier_fp
            capture('both-prior-real-child', {'key': earlier_key, 'fingerprint': earlier_fp, 'bound': bound})
        counter = counter_choice(observer, combat, prompt, 'counterspell' if mode == 'counterspell' else 'decline',
                                 **({'spell_slot_level': 3} if mode == 'counterspell' else {}))
        incorrect = ABSORBER if defender == MOVER else MOVER
        await native(f'wrong-defender-{defender}', '/reaction', {**counter, 'target_id': incorrect}, status=409)
        await native(f'outside-session-{defender}', '/reaction', counter, identity=outsider_headers, status=403)
        assert await mechanics_snapshot(db_session, push_battle, holder, observer) == paused and rolls == ALL_DICE
        for key, fingerprint in verify_before_payment.items():
            current = read_gameplay_state(session)
            current.adjudication.combat_commands[key].fingerprint = '0' * 64
            write_gameplay_state(session, current)
            await db_session.commit()
            altered = await mechanics_snapshot(db_session, push_battle, holder, observer)
            label = 'previous-child' if choices else key.split(':')[0]
            await native(f'wrong-{label}-fingerprint', '/reaction', counter, status=409)
            assert await mechanics_snapshot(db_session, push_battle, holder, observer) == altered
            assert rolls == ALL_DICE
            current = read_gameplay_state(session)
            current.adjudication.combat_commands[key].fingerprint = fingerprint
            write_gameplay_state(session, current)
            await db_session.commit()
        settled = await native(f'original-observer-choice-{defender}', '/reaction', counter)
        choices.append(counter)

    assert not settled.get('pending_counterspell') and not settled.get('pending_movement')
    terminal = await native('terminal-wave', '/spell-confirm', confirm)
    route = original_wave(terminal)['forced_movement']
    assert not terminal.get('pending_counterspell') and not terminal.get('pending_movement')
    assert route['path'] == [{'x': 4, 'y': 5}, {'x': 5, 'y': 5}] and route['distance_ft'] == 10
    (ready,) = route['ready_action_results']
    assert ready['actor_id'] == holder.id and ready['target_id'] == MOVER
    assert ready['turn_state']['reaction_used'] and ready['actor_state']['concentration'] is None
    assert ready['dice_detail']['base_roll']['rolls'] == FIRE_DICE and ready['dice_detail']['base_roll']['total'] == 24
    inner = ready['target_results']
    assert [row['target_id'] for row in inner] == TARGETS
    if stored_saves:
        assert [row['save'] for row in inner] == [stored_saves[key] for key in TARGETS]
    damage = {'decline': [24, 6], 'counterspell': [24, 12], 'both': [12, 6], 'exhausted': [24, 12]}[mode]
    assert [(row['save']['ability'], row['save']['d20'], row['save']['success'], row['damage'])
            for row in inner] == [('dex', 4, False, damage[0]), ('dex', 17, True, damage[1])]
    assert ready['damage'] == sum(damage) and [row['new_hp'] for row in inner] == [100 - value for value in damage]
    if choices:
        effects = ready['dice_detail']['enemy_absorptions']
        assert [item['reactor_id'] for item in effects] == eligible
        effect = effects[-1]
        if mode == 'both':
            assert (effects[0]['original_damage'], effects[0]['reduced_damage']) == (24, 12)
        chosen_ready, = original_wave(settled)['forced_movement']['ready_action_results']
        assert effect == ready['reaction_effect'] == chosen_ready['reaction_effect']
        operator_fields = {'caster_turn_state', 'pending_reaction_id', 'reaction_resolved', 'reaction_type',
                           'turn_state', 'remaining_slots'}
        assert {key: value for key, value in terminal.items() if key not in operator_fields} == {
            key: value for key, value in settled.items() if key not in operator_fields}
        assert terminal['remaining_slots'] == {'1st': 2} and terminal['turn_state']['action_used']
        paid_counter = mode == 'counterspell'
        assert settled['remaining_slots'] == {'3rd': int(not paid_counter)}
        assert settled['turn_state']['reaction_used'] is paid_counter
        assert (effect['type'], effect['source'], effect['reactor_id'], effect['slot_used']) == (
            'absorb_elements', 'enemy_ready_spell', ABSORBER, '1st')
        assert effect['counterspelled'] is (mode == 'counterspell') and not effect['cancelled']
        assert (effect['original_damage'], effect['reduced_damage'], effect['damage_prevented']) == (
            12, damage[1], 12 - damage[1])
    else:
        assert not ready.get('reaction_effect') and not ready['dice_detail'].get('enemy_absorptions')
    final = await mechanics_snapshot(db_session, push_battle, holder, observer)
    assert native_facts(final) == {
        'hp': [100 - value for value in damage],
        'slots': [({**slot, '1st': 0} if key in eligible else slot)
                  for key, slot in zip(TARGETS, [mover['spell_slots'], slots], strict=True)],
        'positions': [{'x': 5, 'y': 5}, {'x': 10, 'y': 5}], 'reaction_used': [key in eligible for key in TARGETS],
        'fire_resistance': [mode == 'both', mode in {'decline', 'both'}], 'wave_slots': {'1st': 2}, 'held_slots': {'3rd': 0},
        'observer_slots': {'3rd': int(mode != 'counterspell')}, 'sentinel_hp': 94}
    assert bool(final['turns'].get(observer.id, {}).get('reaction_used')) is (mode == 'counterspell')
    assert not movement_frame(combat, MOVER, 0) and not read_gameplay_state(session).adjudication.instant_counter_windows
    assert rolls == ALL_DICE
    for counter in choices:
        origin(session, combat, f"reaction:{counter['pending_reaction_id']}", observer.id,
               reaction_command_payload(ReactionRequest(**counter)))
    finished_release = await native('terminal-release', '/reaction', release)
    assert not finished_release.get('pending_counterspell') and not finished_release.get('pending_movement')
    for attempt in (1, 2):
        assert await native(f'exact-terminal-wave-{attempt}', '/spell-confirm', confirm) == terminal
        assert await native(f'exact-terminal-release-{attempt}', '/reaction', release) == finished_release
        assert await native(f'exact-original-ready-{attempt}', '/ready-action', declaration) == held
    for number, counter in enumerate(choices):
        child = await native(f'terminal-counter-{number}', '/reaction', counter)
        assert not child.get('pending_counterspell') and not child.get('pending_movement')
        assert original_wave(child)['forced_movement'] == route
        for attempt in (1, 2):
            assert await native(f'exact-terminal-counter-{number}-{attempt}', '/reaction', counter) == child
    assert await native('exact-original-proposal', '/spell-roll', proposal) == proposed
    assert await mechanics_snapshot(db_session, push_battle, holder, observer) == final and rolls == ALL_DICE
    capture(f'{mode}-observed-terminal', {**native_facts(final), 'wave_path': route['path'],
        'outer_saves': [20, 1], 'inner_saves': [row['save']['d20'] for row in inner],
        'rolled_dice': list(rolls), 'enemy_absorptions': ready['dice_detail'].get('enemy_absorptions', [])})
