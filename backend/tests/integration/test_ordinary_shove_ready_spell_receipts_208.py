"""A native Shove holds its original contest while separate enemies defend against Ready spells."""
from copy import deepcopy
from datetime import datetime, timezone
import os
from uuid import uuid4

import pytest

from api.auth import create_token
from api.combat.schemas import GrappleShoveRequest, ReadyActionRequest
from models import SessionMember, User
from services.character_control_service import set_character_control
from services.combat_command_service import combat_command_fingerprint
from services.combat_fall_move_service import authored_drop_at
from services.combat_turn_command_service import turn_command_key, turn_command_payload
from services.combat_movement_frame_service import movement_frame
from services.combat_reaction_service import resolve_counterspell_eligibility
from services.combat_ready_spell_concentration_service import ready_spell_concentration_matches
from services.combat_ready_spell_hit_service import FRAME
from services.dnd_rules import calc_derived
from services.enemy_shield_service import enemy_shield_payment_choice
from services.gameplay_domain import read_gameplay_state, write_gameplay_state
from tests.integration.test_banishment_pushing_aftermath import human_ready_source
from tests.integration.test_long_casting_counterspell import choice as counter_choice
from tests.integration.test_maneuver_drag_enemy_shield_counter_receipts_192 import battle_state
from tests.integration.test_battle_master_maneuvering import battle, maneuver_battle, trip_battle  # noqa: F401
from tests.integration.test_ray_target_choice import choice as ray_choice
from tests.integration.test_ready_enemy_weapon_shield_counters_189 import capture, request
from tests.integration.test_ready_trigger_choice import choice as ready_choice
from tests.integration.test_thunderwave_ready_scorching_ray_shield_receipts_204 import receipt_for, reaction_origin
from tests.integration.test_weapon_shield_counterspell_186 import recorded_dice  # noqa: F401


ORIGIN = {'x': 8, 'y': 6}
DESTINATION = {'x': 9, 'y': 6}
SHOVER = {'x': 7, 'y': 6}
BACKUP = {'x': 13, 'y': 6}
THIRD = {'x': 10, 'y': 10}
CONTEST_DICE = [(20, 19), (20, 1)]
OPENING_BEAM = [(20, 14), (6, 2), (6, 3)]


