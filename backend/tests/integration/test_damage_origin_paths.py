"""Actual damage, paused source snapshots, and replay across remaining paths.

Stoneskin is applied via its internal executor; default spell admission stays closed.
"""
import asyncio
from copy import deepcopy
from unittest.mock import AsyncMock

import pytest

from models import Character
from services.combat_concentration_effect_service import set_concentration_with_cleanup
from services.stoneskin_service import apply_stoneskin
from tests.integration.test_indomitable_hazards import hazard_battle, choice as hazard_choice  # noqa: F401
from tests.integration.test_incoming_attack_timing import incoming_battle  # noqa: F401
from tests.integration.test_protection_style import protection_battle, choice as protection_choice  # noqa: F401
from tests.integration.test_legendary_protection import battle as legendary_battle, start  # noqa: F401
from tests.integration.test_authoritative_combat_attacks import battle  # noqa: F401
from tests.integration.test_battle_master_sweeping import sweeping_battle  # noqa: F401
from tests.integration.test_reaction_sweeping import add_secondary, ready_case, sweep_choice
from tests.integration.test_ready_trigger_choice import choice
from tests.integration.test_battle_master_trip import trip_battle  # noqa: F401
from tests.integration.test_pushing_indomitable_hazards import pushing_battle, prepare_hit  # noqa: F401

pytestmark = pytest.mark.integration


async def stone(db, session, target):
    caster = Character(name='Stone source', session_id=session.id, user_id=session.user_id,
        race='Human', char_class='Wizard', level=7, hp_current=30, is_player=False,
        ability_scores={'str': 10, 'dex': 10, 'con': 10, 'int': 16, 'wis': 10, 'cha': 10},
        derived={'hp_max': 30, 'ac': 10}, conditions=[], class_resources={})
    db.add(caster)
    await db.flush()
    session.game_state = {**session.game_state,
        'companion_ids': [*session.game_state.get('companion_ids', []), caster.id]}
    await set_concentration_with_cleanup(db, session, caster, 'Stoneskin')
    apply_stoneskin(caster, target, spell_level=4)
    await db.commit()
    return caster


@pytest.mark.parametrize('origin', [False, True, None, 'false'])
@pytest.mark.parametrize('reroll', [False, True])
async def test_hazard_snapshot_survives_choice_and_changed_terrain(client, db_session,
        hazard_battle, combat_server_dice, origin, reroll):
    session, hero, combat, headers, body = hazard_battle
    await stone(db_session, session, hero)
    combat.grid_data = {'2_1': {**combat.grid_data['2_1'], 'damage_dice': '1d10',
        'damage_type': 'piercing', 'magical': origin}}
    await db_session.commit()
    url = f'/game/combat/{session.id}'
    combat_server_dice(d20=[1], damage=[9])
    first = await client.post(url+'/move', headers=headers, json=body)
    assert first.status_code == 200 and first.json()['pending_save'], first.text
    snapshot = (await client.get(url, headers=headers)).json()
    prompt = snapshot['turn_states'][hero.id]['pending_indomitable']
    assert 'continuation' not in prompt
    await db_session.refresh(combat)
    combat.grid_data = {'2_1': {**combat.grid_data['2_1'], 'magical': not origin, 'damage_dice': '20d20'}}
    await db_session.commit()
    combat_server_dice(d20=[20], damage=[1])
    answer = hazard_choice(hero, combat, prompt, 'indomitable' if reroll else 'decline')
    a, b = await asyncio.gather(*(client.post(url+'/reaction', headers=headers, json=answer) for _ in range(2)))
    assert a.status_code == b.status_code == 200, (a.text, b.text)
    assert a.json() == b.json()
    result = a.json()['movement_result']
    hazard = result['hazard_results'][0]
    after_save = 4 if reroll else 9
    expected = after_save // 2 if origin is False else after_save
    assert hazard['rolled_damage'] == 9 and hazard['final_damage'] == expected
    assert hazard.get('magical') is (origin if isinstance(origin, bool) else None)
    assert bool(hazard.get('damage_resolution_components')) is (type(origin) is not bool)
    if type(origin) is not bool:
        assert hazard['damage_resolution_components'][0]['unverified_origin_damage'] == after_save
    await db_session.refresh(hero)
    assert hero.hp_current == 60 - expected
    assert hero.class_resources['indomitable_remaining'] == (1 if reroll else 2)
    assert (await client.post(url+'/move', headers=headers, json=body)).json() == result


