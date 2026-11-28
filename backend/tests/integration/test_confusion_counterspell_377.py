"""Native Counterspell around player, AI, and Ready Confusion declarations."""
from copy import deepcopy

import pytest
from sqlalchemy import select

from models import GameLog
from services.character_control_service import set_character_control
from services.combat_turn_state_service import get_turn_state
from services.concentration_identity_service import concentration_expiration_tick
from services.gameplay_domain import read_gameplay_state
from services.long_casting_clock_service import world_tick
from tests.integration.test_ai_counterspell import counter_battle as ai_counter_battle, root as ai_root  # noqa: F401
from tests.integration.test_ai_spell_hit_shield import ai_shield_battle  # noqa: F401
from tests.integration.test_authoritative_combat_spells import spell_battle  # noqa: F401
from tests.integration.test_confusion_cast_375 import confusion_field  # noqa: F401
from tests.integration.test_burning_hands_147_acceptance import burning_battle, dice_spy, refresh  # noqa: F401
from tests.integration.test_ice_storm_152_acceptance import assert_public, ice_battle  # noqa: F401
from tests.integration.test_instant_counterspell import start
from tests.integration.test_long_casting_counterspell import choice, prompt, react
from tests.integration.test_ready_counterspell import command
from tests.integration.test_spell_hit_shield import shield_battle  # noqa: F401

pytestmark = pytest.mark.integration


def counter_enemy(enemy, level=4):
    enemy.update(known_spells=['Counterspell'], prepared_spells=['Counterspell'],
        spell_slots={f'{level}th': 2}, char_class='Wizard', level=9,
        derived={**enemy['derived'], 'spell_ability': 'int', 'ability_modifiers': {'int': 3}})


def d20_draws(rolls):
    return [entry.args for entry in rolls.call_args_list if entry.args == (1, 20)]


def assert_private_frames_hidden(result):
    assert_public(result)
    serialized = str(result)
    for key in ('expires_at_tick', '_concentration_instance', 'condition_sources', 'counter_resolution'):
        assert key not in serialized


@pytest.mark.parametrize('nested', [False, True])
async def test_player_counter_chain_preserves_original_area_payment_and_clock(
        client, db_session, confusion_field, combat_server_dice, monkeypatch, nested):
    session, caster, combat, headers, body = confusion_field
    level = 5 if nested else 4
    caster.known_spells = caster.prepared_spells = ['Confusion', 'Counterspell']
    caster.spell_slots = {'3rd': 2, '4th': 2, '5th': 2}
    caster.concentration = 'Bless'
    body['spell_level'] = level
    enemies = deepcopy(session.game_state['enemies'])
    counter_enemy(enemies[0], level)
    session.game_state = {**session.game_state, 'enemies': enemies}
    await db_session.commit()
    combat_server_dice(d20=[1, 1, 20])
    rolls = dice_spy(monkeypatch)
    first, route, root = await start(client, confusion_field, direct=not nested)
    assert first['pending_save'] and not d20_draws(rolls), first
    assert_private_frames_hidden(first)
    await refresh(db_session, session, caster, combat)
    assert caster.spell_slots[f'{level}th'] == 1 and get_turn_state(combat, caster.id)['action_used']
    assert session.game_state['enemies'][0]['spell_slots'] == {f'{level}th': 1}
    assert not any('confused' in actor.get('conditions', []) for actor in session.game_state['enemies'])
    expiry = concentration_expiration_tick(caster)
    original_dc = caster.derived['spell_save_dc']
    assert expiry == world_tick(session) + 10
    caster.derived = {**caster.derived, 'spell_save_dc': 99}
    await db_session.commit()
    pending = await prompt(client, session, caster, headers)
    answer = choice(caster, combat, pending, 'counterspell' if nested else 'decline',
        **({'spell_slot_level': 5} if nested else {}))
    final = await react(client, session, headers, answer)
    assert_private_frames_hidden(final)
    assert not final.get('pending_save'), final
    url = f'/game/combat/{session.id}'
    replay = await client.post(url + route, headers=headers, json=root)
    assert replay.status_code == 200 and not replay.json().get('pending_save'), replay.text
    assert replay.json()['target_results'] == final['target_results']
    assert await react(client, session, headers, answer) == final
    await refresh(db_session, session, caster, combat)
    assert not read_gameplay_state(session).adjudication.instant_counter_windows
    if nested:
        assert [(row['target_id'], row['save']['dc'], row['save']['d20']) for row in final['target_results']] == [
            ('target', original_dc, 1), ('upcast', original_dc, 1), ('above', original_dc, 20)]
        assert len(d20_draws(rolls)) == 3
        assert concentration_expiration_tick(caster) == expiry and caster.spell_slots['5th'] == 0
        assert get_turn_state(combat, caster.id)['reaction_used']
    else:
        assert not final['target_results'] and not d20_draws(rolls)
        assert final['dice_result']['counterspelled']
        assert caster.concentration is None and concentration_expiration_tick(caster) is None
        assert caster.spell_slots['4th'] == 1 and not get_turn_state(combat, caster.id)['reaction_used']


