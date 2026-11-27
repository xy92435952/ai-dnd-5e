"""Real enemy turn and movement commands preserve one paid terrain contact."""
from copy import deepcopy

import pytest

from services.combat_banishment_service import LEDGER_KEY, begin_banishment
from services.combat_turn_state_service import get_turn_state
from services.gameplay_domain import read_gameplay_state, write_gameplay_state
from tests.integration.test_ai_enemy_movement import setup_enemy_move
from tests.integration.test_authoritative_combat_spells import spell_battle  # noqa: F401
from tests.integration.test_banishment_return_hazards import (
    hazard_battle, turn_hazard_battle, turn_request,  # noqa: F401
)
from tests.integration.test_incoming_rebuke_enemy_absorb_233 import add_counter_guest, guest_prompt
from tests.integration.test_long_casting_counterspell import choice
from tests.integration.test_ready_enemy_weapon_shield_counters_189 import request
from tests.integration.test_spell_hit_shield import shield_battle  # noqa: F401
from tests.integration.test_weapon_shield_counterspell_186 import recorded_dice  # noqa: F401


pytestmark = pytest.mark.integration


def fund_enemy(session, mode):
    enemies = deepcopy(session.game_state['enemies'])
    enemies[0].update(char_class='Wizard', equipment={}, known_spells=['Absorb Elements'],
        prepared_spells=['Absorb Elements'], spell_slots={'1st': int(mode != 'exhausted')})
    session.game_state = {**session.game_state, 'enemies': enemies}
    return enemies[0]['id']


def enemy_snapshot(session):
    enemy = session.game_state['enemies'][0]
    return enemy['hp_current'], enemy['spell_slots']


async def settle_contact(client, db, *, session, hero, combat, owner, url, endpoint, command,
        enemy_id, mode, dice, guest_x, save_d20=1, move_wait=False):
    label = f'enemy-hazard-{endpoint[1:]}-{mode}'
    has_guest = mode in {'counter', 'decline'}
    observer, guest = (await add_counter_guest(db, session, combat, hero, position=guest_x)
        if has_guest else (None, None))
    await db.commit()
    queue, rolls = dice
    queue(d20=[save_d20], damage=[5])
    rolls.clear()
    original_rolls = [(6, 5), (20, save_d20)]

    opening = await request(client, f'{label}-original', url + endpoint, owner, command)
    await db.refresh(session)
    await db.refresh(combat)
    assert rolls == original_rolls, (opening.get('entity_positions'), enemy_snapshot(session))
    assert enemy_snapshot(session) == (
        100 if has_guest else 95 if mode == 'exhausted' else 98, {'1st': 0},
    )
    final = opening
    if has_guest:
        assert opening['pending_counterspell'] and opening.get('reaction_prompt') is None
        assert get_turn_state(combat, enemy_id)['reaction_used']
        assert len(read_gameplay_state(session).adjudication.instant_counter_windows) == 1
        if move_wait:
            assert opening['pending_movement']
            assert combat.entity_positions[enemy_id] == {'x': 7, 'y': 5}
            assert get_turn_state(combat, enemy_id)['movement_used'] == 1
        prompt = await guest_prompt(client, f'{label}-guest-board', url, guest, observer, enemy_id)
        owner_board = await request(client, f'{label}-owner-board', url, owner)
        assert (owner_board['turn_states'].get(observer.id) or {}).get('pending_spell_reaction') is None
        assert await request(client, f'{label}-waiting-replay', url + endpoint, owner, command) == opening
        answer = (choice(observer, combat, prompt, 'counterspell', spell_slot_level=3) if mode == 'counter'
                  else choice(observer, combat, prompt, 'decline'))
        await request(client, f'{label}-wrong-owner', url + '/reaction', owner, answer, status=403)
        await request(client, f'{label}-wrong-target', url + '/reaction', guest,
                      {**answer, 'target_id': hero.id}, status=409)
        resolved = await request(client, f'{label}-settle', url + '/reaction', guest, answer)
        assert not resolved.get('pending_counterspell')
        assert await request(client, f'{label}-choice-replay', url + '/reaction', guest, answer) == resolved
        final = await request(client, f'{label}-terminal', url + endpoint, owner, command)
        assert not final.get('pending_counterspell')
        await db.refresh(observer)
        assert observer.spell_slots == {'3rd': int(mode == 'decline')}
        await db.refresh(session)
        await db.refresh(combat)
        assert not read_gameplay_state(session).adjudication.instant_counter_windows

    expected_hp = {
        'automatic': 98, 'counter': 95, 'decline': (99 if save_d20 == 20 else 98), 'exhausted': 95,
    }[mode]
    assert enemy_snapshot(session) == (expected_hp, {'1st': 0})
    if not move_wait or mode != 'exhausted':
        assert await request(client, f'{label}-exact-terminal-replay', url + endpoint, owner, command) == final
    assert rolls == original_rolls
    return final, expected_hp


