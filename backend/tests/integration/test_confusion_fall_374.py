"""A forced Confusion step pays its entry before a saved authored fall."""
import asyncio
from copy import deepcopy

import pytest

from services.combat_death_save_service import turn_token
from services.combat_turn_state_service import get_turn_state
from tests.integration.test_banishment_return_order import confusion, logs
from tests.integration.test_confusion_legacy_contact_371 import post
from tests.integration.test_fighter_advanced_endpoints import fighter_battle  # noqa: F401
from tests.integration.test_indomitable_hazards import choice, hazard_battle  # noqa: F401
from tests.integration.test_turn_start_indomitable_hazards import turn_hazard_battle, turn_request  # noqa: F401
from tests.integration.test_weapon_shield_counterspell_186 import recorded_dice  # noqa: F401

pytestmark = pytest.mark.integration


def authored_grid():
    return {'_authored_fall_cells': {'3_2': {
        'label': 'Twenty-foot ledge', 'fall_from_z_ft': 20, 'landing_z_ft': 0}},
        '4_2': {'terrain': 'hazard', 'label': 'Beyond the ledge',
            'damage_dice': '1d6', 'damage_type': 'fire'}}


@pytest.mark.parametrize('mode', ['land', 'decline', 'protect', 'countered', 'counter_counter', 'stale_drop'])
async def test_confused_character_fall_pays_only_the_entered_steps(client, db_session,
        turn_hazard_battle, recorded_dice, mode):
    from services.dnd_rules import calc_derived
    from tests.integration.test_long_casting_counterspell import choice as counter_choice
    from tests.integration.test_weapon_shield_counterspell_186 import ordered_counters

    session, caster, mover, combat, headers, url = turn_hazard_battle
    mover.conditions, mover.condition_durations = ['confused'], confusion()
    caster.char_class, caster.subclass, caster.level = 'Wizard', None, 3
    caster.derived = calc_derived('Wizard', 3, caster.ability_scores)
    caster.known_spells = caster.prepared_spells = ([] if mode == 'land' else ['Feather Fall'])
    caster.spell_slots, caster.equipment = {'1st': 2}, {'gear': ['Small Feather']}
    enemy = combat.turn_order[2]['character_id']
    combat.entity_positions = {caster.id: {'x': 1, 'y': 5, 'z': 20},
        mover.id: {'x': 1, 'y': 2, 'z': 20}, enemy: {'x': 12, 'y': 9, 'z': 20}}
    combat.grid_data = authored_grid()
    await db_session.commit()
    peer = await ordered_counters(db_session, session, combat, caster) if mode.startswith('counter') else None
    queue, rolls = recorded_dice
    queue(damage=[4, 5])
    command = turn_request(combat)
    first = await post(client, headers, url, '/end-turn', command)
    if mode == 'land':
        assert not first.get('reaction_prompt')
    else:
        prompt = first.get('reaction_prompt')
        assert prompt and prompt['trigger'] == 'fall_damage' and prompt['reactor_character_id'] == caster.id
        await db_session.refresh(combat)
        await db_session.refresh(mover)
        assert combat.entity_positions[mover.id] == {'x': 3, 'y': 2, 'z': 20}
        assert get_turn_state(combat, mover.id)['movement_used'] == 2
        assert mover.hp_current == 60 and not rolls
        assert await post(client, headers, url, '/end-turn', command) == first
        snapshot = (await client.get(url, headers=headers)).json()
        saved = snapshot['turn_states'][caster.id]['pending_attack_reaction']
        assert saved['pending_reaction_id'] == prompt['pending_reaction_id']
        assert '_combat_fall_event' not in saved
        answer = {**choice(caster, combat, saved, 'decline' if mode == 'decline' else 'feather_fall'),
            'target_id': mover.id, **({'spell_slot_level': 1} if mode != 'decline' else {})}
        if mode == 'stale_drop':
            original_grid = deepcopy(combat.grid_data)
            changed_grid = deepcopy(original_grid)
            changed_grid['_authored_fall_cells']['3_2']['landing_z_ft'] = 10
            combat.grid_data = changed_grid
            await db_session.commit()
            invalid = await client.post(url + '/reaction', headers=headers, json=answer)
            assert invalid.status_code == 409
            await db_session.refresh(caster)
            await db_session.refresh(combat)
            assert caster.spell_slots['1st'] == 2 and not rolls
            assert not get_turn_state(combat, caster.id)['reaction_used']
            combat.grid_data = original_grid
            await db_session.commit()
        a, b = await asyncio.gather(*(post(client, headers, url, '/reaction', answer) for _ in range(2)))
        assert a == b
        if peer:
            counter_prompt = a['reaction_prompt']
            assert a['pending_counterspell'] and counter_prompt['caster_id'] == 'move-counter'
            assert (await post(client, headers, url, '/end-turn', command))['reaction_prompt'] == counter_prompt
            counter = counter_choice(peer, combat, counter_prompt,
                'counterspell' if mode == 'counter_counter' else 'decline',
                **({'spell_slot_level': 4} if mode == 'counter_counter' else {}))
            a = await post(client, headers, url, '/reaction', counter)
            assert await post(client, headers, url, '/reaction', counter) == a
        assert not a.get('reaction_prompt')
        assert not (await post(client, headers, url, '/reaction', answer)).get('reaction_prompt')
    replay = await post(client, headers, url, '/end-turn', command)
    assert not replay.get('reaction_prompt')
    protected = mode in {'protect', 'counter_counter', 'stale_drop'}
    final_point = {'x': 3, 'y': 2, 'z': 20 if protected else 0}
    await db_session.refresh(combat)
    await db_session.refresh(mover)
    await db_session.refresh(caster)
    assert combat.entity_positions[mover.id] == final_point
    assert mover.hp_current == (60 if protected else 51)
    assert ('prone' in mover.conditions) is (not protected)
    assert rolls == ([] if protected else [(6, 4), (6, 5)])
    step = replay['confusion_turn']['movement']
    assert step['movement_cost'] == step['steps'] == 2 and step['to'] == final_point
    assert step['stop_reason'] == 'fall'
    assert caster.spell_slots['1st'] == (2 if mode in {'land', 'decline'} else 1)
    assert await post(client, headers, url, '/end-turn', command) == replay
    rows = [log.dice_result for log in await logs(db_session, session) if log.dice_result]
    assert not any((row.get('hazard') or {}).get('label') == 'Beyond the ledge' for row in rows)


