from tests.level_up_helpers import level_up_intent
from copy import deepcopy
from uuid import uuid4

import pytest
from api.auth import create_token
from models import Character, Session, SessionMember
from schemas.gameplay import MilestoneDefinition, MilestoneRequirement, WorldFact
from schemas.spell_sources import SpellSourcePolicy
from services.gameplay_domain import read_gameplay_state, write_gameplay_state
from services.progression_service import evaluate_milestones
from services.spell_service import SPELL_REGISTRY
from tests.integration.test_third_caster_endpoints import created_knight  # noqa: F401

pytestmark = pytest.mark.integration
PHB = {'allowed_books': ['PHB2014']}


def spell(english):
    return next(key for key, value in SPELL_REGISTRY.items() if value.get('name_en') == english)


@pytest.mark.parametrize('selection', ['spell', 'cantrip', 'feat'])
async def test_new_character_cannot_bypass_source_policy(client, db_session, created_knight, selection):
    _, headers, payload = created_knight
    body = {**payload, 'spell_sources': PHB}
    if selection == 'spell':
        body['known_spells'] = ['魔法飞弹', '护盾', spell('Absorb Elements')]
    elif selection == 'cantrip':
        body['cantrips'] = [spell('Toll the Dead'), '法师之手']
    else:
        body.update(level=4, known_spells=[*payload['known_spells'], '魔法护甲'], feats=[{
            'name': 'Magic Initiate', 'spellcasting_class': 'Wizard',
            'cantrips': ['火焰射线', '法师之手'], 'spell': spell('Absorb Elements')}])
    response = await client.post('/characters/create', headers=headers, json=body)
    assert response.status_code == 400 and '未启用' in response.text, response.text


async def test_room_policy_is_authoritative_for_member_creation(client, db_session, created_knight, sample_user, sample_module):
    _, headers, payload = created_knight
    room = await client.post('/game/rooms/create', headers=headers,
        json={'module_id': sample_module.id, 'rules': {'spell_sources': PHB}})
    assert room.status_code == 200, room.text
    room_id = room.json()['session_id']
    from tests.integration.test_access_boundaries import _register, _h
    guest = await _register(client, 'spell_source_guest')
    guest_headers = _h(guest['token'])
    assert (await client.get(f'/game/rooms/{room_id}/character-setup', headers=guest_headers)).status_code == 403
    joined = await client.post('/game/rooms/join', headers=guest_headers, json={'room_code': room.json()['room_code']})
    assert joined.status_code == 200
    headers = guest_headers
    setup = await client.get(f'/game/rooms/{room_id}/character-setup', headers=headers)
    assert setup.json()['rules']['spell_sources']['allowed_books'] == ['PHB2014']
    body = {**payload, 'room_session_id': room_id,
            'known_spells': ['魔法飞弹', '护盾', spell('Absorb Elements')]}
    forged = await client.post('/characters/create', headers=headers,
        json={**body, 'spell_sources': {'allowed_books': ['PHB2014', 'XGE']}})
    assert forged.status_code == 409
    assert (await client.post('/characters/create', headers=headers, json=body)).status_code == 400
    good = await client.post('/characters/create', headers=headers, json={**payload, 'room_session_id': room_id})
    assert good.status_code == 200, good.text
    assert good.json()['class_resources']['spell_source_policy']['allowed_books'] == ['PHB2014']