@pytest.mark.parametrize('contact,mode,save_d20', [
    ('banishment-return', 'automatic', 1),
    ('banishment-return', 'decline', 20),
    ('banishment-return', 'exhausted', 1),
    ('turn-start', 'automatic', 1),
    ('turn-start', 'counter', 1),
    ('turn-start', 'exhausted', 1),
])
async def test_enemy_turn_contact_preserves_original_hazard(
        client, db_session, turn_hazard_battle, recorded_dice, contact, mode, save_d20):
    session, hero, _, combat, owner, url = turn_hazard_battle
    enemy_id = fund_enemy(session, mode)
    is_return = contact == 'banishment-return'
    if is_return:
        hero.concentration = 'Banishment'
        await begin_banishment(db_session, session=session, combat=combat, caster_id=hero.id,
            target_ids=[enemy_id], spell_level=4, cast_id='enemy-return')
        hero.concentration = None
    combat.grid_data = {**combat.grid_data, '15_10': deepcopy(combat.grid_data['1_2'])}
    combat.turn_order = [combat.turn_order[0], combat.turn_order[-1], combat.turn_order[1]]

    final, expected_hp = await settle_contact(client, db_session, session=session, hero=hero,
        combat=combat, owner=owner, url=url, endpoint='/end-turn', command=turn_request(combat),
        enemy_id=enemy_id, mode=mode, dice=recorded_dice, guest_x=13, save_d20=save_d20)
    assert combat.entity_positions[enemy_id] == {'x': 15, 'y': 10}
    assert combat.turn_order[combat.current_turn_index]['character_id'] == enemy_id
    hazard = final['turn_start_hazard']
    if is_return:
        event = combat.grid_data[LEDGER_KEY]['casts']['enemy-return']['targets'][enemy_id]['return_event']
        assert event['status'] == 'complete' and 'hazard_wait' not in event
        hazard, = hazard['return_hazards']
        assert hazard['rolled_damage'] == event['hazard_result']['rolled_damage']
        assert hazard['hp_after'] == event['hazard_result']['hp_after']
    assert hazard['target_id'] == enemy_id
    assert hazard['rolled_damage'] == 5 and hazard['saving_throw']['d20'] == save_d20
    assert hazard['hp_after'] == expected_hp and hazard['final_damage'] == 100 - expected_hp


@pytest.mark.parametrize('mode', ['automatic', 'counter', 'exhausted'])
async def test_enemy_paid_disengage_resumes_remaining_path_after_terrain_contact(
        client, db_session, shield_battle, combat_turn_intent, recorded_dice, monkeypatch, mode):
    session, hero, combat, owner, _, _ = shield_battle
    url, command, decision = await setup_enemy_move(client, db_session, shield_battle, combat_turn_intent,
        monkeypatch, 'disengage', ready=False)
    enemy_id = fund_enemy(session, mode)
    combat.grid_data = {**combat.grid_data, '7_5': {'type': 'hazard', 'label': 'Fire jet',
        'damage_dice': '1d6', 'damage_type': 'fire', 'save_dc': 12, 'save_ability': 'dex', 'half_on_save': True}}

    final, _ = await settle_contact(client, db_session, session=session, hero=hero,
        combat=combat, owner=owner, url=url, endpoint='/ai-turn', command={**command, 'combat_id': combat.id},
        enemy_id=enemy_id, mode=mode, dice=recorded_dice, guest_x=12, move_wait=True)
    assert not final.get('pending_movement') and final['next_turn_index'] != 2
    assert combat.entity_positions[enemy_id] == {'x': 6, 'y': 5}
    state = get_turn_state(combat, enemy_id)
    assert state['action_used'] and state['disengaged'] and state['movement_used'] == 2
    assert state['movement_max'] == 6
    assert bool(state.get('reaction_used')) is (mode != 'exhausted')
    assert decision.await_count == 1


