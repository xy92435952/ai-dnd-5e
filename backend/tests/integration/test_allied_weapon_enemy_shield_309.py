"""Native delegated weapon attacks keep the original hit roll through an NPC Shield."""
from copy import deepcopy
import json

import pytest

from services import instant_counterspell_service
from services.ai_counterspell_service import identity
from services.character_control_service import set_character_control
from services.combat_command_service import combat_receipt
from services.combat_turn_state_service import get_turn_state, save_turn_state
from services.enemy_shield_service import enemy_shield_payment_choice
from services.gameplay_domain import read_gameplay_state, write_gameplay_state
from services.spell_component_service import session_component_others
from tests.integration.test_ai_battle_master import battle, maneuver_battle, setup_ai, trip_battle  # noqa: F401
from tests.integration.test_enemy_shield_187 import snapshot
from tests.integration.test_incoming_rebuke_enemy_absorb_233 import add_counter_guest
from tests.integration.test_long_casting_counterspell import choice
from tests.integration.test_ready_enemy_weapon_shield_counters_189 import request
from tests.integration.test_weapon_shield_counterspell_186 import recorded_dice  # noqa: F401

pytestmark = pytest.mark.integration


def enemy_by_id(session, enemy_id):
    return next(enemy for enemy in session.game_state['enemies'] if enemy['id'] == enemy_id)


