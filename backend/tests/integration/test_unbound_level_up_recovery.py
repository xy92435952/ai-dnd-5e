"""Unbound advancement commits its response and character mutation atomically."""
import asyncio
from copy import deepcopy
from uuid import uuid4

from fastapi import HTTPException
import pytest

from services.spell_reference_service import reference_identity
from tests.integration.test_third_caster_endpoints import created_knight  # noqa: F401

pytestmark = pytest.mark.integration


def request():
    sid = lambda name: reference_identity(name)['spell_id']
    return {'request_id': str(uuid4()), 'expected_level': 3,
        'learned_spells': [sid('Mage Armor')], 'ability_score_increases': {'int': 2},
        'spell_replacements': [{'old_spell': '护盾', 'new_spell': sid('Sleep')}]}


@pytest.mark.parametrize('fault', ['before_commit', 'after_commit'])
async def test_unbound_upgrade_recovers_original_choice_after_response_loss(client, db_session,
        created_knight, monkeypatch, fault):
    from api import character_progression as endpoint
    from services.spell_service import SPELL_REGISTRY
    hero, headers, _ = created_knight
    starting_int = hero.ability_scores['int']
    hero.spell_slots = {'1st': 0}
    hero.class_resources = {**hero.class_resources, 'second_wind_used': True}
    await db_session.commit()
    body = request()
    url = f'/characters/{hero.id}/level-up'
    original = endpoint.commit_character_changes
    async def lost(db):
        if fault == 'after_commit':
            await original(db)
        else:
            await db.rollback()
        raise HTTPException(503, 'Synthetic upgrade response loss')
    monkeypatch.setattr(endpoint, 'commit_character_changes', lost)
    failed = await client.post(url, headers=headers, json=body)
    assert failed.status_code == 503
    monkeypatch.setattr(endpoint, 'commit_character_changes', original)
    await db_session.refresh(hero)
    assert hero.level == (4 if fault == 'after_commit' else 3)
    assert bool(hero.level_up_receipts) == (fault == 'after_commit')
    if fault == 'after_commit':
        monkeypatch.delitem(SPELL_REGISTRY, '睡眠')
        saved_response = deepcopy(hero.level_up_receipts['entries'][body['request_id']]['response'])
    a, b = await asyncio.gather(*(client.post(url, headers=headers, json=body) for _ in range(2)))
    assert a.status_code == b.status_code == 200, (a.text, b.text)
    assert a.json() == b.json()
    if fault == 'after_commit':
        assert a.json() == saved_response
    await db_session.refresh(hero)
    assert hero.level == 4 and hero.spell_slots == {'1st': 1}
    assert hero.class_resources['second_wind_used']
    assert hero.ability_scores['int'] == starting_int + 2
    assert len(hero.level_up_receipts['entries']) == 1
    assert 'level_up_receipts' not in a.text
    assert 'level_up_receipts' not in (await client.get(f'/characters/{hero.id}', headers=headers)).text
    conflict = await client.post(url, headers=headers, json={**body, 'learned_spells': ['Mage Armor']})
    assert conflict.status_code == 409


async def test_unbound_receipt_remains_private_and_replayable_after_campaign_binding(client, db_session,
        created_knight, sample_session):
    hero, headers, _ = created_knight
    body = request()
    url = f'/characters/{hero.id}/level-up'
    result = await client.post(url, headers=headers, json=body)
    assert result.status_code == 200, result.text
    await db_session.refresh(hero)
    hero.session_id = sample_session.id
    sample_session.player_character_id = hero.id
    sample_session.combat_active = True
    await db_session.commit()
    replay = await client.post(url, headers=headers, json=body)
    assert replay.status_code == 200 and replay.json() == result.json(), replay.text
    snapshot = await client.get(f'/characters/{hero.id}', headers=headers)
    assert snapshot.json()['session_id'] == sample_session.id
    assert 'level_up_receipts' not in snapshot.text
    await db_session.refresh(hero)
    assert hero.level == 4


@pytest.mark.parametrize('missing', ['request_id', 'expected_level'])
async def test_unbound_upgrade_requires_retry_identity_and_observed_level(client, db_session,
        created_knight, missing):
    hero, headers, _ = created_knight
    body = request()
    del body[missing]
    result = await client.post(f'/characters/{hero.id}/level-up', headers=headers, json=body)
    assert result.status_code == 400
    await db_session.refresh(hero)
    assert hero.level == 3 and hero.level_up_receipts is None


async def test_receipt_does_not_authorize_another_user_or_another_level(client, db_session,
        created_knight):
    from tests.integration.test_access_boundaries import _register, _h
    hero, headers, _ = created_knight
    body = request()
    url = f'/characters/{hero.id}/level-up'
    result = await client.post(url, headers=headers, json=body)
    assert result.status_code == 200, result.text
    outsider = await _register(client, 'upgrade-outsider')
    denied = await client.post(url, headers=_h(outsider['token']), json=body)
    assert denied.status_code == 403
    stale = await client.post(url, headers=headers, json={**body, 'request_id': str(uuid4())})
    assert stale.status_code == 409
    await db_session.refresh(hero)
    assert hero.level == 4 and len(hero.level_up_receipts['entries']) == 1


@pytest.mark.parametrize('record', [{'version': 9, 'entries': {}}, {'version': 1, 'entries': []}, {'version': 1, 'entries': {'corrupt': None}}])
async def test_corrupt_receipts_do_not_silently_upgrade(client, db_session, created_knight, record):
    hero, headers, _ = created_knight
    hero.level_up_receipts = record
    await db_session.commit()
    resources = deepcopy(hero.class_resources)
    result = await client.post(f'/characters/{hero.id}/level-up', headers=headers, json={**request(), 'request_id': 'corrupt'})
    assert result.status_code == 409
    await db_session.refresh(hero)
    assert hero.level == 3 and hero.class_resources == resources and hero.level_up_receipts == record
