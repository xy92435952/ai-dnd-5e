"""Actual Shocking Grasp hit, reaction ordering and target-start ownership."""
from copy import deepcopy
from unittest.mock import AsyncMock, Mock
from uuid import uuid4

import pytest

from services import combat_shocking_grasp_service as grasp
from services.combat_death_save_service import turn_token
from services.combat_action_rules_service import can_take_reaction
from tests.integration.test_authoritative_combat_spells import spell_battle  # noqa: F401
from tests.integration.test_spell_hit_shield import shield_battle, start, choice  # noqa: F401

pytestmark = pytest.mark.integration


async def refresh(db, *rows):
    for row in rows:
        await db.refresh(row)


@pytest.mark.parametrize('d20,immune', [(15, False), (1, False), (15, True)])
async def test_actual_hit_zero_and_miss_keep_original_receipt_and_reaction_budget(
        client, db_session, spell_battle, combat_server_dice, d20, immune):
    session, caster, combat, headers, body = spell_battle
    caster.cantrips, caster.known_spells = ['电击抓握'], []
    session.game_state = {**session.game_state, 'enemies': [
        {**session.game_state['enemies'][0], 'immunities': ['lightning'] if immune else []}]}
    body.update(spell_name='电击抓握', spell_level=0)
    await db_session.commit()
    combat_server_dice(d20=[d20], damage=[3])
    url = f'/game/combat/{session.id}'
    prepared = await client.post(url+'/spell-roll', headers=headers, json=body)
    assert prepared.status_code == 200, prepared.text
    request = {'pending_spell_id': prepared.json()['pending_spell_id']}
    result = await client.post(url+'/spell-confirm', headers=headers, json=request)
    assert result.status_code == 200, result.text
    await refresh(db_session, session, caster, combat)
    enemy = session.game_state['enemies'][0]
    hit = d20 != 1
    assert enemy['hp_current'] == (97 if hit and not immune else 100)
    assert grasp.reactions_blocked(enemy) is hit
    assert len(grasp.sources(enemy)) == int(hit)
    assert not combat.turn_states.get('target', {}).get('reaction_used')
    before = deepcopy((session.game_state, caster.spell_slots, combat.turn_states, session.combat_revision))
    assert (await client.post(url+'/spell-confirm', headers=headers, json=request)).json() == result.json()
    snapshot = await client.get(url, headers=headers)
    assert snapshot.status_code == 200
    assert 'shocking_grasp_clock' not in snapshot.text and 'condition_sources' not in snapshot.text
    await refresh(db_session, session, caster, combat)
    assert before == (session.game_state, caster.spell_slots, combat.turn_states, session.combat_revision)
    ended = await client.post(url+'/end-turn', headers=headers, json={
        'combat_id': combat.id, 'expected_turn_token': turn_token(combat), 'request_id': str(uuid4())})
    assert ended.status_code == 200, ended.text
    await db_session.refresh(session)
    assert not grasp.sources(session.game_state['enemies'][0])  # Recipient begins next.


async def test_actual_metal_advantage_and_critical_use_saved_attack_not_changed_equipment(
        client, db_session, shield_battle, combat_server_dice):
    session, caster, combat, headers, body, ward = shield_battle
    ward.char_class, ward.subclass, ward.level = 'Fighter', 'Eldritch Knight', 10
    ward.equipment = {'armor': [{'name': 'Chain Mail'}]}
    await db_session.commit()
    combat_server_dice(d20=[1, 20], damage=[3])
    url, request, waiting = await start(client, shield_battle)
    assert waiting['pending_defense'], waiting
    snapshot = (await client.get(url, headers=headers)).json()
    saved_attack = snapshot['turn_states'][caster.id]['pending_spell']['attack_roll']
    assert saved_attack['d20'] == 20 and saved_attack['d20_rolls'] == [1, 20]
    ward.equipment = {'armor': [{'name': 'Hide'}]}
    await db_session.commit()
    result = await client.post(url+'/reaction', headers=headers, json=choice(
        ward, combat, snapshot['turn_states'][ward.id]['pending_attack_reaction'], 'decline'))
    assert result.status_code == 200, result.text
    await db_session.refresh(ward)
    assert result.json()['damage'] == 12 and ward.hp_current == 88
    assert grasp.reactions_blocked(ward)
    parent = await client.post(url+'/spell-confirm', headers=headers, json=request)
    assert parent.status_code == 200 and parent.json()['damage'] == 12


