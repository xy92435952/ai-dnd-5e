"""A separate enemy can absorb a held Fireball during the original NPC move."""
import json
import os
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from sqlalchemy import select

from api.auth import create_token
from api.combat.schemas import MoveRequest, ReactionRequest, ReadyActionRequest
from models import Character, CombatState, Module, Session, User
from services import ai_combat_agent
from services.combat_command_service import combat_command_fingerprint
from services.combat_death_save_service import turn_token
from services.combat_evasive_service import move_command_payload
from services.combat_movement_frame_service import movement_frame
from services.combat_reaction_command_service import reaction_command_payload
from services.dnd_rules import calc_derived
from services.gameplay_domain import read_gameplay_state, write_gameplay_state
from services.langgraph_client import langgraph_client
from tests.integration.test_authored_module_import import auth, upload, upload_env  # noqa: F401
from tests.integration.test_counterspell_check_210 import origin
from tests.integration.test_enemy_absorb_native_218 import ABSORB_ELEMENTS, MONSTER_ID, authored_package
from tests.integration.test_enemy_spell_shield_counters_188 import saved
from tests.integration.test_fireball_149_acceptance import assert_public, dictionaries
from tests.integration.test_long_casting_counterspell import choice as counter_choice
from tests.integration.test_ready_enemy_weapon_shield_counters_189 import capture, request
from tests.integration.test_ready_trigger_choice import choice as ready_choice
from tests.integration.test_weapon_shield_counterspell_186 import recorded_dice  # noqa: F401


pytestmark = pytest.mark.integration
SENTRY = 'archive-sentry'
POOL = [1, 2, 3, 4, 4, 3, 2, 5]
INITIATIVE = [(20, 19), (20, 14), (20, 9), (20, 3)]
AREA_DICE = [*INITIATIVE, (20, 4), (20, 17), *((6, value) for value in POOL)]


