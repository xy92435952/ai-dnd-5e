"""A real Ready weapon pushes an enemy into another character's held spell."""
from copy import deepcopy
from datetime import datetime, timezone
import os
from uuid import uuid4

import pytest

from api.auth import create_token
from api.combat.schemas import MoveRequest, ReadyActionRequest
from models import SessionMember, User
from services.character_control_service import set_character_control
from services.combat_death_save_service import turn_token
from services.combat_evasive_service import move_command_payload
from services.combat_fall_move_service import authored_drop_at
from services.combat_movement_frame_service import movement_frame
from services.combat_pushing_service import plan_push
from services.combat_reaction_service import resolve_counterspell_eligibility
from services.combat_ready_spell_hit_service import FRAME
from services.dnd_rules import calc_derived
from services.enemy_shield_service import enemy_shield_payment_choice
from services.gameplay_domain import read_gameplay_state, write_gameplay_state
from tests.integration.test_ai_enemy_movement import setup_enemy_move
from tests.integration.test_authoritative_combat_spells import spell_battle  # noqa: F401
from tests.integration.test_banishment_pushing_aftermath import human_ready_source
from tests.integration.test_long_casting_counterspell import choice as counter_choice
from tests.integration.test_ray_target_choice import choice as ray_choice
from tests.integration.test_reaction_pushing import select as pushing_choice
from tests.integration.test_ready_enemy_weapon_shield_counters_189 import capture, request, saved
from tests.integration.test_ready_trigger_choice import choice as ready_choice
from tests.integration.test_spell_hit_shield import shield_battle  # noqa: F401
from tests.integration.test_thunderwave_ready_scorching_ray_shield_receipts_204 import receipt_for, reaction_origin
from tests.integration.test_weapon_shield_counterspell_186 import recorded_dice  # noqa: F401


FIRST = {'x': 7, 'y': 4}
PUSHED = {'x': 8, 'y': 4}
BACKUP = {'x': 9, 'y': 8}
THIRD = {'x': 11, 'y': 9}
WEAPON_DICE = [(20, 19), (8, 3), (20, 1), (8, 5)]
FIRST_RAY = [(20, 14), (6, 2), (6, 3)]


