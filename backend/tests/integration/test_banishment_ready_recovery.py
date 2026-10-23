"""B06b Ready saves: forced movement, operator handoff and invalid resumes."""
import asyncio
from copy import deepcopy
from datetime import datetime
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest

from tests.integration.test_banishment_ready_saves import setup, start, arm_banishment
from tests.integration.test_authoritative_combat_spells import spell_battle  # noqa: F401
from tests.integration.test_spell_hit_shield import shield_battle  # noqa: F401
from tests.integration.test_battle_master_trip import trip_battle, battle  # noqa: F401
from tests.integration.test_pushing_indomitable_hazards import pushing_battle, prepare_hit  # noqa: F401
from tests.ready_trigger_helpers import post_with_ready_release
from services.combat_ready_spell_hit_service import FRAME
from services.combat_move_continuation_service import PENDING_MOVE

pytestmark = pytest.mark.integration


@pytest.mark.parametrize('caster_kind', ['character', 'enemy'])
async def test_midair_banishment_does_not_land_on_old_board(client, db_session, shield_battle,
        combat_turn_intent, combat_server_dice, monkeypatch, caster_kind):
    session, caster, combat, headers, _, ward = shield_battle
    combat_server_dice(d20=[2, 3])
    url, body, source, prompt = await start(client, db_session, shield_battle, monkeypatch,
        combat_turn_intent, caster_kind=caster_kind, jumping=True)
    result = await client.post(url+'/reaction', headers=headers, json={'character_id': ward.id,
        'target_id': ward.id, 'combat_id': combat.id, 'reaction_type': 'indomitable',
        'pending_reaction_id': prompt['pending_reaction_id']})
    assert result.status_code == 200 and not result.json()['pending_movement'], result.text
    replay = (await client.post(url+'/move', headers=headers, json=body)).json()
    jump = replay['movement']['jump']
    assert not jump['landed'] and not jump['in_flight'] and jump['interrupted_by'] == 'banishment'
    assert replay['movement_cost'] == 1 and not replay['hazard_results']
    await db_session.refresh(combat)
    assert ward.id not in combat.entity_positions and 'jump_in_flight' not in combat.turn_states[ward.id]


@pytest.mark.parametrize('caster_kind', ['character', 'enemy'])
async def test_original_dc_and_nonreaction_indomitable_are_preserved(client, db_session, shield_battle,
        combat_turn_intent, combat_server_dice, monkeypatch, caster_kind):
    session, caster, combat, headers, _, ward = shield_battle
    combat_server_dice(d20=[2, 12])
    url, body, source, prompt = await start(client, db_session, shield_battle, monkeypatch,
        combat_turn_intent, caster_kind=caster_kind)
    await db_session.refresh(session)
    if caster_kind == 'character':
        caster.derived = {**caster.derived, 'spell_save_dc': 5, 'spell_ability': 'int', 'ability_modifiers': {'int': -5}}
        caster.ability_scores = {**caster.ability_scores, 'int': 1}
    else:
        enemies = deepcopy(session.game_state['enemies'])
        enemies[0]['derived']['spell_save_dc'] = 5
        session.game_state = {**session.game_state, 'enemies': enemies}
    combat.turn_states = {**combat.turn_states, ward.id: {**combat.turn_states[ward.id], 'reaction_used': True}}
    await db_session.commit()
    result = await client.post(url+'/reaction', headers=headers, json={'character_id': ward.id,
        'target_id': ward.id, 'combat_id': combat.id, 'reaction_type': 'indomitable',
        'pending_reaction_id': prompt['pending_reaction_id']})
    assert result.status_code == 200 and not result.json()['pending_movement'], result.text
    assert result.json()['save']['dc'] == prompt['save_result']['dc'] > 12
    await db_session.refresh(combat)
    await db_session.refresh(ward)
    assert ward.id not in combat.entity_positions and ward.class_resources['indomitable_remaining'] == 0


