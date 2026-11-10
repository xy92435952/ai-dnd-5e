"""Magic Missile triggers Shield without inventing a hit roll or dealing blocked damage."""
from copy import deepcopy
from unittest.mock import AsyncMock, Mock
from uuid import uuid4

import pytest
from tests.ready_trigger_helpers import post_with_ready_release

from services.dnd_rules import calc_derived
from tests.integration.test_authoritative_combat_spells import spell_battle  # noqa: F401
from tests.integration.test_spell_hit_shield import shield_battle, start, choice  # noqa: F401

pytestmark = pytest.mark.integration


@pytest.fixture
async def missile_battle(db_session, shield_battle):
    _, caster, _, _, body, _ = shield_battle
    caster.level = 19
    caster.derived = calc_derived('Fighter', 19, caster.ability_scores, 'Eldritch Knight')
    caster.known_spells = ['Magic Missile', 'Shield']
    caster.spell_slots = {'1st': 3, '4th': 2}
    body.update(spell_name='魔法飞弹', spell_level=1)
    await db_session.commit()
    return shield_battle


@pytest.mark.parametrize('level', [1, 4])
@pytest.mark.parametrize('kind', ['shield', 'decline', 'lost_slot', 'lost_reaction'])
async def test_missile_shield_choice_before_damage_without_hit_roll(client, db_session, missile_battle,
        combat_server_dice, monkeypatch, kind, level):
    _, caster, combat, headers, body, ward = missile_battle
    body['spell_level'] = level
    # AC cannot prevent this spell; only Shield's explicit immunity can.
    ward.derived = {**ward.derived, 'ac': 100}
    ward.concentration = 'Bless'
    await db_session.commit()
    import services.dnd_rules as service
    rolls = Mock(wraps=service.roll_dice)
    monkeypatch.setattr(service, 'roll_dice', rolls)
    combat_server_dice(d20=[1], damage=[3])
    url, confirm, waiting = await start(client, missile_battle)
    assert waiting['pending_defense'] and rolls.call_count == 0
    snapshot = (await client.get(url, headers=headers)).json()
    pending = snapshot['turn_states'][caster.id]['pending_spell']
    assert not pending.get('attack_roll') and 'hit' not in pending
    prompt = snapshot['turn_states'][ward.id]['pending_attack_reaction']
    assert prompt['trigger'] == 'magic_missile' and prompt['is_attack'] is False
    assert 'attack_roll' not in prompt and 'player_ac' not in prompt
    assert [o['type'] for o in prompt['options']] == ['shield']
    assert '全部伤害' in prompt['options'][0]['label']
    await db_session.refresh(combat)
    if kind == 'lost_slot': ward.spell_slots = {'1st': 0}
    if kind == 'lost_reaction':
        combat.turn_states = {**combat.turn_states, ward.id: {**combat.turn_states[ward.id], 'reaction_used': True}}
    await db_session.commit()
    answer = choice(ward, combat, prompt, 'shield' if kind == 'shield' else 'decline')
    if kind.startswith('lost'):
        refused = await client.post(url + '/reaction', headers=headers, json={**answer, 'reaction_type': 'shield'})
        assert refused.status_code == 409
        restored = (await client.get(url, headers=headers)).json()['turn_states'][ward.id]['pending_attack_reaction']
        assert restored['can_react'] and not restored['options']
    done = await client.post(url + '/reaction', headers=headers, json=answer)
    assert done.status_code == 200, done.text
    result = done.json()
    expected_damage = 0 if kind == 'shield' else (level + 2) * 4
    assert result['damage'] == expected_damage and result['target_new_hp'] == 100 - expected_damage
    assert result['dice_result']['attack'] is None
    assert not result.get('pending_defense')
    if kind == 'shield':
        assert result['reaction_effect']['spell_blocked'] and not result['reaction_effect']['hit_blocked']
        assert result['dice_detail']['spell_blocked'] and 'base_roll' not in result['dice_detail']
        assert '抵消本次魔法飞弹' in result['narration'] and rolls.call_count == 0
    else:
        assert rolls.call_count == 1  # New v2 casts share one 1d4+1 at every slot level.
    await db_session.refresh(caster)
    await db_session.refresh(ward)
    await db_session.refresh(combat)
    assert ward.concentration == ('Bless' if kind == 'shield' else None)
    assert ward.spell_slots['1st'] == (2 if kind == 'shield' else 0 if kind == 'lost_slot' else 3)
    assert caster.spell_slots == ({'1st': 2, '4th': 2} if level == 1 else {'1st': 3, '4th': 1})
    assert combat.turn_states[caster.id]['war_magic_ready'] and combat.turn_states[caster.id]['action_used']
    assert (await client.post(url + '/reaction', headers=headers, json=answer)).json() == result
    root = (await client.post(url + '/spell-confirm', headers=headers, json=confirm)).json()
    assert root['damage'] == expected_damage and not root['pending_defense']


