"""Closing a battle closes each paid boss Feather Fall receipt."""

from copy import deepcopy

import pytest

from services.combat_boss_save_damage_service import get_boss_frame
from services.instant_counterspell_service import windows
from services.long_casting_clock_service import finish_combat_clock
from tests.integration.test_boss_feather_fall_179 import (
    enemy, get, native_boss, post, reaction, state, upload_env,  # noqa: F401
)
from tests.integration.test_boss_simultaneous_feather_fall_243 import (
    ACTION_DICE, offer_targets, open_action as open_party_action, prepare_peer_drop,
)
from tests.integration.test_enemy_ally_boss_feather_fall_280 import (
    ALLY, BACKUP, open_action as open_hostile_action, prepare as prepare_hostile,
)
from tests.integration.test_long_casting_counterspell import choice as counter_choice


async def close_battle(db, battle):
    positions = deepcopy(battle.combat.entity_positions)
    rolls = list(battle.rolls)
    assert get_boss_frame(battle.combat) is not None
    await finish_combat_clock(db, battle.session, battle.combat)
    frame_closed = get_boss_frame(battle.combat) is None
    await db.delete(battle.combat)
    await db.commit()
    for actor in (battle.session, battle.ward, battle.peer, battle.rescuer, *([battle.backup] if battle.backup else [])):
        await db.refresh(actor)
    assert not battle.session.combat_active and not windows(battle.session)
    return frame_closed, positions, rolls, deepcopy(battle.session.game_state)


def assert_closed_receipt(result, kind):
    assert result['combat_over'] is True
    assert result['combat'] is None
    assert not any(result.get(field) for field in (
        'reaction_prompt', 'pending_counterspell', 'pending_defense', 'pending_damage',
        'pending_save', 'pending_concentration', 'awaiting_reaction', 'player_can_react',
    ))
    for field in ('dice_result', 'special_action', f'{kind}_action'):
        summary = result.get(field)
        assert summary and summary['awaiting_reaction'] is False, field
        assert summary['damage_roll']['rolls'] == [6, 6]


@pytest.mark.integration
@pytest.mark.parametrize('native_boss', ['counter-counter'], indirect=True)
async def test_paid_party_boss_feather_fall_closes_the_original_boss_and_spell(
        client, db_session, native_boss):
    battle = native_boss
    _, peer_drop = await prepare_peer_drop(db_session, battle)
    endpoint, command, prompt, dice_at = await open_party_action(client, db_session, battle)
    targets = [battle.ward.id, battle.peer.id]
    assert offer_targets(prompt) == set(targets)
    cast = reaction(battle, battle.rescuer, prompt, 'feather_fall', target_id=battle.ward.id,
        feather_fall_target_ids=targets)
    opened = await post(client, battle, 'pay-party-boss-fall', '/reaction', battle.guest, cast)
    await state(db_session, battle)
    window, = windows(battle.session).values()
    assert opened['pending_counterspell'] and window.reactor_id == battle.backup.id
    assert battle.rolls[dice_at:] == ACTION_DICE
    assert battle.ward.hp_current == battle.peer.hp_current == 88
    assert battle.rescuer.spell_slots == {'1st': 1} and battle.backup.spell_slots == {'3rd': 1}
    assert enemy(battle, battle.counter_id)['spell_slots'] == {'3rd': 0}

    frame_closed, positions, rolls, saved = await close_battle(db_session, battle)
    boss = await post(client, battle, 'closed-party-original-boss', endpoint, battle.host, command)
    child = await post(client, battle, 'closed-party-feather-fall', '/reaction', battle.guest, cast)
    assert frame_closed
    assert_closed_receipt(boss, battle.kind)
    assert_closed_receipt(child, battle.kind)
    assert child['reaction_effect']['outcome'] == 'cancelled'
    assert child['reaction_effect']['target_ids'] == targets
    assert child['reaction_effect']['feather_fall_descents'] == []
    assert boss['damage_roll']['rolls'] == [6, 6]
    assert boss['entity_positions'] == positions and positions[battle.peer.id] == peer_drop
    assert await post(client, battle, 'closed-party-original-again', endpoint, battle.host, command) == boss
    assert await post(client, battle, 'closed-party-feather-again', '/reaction', battle.guest, cast) == child
    await db_session.refresh(battle.session)
    assert battle.session.game_state == saved and battle.rolls == rolls
    assert battle.ward.hp_current == battle.peer.hp_current == 88
    assert battle.rescuer.spell_slots == {'1st': 1} and battle.backup.spell_slots == {'3rd': 1}
    assert enemy(battle, battle.counter_id)['spell_slots'] == {'3rd': 0}
    assert enemy(battle, battle.source_id)['legendary_action_uses_remaining'] == 1


