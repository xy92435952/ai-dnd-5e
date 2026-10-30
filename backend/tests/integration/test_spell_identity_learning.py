from copy import deepcopy
from uuid import uuid4

import pytest
from fastapi import HTTPException

from models import Character, SessionMember
from schemas.gameplay import MilestoneDefinition, MilestoneRequirement, WorldFact
from services.gameplay_domain import read_gameplay_state, write_gameplay_state
from services.progression_service import evaluate_milestones
from services.spell_reference_service import RECORD_KEY, reference_identity
from tests.integration.test_third_caster_endpoints import created_knight  # noqa: F401

pytestmark = pytest.mark.integration


def sid(name):
    return reference_identity(name)['spell_id']


async def test_creation_by_identity_persists_canonical_names_and_original_slot(client, db_session, created_knight):
    _, headers, payload = created_knight
    body = {**payload, 'known_spells': [sid('Magic Missile'), 'Shield', 'Burning Hands'],
            'cantrips': [sid('Fire Bolt'), 'Mage Hand'], 'unrestricted_spells': [sid('Shield')]}
    response = await client.post('/characters/create', headers=headers, json=body)
    assert response.status_code == 200, response.text
    result = response.json()
    assert result['known_spells'] == payload['known_spells']
    assert result['class_resources'][RECORD_KEY]['unrestricted_spell_ids'] == [sid('Shield')]
    saved = await db_session.get(Character, result['id'])
    assert saved.class_resources[RECORD_KEY]['bindings']['魔法飞弹'] == sid('Magic Missile')
    before = deepcopy((saved.known_spells, saved.spell_slots, saved.class_resources))
    assert (await client.get(f'/characters/{saved.id}', headers=headers)).status_code == 200
    await db_session.refresh(saved)
    assert (saved.known_spells, saved.spell_slots, saved.class_resources) == before
    duplicate = await client.post('/characters/create', headers=headers,
        json={**body, 'known_spells': ['Shield', sid('Shield'), 'Magic Missile']})
    assert duplicate.status_code == 400 and 'Duplicate' in duplicate.text


@pytest.mark.parametrize('multiplayer', [False, True])
@pytest.mark.parametrize('fault', ['before_commit', 'after_commit'])
async def test_identity_learning_commit_recovery_and_current_controller(client, db_session, created_knight,
        sample_session, sample_user, monkeypatch, multiplayer, fault):
    from api import character_progression
    from services.character_control_service import set_character_control
    from tests.integration.test_access_boundaries import _register, _h
    hero, headers, _ = created_knight
    # Genuine old-name save with no identity sidecar. Never rewrite display
    # labels merely because a new request uses IDs.
    hero.known_spells = ['Magic Missile', 'Shield', 'Burning Hands']
    hero.class_resources = {'third_caster_unrestricted_spells': ['Shield'], 'second_wind_used': True}
    hero.spell_slots = {'1st': 0}
    hero.session_id = sample_session.id
    sample_session.player_character_id = hero.id
    if multiplayer:
        sample_session.is_multiplayer = True
        sample_session.host_user_id = sample_user.id
        db_session.add(SessionMember(session_id=sample_session.id, user_id=sample_user.id, character_id=hero.id, role='host'))
    state = read_gameplay_state(sample_session)
    state.progression.milestones['id-test'] = MilestoneDefinition(id='id-test', title='Test', target_level=4,
        requirements=[MilestoneRequirement(kind='fact', subject_id='ready')])
    state.world.facts['ready'] = WorldFact(id='ready', subject_id='test', text='Ready')
    write_gameplay_state(sample_session, state)
    evaluate_milestones(sample_session, [hero])
    await db_session.commit()
    before = deepcopy((hero.level, hero.hp_current, hero.spell_slots, hero.class_resources, hero.known_spells))
    assert (await client.get(f'/characters/{hero.id}', headers=headers)).status_code == 200
    await db_session.refresh(hero)
    assert (hero.level, hero.hp_current, hero.spell_slots, hero.class_resources, hero.known_spells) == before
    body = {'request_id': str(uuid4()), 'expected_level': 3, 'learned_spells': [sid('Mage Armor')],
            'spell_replacements': [{'old_spell': sid('Shield'), 'new_spell': sid('Sleep')}]}
    original_commit = character_progression.commit_revisioned
    async def failed_commit(db, *args, **kwargs):
        if fault == 'after_commit':
            await original_commit(db, *args, **kwargs)
        else:
            await db.rollback()
        raise HTTPException(503, 'Synthetic response loss')
    monkeypatch.setattr(character_progression, 'commit_revisioned', failed_commit)
    url = f'/characters/{hero.id}/level-up'
    failed = await client.post(url, headers=headers, json=body)
    assert failed.status_code == 503, failed.text
    monkeypatch.setattr(character_progression, 'commit_revisioned', original_commit)
    await db_session.refresh(hero)
    await db_session.refresh(sample_session)
    if fault == 'before_commit':
        assert (hero.level, hero.hp_current, hero.spell_slots, hero.class_resources, hero.known_spells) == before
        assert body['request_id'] not in read_gameplay_state(sample_session).progression.level_up_results
    else:
        assert hero.level == 4 and hero.spell_slots == {'1st': 1}
    if multiplayer:
        guest = await _register(client, 'identity_controller')
        db_session.add(SessionMember(session_id=sample_session.id, user_id=guest['user_id'], role='player'))
        set_character_control(sample_session, hero, user_id=guest['user_id'])
        await db_session.commit()
        denied = await client.post(url, headers=headers, json=body)
        assert denied.status_code == 403
        headers = _h(guest['token'])
    recovered = await client.post(url, headers=headers, json=body)
    assert recovered.status_code == 200, recovered.text
    replay = await client.post(url, headers=headers, json=body)
    assert replay.status_code == 200 and replay.json() == recovered.json()
    # Same identity but different original request text remains a conflict;
    # normalizing the command before fingerprinting would break old receipts.
    conflict = await client.post(url, headers=headers, json={**body, 'learned_spells': ['Mage Armor']})
    assert conflict.status_code == 409
    await db_session.refresh(hero)
    await db_session.refresh(sample_session)
    assert hero.level == 4 and hero.spell_slots == {'1st': 1}
    assert hero.known_spells == ['Magic Missile', '睡眠', 'Burning Hands', '魔法护甲']
    assert hero.class_resources['second_wind_used'] is True
    assert hero.class_resources[RECORD_KEY]['unrestricted_spell_ids'] == [sid('Sleep')]
    cache = read_gameplay_state(sample_session).progression.level_up_results[body['request_id']]
    assert cache['payload']['learned_spells'] == [sid('Mage Armor')]