@pytest.mark.parametrize('target_kind', ['character', 'enemy', 'dying'])
async def test_existing_shield_prevents_missiles_and_all_damage_side_effects(client, db_session,
        missile_battle, combat_server_dice, monkeypatch, target_kind):
    session, caster, _, headers, body, ward = missile_battle
    ward.conditions, ward.concentration = ['shield_spell'], 'Bless'
    ward.class_resources = {**ward.class_resources, 'temporary_hp': 7}
    if target_kind == 'dying':
        ward.hp_current = 0
        ward.death_saves = {'successes': 1, 'failures': 1, 'stable': False}
    if target_kind == 'enemy':
        enemies = deepcopy(session.game_state['enemies'])
        enemies[0].update(conditions=['shield_spell'], concentration='Bless')
        session.game_state = {**session.game_state, 'enemies': enemies}
        body['target_ids'] = ['target']
    await db_session.commit()
    import services.dnd_rules as service
    rolls = Mock(side_effect=AssertionError('blocked Magic Missile must not roll damage'))
    monkeypatch.setattr(service, 'roll_dice', rolls)
    # The existing enemy position is outside touch range but in Magic Missile range.
    url, confirm, done = await start(client, missile_battle)
    assert not done.get('pending_defense') and done['damage'] == 0
    assert done['dice_detail']['spell_blocked'] and done['dice_result']['attack'] is None
    await db_session.refresh(ward)
    await db_session.refresh(caster)
    await db_session.refresh(session)
    assert ward.concentration == 'Bless' and ward.spell_slots == {'1st': 3}
    assert ward.class_resources['temporary_hp'] == 7
    if target_kind == 'dying': assert ward.death_saves == {'successes': 1, 'failures': 1, 'stable': False}
    if target_kind == 'enemy':
        assert session.game_state['enemies'][0]['hp_current'] == 100
        assert session.game_state['enemies'][0]['concentration'] == 'Bless'
    assert caster.spell_slots == {'1st': 2, '4th': 2} and rolls.call_count == 0
    assert (await client.post(url + '/spell-confirm', headers=headers, json=confirm)).json() == done


@pytest.mark.parametrize('when', ['before', 'after'])
@pytest.mark.parametrize('kind', ['shield', 'decline'])
async def test_reaction_commit_failure_recovers_same_missiles(client, db_session, missile_battle,
        combat_server_dice, monkeypatch, kind, when):
    from sqlalchemy.ext.asyncio import AsyncSession
    _, caster, combat, headers, _, ward = missile_battle
    combat_server_dice(d20=[1], damage=[3])
    url, confirm, _ = await start(client, missile_battle)
    snapshot = (await client.get(url, headers=headers)).json()
    answer = choice(ward, combat, snapshot['turn_states'][ward.id]['pending_attack_reaction'], kind)
    commit = AsyncSession.commit
    async def fail(db):
        if when == 'after': await commit(db)
        raise RuntimeError('missile receipt fault')
    monkeypatch.setattr(AsyncSession, 'commit', fail)
    with pytest.raises(RuntimeError, match='missile receipt fault'):
        await client.post(url + '/reaction', headers=headers, json=answer)
    monkeypatch.setattr(AsyncSession, 'commit', commit)
    done = await client.post(url + '/reaction', headers=headers, json=answer)
    assert done.status_code == 200, done.text
    assert done.json()['damage'] == (0 if kind == 'shield' else 12)
    assert (await client.post(url + '/reaction', headers=headers, json=answer)).json() == done.json()
    await db_session.refresh(caster)
    await db_session.refresh(ward)
    assert caster.spell_slots['1st'] == 2 and ward.spell_slots['1st'] == (2 if kind == 'shield' else 3)
    assert ward.hp_current == (100 if kind == 'shield' else 88)
    assert (await client.post(url + '/spell-confirm', headers=headers, json=confirm)).json()['damage'] == done.json()['damage']


