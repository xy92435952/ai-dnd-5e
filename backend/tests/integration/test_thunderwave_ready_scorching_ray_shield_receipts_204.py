"""Thunderwave holds actual Ready rays, their attack dice, and their native receipts."""
from copy import deepcopy
from datetime import datetime, timezone
import os
from uuid import uuid4

import pytest

from api.auth import create_token
from api.combat.schemas import ReactionRequest, ReadyActionRequest, SpellConfirmRequest, SpellRollRequest
from models import SessionMember, User
from services.character_control_service import set_character_control
from services.combat_command_service import combat_command_fingerprint, combat_receipt
from services.combat_death_save_service import turn_token
from services.combat_movement_frame_service import movement_frame
from services.combat_reaction_command_service import reaction_command_payload
from services.combat_reaction_service import resolve_counterspell_eligibility
from services.combat_ready_spell_concentration_service import ready_spell_concentration_matches
from services.combat_ready_spell_hit_service import FRAME
from services.dnd_rules import calc_derived
from services.enemy_shield_service import enemy_shield_payment_choice
from services.gameplay_domain import read_gameplay_state, write_gameplay_state
from tests.integration.test_authoritative_combat_spells import spell_battle  # noqa: F401
from tests.integration.test_banishment_pushing_aftermath import human_ready_source
from tests.integration.test_burning_hands_area_147 import burning_battle  # noqa: F401
from tests.integration.test_long_casting_counterspell import choice as counter_choice
from tests.integration.test_ray_target_choice import choice as ray_choice
from tests.integration.test_ready_enemy_weapon_shield_counters_189 import capture, request
from tests.integration.test_ready_trigger_choice import choice as ready_choice
from tests.integration.test_thunderwave_area_148 import push_battle  # noqa: F401
from tests.integration.test_thunderwave_enemy_ready_shield_counter_receipts_193 import wave_facts
from tests.integration.test_thunderwave_readied_magic_missile_shield_counter_receipts_203 import snapshot
from tests.integration.test_weapon_shield_counterspell_186 import recorded_dice  # noqa: F401


FIRST = {'x': 4, 'y': 5}
LAST = {'x': 5, 'y': 5}
WAVE_DICE = [(20, 20), (20, 1), (8, 5), (8, 7)]
FIRST_BEAM = [(20, 14), (6, 2), (6, 3)]
DEFENSE_DIE = (20, 10)
DEFENSE_DAMAGE = [(6, 3), (6, 4)]


async def prepare_wizards(db, battle, sequential, has_shield, multiplayer):
    session, caster, combat, headers, _, sentinel = battle
    holder = await human_ready_source(db, session, combat, identity=str(uuid4()))
    observer = await human_ready_source(db, session, combat, identity=str(uuid4()))
    counter_headers = headers
    if multiplayer:
        member = User(id=str(uuid4()), username=f'beam-204-{uuid4().hex[:8]}', password_hash='unused')
        db.add(member)
        await db.flush()
        session.host_user_id, session.is_multiplayer = caster.user_id, True
        observer.user_id, observer.is_player = member.id, True
        set_character_control(session, observer, user_id=member.id)
        now = datetime.now(timezone.utc).replace(tzinfo=None)
        db.add_all([
            SessionMember(session_id=session.id, user_id=caster.user_id, character_id=caster.id,
                          role='host', last_seen_at=now),
            SessionMember(session_id=session.id, user_id=member.id, character_id=observer.id,
                          role='player', last_seen_at=now),
        ])
        counter_headers = {'Authorization': f'Bearer {create_token(member.id, member.username)}'}
    for character in (holder, observer):
        character.char_class, character.subclass, character.level = 'Wizard', None, 5
        character.ability_scores = {**character.ability_scores, 'int': 16}
        character.derived = calc_derived('Wizard', 5, character.ability_scores)
        character.equipment, character.class_resources, character.cantrips = {}, {}, []
    holder.name = 'Readied Ray Wizard'
    holder.known_spells = holder.prepared_spells = ['Scorching Ray']
    holder.spell_slots = {'2nd': 2}
    observer.name = 'Counterspell Observer'
    observer.known_spells = observer.prepared_spells = ['Counterspell']
    observer.spell_slots = {'3rd': 1}
    caster.known_spells = caster.prepared_spells = ['Thunderwave']
    caster.spell_slots = {'1st': 3}
    sentinel.class_resources = {'indomitable_remaining': 0}

    mover = deepcopy(session.game_state['enemies'][0])
    mover.update(name='Pushed Wizard', char_class='Wizard', level=5, size='Medium',
                 equipment={}, class_resources={}, conditions=[], condition_durations={}, concentration=None,
                 ability_scores={'str': 10, 'dex': 10, 'con': 10, 'int': 16, 'wis': 10, 'cha': 10},
                 known_spells=['Shield'], prepared_spells=['Shield'])
    mover['derived']['ac'] = 15
    backup = {**deepcopy(mover), 'id': 'backup', 'name': 'Unmoved Wizard', 'hp_current': 100}
    mover['spell_slots'] = {'1st': int(has_shield and not sequential)}
    backup['spell_slots'] = {'1st': int(has_shield and sequential)}
    session.game_state = {**session.game_state, 'enemies': [mover, backup]}
    combat.grid_data = {}
    combat.entity_positions = {
        caster.id: {'x': 2, 'y': 5}, sentinel.id: {'x': 3, 'y': 6}, 'target': {'x': 3, 'y': 5},
        'backup': {'x': 8, 'y': 5}, holder.id: {'x': 6, 'y': 4}, observer.id: {'x': 15, 'y': 17},
    }
    combat.turn_order = [*combat.turn_order, {'character_id': 'backup', 'name': backup['name'], 'is_enemy': True},
        {'character_id': observer.id, 'name': observer.name, 'is_player': multiplayer},
        {'character_id': holder.id, 'name': holder.name, 'is_player': True}]
    combat.current_turn_index = len(combat.turn_order) - 1
    await db.commit()
    for original_caster in (caster, holder):
        sight = resolve_counterspell_eligibility(reactor=observer, caster_id=original_caster.id, combat=combat)
        assert sight['distance_ft'] == 65 and not sight['can_counterspell']
    return holder, observer, counter_headers


