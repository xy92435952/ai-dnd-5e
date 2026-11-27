"""A real guest answers two paid defenses while a held Fireball shares one roll."""
from copy import deepcopy

import pytest

from api.combat.schemas import GrappleShoveRequest
from services.combat_command_service import combat_command_fingerprint, combat_receipt
from services.combat_turn_command_service import turn_command_key
from services.gameplay_domain import read_gameplay_state, write_gameplay_state
from tests.integration.test_battle_master_maneuvering import battle, maneuver_battle, trip_battle  # noqa: F401
from tests.integration.test_c207_control_presence import engine  # noqa: F401
from tests.integration.test_long_casting_counterspell import choice as counter_choice
from tests.integration.test_ordinary_shove_ready_spell_receipts_208 import prepare_casters
from tests.integration.test_ready_enemy_weapon_shield_counters_189 import capture, request
from tests.integration.test_ready_missiles_mixed_shields_real_asgi_195 import peers
from tests.integration.test_ready_sequential_ray_shield_real_asgi_197 import owned_prompt
from tests.integration.test_ready_trigger_choice import choice as ready_choice
from tests.integration.test_weapon_shield_counterspell_186 import recorded_dice  # noqa: F401


@pytest.mark.integration
async def test_shove_held_fireball_binds_two_distinct_defenses_to_original_contest(
        client, app, engine, db_session, maneuver_battle, combat_turn_intent, recorded_dice, monkeypatch):
    session, combat, hero, shover, headers, _, _ = maneuver_battle
    holder, observer, guest_headers = await prepare_casters(db_session, maneuver_battle,
        'Fireball', 3, sequential=False, has_shield=True, multiplayer=True, dual=True, occupied=False)
    holder.spell_slots, holder.equipment = {'3rd': 1}, {'gear': ['Component Pouch']}
    enemies = deepcopy(session.game_state['enemies'])
    for actor in enemies[:2]:
        actor['known_spells'] = actor['prepared_spells'] = ['Absorb Elements']
    enemies[2]['spell_slots'] = {'1st': 0}
    session.game_state = {**session.game_state, 'enemies': enemies}
    combat.entity_positions = {**combat.entity_positions,
        holder.id: {'x': 4, 'y': 4}, observer.id: {'x': 17, 'y': 6}}
    await db_session.commit()
    url = f'/game/combat/{session.id}'

    async def native(label, route='', payload=None, *, auth=headers, status=200):
        return await request(client, label, url + route, auth, payload, status=status)

    pool = [1, 2, 3, 4, 4, 3, 2, 5]
    original_draws = [(20, 19), (20, 1), (20, 4), (20, 17), *((6, die) for die in pool)]
    rng, rolls = recorded_dice
    rng(d20=[19, 1, 4, 17], damage=pool)
    declare = await combat_turn_intent(session.id, {'entity_id': holder.id, 'action_type': 'spell',
        'target_id': 'target', 'trigger': 'target_moves', 'spell_name': 'Fireball', 'spell_level': 3,
        'aoe_center': '12_6'})
    held = await native('original-held-fireball', '/ready-action', declare)
    assert held['turn_state']['action_used'] and not held['turn_state']['reaction_used']
    await native('advance-to-shover', '/end-turn', await combat_turn_intent(session.id))
    shove = await combat_turn_intent(session.id, {'action_type': 'shove', 'shove_type': 'push', 'target_id': 'target'})
    parent_key = turn_command_key(GrappleShoveRequest(**shove))
    tokens = [auth['Authorization'].removeprefix('Bearer ') for auth in (headers, guest_headers)]

    async with peers(app, engine, monkeypatch, session.id, tokens) as (host, guest):
        moved = await native('original-paid-shove', '/grapple-shove', shove)
        assert moved['pending_movement'] and moved['turn_state']['attacks_made'] == 1
        assert (moved['attacker_roll']['d20'], moved['target_roll']['d20']) == (19, 1)
        release = ready_choice(holder, combat, moved['reaction_prompt'], 'ready_spell')
        offsets = [len(host.messages), len(guest.messages)]
        opening = await native('real-fireball-release', '/reaction', release)
        assert opening.get('pending_counterspell') and opening.get('pending_movement') and opening.get('pending_defense')
        assert opening['reaction_prompt'] is None and rolls == original_draws
        first = owned_prompt(host, guest, offsets, 'guest', 'first-absorb-real-asgi')
        assert first['caster_id'] == 'target' and first['reactor_character_id'] == observer.id
        decline_first = counter_choice(observer, combat, first, 'decline')
        offsets = [len(host.messages), len(guest.messages)]
        continued = await native('decline-first-enemy-absorb', '/reaction', decline_first, auth=guest_headers)
        assert continued['pending_counterspell'] and continued['pending_movement'] and continued['pending_defense']
        capture('second-absorb-raw-sockets', {'host': host.messages[offsets[0]:],
            'guest': guest.messages[offsets[1]:]})
        second = owned_prompt(host, guest, offsets, 'guest', 'second-absorb-real-asgi')
        assert second['caster_id'] == 'backup' and second['reactor_character_id'] == observer.id
        assert first['pending_reaction_id'] != second['pending_reaction_id']
        await db_session.refresh(session)
        await db_session.refresh(combat)
        window, = read_gameplay_state(session).adjudication.instant_counter_windows.values()
        assert window.caster_id == 'backup' and window.cast_state['movement_owner_id'] == 'target'
        assert window.cast_state['shove_move_receipt'] == parent_key
        area = window.cast_state['parent_frame']['context']['pending']['area_sequence']
        assert area['phase'] == 'defenses' and area['targets'][area['index']] == 'backup'
        assert area['shared_damage']['dice']['base_roll']['rolls'] == pool
        assert not area['results'] and rolls == original_draws
        assert [item['hp_current'] for item in session.game_state['enemies'][:2]] == [100, 100]
        assert [item['spell_slots'] for item in session.game_state['enemies'][:2]] == [{'1st': 0}, {'1st': 0}]
        first_key = f"reaction:{decline_first['pending_reaction_id']}"
        prior = next(row for row in window.cast_state['movement_receipts'] if row['key'] == first_key)
        original_fp = combat_command_fingerprint(prior['payload'])
        assert prior['actor_id'] == observer.id and combat_receipt(session, first_key).fingerprint == original_fp
        decline_second = counter_choice(observer, combat, second, 'decline')
        await native('forbidden-host-second', '/reaction', decline_second, status=403)
        state = read_gameplay_state(session)
        state.adjudication.combat_commands[first_key].fingerprint = '0' * 64
        write_gameplay_state(session, state)
        await db_session.commit()
        await native('tampered-prior-choice', '/reaction', decline_second, auth=guest_headers, status=409)
        state = read_gameplay_state(session)
        state.adjudication.combat_commands[first_key].fingerprint = original_fp
        write_gameplay_state(session, state)
        await db_session.commit()
        done = await native('decline-second-enemy-absorb', '/reaction', decline_second, auth=guest_headers)
        assert not done['pending_movement'] and not done['pending_counterspell']
        assert await native('exact-second-decline', '/reaction', decline_second, auth=guest_headers) == done
        capture('two-absorptions-real-asgi', {'host': host.messages, 'guest': guest.messages})

    terminal = await native('exact-terminal-paid-shove', '/grapple-shove', shove)
    ready, = terminal['ready_action_results']
    effects = ready['dice_detail']['enemy_absorptions']
    assert [(effect['reactor_id'], effect['original_damage'], effect['reduced_damage']) for effect in effects] == [
        ('target', 24, 12), ('backup', 12, 6)]
    assert [(target['target_id'], target['save']['d20'], target['damage']) for target in ready['target_results']] == [
        ('target', 4, 12), ('backup', 17, 6)]
    assert terminal['attacker_roll'] == moved['attacker_roll'] and terminal['target_roll'] == moved['target_roll']
    assert terminal['turn_state']['attacks_made'] == 1 and rolls == original_draws
    assert await native('same-terminal-shove', '/grapple-shove', shove) == terminal
    assert not (await native('exact-first-decline', '/reaction', decline_first, auth=guest_headers))['pending_movement']
    await db_session.refresh(session)
    await db_session.refresh(combat)
    await db_session.refresh(holder)
    await db_session.refresh(observer)
    assert [item['hp_current'] for item in session.game_state['enemies'][:2]] == [88, 94]
    assert combat.entity_positions['target'] == {'x': 9, 'y': 6}
    assert holder.spell_slots == {'3rd': 0} and observer.spell_slots == {'3rd': 1}
    assert not read_gameplay_state(session).adjudication.instant_counter_windows
