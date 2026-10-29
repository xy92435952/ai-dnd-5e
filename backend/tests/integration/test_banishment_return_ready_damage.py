"""A nonray Ready injury owns concentration and arrivals without recasting."""
import asyncio
from copy import deepcopy
from uuid import uuid4

import pytest

from models import Character
from services.character_control_service import set_character_control
from services.combat_banishment_service import begin_banishment
from services.dnd_rules import calc_derived
from tests.integration.test_authoritative_combat_spells import spell_battle  # noqa: F401
from tests.integration.test_spell_hit_shield import shield_battle  # noqa: F401
from tests.integration.test_ready_spell_shield import prepare
from tests.integration.test_indomitable_hazards import choice
from tests.ready_trigger_helpers import post_with_ready_release

pytestmark = pytest.mark.integration


@pytest.mark.parametrize('kind', ['character', 'enemy'])
async def test_ready_damage_rejects_detached_parent_before_spending(client, db_session, shield_battle,
        combat_turn_intent, combat_server_dice, kind):
    from services.combat_movement_frame_service import movement_frame, save_movement_frame
    session, caster, combat, headers, _, ward = shield_battle
    url, move, source, passenger = await setup(client, db_session, shield_battle, combat_turn_intent,
        kind=kind, missile=True)
    combat_server_dice(d20=[1], damage=[3])
    first = await post_with_ready_release(client, url, '/move', headers=headers, json=move)
    assert first.status_code == 200, first.text
    await db_session.refresh(combat)
    original = deepcopy(movement_frame(combat, ward.id, 0))
    changed = deepcopy(original)
    changed['ready_actions'][-1]['actor_id'] = 'different-source'
    save_movement_frame(combat, ward.id, changed)
    await db_session.commit()
    invalid = await client.post(url+'/reaction', headers=headers,
        json=choice(ward, combat, first.json()['reaction_prompt'], 'indomitable'))
    assert invalid.status_code == 409, invalid.text
    await db_session.refresh(ward)
    assert ward.hp_current == 88 and ward.class_resources['indomitable_remaining'] == 2
    await db_session.refresh(combat)
    save_movement_frame(combat, ward.id, original)
    await db_session.commit()
    combat_server_dice(d20=[20])
    done = await client.post(url+'/reaction', headers=headers,
        json=choice(ward, combat, first.json()['reaction_prompt'], 'indomitable'))
    assert done.status_code == 200 and not done.json()['pending_movement'], done.text


async def test_arrival_finishes_before_the_next_ready_spell(client, db_session, shield_battle,
        combat_turn_intent, combat_server_dice):
    from services.combat_ready_action_service import build_ready_spell_payload
    session, caster, combat, headers, _, ward = shield_battle
    url, move, source, passenger = await setup(client, db_session, shield_battle, combat_turn_intent,
        missile=True)
    ready = build_ready_spell_payload(actor_id='target', actor_name='Second mage', target_id=ward.id,
        target_name=ward.name, spell_name='魔法飞弹', spell_level=1,
        slot_already_consumed=True, slot_key='1st', slots_remaining=2)
    enemies = deepcopy(session.game_state['enemies'])
    enemies[0].update(known_spells=['Magic Missile'], spell_slots={'1st': 2},
        concentration=ready['concentration_spell_name'])
    session.game_state = {**session.game_state, 'enemies': enemies}
    combat.turn_states = {**combat.turn_states, 'target': {'action_used': True, 'ready_action': ready}}
    await db_session.commit()
    combat_server_dice(d20=[1], damage=[3])
    first = await post_with_ready_release(client, url, '/move', headers=headers, json=move)
    assert first.status_code == 200, first.text
    returned = await client.post(url+'/reaction', headers=headers,
        json=choice(ward, combat, first.json()['reaction_prompt'], 'decline'))
    assert returned.status_code == 200 and returned.json()['reaction_prompt']['reactor_character_id'] == passenger.id, returned.text
    for entity in (ward, combat):
        await db_session.refresh(entity)
    assert ward.hp_current == 88 and not combat.turn_states['target'].get('reaction_used')
    done = await client.post(url+'/reaction', headers=headers,
        json=choice(passenger, combat, returned.json()['reaction_prompt'], 'decline'))
    assert done.status_code == 200 and not done.json()['pending_movement'], done.text
    await db_session.refresh(ward)
    assert ward.hp_current == 76


