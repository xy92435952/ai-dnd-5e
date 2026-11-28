"""A paid Confusion step can trigger held weapons and spells before its next step."""
import asyncio

import pytest

from services.combat_death_save_service import turn_token
from services.combat_ready_trigger_service import FRAME, PROMPT
from services.combat_turn_state_service import get_turn_state
from tests.integration.test_authoritative_combat_spells import spell_battle  # noqa: F401
from tests.integration.test_banishment_return_order import confusion, logs
from tests.integration.test_confusion_legacy_contact_371 import post
from tests.integration.test_fighter_advanced_endpoints import fighter_battle  # noqa: F401
from tests.integration.test_ready_trigger_choice import choice
from tests.integration.test_spell_hit_shield import shield_battle  # noqa: F401
from tests.integration.test_turn_start_indomitable_hazards import turn_request
from tests.integration.test_weapon_shield_counterspell_186 import recorded_dice  # noqa: F401

pytestmark = pytest.mark.integration


@pytest.mark.parametrize('mode', ['weapon', 'decline', 'spell', 'legacy', 'last_step', 'contact_kills'])
async def test_confusion_ready_follows_actual_contact_and_keeps_the_original_turn(
        client, db_session, fighter_battle, recorded_dice, mode):
    session, caster, combat, headers = fighter_battle
    spell = mode == 'spell'
    caster.equipment = {'weapons': [{'name': 'Longsword', 'equipped': True}]}
    if spell:
        caster.char_class, caster.subclass = 'Wizard', None
        caster.known_spells = caster.prepared_spells = ['Magic Missile']
        caster.spell_slots = {'1st': 2}
    enemy = {**session.game_state['enemies'][0], 'conditions': ['confused'],
        'speed': 10 if mode == 'last_step' else 15, 'hp_current': 3 if mode == 'contact_kills' else 1000,
        'condition_durations': confusion(end_save_d20=16)}
    session.game_state = {**session.game_state, 'enemies': [enemy]}
    combat.entity_positions = {caster.id: {'x': 4, 'y': 1}, enemy['id']: {'x': 1, 'y': 2}}
    combat.grid_data = {'3_2': {'type': 'hazard', 'label': 'Entry fire',
        'damage_dice': '1d6', 'damage_type': 'fire'}}
    await db_session.commit()
    url = f'/game/combat/{session.id}'
    await post(client, headers, url, '/ready-action', {'entity_id': caster.id,
        'action_type': 'spell' if spell else 'attack', 'target_id': enemy['id'],
        'trigger': 'target_moves', 'trigger_match': 'enters_reach', 'expected_turn_token': turn_token(combat),
        **({'spell_name': 'Magic Missile', 'spell_level': 1} if spell else {})})
    await db_session.refresh(combat)
    await db_session.refresh(caster)
    if spell:
        assert caster.spell_slots['1st'] == 1 and caster.concentration
    endpoint = '/end-turn'
    if mode == 'legacy':
        combat.turn_order = list(reversed(combat.turn_order))
        await db_session.commit()
        endpoint = '/ai-turn'
    original = turn_token(combat)
    command = turn_request(combat) if endpoint == '/end-turn' else {
        'combat_id': combat.id, 'expected_turn_token': original}
    queue, rolls = recorded_dice
    queue(d20=[17], damage=[4, 3])
    opened = await post(client, headers, url, endpoint, command)
    if mode == 'contact_kills':
        assert not opened.get('reaction_prompt')
        assert rolls == [(6, 4)]
        return
    prompt = opened.get('reaction_prompt')
    assert prompt and prompt['trigger'] == ('readied_spell' if spell else 'readied_attack'), opened
    await db_session.refresh(combat)
    await db_session.refresh(session)
    assert combat.entity_positions[enemy['id']] == {'x': 3, 'y': 2}
    assert get_turn_state(combat, enemy['id'])['movement_used'] == 2
    assert not get_turn_state(combat, caster.id).get('reaction_used')
    assert session.game_state['enemies'][0]['hp_current'] == 996
    assert rolls == [(6, 4)]
    restored = (await client.get(url, headers=headers)).json()['turn_states'][caster.id][PROMPT]
    assert restored['pending_reaction_id'] == prompt['pending_reaction_id']
    assert FRAME not in str(opened)
    assert await post(client, headers, url, endpoint, command) == opened
    decision = 'decline' if mode == 'decline' else 'ready_spell' if spell else 'ready_attack'
    answer = choice(caster, combat, restored, decision)
    first, second = await asyncio.gather(*(post(client, headers, url, '/reaction', answer) for _ in range(2)))
    assert first == second and not first.get('reaction_prompt')
    replay = await post(client, headers, url, endpoint, command)
    assert not replay.get('reaction_prompt')
    release, = replay['confusion_turn']['movement']['ready_action_results']
    assert release.get('reaction_used', release.get('applied')) is (mode != 'decline')
    await db_session.refresh(combat)
    await db_session.refresh(session)
    await db_session.refresh(caster)
    assert combat.entity_positions[enemy['id']] == {'x': 3 if mode == 'last_step' else 4, 'y': 2}
    assert session.game_state['enemies'][0]['hp_current'] == 996 - (release.get('damage') or 0)
    if spell:
        assert release['damage'] == 12
        assert caster.spell_slots['1st'] == 1 and caster.concentration is None
    if mode == 'decline':
        assert get_turn_state(combat, caster.id).get('ready_action') and not get_turn_state(combat, caster.id).get('reaction_used')
    if mode == 'legacy':
        assert combat.current_turn_index == 1 and replay['confusion_end_save']['save']['d20'] == 16
    assert rolls == ([(6, 4)] if mode == 'decline' else [(6, 4), (4, 3)] if spell else [(6, 4), (20, 17), (8, 3)])
    assert await post(client, headers, url, '/reaction', answer) == first
    assert await post(client, headers, url, endpoint, command) == replay
    history = [row.dice_result for row in await logs(db_session, session) if row.dice_result]
    assert [row['hazard']['cell'] for row in history if row.get('hazard')] == ['3_2']


