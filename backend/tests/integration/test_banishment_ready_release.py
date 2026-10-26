"""Release-time Banishment targets and defender-owned Bardic choices."""
from copy import deepcopy
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest

from models import Character
from services.combat_ready_spell_hit_service import FRAME
from services.combat_move_continuation_service import PENDING_MOVE
from tests.integration.test_authoritative_combat_spells import spell_battle  # noqa: F401
from tests.integration.test_spell_hit_shield import shield_battle  # noqa: F401
from tests.integration.test_banishment_ready_saves import setup
from tests.ready_trigger_helpers import post_with_ready_release
from tests.integration.test_authoritative_combat_attacks import battle  # noqa: F401
from tests.integration.test_battle_master_trip import trip_battle  # noqa: F401
from tests.integration.test_battle_master_maneuvering import maneuver_battle  # noqa: F401

pytestmark = pytest.mark.integration
BARDIC = 'pending_bardic_spell_save_reaction'


def answer(combat, ward, prompt, kind):
    return {'character_id': ward.id, 'combat_id': combat.id, 'reaction_type': kind,
        'target_id': ward.id, 'pending_reaction_id': prompt['pending_reaction_id']}


def assert_public(value):
    if isinstance(value, list):
        for item in value: assert_public(item)
    elif isinstance(value, dict):
        assert (value.get('continuation') or {}).get('kind') != 'spell_save'
        assert FRAME not in value and PENDING_MOVE not in value
        if value.get('trigger') == 'spell_save':
            assert not {'save_dc', 'save_result', 'phase'} & value.keys()
        for item in value.values(): assert_public(item)


@pytest.mark.parametrize('caster_kind', ['character', 'enemy'])
@pytest.mark.parametrize('mode', ['bardic_success', 'bardic_then_indomitable', 'decline_then_indomitable', 'no_indomitable'])
async def test_ready_bardic_keeps_first_d20_then_indomitable(client, db_session, shield_battle,
        combat_server_dice, combat_turn_intent, monkeypatch, caster_kind, mode):
    from api.combat import _shared
    from services.ws_manager import ws_manager
    broadcast = AsyncMock()
    monkeypatch.setattr(_shared, 'broadcast_to_session', broadcast)
    monkeypatch.setattr(ws_manager, 'online_users', AsyncMock(return_value=[]))
    session, caster, combat, headers, _, ward = shield_battle
    url, body, source = await setup(client, db_session, shield_battle, monkeypatch, combat_turn_intent,
        caster_kind=caster_kind)
    ward.class_resources = {**ward.class_resources, 'bardic_inspiration': {'die': 'd6', 'uses_remaining': 1}}
    if mode == 'no_indomitable': ward.class_resources['indomitable_remaining'] = 0
    await db_session.commit()
    combat_server_dice(d20=[12 if mode in {'bardic_success', 'no_indomitable'} else 2, 20], damage=[4])
    waiting = await post_with_ready_release(client, url, '/move', headers=headers, json=body)
    assert waiting.status_code == 200 and waiting.json()['pending_movement'], waiting.text
    assert_public(waiting.json())
    snap = (await client.get(url, headers=headers)).json()
    prompt = snap['turn_states'][ward.id][BARDIC]
    assert 'continuation' not in prompt and 'save_dc' not in prompt and 'save_result' not in prompt
    assert 'pending_indomitable' not in snap['turn_states'][ward.id]
    # Single-player routes need no broadcast. Exercise the dispatcher's
    # no-online-viewer fallback explicitly with the actual private prompt.
    await db_session.refresh(combat)
    private_prompt = deepcopy(combat.turn_states[ward.id][BARDIC])
    await _shared._send_combat_payload(db=db_session, session=session, combat=combat,
        payload={'reaction_prompt': private_prompt, 'movement_result': {'reaction_prompt': private_prompt}})
    assert 'continuation' in private_prompt
    await db_session.refresh(ward)
    assert ward.class_resources['bardic_inspiration']['uses_remaining'] == 1
    bardic = answer(combat, ward, prompt, 'decline' if mode.startswith('decline') else 'bardic_spell_save')
    result = await client.post(url+'/reaction', headers=headers, json=bardic)
    assert result.status_code == 200, result.text
    assert_public(result.json())
    if 'then_indomitable' in mode:
        assert result.json()['pending_movement']
        prompt = (await client.get(url, headers=headers)).json()['turn_states'][ward.id]['pending_indomitable']
        assert prompt['save_result']['d20'] == 2
        assert prompt['save_result']['total'] == (2 if mode.startswith('decline') else 6)
        result = await client.post(url+'/reaction', headers=headers,
            json=answer(combat, ward, prompt, 'indomitable'))
        assert result.status_code == 200, result.text
    assert not result.json()['pending_movement']
    replay = await client.post(url+'/move', headers=headers, json=body)
    assert replay.status_code == 200 and not replay.json()['pending_movement'], replay.text
    assert_public(replay.json())
    assert not (await client.post(url+'/reaction', headers=headers, json=bardic)).json()['pending_movement']
    await db_session.refresh(ward)
    await db_session.refresh(combat)
    assert ward.class_resources['bardic_inspiration']['uses_remaining'] == (1 if mode.startswith('decline') else 0)
    assert ward.class_resources['indomitable_remaining'] == (0 if 'then_indomitable' in mode or mode == 'no_indomitable' else 1)
    assert ward.hp_current == 100 and combat.entity_positions[ward.id] == {'x': 6, 'y': 5}
    assert not any(s.get(PENDING_MOVE) or s.get(FRAME) or s.get(BARDIC) for s in combat.turn_states.values())
    assert broadcast.await_args_list
    for call in broadcast.await_args_list: assert_public(call.args[1])


