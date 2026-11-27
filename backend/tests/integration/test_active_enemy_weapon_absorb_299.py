"""Original player weapon damage survives both enemy Absorb Elements counter outcomes."""
from copy import deepcopy

import pytest

from services import instant_counterspell_service
from services.combat_banishment_service import begin_banishment, is_banished
from services.combat_turn_state_service import get_turn_state
from services.gameplay_domain import read_gameplay_state
from tests.absorb_elements_helpers import prime_absorb_rider
from tests.integration.test_enemy_shield_187 import (  # noqa: F401
    active_battle, hit_battle, incoming_battle, protection_battle, recorded_dice, request, snapshot,
)
from tests.integration.test_incoming_rebuke_enemy_absorb_233 import add_counter_guest
from tests.integration.test_long_casting_counterspell import choice

pytestmark = pytest.mark.integration


@pytest.mark.parametrize('mode', ['guest-counters', 'enemy-counter-counters', 'child-receipt-fault', 'departure'])
async def test_native_active_weapon_enemy_absorb_keeps_original_damage_and_receipts(
        client, db_session, hit_battle, recorded_dice, monkeypatch, mode):
    session, host_actor, combat, host, _, attacker, origin = hit_battle
    observer, guest = await add_counter_guest(db_session, session, combat, host_actor, position=9)
    absorber, = deepcopy(session.game_state['enemies'])
    enemy_id = absorber['id']
    absorber.update(char_class='Wizard', level=5, known_spells=['Absorb Elements'],
        prepared_spells=['Absorb Elements'], spell_slots={'1st': 1}, conditions=[], equipment={}, class_resources={})
    absorber['derived'] = {**absorber['derived'], 'ac': 14, 'resistances': [], 'damage_resistances': []}
    enemies = [absorber]
    positions = {**combat.entity_positions, enemy_id: {'x': 8, 'y': 5}}
    restores = mode == 'enemy-counter-counters'
    counterer_id = 'enemy-counter-ally'
    if restores:
        enemies.append({'id': counterer_id, 'name': 'Ally who can counter', 'hp_current': 100, 'char_class': 'Wizard',
            'level': 5, 'known_spells': ['Counterspell'], 'prepared_spells': ['Counterspell'],
            'spell_slots': {'3rd': 1}, 'derived': {'ac': 14, 'hp_max': 100, 'spell_ability': 'int'},
            'equipment': {}, 'class_resources': {}, 'conditions': []})
        positions[counterer_id] = {'x': 10, 'y': 5}
        combat.turn_order = [*combat.turn_order, {'character_id': counterer_id,
                            'name': 'Ally who can counter', 'is_enemy': True}]
    session.game_state = {**session.game_state, 'enemies': enemies,
        'companion_ids': [*session.game_state.get('companion_ids', []), observer.id]}
    combat.entity_positions = positions
    origin.update(target_id=enemy_id, weapon_name='Longsword')
    prime_absorb_rider(attacker, combat)
    await db_session.commit()
    url = f'/game/combat/{session.id}'
    dice, rolls = recorded_dice
    dice(d20=[12], damage=[5, 6])

    attack = await request(client, 'ordinary-original-active-attack', url + '/attack-roll', host, origin)
    assert attack['hit'] and attack['d20'] == 12 and rolls == [(20, 12)]
    damage_body = {'pending_attack_id': attack['pending_attack_id']}
    waiting = await request(client, 'ordinary-original-active-damage', url + '/damage-roll', host, damage_body)
    before = await snapshot(db_session, session, combat, attacker, observer)
    frozen = [(20, 12), (8, 5), (6, 6)]
    assert rolls == frozen
    raw = session.game_state['enemies'][0]
    assert waiting.get('pending_counterspell') and raw['hp_current'] == 100, (
        'Active mixed weapon failed to open its enemy Absorb Counterspell', mode,
        raw['hp_current'], raw['spell_slots'], rolls, waiting.get('total_damage'))
    assert raw['spell_slots'] == {'1st': 0} and get_turn_state(combat, enemy_id)['reaction_used']
    assert 'fire_resistance' not in raw['conditions'] and observer.spell_slots == {'3rd': 1}
    assert get_turn_state(combat, attacker.id)['attacks_made'] == 1
    assert waiting.get('reaction_prompt') is None
    assert await request(client, 'ordinary-active-damage-while-waiting', url + '/damage-roll', host, damage_body) == waiting
    assert await snapshot(db_session, session, combat, attacker, observer) == before
    assert rolls == frozen

    guest_board = await request(client, 'weapon-absorb-guest-board', url, guest)
    prompt = guest_board['turn_states'][observer.id]['pending_spell_reaction']
    assert prompt['caster_id'] == enemy_id and prompt['spell_level'] == 1
    assert prompt['spell_name'] in {'吸收元素', 'Absorb Elements'}
    host_board = await request(client, 'weapon-absorb-host-board', url, host)
    assert host_board['reaction_pending'] and prompt['pending_reaction_id'] not in str(host_board)
    command = choice(observer, combat, prompt, 'counterspell', spell_slot_level=3)
    await request(client, 'weapon-absorb-counter-deny-other-user', url + '/reaction', host, command, status=403)
    await request(client, 'weapon-absorb-counter-deny-different-target', url + '/reaction', guest,
                  {**command, 'target_id': attacker.id}, status=409)
    assert await snapshot(db_session, session, combat, attacker, observer) == before
    if mode == 'departure':
        decline = choice(observer, combat, prompt, 'decline')
        observer.concentration = 'Banishment'
        await begin_banishment(db_session, session=session, combat=combat, caster_id=observer.id,
            target_ids=[enemy_id], spell_level=4, cast_id='paid-active-weapon-absorber-departure')
        await db_session.commit()
        answer = await request(client, 'weapon-absorb-departure-decline', url + '/reaction', guest, decline)
        settled = await request(client, 'weapon-absorb-departure-damage-receipt', url + '/damage-roll', host, damage_body)
        end = await snapshot(db_session, session, combat, attacker, observer)
        raw, = session.game_state['enemies']
        assert is_banished(raw) and raw['hp_current'] == 100 and raw['spell_slots'] == {'1st': 0}
        assert get_turn_state(combat, enemy_id)['reaction_used']
        assert settled['resolution'] == 'interrupted' and settled['total_damage'] == 0
        assert settled['reaction_effect']['cancelled'] and settled['reaction_effect']['reaction_spent']
        assert settled['dice_result']['damage_rolled']
        assert not read_gameplay_state(session).adjudication.instant_counter_windows
        assert observer.spell_slots == {'3rd': 1} and not get_turn_state(combat, observer.id).get('reaction_used')
        assert get_turn_state(combat, attacker.id)['attacks_made'] == 1
        assert await request(client, 'weapon-absorb-departure-damage-replay', url + '/damage-roll', host, damage_body) == settled
        assert await request(client, 'weapon-absorb-departure-decline-replay', url + '/reaction', guest, decline) == answer
        assert await snapshot(db_session, session, combat, attacker, observer) == end and rolls == frozen
        return

    if mode == 'child-receipt-fault':
        remember_choices = instant_counterspell_service.remember_choices

        async def fail_after_child_receipt(*args, **kwargs):
            await remember_choices(*args, **kwargs)
            raise RuntimeError('weapon absorb child receipt fault')

        with monkeypatch.context() as patch:
            patch.setattr(instant_counterspell_service, 'remember_choices', fail_after_child_receipt)
            with pytest.raises(RuntimeError, match='weapon absorb child receipt fault'):
                await client.post(url + '/reaction', headers=guest, json=command)
        assert await snapshot(db_session, session, combat, attacker, observer) == before
        raw, = session.game_state['enemies']
        assert raw['hp_current'] == 100 and raw['spell_slots'] == {'1st': 0}
        assert observer.spell_slots == {'3rd': 1} and get_turn_state(combat, enemy_id)['reaction_used']
        assert rolls == frozen
    counter = await request(client, 'weapon-absorb-counter-paid', url + '/reaction', guest, command)
    assert not counter.get('pending_counterspell')
    settled = await request(client, 'ordinary-weapon-damage-terminal', url + '/damage-roll', host, damage_body)
    end = await snapshot(db_session, session, combat, attacker, observer)
    expected_damage = 11 if restores else 14
    assert settled['raw_damage'] == 14 and settled['total_damage'] == expected_damage
    parts = {item['damage_type']: item for item in settled['damage_resolution_components']}
    assert parts['slashing']['damage_before_resistance'] == parts['slashing']['damage_after_resistance'] == 8
    assert parts['fire']['damage_before_resistance'] == 6
    assert parts['fire']['damage_after_resistance'] == (3 if restores else 6)
    assert settled['damage_rolls'] == waiting['damage_rolls']
    assert observer.spell_slots == {'3rd': 0} and get_turn_state(combat, observer.id)['reaction_used']
    final = {row['id']: row for row in session.game_state['enemies']}
    assert final[enemy_id]['hp_current'] == 100 - expected_damage and final[enemy_id]['spell_slots'] == {'1st': 0}
    assert ('fire_resistance' in final[enemy_id]['conditions']) is restores
    if restores:
        assert final[counterer_id]['hp_current'] == 100 and final[counterer_id]['spell_slots'] == {'3rd': 0}
        assert get_turn_state(combat, counterer_id)['reaction_used']
    assert get_turn_state(combat, attacker.id)['attacks_made'] == 1
    assert 'absorb_elements' not in attacker.class_resources
    assert not read_gameplay_state(session).adjudication.instant_counter_windows
    assert await request(client, 'ordinary-weapon-damage-exact-retry', url + '/damage-roll', host, damage_body) == settled
    assert await request(client, 'weapon-absorb-counter-exact-retry', url + '/reaction', guest, command) == counter
    assert await snapshot(db_session, session, combat, attacker, observer) == end and rolls == frozen
