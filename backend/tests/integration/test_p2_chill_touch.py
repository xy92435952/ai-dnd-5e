"""Actual Chill Touch casts own healing denial and split source-turn expiry."""
from copy import deepcopy
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest

from services import combat_chill_touch_service as chill
from services.combat_death_save_service import turn_token
from services.dnd_rules import apply_character_healing, can_receive_ordinary_healing, calc_derived
from tests.integration.test_authoritative_combat_spells import spell_battle  # noqa: F401
from tests.integration.test_spell_hit_shield import shield_battle  # noqa: F401

pytestmark = pytest.mark.integration


async def refresh(db, *rows):
    for row in rows:
        await db.refresh(row)


async def cast(client, db, battle, *, target_id='target'):
    session, caster, combat, headers, original = battle[:5]
    caster.cantrips = list(dict.fromkeys([*(caster.cantrips or []), '冰刃']))
    caster.known_spells = ['冰刃']
    caster.level = 5
    caster.derived = calc_derived('Wizard', 5, caster.ability_scores)
    caster.char_class, caster.subclass = 'Wizard', None
    combat.entity_positions = {**combat.entity_positions, caster.id: {'x': 5, 'y': 5},
        target_id: {'x': 8, 'y': 5}}
    await db.commit()
    url = f'/game/combat/{session.id}'
    prepared = await client.post(url+'/spell-roll', headers=headers, json={
        **original, 'spell_name': '冰刃', 'spell_level': 0, 'target_ids': [target_id]})
    assert prepared.status_code == 200, prepared.text
    request = {'pending_spell_id': prepared.json()['pending_spell_id']}
    result = await client.post(url+'/spell-confirm', headers=headers, json=request)
    assert result.status_code == 200, result.text
    return url, request, result


@pytest.mark.parametrize('hit,immune', [(True, False), (False, False), (True, True)])
async def test_chill_actual_hit_owns_one_replay_safe_source_even_at_zero_damage(
        client, db_session, spell_battle, combat_server_dice, hit, immune):
    session, caster, combat, headers, _ = spell_battle
    enemy = {**session.game_state['enemies'][0], 'creature_type': 'undead',
        'immunities': ['necrotic'] if immune else []}
    session.game_state = {**session.game_state, 'enemies': [enemy]}
    combat_server_dice(d20=[15 if hit else 1], damage=[3])
    url, request, result = await cast(client, db_session, spell_battle)
    await refresh(db_session, session, caster, combat)
    enemy = session.game_state['enemies'][0]
    assert enemy['hp_current'] == (94 if hit and not immune else 100)
    assert chill.healing_blocked(enemy) is hit
    assert chill.undead_attack_disadvantage(enemy, caster.id) is hit
    assert not chill.undead_attack_disadvantage(enemy, 'unrelated')
    assert len(chill.sources(enemy)) == int(hit)
    before = deepcopy((session.game_state, caster.spell_slots, combat.turn_states, session.combat_revision))
    assert (await client.post(url+'/spell-confirm', headers=headers, json=request)).json() == result.json()
    snapshot = await client.get(url, headers=headers)
    assert snapshot.status_code == 200
    assert 'chill_touch_clock' not in snapshot.text and 'condition_sources' not in snapshot.text
    for row in chill.sources(enemy):
        assert row['condition_instance_id'] not in snapshot.text
    await refresh(db_session, session, caster, combat)
    assert before == (session.game_state, caster.spell_slots, combat.turn_states, session.combat_revision)


async def test_chill_blocks_actual_healing_and_cannot_revive_zero_hp_target(
        client, db_session, shield_battle, combat_server_dice):
    session, caster, combat, _, _, ward = shield_battle
    ward.known_spells = []
    ward.hp_current = 6
    await db_session.commit()
    combat_server_dice(d20=[15], damage=[3])
    await cast(client, db_session, shield_battle, target_id=ward.id)
    await refresh(db_session, ward)
    assert ward.hp_current == 0 and chill.healing_blocked(ward)
    assert not can_receive_ordinary_healing(ward)
    before = deepcopy((ward.hp_current, ward.death_saves, ward.conditions))
    apply_character_healing(ward, 10)
    assert (ward.hp_current, ward.death_saves, ward.conditions) == before