async def test_readied_missile_uses_live_shield_when_target_moves(client, db_session, missile_battle,
        combat_server_dice, combat_turn_intent, monkeypatch):
    session, caster, combat, headers, _, ward = missile_battle
    combat.entity_positions = {**combat.entity_positions, ward.id: {'x': 8, 'y': 5}}
    await db_session.commit()
    url = f'/game/combat/{session.id}'
    ready = await client.post(url + '/ready-action', headers=headers, json={
        'entity_id': caster.id, 'action_type': 'spell', 'target_id': ward.id,
        'trigger': 'target_moves', 'trigger_match': 'any', 'spell_name': '魔法飞弹', 'spell_level': 1,
        'expected_turn_token': f'1:0:{caster.id}'})
    assert ready.status_code == 200, ready.text
    ended = await client.post(url + '/end-turn', headers=headers, json=await combat_turn_intent(session.id))
    assert ended.status_code == 200, ended.text
    # Shield is obtained after preparation, so its live state matters at release.
    ward.conditions = ['shield_spell']
    await db_session.commit()
    import services.dnd_rules as service
    monkeypatch.setattr(service, 'roll_dice', Mock(side_effect=AssertionError('blocked prepared missile damage')))
    moved = await post_with_ready_release(client, url, '/move', headers=headers, json={
        'entity_id': ward.id, 'to_x': 7, 'to_y': 5, 'combat_id': combat.id,
        'expected_turn_token': f'1:1:{ward.id}', 'request_id': str(uuid4())})
    assert moved.status_code == 200, moved.text
    results = moved.json()['ready_action_results']
    assert len(results) == 1 and results[0]['damage'] == 0
    assert results[0]['dice_detail']['spell_blocked'] and '护盾术抵消' in results[0]['narration']
    await db_session.refresh(ward)
    await db_session.refresh(caster)
    assert ward.hp_current == 100 and caster.spell_slots['1st'] == 2


async def test_ai_missile_respects_existing_shield_and_rejects_duplicate_without_second_ai_call(client, db_session,
        missile_battle, monkeypatch):
    from services import ai_combat_agent
    session, defender, combat, headers, _, _ = missile_battle
    defender.conditions, defender.concentration = ['shield_spell'], 'Bless'
    defender.hp_current = 100
    enemy = {'id': 'target', 'name': 'Missile mage', 'hp_current': 100,
        'known_spells': ['魔法飞弹'], 'spell_slots': {'1st': 2},
        'derived': {'hp_max': 100, 'ac': 10, 'spell_save_dc': 15}, 'conditions': []}
    session.game_state = {**session.game_state, 'enemies': [enemy]}
    combat.turn_order = [combat.turn_order[-1], combat.turn_order[0], combat.turn_order[1]]
    await db_session.commit()
    decision = AsyncMock(return_value={'action_type': 'spell', 'action_name': '魔法飞弹',
        'target_id': defender.id, 'reason': 'fixed test', '_planned': True})
    monkeypatch.setattr(ai_combat_agent, 'get_ai_decision', decision)
    monkeypatch.setattr(ai_combat_agent, 'calc_difficulty', lambda _: 'normal')
    import services.dnd_rules as service
    import api.combat.ai_turn_spell as endpoint
    narration = AsyncMock(side_effect=AssertionError('blocked spell uses mechanical narration'))
    monkeypatch.setattr(endpoint, 'narrate_action', narration)
    monkeypatch.setattr(service, 'roll_dice', Mock(side_effect=AssertionError('blocked AI missile damage')))
    url, request = f'/game/combat/{session.id}/ai-turn', {'expected_turn_token': '1:0:target'}
    done = await client.post(url, headers=headers, json=request)
    assert done.status_code == 200, done.text
    assert done.json()['damage'] == 0 and done.json()['target_state']['spell_blocked']
    assert '护盾术抵消' in done.json()['narration'] and not done.json()['attack_result']
    await db_session.refresh(defender)
    await db_session.refresh(session)
    assert defender.hp_current == 100 and defender.concentration == 'Bless'
    assert session.game_state['enemies'][0]['spell_slots'] == {'1st': 1}
    duplicate = await client.post(url, headers=headers, json=request)
    assert duplicate.status_code == 409
    snapshot = (await client.get(f'/game/combat/{session.id}', headers=headers)).json()
    assert snapshot['entities'][defender.id]['hp_current'] == 100
    assert decision.await_count == 1
    narration.assert_not_awaited()