async def test_actual_wild_shape_target_merged_plate_does_not_grant_metal_advantage(
        client, db_session, shield_battle, combat_server_dice):
    _, _, _, _, _, ward = shield_battle
    ward.char_class, ward.known_spells, ward.prepared_spells = 'Druid', [], []
    ward.equipment = {'armor': [{'name': 'Plate'}]}
    ward.class_resources = {'wild_shape_active': 'Wolf', 'wild_shape_hp': 11,
                            'wild_shape_rounds': 600}
    await db_session.commit()
    combat_server_dice(d20=[1, 20], damage=[3])
    _, _, result = await start(client, shield_battle)
    assert result['damage'] == 0, result
    await db_session.refresh(ward)
    assert ward.hp_current == 100 and ward.class_resources['wild_shape_hp'] == 11
    assert not grasp.sources(ward)


@pytest.mark.parametrize('defense', ['Hellish Rebuke', 'Absorb Elements'])
async def test_hit_denial_prevents_damage_triggered_reactions_without_spending_them(
        client, db_session, shield_battle, combat_server_dice, defense):
    session, caster, combat, headers, _, ward = shield_battle
    ward.known_spells = [defense]
    await db_session.commit()
    combat_server_dice(d20=[15], damage=[3])
    url, request, result = await start(client, shield_battle)
    assert not result.get('pending_defense') and not result.get('pending_save'), result
    assert not result.get('reaction_prompt'), result
    await refresh(db_session, ward, caster, combat)
    assert ward.hp_current == 94 and not can_take_reaction(ward)
    assert ward.spell_slots == {'1st': 3}
    assert not combat.turn_states.get(ward.id, {}).get('reaction_used')
    assert not combat.turn_states.get(ward.id, {}).get('pending_attack_reaction')
    assert (await client.post(url+'/spell-confirm', headers=headers, json=request)).json() == result


@pytest.mark.parametrize('d20,blocked', [(10, True), (19, False)])
async def test_before_hit_shield_remains_legal_and_only_final_hit_gets_rider(
        client, db_session, shield_battle, combat_server_dice, d20, blocked):
    session, caster, combat, headers, _, ward = shield_battle
    combat_server_dice(d20=[d20], damage=[3])
    url, request, result = await start(client, shield_battle)
    assert result['pending_defense'], result
    await db_session.refresh(ward)
    assert not grasp.sources(ward)  # Shield can still change whether it was hit.
    snapshot = (await client.get(url, headers=headers)).json()
    answer = choice(ward, combat, snapshot['turn_states'][ward.id]['pending_attack_reaction'])
    resolved = await client.post(url+'/reaction', headers=headers, json=answer)
    assert resolved.status_code == 200, resolved.text
    await refresh(db_session, ward, caster, combat)
    assert resolved.json()['reaction_effect']['hit_blocked'] is blocked
    assert ward.hp_current == (100 if blocked else 94)
    assert grasp.reactions_blocked(ward) is (not blocked)
    assert ward.spell_slots == {'1st': 2} and combat.turn_states[ward.id]['reaction_used']
    replay = await client.post(url+'/reaction', headers=headers, json=answer)
    assert replay.json() == resolved.json()
    await db_session.refresh(ward)
    assert len(grasp.sources(ward)) == int(not blocked)
    parent = await client.post(url+'/spell-confirm', headers=headers, json=request)
    assert parent.status_code == 200 and parent.json()['damage'] == (0 if blocked else 6)


