"""Exercise Sleep across paid player, AI, and Ready Counterspell frames."""
from copy import deepcopy

import pytest

from models import Character
from services.character_control_service import set_character_control
from services.combat_turn_state_service import get_turn_state
from services.gameplay_domain import read_gameplay_state
from tests.integration.test_ai_counterspell import counter_battle as ai_battle, root as ai_root  # noqa: F401
from tests.integration.test_ai_spell_hit_shield import ai_shield_battle  # noqa: F401
from tests.integration.test_authoritative_combat_spells import spell_battle  # noqa: F401
from tests.integration.test_burning_hands_147_acceptance import burning_battle, dice_spy, refresh  # noqa: F401
from tests.integration.test_ice_storm_152_acceptance import assert_public, ice_battle  # noqa: F401
from tests.integration.test_instant_counterspell import counter_battle as direct_battle, start  # noqa: F401
from tests.integration.test_long_casting_counterspell import choice, prompt, react
from tests.integration.test_ready_counterspell import command
from tests.integration.test_sleep_geometry import post
from tests.integration.test_spell_hit_shield import shield_battle  # noqa: F401


pytestmark = pytest.mark.integration


def draws(spy, faces):
    return [call.args for call in spy.call_args_list if call.args == (1, faces)]


def sleep_level(entity):
    saved = entity.get('condition_durations') if isinstance(entity, dict) else entity.condition_durations
    return ((saved or {}).get('magical_sleep') or {}).get('spell_level')


def protect(response):
    assert_public(response)
    for field in ('_sleep_center', '_slow_area_aim', 'counter_resolution'):
        assert field not in str(response)


@pytest.mark.parametrize('direct, nested', [(False, False), (False, True), (True, False), (True, True)])
async def test_player_sleep_keeps_original_ring_and_rolls_once_after_counterspell(
        client, db_session, direct_battle, combat_server_dice, monkeypatch, direct, nested):
    session, caster, combat, headers, body = direct_battle
    caster.level = 9
    caster.known_spells = caster.prepared_spells = ['Sleep', 'Counterspell']
    caster.spell_slots = {'1st': 2, '5th': 2}
    enemies = deepcopy(session.game_state['enemies'])
    enemies[0].update(hp_current=35, level=9, spell_slots={'5th': 2})
    session.game_state = {**session.game_state, 'enemies': enemies}
    combat.entity_positions = {caster.id:{'x': 2, 'y': 5}, 'target': {'x': 8, 'y': 5, 'z': 30}}
    body.update(spell_name='Sleep', spell_level=5, aoe_center='8_5_10')
    await db_session.commit()
    combat_server_dice(damage=[3])
    spy = dice_spy(monkeypatch)
    waiting, endpoint, original = await start(client, direct_battle, direct=direct)
    assert waiting['pending_save'], waiting
    protect(waiting)
    await refresh(db_session, session, caster, combat)
    assert caster.spell_slots == {'1st': 2, '5th': 1}
    assert get_turn_state(combat, caster.id)['action_used']
    assert sleep_level(session.game_state['enemies'][0]) is None and not draws(spy, 8)
    pending = await prompt(client, session, caster, headers)
    answer = choice(caster, combat, pending, 'counterspell' if nested else 'decline',
        **({'spell_slot_level': 5} if nested else {}))
    final = await react(client, session, headers, answer)
    protect(final)
    assert not final['pending_save']
    assert await react(client, session, headers, answer) == final
    parent_replay = await post(client, f'/game/combat/{session.id}', headers, endpoint.strip('/'), original)
    assert not parent_replay['pending_save']
    await refresh(db_session, session, caster, combat)
    assert not read_gameplay_state(session).adjudication.instant_counter_windows
    assert caster.spell_slots == {'1st': 2, '5th': int(not nested)}
    assert session.game_state['enemies'][0]['spell_slots'] == {'5th': 1}
    assert not draws(spy, 20)
    if nested:
        assert parent_replay['dice_detail']['sleep_pool'] == 39
        assert parent_replay['dice_detail']['pool_remaining'] == 4
        assert sleep_level(session.game_state['enemies'][0]) == 5 and len(draws(spy, 8)) == 13
    else:
        assert final['dice_result']['counterspelled']
        assert not draws(spy, 8) and sleep_level(session.game_state['enemies'][0]) is None