async def test_legacy_confused_npc_fall_lands_before_ending_turn(
        client, db_session, fighter_battle, recorded_dice):
    session, hero, combat, headers = fighter_battle
    enemy = {**session.game_state['enemies'][0], 'conditions': ['confused'], 'speed': 15,
        'condition_durations': confusion(end_save_d20=16)}
    session.game_state = {**session.game_state, 'enemies': [enemy]}
    combat.turn_order = list(reversed(combat.turn_order))
    combat.entity_positions = {hero.id: {'x': 1, 'y': 5, 'z': 20}, enemy['id']: {'x': 1, 'y': 2, 'z': 20}}
    combat.grid_data = authored_grid()
    await db_session.commit()
    queue, rolls = recorded_dice
    queue(damage=[4, 5])
    url = f'/game/combat/{session.id}'
    command = {'combat_id': combat.id, 'expected_turn_token': turn_token(combat)}
    result = await post(client, headers, url, '/ai-turn', command)
    await db_session.refresh(combat)
    await db_session.refresh(session)
    assert combat.entity_positions[enemy['id']] == {'x': 3, 'y': 2, 'z': 0}
    assert session.game_state['enemies'][0]['hp_current'] == 991
    assert 'prone' in session.game_state['enemies'][0]['conditions']
    assert combat.current_turn_index == 1 and result['confusion_end_save']['save']['d20'] == 16
    assert await post(client, headers, url, '/ai-turn', command) == result
    assert rolls == [(6, 4), (6, 5)]


