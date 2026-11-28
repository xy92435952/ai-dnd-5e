"""A paid Feather Fall nested in Ready movement from Thunderwave's push."""

from collections import deque
from copy import deepcopy
from uuid import uuid4

import pytest

from services.combat_death_save_service import turn_token
from services.combat_movement_frame_service import movement_frame
from services.combat_turn_state_service import get_turn_state
from services.dnd_rules import calc_derived
from services.instant_counterspell_service import windows
from services.long_casting_clock_service import finish_combat_clock
from tests.integration.test_reaction_move_feather_fall_173 import authored_reaction_drop, upload_env  # noqa: F401
from tests.integration.test_reaction_move_group_feather_payment_245 import enable_counter_chain
from tests.integration.test_reaction_move_simultaneous_feather_fall_245 import (
    CARRIER_DROP, PASSENGER_DROP, add_carrier_ledge, fall_choice, grouped_prompt,
)


async def native(client, url, route, auth, request=None, *, status=200):
    response = await (client.get(url + route, headers=auth) if request is None
        else client.post(url + route, headers=auth, json=request))
    assert response.status_code == status, (route, response.status_code, response.json().get('detail'))
    return response.json()


@pytest.mark.integration
@pytest.mark.parametrize('paid_counterspell', [False, True], ids=['untaken-counter', 'paid-counter'])
@pytest.mark.parametrize('authored_reaction_drop', ['passenger_feather_fall'], indirect=True)
async def test_closing_paid_feather_fall_settles_thunderwave_and_its_nested_ready_move(
        client, db_session, authored_reaction_drop, paid_counterspell):
    fixture = authored_reaction_drop
    _, session, combat, hero, carrier, caster, passenger, host, guest, queues, rolls = fixture
    await add_carrier_ledge(db_session, fixture)
    guard, helper = await enable_counter_chain(db_session, session, combat, hero, caster)
    hero.char_class, hero.subclass, hero.level = 'Wizard', None, 5
    hero.derived = calc_derived(hero.char_class, hero.level, hero.ability_scores)
    hero.known_spells = hero.prepared_spells = ['Thunderwave']
    hero.spell_slots = {'1st': 3}
    hero.equipment, hero.class_resources = {}, {}

    mover = 'c336-pushed-scout'
    enemies = session.game_state['enemies']
    scout = {**deepcopy(enemies[0]), 'id': mover, 'name': 'Pushed scout',
        'known_spells': [], 'prepared_spells': [], 'spell_slots': {}}
    session.game_state = {**session.game_state, 'enemies': [*enemies, scout]}
    combat.entity_positions = {**combat.entity_positions, hero.id: {'x': 2, 'y': 5, 'z': 20},
        guard: {'x': 15, 'y': 5, 'z': 20}, helper.id: {'x': 15, 'y': 4, 'z': 20},
        mover: {'x': 3, 'y': 5, 'z': 20}}
    combat.turn_order = [*combat.turn_order, {'character_id': mover, 'name': scout['name'],
        'is_enemy': True, 'is_player': False, 'initiative': 0}]
    wave_turn = combat.current_turn_index
    combat.current_turn_index = next(i for i, entry in enumerate(combat.turn_order)
        if entry['character_id'] == carrier.id)
    combat.turn_states = {**combat.turn_states,
        carrier.id: {**get_turn_state(combat, carrier.id), 'action_used': False}}
    queues[20] = deque([20, 1])
    queues[8] = deque([5, 7])
    before_cast_roll_count = len(rolls)
    await db_session.commit()

    url = f'/game/combat/{session.id}'
    declare = {'entity_id': carrier.id, 'action_type': 'move', 'target_id': mover,
        'move_to_x': 3, 'move_to_y': 6, 'combat_id': combat.id,
        'expected_turn_token': turn_token(combat), 'request_id': str(uuid4())}
    declared = await native(client, url, '/ready-action', guest, declare)
    combat.current_turn_index = wave_turn
    await db_session.commit()

    proposal = {'request_id': str(uuid4()), 'combat_id': combat.id, 'caster_id': hero.id,
        'spell_name': '雷鸣波', 'spell_level': 1, 'target_ids': [], 'aoe_center': '3_5',
        'area_include_origin': False, 'area_face_offset_ft': 0, 'expected_turn_token': turn_token(combat)}
    planned = await native(client, url, '/spell-roll', host, proposal)
    confirm = {'pending_spell_id': planned['pending_spell_id']}
    opened = await native(client, url, '/spell-confirm', host, confirm)
    assert opened['pending_movement'] and not opened.get('pending_counterspell')
    row = next(target for target in opened['target_results'] if target['target_id'] == mover)
    assert row['damage'] == 12 and not row['save']['success'] and row['save']['d20'] == 1
    assert row['forced_movement']['path'] == [{'x': 4, 'y': 5, 'z': 20}]

    ready = (await native(client, url, '', guest))['turn_states'][carrier.id]['pending_ready_trigger']
    release = {'character_id': carrier.id, 'combat_id': combat.id, 'target_id': mover,
        'pending_reaction_id': ready['pending_reaction_id'], 'reaction_type': 'ready_move'}
    released = await native(client, url, '/reaction', guest, release)
    assert released['pending_movement']

    prompt = grouped_prompt(await native(client, url, '', host), caster, carrier, passenger)
    cast = fall_choice(caster, combat, prompt, [passenger])
    paid = await native(client, url, '/reaction', host, cast)
    assert paid['reaction_prompt']['caster_id'] == guard
    read = await native(client, url, '', host)
    prompt = read['turn_states'][helper.id]['pending_spell_reaction']
    assert prompt['pending_reaction_id'] == paid['reaction_prompt']['pending_reaction_id']
    guest_state = (await native(client, url, '', guest))['turn_states'].get(helper.id, {})
    assert not guest_state.get('pending_spell_reaction')
    for route, auth, request in (('/spell-confirm', host, confirm), ('/reaction', guest, release)):
        waiting = await native(client, url, route, auth, request)
        assert waiting['pending_movement'] and waiting['pending_counterspell']
        assert waiting['pending_defense'] and waiting['pending_damage']
        assert (waiting['reaction_prompt'] or {}).get('reactor_character_id') == (
            helper.id if route == '/spell-confirm' else None)
    assert paid['pending_movement'] and paid['pending_counterspell']
    assert await native(client, url, '/reaction', host, cast) == paid
    await native(client, url, '/reaction', guest, cast, status=403)
    await db_session.refresh(session)
    await db_session.refresh(combat)
    window, = windows(session).values()
    assert (window.caster_id, window.reactor_id) == (caster.id, helper.id)
    assert window.cast_state['payment']['target_ids'] == [passenger.id]
    counter = None
    backup_id = 'c336-backup-counter'
    if paid_counterspell:
        enemies = session.game_state['enemies']
        backup = {**deepcopy(enemies[0]), 'id': backup_id, 'name': 'Second counterspell guard',
            'spell_slots': {'3rd': 1}}
        session.game_state = {**session.game_state, 'enemies': [*enemies, backup]}
        combat.entity_positions = {**combat.entity_positions, backup_id: {'x': 15, 'y': 6, 'z': 20}}
        witness_row = next(row for row in combat.turn_order if row['character_id'] == passenger.id)
        combat.turn_order = [
            *(row for row in combat.turn_order if row['character_id'] != passenger.id),
            {'character_id': backup_id, 'name': backup['name'], 'is_enemy': True, 'is_player': False, 'initiative': 0},
            witness_row,
        ]
        passenger.char_class, passenger.level = 'Wizard', 5
        passenger.known_spells = passenger.prepared_spells = ['Counterspell']
        passenger.spell_slots = {'3rd': 1}
        await db_session.commit()
        counter = {'character_id': helper.id, 'target_id': guard, 'combat_id': combat.id,
            'pending_reaction_id': prompt['pending_reaction_id'], 'reaction_type': 'counterspell',
            'spell_slot_level': 3}
        nested = await native(client, url, '/reaction', host, counter)
        assert nested['pending_movement'] and nested['pending_counterspell']
        assert nested['reaction_prompt']['caster_id'] == backup_id
        await db_session.refresh(session)
        await db_session.refresh(combat)
        window, = windows(session).values()
        assert window.reactor_id == passenger.id and window.stack[-1].caster_id == backup_id
    assert movement_frame(combat, mover, 0)['kind'] == 'area_push'
    assert movement_frame(combat, carrier.id, 1)['source']['parent_owner_id'] == mover
    positions = deepcopy(combat.entity_positions)
    assert positions[mover] == {'x': 4, 'y': 5, 'z': 20}
    assert positions[carrier.id] == CARRIER_DROP and positions[passenger.id] == PASSENGER_DROP
    saved_rolls = list(rolls)
    assert sorted(saved_rolls[before_cast_roll_count:]) == [(8, 5), (8, 7), (20, 1), (20, 20)]

    await finish_combat_clock(db_session, session, combat)
    stored = get_turn_state(combat, carrier.id)['ready_action_resolved']
    frames = (movement_frame(combat, mover, 0), movement_frame(combat, carrier.id, 1))
    assert combat.entity_positions == positions
    assert get_turn_state(combat, hero.id)['action_used']
    assert get_turn_state(combat, carrier.id)['reaction_used']
    assert get_turn_state(combat, caster.id)['reaction_used']
    assert bool(get_turn_state(combat, helper.id).get('reaction_used')) is paid_counterspell
    if paid_counterspell:
        assert get_turn_state(combat, backup_id)['reaction_used']
        assert not get_turn_state(combat, passenger.id).get('reaction_used')
    await db_session.delete(combat)
    await db_session.commit()

    assert await native(client, url, '/ready-action', guest, declare) == declared
    assert await native(client, url, '/spell-roll', host, proposal) == planned
    closed_wave = await native(client, url, '/spell-confirm', host, confirm)
    closed_release = await native(client, url, '/reaction', guest, release)
    closed_cast = await native(client, url, '/reaction', host, cast)
    closed_commands = [
        ('wave', '/spell-confirm', host, confirm, closed_wave),
        ('ready', '/reaction', guest, release, closed_release),
        ('feather', '/reaction', host, cast, closed_cast),
    ]
    await native(client, url, '/reaction', guest, cast, status=403)
    if counter:
        closed_counter = await native(client, url, '/reaction', host, counter)
        closed_commands.append(('counter', '/reaction', host, counter, closed_counter))
        assert closed_counter['reaction_type'] == 'counterspell'
        await native(client, url, '/reaction', guest, counter, status=403)
    waiting_keys = ('pending_movement', 'pending_counterspell', 'pending_defense', 'pending_damage',
        'pending_save', 'reaction_prompt')
    residual = {
        name: {'combat_over': result.get('combat_over'),
            'waiting': [key for key in waiting_keys if result.get(key)]}
        for name, _, _, _, result in closed_commands
        if result.get('combat_over') is not True or any(result.get(key) for key in waiting_keys)
    }
    assert not residual and frames == (None, None), (residual, [frame is not None for frame in frames])
    for _, route, auth, command, result in closed_commands:
        assert result['entity_positions'] == positions
        assert result['target_results'] == closed_wave['target_results']
        for dice in (result['dice_detail'], result['dice_result']['dice']):
            assert dice['base_roll']['rolls'] == [5, 7] and dice['base_roll']['total'] == 12
            assert dice['target_results'] == closed_wave['target_results']
        assert await native(client, url, route, auth, command) == result
    ended_row = next(target for target in closed_wave['target_results'] if target['target_id'] == mover)
    assert ended_row['damage'] == row['damage'] and ended_row['save'] == row['save']
    forced = ended_row['forced_movement']
    assert forced['path'] == row['forced_movement']['path'] and not forced.get('pending_movement')
    stopped_ready, = [entry for entry in forced['ready_action_results'] if entry['actor_id'] == carrier.id]
    for entry in (stored, stopped_ready):
        assert not entry.get('pending_movement') and not entry.get('reaction_prompt')
        assert entry['path'] == [{'x': 4, 'y': 6}] and entry['distance_ft'] == entry['cost_ft'] == 5
        assert entry['movement_stop']['reason'] == 'combat_ended'
    payment = closed_cast['reaction_effect']
    assert payment['target_ids'] == [passenger.id] and payment['outcome'] == 'cancelled'
    assert payment['feather_fall_descents'] == []
    for actor in (hero, carrier, caster, passenger, helper, session):
        await db_session.refresh(actor)
    assert not session.combat_active and not windows(session)
    assert hero.spell_slots == {'1st': 2}
    assert carrier.hp_current == 24 and passenger.hp_current == 30
    assert caster.spell_slots == {'1st': 1}
    assert helper.spell_slots == {'3rd': 0 if paid_counterspell else 1}
    if paid_counterspell:
        assert passenger.spell_slots == {'3rd': 1}
        assert session.game_state['enemies'][-1]['spell_slots'].get('3rd', 0) == 0
    assert session.game_state['enemies'][0]['spell_slots'].get('3rd', 0) == 0
    assert session.game_state['enemies'][1]['hp_current'] == 88
    assert rolls == saved_rolls
