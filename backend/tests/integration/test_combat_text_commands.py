"""Text declarations share button commands, transactions, and server RNG."""
import asyncio
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from sqlalchemy import select, func
from models import GameLog
from services.gameplay_domain import read_gameplay_state
from tests.integration.test_authoritative_combat_attacks import battle

pytestmark = pytest.mark.integration


def declaration(battle, text="attack"):
    session, _, _, body, _ = battle
    return {"session_id": session.id, "character_id": body["entity_id"],
            "combat_id": body["combat_id"], "expected_turn_token": body["expected_turn_token"],
            "idempotency_key": str(uuid4()), "action_text": text}


@pytest.fixture(autouse=True)
def allow_input(monkeypatch):
    monkeypatch.setattr("services.input_guard.classify_player_input", AsyncMock(return_value={"verdict": "allowed"}))


def parse_as(monkeypatch, actions):
    parser = AsyncMock(return_value={"actions": actions})
    monkeypatch.setattr("services.action_parser.parse_combat_action", parser)
    return parser


@pytest.mark.parametrize('maneuver,roll', [('trip', 15), ('goading', 15), ('menacing', 15), ('precision', 3)])
async def test_text_attack_pauses_for_maneuver_without_rolling_back_or_executing_next_action(
        client, db_session, battle, sample_character, monkeypatch, maneuver, roll):
    session, combat, headers, attack_body, calls = battle
    sample_character.subclass = 'Battle Master'
    sample_character.level = 5
    from services.dnd_rules import calc_derived
    sample_character.derived = calc_derived('Fighter', 5, sample_character.ability_scores, 'Battle Master')
    sample_character.class_resources = {'maneuvers_known': [maneuver], 'superiority_dice_remaining': 3}
    await db_session.commit()
    dice = iter([roll, 1])
    def rng(low, high):
        calls.append(high)
        return next(dice) if high == 20 else 3
    monkeypatch.setattr('services.dnd_dice.random.randint', rng)
    parser = parse_as(monkeypatch, [{'type': 'attack', 'target_id': 'target'}, {'type': 'dodge'}])
    request = declaration(battle, 'attack then dodge')
    first = await client.post('/game/action', headers=headers, json=request)
    assert first.status_code == 200 and first.json()['awaiting_resolution'], first.text
    assert calls == [20]
    again = await client.post('/game/action', headers=headers, json=request)
    assert again.json() == first.json() and parser.await_count == 1
    await db_session.refresh(combat)
    await db_session.refresh(session)
    state = combat.turn_states[sample_character.id]
    assert state['attacks_made'] == 1 and not state.get('dodging')
    assert session.game_state['enemies'][0]['hp_current'] == 100
    pending = state['pending_attack']
    url = f'/game/combat/{session.id}'
    selected = await client.post(url + '/reaction', headers=headers, json={
        'character_id': sample_character.id, 'combat_id': combat.id, 'target_id': 'target',
        'reaction_type': f'{maneuver}_attack', 'pending_reaction_id': pending['maneuver_prompt']['pending_reaction_id']})
    assert selected.status_code == 200, selected.text
    damaged = await client.post(url + '/damage-roll', headers=headers,
        json={'pending_attack_id': pending['pending_attack_id']})
    assert damaged.status_code == 200, damaged.text
    await db_session.refresh(session)
    assert session.game_state['enemies'][0]['hp_current'] < 100