@pytest.mark.parametrize('mode', ['decline', 'counterspell', 'both', 'exhausted'])
async def test_held_fireball_preserves_different_mover_and_absorber(
        client, db_session, sample_user, sample_character, upload_env, combat_turn_intent,
        recorded_dice, monkeypatch, mode):
    if directory := os.environ.get('C222_EVIDENCE_DIR'):
        monkeypatch.setenv('C189_EVIDENCE_DIR', directory)
    caster = sample_character
    scores = dict(str=10, dex=10, con=14, int=16, wis=10, cha=10)
    caster.char_class, caster.subclass, caster.level = 'Wizard', None, 5
    caster.ability_scores, caster.derived = scores, calc_derived('Wizard', 5, scores)
    caster.hp_current = 30
    caster.cantrips = []
    caster.known_spells, caster.prepared_spells, caster.spell_slots = ['Fireball'], ['Fireball'], {'3rd': 1}
    caster.equipment, caster.class_resources, caster.conditions = {'gear': ['Component Pouch']}, {}, []
    observer = Character(id=str(uuid4()), user_id=sample_user.id, name='Archive observer', race='Human',
        char_class='Wizard', level=5, is_player=False, hp_current=30,
        ability_scores=dict(scores), derived=calc_derived('Wizard', 5, scores),
        known_spells=['Counterspell'], prepared_spells=['Counterspell'], spell_slots={'3rd': 1},
        class_resources={}, conditions=[], condition_durations={}, equipment={})
    outsider = User(id=str(uuid4()), username=f'c222-{uuid4().hex[:10]}', password_hash='unused')
    db_session.add_all([observer, outsider])
    await db_session.commit()
    outsider_headers = {'Authorization': f'Bearer {create_token(outsider.id, outsider.username)}'}

    scout, package = authored_package('prepared-lowest-slot' if mode == 'both' else 'exhausted')
    sentry = {**scout, 'id': SENTRY, 'name': 'Archive sentry',
              'spell_slots': {'1st': int(mode != 'exhausted'), '3rd': int(mode != 'exhausted')}}
    package['content']['monsters'].append(sentry)
    start = package['content']['scenes'][0]['combat_start']
    start['party'] = [{'x': 5, 'y': 5, 'z': 0}, {'x': 18, 'y': 5, 'z': 0}]
    start['enemies'] = {MONSTER_ID: [{'x': 8, 'y': 5, 'z': 0}], SENTRY: [{'x': 11, 'y': 5, 'z': 0}]}
    imported = await upload(client, sample_user, json.dumps(package).encode())
    assert imported.status_code == 200 and imported.json()['status'] == 'done', imported.text
    upload_env[1].assert_not_called()
    module = await db_session.get(Module, imported.json()['id'])
    authored = module.parsed_content['monsters']
    assert [entry['id'] for entry in authored] == [MONSTER_ID, SENTRY]
    assert [entry['spell_slots'] for entry in authored] == [scout['spell_slots'], sentry['spell_slots']]
    capture(f'{mode}-module-upload', authored, status=200, request=package)
    headers = auth(sample_user)
    created = await request(client, f'{mode}-created', '/game/sessions', headers,
        {'module_id': module.id, 'player_character_id': caster.id, 'companion_ids': [observer.id]})
    session = await db_session.get(Session, created['session_id'])
    controlled = await request(client, f'{mode}-observer-controller',
        f'/game/sessions/{session.id}/characters/{observer.id}/controller', headers, {'kind': 'human'})
    assert controlled['controller']['kind'] == 'human'
    dm = AsyncMock(return_value={'success': True, 'result': json.dumps({
        'action_type': 'exploration', 'narrative': 'The archive wardens block the approach.',
        'needs_check': {'required': False}, 'player_choices': [], 'state_delta': {
            'combat_trigger': True, 'initial_enemies': [{'monster_id': MONSTER_ID}, {'monster_id': SENTRY}],
            'time_cost_minutes': 0,
        },
    })})
    monkeypatch.setattr(langgraph_client, 'call_dm_agent', dm)
    planner = AsyncMock(return_value={'action_type': 'dash', 'target_id': caster.id,
        'reason': 'Follow the archive aisle.', '_planned': True, '_destination': {'x': 6, 'y': 5}})
    monkeypatch.setattr(ai_combat_agent, 'get_ai_decision', planner)
    monkeypatch.setattr(ai_combat_agent, 'calc_difficulty', lambda _: 'normal')
    monkeypatch.setattr('api.combat.ai_turn_attack.narrate_batch', AsyncMock(return_value=['']))
    rng, rolls = recorded_dice
    rng(d20=[19, 14, 9, 3, 4, 17], damage=POOL)
    entered = await request(client, f'{mode}-combat-entry', '/game/action', headers,
        {'session_id': session.id, 'character_id': caster.id, 'action_text': 'Enter the archive.',
         'idempotency_key': str(uuid4())})
    assert entered['combat_triggered']
    await db_session.refresh(session)
    combat = await db_session.scalar(select(CombatState).where(CombatState.session_id == session.id))
    initial = {enemy['source_monster_id']: enemy for enemy in session.game_state['enemies']}
    mover, other = (initial[identity]['id'] for identity in (MONSTER_ID, SENTRY))
    targets = [mover, other]
    originals = [scout['spell_slots'], sentry['spell_slots']]
    assert all(initial[key]['prepared_spells'] == [ABSORB_ELEMENTS] for key in (MONSTER_ID, SENTRY))
    assert [initial[key]['spell_slots'] for key in (MONSTER_ID, SENTRY)] == originals
    assert [combat.entity_positions[key] for key in targets] == [
        {'x': 8, 'y': 5, 'z': 0.0}, {'x': 11, 'y': 5, 'z': 0.0}]
    assert [row['character_id'] for row in combat.turn_order] == [caster.id, observer.id, mover, other]
    assert rolls == INITIATIVE
    url = f'/game/combat/{session.id}'

    async def native(label, route='', body=None, *, identity=headers, status=200):
        response = await request(client, f'{mode}-{label}', url + route, identity, body, status=status)
        if status == 200:
            assert_public(response)
            private = {'movement_receipts', 'enemy_ready_area_absorb', 'area_absorb_origins',
                       'area_absorb_roll_origin', 'enemy_absorb_target_absent'}
            for row in dictionaries(response):
                assert not private.intersection(row), private.intersection(row)
        return response

    declaration = await combat_turn_intent(session.id, {'entity_id': caster.id, 'action_type': 'spell',
        'target_id': mover, 'trigger': 'target_moves', 'spell_name': 'Fireball', 'spell_level': 3,
        'aoe_center': '10_5'})
    held = await native('original-ready', '/ready-action', declaration)
    assert held['turn_state']['action_used'] and not held['turn_state']['reaction_used']
    declaration_key = f"ready:{declaration['request_id']}"
    declaration_payload = ReadyActionRequest(**declaration).model_dump(exclude_none=True)
    await db_session.refresh(session)
    declaration_fingerprint = origin(session, combat, declaration_key, caster.id, declaration_payload)
    await db_session.refresh(caster)
    assert caster.spell_slots == {'3rd': 0} and rolls == INITIATIVE
    for index in (1, 2):
        passed = await native(f'advance-to-{index}', '/end-turn', await combat_turn_intent(session.id))
        assert passed['next_turn_index'] == index
    await db_session.refresh(combat)
    ai = {'combat_id': combat.id, 'expected_turn_token': turn_token(combat)}
    moving = await native('original-npc-dash', '/ai-turn', ai)
    assert moving['pending_movement'] and moving['reaction_prompt']['trigger'] == 'readied_spell'
    assert moving['reaction_prompt']['reactor_character_id'] == caster.id
    assert moving['entity_positions'][mover]['x'] == 7 and rolls == INITIATIVE
    assert planner.await_count == 1
    await db_session.refresh(combat)
    move = MoveRequest(**movement_frame(combat, mover, 0)['request'])
    assert move.entity_id == mover and move.expected_turn_token == ai['expected_turn_token']
    assert (move.to_x, move.to_y) == (6, 5)
    release = ready_choice(caster, combat, moving['reaction_prompt'], 'ready_spell')
    result = await native('original-ready-release', '/reaction', release)
    opening = await saved(db_session, session, combat, caster, observer)
    release_key = f"reaction:{release['pending_reaction_id']}"
    release_payload = reaction_command_payload(ReactionRequest(**release))
    release_fingerprint = origin(session, combat, release_key, caster.id, release_payload)
    move_key = f"move:{move.request_id}"
    ai_key = f"ai-enemy-ready-spell-origin:{combat.id}:{ai['expected_turn_token']}"

    def hp(snapshot):
        return [snapshot['enemies'][identity]['hp_current'] for identity in targets]

    def slots(snapshot):
        return [snapshot['enemies'][identity]['spell_slots'] for identity in targets]

    assert caster.concentration is None and opening['turn_states'][caster.id]['reaction_used']
    assert rolls == AREA_DICE and opening['caster_slots'] == {'3rd': 0}
    capture(f'{mode}-observed-release', {
        'targets': targets,
        'positions': {key: combat.entity_positions[key] for key in targets},
        'hp': hp(opening),
        'slots': slots(opening),
        'dice': list(rolls),
        'original_declaration_fingerprint': declaration_fingerprint,
        'original_release_fingerprint': release_fingerprint,
        'original_move_request': move.model_dump(),
        'pending_counterspell': bool(result.get('pending_counterspell')),
        'ready_rows': result['movement_result']['ready_action_results'],
    })
    assert await native('exact-original-release-replay', '/reaction', release) == result
    assert await saved(db_session, session, combat, caster, observer) == opening and rolls == AREA_DICE

    eligible = [] if mode == 'exhausted' else targets if mode == 'both' else [other]
    accepted, chosen_saves = [], None
    stage = result
    paying = False
    for defender in eligible:
        assert stage.get('pending_counterspell') and stage['pending_movement'] and stage['pending_defense'], stage
        paused = await saved(db_session, session, combat, caster, observer)
        assert hp(paused) == [100, 100]
        assert combat.entity_positions[mover] == {'x': 7, 'y': 5}
        assert combat.entity_positions[other] == {'x': 11, 'y': 5, 'z': 0.0}
        assert paused['turn_states'][mover]['movement_used'] == 1
        assert paused['turn_states'][mover]['action_used']
        assert paused['turn_states'][defender]['reaction_used']
        assert not paused['turn_states'][observer.id]['reaction_used']
        assert paused['operator_slots'] == {'3rd': 1}
        assert paused['enemies'][defender]['spell_slots'] == {'1st': 0, '3rd': 1}
        assert 'fire_resistance' not in paused['enemies'][defender]['conditions']

        (window,) = read_gameplay_state(session).adjudication.instant_counter_windows.values()
        assert window.caster_id == defender and window.cast_state['movement_owner_id'] == mover
        assert window.cast_state['damage_key'] == 'area_damage'
        (paid,) = window.stack
        assert (paid.caster_id, paid.side, paid.spell_level) == (defender, 'enemy', 1)
        pending = window.cast_state['parent_frame']['context']['pending']
        sequence = pending['area_sequence']
        assert sequence['phase'] == 'defenses' and sequence['index'] == targets.index(defender)
        assert sequence['targets'] == targets and sequence['results'] == []
        assert sequence['shared_damage']['raw'] == sum(POOL)
        assert sequence['shared_damage']['dice']['base_roll']['rolls'] == POOL
        saves = pending['save_resolution']['phase']['results']
        assert [(saves[key]['d20'], saves[key]['success']) for key in targets] == [(4, False), (17, True)]
        if chosen_saves is not None:
            assert saves == chosen_saves
        chosen_saves = saves
        assert pending['area_damage']['save_result'] == saves[defender]
        assert not pending['area_damage'].get('application')
        assert rolls == AREA_DICE

        movement_origins = {
            declaration_key: declaration_fingerprint,
            release_key: release_fingerprint,
            move_key: origin(session, combat, move_key, mover, move_command_payload(move)),
            ai_key: origin(session, combat, ai_key, mover, ai),
        }
        stored_origins = {row['key']: combat_command_fingerprint(row['payload'])
                          for row in window.cast_state['movement_receipts']}
        assert all(stored_origins.get(key) == value for key, value in movement_origins.items())
        waiting = await native(f'same-ai-waiting-{defender}', '/ai-turn', ai)
        assert waiting['pending_counterspell'] and waiting['pending_movement'] and waiting['next_turn_index'] == 2
        assert await native(f'same-ai-waiting-repeat-{defender}', '/ai-turn', ai) == waiting
        board = await native(f'board-with-paid-defense-{defender}')
        prompt = board['turn_states'][observer.id]['pending_spell_reaction']
        assert prompt['caster_id'] == defender and prompt['reactor_character_id'] == observer.id
        assert prompt['trigger'] == 'spell_cast' and prompt['spell_name'] in {ABSORB_ELEMENTS, '吸收元素'}
        assert prompt['spell_level'] == 1 and [row['spell_slot_level'] for row in prompt['options']] == [3]
        assert waiting['reaction_prompt'] == prompt
        waiting_release = await native(f'same-release-waiting-{defender}', '/reaction', release)
        assert waiting_release['pending_counterspell'] and waiting_release['pending_movement']
        assert waiting_release['reaction_prompt'] == prompt
        if accepted:
            before_child = await native('earlier-choice-replay-at-second', '/reaction', accepted[0])
            assert before_child['pending_counterspell'] and before_child['reaction_prompt'] == prompt

        paying = mode == 'counterspell'
        command = counter_choice(observer, combat, prompt, 'counterspell' if paying else 'decline',
                                 **({'spell_slot_level': 3} if paying else {}))
        wrong = mover if defender != mover else other
        await native(f'wrong-defender-{defender}', '/reaction', {**command, 'target_id': wrong}, status=409)
        if paying:
            await native('outside-session', '/reaction', command, identity=outsider_headers, status=403)
            for label, key in [('release', release_key), ('move', move_key)]:
                stored = read_gameplay_state(session)
                stored.adjudication.combat_commands[key].fingerprint = '0' * 64
                write_gameplay_state(session, stored)
                await db_session.commit()
                altered = await saved(db_session, session, combat, caster, observer)
                await native(f'incorrect-{label}-fingerprint', '/reaction', command, status=409)
                assert await saved(db_session, session, combat, caster, observer) == altered and rolls == AREA_DICE
                stored = read_gameplay_state(session)
                stored.adjudication.combat_commands[key].fingerprint = movement_origins[key]
                write_gameplay_state(session, stored)
                await db_session.commit()
        assert await saved(db_session, session, combat, caster, observer) == paused and rolls == AREA_DICE
        capture(f'{mode}-observed-window-{defender}', {
            'physical_mover': mover, 'current_defender': defender, 'target_index': sequence['index'],
            'positions': {key: combat.entity_positions[key] for key in targets}, 'hp': hp(paused),
            'slots': slots(paused), 'dice': list(rolls), 'movement_fingerprints': movement_origins,
        })
        stage = await native(f'original-observer-choice-{defender}', '/reaction', command)
        accepted.append(command)

    assert not stage.get('pending_counterspell') and not stage.get('pending_movement')
    before_advance = await saved(db_session, session, combat, caster, observer)
    assert combat.current_turn_index == 2
    assert [bool(before_advance['turn_states'].get(key, {}).get('reaction_used')) for key in targets] == [
        key in eligible for key in targets]
    final = await native('finish-original-ai', '/ai-turn', ai)
    assert final['next_turn_index'] == 3 and not final.get('pending_movement')
    resolved, = final['ready_action_results']
    assert resolved['actor_id'] == caster.id and resolved['target_id'] == mover
    assert resolved['turn_state']['reaction_used'] and resolved['actor_state']['concentration'] is None
    assert resolved['dice_detail']['base_roll']['rolls'] == POOL
    assert resolved['dice_detail']['base_roll']['total'] == sum(POOL)
    by_target = {target['target_id']: target for target in resolved['target_results']}
    assert list(by_target) == targets
    actual_saves = [by_target[key]['save'] for key in targets]
    assert [(save['ability'], save['d20'], save['success']) for save in actual_saves] == [
        ('dex', 4, False), ('dex', 17, True)]
    if chosen_saves:
        assert actual_saves == [chosen_saves[key] for key in targets]
    damages = {'decline': [24, 6], 'counterspell': [24, 12], 'both': [12, 6], 'exhausted': [24, 12]}[mode]
    assert [by_target[key]['damage'] for key in targets] == damages
    assert resolved['damage'] == sum(damages)
    assert [by_target[key]['resistance_applied'] for key in targets] == [key in eligible and not paying for key in targets]
    if eligible:
        effect = resolved['reaction_effect']
        assert stage['reaction_effect'] == effect
        assert (effect['type'], effect['source'], effect['reactor_id'], effect['slot_used']) == (
            'absorb_elements', 'enemy_ready_spell', eligible[-1], '1st')
        expected = damages[targets.index(eligible[-1])]
        assert effect['counterspelled'] is paying and not effect['cancelled']
        assert (effect['original_damage'], effect['reduced_damage'], effect['damage_prevented']) == (
            12, expected, 12 - expected)
        if len(eligible) > 1:
            effects = resolved['dice_detail']['enemy_absorptions']
            assert [item['reactor_id'] for item in effects] == eligible
            assert [(item['original_damage'], item['reduced_damage']) for item in effects] == [(24, 12), (12, 6)]
    else:
        assert not resolved.get('reaction_effect')

    settled = await saved(db_session, session, combat, caster, observer)
    assert hp(settled) == [100 - damage for damage in damages]
    expected_slots = [{**originals[index], **({'1st': 0} if key in eligible else {})}
                      for index, key in enumerate(targets)]
    assert slots(settled) == expected_slots
    assert settled['caster_slots'] == {'3rd': 0} and settled['operator_slots'] == {'3rd': int(not paying)}
    assert settled['turn_states'][observer.id]['reaction_used'] is paying
    assert [bool(settled['turn_states'].get(key, {}).get('reaction_used')) for key in targets] == [
        mover in eligible, False]
    assert combat.entity_positions[mover] == {'x': 6, 'y': 5}
    assert combat.entity_positions[other] == {'x': 11, 'y': 5, 'z': 0.0}
    assert settled['turn_states'][mover]['movement_used'] == 2
    assert not read_gameplay_state(session).adjudication.instant_counter_windows
    assert caster.concentration is None and caster.hp_current == observer.hp_current == 30
    assert not settled['turn_states'][caster.id].get('ready_action')
    release_terminal = await native('same-release-terminal', '/reaction', release)
    assert not release_terminal.get('pending_counterspell') and not release_terminal.get('pending_movement')
    assert release_terminal['movement_result']['ready_action_results'][0]['target_results'] == resolved['target_results']
    for index in (1, 2):
        if eligible:
            assert await native(f'same-ai-terminal-{index}', '/ai-turn', ai) == final
        else:
            await native(f'same-ai-terminal-{index}', '/ai-turn', ai, status=409)
        assert await native(f'same-release-terminal-{index}', '/reaction', release) == release_terminal
        assert await native(f'same-declaration-{index}', '/ready-action', declaration) == held
    for number, command in enumerate(accepted):
        key = f"reaction:{command['pending_reaction_id']}"
        origin(session, combat, key, observer.id, reaction_command_payload(ReactionRequest(**command)))
        terminal = await native(f'same-counter-choice-terminal-{number}', '/reaction', command)
        assert not terminal.get('pending_counterspell') and not terminal.get('pending_movement')
        assert terminal['movement_result']['ready_action_results'][0]['target_results'] == resolved['target_results']
        assert await native(f'same-counter-choice-terminal-{number}-exact', '/reaction', command) == terminal
    assert await saved(db_session, session, combat, caster, observer) == settled
    assert rolls == AREA_DICE and planner.await_count == 1
    capture(f'{mode}-observed-terminal', {
        'physical_mover': mover, 'defenders': eligible,
        'positions': {key: combat.entity_positions[key] for key in targets},
        'hp': hp(settled), 'damage': damages, 'slots': slots(settled),
        'd20': [save['d20'] for save in actual_saves], 'dice': list(rolls), 'move_used': 2,
    })
