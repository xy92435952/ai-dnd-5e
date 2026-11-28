"""Native Commander's Strike rounds preserve a paid NPC Shield and both parent receipts."""
from copy import deepcopy
import json

import pytest

from services import instant_counterspell_service
from services.combat_commanders_service import FRAME, PROMPT
from services.combat_command_service import combat_receipt
from services.combat_turn_state_service import get_turn_state
from services.dnd_rules import calc_derived
from services.enemy_shield_service import enemy_shield_payment_choice
from services.gameplay_domain import read_gameplay_state, write_gameplay_state
from services.spell_component_service import session_component_others
from tests.integration.test_commanders_strike import begin
from tests.integration.test_cross_character_ready import cross_ready, incoming_battle  # noqa: F401
from tests.integration.test_enemy_commanders_weapon_absorb_302 import add_third_operator
from tests.integration.test_enemy_shield_187 import snapshot
from tests.integration.test_long_casting_counterspell import choice as counter_choice
from tests.integration.test_movement_incoming_reactions import choice
from tests.integration.test_ready_enemy_weapon_shield_counters_189 import request
from tests.integration.test_weapon_shield_counterspell_186 import recorded_dice  # noqa: F401

pytestmark = pytest.mark.integration
FIRST_ROLL = [(20, 11)]
HIT_ROLLS = [*FIRST_ROLL, (8, 4), (10, 3)]


