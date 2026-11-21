"""Independent Blight HTTP contracts; trusted fixtures, real spell machinery."""
from copy import deepcopy
import os
from pathlib import Path
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest

from services.dnd_rules import calc_derived
from services.combat_death_save_service import turn_token
from services.spell_service import SPELL_REGISTRY
from tests.integration.test_authoritative_combat_spells import spell_battle  # noqa: F401
from tests.integration.test_spell_hit_shield import shield_battle  # noqa: F401
from tests.integration.test_burning_hands_147_acceptance import (
    burning_battle, dice_spy, enemy, refresh,  # noqa: F401
)

pytestmark = pytest.mark.integration
NAME = next(key for key, row in SPELL_REGISTRY.items() if row.get('name_en') == 'Blight')
PRIVATE = {'single_cast_snapshot', 'single_spell_policy', 'single_attack',
    'blight_plan', 'blight_spell_policy', 'blight_cast_snapshot', 'blight_target_facts',
    'blight_plant_snapshot', 'snapshot_fingerprint',
    'ai_spell_continuation', 'pending_ready_spell_hit', '_object_bindings', 'object_combat',
    '_plant_bindings', '_plant_visibility', 'plant', 'con_save_bonus', 'necrotic_response'}


def assert_public(value):
    if isinstance(value, dict):
        assert not (PRIVATE & value.keys()), PRIVATE & value.keys()
        assert not (isinstance(value.get('continuation'), dict)
            and value['continuation'].get('kind') == 'spell_save')
        for child in value.values():
            assert_public(child)
    elif isinstance(value, list):
        for child in value:
            assert_public(child)


def capture_public_response(name, response):
    """Optional immutable original HTTP bytes for independent UI render review."""
    directory = os.environ.get('C151_PUBLIC_ARTIFACT_DIR')
    if directory:
        root = Path(directory)
        root.mkdir(parents=True, exist_ok=True)
        with (root/(name+'.json')).open('xb') as stream:
            stream.write(response.content)


def state_differences(before, after, path=''):
    if isinstance(before, dict) and isinstance(after, dict):
        return [item for key in before.keys() | after.keys() for item in state_differences(
            before.get(key, '<missing>'), after.get(key, '<missing>'), path+'/'+str(key))]
    if isinstance(before, (list, tuple)) and isinstance(after, (list, tuple)) and len(before) == len(after):
        return [item for index, (left, right) in enumerate(zip(before, after))
            for item in state_differences(left, right, path+'/'+str(index))]
    return [] if before == after else [(path, repr(before)[:180], repr(after)[:180])]


@pytest.fixture
async def blight_battle(db_session, burning_battle):
    session, caster, combat, headers, body, ward = burning_battle
    caster.level = 9
    caster.derived = {**calc_derived('Wizard', 9, caster.ability_scores),
        'hp_max': 100, 'speed': 30}
    caster.known_spells = caster.prepared_spells = [NAME]
    caster.spell_slots = {'4th': 2, '5th': 1}
    caster.equipment = {}
    session.game_state = {**session.game_state, 'enemies': [
        enemy('target', type='humanoid'), enemy('keepalive', type='humanoid')]}
    combat.turn_order = [
        {'character_id': caster.id, 'initiative': 20, 'is_enemy': False},
        {'character_id': ward.id, 'initiative': 19, 'is_enemy': False},
        {'character_id': 'target', 'initiative': 10, 'is_enemy': True},
        {'character_id': 'keepalive', 'initiative': 9, 'is_enemy': True}]
    combat.entity_positions = {caster.id: {'x': 3, 'y': 5}, ward.id: {'x': 3, 'y': 8},
        'target': {'x': 8, 'y': 5}, 'keepalive': {'x': 14, 'y': 8}}
    body.pop('aoe_center', None)
    body.pop('area_include_origin', None)
    body.update(spell_name=NAME, spell_level=4, target_ids=['target'])
    await db_session.commit()
    return session, caster, combat, headers, body, ward


async def cast_entry(client, session, headers, body, route):
    base = f'/game/combat/{session.id}'
    first = await client.post(base+'/'+route, headers=headers, json=body)
    assert first.status_code == 200, first.text
    assert_public(first.json())
    if route == 'spell-roll':
        route = 'spell-confirm'
        body = {'pending_spell_id': first.json()['pending_spell_id']}
        first = await client.post(base+'/'+route, headers=headers, json=body)
        assert first.status_code == 200, first.text
    return first, base+'/'+route, body