async def test_actual_caster_start_ends_healing_but_undead_tail_waits_for_end(
        client, db_session, spell_battle, combat_server_dice, monkeypatch):
    from services import ai_combat_agent
    from services.combat_condition_service import get_attack_modifier_sources
    session, caster, combat, headers, _ = spell_battle
    caster.hp_current = 100
    enemy = {**session.game_state['enemies'][0], 'creature_type': 'undead'}
    session.game_state = {**session.game_state, 'enemies': [enemy]}
    combat_server_dice(d20=[15], damage=[3])
    url, _, _ = await cast(client, db_session, spell_battle)
    await refresh(db_session, combat)
    ended = await client.post(url+'/end-turn', headers=headers, json={
        'combat_id': combat.id, 'expected_turn_token': turn_token(combat), 'request_id': str(uuid4())})
    assert ended.status_code == 200, ended.text
    decision = AsyncMock(return_value={'action_type': 'attack', 'action_name': 'Attack',
        'target_id': caster.id, '_planned': True, 'reason': 'original caster only'})
    monkeypatch.setattr(ai_combat_agent, 'get_ai_decision', decision)
    monkeypatch.setattr(ai_combat_agent, 'calc_difficulty', lambda _: 'normal')
    combat_server_dice(d20=[20, 1], damage=[3])
    await refresh(db_session, combat)
    attacked = await client.post(url+'/ai-turn', headers=headers,
        json={'expected_turn_token': turn_token(combat)})
    assert attacked.status_code == 200, attacked.text
    await refresh(db_session, session, caster, combat)
    assert caster.hp_current == 100, attacked.text
    enemy = session.game_state['enemies'][0]
    assert combat.turn_order[combat.current_turn_index]['character_id'] == caster.id
    assert not chill.healing_blocked(enemy)
    assert chill.undead_attack_disadvantage(enemy, caster.id)
    assert get_attack_modifier_sources([], enemy, target_id=caster.id)[1]
    assert not get_attack_modifier_sources([], enemy, target_id='unrelated')[1]
    ended = await client.post(url+'/end-turn', headers=headers, json={
        'combat_id': combat.id, 'expected_turn_token': turn_token(combat), 'request_id': str(uuid4())})
    assert ended.status_code == 200, ended.text
    await refresh(db_session, session)
    assert not chill.sources(session.game_state['enemies'][0])


async def test_enemy_ai_chill_real_spell_keeps_effect_until_original_enemy_start(
        client, db_session, spell_battle, combat_server_dice, monkeypatch):
    from services import ai_combat_agent
    session, hero, combat, headers, _ = spell_battle
    hero.hp_current = 100
    hero.derived = {**hero.derived, 'hp_max': 100}
    hero.known_spells = hero.cantrips = []
    enemy = {**session.game_state['enemies'][0], 'level': 5, 'known_spells': ['冰刃'],
        'spell_slots': {}, 'conditions': [],
        'derived': {'hp_max': 100, 'ac': 10, 'spell_attack_bonus': 6, 'spell_save_dc': 14}}
    session.game_state = {**session.game_state, 'enemies': [enemy]}
    combat.current_turn_index = 1
    combat.entity_positions = {hero.id: {'x': 5, 'y': 5}, 'target': {'x': 8, 'y': 5}}
    await db_session.commit()
    decision = AsyncMock(return_value={'action_type': 'spell', 'action_name': '冰刃',
        'target_id': hero.id, '_planned': True, 'reason': 'Chill source clock'})
    monkeypatch.setattr(ai_combat_agent, 'get_ai_decision', decision)
    monkeypatch.setattr(ai_combat_agent, 'calc_difficulty', lambda _: 'normal')
    combat_server_dice(d20=[15], damage=[3])
    url = f'/game/combat/{session.id}'
    result = await client.post(url+'/ai-turn', headers=headers,
        json={'expected_turn_token': turn_token(combat)})
    assert result.status_code == 200, result.text
    assert result.json()['dice_result']['spell']['name'] == '冰刃', result.text
    await refresh(db_session, session, hero, combat)
    assert hero.hp_current == 94 and chill.healing_blocked(hero)
    assert chill.sources(hero)[0]['caster_id'] == 'target'
    ended = await client.post(url+'/end-turn', headers=headers, json={
        'combat_id': combat.id, 'expected_turn_token': turn_token(combat), 'request_id': str(uuid4())})
    assert ended.status_code == 200, ended.text
    await refresh(db_session, hero)
    assert not chill.healing_blocked(hero) and not chill.sources(hero)