def receipt_for(session, combat, key, actor, payload):
    row = combat_receipt(session, key)
    assert row.actor_character_id == actor and row.combat_id == combat.id
    assert row.fingerprint == combat_command_fingerprint(payload)
    return row.fingerprint


def reaction_origin(command, actor):
    return (f"reaction:{command['pending_reaction_id']}", actor,
            reaction_command_payload(ReactionRequest(**command)))


def ready_rows(response, sentinel):
    wave = wave_facts(response, sentinel)
    movement = wave['forced_movement']
    ready, = movement['ready_action_results']
    return wave, movement, ready


def enemy_facts(state):
    return {row['id']: row['hp_current'] for row in state['game']['enemies']}


def slot_facts(state):
    return {row['id']: row['spell_slots'] for row in state['game']['enemies']}


@pytest.mark.integration
@pytest.mark.parametrize('targeting,defense,third', [
    ('planned', 'decline', 'automatic'),
    ('planned', 'counterspell', 'automatic'),
    ('planned', 'exhausted', 'automatic'),
    ('sequential', 'decline', 'shielded-target'),
    ('sequential', 'counterspell', 'continue'),
    ('sequential', 'counterspell', 'stop'),
    ('sequential', 'exhausted', 'stop'),
])
async def test_native_thunderwave_keeps_actual_ready_ray_and_all_original_receipts(
        client, db_session, push_battle, combat_turn_intent, recorded_dice, monkeypatch, targeting, defense, third):
    session, caster, combat, headers, spell_body, sentinel = push_battle
    label = f'wave-ray-{targeting}-{defense}-{third}'
    if directory := os.environ.get('C204_EVIDENCE_DIR'):
        monkeypatch.setenv('C189_EVIDENCE_DIR', directory)
    sequential = targeting == 'sequential'
    blocked, countered = defense == 'decline', defense == 'counterspell'
    has_shield = defense != 'exhausted'
    multiplayer = sequential and third == 'continue'
    defender = 'backup' if sequential else 'target'
    holder, observer, counter_headers = await prepare_wizards(
        db_session, push_battle, sequential, has_shield, multiplayer)
    url = f'/game/combat/{session.id}'

    async def raw(name, endpoint, body=None, *, status=200, auth=headers):
        return await request(client, f'{label}-{name}', url + endpoint, auth, body, status=status)

    async def state():
        return await snapshot(db_session, push_battle, holder, observer, None)

    rng, rolls = recorded_dice
    if sequential:
        attack_dice = [14, 10] + {'shielded-target': [9], 'continue': [14], 'stop': []}[third]
        damage_dice = [2, 3, 3, 4] + ([5, 6] if third == 'continue' else [])
    else:
        attack_dice = [10, 1, 1]
        damage_dice = [3, 4]
    rng(d20=[20, 1, *attack_dice], damage=[5, 7, *damage_dice])

    declaration = await combat_turn_intent(session.id, {'entity_id': holder.id, 'action_type': 'spell',
        'target_id': 'target', 'trigger': 'target_moves', 'spell_name': 'Scorching Ray', 'spell_level': 2,
        'ray_targeting': targeting})
    declared = await raw('declare', '/ready-action', declaration)
    initial = await state()
    assert initial['ready_slots'] == {'2nd': 1} and not rolls
    assert ready_spell_concentration_matches(initial['turns'][holder.id]['ready_action'], holder.concentration)
    assert declared['turn_state']['action_used'] and not declared['turn_state']['reaction_used']
    ended = await raw('end', '/end-turn', await combat_turn_intent(session.id))
    assert ended['next_turn_index'] == 0
    await db_session.refresh(combat)
    proposal = {**spell_body, 'expected_turn_token': turn_token(combat), 'request_id': str(uuid4()),
                'area_face_offset_ft': 5}
    proposed = await raw('wave-roll', '/spell-roll', proposal)
    assert not rolls
    confirm = {'pending_spell_id': proposed['pending_spell_id']}
    paid = await raw('wave-confirm', '/spell-confirm', confirm)
    before_release = await state()
    assert paid['pending_movement'] and before_release['positions']['target'] == FIRST
    assert before_release['positions']['backup'] == {'x': 8, 'y': 5}
    assert enemy_facts(before_release) == {'target': 88, 'backup': 100}
    assert before_release['caster_slots'] == {'1st': 2} and before_release['sentinel_hp'] == 94
    assert [(row['save']['ability'], row['save']['d20'], row['save']['success'], row['damage'])
            for row in paid['target_results']] == [('con', 20, True, 6), ('con', 1, False, 12)]
    assert paid['dice_detail']['base_roll']['rolls'] == [5, 7] and rolls == WAVE_DICE
    original_frame = movement_frame(combat, 'target', 0)
    assert original_frame['kind'] == 'area_push' and original_frame['source']['caster_id'] == caster.id
    sight = resolve_counterspell_eligibility(reactor=observer, caster_id=defender, combat=combat)
    assert sight['distance_ft'] == 60 and sight['can_counterspell']
    shield_owner = before_release['game']['enemies'][int(sequential)]
    assert enemy_shield_payment_choice(session, combat, shield_owner,
        {'d20': 10, 'attack_total': 16, 'target_ac': 15, 'hit': True}) == (('1st', 1) if has_shield else None)

    board = await raw('owned-release', '')
    prompt = board['turn_states'][holder.id]['pending_ready_trigger']
    assert prompt['trigger'] == 'readied_spell' and prompt['target_id'] == 'target'
    release = ready_choice(holder, combat, prompt, 'ready_spell')
    released = await raw('release', '/reaction', release)
    if sequential:
        chooser = released['reaction_prompt']
        assert released['pending_movement'] and chooser['trigger'] == 'ray_target_choice'
        assert chooser['ray_progress'] == {'current': 2, 'total': 3}
        assert 'backup' in {entry['target_id'] for entry in chooser['options']}
        first_complete = await state()
        first_beam, = first_complete['turns'][holder.id][FRAME]['context']['pending']['ray_sequence']['results']
        assert (first_beam['target_id'], first_beam['attack_roll']['d20'], first_beam['damage']) == ('target', 14, 5)
        assert enemy_facts(first_complete) == {'target': 83, 'backup': 100}
        assert rolls == WAVE_DICE + FIRST_BEAM
        second = ray_choice(holder, combat, chooser, 'ray_target', 'backup')
        if multiplayer:
            await raw('guest-cannot-select-second-ray', '/reaction', second, status=403, auth=counter_headers)
            assert await state() == first_complete and rolls == WAVE_DICE + FIRST_BEAM
        stage = await raw('select-second', '/reaction', second)
    else:
        stage = released

    checkpoint = await state()
    wave_pending = await raw('wave-after-defense-roll', '/spell-confirm', confirm)
    wave, route, ready = ready_rows(wave_pending, sentinel)
    assert wave['damage'] == 12 and wave_pending['dice_detail']['base_roll'] == paid['dice_detail']['base_roll']
    assert checkpoint['sentinel_hp'] == 94 and checkpoint['caster_slots'] == {'1st': 2}
    assert checkpoint['ready_slots'] == {'2nd': 1} and checkpoint['ready_hold'] is None
    assert ready['actor_id'] == holder.id
    origins = [
        (f"ready:{declaration['request_id']}", holder.id, ReadyActionRequest(**declaration).model_dump(exclude_none=True)),
        (f"spell-roll:{proposal['request_id']}", caster.id, SpellRollRequest(**proposal).model_dump(
            exclude={'d20_value', 'second_d20_value', 'ray_targeting', 'spell_damage_type'})),
        (f"spell-confirm:{confirm['pending_spell_id']}", caster.id, SpellConfirmRequest(**confirm).model_dump(
            exclude={'damage_values', 'bardic_inspiration_roll'})),
        reaction_origin(release, holder.id),
    ]
    if sequential:
        origins.append(reaction_origin(second, holder.id))
    fingerprints = {key: receipt_for(session, combat, key, actor, payload) for key, actor, payload in origins}
    facts = {
        'hp': enemy_facts(checkpoint), 'slots': slot_facts(checkpoint), 'expected_defender': defender,
        'positions': {key: checkpoint['positions'][key] for key in ('target', 'backup')},
        'wave_unchanged': wave['damage'] == 12, 'sentinel_hp': checkpoint['sentinel_hp'],
        'dice': list(rolls), 'completed_rays': (ready.get('dice_detail') or {}).get('rays', []),
        'fingerprints': fingerprints, 'prompt': stage.get('reaction_prompt'),
        'pending_counterspell': bool(stage.get('pending_counterspell')),
        'pending_movement': bool(stage.get('pending_movement')),
    }
    capture(f'{label}-observed', facts)

    shield = None
    after_attack = WAVE_DICE + (FIRST_BEAM if sequential else []) + [DEFENSE_DIE]
    if has_shield:
        assert facts['pending_counterspell'] and facts['pending_movement'], facts
        assert stage['pending_defense'] and not stage.get('pending_damage')
        assert facts['hp'] == {'target': 83 if sequential else 88, 'backup': 100}
        assert facts['slots'] == {'target': {'1st': 0}, 'backup': {'1st': 0}} and rolls == after_attack
        assert route['path'] == [FIRST] and checkpoint['positions']['target'] == FIRST
        assert ready['target_id'] == 'target'
        assert checkpoint['turns'][defender]['reaction_used'] and checkpoint['turns'][holder.id]['reaction_used']
        original_hit = checkpoint['turns'][holder.id][FRAME]
        pending = original_hit['context']['pending']
        preserved = pending['attack_roll']
        assert (preserved['d20'], preserved['attack_total'], preserved['target_ac']) == (10, 16, 15)
        assert preserved['hit'] and not preserved['disadvantage']
        seq = pending['ray_sequence']
        assert seq['index'] == int(sequential)
        if sequential:
            assert seq['selected_index'] == 1 and seq['targets'] == ['target', 'backup', 'target']
            assert seq['results'] == [first_beam]
        else:
            assert seq['targets'] == ['target'] * 3 and not seq['results']
        window, = read_gameplay_state(session).adjudication.instant_counter_windows.values()
        assert window.caster_id == defender and window.cast_state['movement_owner_id'] == 'target'
        assert window.cast_state['parent_frame'] == original_hit and original_hit['target_id'] == 'target'
        assert window.cast_state['target_position'] == checkpoint['positions'][defender]
        assert window.cast_state['movement_position'] == FIRST
        assert [(entry.caster_id, entry.side, entry.spell_level) for entry in window.stack] == [(defender, 'enemy', 1)]
        bindings = {item['key']: combat_command_fingerprint(item['payload'])
                    for item in window.cast_state['movement_receipts']}
        assert {key.partition(':')[0] for key in bindings} >= {'spell-roll', 'spell-confirm', 'reaction'}
        assert all(fingerprints[key] == value for key, value in bindings.items())
        if sequential:
            second_key = reaction_origin(second, holder.id)[0]
            assert bindings[second_key] == fingerprints[second_key]
        capture(f'{label}-paid-window', {'defender': defender, 'mover': 'target', 'attack': preserved,
            'targets': seq['targets'], 'prior_beams': seq['results'], 'bindings': bindings,
            'first_position': FIRST, 'dice': list(rolls)})
        assert wave_pending['pending_counterspell']
        assert await raw('wave-wait-replay', '/spell-confirm', confirm) == wave_pending
        opening = await raw('release-wait-replay', '/reaction', release)
        assert opening['pending_counterspell'] and opening['pending_movement']
        if sequential:
            assert await raw('second-wait-replay', '/reaction', second) == stage

        view = await raw('observer-reload', '', auth=counter_headers)
        ward = view['turn_states'][observer.id]['pending_spell_reaction']
        assert ward['caster_id'] == defender and ward['reactor_character_id'] == observer.id
        assert ward['trigger'] == 'spell_cast' and ward['spell_level'] == 1
        shield = counter_choice(observer, combat, ward, defense, **({'spell_slot_level': 3} if countered else {}))
        other_enemy = 'target' if sequential else 'backup'
        await raw('wrong-shield-caster', '/reaction', {**shield, 'target_id': other_enemy},
                  status=409, auth=counter_headers)
        if multiplayer:
            host_view = await raw('host-reload-private', '')
            assert ward['pending_reaction_id'] not in str(host_view)
            assert ward['pending_reaction_id'] not in str(wave_pending) and ward['pending_reaction_id'] not in str(stage)
            await raw('host-cannot-counter', '/reaction', shield, status=403)
        if sequential:
            await raw('changed-second-target', '/reaction', {**second, 'target_id': 'target'}, status=409)
        assert await state() == checkpoint and rolls == after_attack

        if multiplayer:
            for index, (key, fingerprint) in enumerate(fingerprints.items()):
                altered = read_gameplay_state(session)
                altered.adjudication.combat_commands[key].fingerprint = '0' * 64
                write_gameplay_state(session, altered)
                await db_session.commit()
                corrupt = await state()
                await raw(f'stale-origin-{index}', '/reaction', shield, status=409, auth=counter_headers)
                assert await state() == corrupt and rolls == after_attack
                altered = read_gameplay_state(session)
                altered.adjudication.combat_commands[key].fingerprint = fingerprint
                write_gameplay_state(session, altered)
                await db_session.commit()

        result = await raw('actual-counter-choice', '/reaction', shield, auth=counter_headers)
        effect = result['reaction_effect']
        assert effect['caster_id'] == defender and effect['counterspelled'] is countered
        assert effect['hit_blocked'] is blocked and effect['slot_used'] == '1st'
        if countered:
            payment, = [entry for entry in effect['counterspell_events'] if entry['kind'] == 'paid']
            assert payment['caster_id'] == observer.id and payment['slot_level'] == 3
        await db_session.refresh(session)
        receipt_for(session, combat, *reaction_origin(shield, observer.id))
        if sequential:
            assert result['pending_movement'] and not result.get('pending_counterspell')
            assert await raw('same-counter-before-third', '/reaction', shield, auth=counter_headers) == result
    else:
        assert not facts['pending_counterspell']
        result = stage

    if sequential:
        before_third = await state()
        board = await raw('owned-third-target', '')
        third_prompt = board['turn_states'][holder.id]['pending_attack_reaction']
        assert third_prompt['trigger'] == 'ray_target_choice' and third_prompt['ray_progress'] == {'current': 3, 'total': 3}
        assert before_third['positions']['target'] == FIRST and before_third['positions']['backup'] == {'x': 8, 'y': 5}
        assert enemy_facts(before_third) == {'target': 83, 'backup': 100 if blocked else 93}
        current = before_third['turns'][holder.id][FRAME]['context']['pending']['ray_sequence']
        assert current['index'] == 2 and len(current['results']) == 2
        beam_one, beam_two = current['results']
        assert beam_one == first_beam
        assert beam_two['target_id'] == 'backup' and beam_two['damage'] == (0 if blocked else 7)
        second_attack = beam_two['attack_roll']
        assert (second_attack['d20'], second_attack['attack_total'], second_attack['target_ac']) == (
            10, 16, 20 if blocked else 15)
        expected = after_attack + ([] if blocked else DEFENSE_DAMAGE)
        assert rolls == expected
        if has_shield:
            for name, endpoint, payload in [('wave', '/spell-confirm', confirm), ('release', '/reaction', release),
                                             ('second', '/reaction', second)]:
                resumed = await raw(f'{name}-before-third', endpoint, payload)
                assert resumed['pending_movement'] and not resumed.get('pending_counterspell')
                assert resumed['reaction_prompt']['pending_reaction_id'] == third_prompt['pending_reaction_id']
        capture(f'{label}-before-third', {'hp': enemy_facts(before_third), 'first': beam_one,
            'second': beam_two, 'dice': list(rolls), 'positions': current['targets']})
        final_target = {'shielded-target': 'backup', 'continue': 'target', 'stop': None}[third]
        last_choice = ray_choice(holder, combat, third_prompt, 'ray_target' if final_target else 'decline', final_target)
        if multiplayer:
            await raw('guest-cannot-select-third-ray', '/reaction', last_choice, status=403, auth=counter_headers)
            assert await state() == before_third and rolls == expected
        result = await raw('actual-third-choice', '/reaction', last_choice)
        await db_session.refresh(session)
        receipt_for(session, combat, *reaction_origin(last_choice, holder.id))
    assert not result.get('pending_counterspell') and not result.get('pending_movement')

    terminal = await raw('terminal-wave', '/spell-confirm', confirm)
    wave, route, ready = ready_rows(terminal, sentinel)
    assert terminal['dice_detail']['base_roll'] == paid['dice_detail']['base_roll']
    assert [(row['save'], row['damage']) for row in terminal['target_results']] == [
        (row['save'], row['damage']) for row in paid['target_results']]
    assert route['path'] == [FIRST, LAST] and route['distance_ft'] == 10
    assert ready['turn_state']['reaction_used'] and ready['actor_id'] == holder.id
    detail = ready['dice_detail']
    rays = detail['rays']
    if sequential:
        expected_shots = [('target', 14, 5), ('backup', 10, 0 if blocked else 7)]
        expected = after_attack + ([] if blocked else DEFENSE_DAMAGE)
        if third == 'shielded-target':
            expected_shots.append(('backup', 9, 0))
            expected.append((20, 9))
        elif third == 'continue':
            expected_shots.append(('target', 14, 11))
            expected += [(20, 14), (6, 5), (6, 6)]
    else:
        expected_shots = [('target', 10, 0 if blocked else 7), ('target', 1, 0), ('target', 1, 0)]
        expected = after_attack + ([] if blocked else DEFENSE_DAMAGE) + [(20, 1), (20, 1)]
    actual_shots = [(row['target_id'], row['attack_roll']['d20'], row['damage']) for row in rays if row.get('attack_roll')]
    assert actual_shots == expected_shots and rolls == expected
    assert ready['damage'] == sum(row[2] for row in expected_shots)
    effects = detail.get('enemy_shields') or []
    assert [(item['caster_id'], item['ray_index'], item['counterspelled']) for item in effects] == (
        [(defender, 2 if sequential else 1, countered)] if has_shield else [])
    final = await state()
    final_hp = {actor: hp - sum(row[2] for row in expected_shots if row[0] == actor)
                for actor, hp in {'target': 88, 'backup': 100}.items()}
    assert enemy_facts(final) == final_hp and wave['hp_current'] == final_hp['target']
    assert final['positions']['target'] == LAST and final['positions']['backup'] == {'x': 8, 'y': 5}
    assert final['caster_slots'] == {'1st': 2} and final['sentinel_hp'] == 94
    assert final['ready_slots'] == {'2nd': 1} and final['ready_hold'] is None
    assert final['observer_slots'] == {'3rd': 1 - int(countered)}
    assert slot_facts(final) == {'target': {'1st': 0}, 'backup': {'1st': 0}}
    assert not movement_frame(combat, 'target', 0) and not read_gameplay_state(session).adjudication.instant_counter_windows
    capture(f'{label}-terminal', {'hp': final_hp, 'path': route['path'], 'rays': rays,
        'effects': effects, 'shots': actual_shots, 'dice': list(rolls), 'observer_slots': final['observer_slots']})

    repeated = [('declare', '/ready-action', declaration, headers, declared),
                ('wave-roll', '/spell-roll', proposal, headers, proposed),
                ('wave-confirm', '/spell-confirm', confirm, headers, terminal),
                ('release', '/reaction', release, headers, None)]
    if has_shield:
        repeated.append(('shield', '/reaction', shield, counter_headers, None))
    if sequential:
        repeated.extend([('second', '/reaction', second, headers, None), ('third', '/reaction', last_choice, headers, None)])
    for name, endpoint, payload, auth, done in repeated:
        first_receipt = await raw(f'terminal-{name}-first', endpoint, payload, auth=auth)
        assert not first_receipt.get('pending_counterspell') and not first_receipt.get('pending_movement')
        if done is not None:
            assert first_receipt == done
        else:
            assert wave_facts(first_receipt, sentinel)['forced_movement'] == route
        assert await raw(f'terminal-{name}-again', endpoint, payload, auth=auth) == first_receipt
    assert await state() == final and rolls == expected