async def test_text_attack_is_atomic_and_retry_survives_later_pending_hit(client, db_session, battle, monkeypatch):
    session, combat, headers, attack_body, calls = battle
    parser = parse_as(monkeypatch, [{"type": "attack", "target_id": "target", "damage_dice": "100d100"}])
    body = declaration(battle)
    first, replay = await asyncio.gather(*(client.post('/game/action', headers=headers, json=body) for _ in range(2)))
    assert first.status_code == replay.status_code == 200, (first.text, replay.text)
    assert first.json() == replay.json()
    assert parser.await_count == 1
    assert calls == [20, 6, 6]
    await db_session.refresh(session)
    assert session.combat_revision == 1
    assert session.game_state['enemies'][0]['hp_current'] == 91
    assert len(read_gameplay_state(session).adjudication.combat_commands) == 2
    assert all(record.response['combat_revision'] == 1 for record in read_gameplay_state(session).adjudication.combat_commands.values())
    await db_session.refresh(combat)
    combat.turn_states = {}
    await db_session.commit()
    pending = await client.post(f'/game/combat/{session.id}/attack-roll', headers=headers, json=attack_body)
    assert pending.status_code == 200, pending.text
    again = await client.post('/game/action', headers=headers, json=body)
    assert again.status_code == 200 and again.json() == first.json()
    changed = await client.post('/game/action', headers=headers, json={**body, 'expected_turn_token': '2:0:changed'})
    assert changed.status_code == 409
    assert parser.await_count == 1


async def test_text_move_then_attack_uses_grid_and_damage_commands(client, db_session, battle, monkeypatch):
    session, combat, headers, body, calls = battle
    combat.entity_positions = {body['entity_id']: {'x': 3, 'y': 5}, 'target': {'x': 6, 'y': 5}}
    await db_session.commit()
    parse_as(monkeypatch, [{'type': 'move', 'target_id': 'target'}, {'type': 'attack', 'target_id': 'target'}])
    response = await client.post('/game/action', headers=headers, json=declaration(battle, 'approach and attack'))
    assert response.status_code == 200, response.text
    await db_session.refresh(combat)
    assert combat.entity_positions[body['entity_id']] == {'x': 5, 'y': 5}
    assert combat.turn_states[body['entity_id']]['movement_used'] == 2
    assert calls == [20, 6, 6]
    assert response.json()['combat_update']['turn_states'][body['entity_id']].get('pending_attack') is None


async def test_invalid_followup_rolls_back_move_and_logs(client, db_session, battle, monkeypatch):
    session, combat, headers, body, calls = battle
    sid, cid = session.id, combat.id
    from copy import deepcopy
    game = deepcopy(session.game_state)
    game['enemies'][0]['equipment'] = {'weapons': [{'name': 'Longsword', 'equipped': True}]}
    game['enemies'][0]['actions'] = [{'name': 'Longsword', 'type': 'melee',
        'attack_bonus': 8, 'damage_dice': '1d8+3', 'damage_type': 'slashing'}]
    session.game_state = game
    await db_session.commit()
    parse_as(monkeypatch, [{'type': 'move', 'target_pos': {'x': 4, 'y': 5}}, {'type': 'attack', 'target_id': 'missing'}])
    response = await client.post('/game/action', headers=headers, json=declaration(battle))
    assert response.status_code == 400, response.text
    await db_session.refresh(combat)
    await db_session.refresh(session)
    assert combat.id == cid
    assert combat.entity_positions[body['entity_id']] == {'x': 5, 'y': 5}
    assert combat.turn_states == {}
    assert session.combat_revision == 0
    # Leaving reach invoked the real opportunity-attack path, but its effects
    # and logs are also rolled back with the invalid compound declaration.
    assert calls == [20, 8]
    assert await db_session.scalar(select(func.count()).select_from(GameLog).where(GameLog.session_id == sid)) == 0


async def test_parser_creative_damage_cannot_write_world_or_spend_action(client, db_session, battle, monkeypatch):
    session, combat, headers, _, calls = battle
    parse_as(monkeypatch, [{'type': 'creative', 'target_id': 'target', 'dc': 0, 'damage_dice': '100d100', 'effect_on_success': 'win'}])
    response = await client.post('/game/action', headers=headers, json=declaration(battle, 'improvised action'))
    assert response.status_code == 200, response.text
    assert response.json()['errors']
    await db_session.refresh(session)
    await db_session.refresh(combat)
    assert session.game_state['enemies'][0]['hp_current'] == 100
    assert combat.turn_states == {}
    assert calls == []