async def test_enemy_turn_hazard_rolls_back_failed_terminal_receipt(
        client, db_session, turn_hazard_battle, recorded_dice, monkeypatch):
    from services import state_revision_service

    session, hero, _, combat, owner, url = turn_hazard_battle
    enemy_id = fund_enemy(session, 'counter')
    combat.grid_data = {**combat.grid_data, '15_10': deepcopy(combat.grid_data['1_2'])}
    combat.turn_order = [combat.turn_order[0], combat.turn_order[-1], combat.turn_order[1]]
    observer, guest = await add_counter_guest(db_session, session, combat, hero, position=13)
    command = turn_request(combat)
    await db_session.commit()
    queue, rolls = recorded_dice
    queue(damage=[5], d20=[1])
    opening = await request(client, 'enemy-hazard-fault-original', url + '/end-turn', owner, command)
    assert opening['pending_counterspell'] and rolls == [(6, 5), (20, 1)]
    prompt = await guest_prompt(client, 'enemy-hazard-fault-board', url, guest, observer, enemy_id)
    answer = choice(observer, combat, prompt, 'counterspell', spell_slot_level=3)
    await db_session.refresh(session)
    before = deepcopy(session.game_state)
    key = f"turn-command:{combat.id}:{command['request_id']}"
    saved = read_gameplay_state(session)
    original_fingerprint = saved.adjudication.combat_commands[key].fingerprint
    saved.adjudication.combat_commands[key].fingerprint = '0' * 64
    write_gameplay_state(session, saved)
    await db_session.commit()
    await request(client, 'enemy-hazard-altered-root', url + '/reaction', guest, answer, status=409)
    await db_session.refresh(session)
    await db_session.refresh(observer)
    assert enemy_snapshot(session) == (100, {'1st': 0})
    assert observer.spell_slots == {'3rd': 1} and rolls == [(6, 5), (20, 1)]
    saved = read_gameplay_state(session)
    saved.adjudication.combat_commands[key].fingerprint = original_fingerprint
    write_gameplay_state(session, saved)
    await db_session.commit()

    async def fail_after_receipt(db, changed_session, **_):
        assert enemy_snapshot(changed_session) == (95, {'1st': 0})
        receipts = read_gameplay_state(changed_session).adjudication.combat_commands
        assert receipts[f"reaction:{answer['pending_reaction_id']}"]
        raise RuntimeError('terrain terminal receipt rolled back')

    with monkeypatch.context() as fault:
        fault.setattr(state_revision_service, 'commit_revisioned', fail_after_receipt)
        with pytest.raises(RuntimeError, match='terrain terminal receipt rolled back'):
            await client.post(url + '/reaction', headers=guest, json=answer)

    await db_session.refresh(session)
    await db_session.refresh(observer)
    assert session.game_state == before and observer.spell_slots == {'3rd': 1}
    assert await request(client, 'enemy-hazard-fault-root-after-rollback', url + '/end-turn', owner, command) == opening
    resolved = await request(client, 'enemy-hazard-fault-retry', url + '/reaction', guest, answer)
    assert await request(client, 'enemy-hazard-fault-reaction-replay', url + '/reaction', guest, answer) == resolved
    final = await request(client, 'enemy-hazard-fault-terminal', url + '/end-turn', owner, command)
    assert final['turn_start_hazard']['hp_after'] == 95 and rolls == [(6, 5), (20, 1)]


