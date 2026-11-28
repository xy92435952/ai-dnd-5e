"""Closing a paid Feather Fall closes its original Maneuvering Attack receipts."""

from copy import deepcopy
from uuid import uuid4

import pytest

from models import Character
from services.character_control_service import set_character_control
from services.combat_movement_frame_service import movement_frame
from services.combat_turn_state_service import get_turn_state
from services.feather_fall_motion_service import _ledger
from services.instant_counterspell_service import windows
from services.long_casting_clock_service import finish_combat_clock, world_tick
from tests.integration.test_reaction_move_feather_fall_173 import authored_reaction_drop, upload_env  # noqa: F401
from tests.integration.test_reaction_move_group_feather_payment_245 import open_paid_group
from tests.integration.test_reaction_move_simultaneous_feather_fall_245 import CARRIER_DROP, PASSENGER_DROP, native


pytestmark = [pytest.mark.integration,
    pytest.mark.parametrize('authored_reaction_drop', ['passenger_feather_fall'], indirect=True)]

BACKUP = 'c335-counterspell-backup'
WAITING_FLAGS = ('pending', 'pending_movement', 'pending_counterspell', 'pending_defense',
    'pending_damage', 'pending_save', 'pending_concentration', 'reaction_prompt')


async def add_paid_counterspell(db, client, url, session, combat, helper, host, counter):
    guard = session.game_state['enemies'][0]
    backup = {**deepcopy(guard), 'id': BACKUP, 'name': 'Second counterspell guard',
        'hp_current': 100, 'spell_slots': {'3rd': 1}}
    witness = Character(id=str(uuid4()), session_id=session.id, user_id=helper.user_id,
        name='Third counterspell witness', race=helper.race, char_class='Wizard', level=5,
        ability_scores=deepcopy(helper.ability_scores), derived=deepcopy(helper.derived),
        hp_current=30, is_player=False, known_spells=['Counterspell'],
        prepared_spells=['Counterspell'], spell_slots={'3rd': 1})
    db.add(witness)
    set_character_control(session, witness, user_id=helper.user_id)
    session.game_state = {**session.game_state, 'enemies': [guard, backup]}
    combat.entity_positions = {**combat.entity_positions, BACKUP: {'x': 8, 'y': 5, 'z': 20},
        witness.id: {'x': 8, 'y': 6, 'z': 20}}
    combat.turn_order = [*combat.turn_order,
        {'character_id': BACKUP, 'name': backup['name'], 'initiative': 0, 'is_player': False, 'is_enemy': True},
        {'character_id': witness.id, 'name': witness.name, 'initiative': 0, 'is_player': True, 'is_enemy': False}]
    await db.commit()

    waiting = await native(client, url, '/reaction', host, counter)
    assert waiting['pending_counterspell'] and waiting['pending_movement']
    await db.refresh(session)
    await db.refresh(combat)
    window, = windows(session).values()
    assert window.reactor_id == witness.id and window.stack[-1].caster_id == BACKUP
    return witness