@pytest.mark.parametrize('origin', [False, True, None])
async def test_legendary_attack_uses_paid_saved_action_after_protection(client, db_session,
        legendary_battle, boss_window_intent, combat_server_dice, origin):
    session, guard, combat, headers, _, ward = legendary_battle
    await stone(db_session, session, ward)
    enemies = deepcopy(session.game_state['enemies'])
    enemies[0]['legendary_actions'][0].update(magical=origin, damage_dice='1d10')
    session.game_state = {**session.game_state, 'enemies': enemies}
    await db_session.commit()
    root, first = await start(client, legendary_battle, boss_window_intent)
    url = f'/game/combat/{session.id}'
    assert first['resolution'] == 'before_attack'
    await db_session.refresh(session)
    enemies = deepcopy(session.game_state['enemies'])
    enemies[0]['legendary_actions'][0].update(magical=not origin, damage_dice='20d20')
    session.game_state = {**session.game_state, 'enemies': enemies}
    await db_session.commit()
    combat_server_dice(d20=[18], damage=[9])
    answer = protection_choice(guard, combat, first['reaction_prompt'], 'decline')
    replies = await asyncio.gather(*(client.post(url+'/reaction', headers=headers, json=answer) for _ in range(2)))
    assert all(r.status_code == 200 for r in replies), [r.text for r in replies]
    assert replies[0].json() == replies[1].json()
    final = (await client.post(url+'/legendary-action', headers=headers, json=root)).json()
    assert not final['pending_save']
    await db_session.refresh(ward)
    await db_session.refresh(session)
    assert ward.hp_current == 30 - (4 if origin is False else 9)
    assert session.game_state['enemies'][0]['legendary_action_uses_remaining'] == 2


@pytest.mark.parametrize('origin', [False, True, None])
@pytest.mark.parametrize('saved', [False, True])
async def test_legendary_save_damage_applies_save_then_resistance(client, db_session,
        legendary_battle, boss_window_intent, combat_server_dice, origin, saved):
    session, _, _, headers, _, ward = legendary_battle
    await stone(db_session, session, ward)
    enemies = deepcopy(session.game_state['enemies'])
    enemies[0]['legendary_actions'] = [{'id': 'tail', 'name': 'Stone shower', 'cost': 1,
        'save': 'dex', 'save_dc': 15, 'half_on_save': True, 'damage_dice': '1d10',
        'damage_type': 'bludgeoning', 'magical': origin}]
    session.game_state = {**session.game_state, 'enemies': enemies}
    await db_session.commit()
    combat_server_dice(d20=[20 if saved else 1], damage=[9])
    root, result = await start(client, legendary_battle, boss_window_intent)
    expected = 4 if saved else 9
    if origin is False: expected //= 2
    await db_session.refresh(ward)
    assert ward.hp_current == 30 - expected
    assert result['damage'] == expected
    assert bool(result.get('damage_resolution_components')) is (origin is None)
    if origin is None:
        assert result['dice_result']['damage_resolution_components'][0]['unverified_origin_damage'] == expected
    assert (await client.post(f'/game/combat/{session.id}/legendary-action', headers=headers, json=root)).json() == result


