"""A held Acid Splash uses its chosen creatures and one shared roll on the original NPC move."""
from copy import deepcopy
from unittest.mock import AsyncMock

import pytest

from api.combat.schemas import MoveRequest, ReadyActionRequest
from services import ai_combat_agent
from services.combat_command_service import combat_command_fingerprint
from services.combat_death_save_service import turn_token
from services.combat_evasive_service import move_command_payload
from services.combat_movement_frame_service import movement_frame
from services.gameplay_domain import read_gameplay_state
from tests.integration.test_authored_module_import import upload_env  # noqa: F401
from tests.integration.test_enemy_absorb_direct_or_ray_218 import authentic_absorber  # noqa: F401
from tests.integration.test_long_casting_counterspell import choice as counter_choice
from tests.integration.test_ready_enemy_weapon_shield_counters_189 import capture, request
from tests.integration.test_ready_trigger_choice import choice as ready_choice
from tests.integration.test_thunderwave_ready_scorching_ray_shield_receipts_204 import receipt_for, reaction_origin
from tests.integration.test_weapon_shield_counterspell_186 import recorded_dice  # noqa: F401


OTHER = 'stationary-acid-defender'
POOL = [2, 3]
START = {'x': 7, 'y': 5}
STATIONARY = {'x': 7, 'y': 6}