async def setup(client, db, fixture, intent, *, kind='character', missile=False, shield=False):
    session, caster, combat, headers, _, ward = fixture
    url, move, source = await prepare(client, db, fixture, intent, caster_kind=kind, missile=missile)
    for obj in (session, caster, ward, combat):
        await db.refresh(obj)
    move['to_x'] = 6
    ward.known_spells = ['Shield'] if shield else []
    ward.char_class, ward.level = 'Fighter', 13
    ward.derived = {**calc_derived('Fighter', 13, ward.ability_scores), 'hp_max': 100}
    ward.class_resources = {'indomitable_remaining': 2}
    ward.concentration = 'Banishment'
    set_character_control(session, ward, user_id=caster.user_id)
    passenger = Character(id=str(uuid4()), session_id=session.id, user_id=caster.user_id,
        name='Return traveler', char_class='Fighter', race='Human', level=13, hp_current=60,
        ability_scores=deepcopy(ward.ability_scores), derived={'hp_max': 60, 'ac': 15, 'speed': 30},
        class_resources={'indomitable_remaining': 2, 'native_plane': 'astral'}, is_player=False)
    db.add(passenger)
    session.game_state = {**session.game_state, 'companion_ids': [ward.id, passenger.id]}
    set_character_control(session, passenger, user_id=caster.user_id)
    combat.entity_positions = {**combat.entity_positions, passenger.id: {'x': 10, 'y': 5}}
    combat.turn_order = [*combat.turn_order, {'character_id': passenger.id, 'name': passenger.name}]
    combat.grid_data = {'10_5': {'type': 'hazard', 'damage_dice': '1d6', 'damage_type': 'fire',
        'save_dc': 20, 'save_ability': 'dex', 'half_on_save': True}}
    await begin_banishment(db, session=session, combat=combat, caster_id=ward.id,
        target_ids=[passenger.id], spell_level=4, cast_id='ready-single-return')
    await db.commit()
    return url, move, source, passenger


@pytest.mark.parametrize('kind', ['character', 'enemy'])
@pytest.mark.parametrize('missile', [False, True])
@pytest.mark.parametrize('keep', [False, True])
async def test_ready_damage_preserves_hp_while_owner_decides_concentration(client, db_session,
        shield_battle, combat_turn_intent, combat_server_dice, kind, missile, keep):
    session, caster, combat, headers, _, ward = shield_battle
    url, move, source, passenger = await setup(client, db_session, shield_battle, combat_turn_intent,
        kind=kind, missile=missile)
    combat_server_dice(d20=[1] if missile else [15, 1], damage=[3])
    first = await post_with_ready_release(client, url, '/move', headers=headers, json=move)
    assert first.status_code == 200, first.text
    assert first.json()['reaction_prompt']['reactor_character_id'] == ward.id, first.text
    assert first.json()['reaction_prompt']['damage_applied']
    for obj in (caster, ward, passenger, combat, session):
        await db_session.refresh(obj)
    injury, slots = 100-ward.hp_current, deepcopy(caster.spell_slots)
    assert injury > 0 and passenger.hp_current == 60
    assert combat.entity_positions[ward.id] == {'x': 7, 'y': 5}
    answer = choice(ward, combat, first.json()['reaction_prompt'], 'indomitable' if keep else 'decline')
    combat_server_dice(d20=[20] if keep else [1], damage=[3])
    replies = await asyncio.gather(*(client.post(url+'/reaction', headers=headers, json=answer) for _ in range(2)))
    assert all(r.status_code == 200 for r in replies), [r.text for r in replies]
    assert replies[0].json() == replies[1].json()
    if not keep:
        current = replies[0].json()
        assert current['reaction_prompt']['reactor_character_id'] == passenger.id
        returned = await client.post(url+'/reaction', headers=headers,
            json=choice(passenger, combat, current['reaction_prompt'], 'decline'))
        assert returned.status_code == 200 and not returned.json()['pending_movement'], returned.text
    final = await client.post(url+'/move', headers=headers, json=move)
    assert final.status_code == 200 and not final.json()['pending_movement'], final.text
    for obj in (caster, ward, passenger, combat, session):
        await db_session.refresh(obj)
    assert ward.hp_current == 100-injury and passenger.hp_current == (60 if keep else 57)
    assert (ward.concentration == 'Banishment') is keep
    assert ward.class_resources['indomitable_remaining'] == (1 if keep else 2)
    assert combat.entity_positions[ward.id] == {'x': 6, 'y': 5}
    assert caster.spell_slots == slots and not combat.turn_states[source].get('pending_ready_spell_hit')
    replay = await client.post(url+'/reaction', headers=headers, json=answer)
    assert replay.status_code == 200 and not replay.json()['pending_save'], replay.text


