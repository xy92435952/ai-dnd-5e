"""An authored NPC on its ordinary AI move may absorb a held Fire Bolt."""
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
from services.combat_command_service import combat_command_fingerprint, combat_receipt
from services.combat_death_save_service import turn_token
from services.combat_evasive_service import move_command_payload
from services.combat_movement_frame_service import movement_frame
from services.combat_reaction_command_service import reaction_command_payload
from services.combat_ready_spell_concentration_service import ready_spell_concentration_matches
from services.dnd_rules import calc_derived
from services.gameplay_domain import read_gameplay_state, write_gameplay_state
from services.langgraph_client import langgraph_client
from tests.integration.test_authored_module_import import auth, upload, upload_env  # noqa: F401
from tests.integration.test_counterspell_check_210 import origin
from tests.integration.test_enemy_absorb_native_218 import ABSORB_ELEMENTS, MONSTER_ID, authored_package
from tests.integration.test_long_casting_counterspell import choice as counter_choice
from tests.integration.test_ready_enemy_weapon_shield_counters_189 import capture, request, saved
from tests.integration.test_ready_trigger_choice import choice as ready_choice
from tests.integration.test_weapon_shield_counterspell_186 import recorded_dice  # noqa: F401


pytestmark = pytest.mark.integration
INITIATIVE = [(20, 18), (20, 14), (20, 9)]
ORIGINAL_DICE = [*INITIATIVE, (20, 10), (10, 3), (10, 4)]


def facts(state, enemy, holder, observer):
    npc = state['turns'][enemy]
    return {
        'hp': state['enemy']['hp_current'],
        'enemy_slots': state['enemy']['spell_slots'],
        'enemy_reaction_used': npc['reaction_used'],
        'enemy_action_used': npc['action_used'],
        'fire_resistance': 'fire_resistance' in state['enemy']['conditions'],
        'position': state['positions'][enemy],
        'movement_used': npc['movement_used'],
        'movement_max': npc['movement_max'],
        'holder_slots': state['attacker_slots'],
        'holder_reaction_used': state['turns'][holder.id]['reaction_used'],
        'observer_slots': state['ally_slots'],
        'observer_reaction_used': state['turns'][observer.id]['reaction_used'],
    }


