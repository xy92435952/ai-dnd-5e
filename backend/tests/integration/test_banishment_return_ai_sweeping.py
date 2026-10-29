"""AI Sweeping arrival choices preserve the plan and remaining attacks."""
import pytest

from tests.integration.test_ai_sweeping import setup_sweep, maneuver_battle, trip_battle, battle  # noqa: F401
from tests.integration.test_banishment_return_sweeping import (
    arm_return, drain, assert_arrival, arm_arrival_defense, fault_hazard, transfer_hazard,
)

pytestmark = pytest.mark.integration


@pytest.mark.parametrize('mode', ['hazard', 'ready', 'chain', 'attack'])
async def test_ai_sweep_returns_before_remaining_attacks(client, db_session, maneuver_battle,
        combat_server_dice, monkeypatch, mode):
    session, combat, hero, actor, headers, _, _ = maneuver_battle
    url, body, decision = await setup_sweep(db_session, maneuver_battle, monkeypatch)
    passenger, watcher = await arm_return(db_session, session, combat, hero, 'second',
        mode='chain' if mode == 'attack' else mode)
    if mode == 'attack': await arm_arrival_defense(db_session, passenger)
    body['combat_id'] = str(combat.id)
    combat_server_dice(d20=[15, 1, 1, 15], damage=[3])
    first = await client.post(url+'/ai-turn', headers=headers, json=body)
    assert first.status_code == 200 and first.json()['reaction_prompt'], first.text
    _, answers = await drain(client, url, headers, combat, first.json(), release=mode == 'attack')
    combat_server_dice(d20=[15], damage=[3])
    done = await client.post(url+'/ai-turn', headers=headers, json=body)
    assert done.status_code == 200 and done.json()['damage'] == 18, done.text
    await assert_arrival(db_session, combat, passenger, 'chain' if mode == 'attack' else mode,
        ready_damage=3 if mode == 'attack' else 0)
    await db_session.refresh(actor)
    await db_session.refresh(session)
    assert actor.class_resources['superiority_dice_remaining'] == 2 and decision.await_count == 1
    assert session.game_state['enemies'][1]['hp_current'] == 27
    for path, request in [('/ai-turn', body), *[('/reaction', answer) for answer in answers]]:
        replay = await client.post(url+path, headers=headers, json=request)
        assert replay.status_code == 200 and not replay.json().get('reaction_prompt'), replay.text
        assert not replay.json().get('pending_movement')
    assert (await client.post(url+'/ai-turn', headers=headers, json=body)).json() == done.json()


@pytest.mark.parametrize('after', [False, True])
async def test_ai_sweep_return_commit_fault_keeps_remaining_attack_plan(client, db_session,
        maneuver_battle, combat_server_dice, monkeypatch, after):
    session, combat, hero, actor, headers, _, _ = maneuver_battle
    url, body, decision = await setup_sweep(db_session, maneuver_battle, monkeypatch)
    passenger, _ = await arm_return(db_session, session, combat, hero, 'second')
    body['combat_id'] = str(combat.id)
    combat_server_dice(d20=[15, 1, 1], damage=[3])
    first = await client.post(url+'/ai-turn', headers=headers, json=body)
    assert first.status_code == 200, first.text
    await fault_hazard(client, db_session, url, headers, combat, passenger, first.json()['reaction_prompt'],
        monkeypatch, combat_server_dice, after)
    combat_server_dice(d20=[15], damage=[3])
    done = await client.post(url+'/ai-turn', headers=headers, json=body)
    assert done.status_code == 200 and done.json()['damage'] == 18, done.text
    await db_session.refresh(actor)
    assert actor.class_resources['superiority_dice_remaining'] == 2 and decision.await_count == 1
    assert (await client.post(url+'/ai-turn', headers=headers, json=body)).json() == done.json()


async def test_ai_sweep_arrival_control_transfer(client, db_session, maneuver_battle, combat_server_dice, monkeypatch):
    session, combat, hero, actor, headers, _, _ = maneuver_battle
    url, body, decision = await setup_sweep(db_session, maneuver_battle, monkeypatch)
    passenger, _ = await arm_return(db_session, session, combat, hero, 'second')
    body['combat_id'] = str(combat.id)
    combat_server_dice(d20=[15, 1, 1], damage=[3])
    first = await client.post(url+'/ai-turn', headers=headers, json=body)
    assert first.status_code == 200, first.text
    await transfer_hazard(client, db_session, session, hero, passenger, combat, url, headers,
        first.json()['reaction_prompt'], monkeypatch)
    combat_server_dice(d20=[15], damage=[3])
    done = await client.post(url+'/ai-turn', headers=headers, json=body)
    assert done.status_code == 200 and done.json()['damage'] == 18, done.text
    assert decision.await_count == 1
    await assert_arrival(db_session, combat, passenger, 'hazard')