@pytest.mark.parametrize('kind', ['character', 'enemy'])
@pytest.mark.parametrize('block', [False, True])
async def test_shield_receipt_follows_concentration_and_arrival(client, db_session, shield_battle,
        combat_turn_intent, combat_server_dice, kind, block):
    from tests.integration.test_spell_hit_shield import choice as shield_choice
    session, caster, combat, headers, _, ward = shield_battle
    url, move, source, passenger = await setup(client, db_session, shield_battle, combat_turn_intent,
        kind=kind, missile=True, shield=True)
    combat_server_dice(d20=[1], damage=[3])
    first = await post_with_ready_release(client, url, '/move', headers=headers, json=move)
    assert first.status_code == 200, first.text
    shield = shield_choice(ward, combat, first.json()['reaction_prompt'], 'shield' if block else 'decline')
    decided = await client.post(url+'/reaction', headers=headers, json=shield)
    assert decided.status_code == 200, decided.text
    if not block:
        assert decided.json()['pending_concentration'], decided.text
        await db_session.refresh(combat)
        assert combat.turn_states[source]['pending_ready_spell_hit']['context']['completed_ready_result']['damage'] == 12
        concentration = choice(ward, combat, decided.json()['reaction_prompt'], 'decline')
        returned = await client.post(url+'/reaction', headers=headers, json=concentration)
        assert returned.status_code == 200, returned.text
        assert returned.json()['reaction_prompt']['reactor_character_id'] == passenger.id
        done = await client.post(url+'/reaction', headers=headers,
            json=choice(passenger, combat, returned.json()['reaction_prompt'], 'decline'))
        assert done.status_code == 200 and not done.json()['pending_movement'], done.text
    for item in (ward, passenger, combat):
        await db_session.refresh(item)
    assert ward.hp_current == (100 if block else 88) and passenger.hp_current == (60 if block else 57)
    assert ward.spell_slots['1st'] == (2 if block else 3)
    replay = await client.post(url+'/reaction', headers=headers, json=shield)
    assert replay.status_code == 200, replay.text
    assert not any(replay.json().get(key) for key in ('pending_save', 'pending_concentration', 'pending_defense', 'pending_movement'))
    assert replay.json()['target_new_hp'] == ward.hp_current
    assert not combat.turn_states[source].get('pending_ready_spell_hit')