@pytest.mark.parametrize('nested', [False, True])
async def test_ai_sleep_samples_paid_point_when_counter_chain_finishes(
        client, db_session, ai_battle, combat_server_dice, monkeypatch, nested):
    session, combat, headers, ward, decision = ai_battle
    victim_id = next(row['character_id'] for row in combat.turn_order if row['character_id'] not in ('target', ward.id))
    victim = await db_session.get(Character, victim_id)
    victim.hp_current = 21
    ward.hp_current = 100
    known = ['Sleep',*(['Counterspell'] if nested else [])]
    enemy = deepcopy(session.game_state['enemies'][0])
    enemy.update(known_spells=known, prepared_spells=known, char_class='Wizard', level=9,
        equipment = {'gear':['Component Pouch']}, spell_slots={'4th': 2}, concentration='Bless')
    session.game_state = {**session.game_state, 'enemies':[enemy]}
    combat.entity_positions = {'target': {'x': 2, 'y': 5}, ward.id:{'x': 5, 'y': 5}, victim_id:{'x': 9, 'y': 5, 'z': 31}}
    decision.return_value.update(action_name='Sleep', spell_level=4, aoe_center='9_5_10')
    await db_session.commit()
    combat_server_dice(damage=[3])
    spy = dice_spy(monkeypatch)
    url = f'/game/combat/{session.id}'
    original = ai_root(combat)
    waiting = await post(client, url, headers, 'ai-turn', original)
    assert waiting['pending_save'], waiting
    protect(waiting)
    await refresh(db_session, session, combat, ward, victim)
    assert session.game_state['enemies'][0]['spell_slots'] == {'4th': 1}
    assert not draws(spy, 8) and sleep_level(victim) is None
    # The paid point is unchanged. This creature enters the original sphere
    # at its exact vertical boundary before the reaction determines the effect.
    combat.entity_positions = {**combat.entity_positions, victim_id:{'x': 9, 'y': 5, 'z': 30}}
    await db_session.commit()
    answer = choice(ward, combat, await prompt(client, session, ward, headers), spell_slot_level=4)
    final = await react(client, session, headers, answer)
    protect(final)
    assert not final['pending_save']
    assert await react(client, session, headers, answer) == final
    replay = await post(client, url, headers, 'ai-turn', original)
    assert not replay['pending_save']
    await refresh(db_session, session, combat, ward, victim)
    assert ward.spell_slots['4th'] == 0 and decision.await_count == 1
    enemy = session.game_state['enemies'][0]
    assert enemy['spell_slots'] == {'4th': int(not nested)} and enemy['concentration'] == 'Bless'
    assert not read_gameplay_state(session).adjudication.instant_counter_windows
    if nested:
        assert replay['spell_result']['dice']['sleep_pool'] == 33
        assert replay['spell_result']['dice']['pool_remaining'] == 12
        assert len(draws(spy, 8)) == 11 and sleep_level(victim) == 4
    else:
        assert final['dice_result']['dice']['counterspelled']
        assert not draws(spy, 8) and sleep_level(victim) is None