@pytest.mark.parametrize('origin', [False, True, None])
async def test_active_sweep_keeps_weapon_origin_through_second_target_defense(client, db_session,
        sweeping_battle, combat_server_dice, monkeypatch, origin):
    session, combat, actor, headers, attack_body, _ = sweeping_battle
    actor.equipment = {'weapons': [{'name': 'Greatsword', 'equipped': True, 'magical': origin}]}
    target = await add_secondary(db_session, session, combat, actor, {'x': 6, 'y': 6}, defense='parry')
    await stone(db_session, session, target)
    monkeypatch.setattr('api.combat.reactions.narrate_action', AsyncMock(return_value=None))
    url = f'/game/combat/{session.id}'
    combat_server_dice(d20=[15], damage=[3])
    hit = await client.post(url+'/attack-roll', headers=headers, json=attack_body)
    assert hit.status_code == 200 and hit.json()['pending_maneuver'], hit.text
    await db_session.refresh(actor)
    actor.equipment = {'weapons': [{'name': 'Greatsword', 'equipped': True, 'magical': not origin}]}
    await db_session.commit()
    selected = await client.post(url+'/reaction', headers=headers, json={
        **choice(actor, combat, hit.json()['reaction_prompt'], 'sweeping_attack'), 'target_id': target.id})
    assert selected.status_code == 200, selected.text
    combat_server_dice(d20=[1], damage=[3, 3, 5])
    root = {'pending_attack_id': hit.json()['pending_attack_id']}
    pending = await client.post(url+'/damage-roll', headers=headers, json=root)
    assert pending.status_code == 200 and pending.json()['pending_after_damage'], pending.text
    answer = choice(target, combat, pending.json()['reaction_prompt'], 'decline')
    a, b = await asyncio.gather(*(client.post(url+'/reaction', headers=headers, json=answer) for _ in range(2)))
    assert a.status_code == b.status_code == 200 and a.json() == b.json(), (a.text, b.text)
    final = (await client.post(url+'/damage-roll', headers=headers, json=root)).json()
    expected = 2 if origin is False else 5
    assert final['sweeping_attack']['total_damage'] == expected
    await db_session.refresh(target)
    await db_session.refresh(actor)
    assert target.hp_current == 50 - expected and actor.class_resources['superiority_dice_remaining'] == 2


@pytest.mark.parametrize('legacy_pending', [False, True])
async def test_ready_sweep_keeps_original_nonmagical_weapon(client, db_session, incoming_battle,
        combat_server_dice, legacy_pending):
    session, hero, actor, target, target_id, combat, headers, url, move, release, response = await ready_case(
        client, db_session, incoming_battle, combat_server_dice, defense='parry')
    await stone(db_session, session, target)
    if legacy_pending:
        from services.combat_movement_precision_service import FRAME
        await db_session.refresh(combat)
        states = deepcopy(combat.turn_states)
        states[actor.id][FRAME]['hit_pending'].pop('weapon_profile')
        combat.turn_states = states
    actor.equipment = {'weapons': [{'name': 'Longsword', 'equipped': True, 'magical': True}]}
    await db_session.commit()
    combat_server_dice(d20=[1], damage=[5])
    chosen = await client.post(url+'/reaction', headers=headers,
        json=sweep_choice(actor, combat, response['reaction_prompt'], target_id))
    assert chosen.status_code == 200 and chosen.json()['pending_movement'], chosen.text
    result = await client.post(url+'/reaction', headers=headers,
        json=choice(target, combat, chosen.json()['reaction_prompt'], 'decline'))
    assert result.status_code == 200, result.text
    sweep = result.json()['movement_result']['ready_action_results'][0]['sweeping_attack']
    assert sweep['total_damage'] == 2 and sweep['damage_roll']['total'] == 5
    await db_session.refresh(target)
    assert target.hp_current == 48