async def release_multi(client, db, battle, monkeypatch, turn_intent):
    session, caster, combat, headers, _, ward = battle
    url, body, source = await setup(client, db, battle, monkeypatch, turn_intent, spell_level=5)
    other = Character(id=str(uuid4()), session_id=session.id, user_id=ward.user_id, is_player=True,
        name='Second defender', char_class='Fighter', race='Human', level=9, hp_current=100,
        ability_scores=deepcopy(ward.ability_scores), derived=deepcopy(ward.derived),
        conditions=[], condition_durations={}, class_resources={'indomitable_remaining': 1}, equipment={})
    db.add(other)
    session.game_state = {**session.game_state, 'companion_ids': [ward.id, other.id]}
    combat.turn_order = [*combat.turn_order, {'character_id': other.id, 'name': other.name}]
    combat.entity_positions = {**combat.entity_positions, other.id: {'x': 8, 'y': 6}}
    await db.commit()
    waiting = await client.post(url+'/move', headers=headers, json=body)
    assert waiting.status_code == 200 and waiting.json()['pending_movement'], waiting.text
    prompt = waiting.json()['reaction_prompt']
    assert prompt['release_targets']['max_targets'] == 2
    return url, body, other, prompt


@pytest.mark.parametrize('second_bardic', [False, True])
async def test_two_targets_wait_without_partial_banishment(client, db_session, shield_battle,
        combat_turn_intent, combat_server_dice, monkeypatch, second_bardic):
    session, caster, combat, headers, _, ward = shield_battle
    url, body, other, release = await release_multi(client, db_session, shield_battle, monkeypatch, combat_turn_intent)
    if second_bardic:
        other.class_resources = {**other.class_resources, 'bardic_inspiration': {'die': 'd6', 'uses_remaining': 1}}
        await db_session.commit()
    combat_server_dice(d20=[2, 3, 20], damage=[2])
    command = {'character_id': caster.id, 'combat_id': combat.id, 'reaction_type': 'ready_spell',
        'target_id': ward.id, 'pending_reaction_id': release['pending_reaction_id'],
        'ready_spell_target_ids': [ward.id, other.id]}
    result = await client.post(url+'/reaction', headers=headers, json=command)
    assert result.status_code == 200 and result.json()['pending_movement'], result.text
    prompt = (await client.get(url, headers=headers)).json()['turn_states'][ward.id]['pending_indomitable']
    first = answer(combat, ward, prompt, 'decline')
    result = await client.post(url+'/reaction', headers=headers, json=first)
    assert result.status_code == 200 and result.json()['pending_movement'], result.text
    await db_session.refresh(combat)
    assert ward.id in combat.entity_positions and other.id in combat.entity_positions
    snap = (await client.get(url, headers=headers)).json()
    if second_bardic:
        result = await client.post(url+'/reaction', headers=headers,
            json=answer(combat, other, snap['turn_states'][other.id][BARDIC], 'bardic_spell_save'))
        assert result.status_code == 200 and result.json()['pending_movement'], result.text
        snap = (await client.get(url, headers=headers)).json()
    last = answer(combat, other, snap['turn_states'][other.id]['pending_indomitable'], 'indomitable')
    result = await client.post(url+'/reaction', headers=headers, json=last)
    assert result.status_code == 200 and not result.json()['pending_movement'], result.text
    for obj in (ward, other, combat, caster): await db_session.refresh(obj)
    assert ward.id not in combat.entity_positions and other.id in combat.entity_positions
    assert ward.hp_current == other.hp_current == 100 and caster.spell_slots['5th'] == 1
    for command in (command, first, last):
        repeated = await client.post(url+'/reaction', headers=headers, json=command)
        assert repeated.status_code == 200 and not repeated.json()['pending_movement'], repeated.text
    assert not (await client.post(url+'/move', headers=headers, json=body)).json()['pending_movement']


