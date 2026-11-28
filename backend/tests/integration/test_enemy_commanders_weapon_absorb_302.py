"""Native Commander's Strike against an enemy's paid Absorb Elements."""
from copy import deepcopy
import json
from uuid import uuid4

import pytest

from api.auth import create_token
from models import Character, SessionMember, User
from services import instant_counterspell_service
from services.character_control_service import set_character_control
from services.combat_banishment_service import begin_banishment, is_banished
from services.combat_commanders_service import FRAME, PROMPT
from services.combat_command_service import combat_receipt
from services.combat_turn_state_service import get_turn_state
from services.enemy_absorb_elements_service import enemy_absorb_payment_choice
from services.gameplay_domain import read_gameplay_state, write_gameplay_state
from tests.integration.test_commanders_strike import begin
from tests.integration.test_cross_character_ready import cross_ready, incoming_battle  # noqa: F401
from tests.integration.test_enemy_shield_187 import snapshot
from tests.integration.test_long_casting_counterspell import choice as counter_choice
from tests.integration.test_movement_incoming_reactions import choice
from tests.integration.test_ready_enemy_weapon_shield_counters_189 import request
from tests.integration.test_weapon_shield_counterspell_186 import recorded_dice  # noqa: F401

pytestmark = pytest.mark.integration


async def add_third_operator(db, session, combat, commander):
    user = User(id=str(uuid4()), username=f'commanders-observer-{uuid4().hex[:8]}', password_hash='fixture')
    db.add(user)
    await db.flush()
    wizard = Character(id=str(uuid4()), session_id=session.id, user_id=user.id, name='Visiting wizard', is_player=True,
        char_class='Wizard', level=5, race='Human', hp_current=30, ability_scores=deepcopy(commander.ability_scores),
        derived={'hp_max': 30, 'ac': 15, 'speed': 30}, known_spells=['Counterspell'], prepared_spells=['Counterspell'],
        spell_slots={'3rd': 1}, equipment={}, conditions=[], condition_durations={}, class_resources={})
    db.add(wizard)
    await db.flush()
    db.add(SessionMember(session_id=session.id, user_id=user.id, character_id=wizard.id, role='player'))
    set_character_control(session, wizard, user_id=user.id)
    combat.turn_order = [*combat.turn_order, {'character_id': wizard.id, 'name': wizard.name, 'is_player': True}]
    combat.entity_positions = {**combat.entity_positions, wizard.id: {'x': 7, 'y': 7}}
    session.game_state = {**session.game_state, 'companion_ids': [*session.game_state['companion_ids'], wizard.id]}
    return wizard, {'Authorization': f'Bearer {create_token(user.id, user.username)}'}


def check_weapon(effect, rolls):
    assert effect['attack']['d20'] == 15 and effect['attack']['hit']
    assert effect['damage_roll']['rolls'] == [4] and effect['maneuver_damage']['rolls'] == [3]
    assert effect['raw_damage'] == 10 and rolls == [(20, 15), (8, 4), (10, 3)]
    parts = effect['damage_components']
    assert sum(part['damage'] for part in parts) == 10 and {part['damage_type'] for part in parts} == {'fire'}