async def verify_receipt(client, db, session, caster, combat, headers,
        response, route, command, rolls):
    assert_public(response.json())
    await refresh(db, session, caster, combat)
    frozen = deepcopy((session.game_state, session.combat_revision, combat.turn_states,
        caster.hp_current, caster.spell_slots, caster.class_resources))
    count = rolls.call_count
    replay = await client.post(route, headers=headers, json=command)
    assert replay.status_code == 200 and replay.json() == response.json(), replay.text
    for path in (f'/game/combat/{session.id}', f'/game/sessions/{session.id}'):
        current = await client.get(path, headers=headers)
        assert current.status_code == 200, current.text
        assert_public(current.json())
    await refresh(db, session, caster, combat)
    after = (session.game_state, session.combat_revision, combat.turn_states,
        caster.hp_current, caster.spell_slots, caster.class_resources)
    assert frozen == after, state_differences(frozen, after)
    assert rolls.call_count == count
    return current


@pytest.mark.parametrize('level,route,damage,count', [
    (4, 'spell', 12, 8), (5, 'spell-roll', 13, 9)])
async def test_ordinary_success_halves_original_necrotic_upcast_and_replays(
        client, db_session, blight_battle, combat_server_dice, monkeypatch,
        level, route, damage, count):
    session, caster, combat, headers, body, _ = blight_battle
    body['spell_level'] = level
    combat_server_dice(d20=[20], damage=[3])
    rolls = dice_spy(monkeypatch)
    first, replay_url, command = await cast_entry(client, session, headers, body, route)
    assert first.json()['damage'] == damage, first.text
    await refresh(db_session, session, caster, combat)
    assert session.game_state['enemies'][0]['hp_current'] == 100-damage
    assert caster.spell_slots == ({'4th': 1, '5th': 1} if level == 4 else {'4th': 2, '5th': 0})
    assert combat.turn_states[caster.id]['action_used']
    calls = [call.args for call in rolls.call_args_list]
    assert calls.count((1, 20)) == 1 and calls.count((1, 8)) == count
    await verify_receipt(client, db_session, session, caster, combat, headers,
        first, replay_url, command, rolls)


@pytest.mark.parametrize('level,saves,damage', [(4, [20, 1], 64), (5, [20, 20], 36)])
async def test_plant_creature_has_disadvantage_and_fixed_maximum_not_auto_failure(
        client, db_session, blight_battle, combat_server_dice, monkeypatch,
        level, saves, damage):
    session, caster, combat, headers, body, _ = blight_battle
    actors = deepcopy(session.game_state['enemies'])
    actors[0]['type'] = 'plant'
    # Name is intentionally uninformative; actual type controls the rule.
    actors[0]['name'] = 'C151 target'
    session.game_state = {**session.game_state, 'enemies': actors}
    body['spell_level'] = level
    await db_session.commit()
    combat_server_dice(d20=saves, damage=[1])
    rolls = dice_spy(monkeypatch)
    first, route, command = await cast_entry(client, session, headers, body, 'spell')
    assert first.json()['damage'] == damage, first.text
    await refresh(db_session, session, caster, combat)
    assert actors[0]['hp_current'] == 100  # original fixture remains a snapshot
    assert session.game_state['enemies'][0]['hp_current'] == 100-damage
    calls = [call.args for call in rolls.call_args_list]
    assert calls == [(1, 20), (1, 20)]  # Max damage is fixed, not fabricated die rolls.
    assert caster.spell_slots == ({'4th': 1, '5th': 1} if level == 4 else {'4th': 2, '5th': 0})
    await verify_receipt(client, db_session, session, caster, combat, headers,
        first, route, command, rolls)


@pytest.mark.parametrize('kind', ['undead', 'construct'])
async def test_undead_construct_cast_is_paid_but_has_no_save_or_damage_roll(
        client, db_session, blight_battle, combat_server_dice, monkeypatch, kind):
    session, caster, combat, headers, body, _ = blight_battle
    actors = deepcopy(session.game_state['enemies'])
    actors[0].update(type=kind, concentration='Bless')
    session.game_state = {**session.game_state, 'enemies': actors}
    await db_session.commit()
    combat_server_dice(d20=[1], damage=[8])
    rolls = dice_spy(monkeypatch)
    first, route, command = await cast_entry(client, session, headers, body, 'spell')
    assert first.json()['damage'] == 0, first.text
    assert not first.json().get('pending_save') and not first.json().get('pending_defense')
    await refresh(db_session, session, caster, combat)
    assert session.game_state['enemies'][0]['hp_current'] == 100
    assert session.game_state['enemies'][0]['concentration'] == 'Bless'
    assert caster.spell_slots == {'4th': 1, '5th': 1}
    assert combat.turn_states[caster.id]['action_used']
    assert rolls.call_count == 0
    await verify_receipt(client, db_session, session, caster, combat, headers,
        first, route, command, rolls)