@pytest.mark.parametrize('multiplayer', [False, True])
async def test_bound_learning_old_spell_retention_and_replay(client, db_session, created_knight, sample_session, sample_user, multiplayer):
    hero, headers, _ = created_knight
    hero.session_id = sample_session.id
    hero.known_spells = ['魔法飞弹', '护盾', spell('Absorb Elements')]
    hero.spell_slots = {'1st': 0}
    sample_session.player_character_id = hero.id
    if multiplayer:
        sample_session.is_multiplayer = True
        sample_session.host_user_id = sample_user.id
        db_session.add(SessionMember(session_id=sample_session.id, user_id=sample_user.id, character_id=hero.id, role='host'))
    state = read_gameplay_state(sample_session)
    state.rules.spell_sources = SpellSourcePolicy(**PHB)
    state.progression.milestones['source-test'] = MilestoneDefinition(id='source-test', title='Test', target_level=4,
        requirements=[MilestoneRequirement(kind='fact', subject_id='source-ready')])
    state.world.facts['source-ready'] = WorldFact(id='source-ready', subject_id='test', text='Ready')
    write_gameplay_state(sample_session, state)
    evaluate_milestones(sample_session, [hero])
    await db_session.commit()
    before = deepcopy((hero.known_spells, hero.spell_slots, hero.class_resources))
    url = f'/characters/{hero.id}/level-up'
    body = {'expected_level': 3, 'request_id': str(uuid4()), 'learned_spells': ['魔法护甲']}
    invalid = await client.post(url, headers=headers, json=level_up_intent(hero, {**body, 'spell_sources': {'allowed_books': ['PHB2014', 'XGE']},
        'spell_replacements': [{'old_spell': '护盾', 'new_spell': spell('Shadow Blade')}]}))
    assert invalid.status_code == 400 and '未启用' in invalid.text, invalid.text
    await db_session.refresh(hero)
    assert hero.level == 3 and (hero.known_spells, hero.spell_slots, hero.class_resources) == before
    detail = await client.get(f'/characters/{hero.id}', headers=headers)
    assert detail.json()['spell_source_policy']['allowed_books'] == ['PHB2014']
    first = await client.post(url, headers=headers, json=level_up_intent(hero, body))
    assert first.status_code == 200, first.text
    assert first.json()['character']['spell_slots'] == {'1st': 1}
    assert spell('Absorb Elements') in first.json()['character']['known_spells']
    second = await client.post(url, headers=headers, json=level_up_intent(hero, body))
    assert second.status_code == 200 and second.json() == first.json()
    conflict = await client.post(url, headers=headers, json=level_up_intent(hero, {**body, 'learned_spells': [spell('Absorb Elements')]}))
    assert conflict.status_code == 409
    await db_session.refresh(hero)
    assert hero.class_resources['third_caster_unrestricted_spells'] == ['护盾']


async def test_new_solo_session_inherits_saved_character_policy_for_legacy_client(client, db_session, created_knight, sample_module):
    hero, headers, _ = created_knight
    hero.class_resources = {**hero.class_resources, 'spell_source_policy': SpellSourcePolicy(**PHB).model_dump()}
    await db_session.commit()
    response = await client.post('/game/sessions', headers=headers,
        json={'module_id': sample_module.id, 'player_character_id': hero.id, 'companion_ids': []})
    assert response.status_code == 200, response.text
    saved = await db_session.get(Session, response.json()['session_id'])
    assert read_gameplay_state(saved).rules.spell_sources.allowed_books == ['PHB2014']


async def test_generated_party_cannot_bypass_policy_or_save_a_partial_batch(client, db_session, created_knight, sample_module, monkeypatch):
    from unittest.mock import AsyncMock
    from sqlalchemy import select, func
    from services.langgraph_client import langgraph_client
    hero, headers, _ = created_knight
    hero.class_resources = {**hero.class_resources, 'spell_source_policy': SpellSourcePolicy(**PHB).model_dump()}
    await db_session.commit()
    before = await db_session.scalar(select(func.count()).select_from(Character))
    monkeypatch.setattr(langgraph_client, 'generate_party', AsyncMock(return_value=[
        {'name': 'Valid', 'class': 'Fighter'},
        {'name': 'Invalid', 'class': 'Wizard', 'known_spells': ['Absorb Elements']},
    ]))
    response = await client.post('/characters/generate-party', headers=headers,
        json={'module_id': sample_module.id, 'player_character_id': hero.id, 'party_size': 3})
    assert response.status_code == 422 and '重新生成' in response.text
    assert await db_session.scalar(select(func.count()).select_from(Character)) == before