@pytest.mark.parametrize('saved', [False, True])
async def test_pushing_save_retains_original_damage_and_cost(client, db_session, pushing_battle,
        monkeypatch, combat_server_dice, saved):
    from tests.integration.test_pushing_ready_defenses import arm_ready
    session, combat, hero, ward, headers, url, _ = pushing_battle
    body = await prepare_hit(client, pushing_battle, combat_server_dice)
    await arm_ready(db_session, pushing_battle, missile=True)
    await arm_banishment(db_session, session, combat, 'archer', ward, monkeypatch)
    combat_server_dice(d20=[2, 20 if saved else 3], damage=[4])
    waiting = await post_with_ready_release(client, url, '/damage-roll', headers=headers, json=body)
    assert waiting.status_code == 200 and waiting.json()['pending_movement'], waiting.text
    await db_session.refresh(ward)
    hp = ward.hp_current
    prompt = (await client.get(url, headers=headers)).json()['turn_states'][ward.id]['pending_indomitable']
    answer = {'character_id': ward.id, 'combat_id': combat.id, 'reaction_type': 'indomitable',
        'pending_reaction_id': prompt['pending_reaction_id']}
    result = await client.post(url+'/reaction', headers=headers, json=answer)
    assert result.status_code == 200 and not result.json()['pending_movement'], result.text
    replay = await client.post(url+'/damage-roll', headers=headers, json=body)
    assert replay.status_code == 200 and not replay.json()['pending_movement'], replay.text
    assert (await client.post(url+'/reaction', headers=headers, json=answer)).json() == result.json()
    await db_session.refresh(ward)
    await db_session.refresh(combat)
    assert ward.hp_current == hp < 100
    assert ward.class_resources['indomitable_remaining'] == 0
    assert combat.turn_states[ward.id]['movement_used'] == 3
    assert (ward.id in combat.entity_positions) is saved
    if saved:
        assert combat.entity_positions[ward.id] == {'x': 5, 'y': 9}
    assert not any(s.get(PENDING_MOVE) or s.get(FRAME) for s in combat.turn_states.values())


@pytest.mark.parametrize('caster_kind', ['character', 'enemy'])
async def test_multiplayer_private_save_and_controller_handoff(client, db_session, shield_battle,
        sample_user, combat_server_dice, combat_turn_intent, monkeypatch, caster_kind):
    from api.auth import create_token
    from models import User, SessionMember
    from services.character_control_service import set_character_control
    from services.ws_manager import ws_manager
    session, caster, combat, host, _, ward = shield_battle
    url, body, source = await setup(client, db_session, shield_battle, monkeypatch,
        combat_turn_intent, caster_kind=caster_kind)
    await db_session.refresh(session)
    guest = User(id=str(uuid4()), username='banish-save-guest', password_hash='unused')
    db_session.add(guest)
    await db_session.flush()
    session.is_multiplayer, session.host_user_id = True, sample_user.id
    ward.user_id = guest.id
    set_character_control(session, ward, user_id=guest.id)
    db_session.add_all([SessionMember(session_id=session.id, user_id=sample_user.id, character_id=caster.id,
        role='host', last_seen_at=datetime.utcnow()), SessionMember(session_id=session.id, user_id=guest.id,
        character_id=ward.id, role='player', last_seen_at=datetime.utcnow())])
    await db_session.commit()
    guest_headers = {'Authorization': f'Bearer {create_token(guest.id, guest.username)}'}
    sent = AsyncMock()
    monkeypatch.setattr(ws_manager, 'send_to_user', sent)
    monkeypatch.setattr(ws_manager, 'online_users', AsyncMock(return_value=[sample_user.id, guest.id]))
    combat_server_dice(d20=[2, 3])
    waiting = await post_with_ready_release(client, url, '/move', headers=guest_headers,
        ready_headers=host, json=body)
    assert waiting.status_code == 200 and waiting.json()['pending_movement'], waiting.text
    prompt = (await client.get(url, headers=guest_headers)).json()['turn_states'][ward.id]['pending_indomitable']
    assert 'continuation' not in prompt
    hidden = (await client.get(url, headers=host)).json()
    assert 'pending_indomitable' not in str(hidden)
    answer = {'character_id': ward.id, 'combat_id': combat.id, 'reaction_type': 'indomitable',
        'pending_reaction_id': prompt['pending_reaction_id']}
    assert (await client.post(url+'/reaction', headers=host, json=answer)).status_code == 403
    events = [(call.args[1], call.args[2]) for call in sent.await_args_list]
    assert events and all(FRAME not in str(data) and PENDING_MOVE not in str(data) for _, data in events)
    assert all('pending_indomitable' not in str(data) for uid, data in events if uid == sample_user.id)
    for _, data in events:
        reaction = (data.get('data') or data).get('reaction_prompt') or {}
        assert 'continuation' not in reaction
    await db_session.refresh(session)
    set_character_control(session, ward, user_id=sample_user.id)
    await db_session.commit()
    assert (await client.post(url+'/reaction', headers=guest_headers, json=answer)).status_code == 403
    assert (await client.post(url+'/move', headers=guest_headers, json=body)).status_code == 403
    responses = await asyncio.gather(*(client.post(url+'/reaction', headers=host, json=answer) for _ in range(2)))
    assert all(r.status_code == 200 for r in responses), [r.text for r in responses]
    assert responses[0].json() == responses[1].json()
    assert not responses[0].json()['pending_movement']
    assert (await client.post(url+'/move', headers=host, json=body)).json() == responses[0].json()['movement_result']
    await db_session.refresh(ward)
    assert ward.class_resources['indomitable_remaining'] == 0


