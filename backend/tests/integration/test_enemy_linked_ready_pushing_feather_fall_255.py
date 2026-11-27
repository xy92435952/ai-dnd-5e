"""Enemy Feather Fall after a real Ready attack intercepts its original AI move."""
from copy import deepcopy
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest

from services.combat_death_save_service import turn_token
from services.combat_turn_state_service import get_turn_state
from services.gameplay_domain import read_gameplay_state, write_gameplay_state
from tests.integration.test_enemy_linked_pushing_feather_fall_254 import (
    FALL_DICE, ORIGINAL_DICE, _prepare, _state,
)
from tests.integration.test_long_casting_counterspell import choice as counter_choice
from tests.integration.test_reactive_pushing_feather_fall_175 import (
    choice, exact, persisted, post, pushing_ledge, read_prompt, upload_env,
)


pytestmark = [pytest.mark.integration,
    pytest.mark.parametrize('pushing_ledge', ['opportunity_cast'], indirect=True)]


async def _ready_push(client, db, battle, turn_intent, monkeypatch):
    from api.combat import ai_turn_attack
    from services import ai_combat_agent

    ready = {'entity_id': battle.fighter.id, 'combat_id': battle.combat.id, 'action_type': 'attack',
        'target_id': battle.monster_id, 'trigger': 'target_moves', 'trigger_match': 'any_movement',
        'is_ranged': False, 'expected_turn_token': turn_token(battle.combat), 'request_id': str(uuid4())}
    declared = await post(client, battle, 'declare-ready', '/ready-action', ready)
    assert declared['turn_state']['action_used'] and not declared['turn_state']['reaction_used']
    await post(client, battle, 'advance-to-monster', '/end-turn', await turn_intent(battle.session.id))
    await db.refresh(battle.combat)
    assert battle.combat.turn_order[battle.combat.current_turn_index]['character_id'] == battle.monster_id
    plan = AsyncMock(return_value={'action_type': 'dash', 'target_id': battle.ward.id,
        '_destination': {'x': 6, 'y': 5}, '_planned': True, 'reason': 'Continue the patrol'})
    monkeypatch.setattr(ai_combat_agent, 'get_ai_decision', plan)
    monkeypatch.setattr(ai_turn_attack, 'narrate_batch', AsyncMock(return_value=['']))

    command = await turn_intent(battle.session.id)
    move = await post(client, battle, 'original-ai-move', '/ai-turn', command)
    prompt = move['reaction_prompt']
    assert move['pending_movement'] and prompt['trigger'] == 'readied_attack'
    assert prompt['reactor_character_id'] == battle.fighter.id

    before = len(battle.rolls)
    battle.queues[20].append(17)
    battle.queues[8].append(3)
    release = choice(battle, battle.fighter, prompt, 'ready_attack')
    released = await post(client, battle, 'release-ready-attack', '/reaction', release)
    hit = released['reaction_prompt']
    assert released['pending_movement'] and hit['maneuver_stage'] == 'hit' and hit['attack_source'] == 'ready'
    assert hit['attack_result']['d20'] == 17 and hit['attack_result']['hit']
    battle.queues[20].append(2)
    battle.queues[10].append(5)
    battle.queues[6].extend([3, 4])
    push = choice(battle, battle.fighter, hit, 'pushing_attack', maneuver_distance_ft=15)
    opening = await post(client, battle, 'paid-ready-push', '/reaction', push)
    return SimpleNamespace(ready=ready, declared=declared, ai=command, plan=plan,
        release=release, push=push, opening=opening, hit=hit, before=before)


async def _terminal(client, db, battle, route, *, replay_ai=True):
    declared = await exact(client, battle, db, 'ready-declaration', '/ready-action', route.ready)
    assert declared == route.declared
    for label, request in [('ready-release', route.release), ('ready-push', route.push)]:
        result = await exact(client, battle, db, label, '/reaction', request)
        assert not result['pending_movement'] and not result.get('pending_counterspell')
    attack, = result['movement_result']['ready_action_results']
    assert attack['damage'] == 11 and attack['attack_result'] == route.hit['attack_result']
    assert attack['maneuver_damage']['total'] == 5
    effect = attack['maneuver_effect']
    assert effect['path'] == [battle.drop] and effect['blocked_by'] == 'interrupted'
    assert effect['distance_ft'] == 5 and effect['requested_distance_ft'] == 15
    assert effect['save']['d20'] == 2 and not effect['save']['success']
    assert get_turn_state(battle.combat, battle.monster_id)['movement_used'] == 1
    dice = list(battle.rolls)
    terminal = await post(client, battle, 'resume-original-ai', '/ai-turn', route.ai)
    assert not terminal['pending_movement'] and not terminal.get('pending_counterspell')
    if replay_ai:
        assert await exact(client, battle, db, 'terminal-ai', '/ai-turn', route.ai) == terminal
    assert route.plan.await_count == 1 and battle.rolls == dice
    return result


