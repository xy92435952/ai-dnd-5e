"""Native secondary sweep Shield candidates retain the paid primary attack."""
from copy import deepcopy
import json

import pytest

from services import combat_hit_maneuver_service, instant_counterspell_service
from services.combat_banishment_service import begin_banishment
from services.combat_turn_state_service import get_turn_state, save_turn_state
from services.gameplay_domain import read_gameplay_state, write_gameplay_state
from tests.integration.test_authoritative_combat_attacks import battle  # noqa: F401
from tests.integration.test_battle_master_sweeping import sweeping_battle  # noqa: F401
from tests.integration.test_enemy_shield_187 import snapshot
from tests.integration.test_incoming_rebuke_enemy_absorb_233 import add_counter_guest
from tests.integration.test_long_casting_counterspell import choice as counter_choice
from tests.integration.test_ready_enemy_weapon_shield_counters_189 import request
from tests.integration.test_sweep_effective_ac_308 import choose, enemies_by_id
from tests.integration.test_weapon_shield_counterspell_186 import recorded_dice  # noqa: F401


pytestmark = pytest.mark.integration


@pytest.mark.parametrize('mode', [
    'automatic', 'decline', 'counterspell', 'counter-counter', 'stale-root', 'child-receipt-fault', 'secondary-departs',
    'unselected', 'unchanged', 'ac-edge', 'critical', 'no-slot', 'reaction-used', 'upcast',
])
async def test_active_secondary_sweep_new_enemy_shield(client, db_session, sweeping_battle, recorded_dice,
        monkeypatch, mode):
    session, combat, hero, host, attack, _ = sweeping_battle
    url = f'/game/combat/{session.id}'
    policy = None if mode == 'unselected' else mode != 'unchanged'
    monkeypatch.setattr(combat_hit_maneuver_service, 'ENEMY_SWEEP_SHIELD_POLICY', policy, raising=False)
    hero.equipment = {'weapons': [{'name': 'Steel blade', 'type': 'melee',
        'equipped': True, 'damage': '1d8', 'damage_type': 'slashing'}]}
    hero.fighting_style = 'Defense'
    visible = mode in {'decline', 'counterspell', 'counter-counter', 'stale-root', 'child-receipt-fault', 'secondary-departs'}
    observer, guest = await add_counter_guest(db_session, session, combat, hero, position=4)
    session.game_state = {**session.game_state, 'companion_ids': [observer.id]}
    if not visible:
        observer.spell_slots = {'3rd': 0}
    enemies = deepcopy(session.game_state['enemies'])
    secondary = next(row for row in enemies if row['id'] == 'second')
    starting_slots = {'1st': 0, '3rd': 1} if mode == 'upcast' else {'1st': int(mode != 'no-slot')}
    secondary.update(char_class='Wizard', level=5, known_spells=['Shield'], prepared_spells=['Shield'],
        spell_slots=starting_slots.copy(), equipment={}, class_resources={}, conditions=[])
    secondary['derived']['ac'] = 24 if mode == 'critical' else 15
    if mode == 'reaction-used':
        save_turn_state(combat, 'second', {**get_turn_state(combat, 'second'), 'reaction_used': True})
    if mode == 'counter-counter':
        enemies.append({'id': 'backup', 'name': 'Enemy counter wizard', 'hp_current': 30, 'char_class': 'Wizard',
            'level': 5, 'known_spells': ['Counterspell'], 'prepared_spells': ['Counterspell'],
            'spell_slots': {'3rd': 1}, 'derived': {'ac': 12, 'hp_max': 30, 'spell_ability': 'int'},
            'equipment': {}, 'conditions': [], 'class_resources': {}})
        combat.turn_order = [*combat.turn_order, {'character_id': 'backup', 'name': 'Enemy counter wizard', 'is_enemy': True}]
        combat.entity_positions = {**combat.entity_positions, 'backup': {'x': 9, 'y': 7}}
    session.game_state = {**session.game_state, 'enemies': enemies}
    await db_session.commit()

    d20 = 20 if mode == 'critical' else 14 if mode == 'ac-edge' else 12
    primary_rolls = [6, 6] if mode == 'critical' else [6]
    dice, rolls = recorded_dice
    dice(d20=[d20], damage=[*primary_rolls, 5])
    opening = await request(client, 'sweep-shield-attack', url + '/attack-roll', host, attack)
    assert opening['d20'] == d20 and opening['hit'] and opening['pending_maneuver']
    selection = choose(hero, combat, opening, 'sweeping_attack', 'second')
    selected = await request(client, 'sweep-shield-selection', url + '/reaction', host, selection)
    damage = {'pending_attack_id': opening['pending_attack_id']}
    staged = await request(client, 'sweep-shield-damage', url + '/damage-roll', host, damage)
    await snapshot(db_session, session, combat, hero, observer)
    live = enemies_by_id(session)
    assert staged['total_damage'] == sum(primary_rolls) + 3
    assert staged['damage_rolls'] == [6] and staged['critical_damage_rolls'] == primary_rolls[1:]
    assert (live['target']['hp_current'], live['outside']['hp_current']) == (97 - sum(primary_rolls), 20)
    assert hero.class_resources['superiority_dice_remaining'] == 2
    assert get_turn_state(combat, hero.id)['attacks_made'] == 1
    original_rolls = [(20, d20), *((8, die) for die in primary_rolls), (8, 5)]
    assert rolls == original_rolls and staged['sweeping_attack']['damage_roll']['rolls'] == [5]
    should_pay = mode not in {'unselected', 'unchanged', 'ac-edge', 'critical', 'no-slot', 'reaction-used'}
    paid_slot = '3rd' if mode == 'upcast' else '1st'
    slots = {**starting_slots, paid_slot: 0} if should_pay else starting_slots
    assert live['second']['spell_slots'] == slots
    assert bool(get_turn_state(combat, 'second').get('reaction_used')) is (should_pay or mode == 'reaction-used')
    child = None
    if visible:
        assert staged['pending_counterspell'] and staged['pending_damage'] and staged['pending_defense']
        assert staged['sweeping_attack']['awaiting_damage'] and live['second']['hp_current'] == 20
        assert 'shield_spell' not in live['second']['conditions']
        guest_board = await request(client, 'sweep-shield-observer-board', url, guest)
        prompt = guest_board['turn_states'][observer.id]['pending_spell_reaction']
        assert prompt['enemy_sweep_shield_counterspell'] and prompt['caster_id'] == 'second'
        assert prompt['spell_level'] == 1 and prompt['reactor_character_id'] == observer.id
        host_board = await request(client, 'sweep-shield-host-board', url, host)
        assert prompt['pending_reaction_id'] not in json.dumps([staged, host_board])
        assert await request(client, 'sweep-shield-waiting-damage-replay', url + '/damage-roll', host, damage) == staged
        decline = mode in {'decline', 'secondary-departs'}
        child = counter_choice(observer, combat, prompt, 'decline' if decline else 'counterspell',
            **({} if decline else {'spell_slot_level': 3}))
        paid = await snapshot(db_session, session, combat, hero, observer)
        await request(client, 'sweep-shield-wrong-operator', url + '/reaction', host, child, status=403)
        await request(client, 'sweep-shield-wrong-target', url + '/reaction', guest,
            {**child, 'target_id': 'target'}, status=409)
        assert await snapshot(db_session, session, combat, hero, observer) == paid
        if mode == 'stale-root':
            key = f"damage:{damage['pending_attack_id']}"
            gameplay = read_gameplay_state(session)
            row = gameplay.adjudication.combat_commands[key]
            original = row.fingerprint
            row.fingerprint = '0' * 64
            write_gameplay_state(session, gameplay)
            await db_session.commit()
            corrupt = await snapshot(db_session, session, combat, hero, observer)
            await request(client, 'sweep-shield-stale-root', url + '/reaction', guest, child, status=409)
            assert await snapshot(db_session, session, combat, hero, observer) == corrupt
            assert observer.spell_slots == {'3rd': 1} and rolls == original_rolls
            gameplay = read_gameplay_state(session)
            gameplay.adjudication.combat_commands[key].fingerprint = original
            write_gameplay_state(session, gameplay)
            await db_session.commit()
            assert await snapshot(db_session, session, combat, hero, observer) == paid
        if mode == 'child-receipt-fault':
            remember_choices = instant_counterspell_service.remember_choices

            async def fail_after_child(*args, **kwargs):
                await remember_choices(*args, **kwargs)
                raise RuntimeError('sweep Shield child receipt fault')

            with monkeypatch.context() as patch:
                patch.setattr(instant_counterspell_service, 'remember_choices', fail_after_child)
                with pytest.raises(RuntimeError, match='sweep Shield child receipt fault'):
                    await client.post(url + '/reaction', headers=guest, json=child)
            assert await snapshot(db_session, session, combat, hero, observer) == paid
            assert await request(client, 'sweep-shield-rollback-damage', url + '/damage-roll', host, damage) == staged
            assert rolls == original_rolls
        if mode == 'secondary-departs':
            observer.concentration = 'Banishment'
            await begin_banishment(db_session, session=session, combat=combat, caster_id=observer.id,
                target_ids=['second'], spell_level=4, cast_id='paid-sweep-shield-departure')
            await db_session.commit()
            departed_state = await snapshot(db_session, session, combat, hero, observer)
            await request(client, 'sweep-shield-departed-caster-counter-blocked', url + '/reaction', guest,
                {**child, 'reaction_type': 'counterspell', 'spell_slot_level': 3}, status=409)
            assert await snapshot(db_session, session, combat, hero, observer) == departed_state
        elif mode == 'counterspell':
            monkeypatch.setattr(combat_hit_maneuver_service, 'ENEMY_SWEEP_SHIELD_POLICY', None)
        answer = await request(client, 'sweep-shield-observer-choice', url + '/reaction', guest, child)
        assert not answer.get('pending_counterspell')
    else:
        assert not staged.get('pending_counterspell')

    final = await request(client, 'sweep-shield-terminal-damage', url + '/damage-roll', host, damage)
    end = await snapshot(db_session, session, combat, hero, observer)
    live = enemies_by_id(session)
    blocked = mode in {'automatic', 'decline', 'counter-counter', 'upcast'}
    departed = mode == 'secondary-departs'
    countered = mode in {'counterspell', 'stale-root', 'child-receipt-fault'}
    secondary_damage = 0 if blocked or departed else 5
    assert final['total_damage'] == staged['total_damage'] and final['damage_rolls'] == [6]
    assert final['critical_damage_rolls'] == primary_rolls[1:]
    assert not any(final.get(key) for key in ('pending_counterspell', 'pending_save', 'pending_damage', 'pending_defense'))
    sweep = final['sweeping_attack']
    assert sweep['target_id'] == 'second' and sweep['attack_total'] == opening['attack_total']
    assert sweep['damage_roll']['rolls'] == [5] and sweep['total_damage'] == secondary_damage
    assert not sweep.get('awaiting_damage') and live['second']['hp_current'] == 20 - secondary_damage
    assert ('shield_spell' in live['second']['conditions']) is blocked
    assert live['second']['spell_slots'] == slots
    assert sweep['target_ac'] == (24 if mode == 'critical' else 20 if blocked else 15)
    assert sweep['hit'] is (not blocked and not departed)
    if should_pay:
        effect = sweep['enemy_shield']
        expected = 'cancelled' if departed else 'countered' if countered else 'resolved'
        assert effect['caster_id'] == 'second' and effect['outcome'] == expected
        assert effect['slot_level'] == (3 if mode == 'upcast' else 1) and effect['reaction_spent']
        if blocked:
            assert live['second']['condition_durations']['shield_spell']['spell_level'] == effect['slot_level']
    else:
        assert not sweep.get('enemy_shield')
    if mode == 'counter-counter':
        assert live['backup']['spell_slots'] == {'3rd': 0}
        assert get_turn_state(combat, 'backup')['reaction_used']
        events = sweep['enemy_shield']['counterspell_events']
        assert [(event['caster_id'], event['slot_level']) for event in events if event['kind'] == 'paid'] == [
            (observer.id, 3), ('backup', 3)]
        assert [(event['kind'], event['caster_id']) for event in events if event['kind'] != 'paid'] == [
            ('resolved', 'backup'), ('countered', observer.id)]
    assert observer.spell_slots == {'3rd': int(mode in {'decline', 'secondary-departs'})}
    assert not read_gameplay_state(session).adjudication.instant_counter_windows
    assert await request(client, 'sweep-shield-terminal-damage-replay', url + '/damage-roll', host, damage) == final
    assert await request(client, 'sweep-shield-original-selection-replay', url + '/reaction', host, selection) == selected
    assert await request(client, 'sweep-shield-original-attack-replay', url + '/attack-roll', host, attack) == selected
    if child:
        assert await request(client, 'sweep-shield-terminal-child-replay', url + '/reaction', guest, child) == answer
    assert await snapshot(db_session, session, combat, hero, observer) == end and rolls == original_rolls
