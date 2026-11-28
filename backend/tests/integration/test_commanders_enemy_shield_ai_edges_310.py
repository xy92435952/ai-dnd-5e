"""Native enlisted weapon Shield before a human's saved GWF choice."""

from copy import deepcopy

import pytest

from services.character_control_service import is_ai_controlled, set_character_control
from services.combat_command_service import combat_receipt
from services.combat_turn_state_service import get_turn_state, save_turn_state
from services.dnd_rules import calc_derived
from services.enemy_shield_service import enemy_shield_payment_choice
from services.spell_component_service import session_component_others
from tests.integration.test_ai_battle_master import battle, maneuver_battle, trip_battle  # noqa: F401
from tests.integration.test_ai_commanders import choice, setup_command
from tests.integration.test_incoming_rebuke_enemy_absorb_233 import add_counter_guest
from tests.integration.test_long_casting_counterspell import choice as spell_choice
from tests.integration.test_weapon_dice_choice import equip
from tests.integration.test_weapon_shield_counterspell_186 import recorded_dice  # noqa: F401

pytestmark = pytest.mark.integration


@pytest.mark.parametrize('counter', [False, True], ids=['shield-resolves', 'shield-countered-gwf'])
async def test_ai_command_shield_blocks_before_gwf_and_second_owned_attack(
    client, db_session, maneuver_battle, recorded_dice, monkeypatch, counter,
):
    session, combat, beneficiary, commander, host, _, _ = maneuver_battle
    url, origin, planner = await setup_command(db_session, maneuver_battle, monkeypatch, level=5)
    origin['combat_id'] = str(combat.id)
    set_character_control(session, commander, user_id=session.user_id)
    await db_session.commit()

    async def post(endpoint, payload, headers=host):
        response = await client.post(endpoint, headers=headers, json=payload)
        assert response.status_code == 200, response.text
        return response.json()

    delegated = await post(f'/game/sessions/{session.id}/characters/{commander.id}/controller',
        {'kind': 'ai', 'policy': 'assist'})
    assert delegated['controller']['kind'] == 'ai'
    await db_session.refresh(session)
    assert is_ai_controlled(session, commander) and not is_ai_controlled(session, beneficiary)
    beneficiary.level, beneficiary.char_class = 5, 'Fighter'
    beneficiary.ability_scores = {**beneficiary.ability_scores, 'str': 16}
    beneficiary.derived = calc_derived('Fighter', 5, beneficiary.ability_scores, beneficiary.subclass)
    equip(beneficiary)
    commander.fighting_style = 'Defense'
    commander.equipment = {'weapons': [{'name': 'Longsword', 'equipped': True}]}
    for member in (commander, beneficiary):
        member.known_spells = member.prepared_spells = []
        member.spell_slots = {}
    roster = deepcopy(session.game_state['enemies'])
    enemy, = roster
    enemy.update(char_class='Wizard', level=5, known_spells=['Shield'], prepared_spells=['Shield'],
        spell_slots={'1st': 1}, equipment={}, conditions=[], class_resources={})
    enemy['derived']['ac'] = 15
    session.game_state = {**session.game_state, 'enemies': roster}
    if counter:
        observer, guest = await add_counter_guest(db_session, session, combat, beneficiary, position=4)
        session.game_state = {**session.game_state,
            'companion_ids': [*session.game_state.get('companion_ids', []), observer.id]}
    save_turn_state(combat, 'target', {**get_turn_state(combat, 'target'), 'reaction_used': False})
    await db_session.commit()
    others = await session_component_others(db_session, session)
    assert enemy_shield_payment_choice(session, combat, enemy,
        {'d20': 12, 'attack_total': 18, 'target_ac': 15, 'hit': True}, component_others=others) == ('1st', 1)

    dice, rolls = recorded_dice
    dice(d20=[12, 12], damage=[1, 2, 6, 4, 5] if counter else [1, 2])
    initial = await post(url + '/ai-turn', origin)
    assert initial['pending_save'] and initial['damage'] == 0 and not rolls
    board = await client.get(url, headers=host)
    assert board.status_code == 200
    prompt = board.json()['turn_states'][beneficiary.id]['pending_commanders_attack']
    command = choice(combat, beneficiary, prompt)
    result = await post(url + '/reaction', command)
    for row in (session, combat, commander, beneficiary):
        await db_session.refresh(row)
    live, = session.game_state['enemies']
    assert live['hp_current'] == 100
    assert (live['spell_slots'], bool(get_turn_state(combat, 'target').get('reaction_used')),
        bool(result.get('pending_save'))) == ({'1st': 0}, True, counter), (
        'A legal Shield should stop the commanded hit before opening GWF.', live['spell_slots'],
        (result.get('reaction_prompt') or {}).get('trigger'), rolls)
    assert bool(result.get('pending_counterspell')) is counter and not result.get('reaction_prompt')
    assert rolls == [(20, 12)] and get_turn_state(combat, beneficiary.id)['reaction_used']
    assert ('shield_spell' in live['conditions']) is not counter
    if counter:
        board = await client.get(url, headers=guest)
        prompt = board.json()['turn_states'][observer.id]['pending_spell_reaction']
        assert prompt['caster_id'] == 'target' and prompt['spell_level'] == 1
        reply = spell_choice(observer, combat, prompt, 'counterspell', spell_slot_level=3)
        choice_result = await post(url + '/reaction', reply, guest)
        assert choice_result['pending_save'] and not choice_result.get('pending_counterspell')
        assert choice_result['reaction_effect']['resolution'] == 'weapon_dice'
        assert rolls == [(20, 12), (6, 1), (6, 2)]
        board = await client.get(url, headers=host)
        gwf = board.json()['turn_states'][beneficiary.id]['pending_weapon_dice']
        assert [part['value'] for part in gwf['dice']] == [1, 2]
        reroll = {'character_id': beneficiary.id, 'combat_id': str(combat.id), 'target_id': 'target',
            'pending_reaction_id': gwf['pending_reaction_id'], 'reaction_type': 'gwf_reroll', 'gwf_dice': [1]}
        completed = await post(url + '/reaction', reroll)
        assert not completed.get('pending_save') and await post(url + '/reaction', reroll) == completed
        replayed_counter = await post(url + '/reaction', reply, guest)
        assert not replayed_counter.get('pending_save') and not replayed_counter.get('reaction_prompt')
        assert await post(url + '/reaction', reply, guest) == replayed_counter
        assert rolls == [(20, 12), (6, 1), (6, 2), (6, 6), (8, 4)]
        await db_session.refresh(observer)
        assert observer.spell_slots == {'3rd': 0}
        result = await post(url + '/reaction', command)
    effect = result['reaction_effect']
    first = effect['attack']
    assert first['defender_reaction']['counterspelled'] is counter
    assert (first['d20'], first['attack_total'], first['target_ac'], first['hit'], effect['damage']) == (
        (12, 18, 15, True, 14) if counter else (12, 18, 20, False, 0))
    assert commander.class_resources['superiority_dice_remaining'] == 2
    paid = get_turn_state(combat, commander.id)
    assert paid['bonus_action_used'] and paid['attacks_forgone'] == paid['attacks_made'] == 1
    await db_session.refresh(session)
    await db_session.refresh(combat)
    key = f"ai-commanders:{command['pending_reaction_id']}"
    assert combat_receipt(session, key).response['commanders_result']['reaction_effect'] == effect
    assert await post(url + '/reaction', command) == result

    terminal = await post(url + '/ai-turn', origin)
    assert terminal['damage'] == (8 if counter else 0) and terminal['commanders_result']['reaction_effect'] == effect
    attack = terminal['attack_result']
    assert (attack['d20'], attack['attack_total'], attack['target_ac'], attack['hit']) == (
        (12, 18, 15, True) if counter else (12, 18, 20, False))
    await db_session.refresh(session)
    await db_session.refresh(combat)
    live, = session.game_state['enemies']
    assert live['hp_current'] == (78 if counter else 100) and live['spell_slots'] == {'1st': 0}
    paid = get_turn_state(combat, commander.id)
    assert paid['attacks_forgone'] == 1 and paid['attacks_made'] == 2
    assert combat.turn_order[combat.current_turn_index]['character_id'] == (observer.id if counter else beneficiary.id)
    assert bool(get_turn_state(combat, beneficiary.id)['reaction_used']) is counter
    assert rolls == ([(20, 12), (6, 1), (6, 2), (6, 6), (8, 4), (20, 12), (8, 5)] if counter
        else [(20, 12), (20, 12)])
    assert planner.await_count == 1
