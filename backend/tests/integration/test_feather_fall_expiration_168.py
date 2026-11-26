"""An authored saved fall resumes once after genuine Feather Fall expiry.

This verifies the author's explicit 2d6 consequence, not a newly calculated
general fall-damage rule for the remaining height.
"""
from copy import deepcopy
import json
import os
from pathlib import Path
from uuid import uuid4

import pytest
from sqlalchemy import delete

from models import CombatState
from services.feather_fall_motion_service import KEY
from services.gameplay_domain import read_gameplay_state, write_gameplay_state
from services.long_casting_clock_service import world_tick
from tests.integration.test_feather_fall_materials import falling  # noqa: F401
from tests.integration.test_feather_fall_group_166 import authored_group, public_only as prior_public_only, snapshot  # noqa: F401
from tests.integration.test_long_casting_player import start, view, body, post
from tests.integration.test_mending_executor import equip

pytestmark = pytest.mark.integration


def public_only(value):
    prior_public_only(value)
    if isinstance(value, dict):
        assert not {'_feather_fall_expiration', '_feather_fall_expirations'}.intersection(value), value
        for child in value.values():
            public_only(child)
    elif isinstance(value, list):
        for child in value:
            public_only(child)


def capture(name, value):
    directory = os.environ.get('C168_EVIDENCE_DIR')
    if directory:
        path = Path(directory)
        path.mkdir(parents=True, exist_ok=True)
        with (path / name).open('x', encoding='utf-8', newline='\n') as stream:
            json.dump(value, stream, ensure_ascii=False, indent=2)
            stream.write('\n')