async def test_enemy_ai_metal_attack_denies_rebuke_until_hero_start(
        client, db_session, spell_battle, combat_server_dice, monkeypatch):
    from services import ai_combat_agent
    session, hero, combat, headers, _ = spell_battle
    hero.hp_current = 100
    hero.derived = {**hero.derived, 'hp_max': 100}
    hero.char_class = 'Fighter'
    hero.equipment = {'armor': [{'name': 'Chain Mail'}]}
    hero.known_spells, hero.cantrips = ['Hellish Rebuke'], []
    enemy = {**session.game_state['enemies'][0], 'level': 5,
        'known_spells': ['电击抓握'], 'spell_slots': {},
        'derived': {'hp_max': 100, 'ac': 10, 'spell_attack_bonus': 6, 'spell_save_dc': 14}}
    session.game_state = {**session.game_state, 'enemies': [enemy]}
    combat.current_turn_index = 1
    await db_session.commit()
    decision = AsyncMock(return_value={'action_type': 'spell', 'action_name': '电击抓握',
        'target_id': hero.id, '_planned': True, 'reason': 'metal and next-target-start'})
    monkeypatch.setattr(ai_combat_agent, 'get_ai_decision', decision)
    monkeypatch.setattr(ai_combat_agent, 'calc_difficulty', lambda _: 'normal')
    combat_server_dice(d20=[1, 20], damage=[3])
    result = await client.post(f'/game/combat/{session.id}/ai-turn', headers=headers,
        json={'expected_turn_token': turn_token(combat)})
    assert result.status_code == 200, result.text
    assert result.json()['dice_result']['spell']['name'] == '电击抓握', result.text
    assert not result.json().get('pending_reaction') and not result.json().get('reaction_prompt'), result.text
    await refresh(db_session, hero, combat)
    assert hero.hp_current == 88 and hero.spell_slots == {'1st': 3}
    assert combat.turn_order[combat.current_turn_index]['character_id'] == hero.id
    assert not grasp.sources(hero) and can_take_reaction(hero)  # Cleared on this actual start.


@pytest.mark.parametrize('defense', ['Hellish Rebuke', 'Absorb Elements'])
async def test_ready_hit_during_target_turn_waits_until_its_following_start(
        client, db_session, shield_battle, combat_server_dice, monkeypatch, defense):
    from services import ai_combat_agent
    from tests.ready_trigger_helpers import post_with_ready_release
    session, caster, combat, headers, _, ward = shield_battle
    ward.known_spells = [defense]
    combat.entity_positions = {**combat.entity_positions, ward.id: {'x': 7, 'y': 5}}
    await db_session.commit()
    url = f'/game/combat/{session.id}'
    declared = await client.post(url+'/ready-action', headers=headers, json={
        'entity_id': caster.id, 'action_type': 'spell', 'target_id': ward.id,
        'trigger': 'target_moves', 'spell_name': '电击抓握', 'spell_level': 0,
        'expected_turn_token': turn_token(combat)})
    assert declared.status_code == 200, declared.text
    async def end():
        await db_session.refresh(combat)
        result = await client.post(url+'/end-turn', headers=headers, json={
            'combat_id': combat.id, 'expected_turn_token': turn_token(combat), 'request_id': str(uuid4())})
        assert result.status_code == 200, result.text
        await refresh(db_session, session, caster, ward, combat)
    await end()
    release = turn_token(combat)
    combat_server_dice(d20=[15], damage=[3])
    move = {'entity_id': ward.id, 'to_x': 6, 'to_y': 5, 'combat_id': combat.id,
        'expected_turn_token': release, 'request_id': str(uuid4())}
    result = await post_with_ready_release(client, url, '/move', headers=headers, json=move)
    assert result.status_code == 200 and not result.json().get('pending_movement'), result.text
    await refresh(db_session, session, caster, ward, combat)
    saved = deepcopy(grasp.sources(ward)[0])
    assert saved['shocking_grasp_clock']['applied_turn_token'] == release
    assert ward.hp_current == 94 and not can_take_reaction(ward)
    assert ward.spell_slots == {'1st': 3}
    assert (await client.post(url+'/move', headers=headers, json=move)).status_code == 200
    decision = AsyncMock(return_value={'action_type': 'dodge', 'action_name': 'Dodge',
        'reason': 'target start witness', '_planned': True})
    monkeypatch.setattr(ai_combat_agent, 'get_ai_decision', decision)
    monkeypatch.setattr(ai_combat_agent, 'calc_difficulty', lambda _: 'normal')
    for _ in range(2):
        result = await client.post(url+'/ai-turn', headers=headers,
            json={'expected_turn_token': turn_token(combat)})
        assert result.status_code == 200, result.text
        await refresh(db_session, session, caster, ward, combat)
    assert grasp.sources(ward) == [saved]  # Caster's next start is not the target deadline.
    await end()
    assert not grasp.sources(ward) and can_take_reaction(ward)


