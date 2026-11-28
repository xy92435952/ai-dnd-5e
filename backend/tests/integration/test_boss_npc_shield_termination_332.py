"""Saved NPC Shield choices close cleanly and roll back with the boss command."""

from copy import deepcopy

import pytest
from fastapi import HTTPException

from services import instant_counterspell_service
from services.combat_turn_state_service import get_turn_state
from services.long_casting_clock_service import finish_combat_clock
from tests.integration.test_authored_boss_npc_shield_332 import (
    BACKUP, WAITING, WIZARD, assert_attack, open_attack, prepare,
)
from tests.integration.test_boss_feather_fall_179 import (
    enemy, get, native_boss, post, state, upload_env,  # noqa: F401
)
from tests.integration.test_long_casting_counterspell import choice


pytestmark = pytest.mark.integration
both_boss_kinds = pytest.mark.parametrize(
    'native_boss', ['two-falls', 'lair-cast'], indirect=True, ids=['legendary', 'lair'])



async def paid_window(client, db, battle, *, nested=False):
    await prepare(db, battle, nested=nested, observer=True)
    endpoint, original, opened, at = await open_attack(client, db, battle)
    assert opened['pending_counterspell'] and opened['pending_defense']
    assert battle.rolls[at:] == [(20, 12)]
    board = await get(client, battle, 'paid-npc-shield', battle.guest)
    prompt = board['turn_states'][battle.rescuer.id]['pending_spell_reaction']
    return endpoint, original, opened, at, prompt


@both_boss_kinds
async def test_boss_target_leaves_after_payment_and_only_the_free_exit_remains(client, db_session, native_boss):
    battle = native_boss
    endpoint, original, _, at, prompt = await paid_window(client, db_session, battle)
    positions = dict(battle.combat.entity_positions)
    positions.pop(WIZARD)
    battle.combat.entity_positions = positions
    await db_session.commit()

    after_departure = await get(client, battle, 'defender-left', battle.guest)
    available = after_departure['turn_states'][battle.rescuer.id]['pending_spell_reaction']
    assert available['pending_reaction_id'] == prompt['pending_reaction_id']
    assert not (available.get('available_slots') or available.get('options'))
    cast = choice(battle.rescuer, battle.combat, prompt, 'counterspell', spell_slot_level=3)
    before = await state(db_session, battle)
    await post(client, battle, 'counterspell-unavailable', '/reaction', battle.guest, cast, status=409)
    assert await state(db_session, battle) == before

    decline = choice(battle.rescuer, battle.combat, prompt, 'decline')
    cancelled = await post(client, battle, 'end-departed-defense', '/reaction', battle.guest, decline)
    terminal = await post(client, battle, 'cancelled-parent-replay', endpoint, battle.host, original)
    await state(db_session, battle)
    assert terminal['resolution'] == 'interrupted' and terminal['total_damage'] == 0
    assert terminal['attack']['d20'] == 12 and not any(terminal.get(key) for key in WAITING)
    assert cancelled['reaction_effect']['cancelled']
    assert not instant_counterspell_service.windows(battle.session)
    assert enemy(battle, WIZARD)['hp_current'] == 100
    assert enemy(battle, WIZARD)['spell_slots'] == {'1st': 0, '2nd': 0}
    assert battle.rescuer.spell_slots == {'3rd': 1}
    assert battle.rolls[at:] == [(20, 12)]
    assert await post(client, battle, 'cancelled-child-replay', '/reaction', battle.guest, decline) == cancelled


@both_boss_kinds
async def test_boss_shield_combat_closure_retains_paid_resources_and_closes_original_receipt(
        client, db_session, native_boss):
    battle = native_boss
    endpoint, original, _, at, _ = await paid_window(client, db_session, battle)
    await finish_combat_clock(db_session, battle.session, battle.combat)
    await db_session.delete(battle.combat)
    await db_session.commit()
    await db_session.refresh(battle.session)

    terminal = await post(client, battle, 'closed-parent-replay', endpoint, battle.host, original)
    assert terminal['combat_over'] and not any(terminal.get(key) for key in WAITING)
    assert terminal['reaction_effect']['cancelled']
    assert terminal['attack']['d20'] == 12 and not terminal.get('combat')
    for field in ('dice_result', 'special_action', f'{battle.kind}_action'):
        assert not terminal[field].get('awaiting_reaction')
    assert not battle.session.combat_active and not instant_counterspell_service.windows(battle.session)
    assert enemy(battle, WIZARD)['hp_current'] == 100
    assert enemy(battle, WIZARD)['spell_slots'] == {'1st': 0, '2nd': 0}
    paid_world = deepcopy(battle.session.game_state)
    assert await post(client, battle, 'closed-parent-exact', endpoint, battle.host, original) == terminal
    assert battle.session.game_state == paid_world and battle.rolls[at:] == [(20, 12)]


