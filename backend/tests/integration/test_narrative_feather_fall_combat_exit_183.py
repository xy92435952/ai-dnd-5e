"""Verify a trusted DM ending with a world Feather Fall deadline and native receipts."""
from copy import deepcopy
import json
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from sqlalchemy import select

from models import CombatState, GameLog, Module
from schemas.game_responses import PlayerActionResponse
from services.combat_death_save_service import turn_token
from services.feather_fall_motion_service import KEY
from services.game_action_idempotency_service import (
    ACTION_IDEMPOTENCY_STATE_KEY,
    action_payload_fingerprint,
    mark_action_completed,
    persist_pending_record,
)
from services.game_exploration_service import execute_exploration_action
from services.gameplay_domain import read_gameplay_state
from services.graphs.multiplayer_dm_state import MultiplayerDMDecision
from services.langgraph_client import langgraph_client
from services.location_graph_service import build_location_graph_from_module
from services.long_casting_clock_service import world_tick
from tests.integration.test_combat_feather_fall_expiration_181 import (
    carried_fall, check_public, current_turn, request,  # noqa: F401
)
from tests.integration.test_feather_fall_group_166 import authored_group  # noqa: F401
from tests.integration.test_feather_fall_materials import falling  # noqa: F401


pytestmark = pytest.mark.integration
TRUCE_CHOICES = [{'text': 'Inspect the landing', 'kind': 'explore'}]


async def snapshot(db, battle):
    for row in (battle.session, *battle.actors):
        await db.refresh(row)
    session = battle.session
    scene = read_gameplay_state(session).world.physical_scene
    combats = list((await db.scalars(select(CombatState).where(CombatState.session_id == session.id))).all())
    logs = list((await db.scalars(select(GameLog.id).where(GameLog.session_id == session.id))).all())
    return deepcopy({
        'tick': world_tick(session),
        'active': session.combat_active,
        'location': session.game_state['location_graph']['current_location_id'],
        'heights': [scene.positions[actor.id].z for actor in battle.group] if scene else None,
        'hp': [actor.hp_current for actor in battle.group],
        'prone': ['prone' in actor.conditions for actor in battle.group],
        'slots': battle.caster.spell_slots,
        'concentration': battle.first.concentration,
        'indomitable': (battle.first.class_resources or {}).get('indomitable_remaining'),
        'dice': battle.rolls,
        'combats': [(combat.id, combat.entity_positions, combat.turn_order) for combat in combats],
        'logs': sorted(logs),
        'game_state': session.game_state,
    })


def capture_state(battle, label, state):
    battle.capture(label, {key: state[key] for key in (
        'tick', 'active', 'location', 'heights', 'hp', 'prone',
        'slots', 'concentration', 'indomitable', 'dice',
    )})


def dm_reply(narrative, delta, action_type='combat_end', choices=None):
    return {'success': True, 'result': json.dumps({
        'action_type': action_type, 'narrative': narrative, 'state_delta': delta,
        'needs_check': {'required': False}, 'player_choices': choices or [], 'companion_reactions': '',
    })}


async def run_trusted_end(db, battle, module, monkeypatch, delta, scenario):
    actor = battle.second
    # Active player text goes to the combat-intent route. Call the actual DM
    # coordinator at its service boundary and use the game's ordinary action
    # receipt writer so its exact recovery can still exercise the real HTTP API.
    command = {
        'session_id': battle.session.id, 'character_id': actor.id,
        'action_text': 'I accept the guard’s truce.', 'action_source': 'human_input',
        'idempotency_key': str(uuid4()), 'combat_id': battle.combat.id,
        'expected_turn_token': turn_token(battle.combat),
    }
    choices = TRUCE_CHOICES if scenario == 'owned-choice' else None
    dm = AsyncMock(return_value=dm_reply('The guard accepts a truce.', delta, choices=choices))
    monkeypatch.setattr(langgraph_client, 'call_dm_agent', dm)
    fingerprint = action_payload_fingerprint(
        user_id=battle.session.user_id,
        **{key: value for key, value in command.items() if key != 'idempotency_key'},
    )
    origin = {'kind': 'action', 'key': command['idempotency_key'],
        'user_id': battle.session.user_id, 'check_id': None, 'fingerprint': fingerprint}
    await persist_pending_record(db, battle.session, key=origin['key'], fingerprint=fingerprint,
                                 user_id=origin['user_id'])

    async def remember(response):
        mark_action_completed(battle.session, key=origin['key'], fingerprint=fingerprint,
                              response=PlayerActionResponse.model_validate(response).model_dump(mode='json'))

    response = await execute_exploration_action(
        db=db, session=battle.session, module=module, characters=battle.actors,
        actor=actor, actor_user_id=origin['user_id'], action_text=command['action_text'],
        combat_state=battle.combat, before_commit=remember, activity_origin=origin,
    )
    dm.assert_awaited_once()
    response = PlayerActionResponse.model_validate(response).model_dump(mode='json')
    check_public(response)
    battle.capture(f'{scenario}-narrative-coordinator', response, request=command)
    return command, response, dm


