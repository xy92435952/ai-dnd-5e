"""A rest must not erase source ownership before later casters end their spells."""
from copy import deepcopy
import asyncio
from uuid import uuid4

import pytest

from services.combat_concentration_effect_service import set_concentration_with_cleanup, track_concentration_condition
from services.concentration_identity_service import INSTANCE_KEY
from services.gameplay_domain import read_gameplay_state, write_gameplay_state
from tests.integration.test_know_your_enemy import observer  # noqa: F401
from tests.integration.test_long_casting_clock import companion

pytestmark = pytest.mark.integration


async def setup(db, fixture, *, caster_first=False, outside_source=False):
    actor, session, headers = fixture
    peer = await companion(db, session, actor)
    caster, target = (actor, peer) if caster_first else (peer, actor)
    await set_concentration_with_cleanup(db, session, caster, 'Web')
    target.conditions = ['restrained']
    # A legacy source without a numeric duration is ended by its caster, not
    # guessed from the catalog or cleared by a recipient's rest resource reset.
    track_concentration_condition(target, 'restrained', caster_id=caster.id,
        spell_name='Web', condition_preexisting=False)
    if outside_source:
        track_concentration_condition(target, 'restrained', caster_id='external-source',
            spell_name='persistent-source-probe', source_type='spell', condition_preexisting=True)
    await db.commit()
    return caster, target, peer


@pytest.mark.parametrize('caster_first', [False, True])
async def test_long_rest_ends_linked_effects_independently_of_party_order(client, db_session, observer, caster_first):
    actor, session, headers = observer
    caster, target, peer = await setup(db_session, observer, caster_first=caster_first)
    before_identity = caster.class_resources[INSTANCE_KEY]['id']
    done = await client.post(f'/game/sessions/{session.id}/rest', headers=headers,
        json={'request_id': str(uuid4())})
    assert done.status_code == 200 and done.json()['status'] == 'completed', done.text
    for entity in (caster, target, session): await db_session.refresh(entity)
    assert caster.concentration is None and 'restrained' not in target.conditions
    assert not target.class_resources.get('condition_sources')
    assert caster.class_resources[INSTANCE_KEY]['id'] != before_identity
    assert caster.class_resources[INSTANCE_KEY]['spell_name'] is None
    assert read_gameplay_state(session).world.clock.elapsed_minutes == 480


@pytest.mark.parametrize('caster_first', [False, True])
async def test_rest_preserves_other_sources_so_they_can_end_later(client, db_session, observer, caster_first):
    actor, session, headers = observer
    caster, target, peer = await setup(db_session, observer, caster_first=caster_first, outside_source=True)
    request = {'request_id': str(uuid4())}
    url = f'/game/sessions/{session.id}/rest'
    done = await client.post(url, headers=headers, json=request)
    assert done.status_code == 200, done.text
    for entity in (caster, target, session): await db_session.refresh(entity)
    assert target.conditions == ['restrained'] and caster.concentration is None
    sources = target.class_resources['condition_sources']['restrained']
    assert [row['caster_id'] for row in sources] == ['external-source']
    # The remaining source must retain removal ownership, not become permanent.
    from services.combat_concentration_effect_service import clear_concentration_sources_from_target
    assert clear_concentration_sources_from_target(target, caster_id='external-source',
        spell_name='persistent-source-probe', source_type='spell') == ['restrained']
    await db_session.commit()
    saved = deepcopy(session.game_state)
    replay = await client.post(url, headers=headers, json=request)
    assert replay.status_code == 200 and replay.json() == done.json()
    await db_session.refresh(target); await db_session.refresh(session)
    assert not target.conditions and session.game_state == saved


async def test_all_casters_close_before_rest_results_are_built(client, db_session, observer):
    actor, session, headers = observer
    caster, target, peer = await setup(db_session, observer)
    await set_concentration_with_cleanup(db_session, session, actor, 'Web')
    peer.conditions = ['restrained']
    track_concentration_condition(peer, 'restrained', caster_id=actor.id,
        spell_name='Web', condition_preexisting=False)
    await db_session.commit()
    response = await client.post(f'/game/sessions/{session.id}/rest', headers=headers, json={'request_id': str(uuid4())})
    assert response.status_code == 200, response.text
    for character in (actor, peer):
        await db_session.refresh(character)
        assert character.concentration is None and not character.conditions
        row = next(row for row in response.json()['characters'] if row['character_id'] == character.id)
        assert row['conditions_removed'] == ['restrained']