@pytest.mark.parametrize('origin', [False, True, None])
@pytest.mark.parametrize('save_mode', ['failed', 'half', 'none'])
async def test_ai_recharge_authored_origin_and_save_cost(client, db_session, incoming_battle,
        combat_server_dice, origin, save_mode):
    session, hero, combat, headers, decision = incoming_battle
    hero.concentration = None
    await stone(db_session, session, hero)
    enemies = deepcopy(session.game_state['enemies'])
    enemies[0]['recharge_abilities'] = [{'id': 'shower', 'name': 'Stone shower', 'threshold': 5,
        'available': True, 'damage_dice': '1d10', 'damage_type': 'piercing', 'save': 'dex',
        'save_dc': 15, 'half_on_save': save_mode != 'none', 'magical': origin}]
    session.game_state = {**session.game_state, 'enemies': enemies}
    await db_session.commit()
    decision.return_value = {'action_type': 'special', 'action_name': 'Stone shower', 'target_id': hero.id}
    combat_server_dice(d20=[1 if save_mode == 'failed' else 20], damage=[9])
    result = await client.post(f'/game/combat/{session.id}/ai-turn', headers=headers,
        json={'expected_turn_token': '1:0:enemy'})
    assert result.status_code == 200, result.text
    expected = {'failed': 9, 'half': 4, 'none': 0}[save_mode]
    if origin is False: expected //= 2
    assert result.json()['damage'] == expected, result.text
    assert result.json()['special_action'].get('magical') is origin
    target_result = result.json()['target_results'][0]
    assert bool(target_result.get('damage_resolution_components')) is (origin is None and expected > 0)
    if origin is None and expected:
        assert target_result['damage_resolution_components'][0]['unverified_origin_damage'] == expected
    await db_session.refresh(hero)
    await db_session.refresh(session)
    assert hero.hp_current == 30 - expected
    assert not session.game_state['enemies'][0]['recharge_abilities'][0]['available']
    decision.assert_awaited_once()


@pytest.mark.parametrize('origin', [False, True, None])
async def test_push_hazard_uses_saved_source_after_choice(client, db_session, pushing_battle,
        combat_server_dice, origin):
    session, combat, actor, ward, headers, url, _ = pushing_battle
    await stone(db_session, session, ward)
    combat.grid_data = {'5_7': {**combat.grid_data['5_7'], 'magical': origin,
        'damage_dice': '1d10', 'damage_type': 'piercing'}}
    await db_session.commit()
    root = await prepare_hit(client, pushing_battle, combat_server_dice)
    combat_server_dice(d20=[1], damage=[5])
    pending = await client.post(url+'/damage-roll', headers=headers, json=root)
    assert pending.status_code == 200 and pending.json()['pending_save'], pending.text
    await db_session.refresh(ward)
    after_weapon = ward.hp_current
    await db_session.refresh(combat)
    combat.grid_data = {'5_7': {**combat.grid_data['5_7'], 'magical': not origin}}
    await db_session.commit()
    answer = hazard_choice(ward, combat, pending.json()['reaction_prompt'], 'decline')
    replies = await asyncio.gather(*(client.post(url+'/reaction', headers=headers, json=answer) for _ in range(2)))
    assert all(r.status_code == 200 for r in replies), [r.text for r in replies]
    assert replies[0].json() == replies[1].json()
    final = (await client.post(url+'/damage-roll', headers=headers, json=root)).json()
    expected = 2 if origin is False else 5
    assert final['maneuver_effect']['hazards'][0]['damage'] == expected
    await db_session.refresh(ward)
    await db_session.refresh(actor)
    assert ward.hp_current == after_weapon - expected and actor.class_resources['superiority_dice_remaining'] == 2