@pytest.mark.parametrize('limit', [None, 'higher-slot', 'empty'], ids=['lowest-slot', 'second-level', 'empty-control'])
async def test_enemy_ready_push_applies_only_legal_feather_fall_payment(client, db_session, pushing_ledge,
        combat_turn_intent, monkeypatch, limit):
    battle = pushing_ledge
    slots = await _prepare(db_session, battle, limit=limit)
    route = await _ready_push(client, db_session, battle, combat_turn_intent, monkeypatch)
    protected = limit != 'empty'
    if protected:
        slots['1st' if limit is None else '2nd'] -= 1
    await _state(db_session, battle, hp=89 if protected else 82, height=20 if protected else 0,
        slots=slots, used=protected, protected=protected)
    assert await _terminal(client, db_session, battle, route, replay_ai=protected) == route.opening
    assert sorted(battle.rolls[route.before:]) == sorted(ORIGINAL_DICE + ([] if protected else FALL_DICE))
    assert list(battle.queues[6]) == ([3, 4] if protected else [])


@pytest.mark.parametrize('kind', ['decline', 'counterspell'])
async def test_enemy_ready_fall_counter_preserves_declaration_and_paid_chain(client, db_session, pushing_ledge,
        combat_turn_intent, monkeypatch, kind):
    battle = pushing_ledge
    await _prepare(db_session, battle, observer=True)
    route = await _ready_push(client, db_session, battle, combat_turn_intent, monkeypatch)
    assert route.opening['pending_movement'] and route.opening.get('pending_counterspell')
    assert route.opening['reaction_prompt'] is None
    opening = await _state(db_session, battle, hp=89, height=20, slots={'1st': 0, '2nd': 1},
        used=True, protected=False)
    assert battle.rescuer.spell_slots == {'3rd': 1} and sorted(battle.rolls[route.before:]) == sorted(ORIGINAL_DICE)
    assert await read_prompt(client, battle, 'pending_spell_reaction', battle.rescuer, battle.host,
        'host-cannot-see-guest-counter') is None
    prompt = await read_prompt(client, battle, 'pending_spell_reaction', battle.rescuer, battle.guest,
        'guest-counterspell')
    assert prompt['trigger'] == 'spell_cast' and prompt['spell_name'] == '羽落术'
    assert prompt['caster_id'] == battle.monster_id
    assert 'linked_pushing_feather_fall_counterspell' not in prompt
    assert any(option['type'] == 'counterspell' and option['target_id'] == battle.monster_id
        for option in prompt['options'])
    countered = kind == 'counterspell'
    answer = counter_choice(battle.rescuer, battle.combat, prompt, kind,
        **({'spell_slot_level': 3} if countered else {}))
    unauthorized = await client.post(battle.url + '/reaction', headers=battle.host, json=answer)
    assert unauthorized.status_code == 403, unauthorized.text
    denied = await client.post(battle.url + '/reaction', headers=battle.guest,
        json={**answer, 'target_id': battle.hero.id})
    assert denied.status_code == 409, denied.text
    for label, intent in [('pending-ready-release', route.release), ('pending-ready-push', route.push)]:
        result = await exact(client, battle, db_session, label, '/reaction', intent)
        assert result['pending_movement']
    assert result == route.opening
    ai_wait = await exact(client, battle, db_session, 'pending-ai', '/ai-turn', route.ai)
    assert ai_wait['pending_movement'] and ai_wait['pending_counterspell']
    assert await exact(client, battle, db_session, 'pending-ready-declaration', '/ready-action',
        route.ready) == route.declared
    assert await persisted(db_session, battle) == opening

    if countered:
        key = f"ready:{route.ready['request_id']}"
        data = read_gameplay_state(battle.session)
        original = deepcopy(data.adjudication.combat_commands[key].response)
        data.adjudication.combat_commands[key].response['turn_state']['action_used'] = False
        write_gameplay_state(battle.session, data)
        await db_session.commit()
        denied = await client.post(battle.url + '/reaction', headers=battle.guest, json=answer)
        assert denied.status_code == 409, denied.text
        await _state(db_session, battle, hp=89, height=20, slots={'1st': 0, '2nd': 1},
            used=True, protected=False)
        assert battle.rescuer.spell_slots == {'3rd': 1} and sorted(battle.rolls[route.before:]) == sorted(ORIGINAL_DICE)
        data = read_gameplay_state(battle.session)
        data.adjudication.combat_commands[key].response = original
        write_gameplay_state(battle.session, data)
        await db_session.commit()

    decided = await post(client, battle, 'answer-hostile-feather-fall', '/reaction', answer, headers=battle.guest)
    assert not decided['pending_movement'] and not decided['pending_counterspell'] and decided['ai_turn_resumable']
    await _state(db_session, battle, hp=82 if countered else 89, height=0 if countered else 20,
        slots={'1st': 0, '2nd': 1}, used=True, protected=not countered)
    assert battle.rescuer.spell_slots == {'3rd': int(not countered)}
    assert await exact(client, battle, db_session, 'decided-counter', '/reaction', answer, headers=battle.guest) == decided
    await _terminal(client, db_session, battle, route)
    assert sorted(battle.rolls[route.before:]) == sorted(ORIGINAL_DICE + (FALL_DICE if countered else []))
