"""Real HTTP attack/reaction receipts retain provenance, never re-read a weapon."""
from copy import deepcopy
import asyncio

import pytest

from tests.integration.test_authoritative_combat_attacks import battle  # noqa: F401
from tests.integration.test_active_typed_damage import prepare
from tests.integration.test_enemy_physical_weapons import enemy_battle, attack  # noqa: F401
from tests.integration.test_incoming_attack_timing import incoming_battle  # noqa: F401
from tests.integration.test_ready_incoming_reactions import prepare_ready
from tests.integration.test_movement_incoming_reactions import choice
from services.combat_enemy_weapon_service import persist_enemy_weapons
from services.character_control_service import set_character_control

pytestmark = pytest.mark.integration


@pytest.mark.parametrize('resistance,expected', [('slashing', 3), ('nonmagical_slashing', 4)])
async def test_ai_companion_combines_weapon_and_spell_before_defense(client, db_session, battle,
        sample_character, combat_server_dice, monkeypatch, resistance, expected):
    from unittest.mock import AsyncMock
    from services import ai_combat_agent
    from api.combat import ai_turn_attack
    session, combat, _, _, _ = battle
    url, body, headers, _ = await prepare(db_session, battle, sample_character, 'enemy', 'hunter')
    sample_character.level = 3  # One attack in this isolated turn.
    sample_character.derived = {**sample_character.derived, 'attacks_per_action': 1}
    enemies = deepcopy(session.game_state['enemies'])
    enemies[0]['resistances'] = [resistance]
    session.game_state = {**session.game_state, 'enemies': enemies}
    set_character_control(session, sample_character, user_id=None)
    await db_session.commit()
    monkeypatch.setattr(ai_combat_agent, 'get_ai_decision', AsyncMock(return_value={
        'action_type': 'attack', 'target_id': body['target_id']}))
    monkeypatch.setattr(ai_turn_attack, 'narrate_batch', AsyncMock(return_value=['']))
    combat_server_dice(d20=[15], damage=[1, 3])
    result = await client.post(url + '/ai-turn', headers=headers, json={'expected_turn_token': body['expected_turn_token']})
    assert result.status_code == 200, result.text
    assert result.json()['damage'] == expected, result.text
    await db_session.refresh(session)
    assert session.game_state['enemies'][0]['hp_current'] == 100 - expected


@pytest.mark.parametrize('kind', ['character', 'enemy'])
@pytest.mark.parametrize('magical', [False, True, None])
async def test_two_step_hit_uses_saved_origin_with_magical_same_type_rider(client, db_session,
        battle, sample_character, combat_server_dice, kind, magical):
    session, combat, _, _, _ = battle
    url, body, headers, target = await prepare(db_session, battle, sample_character, kind, 'hunter')
    sample_character.equipment = {'weapons': [{'name': 'Longsword', 'equipped': True, 'magical': magical}]}
    if target:
        target.derived = {**target.derived, 'resistances': ['nonmagical_slashing']}
    else:
        enemies = deepcopy(session.game_state['enemies'])
        enemies[0]['resistances'] = ['nonmagical_slashing']
        session.game_state = {**session.game_state, 'enemies': enemies}
    await db_session.commit()
    combat_server_dice(d20=[15], damage=[1, 3])
    hit = await client.post(url + '/attack-roll', headers=headers, json=body)
    assert hit.status_code == 200 and hit.json()['hit'], hit.text
    await db_session.refresh(combat)
    assert combat.turn_states[sample_character.id]['pending_attack']['weapon_profile']['magical'] is magical
    # Simulate a later inventory change. A pending roll must use its captured item.
    await db_session.refresh(sample_character)
    sample_character.equipment = {'weapons': [{'name': 'Longsword', 'equipped': True, 'magical': not magical}]}
    await db_session.commit()
    request = {'pending_attack_id': hit.json()['pending_attack_id']}
    replies = await asyncio.gather(*(client.post(url + '/damage-roll', headers=headers, json=request) for _ in range(2)))
    assert all(r.status_code == 200 for r in replies), [r.text for r in replies]
    result = replies[0].json()
    assert result == replies[1].json()
    assert result['raw_damage'] == 6 and result['total_damage'] == (4 if magical is False else 6)
    assert [part['magical'] for part in result['damage_components']] == [magical, True]
    assert (await client.post(url + '/damage-roll', headers=headers, json=request)).json() == result
    if target:
        await db_session.refresh(target)
        assert target.hp_current == 100 - (result['total_damage'] - 2)
    else:
        await db_session.refresh(session)
        assert session.game_state['enemies'][0]['hp_current'] == 100 - result['total_damage']