async def prepare_casters(db, fixture, spell, level, sequential, has_shield, multiplayer, dual, occupied):
    session, combat, hero, carrier, headers, _, _ = fixture
    holder = await human_ready_source(db, session, combat, identity=str(uuid4()))
    observer = await human_ready_source(db, session, combat, identity=str(uuid4()))
    observer.name = 'Counter observer'
    counter_headers = headers
    if multiplayer:
        guest = User(id=str(uuid4()), username=f'shove-208-{uuid4().hex[:8]}', password_hash='unused')
        db.add(guest)
        await db.flush()
        session.is_multiplayer, session.host_user_id = True, hero.user_id
        observer.user_id, observer.is_player = guest.id, True
        set_character_control(session, observer, user_id=guest.id)
        now = datetime.now(timezone.utc).replace(tzinfo=None)
        db.add_all([
            SessionMember(session_id=session.id, user_id=hero.user_id, character_id=hero.id,
                          role='host', last_seen_at=now),
            SessionMember(session_id=session.id, user_id=guest.id, character_id=observer.id,
                          role='player', last_seen_at=now),
        ])
        counter_headers = {'Authorization': f'Bearer {create_token(guest.id, guest.username)}'}
    scores = {'str': 10, 'dex': 10, 'con': 12, 'int': 16, 'wis': 10, 'cha': 10}
    for character in (holder, observer):
        character.char_class, character.subclass, character.level = 'Wizard', None, 5
        character.ability_scores, character.derived = scores, calc_derived('Wizard', 5, scores)
        character.equipment, character.class_resources, character.cantrips = {}, {}, []
    holder.name = 'Readied spell wizard'
    holder.known_spells = holder.prepared_spells = [spell] if level else []
    holder.cantrips = [spell] if not level else []
    holder.spell_slots = {'1st' if level == 1 else '2nd': 2} if level else {}
    observer.known_spells = observer.prepared_spells = ['Counterspell']
    observer.spell_slots = {'3rd': 1}
    set_character_control(session, carrier, user_id=hero.user_id)
    carrier.equipment = {}
    mover = deepcopy(session.game_state['enemies'][0])
    mover.update(name='Shoved wizard', char_class='Wizard', level=5, equipment={}, class_resources={},
                 ability_scores=scores, known_spells=['Shield'], prepared_spells=['Shield'], size='Medium',
                 conditions=[], condition_durations={}, concentration=None)
    mover['derived']['ac'] = 15
    backup = {**deepcopy(mover), 'id': 'backup', 'name': 'Unmoved wizard', 'hp_current': 100}
    third = {**deepcopy(mover), 'id': 'third', 'name': 'Third target wizard', 'hp_current': 100}
    mover['spell_slots'] = {'1st': int(has_shield and not sequential)}
    backup['spell_slots'] = {'1st': int(has_shield and (sequential or dual))}
    third['spell_slots'] = {'1st': int(multiplayer)}
    session.game_state = {**session.game_state, 'enemies': [mover, backup, third]}
    combat.entity_positions = {
        hero.id: DESTINATION if occupied else {'x': 4, 'y': 3}, carrier.id: SHOVER, 'target': ORIGIN,
        observer.id: {'x': 15, 'y': 18}, holder.id: {'x': 11, 'y': 5}, 'backup': BACKUP, 'third': THIRD,
    }
    combat.grid_data = {}
    assert authored_drop_at(combat, DESTINATION) is None
    combat.turn_order = [
        {'character_id': holder.id, 'name': holder.name, 'is_player': True},
        next(row for row in combat.turn_order if row['character_id'] == carrier.id),
        *[row for row in combat.turn_order if row['character_id'] != carrier.id],
        {'character_id': observer.id, 'name': observer.name, 'is_player': multiplayer},
        *({'character_id': row['id'], 'name': row['name'], 'is_enemy': True} for row in (backup, third)),
    ]
    combat.current_turn_index = 0
    await db.commit()
    sight = resolve_counterspell_eligibility(reactor=observer, caster_id=holder.id, combat=combat)
    assert sight['distance_ft'] == 65 and not sight['can_counterspell']
    return holder, observer, counter_headers


def hp(snapshot):
    return {row['id']: row['hp_current'] for row in snapshot['game']['enemies']}


def slots(snapshot):
    return {row['id']: row['spell_slots'] for row in snapshot['game']['enemies']}


def move_result(response):
    return response.get('shove_result') or response


def ready_row(response):
    row, = move_result(response)['ready_action_results']
    return row


@pytest.mark.integration
@pytest.mark.parametrize('spell,defense,targeting,third', [
    ('Fire Bolt', 'decline', None, None),
    ('Fire Bolt', 'counterspell', None, None),
    ('Fire Bolt', 'exhausted', None, None),
    ('Fire Bolt', 'occupied', None, None),
    ('Magic Missile', 'decline', None, None),
    ('Magic Missile', 'decline', None, 'dual'),
    ('Scorching Ray', 'decline', 'planned', None),
    ('Scorching Ray', 'decline', 'sequential', 'stop'),
    ('Scorching Ray', 'counterspell', 'sequential', 'continue'),
], ids=['fire-decline', 'fire-counter', 'fire-exhausted', 'occupied-square', 'missile-split', 'missile-dual', 'ray-fixed',
        'ray-selected-stop', 'ray-selected-continue'])