async def test_same_confusion_step_resumes_second_ready_and_its_child_hazard(
        client, db_session, fighter_battle, recorded_dice):
    from services.combat_ready_action_service import build_ready_move_payload
    from services.combat_turn_state_service import save_turn_state
    from tests.integration.test_reaction_sweeping import add_secondary

    session, hero, combat, headers = fighter_battle
    hero.equipment = {'weapons': [{'name': 'Longsword', 'equipped': True}]}
    enemy = {**session.game_state['enemies'][0], 'conditions': ['confused'], 'speed': 15,
        'condition_durations': confusion()}
    session.game_state = {**session.game_state, 'enemies': [enemy]}
    combat.entity_positions = {hero.id: {'x': 4, 'y': 1}, enemy['id']: {'x': 1, 'y': 2}}
    ally = await add_secondary(db_session, session, combat, hero, {'x': 4, 'y': 3})
    ally.level = 13
    ally.class_resources = {'indomitable_remaining': 1}
    combat.grid_data = {'5_3': {'type': 'hazard', 'label': 'Ally fire',
        'save_ability': 'dex', 'save_dc': 12, 'half_on_save': True,
        'damage_dice': '1d6', 'damage_type': 'fire'}}
    await db_session.commit()
    url = f'/game/combat/{session.id}'
    await post(client, headers, url, '/ready-action', {'entity_id': hero.id,
        'action_type': 'attack', 'target_id': enemy['id'], 'trigger': 'target_moves',
        'trigger_match': 'enters_reach', 'expected_turn_token': turn_token(combat)})
    await db_session.refresh(combat)
    held = build_ready_move_payload(actor_id=ally.id, actor_name=ally.name, target_id=enemy['id'],
        target_name=enemy['name'], move_from={'x': 4, 'y': 3}, move_to={'x': 6, 'y': 3},
        move_distance=2, trigger_match='enters_reach')
    save_turn_state(combat, ally.id, {**get_turn_state(combat, ally.id), 'ready_action': held})
    await db_session.commit()
    queue, rolls = recorded_dice
    queue(d20=[1], damage=[6])
    command = turn_request(combat)
    first = await post(client, headers, url, '/end-turn', command)
    first_prompt = first.get('reaction_prompt')
    assert first_prompt and first_prompt['reactor_character_id'] == hero.id
    decline = choice(hero, combat, first_prompt, 'decline')
    second = await post(client, headers, url, '/reaction', decline)
    second_prompt = second['reaction_prompt']
    assert second_prompt['reactor_character_id'] == ally.id and second_prompt['trigger'] == 'readied_move'
    assert (await post(client, headers, url, '/end-turn', command))['reaction_prompt'] == second_prompt
    move = choice(ally, combat, second_prompt, 'ready_move')
    crossing = await post(client, headers, url, '/reaction', move)
    assert crossing['pending_save'] and crossing['reaction_prompt']['reactor_character_id'] == ally.id
    await db_session.refresh(combat)
    assert combat.entity_positions[enemy['id']] == {'x': 3, 'y': 2}
    assert combat.entity_positions[ally.id] == {'x': 5, 'y': 3}
    assert rolls == [(6, 6), (20, 1)]
    answer = choice(ally, combat, crossing['reaction_prompt'], 'decline')
    final = await post(client, headers, url, '/reaction', answer)
    assert not final.get('reaction_prompt')
    await db_session.refresh(combat)
    await db_session.refresh(ally)
    assert combat.entity_positions[enemy['id']] == {'x': 4, 'y': 2}
    assert combat.entity_positions[ally.id] == {'x': 6, 'y': 3}
    assert ally.hp_current == 44
    replay = await post(client, headers, url, '/end-turn', command)
    actions = replay['confusion_turn']['movement']['ready_action_results']
    assert [(row['actor_id'], row['action_type']) for row in actions] == [(hero.id, 'attack'), (ally.id, 'move')]
    assert actions[0]['reason'] == 'declined_trigger' and actions[1]['applied']
    for body in (decline, move, answer):
        assert not (await post(client, headers, url, '/reaction', body)).get('reaction_prompt')
    assert rolls == [(6, 6), (20, 1)]