@pytest.mark.parametrize('duration', [10, 6000])
async def test_remaining_timed_external_source_keeps_its_original_expiry(client, db_session, observer, duration):
    from services.character_rest_service import advance_character_time_in_session
    actor, session, headers = observer
    actor.conditions, actor.condition_durations = ['poisoned'], {'poisoned': duration}
    track_concentration_condition(actor, 'poisoned', caster_id='external-source',
        spell_name='timed-source-probe', source_type='spell', condition_preexisting=False)
    await db_session.commit()
    response = await client.post(f'/game/sessions/{session.id}/rest', headers=headers, json={'request_id': str(uuid4())})
    assert response.status_code == 200, response.text
    await db_session.refresh(actor)
    if duration > 4800:
        assert actor.conditions == ['poisoned'] and actor.condition_durations['poisoned'] == 1200
        assert actor.class_resources['condition_sources']['poisoned'][0]['caster_id'] == 'external-source'
        await advance_character_time_in_session(db_session, session, actor, 120)
    assert not actor.conditions and not actor.class_resources.get('condition_sources')


@pytest.mark.parametrize('interrupted', [False, True])
async def test_ineligible_or_interrupted_rest_does_not_reset_cast_sources(client, db_session, observer, interrupted):
    from schemas.gameplay import WorldEvent
    actor, session, headers = observer
    caster, target, peer = await setup(db_session, observer)
    before = deepcopy(caster.class_resources)
    state = read_gameplay_state(session)
    if interrupted:
        state.world.events['rest-interruption'] = WorldEvent(id='rest-interruption', due_minute=30,
            description='营地警报中止本次休息。', interrupts_rest=True)
    else:
        state.world.clock.last_long_rest_started[caster.id] = 0
    write_gameplay_state(session, state)
    await db_session.commit()
    response = await client.post(f'/game/sessions/{session.id}/rest', headers=headers, json={'request_id': str(uuid4())})
    assert response.status_code == 200, response.text
    for entity in (actor, caster, session): await db_session.refresh(entity)
    assert caster.concentration == 'Web' and caster.class_resources == before
    assert actor.conditions == ['restrained']
    assert actor.class_resources['condition_sources']['restrained'][0]['caster_id'] == caster.id
    assert response.json()['elapsed_minutes'] == (30 if interrupted else 480)


async def test_old_rest_replay_cannot_end_new_same_named_cast(client, db_session, observer):
    actor, session, headers = observer
    caster, target, peer = await setup(db_session, observer)
    body = {'request_id': str(uuid4())}
    url = f'/game/sessions/{session.id}/rest'
    first = await client.post(url, headers=headers, json=body)
    assert first.status_code == 200, first.text
    for entity in (caster, target, session): await db_session.refresh(entity)
    await set_concentration_with_cleanup(db_session, session, caster, 'Web')
    target.conditions = ['restrained']
    track_concentration_condition(target, 'restrained', caster_id=caster.id,
        spell_name='Web', condition_preexisting=False)
    await db_session.commit()
    saved = deepcopy((caster.class_resources, target.class_resources, session.game_state))
    replies = await asyncio.gather(*(client.post(url, headers=headers, json=body) for _ in range(2)))
    assert all(reply.status_code == 200 and reply.json() == first.json() for reply in replies)
    for entity in (caster, target, session): await db_session.refresh(entity)
    assert caster.concentration == 'Web' and target.conditions == ['restrained']
    assert (caster.class_resources, target.class_resources, session.game_state) == saved