@pytest.mark.parametrize('nested', [False, True])
async def test_ai_counter_chain_does_not_repick_targets_or_repay(
        client, db_session, ai_counter_battle, combat_server_dice, monkeypatch, nested):
    session, combat, headers, ward, decision = ai_counter_battle
    wizard_id = next(row['character_id'] for row in combat.turn_order if row['character_id'] not in ('target', ward.id))
    caster = deepcopy(session.game_state['enemies'][0])
    caster.update(known_spells=['Confusion', *(['Counterspell'] if nested else [])], char_class='Wizard',
        level=9, equipment={'gear': ['Component Pouch']},
        prepared_spells=['Confusion', *(['Counterspell'] if nested else [])],
        spell_slots={'4th': 2}, derived={**caster['derived'], 'spell_save_dc': 16, 'spell_ability': 'int'})
    session.game_state = {**session.game_state, 'enemies': [caster]}
    ward.known_spells = ward.prepared_spells = ['Counterspell']
    combat.entity_positions = {'target': {'x': 2, 'y': 5}, ward.id: {'x': 5, 'y': 5},
        wizard_id: {'x': 6, 'y': 5}}
    decision.return_value.update(action_name='Confusion', spell_level=4)
    await db_session.commit()
    combat_server_dice(d20=[20, 1])
    rolls = dice_spy(monkeypatch)
    url = f'/game/combat/{session.id}'
    root = ai_root(combat)
    waiting = await client.post(url + '/ai-turn', headers=headers, json=root)
    assert waiting.status_code == 200 and waiting.json()['pending_save'], waiting.text
    assert_private_frames_hidden(waiting.json())
    await refresh(db_session, session, ward, combat)
    original = deepcopy(session.game_state['enemies'][0])
    assert original['spell_slots'] == {'4th': 1} and get_turn_state(combat, 'target')['action_used']
    assert not d20_draws(rolls)
    expiry = concentration_expiration_tick(original)
    assert expiry == world_tick(session) + 10
    original['derived'] = {**original['derived'], 'spell_save_dc': 98}
    session.game_state = {**session.game_state, 'enemies': [original]}
    await db_session.commit()
    answer = choice(ward, combat, await prompt(client, session, ward, headers), spell_slot_level=4)
    final = await react(client, session, headers, answer)
    assert_private_frames_hidden(final)
    assert not final.get('pending_save'), final
    replay = await client.post(url + '/ai-turn', headers=headers, json=root)
    assert replay.status_code == 200 and not replay.json().get('pending_save'), replay.text
    assert replay.json()['target_results'] == final['target_results']
    assert await react(client, session, headers, answer) == final
    await refresh(db_session, session, ward, combat)
    enemy = session.game_state['enemies'][0]
    assert ward.spell_slots['4th'] == 0 and decision.await_count == 1
    assert not read_gameplay_state(session).adjudication.instant_counter_windows
    if nested:
        assert [(row['target_id'], row['save']['dc']) for row in final['target_results']] == [(wizard_id, 16), (ward.id, 16)], final
        assert len(d20_draws(rolls)) == 2 and enemy['spell_slots'] == {'4th': 0}
        assert concentration_expiration_tick(enemy) == expiry
    else:
        assert not final['target_results'] and not d20_draws(rolls)
        assert final['dice_result']['dice']['counterspelled']
        assert enemy['concentration'] is None and concentration_expiration_tick(enemy) is None
        assert enemy['spell_slots'] == {'4th': 1}


