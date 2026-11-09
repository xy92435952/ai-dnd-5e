"""Existing paid Agathys casts resume a recipient decision without another grant."""
from copy import deepcopy
from uuid import uuid4

import pytest

from api.auth import create_token
from models import SessionMember, User
from services.character_control_service import set_character_control
from tests.integration.test_agathys_pool_choice import agathys_offer, spell_battle  # noqa: F401

pytestmark = pytest.mark.integration


def _keys(value):
    if isinstance(value, dict):
        return set(value).union(*(_keys(item) for item in value.values()))
    if isinstance(value, list):
        return set().union(*(_keys(item) for item in value))
    return set()


def _public(value):
    assert not _keys(value).intersection({
        'pending_temporary_hp_resolution', 'temporary_hp_resolution', 'old_pool', 'retaliation_damage',
    }), value


def _choice(response, caster, combat, *, replace=True):
    prompt = response.json().get('reaction_prompt') or {}
    assert prompt.get('trigger') == 'temporary_hp_choice', response.text
    return {'character_id': caster.id, 'target_id': caster.id, 'combat_id': str(combat.id),
        'pending_reaction_id': prompt['pending_reaction_id'],
        'reaction_type': 'temporary_hp_replace' if replace else 'decline'}


async def _saved(db, session, caster, combat):
    for row in (session, caster, combat):
        await db.refresh(row)
    return deepcopy((session.game_state, session.combat_revision, session.session_revision,
        caster.spell_slots, caster.class_resources, caster.conditions, caster.condition_durations,
        combat.turn_states, combat.round_number, combat.current_turn_index))


@pytest.mark.parametrize('previous', [3, 5, 20])
@pytest.mark.parametrize('replace', [False, True])
@pytest.mark.parametrize('route', ['direct', 'confirm'])
async def test_paid_pool_decision_and_both_receipts_preserve_single_cost_and_public_snapshot(
        client, db_session, spell_battle, previous, replace, route):
    session, caster, combat, headers, _ = spell_battle
    offered, endpoint, cast_request, old = await agathys_offer(
        client, db_session, spell_battle, previous=previous, route=route)
    answer = _choice(offered, caster, combat, replace=replace)
    url = f'/game/combat/{session.id}'
    _public(offered.json())
    before_get = await _saved(db_session, session, caster, combat)
    snapshot_response = await client.get(url, headers=headers)
    assert snapshot_response.status_code == 200, snapshot_response.text
    snapshot = snapshot_response.json()
    assert snapshot['reaction_pending']
    assert snapshot['turn_states'][caster.id]['pending_temporary_hp_choice']['pending_reaction_id'] == answer['pending_reaction_id']
    _public(snapshot)
    assert await _saved(db_session, session, caster, combat) == before_get
    pending_replay = await client.post(url + endpoint, headers=headers, json=cast_request)
    assert pending_replay.status_code == 200, pending_replay.text
    assert pending_replay.json()['reaction_prompt']['pending_reaction_id'] == answer['pending_reaction_id']
    _public(pending_replay.json())
    assert await _saved(db_session, session, caster, combat) == before_get

    resolved = await client.post(url + '/reaction', headers=headers, json=answer)
    assert resolved.status_code == 200, resolved.text
    _public(resolved.json())
    final = await _saved(db_session, session, caster, combat)
    assert caster.spell_slots == {'1st': 2}
    assert combat.turn_states[caster.id]['reaction_used'] is True
    assert combat.turn_states[caster.id]['action_used'] is True
    assert not combat.turn_states[caster.id].get('pending_temporary_hp_choice')
    assert not combat.turn_states[caster.id].get('pending_temporary_hp_resolution')
    assert not combat.turn_states[caster.id].get('pending_spell')
    if replace:
        assert caster.class_resources['temporary_hp'] == 5
        assert caster.class_resources['temporary_hp_source'] == 'armor_of_agathys'
        assert caster.class_resources['armor_of_agathys_active'] is True
        assert caster.class_resources['armor_of_agathys_damage'] == 5
        assert caster.class_resources['armor_of_agathys_spell_level'] == 1
        assert 'armor_of_agathys' in caster.conditions
        assert caster.condition_durations['armor_of_agathys'] == 600
    else:
        assert (caster.class_resources, caster.conditions, caster.condition_durations) == old
    repeated = await client.post(url + '/reaction', headers=headers, json=answer)
    assert repeated.status_code == 200, repeated.text
    assert repeated.json() == resolved.json()
    original = await client.post(url + endpoint, headers=headers, json=cast_request)
    assert original.status_code == 200, original.text
    assert original.json().get('reaction_prompt') is None
    assert original.json().get('action') != 'reaction_prompt'
    assert original.json()['target_state']['temporary_hp_after'] == (5 if replace else previous)
    _public(original.json())
    assert await _saved(db_session, session, caster, combat) == final