@pytest.mark.parametrize('problem,route', [('invisible', 'spell'), ('too_far', 'spell-roll')])
async def test_unseen_or_over_thirty_feet_refuses_before_cost(
        client, db_session, blight_battle, monkeypatch, problem, route):
    session, caster, combat, headers, body, _ = blight_battle
    if problem == 'invisible':
        actors = deepcopy(session.game_state['enemies'])
        actors[0]['conditions'] = ['invisible']
        actors[0]['condition_durations'] = {'invisible': 10}
        session.game_state = {**session.game_state, 'enemies': actors}
    else:
        combat.entity_positions = {**combat.entity_positions, 'target': {'x': 10, 'y': 5}}
    await db_session.commit()
    rolls = dice_spy(monkeypatch)
    response = await client.post(f'/game/combat/{session.id}/'+route, headers=headers, json=body)
    assert response.status_code == 400, response.text
    await refresh(db_session, session, caster, combat)
    assert caster.spell_slots == {'4th': 2, '5th': 1}
    assert session.game_state['enemies'][0]['hp_current'] == 100
    state = combat.turn_states.get(caster.id, {})
    assert not state.get('action_used') and not state.get('pending_spell')
    assert rolls.call_count == 0


async def test_legacy_paid_save_keeps_original_dc_and_does_not_gain_new_plant_rule(
        client, db_session, blight_battle, combat_server_dice, monkeypatch):
    session, caster, combat, headers, body, ward = blight_battle
    ward.char_class, ward.subclass, ward.level = 'Fighter', None, 13
    ward.derived = {**calc_derived('Fighter', 13, ward.ability_scores), 'hp_max': 100}
    ward.proficient_saves = ['str', 'con']
    ward.class_resources = {'indomitable_remaining': 2}
    body['target_ids'] = [ward.id]
    await db_session.commit()
    combat_server_dice(d20=[1], damage=[3])
    rolls = dice_spy(monkeypatch)
    url = f'/game/combat/{session.id}'
    prepared = await client.post(url+'/spell-roll', headers=headers, json=body)
    assert prepared.status_code == 200, prepared.text
    waiting = await client.post(url+'/spell-confirm', headers=headers,
        json={'pending_spell_id': prepared.json()['pending_spell_id']})
    assert waiting.status_code == 200 and waiting.json().get('pending_save'), waiting.text
    await refresh(db_session, caster, combat)
    states = deepcopy(combat.turn_states)
    pending = states[caster.id]['pending_spell']
    # Trusted old-format record, not a public client downgrade operation.
    for key in ('blight_spell_policy', 'blight_cast_snapshot', 'blight_target_facts',
            'blight_plant_snapshot', 'single_attack', 'single_cast_state', 'single_damage'):
        pending.pop(key, None)
    assert pending['slot_already_consumed']
    assert pending['save_resolution']['phase']['signature']['save_dc'] == 16
    combat.turn_states = states
    caster.derived = {**caster.derived, 'spell_save_dc': 99}
    ward.race = 'Plant'
    await db_session.commit()
    public = await client.get(url, headers=headers)
    assert public.status_code == 200, public.text
    assert_public(public.json())
    prompt = public.json()['turn_states'][ward.id]['pending_indomitable']
    command = {'character_id': ward.id, 'combat_id': combat.id, 'reaction_type': 'decline',
        'pending_reaction_id': prompt['pending_reaction_id']}
    final = await client.post(url+'/reaction', headers=headers, json=command)
    assert final.status_code == 200 and not final.json().get('pending_save'), final.text
    assert final.json()['reaction_effect']['save']['dc'] == 16
    await refresh(db_session, caster, ward, combat)
    assert ward.hp_current == 76 and ward.class_resources['indomitable_remaining'] == 2
    assert caster.spell_slots == {'4th': 1, '5th': 1}
    calls = [call.args for call in rolls.call_args_list]
    assert calls.count((1, 20)) == 1 and calls.count((1, 8)) == 8
    await verify_receipt(client, db_session, session, caster, combat, headers,
        final, url+'/reaction', command, rolls)