async def test_confusion_ready_missiles_resume_after_a_second_targets_paid_shield(
        client, db_session, shield_battle, recorded_dice):
    from services.dnd_rules import calc_derived
    from tests.integration.test_long_casting_counterspell import choice as counter_choice
    from tests.integration.test_spell_hit_shield import choice as shield_choice
    from tests.integration.test_weapon_shield_counterspell_186 import ordered_counters

    session, caster, combat, headers, _, ward = shield_battle
    caster.char_class, caster.subclass, caster.level = 'Wizard', None, 5
    caster.derived = calc_derived('Wizard', 5, caster.ability_scores)
    caster.known_spells = caster.prepared_spells = ['Magic Missile']
    caster.spell_slots, caster.equipment = {'1st': 2}, {}
    ward.known_spells = ward.prepared_spells = ['Shield']
    ward.spell_slots, ward.equipment = {'1st': 1}, {}
    mover = {**session.game_state['enemies'][0], 'conditions': ['confused'], 'speed': 15,
        'condition_durations': confusion(), 'hp_current': 100}
    session.game_state = {**session.game_state, 'enemies': [mover]}
    combat.entity_positions = {caster.id: {'x': 4, 'y': 1}, mover['id']: {'x': 1, 'y': 2},
        ward.id: {'x': 6, 'y': 5}}
    await db_session.commit()
    url = f'/game/combat/{session.id}'
    queue, rolls = recorded_dice
    queue(damage=[3])
    await post(client, headers, url, '/ready-action', {'entity_id': caster.id,
        'action_type': 'spell', 'target_id': mover['id'], 'trigger': 'target_moves',
        'trigger_match': 'enters_reach', 'spell_name': 'Magic Missile', 'spell_level': 1,
        **turn_request(combat)})
    peer = await ordered_counters(db_session, session, combat, ward)
    await db_session.refresh(combat)
    assert (await post(client, headers, url, '/end-turn', turn_request(combat)))['next_turn_index'] == 1
    await db_session.refresh(combat)
    command = turn_request(combat)
    first = await post(client, headers, url, '/end-turn', command)
    prompt = first.get('reaction_prompt')
    assert prompt and prompt['trigger'] == 'readied_spell'
    allocation = [mover['id'], ward.id, mover['id']]
    release = {**choice(caster, combat, prompt, 'ready_spell'), 'ready_spell_target_ids': allocation}
    secondary = await post(client, headers, url, '/reaction', release)
    assert secondary['reaction_prompt']['reactor_character_id'] == ward.id and not rolls
    shield = {**shield_choice(ward, combat, secondary['reaction_prompt']), 'spell_slot_level': 1}
    paid = await post(client, headers, url, '/reaction', shield)
    current = paid['reaction_prompt']
    assert paid['pending_counterspell'] and current['caster_id'] == 'move-counter'
    await db_session.refresh(ward)
    await db_session.refresh(combat)
    assert ward.spell_slots['1st'] == 0 and ward.hp_current == 100 and not rolls
    assert combat.entity_positions[mover['id']] == {'x': 3, 'y': 2}
    assert (await post(client, headers, url, '/end-turn', command))['reaction_prompt'] == current
    counter = counter_choice(peer, combat, current, 'counterspell', spell_slot_level=4)
    terminal = await post(client, headers, url, '/reaction', counter)
    assert not terminal.get('reaction_prompt')
    await db_session.refresh(combat)
    await db_session.refresh(session)
    await db_session.refresh(caster)
    await db_session.refresh(ward)
    await db_session.refresh(peer)
    assert ward.hp_current == 100 and peer.spell_slots['4th'] == 0
    assert session.game_state['enemies'][0]['hp_current'] == 92 and rolls == [(4, 3)]
    assert caster.spell_slots['1st'] == 1 and caster.concentration is None
    assert combat.entity_positions[mover['id']] == {'x': 4, 'y': 2}
    replay = await post(client, headers, url, '/end-turn', command)
    result, = replay['confusion_turn']['movement']['ready_action_results']
    assert [row['target_id'] for row in result['dice_detail']['missiles']] == allocation
    assert result['dice_detail']['missiles'][1]['spell_blocked']
    for body in (release, shield, counter):
        assert not (await post(client, headers, url, '/reaction', body)).get('reaction_prompt')
    assert rolls == [(4, 3)]
