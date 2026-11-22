"""A real controller change preserves the saved hazard and both parent receipts."""
from collections import deque
from copy import deepcopy
from datetime import datetime
import os
from pathlib import Path
from uuid import uuid4

import pytest
from sqlalchemy import select

from api.auth import create_token
from models import GameLog, SessionMember, User
from services.character_control_service import set_character_control
from services.dnd_rules import calc_derived
from tests.integration.test_indomitable_hazards import hazard_battle, choice  # noqa: F401
from tests.integration.test_turn_start_indomitable_hazards import turn_hazard_battle, turn_request  # noqa: F401

pytestmark = pytest.mark.integration


def capture(family, name, response):
    directory = os.environ.get('B_HAZARD_PUBLIC_DIR')
    if directory:
        path = Path(directory) / f'{family}-{name}.json'
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open('xb') as stream:
            stream.write(response.content)


def public_only(value):
    if isinstance(value, dict):
        assert not {'hazard_absorb', 'continuation', 'completed_hazard', 'hazard_receipts',
                    'hazard_absorption_resolved', 'hazard_absorption_effect'}.intersection(value)
        for item in value.values():
            public_only(item)
    elif isinstance(value, list):
        for item in value:
            public_only(item)


async def state(db, actor, combat, sid):
    await db.refresh(actor)
    await db.refresh(combat)
    logs = list((await db.scalars(select(GameLog.id).where(GameLog.session_id == sid)
                                 .order_by(GameLog.id))).all())
    return deepcopy((actor.hp_current, actor.spell_slots, actor.class_resources,
                     actor.conditions, actor.condition_durations, combat.turn_states,
                     combat.entity_positions, logs))