async def test_ai_saved_plant_choice_uses_current_driver_and_original_facts(
        client, db_session, blight_battle, combat_server_dice, monkeypatch):
    from api.auth import create_token
    from models import SessionMember, User
    from services import ai_combat_agent
    from services.character_control_service import set_character_control

    session, hero, combat, headers, _, ward = blight_battle
    guest = User(id=str(uuid4()), username='c151-driver-'+uuid4().hex, password_hash='unused')
    db_session.add(guest)
    await db_session.flush()
    guest_headers = {'Authorization': f'Bearer {create_token(guest.id, guest.username)}'}
    session.is_multiplayer, session.host_user_id = True, hero.user_id
    ward.user_id, ward.race = guest.id, 'Plant'
    ward.char_class, ward.subclass, ward.level = 'Fighter', None, 13
    ward.derived = {**calc_derived('Fighter', 13, ward.ability_scores), 'hp_max': 100}
    ward.proficient_saves = ['str', 'con']
    ward.class_resources = {'indomitable_remaining': 2}
    set_character_control(session, ward, user_id=guest.id)
    db_session.add_all([
        SessionMember(session_id=session.id, user_id=hero.user_id, character_id=hero.id, role='host'),
        SessionMember(session_id=session.id, user_id=guest.id, character_id=ward.id, role='player')])
    actor = enemy('target', type='humanoid', level=9, known_spells=[NAME],
        spell_slots={'4th': 2}, equipment={},
        derived={'hp_max': 100, 'ac': 10, 'spell_save_dc': 16})
    session.game_state = {**session.game_state, 'enemies': [actor, enemy('keepalive')]}
    combat.turn_order = [
        {'character_id': 'target', 'initiative': 20, 'is_enemy': True},
        {'character_id': hero.id, 'initiative': 15, 'is_enemy': False},
        {'character_id': ward.id, 'initiative': 10, 'is_enemy': False},
        {'character_id': 'keepalive', 'initiative': 5, 'is_enemy': True}]
    combat.entity_positions = {'target': {'x': 6, 'y': 5}, hero.id: {'x': 2, 'y': 3},
        ward.id: {'x': 4, 'y': 5}, 'keepalive': {'x': 14, 'y': 8}}
    await db_session.commit()
    # The real room/session reader establishes the multiplayer party groups.
    # Initialize that fixture before asserting later paid-command GET stability.
    room = await client.get(f'/game/sessions/{session.id}', headers=headers)
    assert room.status_code == 200, room.text
    await refresh(db_session, session)
    decision = AsyncMock(return_value={'action_type': 'spell', 'action_name': NAME,
        'target_id': ward.id, 'spell_level': 4, '_planned': True})
    monkeypatch.setattr(ai_combat_agent, 'get_ai_decision', decision)
    monkeypatch.setattr(ai_combat_agent, 'calc_difficulty', lambda _: 'normal')
    combat_server_dice(d20=[20, 1], damage=[1])
    rolls = dice_spy(monkeypatch)
    url = f'/game/combat/{session.id}'
    command = {'expected_turn_token': turn_token(combat), 'request_id': str(uuid4())}
    waiting = await client.post(url+'/ai-turn', headers=headers, json=command)
    assert waiting.status_code == 200 and waiting.json().get('pending_save'), waiting.text
    assert_public(waiting.json())
    await refresh(db_session, session, ward, combat)
    assert ward.hp_current == 100 and combat.current_turn_index == 0
    assert session.game_state['enemies'][0]['spell_slots'] == {'4th': 1}
    transferred = await client.post(f'/game/rooms/{session.id}/transfer', headers=headers,
        json={'new_host_user_id': guest.id})
    assert transferred.status_code == 200, transferred.text
    assert (await client.post(url+'/ai-turn', headers=headers, json=command)).status_code == 403
    assert (await client.post(url+'/ai-turn', headers=guest_headers, json=command)).status_code == 409
    # Paid target/caster facts survive trusted changes during a real human choice.
    await refresh(db_session, session, ward)
    actors = deepcopy(session.game_state['enemies'])
    actors[0]['derived']['spell_save_dc'] = 99
    actors[0]['known_spells'] = []
    session.game_state = {**session.game_state, 'enemies': actors}
    ward.race = 'Human'
    await db_session.commit()
    public = await client.get(url, headers=guest_headers)
    assert public.status_code == 200, public.text
    assert_public(public.json())
    prompt = public.json()['turn_states'][ward.id]['pending_indomitable']
    answer = {'character_id': ward.id, 'combat_id': combat.id, 'reaction_type': 'decline',
        'pending_reaction_id': prompt['pending_reaction_id']}
    assert (await client.post(url+'/reaction', headers=headers, json=answer)).status_code == 403
    final = await client.post(url+'/reaction', headers=guest_headers, json=answer)
    assert final.status_code == 200 and not final.json().get('pending_save'), final.text
    assert final.json()['reaction_effect']['save']['dc'] == 16
    await refresh(db_session, session, hero, ward, combat)
    assert ward.hp_current == 36 and hero.hp_current == 100
    assert ward.class_resources['indomitable_remaining'] == 2
    assert session.game_state['enemies'][0]['spell_slots'] == {'4th': 1}
    assert combat.current_turn_index == 1
    assert all(not row.get('ai_spell_continuation') and not row.get('pending_indomitable')
        for row in combat.turn_states.values())
    assert [call.args for call in rolls.call_args_list] == [(1, 20), (1, 20)]
    assert decision.await_count == 1
    await verify_receipt(client, db_session, session, hero, combat, guest_headers,
        final, url+'/reaction', answer, rolls)