async def test_real_minute_expiry_lands_and_applies_original_authored_fall_once(
        client, db_session, authored_group):
    session, caster, first, second, headers, url, action, queues, rolls, dm = authored_group
    # Eliminate only the unused smoke-seed combat container before gameplay.
    await db_session.execute(delete(CombatState).where(CombatState.session_id == session.id))
    equip(caster)
    caster.equipment = {**caster.equipment, 'gear': [*caster.equipment['gear'], 'Small Feather']}
    caster.known_spells = caster.prepared_spells = ['Feather Fall']
    first.concentration = second.concentration = None
    state = read_gameplay_state(session)
    for actor in (caster, first, second):
        state.world.physical_scene.positions[actor.id].z = 660.0
    write_gameplay_state(session, state)
    # An explicit authored consequence is saved by the actual action. The height
    # does not cause this test to manufacture or reroll a distance-based damage.
    authored = json.loads(dm.return_value['result'])
    trap = authored['state_delta']['trap_triggers'][0]['trap']
    trap['fall_distance_ft'] = 660
    trap['name'] = 'Authored fixed consequence after a long fall 168'
    assert trap['damage_dice'] == '2d6' and trap['landing_z_ft'] == 0
    dm.return_value = {**dm.return_value, 'result': json.dumps(authored)}
    await db_session.commit()

    triggered = await client.post('/game/action', headers=headers, json=action)
    assert triggered.status_code == 200, triggered.text
    prompt = triggered.json()['exploration_reaction_prompt']
    choice = {'prompt_id': prompt['id'], 'character_id': caster.id,
        'reaction_type': 'feather_fall', 'target_ids': [first.id, second.id]}
    paid = await client.post(url + '/exploration-reaction', headers=headers, json=choice)
    assert paid.status_code == 200, paid.text
    public_only(paid.json())
    capture('fall-action.json', triggered.json())
    capture('feather-fall-paid.json', paid.json())
    await db_session.refresh(session)
    await db_session.refresh(caster)
    assert caster.spell_slots == {'1st': 3, '2nd': 2}
    assert len(rolls) == 6 and not any(queues.values())
    original_rolls, slots = list(rolls), deepcopy(caster.spell_slots)
    cast_id, = session.game_state[KEY]['casts']
    saved_cast = deepcopy(session.game_state[KEY]['casts'][cast_id])
    original_targets = {row['target_id']: row for row in saved_cast['targets']}
    assert [original_targets[actor.id]['original_trap_resolution']['final_damage']
            for actor in (first, second)] == [6, 8]
    assert world_tick(session) == 0

    start_request, progress = await start(client, session, caster, headers)
    assert progress['credited_rounds'] == 1
    last_request = None
    for tick in range(1, 11):
        await db_session.refresh(session)
        await db_session.refresh(first)
        await db_session.refresh(second)
        assert world_tick(session) == tick
        if tick == 10:
            break
        positions = read_gameplay_state(session).world.physical_scene.positions
        assert first.hp_current == second.hp_current == 30
        assert positions[first.id].z == positions[second.id].z == 660 - 60 * tick
        current_cast = session.game_state[KEY]['casts'][cast_id]
        assert all(row['protected'] and not row['landed'] for row in current_cast['targets'])
        current = await view(client, session, caster, headers)
        last_request = body(caster, current, casting_id=progress['casting_id'])
        progress = await post(client, session, headers, 'continue', last_request)
    assert progress['phase'] == 'completed' and last_request is not None
    await db_session.refresh(caster)
    deadline_cast = session.game_state[KEY]['casts'][cast_id]
    positions = read_gameplay_state(session).world.physical_scene.positions
    capture('deadline-state.json', {'tick': world_tick(session), 'cast': deadline_cast,
        'hp': {first.id: first.hp_current, second.id: second.hp_current},
        'positions': {actor.id: positions[actor.id].model_dump() for actor in (first, second)},
        'slots': caster.spell_slots, 'dice': rolls})
    capture('last-mending-response.json', progress)
    assert (first.hp_current, second.hp_current) == (24, 22), (
        'Expired protection must resume the original authored consequences exactly once',
        {'hp': [first.hp_current, second.hp_current], 'tick': world_tick(session),
         'heights': [positions[first.id].z, positions[second.id].z],
         'statuses': [row['status'] for row in deadline_cast['targets']]})
    assert positions[first.id].z == positions[second.id].z == 0
    assert all(row['landed'] and not row['protected'] for row in deadline_cast['targets'])
    for key in ('cast_id', 'caster_id', 'fall_id', 'stamp'):
        assert deadline_cast[key] == saved_cast[key]
    for row in deadline_cast['targets']:
        original = original_targets[row['target_id']]
        for key in ('origin', 'landing_z_ft', 'cast_tick', 'deadline_tick', 'original_trap_resolution'):
            assert row[key] == original[key]
    assert caster.spell_slots == slots and rolls == original_rolls

    terminal = await snapshot(db_session, session, [caster, first, second])
    completed = await post(client, session, headers, 'continue', last_request)
    assert completed == progress
    original_start = await post(client, session, headers, 'start', start_request)
    assert original_start['phase'] == 'completed'
    old_choice = await client.post(url + '/exploration-reaction', headers=headers, json=choice)
    assert old_choice.status_code == 200 and old_choice.json() == paid.json(), old_choice.text
    for _ in range(2):
        old_action = await client.post('/game/action', headers=headers, json=action)
        assert old_action.status_code == 200, old_action.text
        public_only(old_action.json())
    refreshed = await client.get(url, headers=headers)
    assert refreshed.status_code == 200, refreshed.text
    public_only(refreshed.json())
    capture('final-session-get.json', refreshed.json())
    assert await snapshot(db_session, session, [caster, first, second]) == terminal
    assert world_tick(session) == 10 and rolls == original_rolls
    dm.assert_awaited_once()