@pytest.mark.integration
@pytest.mark.parametrize('mode', ['single', 'split', 'dual', 'successful'])
async def test_ready_acid_splash_keeps_original_enemy_movement_and_explicit_chosen_defenses(
        client, db_session, authentic_absorber, combat_turn_intent, monkeypatch, mode):
    session, combat, holder, observer, mover, host, guest, set_dice, draws = authentic_absorber
    holder.cantrips = ['Acid Splash']
    holder.known_spells = holder.prepared_spells = []
    holder.spell_slots = {'1st': 2}
    enemies = deepcopy(session.game_state['enemies'])
    enemies[0]['spell_slots'] = {'1st': int(mode in {'single', 'dual', 'successful'})}
    stationary = {**deepcopy(enemies[0]), 'id': OTHER, 'name': 'Stationary ward',
        'spell_slots': {'1st': int(mode in {'split', 'dual'})}}
    session.game_state = {**session.game_state, 'enemies': [*enemies, stationary]}
    combat.entity_positions = {**combat.entity_positions, holder.id: {'x': 5, 'y': 5},
        observer.id: {'x': 18, 'y': 5}, OTHER: STATIONARY}
    combat.turn_order = [*combat.turn_order, {'character_id': OTHER, 'name': stationary['name'], 'is_enemy': True}]
    await db_session.commit()

    planner = AsyncMock(return_value={'action_type': 'dash', 'target_id': holder.id, '_planned': True,
                                     '_destination': {'x': 6, 'y': 5}, 'reason': 'Follow the aisle.'})
    monkeypatch.setattr(ai_combat_agent, 'get_ai_decision', planner)
    monkeypatch.setattr(ai_combat_agent, 'calc_difficulty', lambda _: 'normal')
    monkeypatch.setattr('api.combat.ai_turn_attack.narrate_batch', AsyncMock(return_value=['']))
    selected = [mover] if mode == 'single' else [mover, OTHER]
    saves = [4] if mode == 'single' else [20 if mode == 'successful' else 4, 5]
    rolls = [*((20, d20) for d20 in saves), *((6, value) for value in POOL)]
    set_dice(d20=saves, damage=POOL)
    draws.clear()
    url = f'/game/combat/{session.id}'

    async def native(label, route='', body=None, *, auth=host, status=200):
        return await request(client, f'{mode}-{label}', url + route, auth, body, status=status)

    declaration = await combat_turn_intent(session.id, {'entity_id': holder.id, 'action_type': 'spell',
        'target_id': mover, 'trigger': 'target_moves', 'spell_name': 'Acid Splash', 'spell_level': 0})
    armed = await native('original-ready', '/ready-action', declaration)
    assert armed['turn_state']['action_used'] and not armed['turn_state']['reaction_used'] and not draws
    ended = await native('end-ready-turn', '/end-turn', await combat_turn_intent(session.id))
    assert ended['next_turn_index'] == 1
    await db_session.refresh(combat)
    ai = {'combat_id': combat.id, 'expected_turn_token': turn_token(combat)}
    paused = await native('original-enemy-dash', '/ai-turn', ai)
    prompt = paused['reaction_prompt']
    assert paused['pending_movement'] and prompt['trigger'] == 'readied_spell' and prompt['target_id'] == mover
    assert prompt['reactor_character_id'] == holder.id and paused['entity_positions'][mover] == START
    assert prompt['release_targets']['max_targets'] == 2 and OTHER in {
        candidate['id'] for candidate in prompt['release_targets']['candidates']}
    assert not draws and planner.await_count == 1
    await db_session.refresh(combat)
    frame = movement_frame(combat, mover, 0)
    actual_move = MoveRequest(**frame['request'])
    assert actual_move.entity_id == mover and actual_move.expected_turn_token == ai['expected_turn_token']

    release = ready_choice(holder, combat, prompt, 'ready_spell')
    await native('cannot-replace-original-target', '/reaction',
                 {**release, 'ready_spell_target_ids': [OTHER, mover]}, status=409)
    assert not draws
    if mode != 'single':
        release['ready_spell_target_ids'] = selected
    stage = await native('original-acid-release', '/reaction', release)
    await db_session.refresh(session)
    await db_session.refresh(combat)
    await db_session.refresh(holder)
    original_receipts = [
        (f"ready:{declaration['request_id']}", holder.id, ReadyActionRequest(**declaration).model_dump(exclude_none=True)),
        reaction_origin(release, holder.id),
    ]
    fingerprints = {key: receipt_for(session, combat, key, actor, payload) for key, actor, payload in original_receipts}
    capture(f'{mode}-ready-acid-observed', {
        'targets': selected, 'rolls': draws, 'hp': [row['hp_current'] for row in session.game_state['enemies']],
        'enemy_slots': [row['spell_slots'] for row in session.game_state['enemies']],
        'positions': combat.entity_positions, 'original_move_request': actual_move.model_dump(),
        'original_fingerprints': fingerprints, 'pending_counterspell': bool(stage.get('pending_counterspell')),
    })
    assert draws == rolls and holder.spell_slots == {'1st': 2} and holder.concentration is None
    defending = [mover] if mode == 'single' else [OTHER] if mode == 'split' else selected if mode == 'dual' else []
    choices = []
    for defender in defending:
        assert stage.get('pending_counterspell') and stage.get('pending_movement') and stage.get('pending_defense'), stage
        if not choices:
            assert stage.get('reaction_prompt') is None
        await db_session.refresh(session)
        await db_session.refresh(combat)
        assert combat.entity_positions[mover] == START and combat.entity_positions[OTHER] == STATIONARY
        assert [row['hp_current'] for row in session.game_state['enemies']] == [100, 100]
        enemy = next(row for row in session.game_state['enemies'] if row['id'] == defender)
        assert enemy['spell_slots'] == {'1st': 0} and 'acid_resistance' not in enemy['conditions']
        window, = read_gameplay_state(session).adjudication.instant_counter_windows.values()
        context = window.cast_state
        assert window.caster_id == defender and context['movement_owner_id'] == mover
        assert context['damage_key'] == 'acid_damage'
        original = context['parent_frame']['context']['pending']
        sequence = original['acid_sequence']
        assert sequence['phase'] == 'defenses' and sequence['targets'] == selected
        assert sequence['targets'][sequence['index']] == defender
        assert sequence['shared_damage']['dice']['base_roll']['rolls'] == POOL and not sequence['results']
        assert original['acid_damage']['save_result']['d20'] == saves[selected.index(defender)]
        assert not original.get('attack_roll') and not original['acid_damage'].get('application')
        move_key = f'move:{actual_move.request_id}'
        ai_key = f"ai-enemy-ready-spell-origin:{combat.id}:{ai['expected_turn_token']}"
        expected = {**fingerprints,
            move_key: receipt_for(session, combat, move_key, mover, move_command_payload(actual_move)),
            ai_key: receipt_for(session, combat, ai_key, mover, ai)}
        for earlier in choices:
            key, actor, payload = reaction_origin(earlier, observer.id)
            expected[key] = receipt_for(session, combat, key, actor, payload)
        bound = {row['key']: combat_command_fingerprint(row['payload']) for row in context['movement_receipts']}
        assert all(bound.get(key) == fingerprint for key, fingerprint in expected.items())
        still_waiting = await native('exact-original-ai-while-waiting', '/ai-turn', ai)
        assert still_waiting['pending_counterspell'] and still_waiting['pending_movement']
        assert draws == rolls and planner.await_count == 1
        board = await native(f'{defender}-guest-board', auth=guest)
        counter_prompt = board['turn_states'][observer.id]['pending_spell_reaction']
        assert counter_prompt['caster_id'] == defender and counter_prompt['reactor_character_id'] == observer.id
        command = 'counterspell' if mode == 'split' else 'decline'
        answer = counter_choice(observer, combat, counter_prompt, command,
            **({'spell_slot_level': 3} if command == 'counterspell' else {}))
        await native(f'{defender}-host-forbidden', '/reaction', answer, status=403)
        stage = await native(f'{defender}-guest-choice', '/reaction', answer, auth=guest)
        choices.append(answer)

    final = await native('terminal-original-ai', '/ai-turn', ai)
    assert not final.get('pending_movement') and not final.get('pending_counterspell')
    resolved, = final['ready_action_results']
    expected_damage = [0 if d20 == 20 else 2 if target in defending and mode != 'split' else 5
                       for target, d20 in zip(selected, saves)]
    assert [(row['target_id'], row['save']['d20'], row['damage']) for row in resolved['target_results']] == list(
        zip(selected, saves, expected_damage))
    assert resolved['dice_detail']['base_roll']['rolls'] == POOL
    effects = resolved['dice_detail'].get('enemy_absorptions', [])
    assert [(row['reactor_id'], row['original_damage'], row['reduced_damage'], row['counterspelled']) for row in effects] == [
        (defender, 5, 5 if mode == 'split' else 2, mode == 'split') for defender in defending]
    for defender, answer in zip(defending, choices):
        replay = await native(f'{defender}-exact-terminal-choice', '/reaction', answer, auth=guest)
        assert not replay.get('pending_movement') and replay['reaction_effect']['reactor_id'] == defender
    if defending:
        assert await native('exact-terminal-original-ai', '/ai-turn', ai) == final
    release_replay = await native('exact-terminal-release', '/reaction', release)
    assert not release_replay.get('pending_movement') and not release_replay.get('pending_counterspell')
    await db_session.refresh(session)
    await db_session.refresh(combat)
    await db_session.refresh(observer)
    assert observer.spell_slots == {'3rd': int(mode != 'split')}
    total_by_target = dict(zip(selected, expected_damage))
    assert [row['hp_current'] for row in session.game_state['enemies']] == [
        100 - total_by_target.get(mover, 0), 100 - total_by_target.get(OTHER, 0)]
    assert combat.entity_positions[mover]['x'] == actual_move.to_x and combat.entity_positions[OTHER] == STATIONARY
    assert not read_gameplay_state(session).adjudication.instant_counter_windows
    assert draws == rolls and planner.await_count == 1