@both_boss_kinds
async def test_boss_shield_failure_after_child_receipt_rolls_back_the_terminal_choice(
        client, db_session, native_boss, monkeypatch):
    battle = native_boss
    endpoint, original, opened, at, prompt = await paid_window(client, db_session, battle, nested=True)
    selected = choice(battle.rescuer, battle.combat, prompt, 'counterspell', spell_slot_level=3)
    waiting = await state(db_session, battle)
    remember = instant_counterspell_service.remember_choices

    async def fail_after_write(*args, **kwargs):
        await remember(*args, **kwargs)
        raise HTTPException(503, 'fixture: fail after writing counterspell receipts')

    with monkeypatch.context() as patch:
        patch.setattr(instant_counterspell_service, 'remember_choices', fail_after_write)
        await post(client, battle, 'failed-terminal-choice', '/reaction', battle.guest, selected, status=503)
    assert await state(db_session, battle) == waiting
    assert await post(client, battle, 'original-window-restored', endpoint, battle.host, original) == opened
    assert enemy(battle, BACKUP)['spell_slots'] == {'3rd': 1}

    settled = await post(client, battle, 'retry-terminal-choice', '/reaction', battle.guest, selected)
    terminal = await post(client, battle, 'retried-parent', endpoint, battle.host, original)
    await state(db_session, battle)
    assert_attack(terminal, 12, 20, False)
    assert settled['reaction_effect']['hit_blocked'] and not any(terminal.get(key) for key in WAITING)
    assert enemy(battle, WIZARD)['hp_current'] == 100
    assert enemy(battle, WIZARD)['spell_slots'] == {'1st': 0, '2nd': 0}
    assert enemy(battle, BACKUP)['spell_slots'] == {'3rd': 0}
    assert battle.rescuer.spell_slots == {'3rd': 0}
    assert get_turn_state(battle.combat, WIZARD)['reaction_used']
    assert not instant_counterspell_service.windows(battle.session) and battle.rolls[at:] == [(20, 12)]


@pytest.mark.parametrize('native_boss', ['two-falls'], indirect=True, ids=['legendary'])
async def test_legendary_npc_shield_expires_if_the_defender_starts_its_turn_next(client, db_session, native_boss):
    battle = native_boss
    await prepare(db_session, battle, observer=True)
    order = list(battle.combat.turn_order)
    current = battle.combat.current_turn_index
    assert order[current]['character_id'] == battle.ward.id
    defender = next(row for row in order if row['character_id'] == WIZARD)
    order.remove(defender)
    order.insert(current + 1, {**defender, 'initiative': order[current]['initiative']})
    battle.combat.turn_order = order
    await db_session.commit()

    endpoint, original, opened, at = await open_attack(client, db_session, battle)
    assert opened['pending_counterspell'] and opened['pending_defense']
    assert battle.combat.current_turn_index == current
    board = await get(client, battle, 'before-next-initiative', battle.guest)
    prompt = board['turn_states'][battle.rescuer.id]['pending_spell_reaction']
    decline = choice(battle.rescuer, battle.combat, prompt, 'decline')
    settled = await post(client, battle, 'finish-before-defender-turn', '/reaction', battle.guest, decline)
    terminal = await post(client, battle, 'settled-after-defender-turn', endpoint, battle.host, original)
    await state(db_session, battle)
    assert_attack(terminal, 12, 20, False)
    assert battle.combat.turn_order[battle.combat.current_turn_index]['character_id'] == WIZARD
    assert 'shield_spell' not in enemy(battle, WIZARD)['conditions']
    assert not get_turn_state(battle.combat, WIZARD).get('reaction_used')
    assert 'shield_spell' not in terminal['target_state']['conditions']
    assert settled['target_state']['conditions'] == terminal['target_state']['conditions']
    assert await post(client, battle, 'next-turn-replay', endpoint, battle.host, original) == terminal
    assert battle.rolls[at:] == [(20, 12)]



@pytest.mark.parametrize('native_boss', ['lair-cast'], indirect=True, ids=['scene-lair'])
async def test_scene_lair_attack_can_resume_through_npc_shield_without_a_source_creature(
        client, db_session, native_boss):
    battle = native_boss
    await prepare(db_session, battle, observer=True)
    world = deepcopy(battle.session.game_state)
    source = next(row for row in world['enemies'] if row['id'] == battle.source_id)
    world.update(lair_id='scene-lair-332', lair_name='Authored cavern', lair_actions=source.pop('lair_actions'))
    battle.source_id = world['lair_id']
    battle.session.game_state = world
    await db_session.commit()

    endpoint, original, opened, at = await open_attack(client, db_session, battle)
    assert opened['pending_counterspell'] and opened['attack']['attacker_id'] == battle.source_id
    assert battle.source_id not in battle.combat.entity_positions
    board = await get(client, battle, 'scene-lair-counterspell-window', battle.guest)
    prompt = board['turn_states'][battle.rescuer.id]['pending_spell_reaction']
    selected = choice(battle.rescuer, battle.combat, prompt, 'counterspell', spell_slot_level=3)
    child = await post(client, battle, 'counter-scene-lair-shield', '/reaction', battle.guest, selected)
    terminal = await post(client, battle, 'replay-scene-lair', endpoint, battle.host, original)
    stored = await state(db_session, battle)
    assert terminal['source_id'] == battle.source_id
    assert_attack(terminal, 12, 15, True)
    assert terminal['total_damage'] == 4 and not any(terminal.get(key) for key in WAITING)
    assert child['reaction_effect']['counterspelled'] and not child['reaction_effect']['hit_blocked']
    assert enemy(battle, WIZARD)['hp_current'] == 96
    assert enemy(battle, WIZARD)['spell_slots'] == {'1st': 0, '2nd': 0}
    assert battle.session.game_state['lair_action_used_round'] == battle.combat.round_number
    assert battle.rolls[at:] == [(20, 12), (6, 4)]
    assert await post(client, battle, 'same-counter-scene-lair-shield', '/reaction', battle.guest, selected) == child
    assert await state(db_session, battle) == stored
