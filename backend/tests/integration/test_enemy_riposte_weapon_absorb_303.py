"""Native Battle Master Riposte against a paid enemy Absorb Elements."""
from copy import deepcopy
from datetime import datetime, timezone
import json
from uuid import uuid4

import pytest
from sqlalchemy import select

from api.auth import create_token
from models import SessionMember, User
from services import instant_counterspell_service
from services.ai_counterspell_service import identity
from services.character_control_service import set_character_control
from services.combat_command_service import combat_receipt
from services.combat_death_save_service import turn_token
from services.combat_turn_state_service import get_turn_state
from services.dnd_rules import calc_derived
from services.enemy_absorb_elements_service import enemy_absorb_payment_choice
from services.gameplay_domain import read_gameplay_state, write_gameplay_state
from tests.integration.test_battle_master_riposte import prepare
from tests.integration.test_enemy_shield_187 import snapshot
from tests.integration.test_incoming_attack_timing import incoming_battle  # noqa: F401
from tests.integration.test_incoming_rebuke_enemy_absorb_233 import add_counter_guest
from tests.integration.test_long_casting_counterspell import choice as counter_choice
from tests.integration.test_ready_enemy_weapon_shield_counters_189 import request
from tests.integration.test_weapon_shield_counterspell_186 import recorded_dice  # noqa: F401

pytestmark = pytest.mark.integration


async def add_operators(db, session, combat, hero):
    wizard, observer_headers = await add_counter_guest(db, session, combat, hero, position=6)
    combat.entity_positions = {**combat.entity_positions, wizard.id: {'x': 6, 'y': 7}}
    session.game_state = {**session.game_state, 'companion_ids': [wizard.id]}
    fighter = User(id=str(uuid4()), username=f'riposte-fighter-{uuid4().hex[:8]}', password_hash='fixture')
    db.add(fighter)
    await db.flush()
    member = await db.scalar(select(SessionMember).where(
        SessionMember.session_id == session.id, SessionMember.user_id == session.user_id))
    member.character_id = None
    db.add(SessionMember(session_id=session.id, user_id=fighter.id, character_id=hero.id,
        role='player', last_seen_at=datetime.now(timezone.utc).replace(tzinfo=None)))
    hero.user_id = fighter.id
    set_character_control(session, hero, user_id=fighter.id)
    return wizard, {'Authorization': f'Bearer {create_token(fighter.id, fighter.username)}'}, observer_headers


def check_riposte(effect, weapon_rolls):
    assert effect['trigger_attack']['d20'] == 1 and not effect['trigger_attack']['hit']
    assert effect['attack']['d20'] == 15 and effect['attack']['hit']
    assert effect['damage_roll']['rolls'] == weapon_rolls and effect['riposte']['total'] == 4 and effect['raw_damage'] == 13
    components = effect['damage_components']
    assert sum(part['damage'] for part in components) == 13 and {part['damage_type'] for part in components} == {'fire'}