async def test_ready_chill_clock_begins_on_release_and_ends_at_original_caster_events(
        client, db_session, shield_battle, combat_server_dice, monkeypatch):
    from services import ai_combat_agent
    from tests.ready_trigger_helpers import post_with_ready_release
    session, caster, combat, headers, _, ward = shield_battle
    caster.cantrips = ['冰刃']
    ward.known_spells, ward.race = [], 'Undead'
    combat.entity_positions = {**combat.entity_positions, ward.id: {'x': 8, 'y': 5}}
    await db_session.commit()
    url = f'/game/combat/{session.id}'
    declaration_token = turn_token(combat)
    declared = await client.post(url+'/ready-action', headers=headers, json={
        'entity_id': caster.id, 'action_type': 'spell', 'target_id': ward.id,
        'trigger': 'target_moves', 'spell_name': '冰刃', 'spell_level': 0,
        'expected_turn_token': declaration_token})
    assert declared.status_code == 200, declared.text
    assert not chill.sources(ward)

    async def end():
        await db_session.refresh(combat)
        result = await client.post(url+'/end-turn', headers=headers, json={
            'combat_id': combat.id, 'expected_turn_token': turn_token(combat), 'request_id': str(uuid4())})
        assert result.status_code == 200, result.text
        await refresh(db_session, session, caster, ward, combat)

    await end()
    release_token = turn_token(combat)
    combat_server_dice(d20=[15], damage=[3])
    move = {'entity_id': ward.id, 'to_x': 7, 'to_y': 5, 'combat_id': combat.id,
        'expected_turn_token': release_token, 'request_id': str(uuid4())}
    result = await post_with_ready_release(client, url, '/move', headers=headers, json=move)
    assert result.status_code == 200 and not result.json().get('pending_movement'), result.text
    await refresh(db_session, session, caster, ward, combat)
    row = deepcopy(chill.sources(ward)[0])
    assert row['chill_touch_clock']['applied_turn_token'] == release_token != declaration_token
    assert ward.hp_current == 94 and chill.healing_blocked(ward)
    assert chill.undead_attack_disadvantage(ward, caster.id)
    assert combat.turn_states[caster.id]['reaction_used']
    replay = await client.post(url+'/move', headers=headers, json=move)
    assert replay.status_code == 200
    await db_session.refresh(ward)
    assert chill.sources(ward) == [row] and ward.hp_current == 94
    decision = AsyncMock(return_value={'action_type': 'dodge', 'action_name': 'Dodge',
        'reason': 'clock witness', '_planned': True})
    monkeypatch.setattr(ai_combat_agent, 'get_ai_decision', decision)
    monkeypatch.setattr(ai_combat_agent, 'calc_difficulty', lambda _: 'normal')
    # The companion is AI-controlled; its current driver must use the AI route.
    advanced = await client.post(url+'/ai-turn', headers=headers,
        json={'expected_turn_token': turn_token(combat)})
    assert advanced.status_code == 200, advanced.text
    await refresh(db_session, session, caster, ward, combat)
    assert chill.healing_blocked(ward)  # Target's own end is not the deadline.
    advanced = await client.post(url+'/ai-turn', headers=headers,
        json={'expected_turn_token': turn_token(combat)})
    assert advanced.status_code == 200, advanced.text
    await refresh(db_session, session, caster, ward, combat)
    assert not chill.healing_blocked(ward) and chill.undead_attack_disadvantage(ward, caster.id)
    await end()
    assert not chill.sources(ward)