@pytest.mark.parametrize('family', ['ordinary_move', 'turn_start'])
async def test_hazard_absorb_current_controller_and_all_original_receipts(client, db_session,
        hazard_battle, turn_hazard_battle, monkeypatch, family):
    # Both fixtures share one battle; use the two-actor setup in either family.
    session, hero, ward, combat, host, url = turn_hazard_battle
    if family == 'ordinary_move':
        actor = hero
        combat.grid_data = {'2_1': deepcopy(combat.grid_data['1_2'])}
        endpoint, parent = '/move', hazard_battle[4]
    else:
        actor = ward
        endpoint, parent = '/end-turn', turn_request(combat)
    actor.char_class, actor.subclass = 'Fighter', 'Eldritch Knight'
    actor.derived = calc_derived('Fighter', 13, actor.ability_scores, 'Eldritch Knight')
    actor.equipment, actor.known_spells, actor.prepared_spells = {}, ['Absorb Elements'], []
    actor.spell_slots = {'1st': 2, '3rd': 1}
    actor.class_resources = {'indomitable_remaining': 2}
    actor.concentration = None
    combat.grid_data = {key: {**cell, 'damage_dice': '4d10'} for key, cell in combat.grid_data.items()}
    host_id = session.user_id
    guest = User(id=str(uuid4()), username='hazard-owner-' + uuid4().hex, password_hash='unused')
    db_session.add(guest)
    await db_session.flush()
    actor.user_id, actor.is_player = guest.id, True
    session.is_multiplayer, session.host_user_id = True, host_id
    session.game_state = {**session.game_state, 'multiplayer': {
        'current_speaker_user_id': host_id, 'speak_round': 1,
        'party_groups': [{'id': 'main', 'name': 'Main', 'member_user_ids': [host_id, guest.id]}],
        'active_group_id': 'main'}}
    set_character_control(session, actor, user_id=guest.id)
    db_session.add_all([
        SessionMember(session_id=session.id, user_id=host_id, role='host',
                      character_id=hero.id if actor.id != hero.id else None, last_seen_at=datetime.utcnow()),
        SessionMember(session_id=session.id, user_id=guest.id, role='player',
                      character_id=actor.id, last_seen_at=datetime.utcnow())])
    await db_session.commit()
    guest_headers = {'Authorization': f'Bearer {create_token(guest.id, guest.username)}'}
    queues = {'d20': deque([1, 1]), 'damage': deque([5, 5, 5, 5])}
    rolls = []
    def roll(low, high):
        kind = 'd20' if high == 20 else 'damage'
        assert queues[kind], f'Unexpected reroll: {rolls}'
        value = queues[kind].popleft()
        assert low <= value <= high
        rolls.append((high, value))
        return value
    monkeypatch.setattr('services.dnd_dice.random.randint', roll)
    started = await client.post(url + endpoint, headers=guest_headers if family == 'ordinary_move' else host,
                                json=parent)
    assert started.status_code == 200, started.text
    own = await client.get(url, headers=guest_headers)
    assert own.status_code == 200, own.text
    public_only(own.json())
    save_prompt = own.json()['turn_states'][actor.id]['pending_indomitable']
    saved_choice = choice(actor, combat, save_prompt)
    selected = await client.post(url + '/reaction', headers=guest_headers, json=saved_choice)
    assert selected.status_code == 200, selected.text
    assert selected.json()['reaction_prompt']['trigger'] == 'hazard_absorb'
    assert not selected.json()['pending_save'] and selected.json()['pending_damage']
    await db_session.refresh(actor)
    assert actor.hp_current == 60 and actor.class_resources['indomitable_remaining'] == 1
    before_get = await state(db_session, actor, combat, session.id)
    snapshot = await client.get(url, headers=guest_headers)
    assert snapshot.status_code == 200, snapshot.text
    public_only(snapshot.json())
    prompt = snapshot.json()['turn_states'][actor.id]['pending_attack_reaction']
    assert prompt['trigger'] == 'hazard_absorb' and prompt['resolution_stage'] == 'before_damage'
    capture(family, 'waiting-get', snapshot)
    assert await state(db_session, actor, combat, session.id) == before_get
    absorb = choice(actor, combat, prompt, 'absorb_elements', target_id=actor.id, spell_slot_level=3)
    assert (await client.post(url + '/reaction', headers=host, json=absorb)).status_code == 403
    handoff = await client.post(f'/game/sessions/{session.id}/characters/{actor.id}/controller',
                               headers=guest_headers, json={'kind': 'ai', 'policy': 'assist'})
    assert handoff.status_code == 200, handoff.text
    handed = await state(db_session, actor, combat, session.id)
    for original in (saved_choice, absorb):
        assert (await client.post(url + '/reaction', headers=guest_headers, json=original)).status_code == 403
    assert await state(db_session, actor, combat, session.id) == handed
    host_view = await client.get(url, headers=host)
    assert host_view.status_code == 200, host_view.text
    public_only(host_view.json())
    assert host_view.json()['turn_states'][actor.id]['pending_attack_reaction']['pending_reaction_id'] == prompt['pending_reaction_id']
    done = await client.post(url + '/reaction', headers=host, json=absorb)
    assert done.status_code == 200, done.text
    final = done.json()
    public_only(final)
    capture(family, 'final-reaction', done)
    assert not final['pending_save'] and not final['pending_damage'] and not final['pending_defense']
    assert '伤害尚未结算' not in final.get('narration', '')
    await db_session.refresh(actor)
    await db_session.refresh(combat)
    assert actor.hp_current == 50 and actor.spell_slots == {'1st': 2, '3rd': 0}
    assert actor.class_resources['indomitable_remaining'] == 1
    assert combat.turn_states[actor.id]['reaction_used']
    if family == 'ordinary_move':
        assert not final['pending_movement']
        assert combat.entity_positions[hero.id] == {'x': 3, 'y': 1}
        assert combat.turn_states[hero.id]['movement_used'] == 2
    else:
        assert final['turn_start_hazard']['hp_after'] == 50
        assert final['turn_start_hazard']['rolled_damage'] == 20
    terminal = await state(db_session, actor, combat, session.id)
    for original in (saved_choice, absorb):
        replay = await client.post(url + '/reaction', headers=host, json=original)
        assert replay.status_code == 200, replay.text
        assert not replay.json()['pending_save'] and not replay.json()['pending_damage']
        assert not replay.json()['pending_defense']
        assert '伤害尚未结算' not in replay.json().get('narration', '')
        public_only(replay.json())
        assert (await client.post(url + '/reaction', headers=host, json=original)).json() == replay.json()
    replay_parent = await client.post(url + endpoint, headers=host, json=parent)
    assert replay_parent.status_code == 200, replay_parent.text
    public_only(replay_parent.json())
    capture(family, 'parent-replay', replay_parent)
    assert not replay_parent.json()['pending_save']
    if family == 'ordinary_move':
        assert not replay_parent.json()['pending_movement']
        assert replay_parent.json()['hazard_results'][0]['hp_after'] == 50
    else:
        assert not replay_parent.json()['pending_damage'] and not replay_parent.json()['pending_defense']
        assert replay_parent.json()['turn_start_hazard']['hp_after'] == 50
    assert await state(db_session, actor, combat, session.id) == terminal
    assert len(rolls) == 6 and not queues['d20'] and not queues['damage']
