"""Compelled Confusion movement opens opportunity attacks on the unentered edge."""
import asyncio

import pytest

from services.combat_death_save_service import turn_token
from services.combat_turn_state_service import get_turn_state
from tests.integration.test_banishment_return_order import confusion, logs
from tests.integration.test_confusion_legacy_contact_371 import post
from tests.integration.test_fighter_advanced_endpoints import fighter_battle  # noqa: F401
from tests.integration.test_indomitable_hazards import hazard_battle  # noqa: F401
from tests.integration.test_opportunity_precision import choice, make_master
from tests.integration.test_turn_start_indomitable_hazards import turn_hazard_battle, turn_request  # noqa: F401
from tests.integration.test_weapon_shield_counterspell_186 import recorded_dice  # noqa: F401

pytestmark = pytest.mark.integration


@pytest.mark.parametrize('mode', ['sentinel', 'hit', 'miss', 'unseen', 'overhead'])
async def test_confused_character_provokes_before_entering_hazard(client, db_session,
        turn_hazard_battle, recorded_dice, mode):
    session, initiator, mover, combat, headers, url = turn_hazard_battle
    mover.conditions = ['confused', *(['invisible'] if mode == 'unseen' else [])]
    mover.condition_durations = confusion()
    mover.derived = {**mover.derived, 'ac': 15}
    enemy = {**session.game_state['enemies'][0],
        'traits': ['Sentinel'] if mode in {'sentinel', 'miss', 'unseen'} else [],
        'actions': [{'name': 'Claw', 'type': 'melee', 'attack_bonus': 5,
            'damage_dice': '1d6', 'damage_type': 'slashing', 'reach': 5}]}
    session.game_state = {**session.game_state, 'enemies': [enemy]}
    combat.entity_positions = {initiator.id: {'x': 1, 'y': 5},
        mover.id: {'x': 1, 'y': 2}, enemy['id']: {'x': 1, 'y': 1, **({'z': 10} if mode == 'overhead' else {})}}
    combat.grid_data = {'3_2': {'type': 'hazard', 'label': 'Unentered fire',
        'damage_dice': '1d6', 'damage_type': 'fire'}}
    await db_session.commit()
    queue, rolls = recorded_dice
    queue(d20=[3 if mode == 'miss' else 15], damage=[4, 5])
    body = turn_request(combat)
    result = await post(client, headers, url, '/end-turn', body)
    await db_session.refresh(combat)
    await db_session.refresh(mover)
    stopped = mode == 'sentinel'
    cost = 1 if stopped else 6
    assert combat.entity_positions[mover.id] == {'x': 1 + cost, 'y': 2}
    moved = result['confusion_turn']['movement']
    assert moved['steps'] == moved['movement_cost'] == cost
    avoided = mode in {'unseen', 'overhead'}
    damage = {'sentinel': 4, 'hit': 9, 'miss': 4, 'unseen': 4, 'overhead': 4}[mode]
    assert mover.hp_current == 60 - damage
    assert get_turn_state(combat, enemy['id'])['reaction_used'] is (not avoided)
    assert bool(get_turn_state(combat, mover.id).get('sentinel_stop_turn_token')) is stopped
    expected = {'sentinel': [(20, 15), (6, 4)], 'hit': [(20, 15), (6, 4), (6, 5)],
        'miss': [(20, 3), (6, 4)], 'unseen': [(6, 4)], 'overhead': [(6, 4)]}[mode]
    assert await post(client, headers, url, '/end-turn', body) == result
    assert rolls == expected
    rows = [row.dice_result for row in await logs(db_session, session) if row.dice_result]
    assert [row['opportunity'] for row in rows if row.get('opportunity')] == ([] if avoided else [True])
    assert [row['hazard']['cell'] for row in rows if row.get('hazard')] == ([] if stopped else ['3_2'])