@pytest.mark.parametrize('nested', [False, True])
async def test_ready_counter_chain_resolves_before_release_clock_and_saves(
        client, db_session, ice_battle, combat_turn_intent, combat_server_dice, monkeypatch, nested):
    session, caster, combat, headers, _, mover = ice_battle
    caster.known_spells = caster.prepared_spells = ['Confusion']
    caster.equipment = {'gear': ['Component Pouch']}
    caster.concentration = 'Bless'
    mover.level, mover.char_class = 9, 'Wizard'
    mover.known_spells = mover.prepared_spells = ['Counterspell']
    mover.spell_slots = {'4th': 1}
    set_character_control(session, mover, user_id=session.user_id)
    enemies = deepcopy(session.game_state['enemies'])
    counter_enemy(enemies[0])
    session.game_state = {**session.game_state, 'enemies': enemies}
    combat.entity_positions = {caster.id: {'x': 3, 'y': 5}, mover.id: {'x': 3, 'y': 8},
        'target': {'x': 10, 'y': 5}, 'keepalive': {'x': 19, 'y': 10}}
    hero_turn, mover_turn, npc_turn, keepalive = combat.turn_order
    combat.turn_order = [npc_turn, hero_turn, mover_turn, keepalive]
    combat.current_turn_index = 1
    await db_session.commit()
    combat_server_dice(d20=[1])
    rolls = dice_spy(monkeypatch)
    url = f'/game/combat/{session.id}'
    root = command(caster, combat, spell_name='Confusion', spell_level=4, aoe_center='10_5',
        target_id=mover.id, trigger='target_moves', trigger_match='any_movement',
        **await combat_turn_intent(session.id))
    waiting = await client.post(url + '/ready-action', headers=headers, json=root)
    assert waiting.status_code == 200 and waiting.json()['pending_save'], waiting.text
    assert not waiting.json()['ready_action'] and not d20_draws(rolls)
    await refresh(db_session, session, caster, combat)
    assert caster.concentration.startswith('准备法术:') and concentration_expiration_tick(caster) is None
    assert caster.spell_slots['4th'] == 1 and get_turn_state(combat, caster.id)['action_used']
    original_dc = caster.derived['spell_save_dc']
    caster.derived = {**caster.derived, 'spell_save_dc': 99}
    await db_session.commit()
    pending = await prompt(client, session, mover, headers)
    assert pending['caster_id'] == 'target'
    answer = choice(mover, combat, pending, 'counterspell' if nested else 'decline', **({'spell_slot_level': 4} if nested else {}))
    declared = await react(client, session, headers, answer)
    assert_private_frames_hidden(declared)
    assert not declared.get('pending_save') and bool(declared['ready_action']) is nested, declared
    replay = await client.post(url + '/ready-action', headers=headers, json=root)
    assert replay.status_code == 200 and replay.json()['ready_action'] == declared['ready_action'], replay.text
    assert await react(client, session, headers, answer) == declared
    await refresh(db_session, session, caster, mover, combat)
    assert concentration_expiration_tick(caster) is None and not d20_draws(rolls)
    assert caster.spell_slots['4th'] == 1 and mover.spell_slots['4th'] == int(not nested)
    assert not read_gameplay_state(session).adjudication.instant_counter_windows
    if not nested:
        assert caster.concentration is None and declared['dice_result']['counterspelled']
        return
    assert not get_turn_state(combat, caster.id).get('reaction_used')
    ended = await client.post(url + '/end-turn', headers=headers, json=await combat_turn_intent(session.id))
    assert ended.status_code == 200, ended.text
    movement = {'entity_id': mover.id, 'to_x': 4, 'to_y': 8, **await combat_turn_intent(session.id)}
    moving = await client.post(url + '/move', headers=headers, json=movement)
    assert moving.status_code == 200 and moving.json()['pending_movement'], moving.text
    current = await client.get(url, headers=headers)
    ready = current.json()['turn_states'][caster.id]['pending_ready_trigger']
    release = {'character_id': caster.id, 'combat_id': combat.id, 'reaction_type': 'ready_spell',
        'target_id': mover.id, 'pending_reaction_id': ready['pending_reaction_id']}
    released = await react(client, session, headers, release)
    assert not (released.get('pending_movement') or released.get('pending_save')), released
    original = await client.post(url + '/move', headers=headers, json=movement)
    assert original.status_code == 200, original.text
    outcome, = original.json()['ready_action_results']
    row, = outcome['target_results']
    assert row['target_id'] == 'target' and row['save']['dc'] == original_dc
    assert await react(client, session, headers, release) == released and len(d20_draws(rolls)) == 1
    await refresh(db_session, session, caster, mover, combat)
    assert concentration_expiration_tick(caster) == world_tick(session) + 10
    assert 'confused' not in mover.conditions and 'confused' in session.game_state['enemies'][0]['conditions']
    assert caster.spell_slots['4th'] == 1 and get_turn_state(combat, caster.id)['reaction_used']
    assert not read_gameplay_state(session).adjudication.instant_counter_windows


