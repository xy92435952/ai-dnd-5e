"""Persist uncertainty alongside each resolved target, rather than infer it on replay."""
import asyncio
from copy import deepcopy
from unittest.mock import AsyncMock

import pytest
from sqlalchemy import select
from models import GameLog
from services.character_control_service import set_character_control
from tests.integration.test_authoritative_combat_attacks import battle  # noqa: F401
from tests.integration.test_active_typed_damage import prepare
from tests.integration.test_incoming_attack_timing import incoming_battle  # noqa: F401
from tests.integration.test_protection_style import protection_battle  # noqa: F401
from tests.integration.test_legendary_protection import battle as legendary_battle  # noqa: F401

pytestmark = pytest.mark.integration


@pytest.mark.parametrize('origin', [None, True, False])
async def test_ai_companion_records_each_unknown_hit_to_enemy(client, db_session, battle,
        sample_character, combat_server_dice, monkeypatch, origin):
    from services import ai_combat_agent
    from api.combat import ai_turn_attack
    session, combat, _, _, _ = battle
    url, body, headers, _ = await prepare(db_session, battle, sample_character, 'enemy', 'hunter')
    sample_character.level = 3
    sample_character.derived = {**sample_character.derived, 'attacks_per_action': 1}
    sample_character.equipment = {'weapons': [{'name': 'Longsword', 'equipped': True, 'magical': origin}]}
    enemies = deepcopy(session.game_state['enemies'])
    enemies[0]['resistances'] = ['nonmagical_slashing']
    session.game_state = {**session.game_state, 'enemies': enemies}
    set_character_control(session, sample_character, user_id=None)
    await db_session.commit()
    monkeypatch.setattr(ai_combat_agent, 'get_ai_decision', AsyncMock(return_value={
        'action_type': 'attack', 'target_id': body['target_id']}))
    monkeypatch.setattr(ai_turn_attack, 'narrate_batch', AsyncMock(return_value=['']))
    combat_server_dice(d20=[15], damage=[1, 3])
    request = {'expected_turn_token': body['expected_turn_token']}
    result = await client.post(url+'/ai-turn', headers=headers, json=request)
    assert result.status_code == 200, result.text
    assert result.json()['damage'] == (4 if origin is False else 6)
    rows = (await db_session.scalars(select(GameLog).where(GameLog.session_id == session.id))).all()
    evidence = [r.dice_result for r in rows if (r.dice_result or {}).get('type') == 'damage_origin']
    assert len(evidence) == (1 if origin is None else 0)
    if evidence:
        component = evidence[0]['damage_resolution_components'][0]
        assert component['unverified_origin_damage'] == 3
        assert component['damage_before_resistance'] == 6
    await db_session.refresh(session)
    hp = session.game_state['enemies'][0]['hp_current']
    assert (await client.post(url+'/ai-turn', headers=headers, json=request)).status_code == 409
    await db_session.refresh(session)
    assert session.game_state['enemies'][0]['hp_current'] == hp
    assert len((await db_session.scalars(select(GameLog).where(GameLog.session_id == session.id))).all()) == len(rows)


@pytest.mark.parametrize('origin', [None,False,True])
async def test_legendary_area_retains_per_target_evidence_and_replays(client, db_session,
        legendary_battle, boss_window_intent, combat_server_dice, origin):
    session, guard, combat, headers, _, ward = legendary_battle
    guard.derived = {**guard.derived, 'resistances': ['nonmagical_bludgeoning']}
    ward.derived = {**ward.derived, 'resistances': ['bludgeoning']}
    enemies = deepcopy(session.game_state['enemies'])
    enemies[0]['legendary_actions'] = [{'id': 'shower', 'name': 'Stone shower', 'cost': 1,
        'area': '15 ft radius', 'aoe': True, 'save': 'dex', 'save_dc': 30, 'half_on_save': True,
        'damage_dice': '1d10', 'damage_type': 'bludgeoning', 'magical': origin}]
    session.game_state = {**session.game_state, 'enemies': enemies}
    await db_session.commit()
    request = await boss_window_intent(session.id, 'legendary', {'actor_id': 'enemy',
        'action_id': 'shower', 'target_ids': [guard.id, ward.id]}, declare=True)
    combat_server_dice(d20=[1,1], damage=[9])
    url = f'/game/combat/{session.id}/legendary-action'
    a,b = await asyncio.gather(*(client.post(url, headers=headers, json=request) for _ in range(2)))
    assert a.status_code == b.status_code == 200, (a.text,b.text)
    assert a.json() == b.json()
    results = {row['target_id']: row for row in a.json()['target_results']}
    assert results[ward.id]['damage'] == 4
    assert not results[ward.id].get('damage_resolution_components')
    assert results[guard.id]['damage'] == (4 if origin is False else 9)
    assert bool(results[guard.id].get('damage_resolution_components')) is (origin is None)
    if origin is None:
        assert results[guard.id]['damage_resolution_components'][0]['unverified_origin_damage'] == 9
    logs = (await db_session.scalars(select(GameLog).where(GameLog.session_id == session.id))).all()
    logged = [log.dice_result for log in logs if (log.dice_result or {}).get('target_results')]
    assert logged and logged[-1]['target_results'] == a.json()['target_results']
    await db_session.refresh(session)
    assert session.game_state['enemies'][0]['legendary_action_uses_remaining'] == 2
    assert (await client.post(url, headers=headers, json=request)).json() == a.json()