async def test_confusion_landing_waits_for_concentration_at_the_actual_landing(
        client, db_session, turn_hazard_battle, recorded_dice):
    session, hero, mover, combat, headers, url = turn_hazard_battle
    mover.conditions, mover.condition_durations = ['confused'], confusion()
    mover.concentration = 'Bless'
    combat.entity_positions = {hero.id: {'x': 1, 'y': 5, 'z': 20},
        mover.id: {'x': 1, 'y': 2, 'z': 20}, combat.turn_order[2]['character_id']: {'x': 12, 'y': 9, 'z': 20}}
    combat.grid_data = authored_grid()
    await db_session.commit()
    queue, rolls = recorded_dice
    queue(d20=[1, 18], damage=[4, 5])
    command = turn_request(combat)
    opened = await post(client, headers, url, '/end-turn', command)
    prompt = opened['reaction_prompt']
    assert opened['pending_save'] and prompt['reactor_character_id'] == mover.id
    await db_session.refresh(combat)
    await db_session.refresh(mover)
    assert mover.hp_current == 51 and combat.entity_positions[mover.id] == {'x': 3, 'y': 2, 'z': 0}
    assert await post(client, headers, url, '/end-turn', command) == opened
    answer = choice(mover, combat, prompt)
    done = await post(client, headers, url, '/reaction', answer)
    assert not done['pending_save']
    await db_session.refresh(mover)
    assert mover.hp_current == 51 and mover.concentration == 'Bless'
    assert mover.class_resources['indomitable_remaining'] == 1
    assert rolls == [(6, 4), (6, 5), (20, 1), (20, 18)]
    replay = await post(client, headers, url, '/end-turn', command)
    assert replay['turn_start_hazard']['trigger'] == 'fall_damage'
    assert (await post(client, headers, url, '/reaction', answer)) == done
    assert sum((row.dice_result or {}).get('hazard', {}).get('trigger') == 'fall_damage'
        for row in await logs(db_session, session)) == 1


@pytest.mark.parametrize('use_counter', [False, True])
async def test_enemy_ally_feather_fall_owns_legacy_confusion_turn(
        client, db_session, fighter_battle, recorded_dice, use_counter):
    from services.dnd_rules import calc_derived
    from tests.integration.test_long_casting_counterspell import choice as counter_choice

    session, hero, combat, headers = fighter_battle
    if use_counter:
        hero.char_class, hero.subclass, hero.level = 'Wizard', None, 5
        hero.derived = calc_derived('Wizard', 5, hero.ability_scores)
        hero.known_spells = hero.prepared_spells = ['Counterspell']
        hero.spell_slots, hero.equipment = {'3rd': 1}, {}
    mover = {**session.game_state['enemies'][0], 'conditions': ['confused'], 'speed': 15,
        'condition_durations': confusion(end_save_d20=16)}
    ally = {'id': 'ledge-mage', 'name': 'Ledge mage', 'char_class': 'Wizard', 'level': 5,
        'hp_current': 100, 'derived': {'hp_max': 100, 'ac': 10, 'speed': 30},
        'known_spells': ['Feather Fall'], 'prepared_spells': ['Feather Fall'], 'spell_slots': {'1st': 1},
        'equipment': {'gear': ['Small Feather']}}
    session.game_state = {**session.game_state, 'enemies': [mover, ally]}
    combat.turn_order = [*reversed(combat.turn_order), {'character_id': ally['id'], 'name': ally['name'], 'is_enemy': True}]
    combat.entity_positions = {hero.id: {'x': 1, 'y': 5, 'z': 20},
        mover['id']: {'x': 1, 'y': 2, 'z': 20}, ally['id']: {'x': 5, 'y': 5, 'z': 20}}
    combat.grid_data = authored_grid()
    await db_session.commit()
    queue, rolls = recorded_dice
    queue(damage=[4, 5])
    url = f'/game/combat/{session.id}'
    command = {'combat_id': combat.id, 'expected_turn_token': turn_token(combat)}
    opened = await post(client, headers, url, '/ai-turn', command)
    if use_counter:
        prompt = opened['reaction_prompt']
        assert opened['pending_counterspell'] and prompt['caster_id'] == ally['id']
        assert prompt['reactor_character_id'] == hero.id and not rolls
        await db_session.refresh(combat)
        assert combat.entity_positions[mover['id']] == {'x': 3, 'y': 2, 'z': 20}
        assert await post(client, headers, url, '/ai-turn', command) == opened
        answer = counter_choice(hero, combat, prompt, 'counterspell', spell_slot_level=3)
        done = await post(client, headers, url, '/reaction', answer)
        assert not done.get('reaction_prompt')
        assert await post(client, headers, url, '/reaction', answer) == done
    replay = await post(client, headers, url, '/ai-turn', command)
    assert not replay.get('reaction_prompt')
    await db_session.refresh(combat)
    await db_session.refresh(session)
    assert combat.current_turn_index == 1
    assert combat.entity_positions[mover['id']] == {'x': 3, 'y': 2, 'z': 0 if use_counter else 20}
    assert session.game_state['enemies'][0]['hp_current'] == (991 if use_counter else 1000)
    assert session.game_state['enemies'][1]['spell_slots']['1st'] == 0
    assert rolls == ([(6, 4), (6, 5)] if use_counter else [])
    assert replay['confusion_end_save']['save']['d20'] == 16
    assert replay['turn_start_hazard']['trigger'] == 'fall_damage'