def assert_landings(battle, response):
    rows = response['feather_fall_expiration_results']
    assert [row['target_id'] for row in rows] == [actor.id for actor in battle.group]
    assert [row['final_damage'] for row in rows] == [6, 8]
    for original, row in zip(battle.original['targets'], rows, strict=True):
        resolution = original['original_trap_resolution']
        assert row['damage_roll'] == resolution['damage_roll']
        assert (row.get('save') or row.get('saving_throw')) == resolution['save']
        assert 'prone' in row['target_state']['conditions']


@pytest.mark.parametrize(('carried_fall', 'scenario'), [
    ('ai-expiry', 'same-scene'),
    ('human-choice', 'owned-choice'),
    ('safe-landings', 'safe'),
    ('ai-expiry', 'relocation'),
], indirect=['carried_fall'], ids=['same-scene', 'owned-choice', 'safe', 'relocation'])
async def test_narrative_exit_resolves_only_its_saved_fall(client, db_session, carried_fall, scenario, monkeypatch):
    battle = carried_fall
    session_path = f'/game/sessions/{battle.session.id}'
    if scenario == 'owned-choice':
        battle.second.is_player = False
        battle.second.session_id = battle.session.id
        battle.session.game_state = {**battle.session.game_state, 'multiplayer': {
            **(battle.session.game_state.get('multiplayer') or {}),
            'game_started': True, 'current_speaker_user_id': battle.session.user_id,
        }}
        await db_session.commit()
        await request(client, battle, f'{scenario}-initial-room-get', session_path, battle.owner)

    module = await db_session.get(Module, battle.session.module_id)
    if scenario == 'relocation':
        module.file_type = 'json'
        module.parsed_content = {
            **module.parsed_content, 'authored_schema_version': 1, 'ruleset_id': 'dnd5e-2014',
            'plot_summary': 'The guard holds the court and the adjacent gallery.',
            'gameplay_world': {'entities': {'c183-gallery': {
                'id': 'c183-gallery', 'kind': 'location', 'name': 'C183 Gallery',
            }}},
            'scenes': [{
                'id': 'c181-court', 'name': 'C181 Court', 'description': 'Same verified physical scene.',
                'order': 0,
            }, {
                'id': 'c183-gallery', 'name': 'C183 Gallery', 'description': 'Different authored room.',
                'order': 1,
                'physical_space': {'width': 12, 'height': 10, 'plane': 'material', 'party_start': [
                    {'x': 1, 'y': 1, 'z': 0}, {'x': 2, 'y': 1, 'z': 0}, {'x': 3, 'y': 1, 'z': 0},
                ]},
            }],
        }
        battle.session.game_state = {**battle.session.game_state,
            'location_graph': build_location_graph_from_module(module.parsed_content)}
        await db_session.commit()

    for index in range(37):
        endpoint, payload, headers = await current_turn(db_session, battle)
        turn = await request(client, battle, f'{scenario}-turn-{index + 1:02d}', battle.url + endpoint, headers, payload)
        assert not turn.get('reaction_prompt') and not turn.get('combat_over')
    await db_session.refresh(battle.combat)
    assert battle.combat.round_number == 10 and battle.combat.current_turn_index == 1
    initial = await snapshot(db_session, battle)
    assert initial['tick'] == 9 and initial['active']
    assert initial['hp'] == [30, 30] and initial['slots'] == {'1st': 1}
    assert initial['dice'] == battle.original_rolls
    heights_before = [battle.combat.entity_positions[actor.id]['z'] for actor in battle.group]
    assert heights_before == ([0, 60] if scenario == 'safe' else [120, 120])

    delta = {'combat_end': True, 'combat_end_result': 'truce', 'time_cost_minutes': 0}
    if scenario == 'relocation':
        delta.update(scene_advance=True, new_scene_hint='C183 Gallery',
                     scene_vibe={'location_id': 'c183-gallery', 'location': 'C183 Gallery'})
    if scenario == 'owned-choice':
        # Model output cannot open an additional encounter during active combat.
        delta.update(combat_trigger=True, initial_enemies=[{'monster_id': 'c181-guard'}])
    command, response, dm = await run_trusted_end(db_session, battle, module, monkeypatch, delta, scenario)
    key = command['idempotency_key']
    receipt_path = f'{session_path}/action-receipt?key={key}'
    assert response['combat_ended'] and response['combat_end_result'] == 'truce'
    assert not response['combat_triggered'] and not response['exploration_reaction_prompt']
    state = await snapshot(db_session, battle)
    capture_state(battle, f'{scenario}-after-truce', state)
    assert state['tick'] == 10 and not state['active']

    child = None
    if scenario == 'owned-choice':
        assert state['hp'] == [24, 30] and state['heights'] == [0, 60], state['hp']
        assert response['player_choices'] == []
        assert state['prone'] == [True, False] and state['indomitable'] == 1
        assert state['concentration'] == 'Protection from Evil and Good'
        assert state['dice'] == battle.original_rolls + [(20, 1)]
        owner_view = await request(client, battle, 'guest-waiting-get', session_path, battle.owner)
        observer_view = await request(client, battle, 'host-waiting-get', session_path, battle.host)
        prompt = owner_view['game_state']['pending_exploration_reaction']
        assert prompt['type'] == 'indomitable' and prompt['save_kind'] == 'concentration'
        assert prompt['reactor_character_id'] == battle.first.id and prompt['damage_applied'] == 6
        assert prompt['save_result']['ability'] == 'con' and prompt['save_result']['dc'] == 10
        assert prompt['save_result']['success'] is False
        assert not observer_view['game_state'].get('pending_exploration_reaction')
        child_path = session_path + '/exploration-reaction'
        child = {'prompt_id': prompt['id'], 'character_id': battle.first.id, 'reaction_type': 'indomitable'}
        new_encounter = {'session_id': battle.session.id, 'action_text': 'Face the second guard.',
            'idempotency_key': str(uuid4())}
        await request(client, battle, 'new-encounter-blocked-while-landing', '/game/action',
                      battle.host, new_encounter, status=409)
        await request(client, battle, 'wrong-operator', child_path, battle.host, child, status=403)
        await request(client, battle, 'guest-parent-receipt-forbidden', receipt_path, battle.owner, status=403)
        replay = await request(client, battle, 'waiting-parent-replay', '/game/action', battle.host, command)
        assert replay == response
        await request(client, battle, 'mismatched-parent-action', '/game/action', battle.host, {
            **command, 'action_text': 'Change the terms of the truce.',
        }, status=409)
        assert await snapshot(db_session, battle) == state

        original_records = deepcopy(battle.session.game_state[ACTION_IDEMPOTENCY_STATE_KEY])
        for label, fingerprint in (('bad', 'f' * 64), ('missing', None)):
            invalid = deepcopy(original_records)
            if fingerprint is None:
                del invalid[key]['fingerprint']
            else:
                invalid[key]['fingerprint'] = fingerprint
            battle.session.game_state = {**battle.session.game_state, ACTION_IDEMPOTENCY_STATE_KEY: invalid}
            await db_session.commit()
            mismatched = await snapshot(db_session, battle)
            await request(client, battle, f'{label}-parent-fingerprint-child', child_path, battle.owner, child,
                          status=409)
            assert await snapshot(db_session, battle) == mismatched
        battle.session.game_state = {**battle.session.game_state, ACTION_IDEMPOTENCY_STATE_KEY: original_records}
        await db_session.commit()
        assert await snapshot(db_session, battle) == state

        resolved = await request(client, battle, 'original-indomitable', child_path, battle.owner, child)
        assert not resolved['exploration_reaction_prompt'] and not resolved['combat_triggered']
        assert_landings(battle, resolved)
        assert resolved['player_choices'] == TRUCE_CHOICES
    elif scenario == 'same-scene':
        assert state['hp'] == [24, 22] and state['heights'] == [0, 0], state['hp']
    elif scenario == 'relocation':
        assert state['location'] == 'c183-gallery' and battle.session.current_scene == 'C183 Gallery'
        assert state['hp'] == [30, 30] and state['heights'] == [0, 0], (state['location'], state['heights'])
        assert read_gameplay_state(battle.session).world.physical_scene.location_id == 'c183-gallery'
    else:
        assert state['hp'] == [30, 30] and state['heights'] == [0, 0]

    terminal = await snapshot(db_session, battle)
    capture_state(battle, f'{scenario}-terminal', terminal)
    damage_expected = scenario in {'same-scene', 'owned-choice'}
    assert terminal['hp'] == ([24, 22] if damage_expected else [30, 30])
    assert terminal['prone'] == [damage_expected, damage_expected]
    assert terminal['heights'] == [0, 0] and terminal['slots'] == {'1st': 1}
    assert terminal['dice'] == battle.original_rolls + ([(20, 1), (20, 20)] if child else [])
    assert not any(battle.queues.values())
    assert terminal['tick'] == 10 and not terminal['active']
    if child:
        assert terminal['concentration'] == 'Protection from Evil and Good' and terminal['indomitable'] == 0

    assert await request(client, battle, f'{scenario}-status', receipt_path, battle.host) == {'status': 'completed'}
    replay = await request(client, battle, f'{scenario}-terminal-parent', '/game/action', battle.host, command)
    assert replay['combat_ended'] and not replay['combat_triggered'] and not replay['exploration_reaction_prompt']
    if damage_expected:
        assert_landings(battle, replay)
    else:
        assert not replay.get('feather_fall_expiration_results')
    assert await request(client, battle, f'{scenario}-repeat-parent', '/game/action', battle.host, command) == replay
    if child:
        assert replay['player_choices'] == TRUCE_CHOICES
        assert await request(client, battle, 'child-replay', child_path, battle.owner, child) == resolved
        assert await request(client, battle, 'child-repeat', child_path, battle.owner, child) == resolved
    assert await snapshot(db_session, battle) == terminal
    dm.assert_awaited_once()

    final_cast = battle.session.game_state[KEY]['casts'][battle.cast_id]
    assert final_cast['stamp'] == battle.original['stamp']
    for original, result in zip(battle.original['targets'], final_cast['targets'], strict=True):
        for field in ('target_id', 'origin', 'original_trap_resolution', 'cast_tick', 'deadline_tick'):
            assert result[field] == original[field]

    if child:
        speaker = battle.session.game_state['multiplayer']['current_speaker_user_id']
        if speaker == battle.session.user_id:
            actor, headers = battle.caster, battle.host
        else:
            assert speaker == battle.first.user_id
            actor, headers = battle.first, battle.owner
        new_encounter['character_id'] = actor.id
        next_dm = AsyncMock(return_value=dm_reply('The second guard takes the field.', {
            'combat_trigger': True, 'initial_enemies': [{'monster_id': 'c181-guard'}],
            'time_cost_minutes': 0,
        }, action_type='exploration'))
        monkeypatch.setattr(langgraph_client, 'call_dm_agent', next_dm)
        monkeypatch.setattr('services.graphs.multiplayer_dm_agent.run_multiplayer_dm_agent',
                            AsyncMock(return_value=MultiplayerDMDecision()))
        battle.queues[20].extend([19, 15, 7, 11])
        entered = await request(client, battle, 'separate-new-encounter', '/game/action', headers, new_encounter)
        assert entered['combat_triggered'] and not entered['combat_ended']
        restarted = await snapshot(db_session, battle)
        (new_id, positions, _), = restarted['combats']
        assert new_id != command['combat_id'] and restarted['tick'] == 10 and restarted['active']
        assert [positions[actor.id].get('z', 0) for actor in battle.group] == [0, 0]
        assert restarted['hp'] == [24, 22] and restarted['prone'] == [True, True]
        assert restarted['dice'] == terminal['dice'] + [(20, die) for die in (19, 15, 7, 11)]
        battle.capture('new-encounter-state', {
            'previous_combat_id': command['combat_id'], 'combat_id': new_id, 'tick': restarted['tick'],
            'positions': [positions[actor.id] for actor in battle.group],
            'hp': restarted['hp'], 'prone': restarted['prone'], 'dice': restarted['dice'],
        })
        assert await request(client, battle, 'new-encounter-replay', '/game/action', headers, new_encounter) == entered
        assert await snapshot(db_session, battle) == restarted
        next_dm.assert_awaited_once()