async def test_legacy_cached_upgrade_is_not_revalidated_or_rewritten(client, db_session, created_knight, sample_session):
    hero, headers, _ = created_knight
    hero.session_id = sample_session.id
    sample_session.player_character_id = hero.id
    state = read_gameplay_state(sample_session)
    state.progression.milestones['legacy'] = MilestoneDefinition(id='legacy', title='Test', target_level=4,
        requirements=[MilestoneRequirement(kind='fact', subject_id='ready')])
    state.world.facts['ready'] = WorldFact(id='ready', subject_id='test', text='Ready')
    write_gameplay_state(sample_session, state)
    evaluate_milestones(sample_session, [hero])
    await db_session.commit()
    body = {'expected_level': 3, 'request_id': str(uuid4()), 'learned_spells': [spell('Absorb Elements')]}
    url = f'/characters/{hero.id}/level-up'
    first = await client.post(url, headers=headers, json=level_up_intent(hero, body))
    assert first.status_code == 200, first.text
    # Simulate a pre-policy receipt and a stricter imported campaign. Replaying a
    # completed request must return the original receipt before new eligibility.
    await db_session.refresh(hero)
    await db_session.refresh(sample_session)
    legacy = deepcopy(first.json())
    legacy['character'].pop('spell_source_policy')
    legacy['character']['class_resources'].pop('spell_source_policy')
    legacy['level_up_details']['class_resources'].pop('spell_source_policy')
    legacy['character']['class_resources'].pop('spell_identity_record', None)
    legacy['level_up_details']['class_resources'].pop('spell_identity_record', None)
    state = read_gameplay_state(sample_session)
    state.progression.level_up_results[body['request_id']]['response'] = legacy
    state.rules.spell_sources = SpellSourcePolicy(**PHB)
    write_gameplay_state(sample_session, state)
    await db_session.commit()
    before = deepcopy((hero.level, hero.hp_current, hero.spell_slots, hero.class_resources, sample_session.session_revision))
    replay = await client.post(url, headers=headers, json=level_up_intent(hero, body))
    assert replay.status_code == 200 and replay.json() == legacy, replay.text
    await db_session.refresh(hero)
    await db_session.refresh(sample_session)
    assert (hero.level, hero.hp_current, hero.spell_slots, hero.class_resources, sample_session.session_revision) == before
    assert read_gameplay_state(sample_session).progression.level_up_results[body['request_id']]['response'] == legacy


async def test_room_ai_rejects_entire_batch_before_save(client, db_session, created_knight, sample_module, sample_user, monkeypatch):
    from unittest.mock import AsyncMock
    from sqlalchemy import select, func
    from services.langgraph_client import langgraph_client
    hero, headers, _ = created_knight
    response = await client.post('/game/rooms/create', headers=headers,
        json={'module_id': sample_module.id, 'rules': {'spell_sources': PHB}})
    assert response.status_code == 200, response.text
    session_id = response.json()['session_id']
    member = await db_session.scalar(select(SessionMember).where(SessionMember.session_id == session_id,
        SessionMember.user_id == sample_user.id))
    hero.session_id = session_id
    member.character_id = hero.id
    await db_session.commit()
    before = await db_session.scalar(select(func.count()).select_from(Character))
    monkeypatch.setattr(langgraph_client, 'generate_party', AsyncMock(return_value=[
        {'name': 'Valid', 'class': 'Fighter'}, {'name': 'Invalid', 'class': 'Wizard', 'cantrips': ['Toll the Dead']},
    ]))
    failed = await client.post(f'/game/rooms/{session_id}/fill-ai', headers=headers)
    assert failed.status_code == 422 and '重新生成' in failed.text, failed.text
    assert await db_session.scalar(select(func.count()).select_from(Character)) == before