@pytest.mark.parametrize('mode', [
    'empty-slot', 'automatic', 'decline', 'counterspell', 'counter-counter', 'stale-parents', 'child-receipt-fault', 'weapon-dice',
])
async def test_enemy_absorb_keeps_riposte_and_the_original_double_attack(client, db_session, incoming_battle,
        recorded_dice, monkeypatch, mode):
    session, hero, combat, host, planner = incoming_battle
    url = f'/game/combat/{session.id}'
    await prepare(db_session, incoming_battle, level=3)
    observer, fighter, viewer = await add_operators(db_session, session, combat, hero)
    hero.equipment = {'weapons': [{'name': 'Ember blade', 'type': 'melee', 'equipped': True,
        'damage': '1d8', 'damage_type': 'fire', 'magical': True}]}
    hero.fighting_style, hero.feats = 'Defense', []
    weapon_dice = mode == 'weapon-dice'
    if weapon_dice:
        hero.fighting_style = 'Great Weapon Fighting'
        hero.equipment = {'weapons': [{'name': 'Greatsword', 'equipped': True, 'damage_type': 'fire', 'magical': True}]}
        hero.derived = {**calc_derived('Fighter', hero.level, hero.ability_scores, hero.subclass,
            fighting_style=hero.fighting_style), 'hp_max': 30, 'ac': 14}
    eligible = mode != 'empty-slot'
    visible = mode not in {'empty-slot', 'automatic'}
    if not visible:
        observer.spell_slots = {'3rd': 0}
    enemy, = deepcopy(session.game_state['enemies'])
    enemy_id = enemy['id']
    enemy.update(char_class='Wizard', level=5, known_spells=['Absorb Elements'], prepared_spells=['Absorb Elements'],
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
    assert bool(enemy_absorb_payment_choice(session, combat, enemy,
        [{'damage_type': 'fire', 'damage': 13, 'magical': True}])) is eligible

    recorder, rolls = recorded_dice
    damage_dice = [1, 2, 5, 4] if weapon_dice else [6, 4]
    paid_rolls = [(20, 1), (20, 15), *((6, die) for die in damage_dice[:-1]), (8, 4)] if weapon_dice else (
        [(20, 1), (20, 15), (8, 6), (8, 4)])
    weapon_rolls = [1, 5] if weapon_dice else [6]
    recorder(d20=[1, 15, 2], damage=damage_dice)
    ai = {'combat_id': combat.id, 'expected_turn_token': turn_token(combat)}
    opening = await request(client, 'riposte-absorb-original-ai', url + '/ai-turn', host, ai)
    before = await snapshot(db_session, session, combat, hero, observer)
    ai_receipt_key = identity(combat.id, ai['expected_turn_token'])
    original_miss = combat_receipt(session, ai_receipt_key)
    if original_miss is not None:
        assert await request(client, 'riposte-absorb-original-miss-replay', url + '/ai-turn', host, ai) == opening
    board = await request(client, 'riposte-absorb-fighter-board', url, fighter)
    prompt = board['turn_states'][hero.id]['pending_riposte']
    assert prompt['trigger'] == 'melee_attack_missed' and opening['attack_result']['d20'] == 1
    assert prompt['pending_reaction_id'] not in json.dumps(opening)
    assert get_turn_state(combat, enemy_id)['ai_attack_continuation']['attacks_completed'] == 1
    assert rolls == [(20, 1)] and planner.await_count == 1 and hero.hp_current == 30
    riposte = {'character_id': hero.id, 'combat_id': combat.id, 'target_id': enemy_id,
        'reaction_type': 'riposte', 'pending_reaction_id': prompt['pending_reaction_id']}
    await request(client, 'riposte-absorb-wrong-fighter', url + '/reaction', host, riposte, status=403)
    assert await snapshot(db_session, session, combat, hero, observer) == before

    staged = await request(client, 'riposte-absorb-original-riposte', url + '/reaction', fighter, riposte)
    if weapon_dice:
        weapon_prompt = staged['reaction_prompt']
        assert weapon_prompt['trigger'] == 'weapon_damage_dice'
        assert [die['value'] for die in weapon_prompt['dice']] == [1, 2]
        weapon_paid = await snapshot(db_session, session, combat, hero, observer)
        assert weapon_paid['state']['enemies'][0]['hp_current'] == 100
        assert hero.class_resources['superiority_dice_remaining'] == 2
        assert weapon_paid['state']['enemies'][0]['spell_slots'] == {'1st': 1}
        assert rolls == paid_rolls[:4] and get_turn_state(combat, hero.id)['reaction_used']
        assert await request(client, 'riposte-absorb-weapon-dice-first-replay', url + '/reaction', fighter, riposte) == staged
        if original_miss is not None:
            dice_ai = await request(client, 'riposte-absorb-weapon-dice-ai', url + '/ai-turn', host, ai)
            assert dice_ai['pending_save'] and not dice_ai.get('pending_counterspell')
            assert weapon_prompt['pending_reaction_id'] not in json.dumps(dice_ai)
            assert await request(client, 'riposte-absorb-weapon-dice-ai-repeat', url + '/ai-turn', host, ai) == dice_ai
        fighter_board = await request(client, 'riposte-absorb-weapon-dice-fighter-board', url, fighter)
        assert fighter_board['turn_states'][hero.id]['pending_weapon_dice']['pending_reaction_id'] == weapon_prompt['pending_reaction_id']
        weapon = {**riposte, 'pending_reaction_id': weapon_prompt['pending_reaction_id'],
            'reaction_type': 'gwf_reroll', 'gwf_dice': [1]}
        weapon_waiting = await request(client, 'riposte-absorb-weapon-dice-choose', url + '/reaction', fighter, weapon)
        staged = await request(client, 'riposte-absorb-weapon-pending-root', url + '/reaction', fighter, riposte)
    paid = await snapshot(db_session, session, combat, hero, observer)
    raw = session.game_state['enemies'][0]
    assert hero.class_resources['superiority_dice_remaining'] == 2 and hero.hp_current == 30
    assert get_turn_state(combat, hero.id)['reaction_used'] and rolls == paid_rolls
    assert get_turn_state(combat, hero.id)['attacks_made'] == 2 and get_turn_state(combat, hero.id)['bonus_action_used']
    observed = (raw['hp_current'], raw['spell_slots'], bool(get_turn_state(combat, enemy_id).get('reaction_used')),
        bool(staged.get('pending_counterspell')))
    if visible:
        assert observed == (100, {'1st': 0}, True, True), (
            'Eligible enemy did not pause original Riposte for Absorb Elements', mode, observed, rolls)
        assert observer.spell_slots == {'3rd': 1} and 'fire_resistance' not in raw['conditions']
        assert original_miss.actor_character_id == enemy_id
        assert staged['pending_damage'] and staged['pending_defense']
        check_riposte(staged['reaction_effect'], weapon_rolls)
        if weapon_dice:
            assert weapon_waiting['pending_counterspell'] and weapon_waiting['weapon_dice_choice']['rolls'] == weapon_rolls
            assert await request(client, 'riposte-absorb-weapon-dice-waiting-replay', url + '/reaction', fighter, weapon) == weapon_waiting
        assert staged['reaction_effect']['damage'] is None and staged['reaction_effect']['awaiting_damage']
        counter_board = await request(client, 'riposte-absorb-observer-board', url, viewer)
        counter = counter_board['turn_states'][observer.id]['pending_spell_reaction']
        assert counter['caster_id'] == enemy_id and counter['spell_level'] == 1
        assert counter['reactor_character_id'] == observer.id
        waiting = await request(client, 'riposte-absorb-paused-ai', url + '/ai-turn', host, ai)
        assert waiting['pending_counterspell'] and not waiting.get('reaction_prompt')
        assert counter['pending_reaction_id'] not in json.dumps([waiting, staged])
        assert await request(client, 'riposte-absorb-paused-ai-exact', url + '/ai-turn', host, ai) == waiting
        assert await request(client, 'riposte-absorb-paused-attack-exact', url + '/reaction', fighter, riposte) == staged
        decline = mode in {'decline', 'weapon-dice'}
        child = counter_choice(observer, combat, counter, 'decline' if decline else 'counterspell',
            **({} if decline else {'spell_slot_level': 3}))
        for headers in (host, fighter):
            await request(client, 'riposte-absorb-unauthorized-counter', url + '/reaction', headers, child, status=403)
        await request(client, 'riposte-absorb-counter-wrong-target', url + '/reaction', viewer,
            {**child, 'target_id': hero.id}, status=409)
        assert await snapshot(db_session, session, combat, hero, observer) == paid and rolls == paid_rolls

        if mode == 'stale-parents':
            for key in (f"reaction:{riposte['pending_reaction_id']}", ai_receipt_key):
                gameplay = read_gameplay_state(session)
                fingerprint = gameplay.adjudication.combat_commands[key].fingerprint
                gameplay.adjudication.combat_commands[key].fingerprint = '0' * 64
                write_gameplay_state(session, gameplay)
                await db_session.commit()
                corrupted = await snapshot(db_session, session, combat, hero, observer)
                await request(client, 'riposte-absorb-stale-original', url + '/reaction', viewer, child, status=409)
                await request(client, 'riposte-absorb-stale-original-ai', url + '/ai-turn', host, ai, status=409)
                assert await snapshot(db_session, session, combat, hero, observer) == corrupted
                assert observer.spell_slots == {'3rd': 1} and rolls == paid_rolls
                gameplay = read_gameplay_state(session)
                gameplay.adjudication.combat_commands[key].fingerprint = fingerprint
                write_gameplay_state(session, gameplay)
                await db_session.commit()
            assert await snapshot(db_session, session, combat, hero, observer) == paid
        if mode == 'child-receipt-fault':
            remember_choices = instant_counterspell_service.remember_choices

            async def fail_after_child_receipt(*args, **kwargs):
                await remember_choices(*args, **kwargs)
                raise RuntimeError('riposte absorb child receipt fault')

            with monkeypatch.context() as patch:
                patch.setattr(instant_counterspell_service, 'remember_choices', fail_after_child_receipt)
                with pytest.raises(RuntimeError, match='riposte absorb child receipt fault'):
                    await client.post(url + '/reaction', headers=viewer, json=child)
            assert await snapshot(db_session, session, combat, hero, observer) == paid
            assert await request(client, 'riposte-absorb-rolled-back-ai', url + '/ai-turn', host, ai) == waiting
            assert rolls == paid_rolls
        answer = await request(client, 'riposte-absorb-third-counter', url + '/reaction', viewer, child)
        assert not answer.get('pending_counterspell')
    else:
        assert observed == (94 if eligible else 87, {'1st': 0}, eligible, False), (
            'Eligible enemy did not automatically absorb original Riposte', observed, rolls)

    terminal_riposte = await request(client, 'riposte-absorb-terminal-riposte', url + '/reaction', fighter, riposte)
    resisted = mode in {'automatic', 'decline', 'counter-counter', 'weapon-dice'}
    damage = 6 if resisted else 13
    effect = terminal_riposte['reaction_effect']
    check_riposte(effect, weapon_rolls)
    assert effect['damage'] == damage and not terminal_riposte.get('pending_counterspell')
    if eligible:
        absorption = effect['enemy_absorption']
        assert absorption['slot_level'] == 1 and absorption['reaction_spent']
        assert absorption['outcome'] == ('resolved' if resisted else 'countered')
        assert (absorption['original_damage'], absorption['reduced_damage'],
            absorption['damage_prevented']) == (13, damage, 13 - damage)
        parts = effect['damage_resolution_components']
        assert {part['damage_type'] for part in parts} == {'fire'}
        assert sum(part['damage_before_resistance'] for part in parts) == 13
        assert sum(part['damage_after_resistance'] for part in parts) == damage
    await db_session.refresh(session)
    await db_session.refresh(combat)
    raw = session.game_state['enemies'][0]
    assert raw['hp_current'] == 100 - damage and raw['spell_slots'] == {'1st': 0}
    assert ('fire_resistance' in raw['conditions']) is resisted
    assert get_turn_state(combat, hero.id)['reaction_used'] and hero.class_resources['superiority_dice_remaining'] == 2
    assert get_turn_state(combat, enemy_id)['ai_attack_continuation']['attacks_completed'] == 1
    if visible:
        await db_session.refresh(observer)
        assert observer.spell_slots == {'3rd': int(decline)}
        assert bool(get_turn_state(combat, observer.id).get('reaction_used')) is not decline
        if mode == 'counter-counter':
            assert session.game_state['enemies'][1]['spell_slots'] == {'3rd': 0}
            assert get_turn_state(combat, 'backup')['reaction_used']
    assert not read_gameplay_state(session).adjudication.instant_counter_windows
    if weapon_dice:
        final_weapon = await request(client, 'riposte-absorb-terminal-weapon-dice', url + '/reaction', fighter, weapon)
        assert not final_weapon.get('pending_counterspell') and not final_weapon['pending_save']
        assert final_weapon['weapon_dice_choice']['rolls'] == weapon_rolls
        assert final_weapon['reaction_effect']['damage'] == effect['damage']
    terminal_ai = await request(client, 'riposte-absorb-original-ai-resumes', url + '/ai-turn', host, ai)
    end = await snapshot(db_session, session, combat, hero, observer)
    assert not terminal_ai.get('reaction_prompt') and not terminal_ai.get('pending_counterspell')
    assert get_turn_state(combat, enemy_id)['attacks_made'] == 2
    assert turn_token(combat) != ai['expected_turn_token']
    assert hero.hp_current == 30 and hero.class_resources['superiority_dice_remaining'] == 2
    if eligible:
        assert await request(client, 'riposte-absorb-terminal-ai-exact', url + '/ai-turn', host, ai) == terminal_ai
    if visible:
        assert combat_receipt(session, f"reaction:{child['pending_reaction_id']}").actor_character_id == observer.id
        assert await request(client, 'riposte-absorb-child-exact', url + '/reaction', viewer, child) == answer
    assert combat_receipt(session, f"reaction:{riposte['pending_reaction_id']}").actor_character_id == hero.id
    assert await request(client, 'riposte-absorb-terminal-riposte-exact', url + '/reaction', fighter, riposte) == terminal_riposte
    if weapon_dice:
        assert await request(client, 'riposte-absorb-terminal-weapon-exact', url + '/reaction', fighter, weapon) == final_weapon
    assert await snapshot(db_session, session, combat, hero, observer) == end
    assert rolls == [*paid_rolls, (20, 2)] and planner.await_count == 1