@pytest.mark.parametrize('nested', [False, True])
async def test_ready_sleep_counter_only_interrupts_declaration(
        client, db_session, ice_battle, combat_turn_intent, combat_server_dice, monkeypatch, nested):
    session, caster, combat, headers, _, mover=ice_battle
    caster.known_spells = caster.prepared_spells=['Sleep']
    caster.spell_slots = {'4th': 2}
    caster.equipment = {'gear':['Component Pouch']}
    caster.concentration = 'Bless'
    mover.level, mover.char_class=9, 'Wizard'
    mover.known_spells = mover.prepared_spells=['Counterspell']
    mover.spell_slots = {'4th': 1}
    set_character_control(session, mover, user_id=session.user_id)
    enemies = deepcopy(session.game_state['enemies'])
    enemies[0].update(known_spells=['Counterspell'], prepared_spells=['Counterspell'],
        spell_slots = {'4th': 2}, char_class='Wizard', level=9, hp_current=30)
    session.game_state = {**session.game_state, 'enemies': enemies}
    combat.entity_positions = {caster.id:{'x': 3, 'y': 5}, mover.id:{'x': 3, 'y': 8},
        'target': {'x': 10, 'y': 5, 'z': 30}, 'keepalive': {'x': 19, 'y': 10}}
    hero_turn, mover_turn, npc_turn, keepalive=combat.turn_order
    combat.turn_order = [npc_turn, hero_turn, mover_turn, keepalive]
    combat.current_turn_index = 1
    await db_session.commit()
    combat_server_dice(damage=[3])
    spy = dice_spy(monkeypatch)
    url = f'/game/combat/{session.id}'
    original = command(caster, combat, spell_name='Sleep', spell_level=4, aoe_center='10_5_10',
        target_id = mover.id, trigger='target_moves', trigger_match='any_movement',
        **await combat_turn_intent(session.id))
    waiting = await post(client, url, headers, 'ready-action', original)
    assert waiting['pending_save'] and not waiting['ready_action']
    protect(waiting)
    answer = choice(mover, combat, await prompt(client, session, mover, headers),
        'counterspell' if nested else 'decline',**({'spell_slot_level': 4} if nested else {}))
    declared = await react(client, session, headers, answer)
    protect(declared)
    assert not declared['pending_save'] and bool(declared['ready_action']) is nested
    assert await react(client, session, headers, answer) == declared
    replay = await post(client, url, headers, 'ready-action', original)
    assert replay['ready_action'] == declared['ready_action'] and not draws(spy, 8)
    await refresh(db_session, session, caster, mover, combat)
    assert caster.spell_slots['4th'] == 1 and mover.spell_slots['4th'] == int(not nested)
    assert not read_gameplay_state(session).adjudication.instant_counter_windows
    if not nested:
        assert caster.concentration is None and declared['dice_result']['counterspelled']
        return
    assert caster.concentration.startswith('准备法术:')
    await post(client, url, headers, 'end-turn', await combat_turn_intent(session.id))
    movement = {'entity_id': mover.id, 'to_x': 4, 'to_y': 8,**await combat_turn_intent(session.id)}
    waiting = await post(client, url, headers, 'move', movement)
    assert waiting['pending_movement']
    snapshot = (await client.get(url, headers=headers)).json()
    trigger = snapshot['turn_states'][caster.id]['pending_ready_trigger']
    release = {'character_id': caster.id, 'combat_id': combat.id, 'reaction_type': 'ready_spell',
        'target_id': mover.id, 'pending_reaction_id': trigger['pending_reaction_id']}
    finished = await react(client, session, headers, release)
    assert not (finished.get('pending_movement') or finished.get('pending_save')), finished
    actual = await post(client, url, headers, 'move', movement)
    outcome,=actual['ready_action_results']
    assert outcome['dice_detail']['sleep_pool'] == 33 and outcome['dice_detail']['pool_remaining'] == 3
    assert await react(client, session, headers, release) == finished
    await refresh(db_session, session, caster, mover, combat)
    assert len(draws(spy, 8)) == 11 and not draws(spy, 20)
    assert caster.concentration is None and caster.spell_slots['4th'] == 1
    assert get_turn_state(combat, caster.id)['reaction_used']
    assert not read_gameplay_state(session).adjudication.instant_counter_windows
    assert sleep_level(mover) is None and sleep_level(session.game_state['enemies'][0]) == 4


@pytest.mark.parametrize(('d20', 'countered'), [(11, False), (12, True)])
async def test_third_level_counter_against_fifth_level_sleep_uses_dc_fifteen(
        client, db_session, direct_battle, combat_server_dice, monkeypatch, d20, countered):
    session, caster, combat, headers, body = direct_battle
    caster.level = 9
    caster.known_spells = caster.prepared_spells = ['Sleep']
    caster.spell_slots = {'5th': 2}
    enemies = deepcopy(session.game_state['enemies'])
    enemies[0].update(hp_current=35, spell_slots={'3rd': 1})
    session.game_state = {**session.game_state, 'enemies': enemies}
    combat.entity_positions = {caster.id: {'x': 2, 'y': 5}, 'target': {'x': 8, 'y': 5}}
    body.update(spell_name='Sleep', spell_level=5, aoe_center='8_5')
    await db_session.commit()
    combat_server_dice(d20=[d20], damage=[3])
    spy = dice_spy(monkeypatch)
    result, route, original = await start(client, direct_battle)
    assert not result['pending_save']
    assert result == await post(client, f'/game/combat/{session.id}', headers, route.strip('/'), original)
    await refresh(db_session, session, caster, combat)
    assert len(draws(spy, 20)) == 1 and len(draws(spy, 8)) == (0 if countered else 13)
    assert caster.spell_slots == {'5th': 1}
    assert session.game_state['enemies'][0]['spell_slots'] == {'3rd': 0}
    assert sleep_level(session.game_state['enemies'][0]) == (None if countered else 5)
    if not countered:
        assert result['dice_detail']['sleep_pool'] == 39