@pytest.mark.parametrize('mode', [
    'empty-slot', 'automatic', 'decline', 'counterspell', 'counter-counter', 'child-receipt-fault',
    'stale-parent', 'defender-departs',
])
async def test_enemy_absorb_elements_preserves_commanders_reaction_and_receipts(client, db_session, cross_ready,
        recorded_dice, monkeypatch, mode):
    session, commander, attacker, combat, _, host, guest = cross_ready
    url, declaration = await begin(client, db_session, cross_ready, declare=False)
    attacker.equipment = {'weapons': [{'name': 'Ember blade', 'type': 'melee', 'equipped': True, 'magical': True,
        'damage': '1d8', 'damage_type': 'fire'}]}
    commander.known_spells = commander.prepared_spells = []
    commander.spell_slots = {}
    eligible = mode != 'empty-slot'
    visible = mode not in {'empty-slot', 'automatic'}
    enemy, = deepcopy(session.game_state['enemies'])
    enemy_id = enemy['id']
    enemy.update(char_class='Wizard', level=5, known_spells=['Absorb Elements'], prepared_spells=['Absorb Elements'],
        spell_slots={'1st': int(eligible)}, conditions=[], equipment={}, class_resources={})
    enemy['derived'].update(resistances=[], damage_resistances=[])
    enemies = [enemy]
    observer, viewer = (await add_third_operator(db_session, session, combat, commander)) if visible else (None, None)
    if mode == 'counter-counter':
        enemies.append({'id': 'backup', 'name': 'Enemy counter wizard', 'hp_current': 30, 'char_class': 'Wizard', 'level': 5,
            'known_spells': ['Counterspell'], 'prepared_spells': ['Counterspell'], 'spell_slots': {'3rd': 1},
            'derived': {'ac': 12, 'hp_max': 30, 'spell_ability': 'int'}, 'equipment': {}, 'conditions': [], 'class_resources': {}})
        combat.turn_order = [*combat.turn_order, {'character_id': 'backup', 'name': 'Enemy counter wizard', 'is_enemy': True}]
        combat.entity_positions = {**combat.entity_positions, 'backup': {'x': 9, 'y': 7}}
    session.game_state = {**session.game_state, 'enemies': enemies}
    await db_session.commit()
    assert bool(enemy_absorb_payment_choice(session, combat, enemy,
        [{'damage_type': 'fire', 'damage': 10, 'magical': True}])) is eligible
    characters = [commander, attacker, *([observer] if visible else [])]
    opening = await request(client, 'commanded-fire-declaration', url + '/maneuver', host, declaration)
    assert opening['pending_save'] and opening.get('reaction_prompt') is None
    board = await request(client, 'commanded-fire-attacker-board', url, guest)
    prompt = board['turn_states'][attacker.id][PROMPT]
    attack = {**choice(attacker, combat, prompt, 'commanders_melee'), 'target_id': enemy_id}
    dice, rolls = recorded_dice
    dice(d20=[15], damage=[4, 3])
    result = await request(client, 'commanded-fire-original-weapon', url + '/reaction', guest, attack)
    paid = await snapshot(db_session, session, combat, *characters)
    raw = session.game_state['enemies'][0]
    assert commander.class_resources['superiority_dice_remaining'] == 3
    assert get_turn_state(combat, commander.id)['bonus_action_used']
    assert get_turn_state(combat, commander.id)['attacks_forgone'] == 1
    assert get_turn_state(combat, attacker.id)['reaction_used'] and rolls == [(20, 15), (8, 4), (10, 3)]

    if visible:
        assert (raw['hp_current'], raw['spell_slots'], bool(get_turn_state(combat, enemy_id).get('reaction_used')),
            bool(result.get('pending_counterspell'))) == (30, {'1st': 0}, True, True), (
            'Eligible Commanders Strike did not pause the original for enemy Absorb Elements',
            mode, raw['hp_current'], raw['spell_slots'], rolls)
        assert observer.spell_slots == {'3rd': 1} and 'fire_resistance' not in raw['conditions']
        assert result['pending_damage'] and result['pending_defense']
        waiting_weapon = result['reaction_effect']
        check_weapon(waiting_weapon, rolls)
        assert waiting_weapon['damage'] is None and waiting_weapon['awaiting_damage']
        assert waiting_weapon['enemy_absorption']['reaction_spent']
        counter_board = await request(client, 'commanded-fire-third-board', url, viewer)
        counter_prompt = counter_board['turn_states'][observer.id]['pending_spell_reaction']
        assert counter_prompt['caster_id'] == enemy_id and counter_prompt['spell_level'] == 1
        assert counter_prompt['reactor_character_id'] == observer.id
        secret = counter_prompt['pending_reaction_id']
        for headers in (host, guest):
            hidden = await request(client, 'commanded-fire-non-reactor-board', url, headers)
            assert secret not in json.dumps(hidden)
        waiting_declaration = await request(client, 'commanded-fire-declaration-waiting', url + '/maneuver', host, declaration)
        assert waiting_declaration['pending_save'] and secret not in json.dumps([result, waiting_declaration])
        assert await request(client, 'commanded-fire-attack-waiting-replay', url + '/reaction', guest, attack) == result
        decline = mode in {'decline', 'defender-departs'}
        answer = counter_choice(observer, combat, counter_prompt, 'decline' if decline else 'counterspell',
            **({} if decline else {'spell_slot_level': 3}))
        for headers in (host, guest):
            await request(client, 'commanded-fire-wrong-controller', url + '/reaction', headers, answer, status=403)
        await request(client, 'commanded-fire-wrong-target', url + '/reaction', viewer,
            {**answer, 'target_id': commander.id}, status=409)
        assert await snapshot(db_session, session, combat, *characters) == paid and rolls == [(20, 15), (8, 4), (10, 3)]

        if mode == 'child-receipt-fault':
            remember_choices = instant_counterspell_service.remember_choices

            async def fail_after_reply(*args, **kwargs):
                await remember_choices(*args, **kwargs)
                raise RuntimeError('commanded fire child receipt fault')

            with monkeypatch.context() as patch:
                patch.setattr(instant_counterspell_service, 'remember_choices', fail_after_reply)
                with pytest.raises(RuntimeError, match='commanded fire child receipt fault'):
                    await client.post(url + '/reaction', headers=viewer, json=answer)
            assert await snapshot(db_session, session, combat, *characters) == paid
            assert await request(client, 'commanded-fire-recovered-waiting', url + '/reaction', guest, attack) == result

        if mode == 'stale-parent':
            parent_keys = [f"maneuver:{declaration['request_id']}", f"reaction:{attack['pending_reaction_id']}"]
            for key in parent_keys:
                gameplay = read_gameplay_state(session)
                fingerprint = gameplay.adjudication.combat_commands[key].fingerprint
                gameplay.adjudication.combat_commands[key].fingerprint = '0' * 64
                write_gameplay_state(session, gameplay)
                await db_session.commit()
                corrupt = await snapshot(db_session, session, combat, *characters)
                await request(client, 'commanded-fire-corrupt-parent', url + '/reaction', viewer, answer, status=409)
                assert await snapshot(db_session, session, combat, *characters) == corrupt
                assert observer.spell_slots == {'3rd': 1} and rolls == [(20, 15), (8, 4), (10, 3)]
                gameplay = read_gameplay_state(session)
                gameplay.adjudication.combat_commands[key].fingerprint = fingerprint
                write_gameplay_state(session, gameplay)
                await db_session.commit()
            assert await snapshot(db_session, session, combat, *characters) == paid
        if mode == 'defender-departs':
            observer.concentration = 'Banishment'
            await begin_banishment(db_session, session=session, combat=combat, caster_id=observer.id,
                target_ids=[enemy_id], spell_level=4, cast_id='paid-commanders-hit-defender-departure')
            await db_session.commit()
        child = await request(client, 'commanded-fire-counter-choice', url + '/reaction', viewer, answer)
        assert not child.get('pending_counterspell')
    else:
        actual = (raw['hp_current'], raw['spell_slots'], bool(get_turn_state(combat, enemy_id).get('reaction_used')))
        assert actual == (25 if eligible else 20, {'1st': 0}, eligible), (
            'Eligible Commanders Strike did not automatically apply enemy Absorb Elements', actual, rolls)

    terminal = await request(client, 'commanded-fire-attack-terminal', url + '/reaction', guest, attack)
    terminal_root = await request(client, 'commanded-fire-declaration-terminal', url + '/maneuver', host, declaration)
    end = await snapshot(db_session, session, combat, *characters)
    resisted = mode in {'automatic', 'decline', 'counter-counter'}
    departed = mode == 'defender-departs'
    damage = 0 if departed else 5 if resisted else 10
    effect = terminal['reaction_effect']
    check_weapon(effect, rolls)
    assert effect['damage'] == damage and not terminal.get('pending_save') and not terminal_root.get('pending_save')
    if eligible:
        assert terminal['pending_damage'] is False and terminal['pending_defense'] is False
    if departed:
        assert effect['cancelled'] and effect['enemy_absorption']['outcome'] == 'cancelled'
        assert effect['enemy_absorption']['reaction_spent'] and terminal['target_state'] is None
    else:
        assert terminal['target_state']['hp_current'] == 30 - damage
    if eligible and not departed:
        absorption = effect['enemy_absorption']
        assert absorption['caster_id'] == enemy_id and absorption['reaction_spent']
        assert absorption['counterspelled'] is not resisted
        assert absorption['outcome'] == ('resolved' if resisted else 'countered') and absorption['slot_level'] == 1
        assert (absorption['original_damage'], absorption['reduced_damage'],
            absorption['damage_prevented']) == (10, damage, 10 - damage)
        parts = effect['damage_resolution_components']
        assert {part['damage_type'] for part in parts} == {'fire'}
        assert sum(part['damage_before_resistance'] for part in parts) == 10
        assert sum(part['damage_after_resistance'] for part in parts) == damage
    raw = session.game_state['enemies'][0]
    assert raw['hp_current'] == 30 - damage and raw['spell_slots'] == {'1st': 0}
    assert ('fire_resistance' in raw['conditions']) is resisted and is_banished(raw) is departed
    assert bool(get_turn_state(combat, enemy_id).get('reaction_used')) is eligible
    assert FRAME not in get_turn_state(combat, commander.id)
    assert get_turn_state(combat, attacker.id)['reaction_used']
    assert commander.class_resources['superiority_dice_remaining'] == 3
    assert get_turn_state(combat, commander.id)['attacks_forgone'] == 1
    assert not read_gameplay_state(session).adjudication.instant_counter_windows
    if visible:
        assert observer.spell_slots == {'3rd': int(decline)}
        assert bool(get_turn_state(combat, observer.id).get('reaction_used')) is not decline
        if mode == 'counter-counter':
            assert session.game_state['enemies'][1]['spell_slots'] == {'3rd': 0}
            assert get_turn_state(combat, 'backup')['reaction_used']
        assert combat_receipt(session, f"reaction:{answer['pending_reaction_id']}").actor_character_id == observer.id
        assert await request(client, 'commanded-fire-child-exact-replay', url + '/reaction', viewer, answer) == child
    assert combat_receipt(session, f"reaction:{attack['pending_reaction_id']}").actor_character_id == attacker.id
    assert await request(client, 'commanded-fire-declaration-exact-replay', url + '/maneuver', host, declaration) == terminal_root
    assert await request(client, 'commanded-fire-attack-exact-replay', url + '/reaction', guest, attack) == terminal
    assert await snapshot(db_session, session, combat, *characters) == end
    assert rolls == [(20, 15), (8, 4), (10, 3)]