async def test_player_ready_paid_cast_snapshot_survives_live_changes_and_replays(
        client, db_session, blight_battle, combat_turn_intent, combat_server_dice, monkeypatch):
    from services.spell_service import spell_service

    session, caster, combat, headers, _, mover = blight_battle
    mover.race = 'Plant'
    await db_session.commit()
    combat_server_dice(d20=[20, 1], damage=[1])
    rolls = dice_spy(monkeypatch)
    url = f'/game/combat/{session.id}'
    declaration = {'entity_id': caster.id, 'combat_id': combat.id,
        'action_type': 'spell', 'target_id': mover.id, 'trigger': 'target_moves',
        'trigger_match': 'any_movement', 'spell_name': NAME, 'spell_level': 4,
        'expected_turn_token': turn_token(combat), 'request_id': str(uuid4())}
    declared = await client.post(url+'/ready-action', headers=headers, json=declaration)
    assert declared.status_code == 200, declared.text
    assert_public(declared.json())
    await refresh(db_session, caster, combat)
    assert caster.spell_slots == {'4th': 1, '5th': 1}
    held = combat.turn_states[caster.id]['ready_action']
    assert held['blight_spell_policy'] == 1 and held['blight_cast_snapshot']['spell_level'] == 4
    assert 'blight_target_facts' not in held
    caster.derived = {**caster.derived, 'spell_save_dc': 99}
    caster.known_spells = caster.prepared_spells = []
    await db_session.commit()
    original_get = spell_service.get

    def changed_catalog(name):
        spell = original_get(name)
        return {**spell, 'damage_dice': '99d8', 'damage_type': 'cold', 'save': 'dex'} \
            if spell and spell.get('name_en') == 'Blight' else spell

    monkeypatch.setattr(spell_service, 'get', changed_catalog)
    ended = await client.post(url+'/end-turn', headers=headers,
        json=await combat_turn_intent(session.id))
    assert ended.status_code == 200, ended.text
    movement = {'entity_id': mover.id, 'to_x': 4, 'to_y': 8,
        **await combat_turn_intent(session.id)}
    waiting = await client.post(url+'/move', headers=headers, json=movement)
    assert waiting.status_code == 200 and waiting.json().get('pending_movement'), waiting.text
    public = await client.get(url, headers=headers)
    assert public.status_code == 200, public.text
    assert_public(public.json())
    prompt = public.json()['turn_states'][caster.id]['pending_ready_trigger']
    answer = {'character_id': caster.id, 'combat_id': combat.id, 'reaction_type': 'ready_spell',
        'target_id': mover.id, 'pending_reaction_id': prompt['pending_reaction_id']}
    released = await client.post(url+'/reaction', headers=headers, json=answer)
    assert released.status_code == 200 and not released.json().get('pending_movement'), released.text
    parent = await client.post(url+'/move', headers=headers, json=movement)
    assert parent.status_code == 200 and not parent.json().get('pending_movement'), parent.text
    outcome, = parent.json()['ready_action_results']
    assert outcome['damage'] == 64
    await refresh(db_session, session, caster, mover, combat)
    assert mover.hp_current == 36 and caster.hp_current == 100
    assert combat.entity_positions[mover.id] == {'x': 4, 'y': 8}
    assert caster.spell_slots == {'4th': 1, '5th': 1} and caster.concentration is None
    assert combat.turn_states[caster.id]['reaction_used']
    assert not combat.turn_states[caster.id].get('ready_action')
    assert [call.args for call in rolls.call_args_list] == [(1, 20), (1, 20)]
    await verify_receipt(client, db_session, session, caster, combat, headers,
        released, url+'/reaction', answer, rolls)
    replay_move = await client.post(url+'/move', headers=headers, json=movement)
    assert replay_move.status_code == 200 and replay_move.json() == parent.json()
    assert_public(parent.json())


