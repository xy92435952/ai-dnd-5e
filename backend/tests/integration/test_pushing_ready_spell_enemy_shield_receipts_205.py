"""Active Pushing Attack retains weapon damage and three kinds of readied spells."""
from copy import deepcopy
from datetime import datetime, timezone
import os
from uuid import uuid4

import pytest

from api.auth import create_token
from api.combat.schemas import AttackRollRequest, ReadyActionRequest
from models import SessionMember, User
from services.character_control_service import set_character_control
from services.combat_death_save_service import turn_token
from services.combat_movement_frame_service import movement_frame
from services.combat_reaction_service import resolve_counterspell_eligibility
from services.combat_ready_spell_concentration_service import ready_spell_concentration_matches
from services.combat_ready_spell_hit_service import FRAME
from services.dnd_rules import calc_derived
from services.enemy_shield_service import enemy_shield_payment_choice
from services.gameplay_domain import read_gameplay_state, write_gameplay_state
from tests.integration.test_banishment_pushing_aftermath import human_ready_source
from tests.integration.test_long_casting_counterspell import choice as counter_choice
from tests.integration.test_pushing_enemy_ready_shield_counters_191 import stored
from tests.integration.test_pushing_indomitable_hazards import battle, pushing_battle, trip_battle  # noqa: F401
from tests.integration.test_ray_target_choice import choice as ray_choice
from tests.integration.test_ready_enemy_weapon_shield_counters_189 import capture, request
from tests.integration.test_ready_trigger_choice import choice as ready_choice
from tests.integration.test_thunderwave_ready_scorching_ray_shield_receipts_204 import receipt_for, reaction_origin
from tests.integration.test_weapon_shield_counterspell_186 import recorded_dice  # noqa: F401


FIRST = {'x': 5, 'y': 7}
LAST = {'x': 5, 'y': 9}
BACKUP = {'x': 9, 'y': 7}
ROUTE = [FIRST, {'x': 5, 'y': 8}, LAST]
WEAPON_DICE = [(20, 19), (20, 1), (6, 3), (6, 3), (10, 3)]
OPENING_BEAM = [(20, 14), (6, 2), (6, 3)]


async def prepare_casters(db, fixture, spell, level, sequential, has_shield, multiplayer):
    session, combat, hero, observer, headers, _, _ = fixture
    holder = await human_ready_source(db, session, combat, identity=str(uuid4()))
    guest_headers = headers
    if multiplayer:
        guest = User(id=str(uuid4()), username=f'push-205-{uuid4().hex[:8]}', password_hash='unused')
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
        guest_headers = {'Authorization': f'Bearer {create_token(guest.id, guest.username)}'}
    for character in (holder, observer):
        character.char_class, character.subclass, character.level = 'Wizard', None, 5
        character.ability_scores = {**character.ability_scores, 'int': 16}
        character.derived = calc_derived('Wizard', 5, character.ability_scores)
        character.equipment, character.class_resources, character.cantrips = {}, {}, []
    holder.name = 'Readied spell wizard'
    holder.known_spells = holder.prepared_spells = [spell] if level else []
    holder.cantrips = [spell] if not level else []
    holder.spell_slots = {'1st' if level == 1 else '2nd': 2} if level else {}
    observer.known_spells = observer.prepared_spells = ['Counterspell']
    observer.spell_slots = {'3rd': 1}
    mover = deepcopy(session.game_state['enemies'][0])
    mover.update(name='Pushed wizard', char_class='Wizard', level=5, equipment={}, class_resources={},
                 ability_scores={'str': 10, 'dex': 10, 'con': 10, 'int': 16, 'wis': 10, 'cha': 10},
                 known_spells=['Shield'], prepared_spells=['Shield'], size='Medium',
                 conditions=[], condition_durations={}, concentration=None)
    mover['derived']['ac'] = 15
    backup = {**deepcopy(mover), 'id': 'backup', 'name': 'Unmoved wizard', 'hp_current': 100}
    mover['spell_slots'] = {'1st': int(has_shield and not sequential)}
    backup['spell_slots'] = {'1st': int(has_shield and sequential)}
    session.game_state = {**session.game_state, 'enemies': [mover, backup]}
    combat.entity_positions = {**combat.entity_positions, 'target': {'x': 5, 'y': 6},
        observer.id: {'x': 15, 'y': 19}, holder.id: {'x': 7, 'y': 6}, 'backup': BACKUP}
    combat.grid_data = {}
    if multiplayer:
        combat.turn_order = [{**row, 'is_player': True} if row['character_id'] == observer.id else row
                             for row in combat.turn_order]
    combat.turn_order = [*combat.turn_order, {'character_id': 'backup', 'name': backup['name'], 'is_enemy': True},
        {'character_id': holder.id, 'name': holder.name, 'is_player': True}]
    combat.current_turn_index = len(combat.turn_order) - 1
    await db.commit()
    sight = resolve_counterspell_eligibility(reactor=observer, caster_id=holder.id, combat=combat)
    assert sight['distance_ft'] == 65 and not sight['can_counterspell']
    return holder, guest_headers