@pytest.mark.parametrize('kind', ['character', 'enemy'])
async def test_ready_concentration_follows_current_controller(client, db_session, shield_battle,
        combat_turn_intent, combat_server_dice, monkeypatch, kind):
    from datetime import datetime
    from unittest.mock import AsyncMock
    from api.auth import create_token
    from models import User, SessionMember
    from services.ws_manager import ws_manager
    session, caster, combat, headers, _, ward = shield_battle
    url, move, source, passenger = await setup(client, db_session, shield_battle, combat_turn_intent,
        kind=kind, missile=True)
    guest = User(id=str(uuid4()), username='ready-damage-guest', password_hash='unused')
    db_session.add(guest)
    await db_session.flush()
    session.is_multiplayer, session.host_user_id = True, caster.user_id
    ward.user_id, ward.is_player = guest.id, True
    set_character_control(session, ward, user_id=guest.id)
    db_session.add_all([SessionMember(session_id=session.id, user_id=caster.user_id, character_id=caster.id,
        role='host', last_seen_at=datetime.utcnow()), SessionMember(session_id=session.id, user_id=guest.id,
        character_id=ward.id, role='player', last_seen_at=datetime.utcnow())])
    await db_session.commit()
    guest_headers = {'Authorization': f'Bearer {create_token(guest.id, guest.username)}'}
    sent = AsyncMock()
    monkeypatch.setattr(ws_manager, 'send_to_user', sent)
    monkeypatch.setattr(ws_manager, 'online_users', AsyncMock(return_value=[caster.user_id, guest.id]))
    combat_server_dice(d20=[1], damage=[3])
    first = await post_with_ready_release(client, url, '/move', headers=guest_headers, json=move, ready_headers=headers)
    assert first.status_code == 200 and first.json()['pending_movement'], first.text
    mine = await client.get(url, headers=guest_headers)
    host = await client.get(url, headers=headers)
    assert not host.json()['turn_states'][ward.id].get('pending_indomitable')
    answer = choice(ward, combat, mine.json()['turn_states'][ward.id]['pending_indomitable'], 'decline')
    assert (await client.post(url+'/reaction', headers=headers, json=answer)).status_code == 403
    for entity in (session, ward):
        await db_session.refresh(entity)
    set_character_control(session, ward, user_id=caster.user_id)
    await db_session.commit()
    assert (await client.post(url+'/reaction', headers=guest_headers, json=answer)).status_code == 403
    returned = await client.post(url+'/reaction', headers=headers, json=answer)
    assert returned.status_code == 200, returned.text
    done = await client.post(url+'/reaction', headers=headers,
        json=choice(passenger, combat, returned.json()['reaction_prompt'], 'decline'))
    assert done.status_code == 200 and not done.json()['pending_movement'], done.text
    packets = [call.args[2] for call in sent.await_args_list]
    assert packets and any(answer['pending_reaction_id'] in str(packet) for packet in packets)
    for packet in [first.json(), mine.json(), host.json(), returned.json(), done.json(), *packets]:
        for private in ('pending_ready_spell_hit', 'completed_ready_result', 'damage_concentration', 'return_event_id', '_banishment_return_command'):
            assert private not in str(packet)


@pytest.mark.parametrize('kind', ['character', 'enemy'])
async def test_obsolete_ready_concentration_does_not_spend_or_end_new_cast(client, db_session, shield_battle,
        combat_turn_intent, combat_server_dice, kind):
    from services.concentration_identity_service import record_concentration_transition
    session, caster, combat, headers, _, ward = shield_battle
    url, move, source, passenger = await setup(client, db_session, shield_battle, combat_turn_intent,
        kind=kind, missile=True)
    combat_server_dice(d20=[1], damage=[3])
    first = await post_with_ready_release(client, url, '/move', headers=headers, json=move)
    assert first.status_code == 200, first.text
    await db_session.refresh(ward)
    record_concentration_transition(ward, 'Banishment')
    await db_session.commit()
    answer = choice(ward, combat, first.json()['reaction_prompt'], 'indomitable')
    done = await client.post(url+'/reaction', headers=headers, json=answer)
    assert done.status_code == 200 and not done.json()['pending_movement'], done.text
    assert done.json()['concentration_check']['cancelled']
    for entity in (ward, passenger, combat):
        await db_session.refresh(entity)
    assert ward.hp_current == 88 and passenger.hp_current == 60 and ward.concentration == 'Banishment'
    assert ward.class_resources['indomitable_remaining'] == 2
    assert not combat.turn_states[source].get('pending_ready_spell_hit')