@pytest.mark.parametrize('invalid', ['reaction_id', 'target', 'turn', 'position', 'phase'])
async def test_stale_or_mismatched_save_does_not_spend_or_resolve(client, db_session, shield_battle,
        monkeypatch, combat_server_dice, combat_turn_intent, invalid):
    session, caster, combat, headers, _, ward = shield_battle
    combat_server_dice(d20=[2, 3, 3])
    url, body, source, prompt = await start(client, db_session, shield_battle, monkeypatch, combat_turn_intent)
    original_states = deepcopy(combat.turn_states)
    original_positions = deepcopy(combat.entity_positions)
    original_turn = combat.current_turn_index
    answer = {'character_id': ward.id, 'combat_id': combat.id, 'reaction_type': 'indomitable',
        'pending_reaction_id': prompt['pending_reaction_id']}
    if invalid == 'reaction_id': answer['pending_reaction_id'] = str(uuid4())
    if invalid == 'target': answer['target_id'] = caster.id
    if invalid == 'turn': combat.current_turn_index = 0
    if invalid == 'position': combat.entity_positions = {**combat.entity_positions, ward.id: {'x': 9, 'y': 9}}
    if invalid == 'phase':
        changed = deepcopy(combat.turn_states)
        changed[source][FRAME]['context']['pending']['save_resolution']['phase']['remaining'] = ['target']
        combat.turn_states = changed
    await db_session.commit()
    result = await client.post(url+'/reaction', headers=headers, json=answer)
    assert result.status_code == 409, result.text
    await db_session.refresh(ward)
    await db_session.refresh(combat)
    assert ward.class_resources['indomitable_remaining'] == 1
    assert ward.id in combat.entity_positions and combat.turn_states[source][FRAME]
    combat.current_turn_index = original_turn
    combat.entity_positions, combat.turn_states = original_positions, original_states
    await db_session.commit()
    answer.update(pending_reaction_id=prompt['pending_reaction_id'], target_id=None)
    retry = await client.post(url+'/reaction', headers=headers, json=answer)
    assert retry.status_code == 200 and not retry.json()['pending_movement'], retry.text
