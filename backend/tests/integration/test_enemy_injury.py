"""Monster defenses settle through real HTTP actions and survive retries."""
import asyncio
from copy import deepcopy
from unittest.mock import AsyncMock

import pytest
from sqlalchemy import select

from models import GameLog
from services.combat_concentration_effect_service import track_concentration_condition
from tests.integration.test_authoritative_combat_attacks import battle  # noqa: F401
from tests.integration.test_authoritative_combat_spells import spell_battle  # noqa: F401
from tests.integration.test_ai_battle_master import setup_ai, maneuver_battle, trip_battle  # noqa: F401

pytestmark = pytest.mark.integration


async def protect(db, session, character, *, temporary=30, concentrating=True):
    game = deepcopy(session.game_state)
    enemy = game['enemies'][0]
    enemy.update(class_resources={'temporary_hp': temporary}, concentration='Bless' if concentrating else None)
    enemy['derived'] = {**enemy['derived'], 'saving_throws': {'con': 0}}
    if concentrating:
        character.conditions, character.condition_durations = ['blessed'], {'blessed': 10}
        track_concentration_condition(character, 'blessed', caster_id=enemy['id'], spell_name='Bless', condition_preexisting=False)
        enemy['conditions'], enemy['condition_durations'] = ['blessed'], {'blessed': 10}
        track_concentration_condition(enemy, 'blessed', caster_id=enemy['id'], spell_name='Bless', condition_preexisting=False)
    session.game_state = game
    await db.commit()


@pytest.mark.parametrize('fault', [None, 'before', 'after'])
async def test_weapon_damage_temp_hp_and_concentration_are_one_replayable_transaction(client, db_session,
        battle, sample_character, monkeypatch, combat_server_dice, fault):
    from api.combat import attack_rolls
    session, combat, headers, body, _ = battle
    await protect(db_session, session, sample_character)
    combat_server_dice(d20=[15, 1], damage=[3])
    url = f'/game/combat/{session.id}'
    declared = await client.post(url + '/attack-roll', headers=headers, json=body)
    assert declared.status_code == 200 and declared.json()['hit'], declared.text
    request = {'pending_attack_id': declared.json()['pending_attack_id']}
    commit = attack_rolls.commit_revisioned
    if fault:
        async def fail(db, session, **kwargs):
            if fault == 'after': await commit(db, session, **kwargs)
            raise RuntimeError('enemy injury response lost')
        monkeypatch.setattr(attack_rolls, 'commit_revisioned', fail)
        with pytest.raises(RuntimeError, match='enemy injury response lost'):
            await client.post(url + '/damage-roll', headers=headers, json=request)
        monkeypatch.setattr(attack_rolls, 'commit_revisioned', commit)
        await db_session.refresh(session)
        await db_session.refresh(sample_character)
        assert (session.game_state['enemies'][0]['concentration'] is None) is (fault == 'after')
        assert ('blessed' not in sample_character.conditions) is (fault == 'after')
    combat_server_dice(d20=[1], damage=[3])
    responses = await asyncio.gather(*(client.post(url + '/damage-roll', headers=headers, json=request) for _ in range(2)))
    assert all(response.status_code == 200 for response in responses), [response.text for response in responses]
    assert responses[0].json() == responses[1].json()
    result = responses[0].json()
    target = result['target_state']
    assert result['total_damage'] > 0 and target['hp_current'] == 100
    assert target['temporary_hp'] == 30 - result['total_damage']
    assert target['concentration'] is None and target['concentration_check']['broke']
    assert {item['target_id'] for item in target['concentration_effect_updates']} == {'target', sample_character.id}
    await db_session.refresh(sample_character)
    assert 'blessed' not in sample_character.conditions and 'blessed' not in sample_character.condition_durations
    snapshot = (await client.get(url, headers=headers)).json()['entities']['target']
    assert snapshot['temporary_hp'] == target['temporary_hp'] and snapshot['concentration'] is None
    logs = (await db_session.scalars(select(GameLog).where(GameLog.session_id == session.id))).all()
    checks = [row for row in logs if (row.dice_result or {}).get('type') == 'concentration']
    assert len(checks) == 1


@pytest.mark.parametrize('mode', ['absorb', 'overflow', 'immune', 'ready'])
async def test_spell_damage_keeps_enemy_defense_state_and_ends_held_spell(client, db_session,
        spell_battle, combat_server_dice, mode):
    from services.combat_ready_spell_concentration_service import build_ready_spell_concentration_name
    session, caster, combat, headers, body = spell_battle
    await protect(db_session, session, caster, temporary=5 if mode == 'overflow' else 30)
    state = deepcopy(session.game_state)
    if mode == 'immune': state['enemies'][0]['immunities'] = ['force']
    if mode == 'ready':
        marker = build_ready_spell_concentration_name('Magic Missile')
        state['enemies'][0]['concentration'] = marker
        combat.turn_states = {'target': {'ready_action': {'action_type': 'spell', 'spell_name': 'Magic Missile',
            'concentration_spell_name': marker, 'slot_already_consumed': True, 'target_id': caster.id}}}
    session.game_state = state
    await db_session.commit()
    combat_server_dice(d20=[1], damage=[3])
    url = f'/game/combat/{session.id}'
    prepared = await client.post(url + '/spell-roll', headers=headers, json=body)
    assert prepared.status_code == 200, prepared.text
    request = {'pending_spell_id': prepared.json()['pending_spell_id']}
    result = await client.post(url + '/spell-confirm', headers=headers, json=request)
    assert result.status_code == 200, result.text
    assert (await client.post(url + '/spell-confirm', headers=headers, json=request)).json() == result.json()
    await db_session.refresh(session)
    enemy = session.game_state['enemies'][0]
    assert enemy['hp_current'] == (93 if mode == 'overflow' else 100)
    assert enemy['concentration'] == ('Bless' if mode == 'immune' else None)
    if mode == 'ready':
        await db_session.refresh(combat)
        assert not combat.turn_states['target'].get('ready_action')
        assert combat.turn_states['target']['ready_action_failed']['slot_already_consumed']