@pytest.mark.parametrize('endpoint,accept', [('/end-turn', True), ('/end-turn', False), ('/ai-turn', True)])
async def test_human_opportunity_choice_holds_original_confusion_edge(client, db_session,
        fighter_battle, recorded_dice, endpoint, accept):
    session, hero, combat, headers = fighter_battle
    hero.feats = ['Sentinel']
    hero.equipment = {'weapons': [{'name': 'Longsword', 'equipped': True}]}
    mover = {**session.game_state['enemies'][0], 'conditions': ['confused'], 'speed': 15,
        'condition_durations': confusion(end_save_d20=16)}
    session.game_state = {**session.game_state, 'enemies': [mover]}
    if endpoint == '/ai-turn':
        combat.turn_order = list(reversed(combat.turn_order))
    combat.entity_positions = {hero.id: {'x': 1, 'y': 1}, mover['id']: {'x': 1, 'y': 2}}
    combat.grid_data = {'3_2': {'type': 'hazard', 'label': 'Beyond reach',
        'damage_dice': '1d6', 'damage_type': 'fire'}}
    await db_session.commit()
    queue, rolls = recorded_dice
    queue(d20=[17], damage=[4, 5])
    url = f'/game/combat/{session.id}'
    command = (turn_request(combat) if endpoint == '/end-turn'
        else {'combat_id': combat.id, 'expected_turn_token': turn_token(combat)})
    opened = await post(client, headers, url, endpoint, command)
    prompt = opened.get('reaction_prompt')
    assert prompt and prompt['trigger'] == 'opportunity_attack_offer'
    await db_session.refresh(combat)
    assert combat.entity_positions[mover['id']] == {'x': 2, 'y': 2}
    assert get_turn_state(combat, mover['id'])['movement_used'] == 1
    assert not get_turn_state(combat, hero.id)['reaction_used'] and not rolls
    assert await post(client, headers, url, endpoint, command) == opened
    restored = (await client.get(url, headers=headers)).json()['turn_states'][hero.id]['pending_opportunity_trigger']
    assert restored['pending_reaction_id'] == prompt['pending_reaction_id']
    answer = choice(hero, combat, restored, 'opportunity_attack' if accept else 'decline')
    a, b = await asyncio.gather(*(post(client, headers, url, '/reaction', answer) for _ in range(2)))
    assert a == b and not a.get('reaction_prompt')
    replay = await post(client, headers, url, endpoint, command)
    assert not replay.get('reaction_prompt')
    await db_session.refresh(combat)
    await db_session.refresh(session)
    assert combat.entity_positions[mover['id']] == {'x': 2 if accept else 4, 'y': 2}
    assert replay['confusion_turn']['movement']['steps'] == (1 if accept else 3)
    if endpoint == '/ai-turn':
        assert combat.current_turn_index == 1 and replay['confusion_end_save']['save']['d20'] == 16
    else:
        assert combat.turn_order[combat.current_turn_index]['character_id'] == mover['id']
        assert get_turn_state(combat, hero.id)['reaction_used'] is accept
    assert session.game_state['enemies'][0]['hp_current'] < 1000
    assert rolls == ([(20, 17), (8, 4)] if accept else [(6, 4)])
    assert await post(client, headers, url, endpoint, command) == replay


async def test_confused_npc_keeps_paid_opportunity_roll_through_precision_choice(
        client, db_session, fighter_battle, recorded_dice):
    session, hero, combat, headers = fighter_battle
    make_master(session, hero)
    hero.feats = ['Sentinel']
    mover = {**session.game_state['enemies'][0], 'conditions': ['confused'], 'speed': 15,
        'condition_durations': confusion(end_save_d20=16),
        'derived': {'hp_max': 1000, 'ac': 20}}
    session.game_state = {**session.game_state, 'enemies': [mover]}
    combat.entity_positions = {hero.id: {'x': 1, 'y': 1}, mover['id']: {'x': 1, 'y': 2}}
    await db_session.commit()
    queue, rolls = recorded_dice
    queue(d20=[10], damage=[5, 4])
    url = f'/game/combat/{session.id}'
    command = turn_request(combat)
    opened = await post(client, headers, url, '/end-turn', command)
    offer = opened.get('reaction_prompt')
    assert offer and offer['trigger'] == 'opportunity_attack_offer'
    accept = choice(hero, combat, offer, 'opportunity_attack')
    selected = await post(client, headers, url, '/reaction', accept)
    prompt = selected['reaction_prompt']
    assert prompt['trigger'] == 'weapon_attack_roll' and prompt['attack_result']['d20'] == 10
    assert (await post(client, headers, url, '/end-turn', command))['reaction_prompt'] == prompt
    await db_session.refresh(combat)
    assert combat.entity_positions[mover['id']] == {'x': 2, 'y': 2}
    assert rolls == [(20, 10)] and get_turn_state(combat, hero.id)['reaction_used']
    answer = choice(hero, combat, prompt, 'precision_attack')
    done = await post(client, headers, url, '/reaction', answer)
    assert not done.get('reaction_prompt')
    final = await post(client, headers, url, '/end-turn', command)
    attack, = final['confusion_turn']['movement']['opportunity_attacks']
    assert attack['result']['attack_result']['d20'] == 10
    assert attack['result']['attack_result']['precision_attack']['roll'] == 5
    await db_session.refresh(combat)
    await db_session.refresh(session)
    await db_session.refresh(hero)
    assert combat.entity_positions[mover['id']] == {'x': 2, 'y': 2}
    assert hero.class_resources['superiority_dice_remaining'] == 2
    assert session.game_state['enemies'][0]['hp_current'] == 993
    assert await post(client, headers, url, '/reaction', answer) == done
    assert not (await post(client, headers, url, '/reaction', accept)).get('reaction_prompt')
    assert rolls == [(20, 10), (10, 5), (8, 4)]