@pytest.mark.parametrize('kind', ['character', 'enemy'])
async def test_ready_damage_with_no_choices_finishes_in_one_command(client, db_session, shield_battle,
        combat_turn_intent, combat_server_dice, kind):
    session, caster, combat, headers, _, ward = shield_battle
    url, move, source, passenger = await setup(client, db_session, shield_battle, combat_turn_intent,
        kind=kind, missile=True)
    ward.class_resources = {'indomitable_remaining': 0}
    passenger.class_resources = {**passenger.class_resources, 'indomitable_remaining': 0}
    await db_session.commit()
    combat_server_dice(d20=[1], damage=[3])
    done = await post_with_ready_release(client, url, '/move', headers=headers, json=move)
    assert done.status_code == 200 and not done.json()['pending_movement'], done.text
    for entity in (ward, passenger, combat):
        await db_session.refresh(entity)
    assert ward.hp_current == 88 and passenger.hp_current == 57
    assert combat.entity_positions[ward.id] == {'x': 6, 'y': 5}
    assert not combat.turn_states[source].get('pending_ready_spell_hit')


@pytest.mark.parametrize('kind', ['character', 'enemy'])
@pytest.mark.parametrize('after_commit', [False, True])
@pytest.mark.parametrize('phase', ['concentration', 'arrival'])
async def test_ready_damage_commit_fault_reloads_without_repeating_damage(client, db_session, shield_battle,
        combat_turn_intent, combat_server_dice, monkeypatch, kind, after_commit, phase):
    from services import state_revision_service as boundary
    from services.state_revision_service import COMBAT_BATCH_KEY
    session, caster, combat, headers, _, ward = shield_battle
    url, move, source, passenger = await setup(client, db_session, shield_battle, combat_turn_intent,
        kind=kind, missile=True)
    if phase == 'arrival':
        ward.class_resources = {'indomitable_remaining': 0}
        await db_session.commit()
    combat_server_dice(d20=[1], damage=[3])
    first = await post_with_ready_release(client, url, '/move', headers=headers, json=move)
    assert first.status_code == 200, first.text
    actor = ward if phase == 'concentration' else passenger
    snapshot = (await client.get(url, headers=headers)).json()
    request = choice(actor, combat, snapshot['turn_states'][actor.id]['pending_indomitable'], 'decline')
    for entity in (caster, ward, passenger, session, combat):
        await db_session.refresh(entity)
    before = (ward.hp_current, passenger.hp_current, deepcopy(combat.turn_states),
        deepcopy(combat.entity_positions), deepcopy(session.game_state), deepcopy(caster.spell_slots))
    commit = boundary.commit_revisioned
    async def fault(db, session, **kwargs):
        if db.sync_session.info.get(COMBAT_BATCH_KEY):
            return await commit(db, session, **kwargs)
        if after_commit:
            await commit(db, session, **kwargs)
        raise RuntimeError('Ready damage commit fault')
    monkeypatch.setattr(boundary, 'commit_revisioned', fault)
    with pytest.raises(RuntimeError, match='Ready damage commit fault'):
        await client.post(url+'/reaction', headers=headers, json=request)
    monkeypatch.setattr(boundary, 'commit_revisioned', commit)
    for entity in (caster, ward, passenger, session, combat):
        await db_session.refresh(entity)
    if not after_commit:
        assert before == (ward.hp_current, passenger.hp_current, combat.turn_states,
            combat.entity_positions, session.game_state, caster.spell_slots)
    replies = await asyncio.gather(*(client.post(url+'/reaction', headers=headers, json=request) for _ in range(2)))
    assert all(reply.status_code == 200 for reply in replies), [reply.text for reply in replies]
    assert replies[0].json() == replies[1].json()
    if phase == 'concentration':
        arrival = await client.post(url+'/reaction', headers=headers,
            json=choice(passenger, combat, replies[0].json()['reaction_prompt'], 'decline'))
        assert arrival.status_code == 200, arrival.text
    done = await client.post(url+'/move', headers=headers, json=move)
    assert done.status_code == 200 and not done.json()['pending_movement'], done.text
    for entity in (caster, ward, passenger, session, combat):
        await db_session.refresh(entity)
    assert ward.hp_current == 88 and passenger.hp_current == 57
    assert combat.turn_states[ward.id]['movement_used'] == 2
    assert not combat.turn_states[source].get('pending_ready_spell_hit')
    slots = caster.spell_slots if kind == 'character' else session.game_state['enemies'][0]['spell_slots']
    assert slots['1st'] == 2