def hp(snapshot):
    return {row['id']: row['hp_current'] for row in snapshot['state']['enemies']}


def slots(snapshot):
    return {row['id']: row['spell_slots'] for row in snapshot['state']['enemies']}


def ready_row(response):
    row, = response['maneuver_effect']['ready_action_results']
    return row


@pytest.mark.integration
@pytest.mark.parametrize('spell,defense,targeting,third', [
    ('Fire Bolt', 'decline', None, None),
    ('Fire Bolt', 'counterspell', None, None),
    ('Fire Bolt', 'exhausted', None, None),
    ('Magic Missile', 'decline', None, None),
    ('Scorching Ray', 'decline', 'planned', None),
    ('Scorching Ray', 'decline', 'sequential', 'stop'),
    ('Scorching Ray', 'counterspell', 'sequential', 'continue'),
], ids=['fire-decline', 'fire-counter', 'fire-exhausted', 'missile-split', 'ray-fixed',
        'ray-selected-stop', 'ray-selected-continue'])
async def test_active_pushing_preserves_original_ready_spell_shield(
        client, db_session, pushing_battle, combat_turn_intent, recorded_dice, monkeypatch,
        spell, defense, targeting, third):
    session, combat, hero, observer, headers, url, attack_body = pushing_battle
    label = '-'.join(('push', spell.casefold().replace(' ', '-'), defense, targeting or 'single', third or 'end'))
    if directory := os.environ.get('C205_EVIDENCE_DIR'):
        monkeypatch.setenv('C189_EVIDENCE_DIR', directory)
    missile = spell == 'Magic Missile'
    ray = spell == 'Scorching Ray'
    level = 2 if ray else int(missile)
    sequential = targeting == 'sequential'
    has_shield = defense != 'exhausted'
    blocked, countered = defense == 'decline', defense == 'counterspell'
    multiplayer = third == 'continue'
    defender = 'backup' if sequential else 'target'
    holder, counter_headers = await prepare_casters(db_session, pushing_battle, spell, level, sequential,
                                                     has_shield, multiplayer)
    ready_slots = {'1st' if level == 1 else '2nd': 1} if level else {}

    async def raw(name, endpoint, body=None, *, status=200, auth=headers):
        return await request(client, f'{label}-{name}', url + endpoint, auth, body, status=status)

    async def snapshot():
        result = await stored(db_session, pushing_battle)
        await db_session.refresh(holder)
        return {**result, 'ready_slots': deepcopy(holder.spell_slots), 'concentration': holder.concentration}

    rng, rolls = recorded_dice
    if sequential:
        attacks, damages = [14, 10] + ([14] if multiplayer else []), [2, 3, 3, 4, 5, 6]
    elif ray:
        attacks, damages = [10, 1, 1], [3, 4]
    elif missile:
        attacks, damages = [], [3]
    else:
        attacks, damages = [10], [3, 4]
    rng(d20=[19, 1, *attacks], damage=[3, 3, 3, *damages])

    ready = await combat_turn_intent(session.id, {'entity_id': holder.id, 'action_type': 'spell',
        'target_id': 'target', 'trigger': 'target_moves', 'spell_name': spell, 'spell_level': level,
        **({'ray_targeting': targeting} if ray else {})})
    declared = await raw('declare', '/ready-action', ready)
    prepared = await snapshot()
    assert prepared['ready_slots'] == ready_slots
    assert ready_spell_concentration_matches(prepared['turns'][holder.id]['ready_action'], holder.concentration)
    assert declared['turn_state']['action_used'] and not declared['turn_state']['reaction_used'] and not rolls
    end = await raw('end-holder', '/end-turn', await combat_turn_intent(session.id))
    assert end['next_turn_index'] == 0
    await db_session.refresh(combat)
    attack = {**attack_body, 'target_id': 'target', 'expected_turn_token': turn_token(combat)}
    armed = await raw('original-attack-roll', '/attack-roll', attack)
    assert armed['pending_maneuver'] and not armed.get('pending_counterspell')
    maneuver = {'character_id': hero.id, 'combat_id': combat.id, 'reaction_type': 'pushing_attack',
        'target_id': 'target', 'maneuver_distance_ft': 15,
        'pending_reaction_id': armed['reaction_prompt']['pending_reaction_id']}
    selected = await raw('original-maneuver', '/reaction', maneuver)
    original_save = selected['maneuver']['save_result']
    assert (original_save['ability'], original_save['d20'], original_save['dc'], original_save['success']) == (
        'str', 1, 15, False)
    damage = {'pending_attack_id': armed['pending_attack_id']}
    initial = await raw('original-damage', '/damage-roll', damage)
    assert initial['pending_pushing'] and initial['pending_movement'] and rolls == WEAPON_DICE
    assert initial['total_damage'] == 12 and initial['damage_roll']['rolls'] == [3, 3]
    assert initial['maneuver_effect']['distance_ft'] == 5 and initial['maneuver_effect']['path'] == [FIRST]
    assert initial['reaction_prompt']['trigger'] == 'readied_spell'
    assert initial['reaction_prompt']['reactor_character_id'] == holder.id
    opened = await snapshot()
    assert hp(opened) == {'target': 88, 'backup': 100}
    assert opened['positions']['target'] == FIRST and opened['positions']['backup'] == BACKUP
    assert opened['hero_resources']['superiority_dice_remaining'] == 2
    assert opened['turns'][hero.id]['attacks_made'] == 1
    parent = movement_frame(combat, 'target', 0)
    assert parent['kind'] == 'pushing' and parent['source']['owner_id'] == hero.id
    assert parent['source']['pending_attack_id'] == damage['pending_attack_id']
    sight = resolve_counterspell_eligibility(reactor=observer, caster_id=defender, combat=combat)
    assert sight['distance_ft'] == 60 and sight['can_counterspell']
    assert enemy_shield_payment_choice(session, combat, opened['state']['enemies'][int(sequential)],
        None if missile else {'d20': 10, 'attack_total': 16, 'target_ac': 15, 'hit': True},
        magic_missile=missile) == (('1st', 1) if has_shield else None)
    assert await raw('exact-original-damage-before-release', '/damage-roll', damage) == initial
    release = ready_choice(holder, combat, initial['reaction_prompt'], 'ready_spell')
    if missile:
        offered = initial['reaction_prompt']['release_targets']
        assert offered['required_target_id'] == 'target' and offered['dart_count'] == 3
        assert 'backup' in {entry['id'] for entry in offered['candidates']}
        await raw('invalid-first-dart', '/reaction',
                  {**release, 'ready_spell_target_ids': ['backup', 'target', 'target']}, status=409)
        assert await snapshot() == opened and rolls == WEAPON_DICE
        release['ready_spell_target_ids'] = ['target', 'backup', 'target']
    released = await raw('actual-ready-release', '/reaction', release)
    if sequential:
        chooser = released['reaction_prompt']
        assert chooser['trigger'] == 'ray_target_choice' and chooser['ray_progress'] == {'current': 2, 'total': 3}
        before_choice = await snapshot()
        first, = before_choice['turns'][holder.id][FRAME]['context']['pending']['ray_sequence']['results']
        assert (first['target_id'], first['attack_roll']['d20'], first['damage']) == ('target', 14, 5)
        assert hp(before_choice) == {'target': 83, 'backup': 100}
        assert before_choice['positions']['target'] == FIRST and rolls == WEAPON_DICE + OPENING_BEAM
        second = ray_choice(holder, combat, chooser, 'ray_target', 'backup')
        if multiplayer:
            await raw('guest-cannot-select-second', '/reaction', second, status=403, auth=counter_headers)
            assert await snapshot() == before_choice and rolls == WEAPON_DICE + OPENING_BEAM
        stage = await raw('actual-select-second', '/reaction', second)
    else:
        stage = released

    paused = await snapshot()
    replay = await raw('original-damage-after-defense-roll', '/damage-roll', damage)
    assert replay['total_damage'] == initial['total_damage'] and replay['damage_roll'] == initial['damage_roll']
    assert paused['ready_slots'] == ready_slots and paused['concentration'] is None
    assert paused['hero_resources']['superiority_dice_remaining'] == 2 and paused['turns'][hero.id]['attacks_made'] == 1
    assert ready_row(replay)['actor_id'] == holder.id

    origins = [
        (f"ready:{ready['request_id']}", holder.id, ReadyActionRequest(**ready).model_dump(exclude_none=True)),
        (f"damage:{damage['pending_attack_id']}", hero.id, damage),
        reaction_origin(maneuver, hero.id), reaction_origin(release, holder.id),
    ]
    if sequential:
        origins.append(reaction_origin(second, holder.id))
    attack_key = f"attack:{attack['request_id']}"
    attack_payload = AttackRollRequest(**attack).model_dump(
        exclude={'d20_value', 'second_d20_value', 'lucky_d20_value', 'bardic_inspiration_roll', 'maneuver'})
    attack_fingerprint = receipt_for(session, combat, attack_key, hero.id, attack_payload)
    fingerprints = {key: receipt_for(session, combat, key, actor, payload) for key, actor, payload in origins}
    facts = {'hp': hp(paused), 'slots': slots(paused), 'dice': list(rolls), 'mover': 'target',
        'defender': defender, 'position': paused['positions']['target'], 'attack_fingerprint': attack_fingerprint,
        'origins': fingerprints, 'physical_damage': replay['total_damage'],
        'ready_result': ready_row(replay), 'pending_counterspell': bool(stage.get('pending_counterspell')),
        'pending_pushing': bool(stage.get('pending_pushing')), 'pending_movement': bool(stage.get('pending_movement'))}
    capture(f'{label}-observed', facts)
    paid_attack = WEAPON_DICE + (OPENING_BEAM if sequential else []) + ([] if missile else [(20, 10)])
    shield = None
    if has_shield:
        assert facts['pending_counterspell'] and facts['pending_pushing'] and facts['pending_movement'], facts
        assert facts['hp'] == {'target': 83 if sequential else 88, 'backup': 100}
        assert facts['slots'] == {'target': {'1st': 0}, 'backup': {'1st': 0}}
        assert facts['position'] == FIRST and rolls == paid_attack
        assert paused['turns'][defender]['reaction_used'] and paused['turns'][holder.id]['reaction_used']
        assert replay['pending_counterspell'] and replay['maneuver_effect']['path'] == [FIRST]
        window, = read_gameplay_state(session).adjudication.instant_counter_windows.values()
        assert window.caster_id == defender and window.cast_state['movement_owner_id'] == 'target'
        original_hit = paused['turns'][holder.id][FRAME]
        assert original_hit['target_id'] == 'target' and window.cast_state['parent_frame'] == original_hit
        pending = original_hit['context']['pending']
        if missile:
            sequence = pending['missile_sequence']
            assert sequence['darts'] == ['target', 'backup', 'target']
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
        bindings = {origin['key'] for origin in window.cast_state['movement_receipts']}
        assert f"damage:{damage['pending_attack_id']}" in bindings
        assert reaction_origin(release, holder.id)[0] in bindings
        if sequential:
            assert reaction_origin(second, holder.id)[0] in bindings
        capture(f'{label}-paid-window', {'defender': defender, 'origin_count': len(bindings),
            'owner': window.cast_state['movement_owner_id'], 'dice': list(rolls), 'position': FIRST})
        assert await raw('exact-waiting-damage', '/damage-roll', damage) == replay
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
        if multiplayer:
            host_view = await raw('host-reload', '')
            assert prompt['pending_reaction_id'] not in str(host_view)
            assert prompt['pending_reaction_id'] not in str(stage) and prompt['pending_reaction_id'] not in str(replay)
            await raw('host-cannot-counter', '/reaction', shield, status=403)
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
    else:
        assert not facts['pending_counterspell']
        result = stage

    if sequential:
        pre_third = await snapshot()
        assert result['pending_pushing'] and result['pending_movement'] and not result.get('pending_counterspell')
        assert pre_third['positions']['target'] == FIRST and pre_third['positions']['backup'] == BACKUP
        assert hp(pre_third) == {'target': 83, 'backup': 100 if blocked else 93}
        after_second_dice = paid_attack + ([] if blocked else [(6, 3), (6, 4)])
        assert rolls == after_second_dice
        beam_one, beam_two = pre_third['turns'][holder.id][FRAME]['context']['pending']['ray_sequence']['results']
        assert beam_one == first and (beam_two['target_id'], beam_two['damage']) == ('backup', 0 if blocked else 7)
        assert beam_two['attack_roll']['d20'] == 10 and beam_two['attack_roll']['attack_total'] == 16
        assert beam_two['attack_roll']['target_ac'] == (20 if blocked else 15)
        board = await raw('holder-reload-third', '')
        next_ray = board['turn_states'][holder.id]['pending_attack_reaction']
        assert next_ray['trigger'] == 'ray_target_choice' and next_ray['ray_progress'] == {'current': 3, 'total': 3}
        for name, endpoint, body in [('damage', '/damage-roll', damage), ('release', '/reaction', release),
                                     ('second', '/reaction', second)]:
            recovered = await raw(f'{name}-before-third', endpoint, body)
            assert recovered['pending_pushing'] and not recovered.get('pending_counterspell')
            assert recovered['reaction_prompt']['pending_reaction_id'] == next_ray['pending_reaction_id']
        assert await raw('shield-before-third', '/reaction', shield, auth=counter_headers) == result
        capture(f'{label}-before-third', {'hp': hp(pre_third), 'first': beam_one, 'second': beam_two,
            'physical_position': FIRST, 'dice': list(rolls)})
        ending = ray_choice(holder, combat, next_ray, 'ray_target' if multiplayer else 'decline',
                            'target' if multiplayer else None)
        if multiplayer:
            await raw('guest-cannot-select-third', '/reaction', ending, status=403, auth=counter_headers)
            assert await snapshot() == pre_third and rolls == after_second_dice
        result = await raw('actual-third-choice', '/reaction', ending)
        await db_session.refresh(session)
        receipt_for(session, combat, *reaction_origin(ending, holder.id))
    assert not result.get('pending_movement') and not result.get('pending_pushing') and not result.get('pending_counterspell')
    terminal = await raw('terminal-original-damage', '/damage-roll', damage)
    effect = terminal['maneuver_effect']
    assert terminal['damage_roll'] == initial['damage_roll'] and terminal['total_damage'] == 12
    assert effect['save'] == original_save and effect['path'] == ROUTE and effect['distance_ft'] == 15
    result_ready = ready_row(terminal)
    assert result_ready['actor_id'] == holder.id and result_ready['turn_state']['reaction_used']
    dice = result_ready.get('dice_detail') or {}
    expected = paid_attack.copy()
    hps = {'target': 88, 'backup': 100}
    if missile:
        assert [dart['target_id'] for dart in dice['missiles']] == ['target', 'backup', 'target']
        assert [dart['damage'] for dart in dice['missiles']] == [0, 4, 0]
        assert dice['base_roll']['rolls'] == [3] and dice['base_roll']['total'] == 4
        expected.append((4, 3))
        hps['backup'] = 96
        total = 4
    elif ray:
        if sequential:
            rays = [('target', 14, 5), ('backup', 10, 0 if blocked else 7)]
            if multiplayer:
                rays.append(('target', 14, 11))
                expected += [(6, 3), (6, 4), (20, 14), (6, 5), (6, 6)]
        else:
            rays = [('target', 10, 0), ('target', 1, 0), ('target', 1, 0)]
            expected += [(20, 1), (20, 1)]
        assert [(row['target_id'], row['attack_roll']['d20'], row['damage'])
                for row in dice['rays'] if row.get('attack_roll')] == rays
        for target, _, amount in rays:
            hps[target] -= amount
        total = sum(amount for _, _, amount in rays)
        assert [(item['caster_id'], item['ray_index'], item['counterspelled']) for item in dice['enemy_shields']] == [
            (defender, 2 if sequential else 1, countered)]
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
    assert hp(final) == hps and terminal['target_state']['hp_current'] == hps['target']
    assert final['positions']['target'] == LAST and final['positions']['backup'] == BACKUP
    assert final['caster_slots'] == {'3rd': 1 - int(countered)}
    assert final['hero_resources']['superiority_dice_remaining'] == 2 and final['turns'][hero.id]['attacks_made'] == 1
    assert final['ready_slots'] == ready_slots and final['concentration'] is None
    assert slots(final) == {'target': {'1st': 0}, 'backup': {'1st': 0}}
    assert not movement_frame(combat, 'target', 0) and not read_gameplay_state(session).adjudication.instant_counter_windows
    capture(f'{label}-terminal', {'hp': hps, 'path': effect['path'], 'dice': list(rolls),
        'superiority_remaining': final['hero_resources']['superiority_dice_remaining'],
        'counter_slots': final['caster_slots'], 'ready_damage': result_ready['damage']})

    commands = [('ready', '/ready-action', ready, declared, headers),
                ('attack', '/attack-roll', attack, selected, headers),
                ('maneuver', '/reaction', maneuver, None, headers),
                ('damage', '/damage-roll', damage, terminal, headers),
                ('release', '/reaction', release, None, headers)]
    if has_shield:
        commands.append(('shield', '/reaction', shield, None, counter_headers))
    if sequential:
        commands.extend([('second', '/reaction', second, None, headers), ('third', '/reaction', ending, None, headers)])
    for name, endpoint, body, prior, auth in commands:
        first = await raw(f'terminal-{name}-first', endpoint, body, auth=auth)
        if prior is not None:
            assert first == prior
        else:
            assert not first.get('pending_counterspell')
            if name == 'maneuver':
                assert first['maneuver']['save_result'] == original_save
            elif multiplayer and auth is counter_headers:
                from api.combat._shared import _project_combat_event_for_user
                expected_effect = (await _project_combat_event_for_user(
                    db_session, session, observer.user_id, {'maneuver_effect': deepcopy(effect)}
                ))['maneuver_effect']
                assert first['maneuver_effect'] == expected_effect
            else:
                assert first['maneuver_effect'] == effect
        assert await raw(f'terminal-{name}-again', endpoint, body, auth=auth) == first
    assert await snapshot() == final and rolls == expected