async def test_http_exit_zero_and_reentry_keep_target_source_until_real_world_tick(
        client, db_session, spell_battle, combat_server_dice):
    from types import SimpleNamespace
    from sqlalchemy import select
    from models import CombatState
    from schemas.gameplay import WorldEntity
    from services.character_roster import CharacterRoster
    from services.game_combat_setup_service import init_combat
    from services.gameplay_domain import read_gameplay_state, write_gameplay_state
    from services.long_casting_clock_service import enter_combat_clock, world_tick
    from tests.integration.test_mending_executor import equip
    from tests.integration.test_long_casting_player import start as start_mending
    session, caster, combat, headers, body = spell_battle
    equip(caster)
    caster.cantrips = [*caster.cantrips, '电击抓握']
    original = {**session.game_state['enemies'][0], 'source_monster_id': 'grasp-original-npc'}
    witness = {'id': 'witness', 'name': 'Uninvolved turn witness', 'hp_current': 100,
               'derived': {'hp_max': 100, 'ac': 10}}
    state = read_gameplay_state(session)
    state.world.entities['grasp-original-npc'] = WorldEntity(id='grasp-original-npc',
        name='Target', kind='npc', state={'hp_current': 100})
    write_gameplay_state(session, state)
    session.game_state = {**session.game_state, 'enemies': [original, witness]}
    combat.turn_order = [{'character_id': 'witness', 'is_enemy': True},
        combat.turn_order[1], combat.turn_order[0]]
    combat.current_turn_index = 2
    combat.entity_positions = {**combat.entity_positions, 'witness': {'x': 1, 'y': 1}}
    body.update(spell_name='电击抓握', spell_level=0, expected_turn_token=turn_token(combat))
    enter_combat_clock(session, combat)
    await db_session.commit()
    combat_server_dice(d20=[15], damage=[3])
    url = f'/game/combat/{session.id}'
    prepared = await client.post(url+'/spell-roll', headers=headers, json=body)
    assert prepared.status_code == 200, prepared.text
    result = await client.post(url+'/spell-confirm', headers=headers,
        json={'pending_spell_id': prepared.json()['pending_spell_id']})
    assert result.status_code == 200, result.text
    await refresh(db_session, session, caster, combat)
    source = deepcopy(grasp.sources(session.game_state['enemies'][0])[0])
    ended = await client.post(url+'/end-turn', headers=headers, json={
        'combat_id': combat.id, 'expected_turn_token': turn_token(combat), 'request_id': str(uuid4())})
    assert ended.status_code == 200, ended.text
    await refresh(db_session, session, caster, combat)
    initial_tick = world_tick(session)
    assert combat.current_turn_index == 0 and combat.round_number == 2
    async def close(active):
        request = {'combat_id': active.id, 'request_id': str(uuid4())}
        result = await client.post(url+'/end', headers=headers, json=request)
        assert result.status_code == 200 and result.json()['combat_over'], result.text
        await refresh(db_session, session, caster)
        assert world_tick(session) == initial_tick
        assert (await client.post(url+'/end', headers=headers, json=request)).json() == result.json()
    await close(combat)
    saved = deepcopy(grasp.sources(session.game_state['enemies'][0])[0])
    assert saved['condition_instance_id'] == source['condition_instance_id']
    assert saved['shocking_grasp_clock']['world_expires_at_tick'] == initial_tick + 1
    module = SimpleNamespace(parsed_content={'monsters': [{
        'id': 'grasp-original-npc', 'name': 'Target', 'hp': 100, 'type': 'humanoid'}]})
    await init_combat(session=session, db=db_session, module=module,
        characters=await CharacterRoster(db_session, session).party(),
        initial_enemies=[{'name': 'Target', 'hp': 100}])
    await db_session.commit()
    await refresh(db_session, session, caster)
    renewed = await db_session.scalar(select(CombatState).where(CombatState.session_id == session.id))
    recipient = next(enemy for enemy in session.game_state['enemies'] if enemy['id'] == 'target')
    assert renewed.id != combat.id and grasp.sources(recipient) == [saved]
    public = await client.get(url, headers=headers)
    assert public.status_code == 200 and 'shocking_grasp_clock' not in public.text
    await close(renewed)
    _, elapsed = await start_mending(client, session, caster, headers)
    assert elapsed['credited_rounds'] == 1
    await refresh(db_session, session, caster)
    assert world_tick(session) == initial_tick + 1
    assert all(not grasp.sources(enemy) for enemy in session.game_state['enemies'])


