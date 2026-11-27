"""Prepared Thunderwave lets each valid terrain observer answer the saved chain."""

from copy import deepcopy
from datetime import datetime, timezone
from uuid import uuid4

import pytest
from sqlalchemy import select

from api.auth import create_token
from models import CombatState, SessionMember, User
from services.character_control_service import set_character_control
from services.combat_turn_state_service import get_turn_state
from services.instant_counterspell_service import windows
from tests.integration.test_enemy_absorb_direct_or_ray_218 import authentic_absorber, upload_env  # noqa: F401
from tests.integration.test_long_casting_counterspell import choice
from tests.integration.test_mending_targets import companion
from tests.integration.test_ready_enemy_weapon_shield_counters_189 import request
from tests.integration.test_ready_thunderwave_enemy_tile_241 import FIRE_CELL, ROLLS, ready_wave_setup
from tests.integration.test_weapon_shield_counterspell_186 import recorded_dice  # noqa: F401


async def second_observer(db, session, combat, caster, first):
    user = User(id=str(uuid4()), username=f'relay-observer-{uuid4().hex[:8]}', password_hash='unused')
    db.add(user)
    await db.flush()
    actor = await companion(db, session, caster)
    actor.user_id, actor.is_player, actor.name = user.id, True, 'Relaying wizard'
    actor.char_class, actor.level, actor.derived = first.char_class, first.level, deepcopy(first.derived)
    actor.known_spells = actor.prepared_spells = ['Counterspell']
    actor.spell_slots, actor.equipment, actor.conditions, actor.class_resources = {'3rd': 1}, {}, [], {}
    set_character_control(session, actor, user_id=user.id)
    db.add(SessionMember(session_id=session.id, user_id=user.id, character_id=actor.id, role='player',
        last_seen_at=datetime.now(timezone.utc).replace(tzinfo=None)))
    combat.turn_order = [*combat.turn_order, {'character_id': actor.id, 'name': actor.name, 'is_player': True}]
    combat.entity_positions = {**combat.entity_positions, actor.id: {'x': 19, 'y': 6}}
    await db.commit()
    return actor, {'Authorization': f'Bearer {create_token(user.id, user.username)}'}


async def current_observer(client, battle, peers):
    selected = []
    for actor, headers in peers:
        board = await request(client, 'read private relay prompt', battle.url, headers)
        for other, _ in peers:
            prompt = (board['turn_states'].get(other.id) or {}).get('pending_spell_reaction')
            if prompt:
                assert other.id == actor.id
                selected.append((actor, headers, prompt))
    assert len(selected) == 1
    return selected[0]