@pytest.mark.parametrize('after', [False, True])
async def test_actual_commit_fault_keeps_rest_and_source_cleanup_atomic(client, db_session, observer, monkeypatch, after):
    from sqlalchemy.ext.asyncio import AsyncSession
    actor, session, headers = observer
    caster, target, peer = await setup(db_session, observer)
    initial = deepcopy((actor.class_resources, caster.class_resources, session.game_state))
    commit = AsyncSession.commit
    async def fail(db):
        if after: await commit(db)
        raise RuntimeError('rest source commit failure')
    monkeypatch.setattr(AsyncSession, 'commit', fail)
    body = {'request_id': str(uuid4())}
    url = f'/game/sessions/{session.id}/rest'
    with pytest.raises(RuntimeError, match='rest source commit failure'):
        await client.post(url, headers=headers, json=body)
    monkeypatch.setattr(AsyncSession, 'commit', commit)
    for entity in (actor, caster, session): await db_session.refresh(entity)
    if not after:
        assert (actor.class_resources, caster.class_resources, session.game_state) == initial
        assert caster.concentration == 'Web' and actor.conditions == ['restrained']
    else:
        assert caster.concentration is None and not actor.conditions
    done = await client.post(url, headers=headers, json=body)
    assert done.status_code == 200, done.text
    for entity in (actor, caster, session): await db_session.refresh(entity)
    assert caster.concentration is None and not actor.conditions
    assert read_gameplay_state(session).world.clock.elapsed_minutes == 480
    saved = deepcopy((actor.class_resources, caster.class_resources, session.game_state))
    replay = await client.post(url, headers=headers, json=body)
    assert replay.status_code == 200 and replay.json() == done.json()
    for entity in (actor, caster, session): await db_session.refresh(entity)
    assert (actor.class_resources, caster.class_resources, session.game_state) == saved


@pytest.mark.parametrize('decision', ['accept', 'cancel', 'handoff'])
async def test_party_consent_and_control_change_cannot_end_spells_early(client, db_session, observer, decision):
    from api.auth import create_token
    from models import SessionMember, User
    from services.character_control_service import set_character_control
    actor, session, headers = observer
    caster, target, peer = await setup(db_session, observer)
    guest = User(id=str(uuid4()), username='rest-source-guest', password_hash='unused')
    db_session.add_all([guest,
        SessionMember(session_id=session.id, user_id=session.user_id, character_id=actor.id, role='host'),
        SessionMember(session_id=session.id, user_id=guest.id, character_id=peer.id, role='player')])
    session.is_multiplayer, session.host_user_id = True, session.user_id
    peer.user_id, peer.is_player = guest.id, True
    set_character_control(session, peer, user_id=guest.id)
    await db_session.commit()
    guest_headers = {'Authorization': f'Bearer {create_token(guest.id, guest.username)}'}
    url = f'/game/sessions/{session.id}/rest'
    rest_id = str(uuid4())
    proposal = await client.post(url, headers=headers, json={'request_id': rest_id})
    assert proposal.status_code == 200 and proposal.json()['status'] == 'awaiting_consent', proposal.text
    for entity in (actor, caster, session): await db_session.refresh(entity)
    assert caster.concentration == 'Web' and actor.conditions == ['restrained']
    assert read_gameplay_state(session).world.clock.elapsed_minutes == 0
    if decision == 'handoff':
        changed = await client.post(f'/game/sessions/{session.id}/characters/{peer.id}/controller',
            headers=guest_headers, json={'kind': 'ai'})
        assert changed.status_code == 200, changed.text
    done = await client.post(url, headers=guest_headers,
        json={'proposal_id': rest_id, 'decision': 'cancel' if decision == 'cancel' else 'agree'})
    if decision == 'handoff':
        assert done.status_code == 403
        done = await client.post(url, headers=headers, json={'request_id': rest_id})
    assert done.status_code == 200, done.text
    for entity in (actor, caster, session): await db_session.refresh(entity)
    assert done.json()['status'] == ('completed' if decision == 'accept' else 'cancelled')
    assert caster.concentration == (None if decision == 'accept' else 'Web')
    assert actor.conditions == ([] if decision == 'accept' else ['restrained'])
    assert read_gameplay_state(session).world.clock.elapsed_minutes == (480 if decision == 'accept' else 0)