@pytest.mark.parametrize('invalid', ['duplicate', 'too_many', 'missing_trigger', 'range', 'plane', 'invisible', 'removed'])
async def test_release_revalidates_all_targets_before_reaction(client, db_session, shield_battle,
        combat_turn_intent, monkeypatch, invalid):
    session, caster, combat, headers, _, ward = shield_battle
    url, body, other, prompt = await release_multi(client, db_session, shield_battle, monkeypatch, combat_turn_intent)
    selected = [ward.id, other.id]
    if invalid == 'duplicate': selected = [ward.id, ward.id]
    if invalid == 'too_many': selected.append(caster.id)
    if invalid == 'missing_trigger': selected = [other.id]
    if invalid == 'range': combat.entity_positions = {**combat.entity_positions, other.id: {'x': 19, 'y': 11}}
    if invalid == 'plane': other.class_resources = {**other.class_resources, 'current_plane': 'astral'}
    if invalid == 'invisible': other.conditions = ['invisible']
    if invalid == 'removed': combat.entity_positions = {k: v for k, v in combat.entity_positions.items() if k != other.id}
    await db_session.commit()
    result = await client.post(url+'/reaction', headers=headers, json={'character_id': caster.id,
        'combat_id': combat.id, 'reaction_type': 'ready_spell', 'pending_reaction_id': prompt['pending_reaction_id'],
        'ready_spell_target_ids': selected})
    assert result.status_code in {400, 409}, result.text
    await db_session.refresh(combat)
    await db_session.refresh(caster)
    assert not combat.turn_states[caster.id]['reaction_used'] and combat.turn_states[caster.id]['ready_action']
    assert caster.spell_slots['5th'] == 1  # Only the original declaration was paid.
    assert not any(s.get(FRAME) for s in combat.turn_states.values())


