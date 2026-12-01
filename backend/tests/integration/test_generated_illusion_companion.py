"""Native party generation persists the same Illusion grant in both entry points."""
from unittest.mock import AsyncMock

import pytest
from sqlalchemy import select

from models import Character, SessionMember
from services.cantrip_source_service import source_options
from services.improved_minor_illusion_learning_service import KEY, SOURCE_ID, learned
from services.langgraph_client import langgraph_client
from services.spell_reference_service import SpellReferenceIndex, reference_identity
from services.spell_source_policy_service import effective_spell_sources
from tests.integration.test_third_caster_endpoints import created_knight  # noqa: F401


pytestmark = pytest.mark.integration


@pytest.mark.parametrize('room', [False, True])
async def test_generated_party_grants_one_unspent_illusion_cantrip(
        client, db_session, sample_user, sample_module, created_knight, monkeypatch, room):
    hero, headers, _ = created_knight
    if room:
        opened = await client.post('/game/rooms/create', headers=headers,
            json={'module_id': sample_module.id, 'rules': {'spell_sources': {'allowed_books': ['PHB2014']}}})
        assert opened.status_code == 200, opened.text
        identity = opened.json()['session_id']
        member = await db_session.scalar(select(SessionMember).where(
            SessionMember.session_id == identity, SessionMember.user_id == sample_user.id))
        hero.session_id = identity
        member.character_id = hero.id
        await db_session.commit()
        route, payload = f'/game/rooms/{identity}/fill-ai', None
    else:
        route, payload = '/characters/generate-party', {
            'module_id': sample_module.id, 'player_character_id': hero.id, 'party_size': 4}
    auto_names = ['Mage Hand', 'Fire Bolt']
    known_names = ['Minor Illusion', 'Acid Splash', 'Fire Bolt']
    generator = AsyncMock(return_value=[
        {'name': '尚未学幻象', 'class': 'Wizard', 'subclass': 'Illusion', 'level': 2, 'cantrips': auto_names},
        {'name': '已学幻象', 'class': 'Wizard', 'subclass': 'Illusion', 'level': 2, 'cantrips': known_names,
            'illusion_cantrip': 'Eldritch Blast'},
        {'name': '未达等级', 'class': 'Wizard', 'subclass': 'Illusion', 'level': 1, 'cantrips': ['Mage Hand']},
    ])
    monkeypatch.setattr(langgraph_client, 'generate_party', generator)
    response = await client.post(route, headers=headers, json=payload)
    assert response.status_code == 200, response.text
    result = response.json()
    companions = {row['name']: await db_session.get(Character, row['id']) for row in result['companions']}
    assert set(companions) == {'尚未学幻象', '已学幻象', '未达等级'}
    index = SpellReferenceIndex()
    automatic = companions['尚未学幻象']
    chosen = companions['已学幻象']
    assert learned(automatic) == {'name': index.canonical('Minor Illusion'),
        'spell_id': index.identity_id('Minor Illusion'), 'selection': 'automatic'}
    replacement = learned(chosen)
    assert replacement['selection'] == 'replacement'
    assert replacement['spell_id'] not in {index.identity_id(name) for name in [*known_names, 'Eldritch Blast']}
    assert index.catalog[replacement['name']]['level'] == 0 and 'Wizard' in index.catalog[replacement['name']]['classes']
    if room:
        assert effective_spell_sources(character=chosen).allowed_books == ['PHB2014']
        assert 'PHB2014' in reference_identity(replacement['spell_id'])['books']
    for actor, originals in [(automatic, auto_names), (chosen, known_names)]:
        assert actor.cantrips == index.choices(originals)
        assert source_options(actor, learned(actor)['name'])[0]['id'] == SOURCE_ID
    assert KEY not in companions['未达等级'].class_resources