@pytest.mark.parametrize('after_commit', [False, True])
@pytest.mark.parametrize('origin', [False,None])
async def test_resisted_hazard_recovers_commit_failure_once(client, db_session, hazard_battle,
        combat_server_dice, monkeypatch, after_commit, origin):
    from services import state_revision_service
    session, hero, combat, headers, body = hazard_battle
    await stone(db_session, session, hero)
    combat.grid_data = {'2_1': {**combat.grid_data['2_1'], 'magical': origin,
        'damage_type': 'piercing', 'damage_dice': '1d10'}}
    await db_session.commit()
    url = f'/game/combat/{session.id}'
    combat_server_dice(d20=[1], damage=[9])
    waiting = (await client.post(url+'/move', headers=headers, json=body)).json()
    answer = hazard_choice(hero, combat, waiting['reaction_prompt'])
    original = state_revision_service.commit_revisioned
    async def fail(db, session, **kwargs):
        if db.sync_session.info.get(state_revision_service.COMBAT_BATCH_KEY):
            return await original(db, session, **kwargs)
        if after_commit: await original(db, session, **kwargs)
        raise RuntimeError('origin commit fault')
    monkeypatch.setattr(state_revision_service, 'commit_revisioned', fail)
    combat_server_dice(d20=[20], damage=[1])
    with pytest.raises(RuntimeError, match='origin commit fault'):
        await client.post(url+'/reaction', headers=headers, json=answer)
    monkeypatch.setattr(state_revision_service, 'commit_revisioned', original)
    result = await client.post(url+'/reaction', headers=headers, json=answer)
    assert result.status_code == 200, result.text
    await db_session.refresh(hero)
    assert hero.hp_current == (58 if origin is False else 56) and hero.class_resources['indomitable_remaining'] == 1
    assert result.json()['movement_result']['hazard_results'][0]['rolled_damage'] == 9
    evidence = result.json()['movement_result']['hazard_results'][0].get('damage_resolution_components')
    assert bool(evidence) is (origin is None)
    if evidence: assert evidence[0]['unverified_origin_damage'] == 4
    assert (await client.post(url+'/move', headers=headers, json=body)).json() == result.json()['movement_result']


@pytest.mark.parametrize('origin,expected', [(False, 4), (True, 9), (None, 9)])
async def test_recharge_enemy_condition_defense(db_session, incoming_battle, combat_server_dice, origin, expected):
    from api.combat.ai_turn_special import _apply_recharge_damage_to_target
    session, _, combat, _, _ = incoming_battle
    enemy = {'id': 'victim', 'name': 'Stone enemy', 'hp_current': 30,
        'conditions': ['stoneskin'], 'derived': {'hp_max': 30, 'ac': 10}}
    enemies = [*deepcopy(session.game_state['enemies']), enemy]
    session.game_state = {**session.game_state, 'enemies': enemies}
    result = await _apply_recharge_damage_to_target(db_session, session_id=session.id, session=session,
        combat=combat, actor_id='enemy', target=enemy, enemies=enemies,
        ability={'magical': origin}, base_damage=9, damage_type='slashing')
    assert result['damage'] == expected and enemy['hp_current'] == 30 - expected
    assert bool(result.get('damage_resolution_components')) is (origin is None)


@pytest.mark.parametrize('defenses,expected', [({'resistances': ['fire']}, 4),
    ({'immunities': ['fire']}, 0), ({'vulnerabilities': ['fire']}, 18)])
async def test_legendary_save_honors_existing_unconditional_defenses(client, db_session,
        legendary_battle, boss_window_intent, combat_server_dice, defenses, expected):
    session, _, _, _, _, ward = legendary_battle
    ward.derived = {**ward.derived, **defenses}
    enemies = deepcopy(session.game_state['enemies'])
    enemies[0]['legendary_actions'] = [{'id': 'tail', 'name': 'Flames', 'cost': 1,
        'save': 'dex', 'save_dc': 15, 'damage_dice': '1d10', 'damage_type': 'fire'}]
    session.game_state = {**session.game_state, 'enemies': enemies}
    await db_session.commit()
    combat_server_dice(d20=[1], damage=[9])
    _, result = await start(client, legendary_battle, boss_window_intent)
    await db_session.refresh(ward)
    assert result['damage'] == expected and ward.hp_current == 30 - expected