@pytest.mark.parametrize('maneuver', [None, 'distracting'])
async def test_ai_extra_attacks_absorb_individually_and_check_each_damage_source(client, db_session,
        maneuver_battle, monkeypatch, combat_server_dice, maneuver):
    session, combat, hero, actor, headers, _, _ = maneuver_battle
    url, body, decision = await setup_ai(db_session, maneuver_battle, monkeypatch, maneuver)
    await protect(db_session, session, hero, temporary=10)
    combat_server_dice(d20=[15], damage=[3])
    result = await client.post(url + '/ai-turn', headers=headers, json=body)
    assert result.status_code == 200, result.text
    await db_session.refresh(session)
    enemy = session.game_state['enemies'][0]
    assert enemy['hp_current'] == 100 - result.json()['damage'] + 10
    assert result.json()['target_state']['temporary_hp'] == 0
    assert enemy['concentration'] == 'Bless'
    assert len(result.json()['concentration_checks']) == 2
    assert decision.await_count == 1


@pytest.mark.parametrize('kind', ['armor', 'armor_double', 'hazard'])
async def test_monster_injury_during_its_own_turn_keeps_hp_and_cleanup(client, db_session, battle,
        sample_character, monkeypatch, combat_server_dice, combat_turn_intent, kind):
    from services import ai_combat_agent
    from api.combat import ai_turn_attack
    session, combat, headers, _, _ = battle
    await protect(db_session, session, sample_character)
    game = deepcopy(session.game_state)
    enemy = game['enemies'][0]
    enemy['actions'] = [{'name': 'Claw', 'type': 'melee', 'attack_bonus': 6, 'damage_dice': '1d4', 'damage_type': 'slashing'}]
    enemy['derived'] = {**enemy['derived'], 'attack_bonus': 6, 'damage_dice': '1d4'}
    if kind == 'armor_double': enemy['multiattack'] = 2
    session.game_state = game
    combat.current_turn_index = 1
    combat.turn_states = {sample_character.id: {'reaction_used': True}}
    sample_character.hp_current = 30
    sample_character.concentration = None
    if kind.startswith('armor'):
        sample_character.class_resources = {**sample_character.class_resources,
            'temporary_hp': 5, 'temporary_hp_source': 'armor_of_agathys',
            'armor_of_agathys_damage': 5, 'armor_of_agathys_active': True}
    else:
        # Use actual turn-entry contact. The AI planner correctly avoids known
        # dangerous approach routes, so an ordinary approach need not hit them.
        combat.current_turn_index = 0
        combat.grid_data = {'6_5': {'type': 'hazard', 'damage_dice': '1d6', 'damage_type': 'fire'}}
    await db_session.commit()
    decision = AsyncMock(return_value={'action_type': 'attack', 'target_id': sample_character.id, '_planned': True})
    monkeypatch.setattr(ai_combat_agent, 'get_ai_decision', decision)
    monkeypatch.setattr(ai_turn_attack, 'narrate_batch', AsyncMock(return_value=['']))
    combat_server_dice(d20=[15, 1, 15] if kind.startswith('armor') else [1, 15], damage=[3])
    url = f'/game/combat/{session.id}'
    if kind == 'hazard':
        entered = await client.post(url + '/end-turn', headers=headers, json=await combat_turn_intent(session.id))
        assert entered.status_code == 200, entered.text
    request = {'expected_turn_token': '1:1:target'}
    response = await client.post(url + '/ai-turn', headers=headers, json=request)
    assert response.status_code == 200, response.text
    await db_session.refresh(session)
    await db_session.refresh(sample_character)
    enemy = session.game_state['enemies'][0]
    assert enemy['hp_current'] == 100
    assert enemy['class_resources']['temporary_hp'] == {'armor': 25, 'armor_double': 20, 'hazard': 27}[kind], {key: response.json().get(key) for key in ('narration', 'entity_positions', 'damage', 'hazard_result', 'movement_stop')}
    assert enemy['concentration'] is None and 'blessed' not in sample_character.conditions
    snapshot = (await client.get(url, headers=headers)).json()['entities']['target']
    assert snapshot['temporary_hp'] == enemy['class_resources']['temporary_hp'] and snapshot['concentration'] is None
    assert (await client.post(url + '/ai-turn', headers=headers, json=request)).status_code == 409
    assert decision.await_count == 1
