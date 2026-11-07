"""Rest receipts expose resource results without private effect identities."""
from copy import deepcopy
from uuid import uuid4

import pytest

from services.combat_spell_effect_service import _apply_condition_to_character
from services.concentration_identity_service import INSTANCE_KEY
from services.gameplay_domain import read_gameplay_state, write_gameplay_state
from tests.integration.test_rest_recovery import post_rest
from tests.integration.test_character_controllers import room  # noqa: F401

pytestmark = pytest.mark.integration


def seed_source(actor):
    _apply_condition_to_character(actor, 'blessed', 700, caster_id='private-rest-caster',
        spell_name='Bless', spell_level=1, is_concentration=True)
    actor.class_resources = {**actor.class_resources, 'second_wind_used': True,
        INSTANCE_KEY: {'id': 'private-rest-concentration', 'spell_name': None}}


def assert_public(response):
    assert response.status_code == 200, response.text
    for key in ('condition_sources', 'condition_clock', INSTANCE_KEY,
                '_condition_time_bookmarks', 'private-rest-caster', 'private-rest-concentration'):
        assert key not in response.text
    for actor in response.json()['characters']:
        assert actor['class_resources']['second_wind_used'] is False


async def test_short_rest_and_replay_keep_source_identity_private(
        client, db_session, sample_session, sample_character, sample_user):
    seed_source(sample_character)
    await db_session.commit()
    body = {'request_id': str(uuid4())}
    first = await post_rest(client, sample_session, sample_user, body)
    assert_public(first)
    await db_session.refresh(sample_character)
    await db_session.refresh(sample_session)
    assert sample_character.condition_durations['blessed']['duration_rounds'] == 100
    assert sample_character.class_resources['condition_sources']['blessed'][0]['caster_id'] == 'private-rest-caster'
    assert sample_character.class_resources[INSTANCE_KEY]['id'] == 'private-rest-concentration'
    stored = read_gameplay_state(sample_session).rests.results[body['request_id']]
    assert 'condition_sources' not in stored['characters'][0]['class_resources']
    saved = deepcopy((sample_character.class_resources, sample_character.condition_durations,
        sample_session.game_state, sample_session.session_revision))
    replay = await post_rest(client, sample_session, sample_user, body)
    assert_public(replay)
    assert replay.json() == first.json()
    await db_session.refresh(sample_character)
    await db_session.refresh(sample_session)
    assert saved == (sample_character.class_resources, sample_character.condition_durations,
        sample_session.game_state, sample_session.session_revision)


async def test_legacy_rest_replay_projects_saved_result_without_mutating_it(
        client, db_session, sample_session, sample_character, sample_user):
    body = {'request_id': str(uuid4())}
    first = await post_rest(client, sample_session, sample_user, body)
    assert first.status_code == 200, first.text
    await db_session.refresh(sample_character)
    await db_session.refresh(sample_session)
    # Reproduce a receipt saved by the old short-rest response before filtering.
    state = read_gameplay_state(sample_session)
    resources = state.rests.results[body['request_id']]['characters'][0]['class_resources']
    resources.update(condition_sources={'blessed': [{'caster_id': 'private-rest-caster',
        'condition_clock': {'version': 1, 'remaining_rounds': 100}}]},
        _concentration_instance={'id': 'private-rest-concentration', 'spell_name': None},
        _condition_time_bookmarks={'old-world-period': 600})
    write_gameplay_state(sample_session, state)
    sample_character.class_resources = {**sample_character.class_resources, 'second_wind_used': True}
    await db_session.commit()
    saved = deepcopy((sample_session.game_state, sample_session.session_revision,
        sample_character.class_resources, sample_character.hp_current))
    replay = await post_rest(client, sample_session, sample_user, body)
    assert_public(replay)
    assert replay.json() == first.json()
    await db_session.refresh(sample_session)
    await db_session.refresh(sample_character)
    assert saved == (sample_session.game_state, sample_session.session_revision,
        sample_character.class_resources, sample_character.hp_current)


async def test_party_rest_projects_each_character_for_both_original_requesters(client, db_session, room):
    session, host, host_actor, guest, guest_actor, *_ = room
    for actor in (host_actor, guest_actor):
        seed_source(actor)
    await db_session.commit()
    guest_body = {'request_id': str(uuid4())}
    pending = await post_rest(client, session, guest, guest_body)
    assert pending.status_code == 200 and pending.json()['status'] == 'awaiting_consent', pending.text
    host_body = {'request_id': str(uuid4()), 'proposal_id': guest_body['request_id'], 'decision': 'agree'}
    done = await post_rest(client, session, host, host_body)
    assert_public(done)
    assert {row['character_id'] for row in done.json()['characters']} == {host_actor.id, guest_actor.id}
    for user, body in ((host, host_body), (guest, guest_body)):
        replay = await post_rest(client, session, user, body)
        assert_public(replay)
        assert replay.json() == done.json()