@pytest.mark.parametrize('root_kind', ['maneuver', 'ready'])
async def test_bardic_survives_reaction_movement_parent(client, db_session, maneuver_battle,
        monkeypatch, combat_server_dice, root_kind):
    from tests.integration.test_reaction_move_indomitable_hazards import prepare_root
    from tests.integration.test_banishment_ready_saves import arm_banishment
    session, combat, hero, ward, headers, _, _ = maneuver_battle
    url, endpoint, body, _ = await prepare_root(client, db_session, maneuver_battle, root_kind)
    combat.grid_data = {}
    combat.entity_positions = {**combat.entity_positions, 'target': {'x': 1, 'y': 1}}
    await arm_banishment(db_session, session, combat, 'target', ward, monkeypatch)
    ward.class_resources = {**ward.class_resources, 'bardic_inspiration': {'die': 'd6', 'uses_remaining': 1}}
    await db_session.commit()
    combat_server_dice(d20=[12], damage=[6])
    waiting = await post_with_ready_release(client, url, endpoint, headers=headers, json=body)
    assert waiting.status_code == 200 and waiting.json()['pending_movement'], waiting.text
    prompt = (await client.get(url, headers=headers)).json()['turn_states'][ward.id][BARDIC]
    result = await client.post(url+'/reaction', headers=headers, json=answer(combat, ward, prompt, 'bardic_spell_save'))
    assert result.status_code == 200 and not result.json()['pending_movement'], result.text
    replay = await client.post(url+endpoint, headers=headers, json=body)
    assert replay.status_code == 200 and not replay.json()['pending_movement'], replay.text
    await db_session.refresh(ward)
    await db_session.refresh(combat)
    assert ward.class_resources['bardic_inspiration']['uses_remaining'] == 0
    assert combat.entity_positions[ward.id] == {'x': 3, 'y': 6}


@pytest.mark.parametrize('after_commit', [False, True])
async def test_bardic_commit_failure_replays_original_roll(client, db_session, shield_battle,
        combat_turn_intent, combat_server_dice, monkeypatch, after_commit):
    from services import state_revision_service
    session, caster, combat, headers, _, ward = shield_battle
    url, body, _ = await setup(client, db_session, shield_battle, monkeypatch, combat_turn_intent)
    ward.class_resources = {'bardic_inspiration': {'die': 'd6', 'uses_remaining': 1}}
    await db_session.commit()
    combat_server_dice(d20=[12], damage=[4, 4])
    await post_with_ready_release(client, url, '/move', headers=headers, json=body)
    prompt = (await client.get(url, headers=headers)).json()['turn_states'][ward.id][BARDIC]
    command = answer(combat, ward, prompt, 'bardic_spell_save')
    commit = state_revision_service.commit_revisioned
    async def fault(db, session, **kwargs):
        if after_commit: await commit(db, session, **kwargs)
        raise RuntimeError('bardic response lost')
    monkeypatch.setattr(state_revision_service, 'commit_revisioned', fault)
    with pytest.raises(RuntimeError, match='bardic response lost'):
        await client.post(url+'/reaction', headers=headers, json=command)
    monkeypatch.setattr(state_revision_service, 'commit_revisioned', commit)
    await db_session.refresh(ward)
    assert ward.class_resources['bardic_inspiration']['uses_remaining'] == (0 if after_commit else 1)
    result = await client.post(url+'/reaction', headers=headers, json=command)
    assert result.status_code == 200 and not result.json()['pending_movement'], result.text
    assert result.json()['save']['d20'] == 12 and result.json()['save']['total'] == 16
    assert (await client.post(url+'/reaction', headers=headers, json=command)).json() == result.json()


async def test_lost_bardic_can_decline_without_deadlock(client, db_session, shield_battle,
        combat_turn_intent, combat_server_dice, monkeypatch):
    session, caster, combat, headers, _, ward = shield_battle
    url, body, _ = await setup(client, db_session, shield_battle, monkeypatch, combat_turn_intent)
    ward.class_resources = {'indomitable_remaining': 0, 'bardic_inspiration': {'die': 'd6', 'uses_remaining': 1}}
    await db_session.commit()
    combat_server_dice(d20=[2])
    await post_with_ready_release(client, url, '/move', headers=headers, json=body)
    prompt = (await client.get(url, headers=headers)).json()['turn_states'][ward.id][BARDIC]
    await db_session.refresh(ward)
    ward.class_resources = {'indomitable_remaining': 0}
    await db_session.commit()
    failed = await client.post(url+'/reaction', headers=headers, json=answer(combat, ward, prompt, 'bardic_spell_save'))
    assert failed.status_code == 409
    declined = await client.post(url+'/reaction', headers=headers, json=answer(combat, ward, prompt, 'decline'))
    assert declined.status_code == 200 and not declined.json()['pending_movement'], declined.text
    await db_session.refresh(combat)
    assert ward.id not in combat.entity_positions