@pytest.mark.integration
@pytest.mark.parametrize('nested_counter', [False, True], ids=['let-counter-land', 'counter-counterspell'])
async def test_ready_terrain_relay_keeps_paid_spell_and_exact_receipts(client, db_session,
        authentic_absorber, combat_turn_intent, monkeypatch, nested_counter):
    session, combat, caster, first, target, _, _, _, _ = authentic_absorber
    other = await second_observer(db_session, session, combat, caster, first)
    battle = await ready_wave_setup(client, db_session, authentic_absorber, combat_turn_intent,
        monkeypatch, mode='counter', human=True)
    peers = ((battle.observer, battle.guest), other)
    action_url = battle.url + '/reaction'
    initial_actor, initial_headers, prompt = await current_observer(client, battle, peers)
    assert prompt['caster_id'] == target and prompt['hazard_target_id'] == target
    original = choice(initial_actor, combat, prompt, 'decline')
    handed = await request(client, 'decline first terrain observation', action_url, initial_headers, original)
    assert handed['pending_counterspell'] and not handed.get('reaction_prompt')
    replay_move = await request(client, 'original move while relaying', battle.url+'/move', battle.host, battle.move)
    assert replay_move['pending_movement'] and replay_move['pending_counterspell']
    assert not replay_move.get('reaction_prompt')
    replay_release = await request(client, 'original release while relaying', action_url, battle.host, battle.release)
    assert replay_release['pending_movement'] and replay_release['pending_counterspell']
    assert not replay_release.get('reaction_prompt')
    second_actor, second_headers, prompt = await current_observer(client, battle, peers)
    assert second_actor.id != initial_actor.id and prompt['caster_id'] == target
    counter = choice(second_actor, combat, prompt, 'counterspell', spell_slot_level=3)
    await request(client, 'previous observer cannot answer relay', action_url, initial_headers, counter, status=403)
    nested = await request(client, 'counter enemy terrain defense', action_url, second_headers, counter)
    assert nested['pending_counterspell'] and not nested.get('reaction_prompt')
    third_actor, third_headers, prompt = await current_observer(client, battle, peers)
    assert third_actor.id == initial_actor.id and prompt['caster_id'] == second_actor.id and prompt['spell_level'] == 3
    final_action = (choice(third_actor, combat, prompt, 'counterspell', spell_slot_level=3)
        if nested_counter else choice(third_actor, combat, prompt, 'decline'))
    settled = await request(client, 'settle terrain relay', action_url, third_headers, final_action)
    tile = 2 if nested_counter else 5
    assert settled['reaction_effect']['absorb_elements']['counterspelled'] is (not nested_counter)
    assert settled['target_state']['target_id'] == target
    assert settled['target_new_hp'] == 96 - tile and not settled['pending_movement']

    terminal = await request(client, 'saved outer move settled once', battle.url+'/move', battle.host, battle.move)
    results, = terminal['ready_action_results']
    victim, = results['target_results']
    hazard, = victim['forced_movement']['hazards']
    assert victim['damage'] == 4 and hazard['final_damage'] == tile
    assert terminal['entity_positions'][battle.mover] == {'x': 4, 'y': 9}
    assert terminal['entity_positions'][target] == FIRE_CELL
    for headers, command in ((initial_headers, original), (second_headers, counter), (third_headers, final_action)):
        reply = await request(client, 'previous terrain choice terminal replay', action_url, headers, command)
        assert not reply['pending_counterspell'] and not reply['pending_movement']
        assert reply['target_results'] == settled['target_results']
    assert await request(client, 'same outer move', battle.url+'/move', battle.host, battle.move) == terminal
    release = await request(client, 'saved Ready release', action_url, battle.host, battle.release)
    assert not release['pending_movement'] and not release['pending_counterspell']
    assert await request(client, 'same terminal release', action_url, battle.host, battle.release) == release
    assert await request(client, 'same Ready declaration', battle.url+'/ready-action', battle.host,
        battle.declaration) == battle.declared
    await db_session.refresh(session)
    await db_session.refresh(caster)
    await db_session.refresh(initial_actor)
    await db_session.refresh(second_actor)
    enemy, = session.game_state['enemies']
    assert (enemy['hp_current'], enemy['spell_slots'], caster.spell_slots) == (96 - tile, {'1st': 0}, {'1st': 1})
    assert initial_actor.spell_slots == {'3rd': int(not nested_counter)} and second_actor.spell_slots == {'3rd': 0}
    assert battle.draws == ROLLS and not windows(session)


@pytest.mark.integration
async def test_ready_terrain_lethal_counter_closes_one_combat(client, db_session, authentic_absorber,
        combat_turn_intent, monkeypatch):
    session, combat, caster, observer, target, host, guest, _, _ = authentic_absorber
    victim, = deepcopy(session.game_state['enemies'])
    victim['hp_current'] = 9
    session.game_state = {**session.game_state, 'enemies': [victim]}
    await db_session.commit()
    battle = await ready_wave_setup(client, db_session, authentic_absorber, combat_turn_intent,
        monkeypatch, mode='counter', human=True)
    await db_session.refresh(session)
    victim, = session.game_state['enemies']
    assert victim['hp_current'] == 5 and victim['spell_slots'] == {'1st': 0}
    assert battle.stage['pending_counterspell'] and session.combat_active
    await request(client, 'explicit end cannot bypass terrain window', battle.url + '/end', host,
        {'combat_id': combat.id, 'request_id': 'end-before-terrain'}, status=409)
    actor, headers, prompt = await current_observer(client, battle, ((observer, guest),))
    counter = choice(actor, combat, prompt, 'counterspell', spell_slot_level=3)
    done = await request(client, 'lethal terrain Counterspell', battle.url+'/reaction', headers, counter)
    assert done['target_state']['target_id'] == target and done['target_new_hp'] == 0
    assert done['combat_over'] and not done['pending_movement'] and not done['pending_counterspell']
    await db_session.refresh(session)
    victim, = session.game_state['enemies']
    assert victim['hp_current'] == 0 and not session.combat_active and not windows(session)
    assert await db_session.scalar(select(CombatState).where(CombatState.session_id == session.id)) is None
    persisted = deepcopy(session.game_state)
    assert await request(client, 'exact lethal counter receipt', battle.url+'/reaction', headers, counter) == done
    for path, payload in (('/move', battle.move), ('/reaction', battle.release)):
        reply = await request(client, 'original command ended once', battle.url+path, host, payload)
        assert reply['combat_over'] and not reply.get('pending_movement')
    await db_session.refresh(session)
    await db_session.refresh(observer)
    assert session.game_state == persisted and observer.spell_slots == {'3rd': 0} and battle.draws == ROLLS