async def test_enemy_return_hazard_counter_counter_hands_off_and_updates_both_receipts(
        client, db_session, turn_hazard_battle, recorded_dice):
    session, hero, _, combat, owner, url = turn_hazard_battle
    enemy_id = fund_enemy(session, 'counter')
    hero.char_class, hero.equipment, hero.spell_slots = 'Wizard', {}, {'3rd': 1}
    hero.known_spells = hero.prepared_spells = ['Counterspell']
    guard = {'id': 'guard', 'name': 'Countering guard', 'hp_current': 100, 'char_class': 'Wizard',
        'equipment': {}, 'known_spells': ['Counterspell'], 'prepared_spells': ['Counterspell'],
        'spell_slots': {'3rd': 1}}
    session.game_state = {**session.game_state, 'enemies': [*session.game_state['enemies'], guard]}
    combat.entity_positions = {**combat.entity_positions, 'guard': {'x': 9, 'y': 5}}
    hero.concentration = 'Banishment'
    await begin_banishment(db_session, session=session, combat=combat, caster_id=hero.id,
        target_ids=[enemy_id], spell_level=4, cast_id='enemy-return')
    hero.concentration = None
    combat.grid_data = {**combat.grid_data, '15_10': deepcopy(combat.grid_data['1_2'])}
    combat.turn_order = [combat.turn_order[0], combat.turn_order[-1], combat.turn_order[1],
        {'character_id': 'guard', 'name': guard['name'], 'is_enemy': True}]
    observer, guest = await add_counter_guest(db_session, session, combat, hero, position=16)
    command = turn_request(combat)
    await db_session.commit()
    queue, rolls = recorded_dice
    queue(damage=[5], d20=[1])

    first = await request(client, 'enemy-hazard-nested-original', url + '/end-turn', owner, command)
    assert first['pending_counterspell'] and first['reaction_prompt'] is None
    prompt = await guest_prompt(client, 'enemy-hazard-nested-guest-board', url, guest, observer, enemy_id)
    child = choice(observer, combat, prompt, 'counterspell', spell_slot_level=3)
    waiting = await request(client, 'enemy-hazard-nested-guest-counter', url + '/reaction', guest, child)
    assert waiting['pending_counterspell'] and waiting['reaction_prompt'] is None
    await db_session.refresh(session)
    await db_session.refresh(observer)
    assert enemy_snapshot(session) == (100, {'1st': 0})
    assert session.game_state['enemies'][1]['spell_slots'] == {'3rd': 0}
    assert observer.spell_slots == {'3rd': 0}

    owner_board = await request(client, 'enemy-hazard-nested-owner-board', url, owner)
    next_prompt = owner_board['turn_states'][hero.id]['pending_spell_reaction']
    assert next_prompt['caster_id'] == 'guard' and next_prompt['spell_level'] == 3
    answer = choice(hero, combat, next_prompt, 'decline')
    await request(client, 'enemy-hazard-nested-wrong-owner', url + '/reaction', guest, answer, status=403)
    terminal = await request(client, 'enemy-hazard-nested-owner-decline', url + '/reaction', owner, answer)
    assert not terminal['pending_counterspell']
    assert await request(client, 'enemy-hazard-nested-owner-replay', url + '/reaction', owner, answer) == terminal
    child_final = await request(client, 'enemy-hazard-nested-child-terminal', url + '/reaction', guest, child)
    assert not child_final['pending_counterspell']
    assert await request(client, 'enemy-hazard-nested-child-replay', url + '/reaction', guest, child) == child_final
    returned = await request(client, 'enemy-hazard-nested-root-terminal', url + '/end-turn', owner, command)
    assert await request(client, 'enemy-hazard-nested-root-replay', url + '/end-turn', owner, command) == returned
    hazard, = returned['turn_start_hazard']['return_hazards']
    assert hazard['rolled_damage'] == 5 and hazard['saving_throw']['d20'] == 1
    assert hazard['hp_after'] == 98 and rolls == [(6, 5), (20, 1)]
    events = hazard['absorb_elements']['counterspell_events']
    assert any(event['kind'] == 'countered' and event['caster_id'] == observer.id for event in events)
    await db_session.refresh(hero)
    assert hero.spell_slots == {'3rd': 1}