async def test_opportunity_maneuvering_child_save_resumes_confusion_edge(
        client, db_session, fighter_battle, recorded_dice):
    from tests.integration.test_reaction_maneuvering import movement_choice
    from tests.integration.test_reaction_sweeping import add_secondary

    session, hero, combat, headers = fighter_battle
    make_master(session, hero)
    hero.class_resources = {**hero.class_resources, 'maneuvers_known': ['maneuvering']}
    mover = {**session.game_state['enemies'][0], 'conditions': ['confused'], 'speed': 15,
        'condition_durations': confusion()}
    session.game_state = {**session.game_state, 'enemies': [mover]}
    combat.entity_positions = {hero.id: {'x': 1, 'y': 1}, mover['id']: {'x': 1, 'y': 2}}
    ally = await add_secondary(db_session, session, combat, hero, {'x': 8, 'y': 7})
    ally.level = 13
    ally.class_resources = {'indomitable_remaining': 1}
    combat.grid_data = {'9_7': {'type': 'hazard', 'label': 'Fire on ally route', 'save_ability': 'dex',
        'save_dc': 12, 'half_on_save': True, 'damage_dice': '1d6', 'damage_type': 'fire'}}
    await db_session.commit()
    queue, rolls = recorded_dice
    queue(d20=[17, 1], damage=[4, 5, 6])
    url = f'/game/combat/{session.id}'
    command = turn_request(combat)
    opened = await post(client, headers, url, '/end-turn', command)
    release = choice(hero, combat, opened['reaction_prompt'], 'opportunity_attack')
    hit = await post(client, headers, url, '/reaction', release)
    assert hit['reaction_prompt']['maneuver_stage'] == 'hit'
    use = {**choice(hero, combat, hit['reaction_prompt'], 'maneuvering_attack'), 'target_id': ally.id}
    granted = await post(client, headers, url, '/reaction', use)
    assert granted['reaction_prompt']['trigger'] == 'maneuver_movement'
    move = movement_choice(ally, combat, granted['reaction_prompt'],
        path=[{'x': 9, 'y': 7}, {'x': 10, 'y': 7}])
    crossing = await post(client, headers, url, '/reaction', move)
    assert crossing['reaction_prompt']['reactor_character_id'] == ally.id
    assert crossing['pending_save']
    await db_session.refresh(combat)
    assert combat.entity_positions[mover['id']] == {'x': 2, 'y': 2}
    assert combat.entity_positions[ally.id] == {'x': 9, 'y': 7}
    answer = choice(ally, combat, crossing['reaction_prompt'], 'decline')
    done = await post(client, headers, url, '/reaction', answer)
    assert not done['pending_save'] and not done.get('reaction_prompt')
    await db_session.refresh(combat)
    await db_session.refresh(ally)
    assert combat.entity_positions[mover['id']] == {'x': 4, 'y': 2}
    assert combat.entity_positions[ally.id] == {'x': 10, 'y': 7}
    assert ally.hp_current == 44
    assert (await post(client, headers, url, '/end-turn', command))['confusion_turn']['movement']['steps'] == 3
    for body in (release, use, move, answer):
        assert not (await post(client, headers, url, '/reaction', body)).get('reaction_prompt')
    assert rolls == [(20, 17), (8, 4), (10, 5), (6, 6), (20, 1)]