@pytest.mark.parametrize('fault', ['none', 'before_commit', 'after_commit'])
async def test_low_ring_counter_then_indomitable_replays_original_confusion_save(
        client, db_session, ice_battle, combat_server_dice, monkeypatch, fault):
    from services import combat_spell_save_decision_service as decisions

    session, caster, combat, headers, body, defender = ice_battle
    caster.known_spells = caster.prepared_spells = ['Confusion', 'Counterspell']
    caster.spell_slots = {'3rd': 1, '4th': 2, '5th': 1}
    caster.equipment = {'gear': ['Component Pouch']}
    defender.level, defender.char_class = 13, 'Fighter'
    defender.class_resources = {'indomitable_remaining': 1}
    set_character_control(session, defender, user_id=session.user_id)
    enemies = deepcopy(session.game_state['enemies'])
    counter_enemy(enemies[0])
    session.game_state = {**session.game_state, 'enemies': enemies}
    combat.entity_positions = {caster.id: {'x': 3, 'y': 5}, defender.id: {'x': 10, 'y': 5},
        'target': {'x': 11, 'y': 5}, 'keepalive': {'x': 19, 'y': 10}}
    body.update(spell_name='Confusion', aoe_center='10_5', spell_level=4)
    await db_session.commit()
    combat_server_dice(d20=[20, 1, 20, 1, 20, 1])
    rolls = dice_spy(monkeypatch)
    battle = session, caster, combat, headers, body
    waiting, route, root = await start(client, battle)
    assert waiting['pending_save'] and not d20_draws(rolls), waiting
    counter = await prompt(client, session, caster, headers)
    assert 'DC 14' in next(row['effect'] for row in counter['options'] if row['spell_slot_level'] == 3)
    answer = choice(caster, combat, counter, spell_slot_level=3)
    save_wait = await react(client, session, headers, answer)
    assert save_wait['pending_save'] and len(d20_draws(rolls)) == 2, save_wait
    assert_private_frames_hidden(save_wait)
    url = f'/game/combat/{session.id}'
    snapshot = await client.get(url, headers=headers)
    assert snapshot.status_code == 200, snapshot.text
    save_prompt = snapshot.json()['turn_states'][defender.id]['pending_indomitable']
    final_req = {'character_id': defender.id, 'reaction_type': 'indomitable', 'combat_id': combat.id,
        'pending_reaction_id': save_prompt['pending_reaction_id']}
    real_commit = decisions.commit_revisioned

    async def interrupted_commit(db, session, **kwargs):
        if fault == 'after_commit':
            await real_commit(db, session, **kwargs)
        else:
            await db.rollback()
        raise RuntimeError('injected save response interruption')

    if fault != 'none':
        with monkeypatch.context() as patch:
            patch.setattr(decisions, 'commit_revisioned', interrupted_commit)
            with pytest.raises(RuntimeError, match='injected save response interruption'):
                await client.post(url + '/reaction', headers=headers, json=final_req)
        await refresh(db_session, session, caster, defender, combat)
        assert caster.spell_slots == {'3rd': 0, '4th': 1, '5th': 1}
        assert defender.class_resources['indomitable_remaining'] == int(fault == 'before_commit')
        affected = session.game_state['enemies'][0].get('conditions', [])
        assert ('confused' in affected) is (fault == 'after_commit')

    final = await react(client, session, headers, final_req)
    expected_rolls = 6 if fault == 'before_commit' else 4
    assert not final['pending_save'] and len(d20_draws(rolls)) == expected_rolls, final
    assert_private_frames_hidden(final)
    assert [(row['target_id'], row['save']['ability'], row['save']['success'])
        for row in final['target_results']] == [(defender.id, 'wis', True), ('target', 'wis', False)]
    saved = next(row['save'] for row in final['target_results'] if row['target_id'] == defender.id)
    assert saved['indomitable']
    for replay in (await react(client, session, headers, answer), await react(client, session, headers, final_req)):
        assert not replay['pending_save'] and replay['target_results'] == final['target_results']
    original = await client.post(url + route, headers=headers, json=root)
    assert original.status_code == 200 and original.json()['target_results'] == final['target_results']
    assert len(d20_draws(rolls)) == expected_rolls
    await refresh(db_session, session, caster, defender, combat)
    assert defender.class_resources['indomitable_remaining'] == 0
    assert 'confused' not in defender.conditions and 'confused' in session.game_state['enemies'][0]['conditions']
    assert caster.spell_slots == {'3rd': 0, '4th': 1, '5th': 1}
    assert concentration_expiration_tick(caster) == world_tick(session) + 10
    logs = (await db_session.scalars(select(GameLog).where(GameLog.session_id == session.id))).all()
    spell_checks = [event for row in logs if (row.dice_result or {}).get('type') == 'instant_counterspell'
        for event in row.dice_result.get('events', [])
        if event.get('kind') == 'resolved' and event.get('caster_id') == caster.id]
    check, = spell_checks
    assert check['success'] and check['dc'] == 14