async def test_enemy_ai_handoff_keeps_original_dodge_receipt_during_hostile_turn_start(
        client, db_session, shield_battle, combat_turn_intent, recorded_dice, monkeypatch):
    session, hero, combat, owner, _, _ = shield_battle
    url, command, decision = await setup_enemy_move(client, db_session, shield_battle, combat_turn_intent,
        monkeypatch, 'dodge', ready=False)
    enemies = deepcopy(session.game_state['enemies'])
    enemies[1].update(char_class='Wizard', equipment={}, known_spells=['Absorb Elements'],
        prepared_spells=['Absorb Elements'], spell_slots={'1st': 1})
    session.game_state = {**session.game_state, 'enemies': enemies}
    combat.grid_data = {**combat.grid_data, '18_10': {'type': 'hazard', 'label': 'Fire jet',
        'damage_dice': '1d6', 'damage_type': 'fire', 'save_dc': 12, 'save_ability': 'dex', 'half_on_save': True}}
    combat.turn_order = [*combat.turn_order, {'character_id': 'backup', 'name': 'Backup', 'is_enemy': True}]
    observer, guest = await add_counter_guest(db_session, session, combat, hero, position=17)
    command = {**command, 'combat_id': combat.id}
    await db_session.commit()
    queue, rolls = recorded_dice
    queue(damage=[5], d20=[1])

    opening = await request(client, 'enemy-hazard-handoff-original', url + '/ai-turn', owner, command)
    assert opening.get('pending_counterspell') and rolls == [(6, 5), (20, 1)]
    assert await request(client, 'enemy-hazard-handoff-root-waiting', url + '/ai-turn', owner, command) == opening
    prompt = await guest_prompt(client, 'enemy-hazard-handoff-prompt', url, guest, observer, 'backup')
    answer = choice(observer, combat, prompt, 'counterspell', spell_slot_level=3)
    resolved = await request(client, 'enemy-hazard-handoff-settle', url + '/reaction', guest, answer)
    assert await request(client, 'enemy-hazard-handoff-child-replay', url + '/reaction', guest, answer) == resolved
    terminal = await request(client, 'enemy-hazard-handoff-root-terminal', url + '/ai-turn', owner, command)
    assert not terminal['pending_counterspell'] and terminal['actor_id'] == 'target'
    assert await request(client, 'enemy-hazard-handoff-root-replay', url + '/ai-turn', owner, command) == terminal
    hazard = terminal['turn_start_hazard']
    assert hazard['target_id'] == 'backup' and hazard['rolled_damage'] == 5
    assert hazard['saving_throw']['d20'] == 1 and hazard['hp_after'] == 95
    await db_session.refresh(combat)
    assert get_turn_state(combat, 'target')['dodging']
    assert combat.turn_order[combat.current_turn_index]['character_id'] == 'backup'
    assert rolls == [(6, 5), (20, 1)] and decision.await_count == 1


async def test_enemy_removed_during_hazard_counter_keeps_original_damage_roll_without_injury(
        client, db_session, turn_hazard_battle, recorded_dice):
    session, hero, _, combat, owner, url = turn_hazard_battle
    enemy_id = fund_enemy(session, 'counter')
    combat.grid_data = {**combat.grid_data, '15_10': deepcopy(combat.grid_data['1_2'])}
    combat.turn_order = [combat.turn_order[0], combat.turn_order[-1], combat.turn_order[1]]
    observer, guest = await add_counter_guest(db_session, session, combat, hero, position=13)
    command = turn_request(combat)
    await db_session.commit()
    queue, rolls = recorded_dice
    queue(damage=[5], d20=[1])

    waiting = await request(client, 'enemy-hazard-removed-original', url + '/end-turn', owner, command)
    assert waiting.get('pending_counterspell') and rolls == [(6, 5), (20, 1)]
    prompt = await guest_prompt(client, 'enemy-hazard-removed-original-prompt', url, guest, observer, enemy_id)
    answer = choice(observer, combat, prompt, 'decline')
    await db_session.refresh(session)
    await db_session.refresh(combat)
    await db_session.refresh(hero)
    hero.concentration = 'Banishment'
    await begin_banishment(db_session, session=session, combat=combat, caster_id=hero.id,
        target_ids=[enemy_id], spell_level=4, cast_id='hazard-absorb-removal')
    await db_session.commit()

    cleared = await request(client, 'enemy-hazard-removed-decline', url + '/reaction', guest, answer)
    assert not cleared.get('pending_counterspell') and cleared['target_id'] == enemy_id
    assert await request(client, 'enemy-hazard-removed-child-replay', url + '/reaction', guest, answer) == cleared
    terminal = await request(client, 'enemy-hazard-removed-root-terminal', url + '/end-turn', owner, command)
    assert await request(client, 'enemy-hazard-removed-root-replay', url + '/end-turn', owner, command) == terminal
    hazard = terminal['turn_start_hazard']
    assert hazard['target_id'] == enemy_id and hazard['cancelled'] and not hazard['applied']
    assert hazard['rolled_damage'] == 5 and hazard['saving_throw']['d20'] == 1
    assert hazard['hp_after'] == 100 and hazard['final_damage'] == 0
    await db_session.refresh(session)
    await db_session.refresh(combat)
    await db_session.refresh(observer)
    assert enemy_id not in combat.entity_positions and enemy_snapshot(session) == (100, {'1st': 0})
    assert observer.spell_slots == {'3rd': 1} and rolls == [(6, 5), (20, 1)]
    assert not read_gameplay_state(session).adjudication.instant_counter_windows