@pytest.mark.parametrize('mode', ['decline', 'counterspell', 'exhausted'])
async def test_ready_fire_bolt_enemy_absorption_pauses_the_original_dash(
        client, db_session, sample_user, sample_character, upload_env, combat_turn_intent,
        recorded_dice, monkeypatch, mode):
    if directory := os.environ.get('C220_EVIDENCE_DIR'):
        monkeypatch.setenv('C189_EVIDENCE_DIR', directory)
    holder = sample_character
    scores = dict(str=10, dex=10, con=14, int=16, wis=10, cha=10)
    holder.char_class, holder.subclass, holder.level = 'Wizard', None, 5
    holder.ability_scores, holder.derived = scores, calc_derived('Wizard', 5, scores)
    holder.hp_current = 30
    holder.cantrips = ['Fire Bolt']
    holder.known_spells, holder.prepared_spells, holder.spell_slots = [], [], {'1st': 2}
    holder.equipment, holder.class_resources, holder.conditions = {}, {}, []
    observer = Character(id=str(uuid4()), user_id=sample_user.id, name='Archive observer', race='Human',
        char_class='Wizard', level=5, is_player=False, hp_current=30,
        ability_scores=dict(scores), derived=calc_derived('Wizard', 5, scores),
        known_spells=['Counterspell'], prepared_spells=['Counterspell'], spell_slots={'3rd': 1},
        class_resources={}, conditions=[], condition_durations={}, equipment={})
    outsider = User(id=str(uuid4()), username=f'c220-{uuid4().hex[:10]}', password_hash='unused')
    db_session.add_all([observer, outsider])
    await db_session.commit()
    outsider_headers = {'Authorization': f'Bearer {create_token(outsider.id, outsider.username)}'}

    monster, package = authored_package('exhausted' if mode == 'exhausted' else 'prepared-lowest-slot')
    monster['ac'] = 15
    start = package['content']['scenes'][0]['combat_start']
    start['party'] = [{'x': 5, 'y': 5}, {'x': 18, 'y': 5}]
    start['enemies'][MONSTER_ID] = [{'x': 8, 'y': 5}]
    imported = await upload(client, sample_user, json.dumps(package).encode())
    assert imported.status_code == 200 and imported.json()['status'] == 'done', imported.text
    upload_env[1].assert_not_called()
    module = await db_session.get(Module, imported.json()['id'])
    (authored,) = module.parsed_content['monsters']
    assert authored['char_class'] == 'Wizard' and authored['prepared_spells'] == [ABSORB_ELEMENTS]
    assert authored['spell_slots'] == monster['spell_slots'] and authored['ac'] == 15
    capture(f'{mode}-authored-upload', authored, status=200, request=package)
    headers = auth(sample_user)
    created = await request(client, f'{mode}-session', '/game/sessions', headers,
                            {'module_id': module.id, 'player_character_id': holder.id,
                             'companion_ids': [observer.id]})
    session = await db_session.get(Session, created['session_id'])
    controlled = await request(client, f'{mode}-actual-controller',
        f'/game/sessions/{session.id}/characters/{observer.id}/controller', headers, {'kind': 'human'})
    assert controlled['controller']['kind'] == 'human'

    dm = AsyncMock(return_value={'success': True, 'result': json.dumps({
        'action_type': 'exploration',
        'narrative': 'The archive warden blocks the approach.',
        'needs_check': {'required': False},
        'player_choices': [],
        'state_delta': {
            'combat_trigger': True, 'initial_enemies': [{'monster_id': MONSTER_ID}], 'time_cost_minutes': 0,
        },
    })})
    monkeypatch.setattr(langgraph_client, 'call_dm_agent', dm)
    planner = AsyncMock(return_value={'action_type': 'dash', 'target_id': holder.id, 'reason': 'fixed',
                                      '_planned': True, '_destination': {'x': 6, 'y': 5}})
    monkeypatch.setattr(ai_combat_agent, 'get_ai_decision', planner)
    monkeypatch.setattr(ai_combat_agent, 'calc_difficulty', lambda _: 'normal')
    monkeypatch.setattr('api.combat.ai_turn_attack.narrate_batch', AsyncMock(return_value=['']))
    rng, rolls = recorded_dice
    rng(d20=[18, 14, 9, 10], damage=[3, 4])
    entered = await request(client, f'{mode}-actual-entry', '/game/action', headers,
        {'session_id': session.id, 'character_id': holder.id, 'action_text': 'Enter the archive.',
         'idempotency_key': str(uuid4())})
    assert entered['combat_triggered']
    await db_session.refresh(session)
    combat = await db_session.scalar(select(CombatState).where(CombatState.session_id == session.id))
    (enemy,) = session.game_state['enemies']
    enemy_id = enemy['id']
    assert enemy['source_monster_id'] == MONSTER_ID and enemy['prepared_spells'] == [ABSORB_ELEMENTS]
    assert enemy['spell_slots'] == monster['spell_slots'] and enemy['hp_current'] == 100
    assert [row['character_id'] for row in combat.turn_order] == [holder.id, observer.id, enemy_id]
    assert [combat.entity_positions[identity]['x'] for identity in (holder.id, observer.id, enemy_id)] == [5, 18, 8]
    assert rolls == INITIATIVE
    url = f'/game/combat/{session.id}'

    async def native(label, route='', body=None, *, identity=headers, status=200):
        return await request(client, f'{mode}-{label}', url + route, identity, body, status=status)

    declaration = await combat_turn_intent(session.id, {'entity_id': holder.id, 'action_type': 'spell',
        'target_id': enemy_id, 'trigger': 'target_moves', 'spell_name': 'Fire Bolt', 'spell_level': 0})
    held = await native('original-ready', '/ready-action', declaration)
    initial = await saved(db_session, session, combat, holder, observer)
    assert held['turn_state']['action_used'] and not held['turn_state']['reaction_used']
    assert ready_spell_concentration_matches(initial['turns'][holder.id]['ready_action'], holder.concentration)
    assert holder.spell_slots == {'1st': 2} and rolls == INITIATIVE
    declaration_key = f"ready:{declaration['request_id']}"
    declaration_payload = ReadyActionRequest(**declaration).model_dump(exclude_none=True)
    declaration_fp = origin(session, combat, declaration_key, holder.id, declaration_payload)

    for index in (1, 2):
        passed = await native(f'end-turn-{index}', '/end-turn', await combat_turn_intent(session.id))
        assert passed['next_turn_index'] == index
    await db_session.refresh(combat)
    ai = {'combat_id': combat.id, 'expected_turn_token': turn_token(combat)}
    started = await native('original-ai-move', '/ai-turn', ai)
    assert started['pending_movement'] and started['reaction_prompt']['trigger'] == 'readied_spell'
    assert started['reaction_prompt']['reactor_character_id'] == holder.id
    assert started['entity_positions'][enemy_id] == {'x': 7, 'y': 5}
    assert rolls == INITIATIVE and planner.await_count == 1
    await db_session.refresh(combat)
    move = MoveRequest(**movement_frame(combat, enemy_id, 0)['request'])
    assert move.entity_id == enemy_id and move.expected_turn_token == ai['expected_turn_token']
    release = ready_choice(holder, combat, started['reaction_prompt'], 'ready_spell')
    stage = await native('original-ready-release', '/reaction', release)
    paused = await saved(db_session, session, combat, holder, observer)
    paused_facts = facts(paused, enemy_id, holder, observer)
    ready_result, = stage['movement_result']['ready_action_results']
    attack = ready_result['attack_result']
    assert (attack['d20'], attack['attack_total'], attack['target_ac'], attack['hit']) == (10, 16, 15, True)
    assert holder.concentration is None and paused['turns'][holder.id]['reaction_used']
    assert rolls == ORIGINAL_DICE
    release_key = f"reaction:{release['pending_reaction_id']}"
    release_payload = reaction_command_payload(ReactionRequest(**release))
    release_fp = origin(session, combat, release_key, holder.id, release_payload)
    capture(f'{mode}-observed-release', {**paused_facts,
        'pending_counterspell': bool(stage.get('pending_counterspell')), 'dice': list(rolls),
        'ready_declaration_fingerprint': declaration_fp, 'ready_release_fingerprint': release_fp,
        'original_movement_id': move.request_id, 'attack': attack, 'damage': ready_result.get('damage', 0),
    })
    assert await native('exact-immediate-release', '/reaction', release) == stage
    assert await saved(db_session, session, combat, holder, observer) == paused and rolls == ORIGINAL_DICE

    use_counterspell = mode == 'counterspell'
    active = mode != 'exhausted'
    counter = None
    if active:
        assert stage.get('pending_counterspell') and stage['pending_movement'] and stage['pending_defense'], stage
        assert paused_facts == {'hp': 100, 'enemy_slots': {'1st': 0, '3rd': 1},
            'enemy_reaction_used': True, 'enemy_action_used': True, 'fire_resistance': False,
            'position': {'x': 7, 'y': 5}, 'movement_used': 1, 'movement_max': 12,
            'holder_slots': {'1st': 2}, 'holder_reaction_used': True,
            'observer_slots': {'3rd': 1}, 'observer_reaction_used': False}
        assert not ready_result.get('damage')
        (window,) = read_gameplay_state(session).adjudication.instant_counter_windows.values()
        assert [(frame.caster_id, frame.side, frame.spell_level) for frame in window.stack] == [(enemy_id, 'enemy', 1)]
        assert window.cast_state['movement_owner_id'] == enemy_id
        anchors = [
            (declaration_key, holder.id, declaration_payload),
            (f"move:{move.request_id}", enemy_id, move_command_payload(move)),
            (f"ai-enemy-ready-spell-origin:{combat.id}:{ai['expected_turn_token']}", enemy_id, ai),
            (release_key, holder.id, release_payload),
        ]
        native_origins = {key: origin(session, combat, key, actor, payload) for key, actor, payload in anchors}
        assert {row['key']: combat_command_fingerprint(row['payload'])
                for row in window.cast_state['movement_receipts']} == native_origins
        board = await native('authorized-counterspell-board')
        prompt = board['turn_states'][observer.id]['pending_spell_reaction']
        assert prompt['caster_id'] == enemy_id and prompt['reactor_character_id'] == observer.id
        assert prompt['trigger'] == 'spell_cast' and prompt['spell_name'] in {'Absorb Elements', '吸收元素'}
        assert prompt['spell_level'] == 1 and [row['spell_slot_level'] for row in prompt['options']] == [3]
        assert 'movement_receipts' not in str(board)
        waiting = await native('same-ai-waiting', '/ai-turn', ai)
        assert waiting['pending_counterspell'] and waiting['pending_movement'] and waiting['next_turn_index'] == 2
        assert await native('same-ai-waiting-replay', '/ai-turn', ai) == waiting
        counter = counter_choice(observer, combat, prompt, mode,
                                 **({'spell_slot_level': 3} if use_counterspell else {}))
        await native('wrong-defender', '/reaction', {**counter, 'target_id': str(uuid4())}, status=409)
        await native('outside-session', '/reaction', counter, identity=outsider_headers, status=403)
        if use_counterspell:
            for key in (release_key, f"move:{move.request_id}"):
                state = read_gameplay_state(session)
                state.adjudication.combat_commands[key].fingerprint = '0' * 64
                write_gameplay_state(session, state)
                await db_session.commit()
                altered = await saved(db_session, session, combat, holder, observer)
                await native(f'wrong-{key.split(":")[0]}-origin', '/reaction', counter, status=409)
                assert await saved(db_session, session, combat, holder, observer) == altered and rolls == ORIGINAL_DICE
                state = read_gameplay_state(session)
                state.adjudication.combat_commands[key].fingerprint = native_origins[key]
                write_gameplay_state(session, state)
                await db_session.commit()
        assert await saved(db_session, session, combat, holder, observer) == paused and rolls == ORIGINAL_DICE
        child = await native('original-counterspell-child', '/reaction', counter)
        assert not child.get('pending_counterspell') and not child.get('pending_movement')
        await db_session.refresh(session)
        origin(session, combat, f"reaction:{counter['pending_reaction_id']}", observer.id,
               reaction_command_payload(ReactionRequest(**counter)))
    else:
        assert not stage.get('pending_counterspell') and not stage.get('pending_movement')

    result = await native('terminal-ai', '/ai-turn', ai)
    assert not result.get('pending_counterspell') and not result.get('pending_movement')
    assert result['next_turn_index'] == 0
    (resolved,) = result['ready_action_results']
    damage = 3 if mode == 'decline' else 7
    assert resolved['attack_result'] == attack and resolved['damage'] == damage
    assert resolved['dice_detail']['base_roll']['rolls'] == [3, 4]
    assert resolved['actor_id'] == holder.id and resolved['target_id'] == enemy_id
    assert resolved['turn_state']['reaction_used'] and resolved['actor_state']['concentration'] is None
    if active:
        effect = resolved['reaction_effect']
        assert (effect['type'], effect['source'], effect['reactor_id'], effect['slot_used']) == (
            'absorb_elements', 'enemy_ready_spell', enemy_id, '1st')
        assert effect['counterspelled'] is use_counterspell and not effect['cancelled']
        assert (effect['original_damage'], effect['reduced_damage'], effect['damage_prevented']) == (
            7, damage, 7 - damage)
        assert child['reaction_effect'] == effect
        assert child['movement_result']['ready_action_results'][0]['attack_result'] == attack
    else:
        assert not resolved.get('reaction_effect')
    final = await saved(db_session, session, combat, holder, observer)
    initial_slots = monster['spell_slots']
    assert facts(final, enemy_id, holder, observer) == {
        'hp': 100 - damage, 'enemy_slots': {**initial_slots, '1st': 0},
        'enemy_reaction_used': active, 'enemy_action_used': True, 'fire_resistance': mode == 'decline',
        'position': {'x': 6, 'y': 5}, 'movement_used': 2, 'movement_max': 12,
        'holder_slots': {'1st': 2}, 'holder_reaction_used': False,
        'observer_slots': {'3rd': int(not use_counterspell)}, 'observer_reaction_used': use_counterspell,
    }
    assert not movement_frame(combat, enemy_id, 0) and not read_gameplay_state(session).adjudication.instant_counter_windows
    assert not final['turns'][holder.id].get('ready_action') and holder.concentration is None
    terminal_release = await native('terminal-ready-release', '/reaction', release)
    assert not terminal_release.get('pending_movement') and not terminal_release.get('pending_counterspell')
    for retry in (1, 2):
        if active:
            assert await native(f'exact-terminal-ai-{retry}', '/ai-turn', ai) == result
            assert await native(f'exact-terminal-counter-{retry}', '/reaction', counter) == child
        else:
            await native(f'exact-terminal-ai-{retry}', '/ai-turn', ai, status=409)
        assert await native(f'exact-terminal-release-{retry}', '/reaction', release) == terminal_release
        assert await native(f'exact-ready-declaration-{retry}', '/ready-action', declaration) == held
    assert await saved(db_session, session, combat, holder, observer) == final
    assert rolls == ORIGINAL_DICE and planner.await_count == 1
    capture(f'{mode}-observed-terminal', {**facts(final, enemy_id, holder, observer),
        'damage': damage, 'dice': list(rolls), 'planner_calls': planner.await_count})