async def test_sentinel_stops_confused_mover_before_the_ledge_is_entered(
        client, db_session, fighter_battle, recorded_dice):
    from tests.integration.test_opportunity_precision import choice as opportunity_choice

    session, hero, combat, headers = fighter_battle
    hero.feats = ['Sentinel']
    hero.equipment = {'weapons': [{'name': 'Longsword', 'equipped': True}]}
    mover = {**session.game_state['enemies'][0], 'conditions': ['confused'], 'speed': 15,
        'condition_durations': confusion()}
    session.game_state = {**session.game_state, 'enemies': [mover]}
    combat.entity_positions = {hero.id: {'x': 1, 'y': 1, 'z': 20}, mover['id']: {'x': 1, 'y': 2, 'z': 20}}
    combat.grid_data = authored_grid()
    await db_session.commit()
    queue, rolls = recorded_dice
    queue(d20=[17], damage=[4])
    url = f'/game/combat/{session.id}'
    command = turn_request(combat)
    opened = await post(client, headers, url, '/end-turn', command)
    prompt = opened['reaction_prompt']
    assert prompt['trigger'] == 'opportunity_attack_offer' and not rolls
    answer = opportunity_choice(hero, combat, prompt, 'opportunity_attack')
    done = await post(client, headers, url, '/reaction', answer)
    await db_session.refresh(combat)
    assert combat.entity_positions[mover['id']] == {'x': 2, 'y': 2, 'z': 20}
    movement = done['confusion_turn']['movement']
    assert movement['movement_cost'] == 1 and movement['stop_reason'] == 'sentinel'
    assert not done.get('reaction_prompt')
    assert not any((row.dice_result or {}).get('hazard') for row in await logs(db_session, session))
    assert rolls == [(20, 17), (8, 4)]


@pytest.mark.parametrize('protected', [False, True])
async def test_ground_ready_uses_actual_landing_height(client, db_session, fighter_battle, recorded_dice, protected):
    from tests.integration.test_ready_trigger_choice import choice as ready_choice

    session, hero, combat, headers = fighter_battle
    hero.equipment = {'weapons': [{'name': 'Longsword', 'equipped': True}]}
    mover = {**session.game_state['enemies'][0], 'conditions': ['confused'], 'speed': 15,
        'condition_durations': confusion()}
    session.game_state = {**session.game_state, 'enemies': [mover]}
    combat.entity_positions = {hero.id: {'x': 3, 'y': 1, 'z': 0}, mover['id']: {'x': 2, 'y': 2, 'z': 20}}
    if protected:
        ally = {'id': 'upper-wizard', 'name': 'Upper wizard', 'char_class': 'Wizard', 'level': 5,
            'hp_current': 100, 'derived': {'hp_max': 100, 'ac': 10, 'speed': 30},
            'known_spells': ['Feather Fall'], 'prepared_spells': ['Feather Fall'], 'spell_slots': {'1st': 1},
            'equipment': {'gear': ['Small Feather']}}
        session.game_state = {**session.game_state, 'enemies': [mover, ally]}
        combat.turn_order = [*combat.turn_order, {'character_id': ally['id'], 'name': ally['name'], 'is_enemy': True}]
        combat.entity_positions = {**combat.entity_positions, ally['id']: {'x': 5, 'y': 5, 'z': 20}}
    combat.grid_data = authored_grid()
    await db_session.commit()
    queue, rolls = recorded_dice
    queue(damage=[4, 5])
    url = f'/game/combat/{session.id}'
    await post(client, headers, url, '/ready-action', {'entity_id': hero.id, 'action_type': 'attack',
        'target_id': mover['id'], 'trigger': 'target_moves', 'trigger_match': 'enters_reach',
        'expected_turn_token': turn_token(combat)})
    await db_session.refresh(combat)
    command = turn_request(combat)
    opened = await post(client, headers, url, '/end-turn', command)
    await db_session.refresh(combat)
    assert combat.entity_positions[mover['id']] == {'x': 3, 'y': 2, 'z': 20 if protected else 0}
    prompt = opened.get('reaction_prompt')
    if protected:
        assert prompt is None and not rolls
    else:
        assert prompt and prompt['trigger'] == 'readied_attack'
        assert rolls == [(6, 4), (6, 5)]
        answer = ready_choice(hero, combat, prompt, 'decline')
        assert not (await post(client, headers, url, '/reaction', answer)).get('reaction_prompt')
        assert rolls == [(6, 4), (6, 5)]