async def test_enemy_existing_paid_ready_unaffected_target_finishes_original_move(
        client, db_session, blight_battle, combat_turn_intent, monkeypatch):
    from services.combat_blight_service import capture_blight_cast
    from services.combat_ready_action_service import build_ready_spell_payload
    from services.combat_ready_spell_concentration_service import build_ready_spell_concentration_name
    from services.spell_service import spell_service

    session, hero, combat, headers, _, mover = blight_battle
    mover.race = 'Undead'
    original_derived = {'hp_max': 100, 'ac': 10, 'spell_save_dc': 16}
    actor = enemy('target', type='humanoid', level=9, known_spells=[NAME],
        spell_slots={'4th': 1}, derived=original_derived,
        concentration=build_ready_spell_concentration_name(NAME))
    # Already-paid enemy declaration is a trusted fixture, not autonomous AI UX.
    held = build_ready_spell_payload(actor_id='target', actor_name=actor['name'],
        target_id=mover.id, target_name=mover.name, spell_name=NAME, spell_level=4,
        trigger_match='any_movement', slot_already_consumed=True, slot_key='4th', slots_remaining=1)
    held.update(blight_spell_policy=1,
        blight_cast_snapshot=capture_blight_cast(actor, spell_service.get(NAME), 4, original_derived))
    actor['derived'] = {**original_derived, 'spell_save_dc': 99}
    actor['known_spells'] = []
    session.game_state = {**session.game_state, 'enemies': [actor, enemy('keepalive')]}
    combat.current_turn_index = 1
    combat.turn_states = {'target': {'action_used': True, 'ready_action': held}}
    await db_session.commit()
    rolls = dice_spy(monkeypatch)
    url = f'/game/combat/{session.id}'
    movement = {'entity_id': mover.id, 'to_x': 4, 'to_y': 8,
        **await combat_turn_intent(session.id)}
    released = await client.post(url+'/move', headers=headers, json=movement)
    assert released.status_code == 200 and not released.json().get('pending_movement'), released.text
    outcome, = released.json()['ready_action_results']
    assert outcome['damage'] == 0 and outcome['spell_name'] == NAME
    await refresh(db_session, session, hero, mover, combat)
    assert hero.hp_current == mover.hp_current == 100
    assert combat.entity_positions[mover.id] == {'x': 4, 'y': 8}
    assert session.game_state['enemies'][0]['spell_slots'] == {'4th': 1}
    assert session.game_state['enemies'][0]['concentration'] is None
    assert combat.turn_states['target']['reaction_used']
    assert not combat.turn_states['target'].get('ready_action')
    assert not combat.turn_states[mover.id].get('pending_movement')
    assert rolls.call_count == 0
    await verify_receipt(client, db_session, session, hero, combat, headers,
        released, url+'/move', movement, rolls)


async def bind_garden(db, session, combat):
    """Trusted author fixture; bindings use the real author schema and installer."""
    from types import SimpleNamespace
    from schemas.authored_module import AuthoredContent
    from services.combat_blight_plant_service import bind_authored_combat_plants
    from services.world_state_service import initialize_module_world
    from tests.unit.test_firebolt_object import content

    raw = content()
    raw['gameplay_world']['entities'].pop('crate')
    raw['scenes'][0]['combat_start']['objects'] = {
        'c151-magic-plant': {'x': 6, 'y': 5},
        'c151-shrub': {'x': 7, 'y': 6},
        'c151-unclassified': {'x': 5, 'y': 5}}
    profiles = {
        'c151-magic-plant': ('C151 Enchanted Orchid', {'magical': True,
            'con_save_bonus': 0, 'necrotic_response': 'resistant', 'hp_current': 100, 'hp_max': 100}),
        'c151-shrub': ('C151 Living Shrub', {'magical': False}),
        'c151-unclassified': ('C151 Unclassified Living Fern', {'magical': None})}
    for identity, (name, profile) in profiles.items():
        raw['gameplay_world']['entities'][identity] = {'id': identity, 'kind': 'object',
            'name': name, 'location_id': 'room', 'visibility': {'scope': 'party'}, 'plant': profile}
    AuthoredContent.model_validate(raw, strict=True)
    session.game_state = {**session.game_state, 'location_graph': {'current_location_id': 'room'}}
    initialize_module_world(session, raw, authored_physical=True)
    module = SimpleNamespace(file_type='json', parsed_content={**raw,
        'authored_schema_version': 1, 'ruleset_id': 'dnd5e-2014'})
    assert bind_authored_combat_plants(session, combat, module, authored_positions=True)
    await db.commit()


async def test_magical_plant_original_con_half_maximum_then_resistance_and_replay(
        client, db_session, blight_battle, combat_server_dice, monkeypatch):
    from services.gameplay_domain import read_gameplay_state

    session, caster, combat, headers, body, _ = blight_battle
    await bind_garden(db_session, session, combat)
    url = f'/game/combat/{session.id}'
    before = await client.get(url, headers=headers)
    assert before.status_code == 200, before.text
    assert_public(before.json())
    plants = {row['id']: row for row in before.json()['plants']}
    assert plants['c151-magic-plant']['name'] == 'C151 Enchanted Orchid'
    assert plants['c151-unclassified']['name'] == 'C151 Unclassified Living Fern'
    combat_server_dice(d20=[20, 20], damage=[1])
    rolls = dice_spy(monkeypatch)
    rejected = await client.post(url+'/spell-roll', headers=headers, json={**body,
        'target_ids': ['c151-unclassified'], 'request_id': str(uuid4())})
    assert rejected.status_code == 400 and '魔法' in rejected.text, rejected.text
    await refresh(db_session, caster, combat)
    assert caster.spell_slots == {'4th': 2, '5th': 1} and rolls.call_count == 0
    assert not combat.turn_states.get(caster.id, {}).get('action_used')
    body['target_ids'] = ['c151-magic-plant']
    prepared = await client.post(url+'/spell-roll', headers=headers, json=body)
    assert prepared.status_code == 200, prepared.text
    assert_public(prepared.json())
    caster.derived = {**caster.derived, 'spell_save_dc': 99}
    await db_session.commit()
    command = {'pending_spell_id': prepared.json()['pending_spell_id']}
    final = await client.post(url+'/spell-confirm', headers=headers, json=command)
    assert final.status_code == 200, final.text
    assert final.json()['damage'] == 16
    state = final.json()['target_state']
    assert state['id'] == 'c151-magic-plant' and state['target_kind'] == 'plant'
    assert state['hp_current'] == 84 and state['damage_type'] == 'necrotic'
    assert state['save']['dc'] == 16 and state['save']['ability'] == 'con'
    assert state['save']['disadvantage'] and state['save']['success']
    assert len(final.json()['dice_detail']['object_results']) == 1
    await refresh(db_session, session, caster, combat)
    entity = read_gameplay_state(session).world.entities['c151-magic-plant']
    assert entity.object_combat is None and entity.plant.hp_current == 84
    assert len(entity.plant.applications) == 1
    assert caster.spell_slots == {'4th': 1, '5th': 1}
    assert [call.args for call in rolls.call_args_list] == [(1, 20), (1, 20)]
    session_get = await verify_receipt(client, db_session, session, caster, combat, headers,
        final, url+'/spell-confirm', command, rolls)
    capture_public_response('magical-plant-response', final)
    capture_public_response('magical-plant-session-get', session_get)