@pytest.mark.parametrize('fault_stage', ['before_commit', 'after_commit'])
async def test_provenance_and_damage_commit_together_and_replay_once(client, db_session, battle,
        sample_character, combat_server_dice, monkeypatch, fault_stage):
    from api.combat import attack_rolls
    url, body, headers, target = await prepare(db_session, battle, sample_character, 'character', 'hunter')
    target.derived = {**target.derived, 'resistances': ['nonmagical_slashing']}
    await db_session.commit()
    combat_server_dice(d20=[15], damage=[1, 3])
    hit = await client.post(url + '/attack-roll', headers=headers, json=body)
    assert hit.status_code == 200, hit.text
    request = {'pending_attack_id': hit.json()['pending_attack_id']}
    commit = attack_rolls.commit_revisioned
    async def fault(db, session, **kwargs):
        if fault_stage == 'after_commit':
            await commit(db, session, **kwargs)
        raise RuntimeError('damage origin commit fault')
    monkeypatch.setattr(attack_rolls, 'commit_revisioned', fault)
    with pytest.raises(RuntimeError, match='damage origin commit fault'):
        await client.post(url + '/damage-roll', headers=headers, json=request)
    monkeypatch.setattr(attack_rolls, 'commit_revisioned', commit)
    await db_session.refresh(target)
    assert target.hp_current == (100 if fault_stage == 'before_commit' else 98)
    combat_server_dice(damage=[1, 3])
    result = await client.post(url + '/damage-roll', headers=headers, json=request)
    assert result.status_code == 200 and result.json()['total_damage'] == 4, result.text
    assert [p['magical'] for p in result.json()['damage_components']] == [False, True]
    assert (await client.post(url + '/damage-roll', headers=headers, json=request)).json() == result.json()
    await db_session.refresh(target)
    assert target.hp_current == 98


@pytest.mark.parametrize('magical', [False, True])
async def test_enemy_ai_reaction_uses_captured_weapon_after_reload(client, db_session, enemy_battle,
        combat_server_dice, magical):
    session, hero, enemy, combat, headers = enemy_battle
    hero.char_class, hero.subclass, hero.level = 'Rogue', 'Thief', 5
    hero.derived = {**hero.derived, 'resistances': ['nonmagical_slashing']}
    enemy['equipment']['weapons'][0]['magical'] = magical
    persist_enemy_weapons(session, enemy)
    await db_session.commit()
    combat_server_dice(d20=[12], damage=[2])
    first = await attack(client, enemy_battle)
    assert first.status_code == 200, first.text
    prompt = first.json()['reaction_prompt']
    await db_session.refresh(combat)
    saved = combat.turn_states[hero.id]['pending_attack_reaction']
    assert saved['events'][0]['damage_components'][0]['magical'] is magical
    await db_session.refresh(session)
    enemies = deepcopy(session.game_state['enemies'])
    enemies[0]['equipment']['weapons'][0]['magical'] = not magical
    session.game_state = {**session.game_state, 'enemies': enemies}
    await db_session.commit()
    body = {'character_id': hero.id, 'combat_id': combat.id, 'reaction_type': 'uncanny_dodge',
        'pending_reaction_id': prompt['pending_reaction_id'], 'target_id': enemy['id']}
    url = f'/game/combat/{session.id}/reaction'
    response = await client.post(url, headers=headers, json=body)
    assert response.status_code == 200, response.text
    raw = saved['events'][0]['damage']
    expected = raw // 2 if magical else raw // 2 // 2
    assert response.json()['reaction_effect']['incoming_attack']['damage'] == expected
    assert (await client.post(url, headers=headers, json=body)).json() == response.json()
    await db_session.refresh(hero)
    assert hero.hp_current == 100 - expected


@pytest.mark.parametrize('magical', [False, True])
async def test_enemy_ready_origin_survives_movement_pause_and_retry(client, db_session, incoming_battle,
        combat_server_dice, magical):
    session, hero, combat, headers, _ = incoming_battle
    body = await prepare_ready(db_session, incoming_battle)
    hero.derived = {**hero.derived, 'resistances': ['nonmagical_slashing']}
    enemy = deepcopy(session.game_state['enemies'][0])
    enemy['actions'] = [{'name': 'Test claw', 'type': 'melee_attack', 'attack_bonus': 5,
        'damage_dice': '1d12', 'damage_type': 'slashing', 'magical': magical}]
    session.game_state = {**session.game_state, 'enemies': [enemy]}
    await db_session.commit()
    combat_server_dice(d20=[19], damage=[6])
    url = f'/game/combat/{session.id}'
    first = await client.post(url + '/move', headers=headers, json=body)
    assert first.status_code == 200, first.text
    await db_session.refresh(combat)
    saved = combat.turn_states[hero.id]['pending_attack_reaction']
    assert saved['events'][0]['damage_components'][0]['magical'] is magical
    request = {**choice(hero, combat, first.json()['reaction_prompt']), 'reaction_type': 'decline'}
    result = await client.post(url + '/reaction', headers=headers, json=request)
    assert result.status_code == 200, result.text
    raw = saved['events'][0]['damage']
    expected = raw if magical else raw // 2
    assert result.json()['reaction_effect']['incoming_attack']['damage'] == expected
    assert (await client.post(url + '/reaction', headers=headers, json=request)).json() == result.json()
    restored = await client.post(url + '/move', headers=headers, json=body)
    assert restored.status_code == 200 and not restored.json()['pending_movement'], restored.text
    await db_session.refresh(hero)
    assert hero.hp_current == 30 - expected