@pytest.mark.parametrize('mode', [
    'empty-slot', 'automatic', 'decline', 'counterspell', 'counter-counter', 'stale-parent', 'child-receipt-fault',
])
async def test_enemy_shield_resolves_before_commanded_damage_and_refreshes_both_receipts(client, db_session,
        cross_ready, recorded_dice, monkeypatch, mode):
    session, commander, attacker, combat, _, host, guest = cross_ready
    url, declaration = await begin(client, db_session, cross_ready, declare=False)
    for character in (commander, attacker):
        character.known_spells = character.prepared_spells = []
        character.spell_slots = {}
    attacker.ability_scores = {**attacker.ability_scores, 'str': 16}
    attacker.derived = calc_derived('Fighter', attacker.level, attacker.ability_scores, attacker.subclass)
    attacker.fighting_style = 'Defense'
    has_shield = mode != 'empty-slot'
    visible = mode not in {'empty-slot', 'automatic'}
    countered = mode in {'counterspell', 'stale-parent', 'child-receipt-fault'}
    observer, viewer = await add_third_operator(db_session, session, combat, commander)
    observer.spell_slots = {'3rd': int(visible)}
    enemy, = deepcopy(session.game_state['enemies'])
    enemy_id = enemy['id']
    enemy.update(char_class='Wizard', level=5, known_spells=['Shield'], prepared_spells=['Shield'],
        spell_slots={'1st': int(has_shield)}, conditions=[], equipment={}, class_resources={})
    enemy['derived']['ac'] = 15
    enemies = [enemy]
    if mode == 'counter-counter':
        enemies.append({'id': 'backup', 'name': 'Enemy counter wizard', 'hp_current': 30, 'char_class': 'Wizard',
            'level': 5, 'known_spells': ['Counterspell'], 'prepared_spells': ['Counterspell'],
            'spell_slots': {'3rd': 1}, 'derived': {'ac': 12, 'hp_max': 30, 'spell_ability': 'int'},
            'equipment': {}, 'conditions': [], 'class_resources': {}})
        combat.turn_order = [*combat.turn_order, {'character_id': 'backup', 'name': 'Enemy counter wizard',
            'is_enemy': True}]
        combat.entity_positions = {**combat.entity_positions, 'backup': {'x': 9, 'y': 7}}
    session.game_state = {**session.game_state, 'enemies': enemies}
    await db_session.commit()
    others = await session_component_others(db_session, session)
    eligibility = enemy_shield_payment_choice(session, combat, enemy,
        {'d20': 11, 'attack_total': 18, 'target_ac': 15, 'hit': True}, component_others=others)
    assert eligibility == (('1st', 1) if has_shield else None)

    dice, rolls = recorded_dice
    dice(d20=[11], damage=[4, 3])
    characters = (commander, attacker, observer)
    await request(client, 'commanded-shield-wrong-declarer', url + '/maneuver', guest, declaration, status=403)
    opening = await request(client, 'commanded-shield-declaration', url + '/maneuver', host, declaration)
    assert opening['pending_save'] and opening.get('reaction_prompt') is None and not rolls
    board = await request(client, 'commanded-shield-attacker-board', url, guest)
    prompt = board['turn_states'][attacker.id][PROMPT]
    attack = {**choice(attacker, combat, prompt, 'commanders_melee'), 'target_id': enemy_id}
    initial = await snapshot(db_session, session, combat, *characters)
    for headers in (host, viewer):
        await request(client, 'commanded-shield-wrong-attacker', url + '/reaction', headers, attack, status=403)
    assert await snapshot(db_session, session, combat, *characters) == initial and not rolls
    assert commander.class_resources['superiority_dice_remaining'] == 3
    assert not get_turn_state(combat, attacker.id).get('reaction_used')

    result = await request(client, 'commanded-shield-original-weapon', url + '/reaction', guest, attack)
    paid = await snapshot(db_session, session, combat, *characters)
    live = session.game_state['enemies'][0]
    assert commander.class_resources['superiority_dice_remaining'] == 3
    assert get_turn_state(combat, commander.id)['bonus_action_used']
    assert get_turn_state(combat, commander.id)['attacks_forgone'] == 1
    assert get_turn_state(combat, attacker.id)['reaction_used']
    assert get_turn_state(combat, attacker.id)['attacks_made'] == 2
    assert result['reaction_effect']['attack']['d20'] == 11
    assert result['reaction_effect']['attack']['attack_total'] == 18

    if visible:
        assert (live['hp_current'], live['spell_slots'], bool(get_turn_state(combat, enemy_id).get('reaction_used')),
            bool(result.get('pending_counterspell'))) == (30, {'1st': 0}, True, True), (mode, result, rolls)
        assert result.get('pending_defense') and not result.get('pending_damage')
        effect = result['reaction_effect']
        assert not effect.get('damage') and not effect.get('damage_roll') and not effect.get('maneuver_damage')
        shield = effect['enemy_shield']
        assert shield['type'] == 'shield' and shield['caster_id'] == enemy_id and shield['slot_level'] == 1
        assert rolls == FIRST_ROLL and 'shield_spell' not in live['conditions']
        assert observer.spell_slots == {'3rd': 1} and not get_turn_state(combat, observer.id).get('reaction_used')
        counter_board = await request(client, 'commanded-shield-observer-board', url, viewer)
        prompt = counter_board['turn_states'][observer.id]['pending_spell_reaction']
        assert prompt['caster_id'] == enemy_id and prompt['reactor_character_id'] == observer.id
        assert prompt['spell_level'] == 1 and prompt['options'][0]['spell_slot_level'] == 3
        choice_id = prompt['pending_reaction_id']
        for headers in (host, guest):
            hidden = await request(client, 'commanded-shield-other-board', url, headers)
            assert choice_id not in json.dumps(hidden)
        waiting_declaration = await request(client, 'commanded-shield-replay-waiting-root', url + '/maneuver', host, declaration)
        assert waiting_declaration['pending_save'] and choice_id not in json.dumps([result, waiting_declaration])
        assert await request(client, 'commanded-shield-replay-waiting-attack', url + '/reaction', guest, attack) == result
        decline = mode == 'decline'
        decision = counter_choice(observer, combat, prompt, 'decline' if decline else 'counterspell',
            **({} if decline else {'spell_slot_level': 3}))
        for headers in (host, guest):
            await request(client, 'commanded-shield-wrong-reactor', url + '/reaction', headers, decision, status=403)
        await request(client, 'commanded-shield-wrong-caster', url + '/reaction', viewer,
            {**decision, 'target_id': commander.id}, status=409)
        assert await snapshot(db_session, session, combat, *characters) == paid and rolls == FIRST_ROLL

        if mode == 'stale-parent':
            for key in (f"maneuver:{declaration['request_id']}", f"reaction:{attack['pending_reaction_id']}"):
                gameplay = read_gameplay_state(session)
                receipt = gameplay.adjudication.combat_commands[key]
                original = receipt.fingerprint
                receipt.fingerprint = '0' * 64
                write_gameplay_state(session, gameplay)
                await db_session.commit()
                corrupt = await snapshot(db_session, session, combat, *characters)
                await request(client, 'commanded-shield-corrupt-parent', url + '/reaction', viewer, decision, status=409)
                assert await snapshot(db_session, session, combat, *characters) == corrupt
                assert observer.spell_slots == {'3rd': 1} and rolls == FIRST_ROLL
                gameplay = read_gameplay_state(session)
                gameplay.adjudication.combat_commands[key].fingerprint = original
                write_gameplay_state(session, gameplay)
                await db_session.commit()
            assert await snapshot(db_session, session, combat, *characters) == paid

        if mode == 'child-receipt-fault':
            remember = instant_counterspell_service.remember_choices

            async def fail_after_write(*args, **kwargs):
                await remember(*args, **kwargs)
                raise RuntimeError('commanded Shield child receipt fault')

            with monkeypatch.context() as patch:
                patch.setattr(instant_counterspell_service, 'remember_choices', fail_after_write)
                with pytest.raises(RuntimeError, match='commanded Shield child receipt fault'):
                    await client.post(url + '/reaction', headers=viewer, json=decision)
            assert await snapshot(db_session, session, combat, *characters) == paid
            assert await request(client, 'commanded-shield-recovered-wait', url + '/reaction', guest, attack) == result
            assert rolls == HIT_ROLLS and observer.spell_slots == {'3rd': 1}
            dice(d20=[11], damage=[4, 3])

        answer = await request(client, 'commanded-shield-observer-choice', url + '/reaction', viewer, decision)
        assert not answer.get('pending_counterspell')
    else:
        assert not result.get('pending_counterspell') and not result.get('pending_save')

    terminal = await request(client, 'commanded-shield-terminal-attack', url + '/reaction', guest, attack)
    root = await request(client, 'commanded-shield-terminal-declaration', url + '/maneuver', host, declaration)
    end = await snapshot(db_session, session, combat, *characters)
    live = session.game_state['enemies'][0]
    blocked = has_shield and not countered
    effect = terminal['reaction_effect']
    roll = effect['attack']
    assert (roll['d20'], roll['attack_total'], roll['target_ac'], roll['hit']) == (
        11, 18, 20 if blocked else 15, not blocked)
    assert not any(body.get(flag) for body in (terminal, root)
        for flag in ('pending_counterspell', 'pending_defense', 'pending_damage', 'pending_save'))
    assert effect['damage'] == (0 if blocked else 10) and live['hp_current'] == (30 if blocked else 20)
    if has_shield:
        shield = roll['defender_reaction']
        assert shield['type'] == 'shield' and shield['caster_id'] == enemy_id and shield['slot_level'] == 1
        assert shield['hit_blocked'] is blocked and shield['counterspelled'] is countered
    assert ('shield_spell' in live['conditions']) is blocked and live['spell_slots'] == {'1st': 0}
    assert bool(get_turn_state(combat, enemy_id).get('reaction_used')) is has_shield
    if blocked:
        assert not effect.get('damage_roll') and not effect.get('maneuver_damage') and rolls == FIRST_ROLL
        assert live['condition_durations']['shield_spell']['expires_on'] == 'turn_start'
    else:
        expected_rolls = HIT_ROLLS + HIT_ROLLS[1:] if mode == 'child-receipt-fault' else HIT_ROLLS
        assert effect['damage_roll']['rolls'] == [4] and effect['maneuver_damage']['rolls'] == [3]
        assert effect['damage_type'] == 'slashing' and rolls == expected_rolls
    assert FRAME not in get_turn_state(combat, commander.id)
    assert commander.class_resources['superiority_dice_remaining'] == 3
    assert get_turn_state(combat, commander.id)['attacks_forgone'] == 1
    assert get_turn_state(combat, attacker.id)['reaction_used']
    assert not read_gameplay_state(session).adjudication.instant_counter_windows
    if visible:
        assert observer.spell_slots == {'3rd': int(decline)}
        assert bool(get_turn_state(combat, observer.id).get('reaction_used')) is not decline
        assert combat_receipt(session, f"reaction:{decision['pending_reaction_id']}").actor_character_id == observer.id
        assert await request(client, 'commanded-shield-exact-child', url + '/reaction', viewer, decision) == answer
    if mode == 'counter-counter':
        assert session.game_state['enemies'][1]['spell_slots'] == {'3rd': 0}
        assert get_turn_state(combat, 'backup')['reaction_used']
    assert combat_receipt(session, f"maneuver:{declaration['request_id']}").actor_character_id == commander.id
    assert combat_receipt(session, f"reaction:{attack['pending_reaction_id']}").actor_character_id == attacker.id
    counts = list(rolls)
    assert await request(client, 'commanded-shield-exact-declaration', url + '/maneuver', host, declaration) == root
    assert await request(client, 'commanded-shield-exact-weapon', url + '/reaction', guest, attack) == terminal
    assert await snapshot(db_session, session, combat, *characters) == end and rolls == counts