async def test_actual_story_minute_expiry_concentration_choice_resumes_remaining_target_once(
        client, db_session, authored_group):
    from services.dnd_rules import calc_derived

    session, caster, first, second, headers, url, action, queues, rolls, dm = authored_group
    await db_session.execute(delete(CombatState).where(CombatState.session_id == session.id))
    state = read_gameplay_state(session)
    for actor in (caster, first, second):
        state.world.physical_scene.positions[actor.id].z = 660.0
    write_gameplay_state(session, state)
    authored = json.loads(dm.return_value['result'])
    authored['state_delta']['trap_triggers'][0]['trap']['fall_distance_ft'] = 660
    dm.return_value = {**dm.return_value, 'result': json.dumps(authored)}
    await db_session.commit()
    triggered = await client.post('/game/action', headers=headers, json=action)
    assert triggered.status_code == 200, triggered.text
    prompt = triggered.json()['exploration_reaction_prompt']
    choice = {'prompt_id': prompt['id'], 'character_id': caster.id,
        'reaction_type': 'feather_fall', 'target_ids': [first.id, second.id]}
    paid = await client.post(url + '/exploration-reaction', headers=headers, json=choice)
    assert paid.status_code == 200, paid.text
    await db_session.refresh(session)
    await db_session.refresh(caster)
    assert caster.spell_slots == {'1st': 1} and len(rolls) == 6
    saved_motion = deepcopy(session.game_state[KEY])
    original_rolls, slots = list(rolls), deepcopy(caster.spell_slots)

    # Trusted existing concentration/feature identity is fixture data. This test
    # does not claim to cast Bless, level a character, or restore a spent feature.
    first.char_class, first.subclass, first.level = 'Fighter', 'Eldritch Knight', 9
    first.ability_scores = {**first.ability_scores, 'con': 14}
    first.derived = calc_derived('Fighter', 9, first.ability_scores, 'Eldritch Knight')
    first.class_resources = {**first.class_resources, 'indomitable_remaining': 1}
    first.concentration, second.concentration = 'Bless', None
    queues[20].extend([1, 20])
    await db_session.commit()
    dm.return_value = {'success': True, 'result': json.dumps({
        'action_type': 'exploration', 'narrative': 'One minute passes at this same landing site.',
        'needs_check': {'required': False}, 'state_delta': {'time_cost_minutes': 1},
        'player_choices': [{'text': 'Inspect the landing', 'kind': 'explore'}]})}
    minute = {'session_id': session.id, 'character_id': first.id,
        'action_text': 'Let exactly one minute pass here.', 'idempotency_key': str(uuid4())}
    elapsed = await client.post('/game/action', headers=headers, json=minute)
    assert elapsed.status_code == 200, elapsed.text
    capture('con-minute-waiting.json', elapsed.json())
    con = elapsed.json().get('exploration_reaction_prompt')
    assert con and con['type'] == 'indomitable' and con['save_kind'] == 'concentration', elapsed.text
    assert con['reactor_character_id'] == first.id and con['damage_applied'] == 6
    assert con['save_result']['ability'] == 'con' and con['save_result']['dc'] == 10
    assert not con['save_result']['success']
    public_only(elapsed.json())
    await snapshot(db_session, session, [caster, first, second])
    assert world_tick(session) == 10 and first.hp_current == 24 and second.hp_current == 30
    assert first.class_resources['indomitable_remaining'] == 1 and caster.spell_slots == slots
    assert rolls == [*original_rolls, (20, 1)]
    positions = read_gameplay_state(session).world.physical_scene.positions
    assert positions[first.id].z == 0 and positions[second.id].z == 60
    public = await client.get(url, headers=headers)
    assert public.status_code == 200, public.text
    public_only(public.json())
    assert public.json()['game_state']['pending_exploration_reaction']['id'] == con['id']
    before_choice = await snapshot(db_session, session, [caster, first, second])
    waiting_replay = await client.post('/game/action', headers=headers, json=minute)
    assert waiting_replay.status_code == 200 and waiting_replay.json() == elapsed.json(), waiting_replay.text
    assert await snapshot(db_session, session, [caster, first, second]) == before_choice

    reroll = {'prompt_id': con['id'], 'character_id': first.id, 'reaction_type': 'indomitable'}
    finished = await client.post(url + '/exploration-reaction', headers=headers, json=reroll)
    assert finished.status_code == 200, finished.text
    assert not finished.json().get('exploration_reaction_prompt'), finished.text
    public_only(finished.json())
    capture('con-finished.json', finished.json())
    await snapshot(db_session, session, [caster, first, second])
    assert first.hp_current == 24 and second.hp_current == 22 and first.concentration == 'Bless'
    assert first.class_resources['indomitable_remaining'] == 0 and caster.spell_slots == slots
    assert world_tick(session) == 10 and rolls == [*original_rolls, (20, 1), (20, 20)]
    assert not any(queues.values())
    positions = read_gameplay_state(session).world.physical_scene.positions
    assert positions[first.id].z == positions[second.id].z == 0
    cast_id, = saved_motion['casts']
    original_targets = {row['target_id']: row for row in saved_motion['casts'][cast_id]['targets']}
    for row in session.game_state[KEY]['casts'][cast_id]['targets']:
        assert row['original_trap_resolution'] == original_targets[row['target_id']]['original_trap_resolution']
        assert row['landed'] and not row['protected']
    terminal = await snapshot(db_session, session, [caster, first, second])
    for path, request in (('/game/action', minute), (url + '/exploration-reaction', reroll),
                          (url + '/exploration-reaction', choice), ('/game/action', action)):
        original = await client.post(path, headers=headers, json=request)
        replay = await client.post(path, headers=headers, json=request)
        assert original.status_code == replay.status_code == 200, (original.text, replay.text)
        assert original.json() == replay.json()
        assert not replay.json().get('exploration_reaction_prompt'), replay.text
        public_only(replay.json())
    assert await snapshot(db_session, session, [caster, first, second]) == terminal
    assert dm.await_count == 2 and rolls == [*original_rolls, (20, 1), (20, 20)]