async def test_player_ready_nonmagical_plant_withers_without_harming_move_trigger(
        client, db_session, blight_battle, combat_turn_intent, monkeypatch):
    from services.gameplay_domain import read_gameplay_state

    session, caster, combat, headers, _, mover = blight_battle
    await bind_garden(db_session, session, combat)
    rolls = dice_spy(monkeypatch)
    url = f'/game/combat/{session.id}'
    declaration = {'entity_id': caster.id, 'combat_id': combat.id,
        'action_type': 'spell', 'target_id': mover.id, 'trigger': 'target_moves',
        'trigger_match': 'any_movement', 'spell_name': NAME, 'spell_level': 4,
        'spell_target_id': 'c151-shrub', 'expected_turn_token': turn_token(combat),
        'request_id': str(uuid4())}
    declared = await client.post(url+'/ready-action', headers=headers, json=declaration)
    assert declared.status_code == 200, declared.text
    assert_public(declared.json())
    await refresh(db_session, caster, combat)
    assert caster.spell_slots == {'4th': 1, '5th': 1}
    assert combat.turn_states[caster.id]['ready_action']['spell_target_id'] == 'c151-shrub'
    ended = await client.post(url+'/end-turn', headers=headers,
        json=await combat_turn_intent(session.id))
    assert ended.status_code == 200, ended.text
    movement = {'entity_id': mover.id, 'to_x': 4, 'to_y': 8,
        **await combat_turn_intent(session.id)}
    waiting = await client.post(url+'/move', headers=headers, json=movement)
    assert waiting.status_code == 200 and waiting.json().get('pending_movement'), waiting.text
    public = await client.get(url, headers=headers)
    assert public.status_code == 200, public.text
    assert_public(public.json())
    prompt = public.json()['turn_states'][caster.id]['pending_ready_trigger']
    answer = {'character_id': caster.id, 'combat_id': combat.id, 'reaction_type': 'ready_spell',
        'target_id': mover.id, 'pending_reaction_id': prompt['pending_reaction_id']}
    released = await client.post(url+'/reaction', headers=headers, json=answer)
    assert released.status_code == 200 and not released.json().get('pending_movement'), released.text
    parent = await client.post(url+'/move', headers=headers, json=movement)
    assert parent.status_code == 200 and not parent.json().get('pending_movement'), parent.text
    outcome, = parent.json()['ready_action_results']
    result, = outcome['dice_detail']['object_results']
    assert result['id'] == 'c151-shrub' and result['name'] == 'C151 Living Shrub'
    assert result['effect'] == 'wither' and result['withered'] is True
    assert not {'damage', 'save', 'hp_current', 'attack_roll'} & result.keys()
    assert_public(parent.json())
    await refresh(db_session, session, caster, mover, combat)
    shrub = read_gameplay_state(session).world.entities['c151-shrub']
    assert shrub.plant.withered and shrub.plant.hp_current is None
    assert shrub.object_combat is None and len(shrub.plant.applications) == 1
    assert caster.hp_current == mover.hp_current == 100
    assert combat.entity_positions[mover.id] == {'x': 4, 'y': 8}
    assert caster.spell_slots == {'4th': 1, '5th': 1} and caster.concentration is None
    assert combat.turn_states[caster.id]['reaction_used']
    assert not combat.turn_states[caster.id].get('ready_action')
    assert rolls.call_count == 0
    session_get = await verify_receipt(client, db_session, session, caster, combat, headers,
        released, url+'/reaction', answer, rolls)
    replay = await client.post(url+'/move', headers=headers, json=movement)
    assert replay.status_code == 200 and replay.json() == parent.json()
    capture_public_response('ready-wither-reaction-response', released)
    capture_public_response('ready-wither-move-response', parent)
    capture_public_response('ready-wither-session-get', session_get)