async def test_existing_enemy_ready_releases_without_a_second_counterspell_window(
        client, db_session, ice_battle, combat_turn_intent, combat_server_dice, monkeypatch):
    from services.combat_area_cast_service import capture_area_cast
    from services.combat_ready_action_service import build_ready_spell_payload
    from services.combat_ready_spell_concentration_service import build_ready_spell_concentration_name
    from services.spell_service import spell_service

    session, defender, combat, headers, _, mover = ice_battle
    defender.known_spells = defender.prepared_spells = ['Counterspell']
    defender.spell_slots = {'4th': 2}
    enemies = deepcopy(session.game_state['enemies'])
    enemy = enemies[0]
    original = {'hp_max': 100, 'ac': 10, 'spell_save_dc': 16, 'spell_ability': 'int'}
    enemy.update(level=9, spell_slots={'4th': 1}, known_spells=['Confusion'],
        derived=original, concentration=build_ready_spell_concentration_name('Confusion'))
    held = build_ready_spell_payload(actor_id='target', actor_name=enemy['name'],
        target_id=mover.id, target_name=mover.name, spell_name='Confusion', spell_level=4,
        trigger_match='any_movement', slot_already_consumed=True, slot_key='4th', slots_remaining=1)
    held.update(area_spell_policy=1, aoe_center='10_5',
        area_cast_snapshot=capture_area_cast(enemy, spell_service.get('混乱术'), 4, original))
    enemy['derived'] = {**original, 'spell_save_dc': 99}
    enemy['known_spells'] = []
    session.game_state = {**session.game_state, 'enemies': enemies}
    combat.entity_positions = {'target': {'x': 2, 'y': 5}, defender.id: {'x': 10, 'y': 5},
        mover.id: {'x': 15, 'y': 5}, 'keepalive': {'x': 19, 'y': 10}}
    combat.turn_states = {'target': {'action_used': True, 'ready_action': held}}
    combat.current_turn_index = 1
    await db_session.commit()
    combat_server_dice(d20=[1])
    rolls = dice_spy(monkeypatch)
    url = f'/game/combat/{session.id}'
    movement = {'entity_id': mover.id, 'to_x': 16, 'to_y': 5, **await combat_turn_intent(session.id)}
    response = await client.post(url + '/move', headers=headers, json=movement)
    assert response.status_code == 200, response.text
    result = response.json()
    assert_private_frames_hidden(result)
    assert not (result.get('pending_movement') or result.get('pending_save')), result
    outcome, = result['ready_action_results']
    assert outcome['applied'], outcome
    row, = outcome['target_results']
    assert row['target_id'] == defender.id and row['save']['dc'] == 16 and not row['save']['success']
    assert (await client.post(url + '/move', headers=headers, json=movement)).json() == result
    assert len(d20_draws(rolls)) == 1
    await refresh(db_session, session, defender, mover, combat)
    assert defender.spell_slots == {'4th': 2} and 'confused' in defender.conditions
    assert 'confused' not in mover.conditions and combat.entity_positions[mover.id] == {'x': 16, 'y': 5}
    enemy = session.game_state['enemies'][0]
    assert enemy['spell_slots'] == {'4th': 1} and concentration_expiration_tick(enemy) == world_tick(session) + 10
    assert get_turn_state(combat, 'target')['reaction_used'] and not get_turn_state(combat, 'target').get('ready_action')
    assert not read_gameplay_state(session).adjudication.instant_counter_windows