@pytest.mark.parametrize('spell_name,level', [('魔法飞弹', 1), ('电击抓握', 0)])
async def test_extra_targets_cannot_bypass_single_target_shield_flow(client, db_session, missile_battle,
        spell_name, level):
    session, caster, combat, headers, body, ward = missile_battle
    body.update(spell_name=spell_name, spell_level=level, target_ids=[ward.id, 'target'])
    response = await client.post(f'/game/combat/{session.id}/spell-roll', headers=headers, json=body)
    expected_reason = '全部 3 枚飞弹' if spell_name == '魔法飞弹' else '1–1'
    assert response.status_code == 400 and expected_reason in response.json()['detail'], response.text
    await db_session.refresh(caster)
    await db_session.refresh(combat)
    assert caster.spell_slots == {'1st': 3, '4th': 2}
    assert not (combat.turn_states or {}).get(caster.id, {}).get('pending_spell')


async def test_old_pending_with_extra_targets_cancels_cleanly_before_new_cost(client, db_session,
        missile_battle):
    session, caster, combat, headers, body, ward = missile_battle
    url = f'/game/combat/{session.id}'
    prepared = await client.post(url + '/spell-roll', headers=headers, json=body)
    assert prepared.status_code == 200, prepared.text
    await db_session.refresh(combat)
    states = deepcopy(combat.turn_states)
    states[caster.id]['pending_spell'].pop('magic_missile_plan')  # Genuine pre-v2 pending shape.
    states[caster.id]['pending_spell']['target_ids'] = [ward.id, 'target']
    combat.turn_states = states
    await db_session.commit()
    confirm = {'pending_spell_id': prepared.json()['pending_spell_id']}
    done = await client.post(url + '/spell-confirm', headers=headers, json=confirm)
    assert done.status_code == 200 and done.json()['cancelled'] and '一个目标' in done.json()['narration'], done.text
    await db_session.refresh(caster)
    await db_session.refresh(combat)
    assert caster.spell_slots == {'1st': 3, '4th': 2}
    assert not combat.turn_states[caster.id].get('pending_spell') and not combat.turn_states[caster.id]['action_used']
    assert (await client.post(url + '/spell-confirm', headers=headers, json=confirm)).json() == done.json()


async def test_missile_choice_follows_current_multiplayer_operator(client, db_session, missile_battle,
        sample_user, combat_server_dice, monkeypatch):
    from tests.integration.test_spell_hit_shield import (
        test_multiplayer_private_choice_transfers_and_original_receipt_uses_current_operator as verify_transfer,
    )
    await verify_transfer(client=client, db_session=db_session, shield_battle=missile_battle,
        sample_user=sample_user, combat_server_dice=combat_server_dice, monkeypatch=monkeypatch)


async def test_ai_companion_missile_cannot_damage_shielded_enemy(client, db_session, missile_battle,
        monkeypatch):
    from services import ai_combat_agent
    from services.character_control_service import set_character_control
    session, _, combat, headers, _, caster = missile_battle
    caster.known_spells, caster.spell_slots = ['魔法飞弹'], {'1st': 2}
    caster.derived = calc_derived('Wizard', 5, caster.ability_scores)
    set_character_control(session, caster, user_id=None)
    enemies = deepcopy(session.game_state['enemies'])
    enemies[0].update(conditions=['shield_spell'], concentration='Bless')
    session.game_state = {**session.game_state, 'enemies': enemies}
    combat.turn_order = [combat.turn_order[1], combat.turn_order[0], combat.turn_order[2]]
    await db_session.commit()
    decision = AsyncMock(return_value={'action_type': 'spell', 'action_name': '魔法飞弹',
        'target_id': 'target', 'reason': 'fixed test', '_planned': True})
    monkeypatch.setattr(ai_combat_agent, 'get_ai_decision', decision)
    monkeypatch.setattr(ai_combat_agent, 'calc_difficulty', lambda _: 'normal')
    import services.dnd_rules as service
    monkeypatch.setattr(service, 'roll_dice', Mock(side_effect=AssertionError('blocked companion missile damage')))
    done = await client.post(f'/game/combat/{session.id}/ai-turn', headers=headers,
        json={'expected_turn_token': f'1:0:{caster.id}'})
    assert done.status_code == 200, done.text
    assert done.json()['damage'] == 0 and done.json()['target_state']['spell_blocked']
    await db_session.refresh(session)
    await db_session.refresh(caster)
    assert caster.spell_slots == {'1st': 1}
    assert session.game_state['enemies'][0]['hp_current'] == 100
    assert session.game_state['enemies'][0]['concentration'] == 'Bless'
    assert decision.await_count == 1