async def test_magical_plant_failed_final_commit_rolls_back_slot_hp_ledger_and_receipt(
        client, db_session, blight_battle, combat_server_dice, monkeypatch):
    from sqlalchemy import select
    from sqlalchemy.ext.asyncio import AsyncSession
    from models import Character, CombatState, GameLog, Session
    from services.gameplay_domain import read_gameplay_state

    session, caster, combat, headers, body, _ = blight_battle
    await bind_garden(db_session, session, combat)
    plant_id = 'c151-magic-plant'
    body['target_ids'] = [plant_id]
    url = f'/game/combat/{session.id}'
    combat_server_dice(d20=[20, 20], damage=[1])
    rolls = dice_spy(monkeypatch)
    prepared = await client.post(url+'/spell-roll', headers=headers, json=body)
    assert prepared.status_code == 200, prepared.text
    assert_public(prepared.json())
    pending_id = prepared.json()['pending_spell_id']
    command = {'pending_spell_id': pending_id}
    receipt_key = 'spell-confirm:'+pending_id

    async def durable_rows():
        result = {}
        for model in (Session, Character, CombatState, GameLog):
            table = model.__table__
            condition = table.c.id == session.id if model is Session else table.c.session_id == session.id
            rows = await db_session.execute(select(table).where(condition).order_by(table.c.id))
            result[table.name] = deepcopy([dict(row) for row in rows.mappings()])
        return result

    await refresh(db_session, session, caster, combat)
    before = await durable_rows()
    state = read_gameplay_state(session)
    assert caster.spell_slots == {'4th': 2, '5th': 1}
    assert state.world.entities[plant_id].plant.hp_current == 100
    assert state.world.entities[plant_id].plant.applications == {}
    assert receipt_key not in state.adjudication.combat_commands
    fault_calls = []

    async def fail_final_commit(request_db):
        # Real effects/receipt and revision SQL have reached the transaction;
        # only the actual database commit is faulted. No fake rule or DB.
        current = await request_db.get(Session, session.id)
        current_caster = await request_db.get(Character, caster.id)
        staged = read_gameplay_state(current)
        plant = staged.world.entities[plant_id].plant
        assert current_caster.spell_slots == {'4th': 1, '5th': 1}
        assert plant.hp_current == 84 and len(plant.applications) == 1
        assert plant.applications[pending_id].result['id'] == plant_id
        receipt = staged.adjudication.combat_commands[receipt_key]
        assert receipt.response['target_state']['id'] == plant_id
        assert receipt.response['damage'] == 16
        await request_db.flush()
        fault_calls.append(receipt_key)
        raise RuntimeError('C151 injected magical plant final commit failure')

    with monkeypatch.context() as fault:
        fault.setattr(AsyncSession, 'commit', fail_final_commit)
        with pytest.raises(RuntimeError, match='C151 injected magical plant final commit failure'):
            await client.post(url+'/spell-confirm', headers=headers, json=command)
    assert fault_calls == [receipt_key]
    assert await durable_rows() == before
    await refresh(db_session, session, caster, combat)
    state = read_gameplay_state(session)
    assert caster.spell_slots == {'4th': 2, '5th': 1}
    assert state.world.entities[plant_id].plant.hp_current == 100
    assert state.world.entities[plant_id].plant.applications == {}
    assert receipt_key not in state.adjudication.combat_commands
    assert combat.turn_states[caster.id]['pending_spell']['pending_spell_id'] == pending_id
    assert not combat.turn_states[caster.id].get('action_used')
    assert [call.args for call in rolls.call_args_list] == [(1, 20), (1, 20)]

    # The failed transaction never saved its save dice; retry is the original
    # command and original prepared spell facts, with no committed prior cost.
    final = await client.post(url+'/spell-confirm', headers=headers, json=command)
    assert final.status_code == 200 and final.json()['damage'] == 16, final.text
    assert final.json()['target_state']['id'] == plant_id
    await refresh(db_session, session, caster, combat)
    state = read_gameplay_state(session)
    plant = state.world.entities[plant_id].plant
    assert caster.spell_slots == {'4th': 1, '5th': 1}
    assert plant.hp_current == 84 and set(plant.applications) == {pending_id}
    assert plant.applications[pending_id].result['id'] == plant_id
    assert receipt_key in state.adjudication.combat_commands
    assert not combat.turn_states[caster.id].get('pending_spell')
    assert [call.args for call in rolls.call_args_list] == [(1, 20)] * 4
    after = await durable_rows()
    await verify_receipt(client, db_session, session, caster, combat, headers,
        final, url+'/spell-confirm', command, rolls)
    assert await durable_rows() == after