@pytest.mark.parametrize('route', ['direct', 'confirm'])
@pytest.mark.parametrize('ai', [False, True])
async def test_current_controller_is_checked_before_original_and_choice_receipt_replay(
        client, db_session, spell_battle, route, ai):
    session, caster, combat, host_headers, _ = spell_battle
    offered, endpoint, cast_request, _ = await agathys_offer(
        client, db_session, spell_battle, previous=20, route=route)
    answer = _choice(offered, caster, combat)
    # Control APIs acquire the lock and reload the committed session first.
    # Match that boundary; the fixture session predates the HTTP cast receipt.
    await db_session.refresh(session)
    guest = User(id=str(uuid4()), username=f'agathys-recipient-{uuid4().hex[:8]}', password_hash='unused')
    db_session.add(guest)
    await db_session.flush()
    session.is_multiplayer, session.host_user_id = True, session.user_id
    db_session.add_all([
        SessionMember(session_id=session.id, user_id=session.user_id, role='host'),
        SessionMember(session_id=session.id, user_id=guest.id, character_id=caster.id, role='player'),
    ])
    set_character_control(session, caster, user_id=guest.id)
    await db_session.commit()
    guest_headers = {'Authorization': f'Bearer {create_token(guest.id, guest.username)}'}
    owner_headers, old_headers = guest_headers, host_headers
    if ai:
        set_character_control(session, caster, user_id=None)
        await db_session.commit()
        owner_headers, old_headers = host_headers, guest_headers
    url = f'/game/combat/{session.id}'
    hidden = await client.get(url, headers=old_headers)
    assert hidden.status_code == 200, hidden.text
    assert 'pending_temporary_hp_choice' not in hidden.json()['turn_states'][caster.id]
    _public(hidden.json())
    for path, request in [(endpoint, cast_request), ('/reaction', answer)]:
        rejected = await client.post(url + path, headers=old_headers, json=request)
        assert rejected.status_code == 403, rejected.text
    owned = await client.get(url, headers=owner_headers)
    assert owned.status_code == 200, owned.text
    assert owned.json()['turn_states'][caster.id]['pending_temporary_hp_choice']['pending_reaction_id'] == answer['pending_reaction_id']
    final = await client.post(url + '/reaction', headers=owner_headers, json=answer)
    assert final.status_code == 200, final.text
    for path, request in [(endpoint, cast_request), ('/reaction', answer)]:
        assert (await client.post(url + path, headers=old_headers, json=request)).status_code == 403
        replay = await client.post(url + path, headers=owner_headers, json=request)
        assert replay.status_code == 200, replay.text
        _public(replay.json())
    await db_session.refresh(caster)
    assert caster.spell_slots == {'1st': 2} and caster.class_resources['temporary_hp'] == 5


@pytest.mark.parametrize('route', ['direct', 'confirm'])
@pytest.mark.parametrize('changed', ['damage', 'spell_level', 'duration'])
async def test_same_hp_new_source_effect_rejects_replace_then_allows_keep(
        client, db_session, spell_battle, route, changed):
    session, caster, combat, headers, _ = spell_battle
    offered, _endpoint, _cast_request, _ = await agathys_offer(
        client, db_session, spell_battle, previous=5, route=route)
    answer = _choice(offered, caster, combat)
    await db_session.refresh(caster)
    if changed == 'duration':
        caster.condition_durations = {**caster.condition_durations, 'armor_of_agathys': 6}
    else:
        key = 'armor_of_agathys_damage' if changed == 'damage' else 'armor_of_agathys_spell_level'
        caster.class_resources = {**caster.class_resources, key: 20 if changed == 'damage' else 4}
    await db_session.commit()
    changed_pool = deepcopy((caster.class_resources, caster.conditions, caster.condition_durations))
    url = f'/game/combat/{session.id}/reaction'
    rejected = await client.post(url, headers=headers, json=answer)
    assert rejected.status_code == 409, rejected.text
    await db_session.refresh(caster)
    await db_session.refresh(combat)
    assert (caster.class_resources, caster.conditions, caster.condition_durations) == changed_pool
    assert combat.turn_states[caster.id]['pending_temporary_hp_choice']['pending_reaction_id'] == answer['pending_reaction_id']
    kept = await client.post(url, headers=headers, json={**answer, 'reaction_type': 'decline'})
    assert kept.status_code == 200, kept.text
    await db_session.refresh(caster)
    assert (caster.class_resources, caster.conditions, caster.condition_durations) == changed_pool
    assert caster.spell_slots == {'1st': 2}


@pytest.mark.parametrize('route', ['direct', 'confirm'])
@pytest.mark.parametrize('after', [False, True])
async def test_choice_commit_fault_recovers_original_cast_and_pool_once(
        client, db_session, spell_battle, monkeypatch, route, after):
    from services import state_revision_service as revisions
    session, caster, combat, headers, _ = spell_battle
    offered, endpoint, cast_request, _ = await agathys_offer(
        client, db_session, spell_battle, previous=20, route=route)
    answer = _choice(offered, caster, combat)
    original = revisions.commit_revisioned

    async def fault(db, session, **kwargs):
        if after:
            await original(db, session, **kwargs)
        raise RuntimeError('agathys choice commit fault')

    monkeypatch.setattr(revisions, 'commit_revisioned', fault)
    url = f'/game/combat/{session.id}'
    with pytest.raises(RuntimeError, match='agathys choice commit fault'):
        await client.post(url + '/reaction', headers=headers, json=answer)
    monkeypatch.setattr(revisions, 'commit_revisioned', original)
    await db_session.refresh(caster)
    await db_session.refresh(combat)
    assert caster.spell_slots == {'1st': 2}
    assert caster.class_resources['temporary_hp'] == (5 if after else 20)
    assert bool(combat.turn_states[caster.id].get('pending_temporary_hp_choice')) is (not after)
    resumed = await client.post(url + '/reaction', headers=headers, json=answer)
    assert resumed.status_code == 200, resumed.text
    before_replay = await _saved(db_session, session, caster, combat)
    assert (await client.post(url + '/reaction', headers=headers, json=answer)).json() == resumed.json()
    original_cast = await client.post(url + endpoint, headers=headers, json=cast_request)
    assert original_cast.status_code == 200, original_cast.text
    assert original_cast.json().get('reaction_prompt') is None
    assert original_cast.json()['target_state']['temporary_hp_after'] == 5
    _public(original_cast.json())
    assert await _saved(db_session, session, caster, combat) == before_replay
