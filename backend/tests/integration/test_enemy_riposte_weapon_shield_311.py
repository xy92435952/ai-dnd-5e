"""Enemy Shield interrupting a native Battle Master Riposte after a saved melee miss."""
from copy import deepcopy
import json

import pytest

from services import instant_counterspell_service
from services.ai_counterspell_service import identity
from services.combat_command_service import combat_receipt
from services.combat_death_save_service import turn_token
from services.combat_turn_state_service import get_turn_state
from services.dnd_rules import calc_derived
from services.enemy_shield_service import enemy_shield_payment_choice
from services.gameplay_domain import read_gameplay_state, write_gameplay_state
from tests.integration.test_battle_master_riposte import prepare
from tests.integration.test_enemy_riposte_weapon_absorb_303 import add_operators
from tests.integration.test_enemy_shield_187 import snapshot
from tests.integration.test_incoming_attack_timing import incoming_battle  # noqa: F401
from tests.integration.test_long_casting_counterspell import choice as counter_choice
from tests.integration.test_ready_enemy_weapon_shield_counters_189 import request
from tests.integration.test_weapon_shield_counterspell_186 import recorded_dice  # noqa: F401

pytestmark = pytest.mark.integration


@pytest.mark.parametrize('mode', [
    'empty-slot', 'automatic', 'decline', 'counterspell', 'counter-counter', 'stale-parents', 'child-receipt-fault',
    'shield-countered-gwf',
])
async def test_enemy_shield_can_interrupt_original_riposte_before_weapon_damage(client, db_session, incoming_battle,
        recorded_dice, monkeypatch, mode):
    session, hero, combat, host, planner = incoming_battle
    url = f'/game/combat/{session.id}'
    await prepare(db_session, incoming_battle, level=3)
    observer, fighter, viewer = await add_operators(db_session, session, combat, hero)
    hero.fighting_style, hero.feats = 'Defense', []
    hero.equipment = {'weapons': [{'name': 'Longsword', 'equipped': True}]}
    weapon_dice = mode == 'shield-countered-gwf'
    if weapon_dice:
        hero.fighting_style = 'Great Weapon Fighting'
        hero.equipment = {'weapons': [{'name': 'Greatsword', 'equipped': True}]}
        hero.derived = {**calc_derived('Fighter', hero.level, hero.ability_scores, hero.subclass,
            fighting_style=hero.fighting_style), 'hp_max': 30, 'ac': 14}
    eligible = mode != 'empty-slot'
    visible = mode not in {'empty-slot', 'automatic'}
    if not visible:
        observer.spell_slots = {'3rd': 0}
    enemy, = deepcopy(session.game_state['enemies'])
    enemy_id = enemy['id']
    enemy.update(char_class='Wizard', level=5, known_spells=['Shield'], prepared_spells=['Shield'],
        spell_slots={'1st': int(eligible)}, equipment={}, class_resources={}, conditions=[])
    enemy['derived'].update(ac=14, resistances=[], damage_resistances=[])
    enemies = [enemy]
    if mode == 'counter-counter':
        enemies.append({'id': 'backup', 'name': 'Enemy counter wizard', 'hp_current': 30, 'char_class': 'Wizard', 'level': 5,
            'known_spells': ['Counterspell'], 'prepared_spells': ['Counterspell'], 'spell_slots': {'3rd': 1},
            'derived': {'ac': 12, 'hp_max': 30, 'spell_ability': 'int'}, 'equipment': {}, 'conditions': [], 'class_resources': {}})
        combat.turn_order = [*combat.turn_order, {'character_id': 'backup', 'name': 'Enemy counter wizard', 'is_enemy': True}]
        combat.entity_positions = {**combat.entity_positions, 'backup': {'x': 8, 'y': 7}}
    session.game_state = {**session.game_state, 'enemies': enemies}
    await db_session.commit()
    assert enemy_shield_payment_choice(session, combat, enemy,
        {'d20': 12, 'attack_total': 17, 'target_ac': 14, 'hit': True}) == (('1st', 1) if eligible else None)

    recorder, rolls = recorded_dice
    initial_rolls = [(20, 1), (20, 12)]
    damage_rolls = [(6, 1), (6, 2), (6, 5), (8, 4)] if weapon_dice else [(8, 6), (8, 4)]
    recorder(d20=[1, 12, 2], damage=[die for _, die in damage_rolls])
    ai = {'combat_id': combat.id, 'expected_turn_token': turn_token(combat)}
    opening = await request(client, 'riposte-shield-original-ai', url + '/ai-turn', host, ai)
    before = await snapshot(db_session, session, combat, hero, observer)
    ai_receipt_key = identity(combat.id, ai['expected_turn_token'])
    assert combat_receipt(session, ai_receipt_key).actor_character_id == enemy_id
    assert await request(client, 'riposte-shield-original-miss-replay', url + '/ai-turn', host, ai) == opening
    board = await request(client, 'riposte-shield-fighter-board', url, fighter)
    prompt = board['turn_states'][hero.id]['pending_riposte']
    assert prompt['trigger'] == 'melee_attack_missed' and opening['attack_result']['d20'] == 1
    assert prompt['pending_reaction_id'] not in json.dumps(opening)
    assert get_turn_state(combat, enemy_id)['ai_attack_continuation']['attacks_completed'] == 1
    assert rolls == [(20, 1)] and planner.await_count == 1 and hero.hp_current == 30
    riposte = {'character_id': hero.id, 'combat_id': combat.id, 'target_id': enemy_id,
        'reaction_type': 'riposte', 'pending_reaction_id': prompt['pending_reaction_id']}
    await request(client, 'riposte-shield-wrong-fighter', url + '/reaction', host, riposte, status=403)
    assert await snapshot(db_session, session, combat, hero, observer) == before

    staged = await request(client, 'riposte-shield-original-riposte', url + '/reaction', fighter, riposte)
    paid = await snapshot(db_session, session, combat, hero, observer)
    raw = session.game_state['enemies'][0]
    assert hero.class_resources['superiority_dice_remaining'] == 2 and hero.hp_current == 30
    hero_state = get_turn_state(combat, hero.id)
    assert hero_state['reaction_used'] and hero_state['attacks_made'] == 2 and hero_state['bonus_action_used']
    observed = (raw['hp_current'], raw['spell_slots'], bool(get_turn_state(combat, enemy_id).get('reaction_used')),
        bool(staged.get('pending_counterspell')))
    expected = (100 if eligible else 87, {'1st': 0}, eligible, visible)
    assert observed == expected, ('NPC Shield was skipped on Riposte.', mode, observed, rolls, staged['reaction_effect'])
    original_effect = staged['reaction_effect']
    assert original_effect['trigger_attack']['d20'] == 1 and not original_effect['trigger_attack']['hit']
    assert original_effect['attack']['d20'] == 12 and original_effect['attack']['attack_total'] == 17
    countered = mode in {'counterspell', 'stale-parents', 'shield-countered-gwf'}
    if visible:
        assert original_effect['attack']['hit'] and original_effect['attack']['target_ac'] == 14
        assert original_effect['damage'] is None and original_effect.get('damage_roll') is None
        assert original_effect.get('riposte') is None and rolls == initial_rolls
        assert staged.get('pending_defense') and not staged.get('pending_damage')
        assert 'shield_spell' not in raw['conditions'] and observer.spell_slots == {'3rd': 1}
        counter_board = await request(client, 'riposte-shield-observer-board', url, viewer)
        counter = counter_board['turn_states'][observer.id]['pending_spell_reaction']
        assert (counter['caster_id'], counter['spell_level'], counter['reactor_character_id']) == (enemy_id, 1, observer.id)
        assert counter['spell_name'] in {'Shield', '护盾术'}
        waiting = await request(client, 'riposte-shield-paused-ai', url + '/ai-turn', host, ai)
        assert waiting['pending_counterspell'] and not waiting.get('reaction_prompt')
        assert counter['pending_reaction_id'] not in json.dumps([waiting, staged])
        assert await request(client, 'riposte-shield-paused-ai-exact', url + '/ai-turn', host, ai) == waiting
        assert await request(client, 'riposte-shield-paused-attack-exact', url + '/reaction', fighter, riposte) == staged
        decline = mode in {'decline', 'child-receipt-fault'}
        child = counter_choice(observer, combat, counter, 'decline' if decline else 'counterspell',
            **({} if decline else {'spell_slot_level': 3}))
        for unauthorized in (host, fighter):
            await request(client, 'riposte-shield-unauthorized-counter', url + '/reaction', unauthorized, child, status=403)
        await request(client, 'riposte-shield-counter-wrong-target', url + '/reaction', viewer,
            {**child, 'target_id': hero.id}, status=409)
        assert await snapshot(db_session, session, combat, hero, observer) == paid and rolls == initial_rolls

        if mode == 'stale-parents':
            for key in (f"reaction:{riposte['pending_reaction_id']}", ai_receipt_key):
                gameplay = read_gameplay_state(session)
                fingerprint = gameplay.adjudication.combat_commands[key].fingerprint
                gameplay.adjudication.combat_commands[key].fingerprint = '0' * 64
                write_gameplay_state(session, gameplay)
                await db_session.commit()
                corrupted = await snapshot(db_session, session, combat, hero, observer)
                await request(client, 'riposte-shield-stale-counter-parent', url + '/reaction', viewer, child, status=409)
                await request(client, 'riposte-shield-stale-ai-parent', url + '/ai-turn', host, ai, status=409)
                assert await snapshot(db_session, session, combat, hero, observer) == corrupted
                assert observer.spell_slots == {'3rd': 1} and rolls == initial_rolls
                gameplay = read_gameplay_state(session)
                gameplay.adjudication.combat_commands[key].fingerprint = fingerprint
                write_gameplay_state(session, gameplay)
                await db_session.commit()
            assert await snapshot(db_session, session, combat, hero, observer) == paid
        if mode == 'child-receipt-fault':
            remember_choices = instant_counterspell_service.remember_choices

            async def fail_after_child_receipt(*args, **kwargs):
                await remember_choices(*args, **kwargs)
                raise RuntimeError('riposte Shield child receipt fault')

            with monkeypatch.context() as patch:
                patch.setattr(instant_counterspell_service, 'remember_choices', fail_after_child_receipt)
                with pytest.raises(RuntimeError, match='riposte Shield child receipt fault'):
                    await client.post(url + '/reaction', headers=viewer, json=child)
            assert await snapshot(db_session, session, combat, hero, observer) == paid
            assert await request(client, 'riposte-shield-rolled-back-ai', url + '/ai-turn', host, ai) == waiting
            assert rolls == initial_rolls
        answer = await request(client, 'riposte-shield-third-counter', url + '/reaction', viewer, child)
        assert not answer.get('pending_counterspell')
        if weapon_dice:
            assert answer.get('pending_save') and not answer.get('reaction_prompt')
            gwf_board = await request(client, 'riposte-shield-observer-cannot-reroll', url, fighter)
            gwf = gwf_board['turn_states'][hero.id]['pending_weapon_dice']
            assert [die['value'] for die in gwf['dice']] == [1, 2] and rolls == [*initial_rolls, *damage_rolls[:2]]
            weapon = {**riposte, 'pending_reaction_id': gwf['pending_reaction_id'],
                'reaction_type': 'gwf_reroll', 'gwf_dice': [1]}
            weapon_response = await request(client, 'riposte-shield-fighter-reroll', url + '/reaction', fighter, weapon)
            assert not weapon_response.get('pending_save')
            assert await request(client, 'riposte-shield-reroll-exact', url + '/reaction', fighter, weapon) == weapon_response
            answer = await request(client, 'riposte-shield-original-counter-after-reroll', url + '/reaction', viewer, child)
            assert not answer.get('pending_save') and not answer.get('reaction_prompt')

    terminal_riposte = await request(client, 'riposte-shield-terminal-riposte', url + '/reaction', fighter, riposte)
    blocked = eligible and not countered
    damage = 0 if blocked else 13
    effect = terminal_riposte['reaction_effect']
    attack = effect['attack']
    assert (attack['d20'], attack['attack_total'], attack['target_ac'], attack['hit']) == (12, 17, 19 if blocked else 14, not blocked)
    assert effect['damage'] == damage and not terminal_riposte.get('pending_counterspell')
    if eligible:
        defense = attack['defender_reaction']
        assert defense['slot_level'] == 1 and defense['type'] == 'shield' and defense['caster_id'] == enemy_id
        assert defense['hit_blocked'] is blocked and defense['counterspelled'] is countered
    if blocked:
        assert effect['riposte'] is None and effect.get('damage_roll') is None
    else:
        assert effect['riposte']['total'] == 4 and effect['raw_damage'] == 13
        assert effect['damage_roll']['rolls'] == ([1, 5] if weapon_dice else [6])

    await snapshot(db_session, session, combat, hero, observer)
    raw = session.game_state['enemies'][0]
    assert raw['hp_current'] == 100 - damage and raw['spell_slots'] == {'1st': 0}
    assert ('shield_spell' in raw['conditions']) is blocked
    if blocked:
        assert raw['condition_durations']['shield_spell']['expires_on'] == 'turn_start'
    assert get_turn_state(combat, hero.id)['reaction_used'] and hero.class_resources['superiority_dice_remaining'] == 2
    assert get_turn_state(combat, enemy_id)['ai_attack_continuation']['attacks_completed'] == 1
    if visible:
        assert observer.spell_slots == {'3rd': int(decline)}
        assert bool(get_turn_state(combat, observer.id).get('reaction_used')) is not decline
        if mode == 'counter-counter':
            assert session.game_state['enemies'][1]['spell_slots'] == {'3rd': 0}
            assert get_turn_state(combat, 'backup')['reaction_used']
    assert not read_gameplay_state(session).adjudication.instant_counter_windows
    assert rolls == (initial_rolls if blocked else [*initial_rolls, *damage_rolls])

    terminal_ai = await request(client, 'riposte-shield-original-ai-resumes', url + '/ai-turn', host, ai)
    end = await snapshot(db_session, session, combat, hero, observer)
    assert not terminal_ai.get('reaction_prompt') and not terminal_ai.get('pending_counterspell')
    assert get_turn_state(combat, enemy_id)['attacks_made'] == 2
    assert turn_token(combat) != ai['expected_turn_token']
    assert hero.hp_current == 30 and hero.class_resources['superiority_dice_remaining'] == 2
    if eligible:
        assert await request(client, 'riposte-shield-terminal-ai-exact', url + '/ai-turn', host, ai) == terminal_ai
    if visible:
        assert combat_receipt(session, f"reaction:{child['pending_reaction_id']}").actor_character_id == observer.id
        assert await request(client, 'riposte-shield-child-exact', url + '/reaction', viewer, child) == answer
    assert combat_receipt(session, f"reaction:{riposte['pending_reaction_id']}").actor_character_id == hero.id
    assert await request(client, 'riposte-shield-terminal-riposte-exact', url + '/reaction', fighter, riposte) == terminal_riposte
    assert await snapshot(db_session, session, combat, hero, observer) == end
    assert rolls == [*initial_rolls, *([] if blocked else damage_rolls), (20, 2)] and planner.await_count == 1