async def test_ordinary_shove_preserves_contest_and_each_readied_spell_shield(
        client, db_session, maneuver_battle, combat_turn_intent, recorded_dice, monkeypatch,
        spell, defense, targeting, third):
    session, combat, hero, carrier, headers, _, _ = maneuver_battle
    url = f'/game/combat/{session.id}'
    label = '-'.join(('shove', spell.casefold().replace(' ', '-'), defense, targeting or 'single', third or 'end'))
    if directory := os.environ.get('C208_EVIDENCE_DIR'):
        monkeypatch.setenv('C189_EVIDENCE_DIR', directory)
    missile = spell == 'Magic Missile'
    ray = spell == 'Scorching Ray'
    level = 2 if ray else int(missile)
    sequential = targeting == 'sequential'
    occupied = defense == 'occupied'
    has_shield = defense != 'exhausted'
    blocked, countered = defense == 'decline', defense == 'counterspell'
    multiplayer = third == 'continue'
    dual = third == 'dual'
    defender = 'backup' if sequential else 'target'
    holder, observer, counter_headers = await prepare_casters(db_session, maneuver_battle, spell, level,
        sequential, has_shield, multiplayer, dual, occupied)
    ready_slots = {'1st' if level == 1 else '2nd': 1} if level else {}

    async def raw(name, endpoint, body=None, *, status=200, auth=headers):
        return await request(client, f'{label}-{name}', url + endpoint, auth, body, status=status)

    async def snapshot():
        result = await battle_state(db_session, maneuver_battle)
        await db_session.refresh(holder)
        await db_session.refresh(observer)
        return {**result, 'ready_slots': deepcopy(holder.spell_slots), 'concentration': holder.concentration,
                'caster_slots': deepcopy(observer.spell_slots)}

    rng, rolls = recorded_dice
    if sequential:
        attacks, damages = [14, 10] + ([10] if multiplayer else []), [2, 3, 3, 4, 5, 6]
    elif ray:
        attacks, damages = [10, 1, 1], [3, 4]
    elif missile:
        attacks, damages = [], [3]
    else:
        attacks, damages = [10], [3, 4]
    rng(d20=[19, 1, *attacks], damage=damages)
    ready = await combat_turn_intent(session.id, {'entity_id': holder.id, 'action_type': 'spell',
        'target_id': 'target', 'trigger': 'target_moves', 'spell_name': spell, 'spell_level': level,
        **({'ray_targeting': targeting} if ray else {})})
    declared = await raw('declare', '/ready-action', ready)
    prepared = await snapshot()
    assert prepared['ready_slots'] == ready_slots
    assert ready_spell_concentration_matches(prepared['turns'][holder.id]['ready_action'], holder.concentration)
    assert declared['turn_state']['action_used'] and not declared['turn_state']['reaction_used'] and not rolls
    end = await raw('end-holder', '/end-turn', await combat_turn_intent(session.id))
    assert end['next_turn_index'] == 1
    shove = await combat_turn_intent(session.id, {'action_type': 'shove', 'shove_type': 'push', 'target_id': 'target'})
    entered = await raw('original-shove', '/grapple-shove', shove)
    assert await raw('exact-original-shove-before-release', '/grapple-shove', shove) == entered
    opened = await snapshot()
    assert entered['success'] and entered['condition_result']['applied'] is not occupied
    assert entered['attacker_roll']['d20'] == 19 and entered['target_roll']['d20'] == 1
    assert hp(opened) == {'target': 100, 'backup': 100, 'third': 100}
    assert opened['positions'][carrier.id] == SHOVER
    assert opened['positions']['target'] == (ORIGIN if occupied else DESTINATION)
    assert opened['positions']['backup'] == BACKUP and opened['positions']['third'] == THIRD
    assert rolls == CONTEST_DICE and opened['turns'][carrier.id]['attacks_made'] == 1
    assert not opened['turns'][carrier.id]['reaction_used']
    assert not opened['turns'].get('target', {}).get('movement_used', 0)
    assert opened['concentration'] and not opened['turns'][holder.id]['reaction_used']
    original = GrappleShoveRequest(**shove)
    shove_origin = (turn_command_key(original), carrier.id, turn_command_payload(original, 'grapple_shove'))
    declaration_origin = (f"ready:{ready['request_id']}", holder.id,
        ReadyActionRequest(**ready).model_dump(exclude_none=True))
    opening_fingerprints = {key: receipt_for(session, combat, key, actor, payload)
                            for key, actor, payload in (shove_origin, declaration_origin)}
    prompt = entered.get('reaction_prompt') or {}
    board = await raw('board-after-shove', '')
    capture(f'{label}-opening', {'position': opened['positions']['target'],
        'spent_attacks': opened['turns'][carrier.id]['attacks_made'], 'dice': list(rolls), 'occupied': occupied,
        'hp': hp(opened), 'shover': carrier.id, 'prompt': prompt, 'fingerprints': opening_fingerprints})
    if occupied:
        assert not entered.get('pending_movement') and not prompt
        assert not board['turn_states'][holder.id].get('pending_ready_trigger')
        assert not movement_frame(combat, 'target', 0)
        assert await raw('terminal-ready-first', '/ready-action', ready) == declared
        assert await raw('terminal-ready-again', '/ready-action', ready) == declared
        assert await raw('terminal-shove-first', '/grapple-shove', shove) == entered
        assert await raw('terminal-shove-again', '/grapple-shove', shove) == entered
        assert await snapshot() == opened and rolls == CONTEST_DICE
        return

    assert prompt.get('trigger') == 'readied_spell' and entered.get('pending_movement'), (
        'The enemy entered a real shove square without its matching Ready release', prompt)
    assert prompt['target_id'] == 'target' and prompt['reactor_character_id'] == holder.id
    assert board['turn_states'][holder.id]['pending_ready_trigger']['pending_reaction_id'] == prompt['pending_reaction_id']
    parent = movement_frame(combat, 'target', 0)
    assert parent['kind'] == 'shove' and parent['phase'] == 'ready'
    sight = resolve_counterspell_eligibility(reactor=observer, caster_id=defender, combat=combat)
    assert sight['distance_ft'] == 60 and sight['can_counterspell']
    assert enemy_shield_payment_choice(session, combat, opened['game']['enemies'][int(sequential)],
        None if missile else {'d20': 10, 'attack_total': 16, 'target_ac': 15, 'hit': True},
        magic_missile=missile) == (('1st', 1) if has_shield else None)
    release = ready_choice(holder, combat, entered['reaction_prompt'], 'ready_spell')
    if missile:
        offered = entered['reaction_prompt']['release_targets']
        assert offered['required_target_id'] == 'target' and offered['dart_count'] == 3
        assert 'backup' in {entry['id'] for entry in offered['candidates']}
        await raw('invalid-first-dart', '/reaction',
                  {**release, 'ready_spell_target_ids': ['backup', 'target', 'target']}, status=409)
        assert await snapshot() == opened and rolls == CONTEST_DICE
        release['ready_spell_target_ids'] = ['target', 'backup', 'third' if dual else 'target']
    released = await raw('actual-ready-release', '/reaction', release)
    if sequential:
        chooser = released['reaction_prompt']
        assert chooser['trigger'] == 'ray_target_choice' and chooser['ray_progress'] == {'current': 2, 'total': 3}
        before_choice = await snapshot()
        first, = before_choice['turns'][holder.id][FRAME]['context']['pending']['ray_sequence']['results']
        assert (first['target_id'], first['attack_roll']['d20'], first['damage']) == ('target', 14, 5)
        assert hp(before_choice) == {'target': 95, 'backup': 100, 'third': 100}
        assert before_choice['positions'][carrier.id] == SHOVER and before_choice['positions']['target'] == DESTINATION and rolls == CONTEST_DICE + OPENING_BEAM
        second = ray_choice(holder, combat, chooser, 'ray_target', 'backup')
        if multiplayer:
            await raw('guest-cannot-select-second', '/reaction', second, status=403, auth=counter_headers)
            assert await snapshot() == before_choice and rolls == CONTEST_DICE + OPENING_BEAM
        stage = await raw('actual-select-second', '/reaction', second)
    else:
        stage = released

    paused = await snapshot()
    assert paused['ready_slots'] == ready_slots and paused['concentration'] is None
    root_replay = await raw('original-shove-after-defense-roll', '/grapple-shove', shove)
    assert ready_row(root_replay)['actor_id'] == holder.id
    assert root_replay['attacker_roll'] == entered['attacker_roll'] and root_replay['target_roll'] == entered['target_roll']
    origins = [shove_origin, declaration_origin, reaction_origin(release, holder.id)]
    if sequential:
        origins.append(reaction_origin(second, holder.id))
    fingerprints = {key: receipt_for(session, combat, key, actor, payload) for key, actor, payload in origins}
    facts = {'hp': hp(paused), 'slots': slots(paused), 'dice': list(rolls), 'shover': carrier.id,
        'shoved_target': 'target', 'defender': defender, 'position': paused['positions']['target'],
        'origins': fingerprints, 'attacks_made': paused['turns'][carrier.id]['attacks_made'],
        'ready_result': ready_row(root_replay), 'pending_counterspell': bool(stage.get('pending_counterspell')),
        'pending_movement': bool(stage.get('pending_movement'))}
    capture(f'{label}-observed', facts)
    paid_attack = CONTEST_DICE + (OPENING_BEAM if sequential else []) + ([] if missile else [(20, 10)])
    shield = None
    if has_shield:
        assert facts['pending_counterspell'] and facts['pending_movement'], facts
        assert facts['hp'] == {'target': 95 if sequential else 100, 'backup': 100, 'third': 100}
        assert facts['slots'] == {'target': {'1st': 0}, 'backup': {'1st': int(dual)},
                                  'third': {'1st': int(multiplayer)}}
        assert facts['position'] == DESTINATION and rolls == paid_attack
        assert facts['attacks_made'] == 1 and not paused['turns'][carrier.id]['reaction_used']
        assert not paused['turns']['target'].get('movement_used', 0)
        assert paused['turns'][defender]['reaction_used'] and paused['turns'][holder.id]['reaction_used']
        assert root_replay['pending_counterspell'] and root_replay['entity_positions']['target'] == DESTINATION
        window, = read_gameplay_state(session).adjudication.instant_counter_windows.values()
        assert window.caster_id == defender and window.cast_state['movement_owner_id'] == 'target'
        original_hit = paused['turns'][holder.id][FRAME]
        assert original_hit['target_id'] == 'target' and window.cast_state['parent_frame'] == original_hit
        pending = original_hit['context']['pending']
        if missile:
            sequence = pending['missile_sequence']
            assert sequence['darts'] == release['ready_spell_target_ids']
            assert sequence['phase'] == 'shields' and not sequence.get('shared_damage')
            assert not sequence['dart_checkpoints']
        else:
            attack_roll = pending['attack_roll']
            assert (attack_roll['d20'], attack_roll['attack_total'], attack_roll['target_ac']) == (10, 16, 15)
            assert attack_roll['hit']
        if sequential:
            sequence = pending['ray_sequence']
            assert sequence['selected_index'] == 1 and sequence['results'] == [first]
            assert sequence['targets'] == ['target', 'backup', 'target']
        assert [(entry.caster_id, entry.side, entry.spell_level) for entry in window.stack] == [(defender, 'enemy', 1)]
        bindings = {origin['key']: origin for origin in window.cast_state['movement_receipts']}
        assert reaction_origin(release, holder.id)[0] in bindings
        root_binding = bindings[shove_origin[0]]
        assert root_binding['actor_id'] == carrier.id
        assert root_binding['payload'] == shove_origin[2]
        assert combat_command_fingerprint(root_binding['payload']) == fingerprints[shove_origin[0]]
        if sequential:
            assert reaction_origin(second, holder.id)[0] in bindings
        capture(f'{label}-paid-window', {'defender': defender, 'origin_count': len(bindings),
            'owner': window.cast_state['movement_owner_id'], 'dice': list(rolls), 'position': DESTINATION})
        assert await raw('exact-waiting-shove', '/grapple-shove', shove) == root_replay
        opening = await raw('exact-waiting-release', '/reaction', release)
        assert opening['pending_counterspell'] and opening['pending_movement']
        if sequential:
            assert await raw('exact-waiting-second', '/reaction', second) == stage

        board = await raw('observer-reload', '', auth=counter_headers)
        prompt = board['turn_states'][observer.id]['pending_spell_reaction']
        assert prompt['caster_id'] == defender and prompt['reactor_character_id'] == observer.id
        assert prompt['spell_level'] == 1 and prompt['trigger'] == 'spell_cast'
        shield = counter_choice(observer, combat, prompt, defense, **({'spell_slot_level': 3} if countered else {}))
        other = 'target' if sequential else 'backup'
        await raw('invalid-shield-caster', '/reaction', {**shield, 'target_id': other},
                  status=409, auth=counter_headers)
        await raw('changed-original-shove', '/grapple-shove', {**shove, 'shove_type': 'prone'}, status=409)
        if multiplayer:
            host_view = await raw('host-reload', '')
            assert prompt['pending_reaction_id'] not in str(host_view)
            assert prompt['pending_reaction_id'] not in str(stage) and prompt['pending_reaction_id'] not in str(root_replay)
            await raw('host-cannot-counter', '/reaction', shield, status=403)
            await raw('guest-cannot-replay-shove', '/grapple-shove', shove, status=403, auth=counter_headers)
            await raw('changed-paid-second-target', '/reaction', {**second, 'target_id': 'target'}, status=409)
        assert await snapshot() == paused and rolls == paid_attack
        if multiplayer:
            for index, (key, fingerprint) in enumerate(fingerprints.items()):
                game = read_gameplay_state(session)
                game.adjudication.combat_commands[key].fingerprint = '0' * 64
                write_gameplay_state(session, game)
                await db_session.commit()
                corrupt = await snapshot()
                await raw(f'stale-origin-{index}', '/reaction', shield, status=409, auth=counter_headers)
                assert await snapshot() == corrupt and rolls == paid_attack
                game = read_gameplay_state(session)
                game.adjudication.combat_commands[key].fingerprint = fingerprint
                write_gameplay_state(session, game)
                await db_session.commit()
        result = await raw('actual-shield-choice', '/reaction', shield, auth=counter_headers)
        effect = result['reaction_effect']
        assert effect['caster_id'] == defender and effect['counterspelled'] is countered
        assert effect['hit_blocked'] is blocked and effect['slot_used'] == '1st'
        if countered:
            fee, = [event for event in effect['counterspell_events'] if event['kind'] == 'paid']
            assert fee['caster_id'] == observer.id and fee['slot_level'] == 3
        await db_session.refresh(session)
        receipt_for(session, combat, *reaction_origin(shield, observer.id))
        if dual:
            assert result['pending_movement'] and result['pending_counterspell']
            next_state = await snapshot()
            assert hp(next_state) == {'target': 100, 'backup': 100, 'third': 100}
            assert next_state['positions']['target'] == DESTINATION and rolls == CONTEST_DICE
            assert slots(next_state) == {identity: {'1st': 0} for identity in ('target', 'backup', 'third')}
            next_board = await raw('observer-reload-second-shield', '')
            next_ward = next_board['turn_states'][observer.id]['pending_spell_reaction']
            assert next_ward['caster_id'] == 'backup'
            assert (await raw('first-shield-while-second-waits', '/reaction', shield))['pending_counterspell']
            second_shield = counter_choice(observer, combat, next_ward, 'decline')
            result = await raw('actual-second-shield-choice', '/reaction', second_shield)
            assert result['reaction_effect']['caster_id'] == 'backup'
            assert result['reaction_effect']['counterspelled'] is False
            await db_session.refresh(session)
            receipt_for(session, combat, *reaction_origin(second_shield, observer.id))
    else:
        assert not facts['pending_counterspell']
        result = stage

    if sequential:
        pre_third = await snapshot()
        assert result['pending_movement'] and not result.get('pending_counterspell')
        assert pre_third['positions'][carrier.id] == SHOVER and pre_third['positions']['target'] == DESTINATION
        assert pre_third['positions']['backup'] == BACKUP and pre_third['positions']['third'] == THIRD
        assert hp(pre_third) == {'target': 95, 'backup': 100 if blocked else 93, 'third': 100}
        after_second_dice = paid_attack + ([] if blocked else [(6, 3), (6, 4)])
        assert rolls == after_second_dice
        beam_one, beam_two = pre_third['turns'][holder.id][FRAME]['context']['pending']['ray_sequence']['results']
        assert beam_one == first and (beam_two['target_id'], beam_two['damage']) == ('backup', 0 if blocked else 7)
        assert beam_two['attack_roll']['d20'] == 10 and beam_two['attack_roll']['attack_total'] == 16
        assert beam_two['attack_roll']['target_ac'] == (20 if blocked else 15)
        board = await raw('holder-reload-third', '')
        next_ray = board['turn_states'][holder.id]['pending_attack_reaction']
        assert next_ray['trigger'] == 'ray_target_choice' and next_ray['ray_progress'] == {'current': 3, 'total': 3}
        for name, endpoint, body in [('release', '/reaction', release), ('shove', '/grapple-shove', shove),
                                     ('second', '/reaction', second)]:
            recovered = await raw(f'{name}-before-third', endpoint, body)
            assert recovered['pending_movement'] and not recovered.get('pending_counterspell')
            assert recovered['reaction_prompt']['pending_reaction_id'] == next_ray['pending_reaction_id']
        assert await raw('shield-before-third', '/reaction', shield, auth=counter_headers) == result
        capture(f'{label}-before-third', {'hp': hp(pre_third), 'first': beam_one, 'second': beam_two,
            'physical_position': DESTINATION, 'dice': list(rolls)})
        ending = ray_choice(holder, combat, next_ray, 'ray_target' if multiplayer else 'decline',
                            'third' if multiplayer else None)
        if multiplayer:
            await raw('guest-cannot-select-third', '/reaction', ending, status=403, auth=counter_headers)
            assert await snapshot() == pre_third and rolls == after_second_dice
        result = await raw('actual-third-choice', '/reaction', ending)
        await db_session.refresh(session)
        receipt_for(session, combat, *reaction_origin(ending, holder.id))
    assert not result.get('pending_movement') and not result.get('pending_counterspell')
    terminal_shove = await raw('terminal-original-shove', '/grapple-shove', shove)
    assert not terminal_shove.get('pending_movement')
    assert terminal_shove['attacker_roll'] == entered['attacker_roll'] and terminal_shove['target_roll'] == entered['target_roll']
    assert terminal_shove['target_state']['position'] == DESTINATION
    assert terminal_shove['turn_state']['attacks_made'] == 1
    result_ready = ready_row(terminal_shove)
    assert result_ready['actor_id'] == holder.id and result_ready['turn_state']['reaction_used']
    dice = result_ready.get('dice_detail') or {}
    expected = paid_attack.copy()
    hps = {'target': 100, 'backup': 100, 'third': 100}
    if missile:
        assert [dart['target_id'] for dart in dice['missiles']] == release['ready_spell_target_ids']
        assert [dart['damage'] for dart in dice['missiles']] == ([0, 0, 4] if dual else [0, 4, 0])
        assert dice['base_roll']['rolls'] == [3] and dice['base_roll']['total'] == 4
        expected.append((4, 3))
        hps['third' if dual else 'backup'] = 96
        total = 4
    elif ray:
        if sequential:
            rays = [('target', 14, 5), ('backup', 10, 0 if blocked else 7)]
            if multiplayer:
                rays.append(('third', 10, 0))
                expected += [(6, 3), (6, 4), (20, 10)]
        else:
            rays = [('target', 10, 0), ('target', 1, 0), ('target', 1, 0)]
            expected += [(20, 1), (20, 1)]
        assert [(row['target_id'], row['attack_roll']['d20'], row['damage'])
                for row in dice['rays'] if row.get('attack_roll')] == rays
        for target, _, amount in rays:
            hps[target] -= amount
        total = sum(amount for _, _, amount in rays)
        ray_shields = [(defender, 2 if sequential else 1, countered)]
        if multiplayer:
            ray_shields.append(('third', 3, False))
        assert [(item['caster_id'], item['ray_index'], item['counterspelled']) for item in dice['enemy_shields']] == ray_shields
    else:
        attack_roll = result_ready['attack_result']
        assert (attack_roll['d20'], attack_roll['attack_total'], attack_roll['target_ac']) == (
            10, 16, 20 if blocked else 15)
        total = 0 if blocked else 7
        hps['target'] -= total
        if not blocked:
            expected += [(10, 3), (10, 4)]
    assert result_ready['damage'] == total and rolls == expected
    final = await snapshot()
    assert hp(final) == hps and terminal_shove['target_state']['hp_current'] == hps['target']
    assert final['positions'][carrier.id] == SHOVER and final['positions']['target'] == DESTINATION
    assert final['positions']['backup'] == BACKUP and final['positions']['third'] == THIRD
    assert final['turns'][carrier.id]['attacks_made'] == 1 and not final['turns'][carrier.id]['reaction_used']
    assert not final['turns'].get('target', {}).get('movement_used', 0)
    assert final['caster_slots'] == {'3rd': 1 - int(countered)}
    assert final['ready_slots'] == ready_slots and final['concentration'] is None
    assert slots(final) == {identity: {'1st': 0} for identity in ('target', 'backup', 'third')}
    assert not movement_frame(combat, 'target', 0) and not read_gameplay_state(session).adjudication.instant_counter_windows
    capture(f'{label}-terminal', {'hp': hps, 'dice': list(rolls), 'attacks_made': final['turns'][carrier.id]['attacks_made'],
        'counter_slots': final['caster_slots'], 'ready_damage': result_ready['damage'],
        'shover_position': final['positions'][carrier.id], 'shoved_position': final['positions']['target']})

    commands = [('ready', '/ready-action', ready, declared, headers),
                ('shove', '/grapple-shove', shove, terminal_shove, headers),
                ('release', '/reaction', release, None, headers)]
    if has_shield:
        commands.append(('shield', '/reaction', shield, None, counter_headers))
    if dual:
        commands.append(('second-shield', '/reaction', second_shield, result, headers))
    if sequential:
        commands.extend([('second', '/reaction', second, None, headers), ('third', '/reaction', ending, None, headers)])
    for name, endpoint, body, prior, auth in commands:
        first = await raw(f'terminal-{name}-first', endpoint, body, auth=auth)
        if prior is not None:
            assert first == prior
        else:
            assert not first.get('pending_counterspell')
            parent = move_result(first)
            assert parent['target_state']['position'] == DESTINATION
            assert parent['attacker_roll'] == entered['attacker_roll'] and parent['target_roll'] == entered['target_roll']
            replay_ready, = parent['ready_action_results']
            assert replay_ready['damage'] == result_ready['damage']
            if multiplayer and name == 'shield':
                assert replay_ready['dice_detail']['rays'] == dice['rays']
                assert not replay_ready.get('slot_key') and not replay_ready.get('trigger')
            else:
                assert replay_ready == result_ready
        assert await raw(f'terminal-{name}-again', endpoint, body, auth=auth) == first
    assert await snapshot() == final and rolls == expected