async def actors(db, fixture, spell, level, sequential, has_shield, guest, dual):
    session, fighter, combat, headers, _, observer = fixture
    holder = await human_ready_source(db, session, combat, identity=str(uuid4()))
    guest_headers = headers
    if guest:
        member = User(id=str(uuid4()), username=f'linked-209-{uuid4().hex[:8]}', password_hash='unused')
        db.add(member)
        await db.flush()
        session.is_multiplayer, session.host_user_id = True, fighter.user_id
        observer.user_id, observer.is_player = member.id, True
        set_character_control(session, observer, user_id=member.id)
        now = datetime.now(timezone.utc).replace(tzinfo=None)
        db.add_all([
            SessionMember(session_id=session.id, user_id=fighter.user_id, character_id=fighter.id,
                          role='host', last_seen_at=now),
            SessionMember(session_id=session.id, user_id=member.id, character_id=observer.id,
                          role='player', last_seen_at=now),
        ])
        guest_headers = {'Authorization': f'Bearer {create_token(member.id, member.username)}'}
    scores = {'str': 10, 'dex': 10, 'con': 12, 'int': 16, 'wis': 10, 'cha': 10}
    fighter_scores = {**scores, 'str': 16, 'con': 14}
    fighter.char_class, fighter.subclass, fighter.level = 'Fighter', 'Battle Master', 5
    fighter.ability_scores = fighter_scores
    fighter.derived = calc_derived('Fighter', 5, fighter_scores, 'Battle Master')
    fighter.known_spells, fighter.prepared_spells, fighter.cantrips, fighter.spell_slots = [], [], [], {}
    fighter.class_resources = {'maneuvers_known': ['pushing'], 'superiority_dice_remaining': 3}
    fighter.equipment = {'weapons': [{'name': 'Longsword', 'equipped': True}]}
    set_character_control(session, holder, user_id=fighter.user_id)
    if not guest:
        set_character_control(session, observer, user_id=fighter.user_id)
    for wizard in (holder, observer):
        wizard.char_class, wizard.subclass, wizard.level = 'Wizard', None, 5
        wizard.ability_scores, wizard.derived = deepcopy(scores), calc_derived('Wizard', 5, scores)
        wizard.class_resources, wizard.equipment, wizard.cantrips = {}, {}, []
    holder.known_spells = holder.prepared_spells = [spell] if level else []
    holder.cantrips = [] if level else [spell]
    holder.spell_slots = {'1st' if level == 1 else '2nd': 2} if level else {}
    observer.known_spells = observer.prepared_spells = ['Counterspell']
    observer.spell_slots = {'3rd': 1}
    target = deepcopy(session.game_state['enemies'][0])
    target.update(name='Moving Shield wizard', char_class='Wizard', level=5, ability_scores=scores, size='Medium',
        known_spells=['Shield'], prepared_spells=['Shield'], spell_slots={'1st': int(has_shield and not sequential)},
        equipment={}, class_resources={}, conditions=[], condition_durations={}, concentration=None)
    target['derived']['ac'] = 15
    backup = {**deepcopy(target), 'id': 'backup', 'name': 'Second Shield wizard',
              'spell_slots': {'1st': int(sequential or dual)}}
    third = {**deepcopy(target), 'id': 'third', 'name': 'Third beam wizard', 'spell_slots': {'1st': int(guest)}}
    session.game_state = {**session.game_state, 'enemies': [target, backup, third]}
    combat.turn_order = [combat.turn_order[0], {'character_id': holder.id, 'name': holder.name, 'is_player': True},
        {**combat.turn_order[1], 'is_player': guest}, combat.turn_order[2],
        {'character_id': 'backup', 'name': backup['name'], 'is_enemy': True},
        {'character_id': 'third', 'name': third['name'], 'is_enemy': True}]
    combat.current_turn_index = 0
    combat.entity_positions = {fighter.id: {'x': 6, 'y': 4}, holder.id: {'x': 6, 'y': 5},
        observer.id: {'x': 19, 'y': 5}, 'target': {'x': 8, 'y': 5}, 'backup': BACKUP, 'third': THIRD}
    combat.grid_data = {}
    assert authored_drop_at(combat, PUSHED) is None
    await db.commit()
    return holder, guest_headers


def hp(state):
    return {row['id']: row['hp_current'] for row in state['game_state']['enemies']}


def spell_rows(value, caster_id):
    if isinstance(value, dict):
        if value.get('type') == 'ready_action' and value.get('action_type') == 'spell' and value.get('actor_id') == caster_id:
            yield value
        for item in value.values():
            yield from spell_rows(item, caster_id)
    elif isinstance(value, list):
        for item in value:
            yield from spell_rows(item, caster_id)


@pytest.mark.integration
@pytest.mark.parametrize('spell,defense,targeting,third', [
    ('Fire Bolt', 'decline', None, None),
    ('Fire Bolt', 'counterspell', None, None),
    ('Fire Bolt', 'exhausted', None, None),
    ('Magic Missile', 'decline', None, None),
    ('Magic Missile', 'decline', None, 'dual'),
    ('Scorching Ray', 'decline', 'planned', None),
    ('Scorching Ray', 'decline', 'sequential', 'stop'),
    ('Scorching Ray', 'counterspell', 'sequential', 'continue'),
], ids=['fire-decline', 'fire-counter', 'fire-exhausted', 'missile-split', 'missile-dual', 'ray-fixed',
        'ray-selected-stop', 'ray-selected-continue'])