async def test_smite_choice_stops_remaining_text_commands_and_replay_works(client, db_session, battle, sample_character, monkeypatch):
    session, combat, headers, body, calls = battle
    sample_character.char_class = 'Paladin'
    sample_character.level = 5
    sample_character.spell_slots = {'1st': 2}
    await db_session.commit()
    parse_as(monkeypatch, [{'type': 'attack', 'target_id': 'target'}, {'type': 'attack', 'target_id': 'target'}])
    request = declaration(battle, 'attack twice')
    response = await client.post('/game/action', headers=headers, json=request)
    assert response.status_code == 200, response.text
    assert response.json()['awaiting_resolution'] is True
    await db_session.refresh(combat)
    assert combat.turn_states[body['entity_id']]['attacks_made'] == 1
    assert combat.turn_states[body['entity_id']]['pending_smite']
    repeat = await client.post('/game/action', headers=headers, json=request)
    assert repeat.status_code == 200 and repeat.json() == response.json()
    assert calls == [20, 6, 6]


async def test_text_command_requires_battle_context(client, battle, monkeypatch):
    session, _, headers, _, calls = battle
    parser = parse_as(monkeypatch, [{'type': 'attack', 'target_id': 'target'}])
    request = declaration(battle)
    for field in ('combat_id', 'expected_turn_token', 'idempotency_key'):
        response = await client.post('/game/action', headers=headers, json={k: v for k, v in request.items() if k != field})
        assert response.status_code == 422, response.text
    response = await client.post('/game/action', headers=headers, json={**request, 'combat_id': 'old-battle'})
    assert response.status_code == 409
    assert not calls and not parser.called


@pytest.mark.parametrize('committed', [False, True])
async def test_text_command_commit_failure_and_response_loss_recover_atomically(client, db_session, battle, monkeypatch, committed):
    from services import game_combat_action_service as service
    session, combat, headers, body, calls = battle
    parse_as(monkeypatch, [{'type': 'attack', 'target_id': 'target'}])
    request = declaration(battle)
    original = service.commit_revisioned
    async def fail_once(*args, **kwargs):
        if committed:
            await original(*args, **kwargs)
        raise RuntimeError('simulated transaction failure')
    monkeypatch.setattr(service, 'commit_revisioned', fail_once)
    with pytest.raises(RuntimeError, match='simulated transaction'):
        await client.post('/game/action', headers=headers, json=request)
    await db_session.refresh(session)
    await db_session.refresh(combat)
    assert session.game_state['enemies'][0]['hp_current'] == (91 if committed else 100)
    assert session.combat_revision == (1 if committed else 0)
    assert bool(read_gameplay_state(session).adjudication.combat_commands) is committed
    if not committed:
        assert combat.turn_states == {}
    monkeypatch.setattr(service, 'commit_revisioned', original)
    recovered = await client.post('/game/action', headers=headers, json=request)
    assert recovered.status_code == 200, recovered.text
    await db_session.refresh(session)
    assert session.game_state['enemies'][0]['hp_current'] == 91
    assert session.combat_revision == 1
    assert calls.count(20) == (1 if committed else 2)


async def test_text_receipt_requires_current_controller(client, db_session, battle, sample_character, monkeypatch):
    from services.character_control_service import set_character_control
    session, _, headers, _, calls = battle
    parse_as(monkeypatch, [{'type': 'attack', 'target_id': 'target'}])
    request = declaration(battle)
    response = await client.post('/game/action', headers=headers, json=request)
    assert response.status_code == 200, response.text
    await db_session.refresh(session)
    set_character_control(session, sample_character, user_id='another-controller')
    await db_session.commit()
    forbidden = await client.post('/game/action', headers=headers, json=request)
    assert forbidden.status_code == 403, forbidden.text
    assert calls == [20, 6, 6]