@pytest.mark.parametrize('after_commit', [False, True])
async def test_ready_hit_source_and_damage_recover_once_at_commit_boundary(
        client, db_session, shield_battle, combat_server_dice, monkeypatch, after_commit):
    from services import state_revision_service as boundary
    session, caster, combat, headers, _, ward = shield_battle
    ward.known_spells = ['Absorb Elements']
    combat.entity_positions = {**combat.entity_positions, ward.id: {'x': 7, 'y': 5}}
    await db_session.commit()
    url = f'/game/combat/{session.id}'
    result = await client.post(url+'/ready-action', headers=headers, json={
        'entity_id': caster.id, 'action_type': 'spell', 'target_id': ward.id,
        'trigger': 'target_moves', 'spell_name': '电击抓握', 'spell_level': 0,
        'expected_turn_token': turn_token(combat)})
    assert result.status_code == 200, result.text
    await db_session.refresh(combat)
    result = await client.post(url+'/end-turn', headers=headers, json={
        'combat_id': combat.id, 'expected_turn_token': turn_token(combat), 'request_id': str(uuid4())})
    assert result.status_code == 200, result.text
    await db_session.refresh(combat)
    move = {'entity_id': ward.id, 'to_x': 6, 'to_y': 5, 'combat_id': combat.id,
        'expected_turn_token': turn_token(combat), 'request_id': str(uuid4())}
    result = await client.post(url+'/move', headers=headers, json=move)
    assert result.status_code == 200 and result.json()['pending_movement'], result.text
    snapshot = (await client.get(url, headers=headers)).json()
    prompt = snapshot['turn_states'][caster.id]['pending_ready_trigger']
    answer = {'character_id': prompt['reactor_character_id'], 'combat_id': prompt['combat_id'],
        'pending_reaction_id': prompt['pending_reaction_id'], 'target_id': prompt['target_id'],
        'reaction_type': prompt['options'][0]['type']}
    await refresh(db_session, session, caster, ward, combat)
    before = deepcopy((ward.hp_current, ward.class_resources, ward.spell_slots,
                       caster.spell_slots, combat.turn_states, session.game_state))
    original_commit = boundary.commit_revisioned
    async def fail(db, active_session, **kwargs):
        if db.sync_session.info.get(boundary.COMBAT_BATCH_KEY):
            return await original_commit(db, active_session, **kwargs)
        if after_commit:
            await original_commit(db, active_session, **kwargs)
        raise RuntimeError('Shocking Ready release commit fault')
    combat_server_dice(d20=[15], damage=[3])
    import services.spell_service as damage_module
    from services import combat_spell_prepare_service as attack_module
    damage_roll = Mock(wraps=damage_module.roll_dice)
    attack_roll = AsyncMock(wraps=attack_module.roll_spell_attack)
    monkeypatch.setattr(damage_module, 'roll_dice', damage_roll)
    monkeypatch.setattr(attack_module, 'roll_spell_attack', attack_roll)
    monkeypatch.setattr(boundary, 'commit_revisioned', fail)
    with pytest.raises(RuntimeError, match='Shocking Ready release commit fault'):
        await client.post(url+'/reaction', headers=headers, json=answer)
    monkeypatch.setattr(boundary, 'commit_revisioned', original_commit)
    await refresh(db_session, session, caster, ward, combat)
    if not after_commit:
        assert (ward.hp_current, ward.class_resources, ward.spell_slots,
                caster.spell_slots, combat.turn_states, session.game_state) == before
    committed_source = deepcopy(grasp.sources(ward)) if after_commit else None
    done = await client.post(url+'/reaction', headers=headers, json=answer)
    assert done.status_code == 200 and not done.json().get('pending_movement'), done.text
    assert (await client.post(url+'/reaction', headers=headers, json=answer)).json() == done.json()
    assert (await client.post(url+'/move', headers=headers, json=move)).status_code == 200
    await refresh(db_session, session, caster, ward, combat)
    assert ward.hp_current == 94 and ward.spell_slots == {'1st': 3}
    assert len(grasp.sources(ward)) == 1 and not can_take_reaction(ward)
    assert combat.turn_states[caster.id]['reaction_used']
    if committed_source is not None:
        assert grasp.sources(ward) == committed_source
    # Before-commit rollback has no persisted attack and may roll afresh; after
    # commit every original reaction and movement replay uses the saved result.
    assert attack_roll.await_count == (1 if after_commit else 2)
    assert damage_roll.call_count == (1 if after_commit else 2)