async def test_linked_ready_weapon_push_retains_both_paid_releases_and_shield(
        client, db_session, shield_battle, combat_turn_intent, recorded_dice, monkeypatch,
        spell, defense, targeting, third):
    session, fighter, combat, headers, _, observer = shield_battle
    label = '-'.join(('linked', spell.casefold().replace(' ', '-'), defense, targeting or 'single', third or 'end'))
    if directory := os.environ.get('C209_EVIDENCE_DIR'):
        monkeypatch.setenv('C189_EVIDENCE_DIR', directory)
    missile, ray = spell == 'Magic Missile', spell == 'Scorching Ray'
    level = 2 if ray else int(missile)
    has_shield, countered, blocked = defense != 'exhausted', defense == 'counterspell', defense == 'decline'
    sequential, guest, dual = targeting == 'sequential', third == 'continue', third == 'dual'
    defender = 'backup' if sequential else 'target'
    url, _, planner = await setup_enemy_move(client, db_session, shield_battle, combat_turn_intent,
                                              monkeypatch, 'dash', ready=False)
    holder, counter_headers = await actors(db_session, shield_battle, spell, level, sequential, has_shield, guest, dual)
    slots = {'1st' if level == 1 else '2nd': 1} if level else {}

    async def raw(name, endpoint, body=None, *, status=200, auth=headers):
        return await request(client, f'{label}-{name}', url + endpoint, auth, body, status=status)

    async def snapshot():
        st = await saved(db_session, session, combat, fighter, observer)
        await db_session.refresh(holder)
        return {**st, 'holder_slots': deepcopy(holder.spell_slots), 'concentration': holder.concentration,
                'superiority': fighter.class_resources['superiority_dice_remaining']}

    rng, rolls = recorded_dice
    if sequential:
        attacks, damages = ([14, 10, 10] if guest else [14, 10]), [2, 3, 3, 4]
    elif ray:
        attacks, damages = [10, 1, 1], [3, 4]
    elif missile:
        attacks, damages = [], [3]
    else:
        attacks, damages = [10], [3, 4]
    rng(d20=[19, 1, *attacks], damage=[3, 5, *damages])
    weapon_intent = await combat_turn_intent(session.id, {'entity_id': fighter.id, 'action_type': 'attack',
        'target_id': 'target', 'trigger': 'target_moves'})
    held_weapon = await raw('held-weapon', '/ready-action', weapon_intent)
    assert held_weapon['turn_state']['action_used'] and not held_weapon['turn_state']['reaction_used']
    assert (await raw('end-fighter', '/end-turn', await combat_turn_intent(session.id)))['next_turn_index'] == 1
    spell_intent = await combat_turn_intent(session.id, {'entity_id': holder.id, 'action_type': 'spell',
        'target_id': 'target', 'trigger': 'target_moves', 'trigger_match': 'leaves_reach', 'spell_name': spell,
        'spell_level': level, **({'ray_targeting': targeting} if ray else {})})
    held_spell = await raw('held-spell', '/ready-action', spell_intent)
    assert held_spell['turn_state']['ready_action']['trigger_match'] == 'leaves_reach'
    for index in (2, 3):
        current_headers = counter_headers if index == 3 else headers
        ended_party = await raw(f'end-party-{index}', '/end-turn', await combat_turn_intent(session.id), auth=current_headers)
        assert ended_party['next_turn_index'] == index
    await db_session.refresh(combat)
    ai = {'combat_id': combat.id, 'expected_turn_token': turn_token(combat)}
    entered = await raw('actual-ai-dash', '/ai-turn', ai)
    prompt = entered['reaction_prompt']
    assert entered['pending_movement'] and prompt['trigger'] == 'readied_attack' and prompt['reactor_character_id'] == fighter.id
    assert prompt['target_id'] == 'target' and not rolls and planner.await_count == 1
    await db_session.refresh(combat)
    assert combat.entity_positions['target'] == FIRST and combat.turn_states['target']['movement_used'] == 1
    original_move = movement_frame(combat, 'target', 0)
    create_move = MoveRequest.model_validate(original_move['request'])
    assert create_move.entity_id == 'target' and create_move.expected_turn_token == ai['expected_turn_token']
    assert create_move.combat_id == combat.id and create_move.request_id == (
        combat.turn_states['target']['ai_attack_continuation']['movement']['request_id'])
    weapon = ready_choice(fighter, combat, prompt, 'ready_attack')
    hit = await raw('actual-weapon-release', '/reaction', weapon)
    attack_prompt = hit['reaction_prompt']
    assert hit['pending_movement'] and not hit.get('pending_counterspell') and attack_prompt['maneuver_stage'] == 'hit'
    assert plan_push(combat, source_id=fighter.id, target_id='target', distance_ft=5)['to'] == PUSHED
    push = pushing_choice(fighter, combat, attack_prompt, distance=5)
    pushed = await raw('actual-push-choice', '/reaction', push)
    spell_prompt = pushed['reaction_prompt']
    before = await snapshot()
    assert pushed['pending_movement'] and spell_prompt['trigger'] == 'readied_spell'
    assert spell_prompt['reactor_character_id'] == holder.id and spell_prompt['target_id'] == 'target'
    parent, depth_one = movement_frame(combat, 'target', 0), movement_frame(combat, 'target', 1)
    assert depth_one['source']['kind'] == 'movement_hit' and depth_one['phase'] == 'ready'
    assert depth_one['pending']['attack_origin']['kind'] == 'movement_attack'
    assert depth_one['source']['parent_owner_id'] == 'target' and depth_one['source']['parent_depth'] == 0
    push_effect = depth_one['progress']['result']
    assert push_effect['distance_ft'] == 5 and push_effect['save']['d20'] == 1 and not push_effect['save']['success']
    assert depth_one['progress']['position'] == before['positions']['target'] == PUSHED
    assert parent['request'] == create_move.model_dump() and parent['origin'] == PUSHED
    assert before['turns']['target']['movement_used'] == 1 and before['concentration']
    assert before['superiority'] == 2 and before['turns'][fighter.id]['reaction_used']
    assert hp(before) == {'target': 89, 'backup': 100, 'third': 100} and rolls == WEAPON_DICE
    target = before['game_state']['enemies'][int(sequential)]
    assert enemy_shield_payment_choice(session, combat, target,
        None if missile else {'hit': True, 'd20': 10, 'attack_total': 16, 'target_ac': 15},
        magic_missile=missile) == (('1st', 1) if has_shield else None)
    own_sight = resolve_counterspell_eligibility(reactor=observer, caster_id=holder.id, combat=combat)
    shield_sight = resolve_counterspell_eligibility(reactor=observer, caster_id=defender, combat=combat)
    assert own_sight['distance_ft'] == 65 and not own_sight['can_counterspell'] and shield_sight['can_counterspell']

    release = ready_choice(holder, combat, spell_prompt, 'ready_spell')
    if missile:
        assert spell_prompt['release_targets']['required_target_id'] == 'target'
        release['ready_spell_target_ids'] = ['target', 'backup', 'third' if dual else 'target']
    stage = await raw('actual-spell-release', '/reaction', release)
    if sequential:
        chooser = stage['reaction_prompt']
        assert chooser['trigger'] == 'ray_target_choice' and chooser['ray_progress'] == {'current': 2, 'total': 3}
        before_second = await snapshot()
        assert hp(before_second) == {'target': 84, 'backup': 100, 'third': 100}
        assert before_second['positions']['target'] == PUSHED and rolls == WEAPON_DICE + FIRST_RAY
        second = ray_choice(holder, combat, chooser, 'ray_target', 'backup')
        if guest:
            await raw('guest-cannot-select-second', '/reaction', second, status=403, auth=counter_headers)
            assert await snapshot() == before_second and rolls == WEAPON_DICE + FIRST_RAY
        stage = await raw('actual-select-second', '/reaction', second)
    paused = await snapshot()
    origins = [(f'move:{create_move.request_id}', 'target', move_command_payload(create_move)),
        *[(f"ready:{body['request_id']}", body['entity_id'], ReadyActionRequest(**body).model_dump(exclude_none=True))
          for body in (weapon_intent, spell_intent)],
        *[reaction_origin(body, body['character_id']) for body in (weapon, push, release)]]
    if sequential:
        origins.append(reaction_origin(second, holder.id))
    fingerprints = {key: receipt_for(session, combat, key, actor, body) for key, actor, body in origins}
    facts = {'hp': hp(paused), 'position': paused['positions']['target'], 'origins': fingerprints,
        'dice': list(rolls), 'movement_used': paused['turns']['target']['movement_used'],
        'pending_counterspell': bool(stage.get('pending_counterspell')), 'pending_movement': bool(stage.get('pending_movement')),
        'actual_move': create_move.model_dump(), 'ai': ai, 'defender': defender}
    capture(f'{label}-observed', facts)
    before_defense = WEAPON_DICE + (FIRST_RAY if sequential else []) + ([] if missile else [(20, 10)])

    observer_command = None
    if has_shield:
        assert facts['pending_counterspell'] and facts['pending_movement'], facts
        assert facts['position'] == PUSHED and facts['movement_used'] == 1 and rolls == before_defense
        assert facts['hp'] == {'target': 84 if sequential else 89, 'backup': 100, 'third': 100}
        assert paused['game_state']['enemies'][int(sequential)]['spell_slots'] == {'1st': 0}
        assert paused['turns'][defender]['reaction_used'] and paused['turns'][holder.id]['reaction_used']
        assert paused['holder_slots'] == slots and paused['concentration'] is None and paused['superiority'] == 2
        pending = paused['turns'][holder.id][FRAME]['context']['pending']
        if missile:
            sequence = pending['missile_sequence']
            assert sequence['darts'] == release['ready_spell_target_ids'] and not sequence['dart_checkpoints']
            assert sequence['phase'] == 'shields' and not sequence.get('shared_damage')
        else:
            attack = pending['attack_roll']
            assert (attack['d20'], attack['attack_total'], attack['target_ac']) == (10, 16, 15)
        if sequential:
            assert pending['ray_sequence']['selected_index'] == 1 and pending['ray_sequence']['results'][0]['damage'] == 5
        window, = read_gameplay_state(session).adjudication.instant_counter_windows.values()
        assert window.caster_id == defender and window.cast_state['movement_owner_id'] == 'target'
        assert window.cast_state['movement_depth'] == 1
        assert [(item.caster_id, item.side, item.spell_level) for item in window.stack] == [(defender, 'enemy', 1)]
        ai_key = f"ai-enemy-ready-spell-origin:{combat.id}:{ai['expected_turn_token']}"
        fingerprints[ai_key] = receipt_for(session, combat, ai_key, 'target', ai)
        exact_ai = await raw('original-ai-waiting', '/ai-turn', ai)
        assert exact_ai['pending_movement'] and exact_ai['pending_counterspell']
        assert await raw('exact-ai-waiting-again', '/ai-turn', ai) == exact_ai
        replay_weapon = await raw('weapon-waiting', '/reaction', weapon)
        replay_push = await raw('push-waiting', '/reaction', push)
        assert replay_weapon['pending_movement'] and replay_push['pending_movement']
        assert replay_weapon['pending_counterspell'] and replay_push['pending_counterspell']
        assert (await raw('release-waiting', '/reaction', release))['pending_counterspell']
        if sequential:
            assert await raw('second-waiting', '/reaction', second) == stage
        assert await snapshot() == paused and planner.await_count == 1 and rolls == before_defense
        board = await raw('observer-board', '', auth=counter_headers)
        current = board['turn_states'][observer.id]['pending_spell_reaction']
        assert current['trigger'] == 'spell_cast' and current['caster_id'] == defender
        assert current['spell_level'] == 1 and current['reactor_character_id'] == observer.id
        observer_command = counter_choice(observer, combat, current, defense,
            **({'spell_slot_level': 3} if countered else {}))
        await raw('wrong-shield-caster', '/reaction', {**observer_command, 'target_id': 'third'},
                  auth=counter_headers, status=409)
        await raw('wrong-original-push', '/reaction', {**push, 'maneuver_distance_ft': 10}, status=409)
        if guest:
            host = await raw('host-board', '')
            assert current['pending_reaction_id'] not in str(host) and current['pending_reaction_id'] not in str(exact_ai)
            await raw('host-cannot-counter', '/reaction', observer_command, status=403)
            await raw('changed-paid-second', '/reaction', {**second, 'target_id': 'target'}, status=409)
        assert await snapshot() == paused and rolls == before_defense and planner.await_count == 1
        if guest:
            for index, key in enumerate((ai_key, f'move:{create_move.request_id}', reaction_origin(weapon, fighter.id)[0],
                                        reaction_origin(push, fighter.id)[0], reaction_origin(release, holder.id)[0],
                                        reaction_origin(second, holder.id)[0])):
                game = read_gameplay_state(session)
                game.adjudication.combat_commands[key].fingerprint = '0' * 64
                write_gameplay_state(session, game)
                await db_session.commit()
                corrupt = await snapshot()
                await raw(f'stale-origin-{index}', '/reaction', observer_command, status=409, auth=counter_headers)
                assert await snapshot() == corrupt and rolls == before_defense and planner.await_count == 1
                game = read_gameplay_state(session)
                game.adjudication.combat_commands[key].fingerprint = fingerprints[key]
                write_gameplay_state(session, game)
                await db_session.commit()

        result = await raw('actual-counter-choice', '/reaction', observer_command, auth=counter_headers)
        effect = result['reaction_effect']
        assert effect['caster_id'] == defender and effect['slot_used'] == '1st'
        assert effect['counterspelled'] is countered and effect['hit_blocked'] is blocked
        if countered:
            payment, = [item for item in effect['counterspell_events'] if item['kind'] == 'paid']
            assert payment['caster_id'] == observer.id and payment['slot_level'] == 3
        await db_session.refresh(session)
        receipt_for(session, combat, *reaction_origin(observer_command, observer.id))
        if dual:
            assert result['pending_counterspell'] and result['pending_movement']
            assert hp(await snapshot()) == {'target': 89, 'backup': 100, 'third': 100} and rolls == WEAPON_DICE
            board = await raw('observer-board-second-shield', '')
            next_shield = board['turn_states'][observer.id]['pending_spell_reaction']
            assert next_shield['caster_id'] == 'backup'
            assert (await raw('exact-first-while-second-waits', '/reaction', observer_command))['pending_counterspell']
            second_shield = counter_choice(observer, combat, next_shield, 'decline')
            result = await raw('actual-second-shield', '/reaction', second_shield)
            assert result['reaction_effect']['caster_id'] == 'backup' and not result['reaction_effect']['counterspelled']
            await db_session.refresh(session)
            receipt_for(session, combat, *reaction_origin(second_shield, observer.id))
    else:
        assert not facts['pending_counterspell']
        result = stage

    if sequential:
        third_state = await snapshot()
        assert result['pending_movement'] and not result.get('pending_counterspell')
        assert third_state['positions']['target'] == PUSHED and third_state['turns']['target']['movement_used'] == 1
        assert hp(third_state) == {'target': 84, 'backup': 100 if blocked else 93, 'third': 100}
        expected_third = before_defense + ([] if blocked else [(6, 3), (6, 4)])
        assert rolls == expected_third
        ray_data = third_state['turns'][holder.id][FRAME]['context']['pending']['ray_sequence']
        first, second_beam = ray_data['results']
        assert (first['target_id'], first['attack_roll']['d20'], first['damage']) == ('target', 14, 5)
        assert (second_beam['target_id'], second_beam['attack_roll']['d20'], second_beam['damage']) == (
            'backup', 10, 0 if blocked else 7)
        board = await raw('holder-board-third', '')
        third_prompt = board['turn_states'][holder.id]['pending_attack_reaction']
        assert third_prompt['ray_progress'] == {'current': 3, 'total': 3}
        for name, path, body in [('ai', '/ai-turn', ai), ('weapon', '/reaction', weapon), ('push', '/reaction', push),
                                 ('release', '/reaction', release), ('second', '/reaction', second)]:
            replay = await raw(f'{name}-before-third', path, body)
            assert replay['pending_movement'] and not replay.get('pending_counterspell')
            assert replay['reaction_prompt']['pending_reaction_id'] == third_prompt['pending_reaction_id']
        assert await raw('shield-before-third', '/reaction', observer_command, auth=counter_headers) == result
        ending = ray_choice(holder, combat, third_prompt, 'ray_target' if guest else 'decline', 'third' if guest else None)
        if guest:
            await raw('guest-cannot-select-third', '/reaction', ending, auth=counter_headers, status=403)
            assert await snapshot() == third_state and rolls == expected_third
        result = await raw('actual-third-choice', '/reaction', ending)
        await db_session.refresh(session)
        receipt_for(session, combat, *reaction_origin(ending, holder.id))
    assert not result.get('pending_movement') and not result.get('pending_counterspell')
    ended = await raw('original-ai-finish', '/ai-turn', ai)
    assert not ended.get('pending_movement') and planner.await_count == 1
    final = await snapshot()
    assert final['positions']['target'] == PUSHED and final['turns']['target']['movement_used'] == 1
    assert final['positions']['backup'] == BACKUP and final['positions']['third'] == THIRD
    assert final['superiority'] == 2 and final['holder_slots'] == slots and final['concentration'] is None
    assert final['ally_slots'] == {'3rd': int(not countered)}
    assert not movement_frame(combat, 'target', 0) and not movement_frame(combat, 'target', 1)
    assert not read_gameplay_state(session).adjudication.instant_counter_windows
    final_push = await raw('final-push-read', '/reaction', push)
    final_release = await raw('final-spell-read', '/reaction', release)
    public_spell = next(spell_rows(final_release, holder.id), None) or next(spell_rows(final_push, holder.id))
    expected_hp = {'target': 89, 'backup': 100, 'third': 100}
    expected_rolls = before_defense.copy()
    dice = public_spell.get('dice_detail') or {}
    if missile:
        expected_hp['third' if dual else 'backup'] = 96
        expected_rolls.append((4, 3))
        assert [item['target_id'] for item in dice['missiles']] == release['ready_spell_target_ids']
        assert [item['damage'] for item in dice['missiles']] == ([0, 0, 4] if dual else [0, 4, 0])
        assert dice['base_roll']['rolls'] == [3] and dice['base_roll']['total'] == 4
        total = 4
    elif ray:
        beams = [('target', 10, 0), ('target', 1, 0), ('target', 1, 0)]
        shield_effects = [(defender, 1, False)]
        if sequential:
            beams = [('target', 14, 5), ('backup', 10, 7 if guest else 0)]
            shield_effects = [(defender, 2, guest)]
            if guest:
                beams.append(('third', 10, 0))
                expected_rolls += [(6, 3), (6, 4), (20, 10)]
                shield_effects.append(('third', 3, False))
        else:
            expected_rolls += [(20, 1), (20, 1)]
        actual = [(row['target_id'], row['attack_roll']['d20'], row['damage'])
                  for row in dice['rays'] if row.get('attack_roll')]
        assert actual == beams
        assert [(row['caster_id'], row['ray_index'], row['counterspelled'])
                for row in dice['enemy_shields']] == shield_effects
        for identity, _, amount in beams:
            expected_hp[identity] -= amount
        total = sum(row[2] for row in beams)
    else:
        total = 0 if blocked else 7
        expected_hp['target'] -= total
        if not blocked:
            expected_rolls += [(10, 3), (10, 4)]
        assert public_spell['attack_result']['d20'] == 10 and public_spell['attack_result']['attack_total'] == 16
    assert public_spell['damage'] == total and hp(final) == expected_hp and rolls == expected_rolls
    assert all(row['spell_slots'] == {'1st': 0} for row in final['game_state']['enemies'])
    capture(f'{label}-terminal', {'hp': expected_hp, 'dice': list(rolls), 'position': final['positions']['target'],
        'movement_used': final['turns']['target']['movement_used'], 'planner_calls': planner.await_count,
        'superiority_remaining': final['superiority'], 'generation': create_move.model_dump(), 'ready_damage': total})

    commands = [('held-weapon', '/ready-action', weapon_intent, headers, held_weapon),
                ('held-spell', '/ready-action', spell_intent, headers, held_spell),
                ('weapon', '/reaction', weapon, headers, None),
                ('push', '/reaction', push, headers, final_push),
                ('release', '/reaction', release, headers, final_release)]
    if observer_command:
        commands.extend([('shield', '/reaction', observer_command, counter_headers, None),
                         ('ai', '/ai-turn', ai, headers, ended)])
    else:
        # The legacy slotless path finishes its original turn once. A repeated
        # token is stale because this path has no paid Shield terminal receipt.
        await raw('legacy-ai-already-finished', '/ai-turn', ai, status=409)
        assert await snapshot() == final and rolls == expected_rolls and planner.await_count == 1
    if dual:
        commands.append(('second-shield', '/reaction', second_shield, headers, result))
    if sequential:
        commands.extend([('second', '/reaction', second, headers, None), ('third', '/reaction', ending, headers, None)])
    for name, path, body, user_headers, prior in commands:
        replayed = await raw(f'terminal-{name}-first', path, body, auth=user_headers)
        assert not replayed.get('pending_movement') and not replayed.get('pending_counterspell')
        if prior is not None:
            assert replayed == prior
        assert await raw(f'terminal-{name}-again', path, body, auth=user_headers) == replayed
    assert await snapshot() == final and rolls == expected_rolls and planner.await_count == 1