@pytest.mark.parametrize('mode', [
    'empty-slot', 'automatic', 'decline', 'counterspell', 'counter-counter', 'stale-root', 'child-receipt-fault',
])
async def test_delegated_enemy_shield_resolves_before_hit_damage_and_preserves_extra_attack(client, db_session,
        maneuver_battle, recorded_dice, monkeypatch, mode):
    session, combat, hero, actor, host, _, _ = maneuver_battle
    visible = mode not in {'empty-slot', 'automatic'}
    has_shield = mode != 'empty-slot'
    countered = mode in {'counterspell', 'stale-root', 'child-receipt-fault'}
    url, ai, planner = await setup_ai(db_session, maneuver_battle, monkeypatch, 'distracting',
        level=5 if visible else 3)
    ai = {**ai, 'combat_id': str(combat.id)}
    set_character_control(session, actor, user_id=session.user_id)
    await db_session.commit()
    delegated = await request(client, 'ai-shield-delegate', f'/game/sessions/{session.id}/characters/{actor.id}/controller',
        host, {'kind': 'ai', 'policy': 'assist'})
    assert delegated['controller']['kind'] == 'ai'
    await db_session.refresh(session)
    actor.equipment = {'weapons': [{'name': 'Longsword', 'equipped': True}]}
    actor.fighting_style = 'Defense'
    hero.known_spells = hero.prepared_spells = actor.known_spells = actor.prepared_spells = []
    observer, guest = await add_counter_guest(db_session, session, combat, hero, position=4)
    observer.spell_slots = {'3rd': int(visible)}
    initiative = {row['character_id']: row for row in combat.turn_order}
    combat.turn_order = [initiative[key] for key in ('target', observer.id, actor.id, hero.id)]
    session.game_state = {**session.game_state, 'companion_ids': [actor.id, observer.id]}
    enemies = deepcopy(session.game_state['enemies'])
    target, = enemies
    target.update(char_class='Wizard', level=5, known_spells=['Shield'], prepared_spells=['Shield'],
        spell_slots={'1st': int(has_shield)}, equipment={}, class_resources={}, conditions=[])
    target['derived']['ac'] = 15
    save_turn_state(combat, 'target', {**get_turn_state(combat, 'target'), 'reaction_used': False})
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

    d20 = 12 if visible else 13
    others = await session_component_others(db_session, session)
    eligibility = enemy_shield_payment_choice(session, combat, target,
        {'d20': d20, 'attack_total': 18, 'target_ac': 15, 'hit': True}, component_others=others)
    assert eligibility == (('1st', 1) if has_shield else None)
    set_dice, rolls = recorded_dice
    set_dice(d20=[d20, 15], damage=[6, 5, 4])
    first_roll = [(20, d20)]
    started = await snapshot(db_session, session, combat, actor, observer)
    await request(client, 'ai-shield-wrong-driver', url + '/ai-turn', guest, ai, status=403)
    assert await snapshot(db_session, session, combat, actor, observer) == started and not rolls
    staged = await request(client, 'ai-shield-original', url + '/ai-turn', host, ai)
    paid = await snapshot(db_session, session, combat, actor, observer)
    live = enemy_by_id(session, 'target')
    assert staged['attack_result']['d20'] == d20 and staged['attack_result']['attack_total'] == 18
    assert planner.await_count == 1
    terminal = staged

    if visible:
        assert staged.get('pending_counterspell') and staged.get('pending_defense') and staged['damage'] == 0, staged
        assert not staged.get('pending_damage') and not staged.get('damage_roll')
        assert staged['reaction_effect']['type'] == 'shield' and staged['reaction_effect']['slot_level'] == 1
        assert live['hp_current'] == 100 and live['spell_slots'] == {'1st': 0}
        assert get_turn_state(combat, 'target')['reaction_used'] and 'shield_spell' not in live['conditions']
        assert rolls == first_roll and actor.class_resources['superiority_dice_remaining'] == 3
        assert not staged['maneuver_results'] and get_turn_state(combat, actor.id)['attacks_made'] == 1
        board = await request(client, 'ai-shield-guest-board', url, guest)
        prompt = board['turn_states'][observer.id]['pending_spell_reaction']
        assert prompt['caster_id'] == 'target' and prompt['reactor_character_id'] == observer.id
        assert prompt['spell_level'] == 1 and prompt['options'][0]['spell_slot_level'] == 3
        host_board = await request(client, 'ai-shield-host-board', url, host)
        assert prompt['pending_reaction_id'] not in json.dumps([staged, host_board])
        assert await request(client, 'ai-shield-original-while-paused', url + '/ai-turn', host, ai) == staged
        decline = mode == 'decline'
        child = choice(observer, combat, prompt, 'decline' if decline else 'counterspell',
            **({} if decline else {'spell_slot_level': 3}))
        await request(client, 'ai-shield-wrong-controller', url + '/reaction', host, child, status=403)
        await request(client, 'ai-shield-wrong-caster', url + '/reaction', guest,
            {**child, 'target_id': hero.id}, status=409)
        assert await snapshot(db_session, session, combat, actor, observer) == paid and rolls == first_roll

        if mode == 'stale-root':
            key = identity(str(combat.id), ai['expected_turn_token'])
            gameplay = read_gameplay_state(session)
            fingerprint = gameplay.adjudication.combat_commands[key].fingerprint
            gameplay.adjudication.combat_commands[key].fingerprint = '0' * 64
            write_gameplay_state(session, gameplay)
            await db_session.commit()
            corrupt = await snapshot(db_session, session, combat, actor, observer)
            await request(client, 'ai-shield-corrupt-root-refused', url + '/ai-turn', host, ai, status=409)
            await request(client, 'ai-shield-corrupt-child-refused', url + '/reaction', guest, child, status=409)
            assert await snapshot(db_session, session, combat, actor, observer) == corrupt and rolls == first_roll
            gameplay = read_gameplay_state(session)
            gameplay.adjudication.combat_commands[key].fingerprint = fingerprint
            write_gameplay_state(session, gameplay)
            await db_session.commit()
            assert await snapshot(db_session, session, combat, actor, observer) == paid

        if mode == 'child-receipt-fault':
            remember = instant_counterspell_service.remember_choices

            async def fail_after_child(*args, **kwargs):
                await remember(*args, **kwargs)
                raise RuntimeError('delegated shield child receipt fault')

            with monkeypatch.context() as patch:
                patch.setattr(instant_counterspell_service, 'remember_choices', fail_after_child)
                with pytest.raises(RuntimeError, match='delegated shield child receipt fault'):
                    await client.post(url + '/reaction', headers=guest, json=child)
            assert await snapshot(db_session, session, combat, actor, observer) == paid
            assert await request(client, 'ai-shield-rolled-back-root', url + '/ai-turn', host, ai) == staged
            assert planner.await_count == 1 and rolls == first_roll
        answer = await request(client, 'ai-shield-child-resolution', url + '/reaction', guest, child)
        resolved = await snapshot(db_session, session, combat, actor, observer)
        live = enemy_by_id(session, 'target')
        assert not answer.get('pending_counterspell') and answer['ai_turn_resumable']
        assert live['hp_current'] == 100 and not answer.get('damage')
        assert (answer['attack_result']['target_ac'], answer['attack_result']['hit']) == (
            (15, True) if countered else (20, False))
        assert answer['reaction_effect']['outcome'] == ('countered' if countered else 'resolved')
        assert ('shield_spell' in live['conditions']) is not countered
        assert observer.spell_slots == {'3rd': int(decline)}
        assert bool(get_turn_state(combat, observer.id).get('reaction_used')) is not decline
        assert get_turn_state(combat, actor.id)['attacks_made'] == 1
        assert actor.class_resources['superiority_dice_remaining'] == 3 and rolls == first_roll
        assert combat_receipt(session, f"reaction:{child['pending_reaction_id']}").actor_character_id == observer.id
        assert await request(client, 'ai-shield-repeat-child-before-extra', url + '/reaction', guest, child) == answer
        assert await snapshot(db_session, session, combat, actor, observer) == resolved
        terminal = await request(client, 'ai-shield-resume-extra', url + '/ai-turn', host, ai)

    end = await snapshot(db_session, session, combat, actor, observer)
    live = enemy_by_id(session, 'target')
    attack = terminal['attack_result']
    blocked = has_shield and not countered
    damage = 21 if countered else 14 if (visible or not has_shield) else 0
    assert attack['d20'] == d20 and attack['attack_total'] == 18
    assert (attack['target_ac'], attack['hit']) == ((20, False) if blocked else (15, True))
    assert terminal['damage'] == damage and live['hp_current'] == 100 - damage
    assert live['spell_slots'] == {'1st': 0} and ('shield_spell' in live['conditions']) is blocked
    assert bool(get_turn_state(combat, 'target').get('reaction_used')) is has_shield
    assert actor.class_resources['superiority_dice_remaining'] == (2 if damage else 3)
    assert len(terminal['maneuver_results']) == int(bool(damage))
    if damage:
        assert terminal['maneuver_results'][0]['attack_index'] == int(visible and blocked)
    assert not read_gameplay_state(session).adjudication.instant_counter_windows
    assert get_turn_state(combat, actor.id)['attacks_made'] == (2 if visible else 1)
    assert not terminal.get('pending_counterspell')
    if visible:
        expected_second = [(20, 15), (8, 4)] if countered else [(20, 15), (8, 6), (8, 5)]
        first_damage = [(8, 6), (8, 5)] if countered else []
        assert rolls == first_roll + first_damage + expected_second
        assert await request(client, 'ai-shield-repeat-child-after-extra', url + '/reaction', guest, child) == answer
        assert await request(client, 'ai-shield-repeat-terminal', url + '/ai-turn', host, ai) == terminal
        await request(client, 'ai-shield-repeat-as-other-driver', url + '/ai-turn', guest, ai, status=403)
    else:
        assert rolls == first_roll + ([(8, 6), (8, 5)] if damage else [])
        if mode == 'empty-slot':
            await request(client, 'ai-shield-ordinary-stale-root', url + '/ai-turn', host, ai, status=409)
    if mode == 'counter-counter':
        assert enemy_by_id(session, 'backup')['spell_slots'] == {'3rd': 0}
        assert get_turn_state(combat, 'backup')['reaction_used']
    assert await snapshot(db_session, session, combat, actor, observer) == end and planner.await_count == 1