@pytest.mark.integration
@pytest.mark.parametrize('native_boss', ['two-falls', 'lair-cast'], indirect=True, ids=['legendary', 'lair'])
async def test_paid_hostile_boss_feather_fall_closes_original_cards_without_refunding(
        client, db_session, native_boss):
    battle = native_boss
    nested = battle.kind == 'lair'
    ally_point = {'x': 13, 'y': 4, 'z': 20} if nested else None
    targets, points = await prepare_hostile(db_session, battle, 2, observer=True, nested=nested, ally_point=ally_point)
    if nested:
        # The ward sees the backup at 55 feet and both earlier casters are 65 feet away.
        battle.combat.entity_positions = {**battle.combat.entity_positions,
            battle.ward.id: {'x': 0, 'y': 6, 'z': 20}, battle.rescuer.id: {'x': 13, 'y': 6, 'z': 20}}
        battle.ward.char_class = 'Wizard'
        battle.ward.level = 5
        battle.ward.known_spells = battle.ward.prepared_spells = ['Counterspell']
        battle.ward.spell_slots = {'3rd': 1}
        await db_session.commit()
    endpoint, command, opened, dice_at = await open_hostile_action(client, db_session, battle, targets)
    assert opened['pending_counterspell'] and opened['pending_damage']
    assert battle.rolls[dice_at:] == ACTION_DICE
    window, = windows(battle.session).values()
    assert window.caster_id == ALLY and window.reactor_id == battle.rescuer.id
    assert enemy(battle, ALLY)['spell_slots'] == {'1st': 0, '2nd': 0}
    assert battle.rescuer.spell_slots == {'3rd': 1}
    snapshot = await get(client, battle, 'hostile-feather-counter-owner', battle.guest)
    prompt = snapshot['turn_states'][battle.rescuer.id]['pending_spell_reaction']
    assert prompt['caster_id'] == ALLY
    if nested:
        counter = counter_choice(battle.rescuer, battle.combat, prompt, spell_slot_level=3)
        waiting = await post(client, battle, 'paid-hostile-feather-counter', '/reaction', battle.guest, counter)
        assert waiting['pending_counterspell']
        await state(db_session, battle)
        window, = windows(battle.session).values()
        assert window.reactor_id == battle.ward.id and window.stack[-1].caster_id == BACKUP
        assert battle.rescuer.spell_slots == enemy(battle, BACKUP)['spell_slots'] == {'3rd': 0}
        assert battle.ward.spell_slots == {'3rd': 1}
        snapshot = await get(client, battle, 'hostile-counter-counter-owner', battle.host)
        assert snapshot['turn_states'][battle.ward.id]['pending_spell_reaction']['caster_id'] == BACKUP
        assert battle.rolls[dice_at:] == ACTION_DICE
    round_spent = battle.combat.round_number

    frame_closed, positions, rolls, saved = await close_battle(db_session, battle)
    boss = await post(client, battle, 'closed-hostile-original-boss', endpoint, battle.host, command)
    assert frame_closed
    assert_closed_receipt(boss, battle.kind)
    assert boss['reaction_effect']['outcome'] == 'cancelled'
    assert boss['reaction_effect']['target_ids'] == targets
    assert boss['reaction_effect']['feather_fall_descents'] == []
    assert boss['entity_positions'] == positions
    assert [positions[identity] for identity in targets] == points
    assert await post(client, battle, 'closed-hostile-original-again', endpoint, battle.host, command) == boss
    if nested:
        child = await post(client, battle, 'closed-hostile-paid-counter', '/reaction', battle.guest, counter)
        assert_closed_receipt(child, battle.kind)
        assert child['reaction_effect'] == boss['reaction_effect']
        assert child['remaining_slots'] == {'3rd': 0}
        assert await post(client, battle, 'closed-hostile-counter-again', '/reaction', battle.guest, counter) == child
    await db_session.refresh(battle.session)
    assert battle.session.game_state == saved and battle.rolls == rolls
    assert [enemy(battle, identity)['hp_current'] for identity in targets] == [88, 88]
    assert enemy(battle, ALLY)['spell_slots'] == {'1st': 0, '2nd': 0}
    assert battle.rescuer.spell_slots == {'3rd': 0 if nested else 1}
    if nested:
        assert battle.ward.spell_slots == {'3rd': 1} and enemy(battle, BACKUP)['spell_slots'] == {'3rd': 0}
    if battle.kind == 'legendary':
        assert enemy(battle, battle.source_id)['legendary_action_uses_remaining'] == 1
    else:
        assert battle.session.game_state['lair_action_used_round'] == round_spent