@pytest.mark.parametrize('entry', ['great-weapon-choice', 'legacy-offhand'])
async def test_active_weapon_absorb_survives_weapon_choice_and_legacy_offhand(
        client, db_session, hit_battle, recorded_dice, entry):
    from services.dnd_rules import calc_derived
    from tests.integration.test_weapon_dice_choice import equip

    session, host_actor, combat, host, _, attacker, origin = hit_battle
    observer, guest = await add_counter_guest(db_session, session, combat, host_actor, position=9)
    enemy, = deepcopy(session.game_state['enemies'])
    enemy_id = enemy['id']
    enemy.update(char_class='Wizard', level=5, prepared_spells=['Absorb Elements'],
        known_spells=['Absorb Elements'], spell_slots={'1st': 1}, conditions=[], equipment={}, class_resources={})
    enemy['derived'] = {**enemy['derived'], 'ac': 14, 'resistances': [], 'damage_resistances': []}
    session.game_state = {**session.game_state, 'enemies': [enemy],
        'companion_ids': [*session.game_state.get('companion_ids', []), observer.id]}
    combat.entity_positions = {**combat.entity_positions, enemy_id: {'x': 8, 'y': 5}}
    origin.update(target_id=enemy_id)
    url = f'/game/combat/{session.id}'
    gwf = entry == 'great-weapon-choice'
    if gwf:
        equip(attacker)
        origin.update(weapon_name='Greatsword')
    else:
        attacker.fighting_style = None
        attacker.derived = calc_derived('Fighter', attacker.level, attacker.ability_scores, attacker.subclass)
        attacker.equipment = {'weapons': [{'name': 'Shortsword', 'equipped': True},
            {'name': 'Dagger', 'equipped': True}]}
        combat.turn_states = {**combat.turn_states, attacker.id: {'action_used': True, 'attacks_made': 1,
            'attacks_max': 2, 'offhand_weapons': [deepcopy(attacker.equipment['weapons'][1])]}}
    prime_absorb_rider(attacker, combat)
    await db_session.commit()

    dice, rolls = recorded_dice
    dice(d20=[12], damage=[1, 2, 6] if gwf else [3, 6])
    if gwf:
        attack = await request(client, 'gwf-enemy-absorb-attack', url + '/attack-roll', host, origin)
        damage_body = {'pending_attack_id': attack['pending_attack_id']}
        pending = await request(client, 'gwf-enemy-absorb-damage', url + '/damage-roll', host, damage_body)
        assert pending['reaction_prompt']['trigger'] == 'weapon_damage_dice'
        choose = {'character_id': attacker.id, 'combat_id': combat.id, 'target_id': enemy_id,
            'pending_reaction_id': pending['reaction_prompt']['pending_reaction_id'], 'reaction_type': 'decline'}
        path = url + '/reaction'
    else:
        choose = {key: origin[key] for key in ('request_id', 'combat_id', 'expected_turn_token', 'entity_id', 'target_id')}
        choose.update(action_text='offhand attack', is_offhand=True, weapon_name='Dagger')
        path = url + '/action'
    waiting = await request(client, 'resolved-weapon-then-absorb', path, host, choose)
    frozen = [(20, 12), (6, 1), (6, 2), (6, 6)] if gwf else [(20, 12), (4, 3), (6, 6)]
    assert rolls == frozen and waiting['pending_counterspell']
    assert waiting['reaction_prompt'] is None
    assert await request(client, 'original-weapon-during-absorb', path, host, choose) == waiting
    await db_session.refresh(session)
    assert session.game_state['enemies'][0]['hp_current'] == 100
    board = await request(client, 'weapon-defense-observer', url, guest)
    prompt = board['turn_states'][observer.id]['pending_spell_reaction']
    declined = choice(observer, combat, prompt, 'decline')
    await request(client, 'weapon-defense-observer-decline', url + '/reaction', guest, declined)

    outcome = await request(client, 'weapon-original-settled', path, host, choose)
    assert not outcome.get('pending_counterspell') and not outcome['pending_damage']
    assert outcome['target_new_hp'] == (91 if gwf else 94)
    assert outcome['raw_damage'] == (12 if gwf else 9)
    assert outcome['reaction_effect']['damage_prevented'] == 3 and rolls == frozen
    if gwf:
        assert outcome['weapon_dice_choice']['rolls'] == [1, 2]
    await db_session.refresh(combat)
    await db_session.refresh(session)
    assert session.game_state['enemies'][0]['spell_slots'] == {'1st': 0}
    state = get_turn_state(combat, attacker.id)
    assert state['attacks_made'] == 1 and not state.get('pending_attack')
    if not gwf:
        assert state['bonus_action_used']