@pytest.mark.parametrize('kind', ['character', 'enemy'])
async def test_ready_initial_save_then_concentration_then_arrival(client, db_session, shield_battle,
        combat_turn_intent, combat_server_dice, kind):
    from services.combat_ready_action_service import build_ready_spell_payload
    session, caster, combat, headers, _, ward = shield_battle
    url, move, source, passenger = await setup(client, db_session, shield_battle, combat_turn_intent, kind=kind)
    ready = build_ready_spell_payload(actor_id=source, actor_name='Prepared cleric', target_id=ward.id,
        target_name=ward.name, spell_name='神圣烈焰', spell_level=0)
    ready['character_level'] = 5
    combat.turn_states = {**combat.turn_states, source: {**combat.turn_states[source], 'ready_action': ready}}
    if kind == 'character':
        caster.char_class, caster.level = 'Cleric', 5
        caster.known_cantrips = ['Sacred Flame']
        caster.derived = {**caster.derived, 'spellcasting_ability': 'wis', 'spell_save_dc': 18}
        caster.concentration = ready['concentration_spell_name']
    else:
        session.game_state = {**session.game_state, 'enemies': [{**session.game_state['enemies'][0],
            'known_spells': ['神圣烈焰'], 'concentration': ready['concentration_spell_name']}]}
    await db_session.commit()
    combat_server_dice(d20=[1], damage=[3])
    first = await post_with_ready_release(client, url, '/move', headers=headers, json=move)
    assert first.status_code == 200, first.text
    await db_session.refresh(ward)
    assert ward.hp_current == 100
    initial = choice(ward, combat, first.json()['reaction_prompt'], 'decline')
    applied = await client.post(url+'/reaction', headers=headers, json=initial)
    assert applied.status_code == 200 and applied.json()['pending_concentration'], applied.text
    returned = await client.post(url+'/reaction', headers=headers,
        json=choice(ward, combat, applied.json()['reaction_prompt'], 'decline'))
    assert returned.status_code == 200 and returned.json()['reaction_prompt']['reactor_character_id'] == passenger.id, returned.text
    done = await client.post(url+'/reaction', headers=headers,
        json=choice(passenger, combat, returned.json()['reaction_prompt'], 'decline'))
    assert done.status_code == 200 and not done.json()['pending_movement'], done.text
    for entity in (ward, passenger, combat):
        await db_session.refresh(entity)
    assert ward.hp_current == 94 and passenger.hp_current == 57
    replay = await client.post(url+'/reaction', headers=headers, json=initial)
    assert replay.status_code == 200 and not replay.json()['pending_save'], replay.text
    assert not combat.turn_states[source].get('pending_ready_spell_hit')