@pytest.mark.parametrize('paid_counter', [False, True], ids=['feather-only', 'paid-counterspell'])
async def test_paid_group_reaction_move_closes_each_original_receipt(
        client, db_session, authored_reaction_drop, paid_counter):
    _, session, combat, hero, carrier, caster, passenger, host, guest, queues, rolls = authored_reaction_drop
    url, damage, before_damage, move, cast, _, counter, helper, window = await open_paid_group(
        client, db_session, authored_reaction_drop)
    witness = await add_paid_counterspell(db_session, client, url, session, combat, helper, host, counter) if paid_counter else None
    guard_id = session.game_state['enemies'][0]['id']
    expected_counter_slots = {'3rd': 0 if paid_counter else 1}
    original_positions = deepcopy(combat.entity_positions)
    original_rolls = list(rolls)
    original_tick = world_tick(session)
    assert original_positions[carrier.id] == CARRIER_DROP and original_positions[passenger.id] == PASSENGER_DROP
    assert get_turn_state(combat, carrier.id)['movement_used'] == 25
    assert get_turn_state(combat, carrier.id)['reaction_used']
    assert get_turn_state(combat, caster.id)['reaction_used']
    assert get_turn_state(combat, guard_id)['reaction_used']
    assert bool(get_turn_state(combat, helper.id).get('reaction_used')) is paid_counter
    if witness:
        assert get_turn_state(combat, BACKUP)['reaction_used']
        assert not get_turn_state(combat, witness.id).get('reaction_used')
    assert movement_frame(combat, carrier.id, 0)
    move_waiting = await native(client, url, '/reaction', guest, move)
    assert move_waiting['dice_result']['movement']['pending_movement']

    await finish_combat_clock(db_session, session, combat)
    frame_closed = movement_frame(combat, carrier.id, 0) is None
    assert combat.entity_positions == original_positions
    assert get_turn_state(combat, carrier.id)['movement_used'] == 25
    await db_session.delete(combat)
    await db_session.commit()
    await db_session.refresh(session)
    assert not session.combat_active and not windows(session)
    assert world_tick(session) == original_tick + 1
    paid = _ledger(session)['combat_payments'][window.cast_state['fall_snapshot']['cast_id']][caster.id]
    assert paid['outcome'] == 'cancelled' and paid['payment']['target_ids'] == [passenger.id]
    assert not _ledger(session)['casts']
    saved = deepcopy(session.game_state)

    commands = [('damage', '/damage-roll', host, guest, damage), ('move', '/reaction', guest, host, move),
        ('feather', '/reaction', host, guest, cast)]
    if paid_counter:
        commands.append(('counter', '/reaction', host, guest, counter))
    results, stale = {}, [] if frame_closed else ['movement_frame']
    for label, endpoint, owner, other, body in commands:
        await native(client, url, endpoint, other, body, status=403)
        reply = await client.post(url + endpoint, headers=owner, json=body)
        result = results[label] = reply.json()
        if reply.status_code != 200:
            stale.append(f'{label}: {reply.status_code} {result}')
            continue
        assert await native(client, url, endpoint, owner, body) == result
        movement = (result.get('dice_result') or {}).get('movement')
        for path, payload in ((label, result), (f'{label}.dice_result.movement', movement),
                (f'{label}.reaction_movement_result', result.get('reaction_movement_result')),
                (f'{label}.movement_result', result.get('movement_result'))):
            stale.extend(f'{path}.{flag}' for flag in WAITING_FLAGS if (payload or {}).get(flag))
        if not result.get('combat_over'):
            stale.append(f'{label}.combat_over')

    await native(client, url, '/reaction', host, {**cast, 'feather_fall_target_ids': [carrier.id]}, status=409)
    if paid_counter:
        await native(client, url, '/reaction', host, {**counter, 'spell_slot_level': 4}, status=409)
    else:
        await native(client, url, '/reaction', host, counter, status=400)
    await db_session.refresh(session)
    for actor in (hero, carrier, caster, passenger, helper, *([witness] if witness else [])):
        await db_session.refresh(actor)
    assert session.game_state == saved and rolls == original_rolls and not any(queues.values())
    assert hero.class_resources['superiority_dice_remaining'] == 2
    assert carrier.hp_current == passenger.hp_current == 30
    assert caster.spell_slots == {'1st': 1} and helper.spell_slots == expected_counter_slots
    assert saved['enemies'][0]['spell_slots'] == {'3rd': 0}
    if witness:
        assert witness.spell_slots == {'3rd': 1} and saved['enemies'][1]['spell_slots'] == {'3rd': 0}

    assert not stale, ', '.join(stale)
    assert results['damage']['total_damage'] == before_damage['total_damage']
    assert results['damage']['maneuver_damage'] == before_damage['maneuver_damage']
    motion = results['move']['reaction_effect']
    assert motion['path'] == [{'x': 4, 'y': 6}] and motion['cost_ft'] == 5
    assert motion['stop_reason'] == 'combat_ended'
    assert not any(motion.get(flag) for flag in WAITING_FLAGS)
    assert results['move']['dice_result']['movement'] == motion
    assert results['move']['entity_positions'] == original_positions
    cancelled = results['feather']['reaction_effect']
    assert cancelled['outcome'] == 'cancelled' and cancelled['target_ids'] == [passenger.id]
    assert cancelled['feather_fall_descents'] == []
    if paid_counter:
        assert results['counter']['reaction_effect'] == cancelled
        assert results['counter']['remaining_slots'] == expected_counter_slots