async def test_chill_http_exit_reentry_and_real_world_action_do_not_restart_deadline(
        client, db_session, spell_battle, combat_server_dice):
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
    enemy = {**session.game_state['enemies'][0], 'creature_type': 'undead',
        'source_monster_id': 'chill-original-npc', 'immunities': ['necrotic']}
    state = read_gameplay_state(session)
    state.world.entities['chill-original-npc'] = WorldEntity(id='chill-original-npc',
        name='Target', kind='npc', state={'hp_current': 100})
    write_gameplay_state(session, state)
    session.game_state = {**session.game_state, 'enemies': [enemy]}
    combat.turn_order = list(reversed(combat.turn_order))
    combat.current_turn_index = 1  # Real cast last, then wrap to untouched round.
    body['expected_turn_token'] = turn_token(combat)
    enter_combat_clock(session, combat)
    combat_server_dice(d20=[15], damage=[3])
    url, _, _ = await cast(client, db_session, spell_battle)
    await refresh(db_session, session, caster, combat)
    original = deepcopy(chill.sources(session.game_state['enemies'][0])[0])
    advanced = await client.post(url+'/end-turn', headers=headers, json={
        'combat_id': combat.id, 'expected_turn_token': turn_token(combat), 'request_id': str(uuid4())})
    assert advanced.status_code == 200, advanced.text
    await refresh(db_session, session, caster, combat)
    initial_tick = world_tick(session)
    assert combat.current_turn_index == 0 and combat.round_number == 2

    async def close(active):
        request = {'combat_id': active.id, 'request_id': str(uuid4())}
        result = await client.post(url+'/end', headers=headers, json=request)
        assert result.status_code == 200 and result.json()['combat_over'], result.text
        await refresh(db_session, session, caster)
        assert world_tick(session) == initial_tick
        return request, result

    request, ended = await close(combat)
    saved = deepcopy(chill.sources(session.game_state['enemies'][0])[0])
    assert saved['condition_instance_id'] == original['condition_instance_id']
    assert saved['chill_touch_clock']['world_expires_at_tick'] == initial_tick + 1
    before = deepcopy(session.game_state)
    assert (await client.post(url+'/end', headers=headers, json=request)).json() == ended.json()
    await db_session.refresh(session)
    assert session.game_state == before
    # Production encounter coordinator, not an HTTP encounter-generation claim.
    module = SimpleNamespace(parsed_content={'monsters': [{
        'id': 'chill-original-npc', 'name': 'Target', 'hp': 100, 'type': 'undead'}]})
    await init_combat(session=session, db=db_session, module=module,
        characters=await CharacterRoster(db_session, session).party(),
        initial_enemies=[{'name': 'Target', 'hp': 100}])
    await db_session.commit()
    await refresh(db_session, session, caster)
    renewed = await db_session.scalar(select(CombatState).where(CombatState.session_id == session.id))
    assert renewed.id != combat.id and world_tick(session) == initial_tick
    recipient = next(e for e in session.game_state['enemies'] if e['id'] == 'target')
    assert chill.sources(recipient) == [saved]
    public = await client.get(url, headers=headers)
    assert public.status_code == 200 and 'chill_touch_clock' not in public.text
    await close(renewed)
    _, elapsed = await start_mending(client, session, caster, headers)
    assert elapsed['credited_rounds'] == 1
    await refresh(db_session, session, caster)
    assert world_tick(session) == initial_tick + 1
    assert all(not chill.sources(e) for e in session.game_state['enemies'])
