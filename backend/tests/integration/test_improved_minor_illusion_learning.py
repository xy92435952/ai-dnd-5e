"""A subclass cantrip is learned once and reaches the native spell routes."""
from uuid import uuid4

import pytest

from models import Character
from services.cantrip_source_service import source_options
from services.improved_minor_illusion_learning_service import KEY, SOURCE_ID, learned
from services.spell_reference_service import SpellReferenceIndex, character_spell_names
from services.subclass_choice_service import preserve_learned_resources
from tests.integration.test_exploration_narrative_cantrips import cantrip_scene, endpoint, make_request  # noqa: F401
from tests.integration.test_third_caster_endpoints import created_knight  # noqa: F401

pytestmark = pytest.mark.integration


def wizard_payload(fixture, **changes):
    _, headers, base = fixture
    ordinary = ['Fire Bolt', 'Mage Hand', 'Prestidigitation']
    return headers, {**base, 'name': '幻术学徒', 'char_class': 'Wizard', 'subclass': 'Illusion',
        'level': 2, 'cantrips': ordinary,
        'known_spells': ['Magic Missile', 'Shield', 'Mage Armor', 'Sleep', 'Burning Hands', 'Disguise Self'],
        'fighting_style': None,
        'unrestricted_spells': [], **changes}


@pytest.mark.parametrize('known_via', [None, 'class', 'racial', 'feat'])
async def test_create_uses_a_separate_grant_and_recognizes_existing_minor_illusion(
        client, db_session, created_knight, known_via):
    headers, body = wizard_payload(created_knight)
    index = SpellReferenceIndex()
    if known_via == 'class':
        body['cantrips'][0] = index.identity_id('Minor Illusion')
    elif known_via == 'racial':
        body.update(race='Elf', racial_cantrip='Minor Illusion')
    elif known_via == 'feat':
        body['feats'] = [{'name': 'Magic Initiate', 'spellcasting_class': 'Wizard',
            'cantrips': ['Minor Illusion', 'Chill Touch'], 'spell': 'Magic Missile'}]
    if known_via is not None:
        missing = await client.post('/characters/create', headers=headers, json=body)
        assert missing.status_code == 400 and '另一项法师戏法' in missing.json()['detail'], missing.text
        copy = await client.post('/characters/create', headers=headers, json={**body, 'illusion_cantrip': 'Mage Hand'})
        assert copy.status_code == 400
        wrong_list = await client.post('/characters/create', headers=headers,
            json={**body, 'illusion_cantrip': 'Eldritch Blast'})
        assert wrong_list.status_code == 400
        blocked_book = await client.post('/characters/create', headers=headers,
            json={**body, 'illusion_cantrip': 'Toll the Dead', 'spell_sources': {'allowed_books': ['PHB2014']}})
        assert blocked_book.status_code == 400 and '未启用' in blocked_book.json()['detail']
        body['illusion_cantrip'] = index.identity_id('Mending')
    sent = await client.post('/characters/create', headers=headers, json=body)
    assert sent.status_code == 200, sent.text
    result = sent.json()
    character = await db_session.get(Character, result['id'])
    name_en = 'Mending' if known_via else 'Minor Illusion'
    name = index.canonical(name_en)
    assert index.choices(character.cantrips) == index.choices(body['cantrips'])
    assert result['cantrips_count'] == 3 and len(character.cantrips) == 3
    assert learned(character) == {'name': name, 'spell_id': index.identity_id(name),
        'selection': 'replacement' if known_via else 'automatic'}
    assert result['derived']['cantrip_casting'][name]['learning_source'] == SOURCE_ID
    assert name in character_spell_names(character, ('cantrips',))
    assert source_options(character, name)[0]['ability'] == 'int'
    assert preserve_learned_resources(character, {})[KEY] == character.class_resources[KEY]


@pytest.mark.parametrize('already_known', [False, True])
async def test_level_up_pays_ordinary_progression_once_and_keeps_original_receipt(
        client, db_session, created_knight, already_known):
    headers, body = wizard_payload(created_knight, level=1, subclass=None)
    if already_known:
        body['cantrips'][0] = 'Minor Illusion'
    made = await client.post('/characters/create', headers=headers, json=body)
    assert made.status_code == 200, made.text
    char = await db_session.get(Character, made.json()['id'])
    level_path = f'/characters/{char.id}/level-up'
    given = {'request_id': str(uuid4()), 'expected_level': 1, 'subclass_choice': 'Illusion'}
    if already_known:
        rejected = await client.post(level_path, headers=headers, json=given)
        assert rejected.status_code == 400
        await db_session.refresh(char)
        assert char.level == 1 and KEY not in char.class_resources
        given['illusion_cantrip'] = 'Mending'
    reply = await client.post(level_path, headers=headers, json=given)
    assert reply.status_code == 200, reply.text
    assert (await client.post(level_path, headers=headers, json=given)).json() == reply.json()
    altered = {**given, 'illusion_cantrip': 'Ray of Frost'}
    assert (await client.post(level_path, headers=headers, json=altered)).status_code == 409
    await db_session.refresh(char)
    prior = char.class_resources[KEY]
    assert char.level == 2 and len(char.cantrips) == 3
    later = await client.post(level_path, headers=headers, json={'request_id': str(uuid4()), 'expected_level': 2})
    assert later.status_code == 200, later.text
    await db_session.refresh(char)
    assert char.level == 3 and char.class_resources[KEY] == prior
    duplicate = {'request_id': str(uuid4()), 'expected_level': 3, 'ability_score_increases': {'int': 2},
        'learned_cantrips': [learned(char)['spell_id']]}
    assert (await client.post(level_path, headers=headers, json=duplicate)).status_code == 400
    await db_session.refresh(char)
    assert char.level == 3 and len(char.cantrips) == 3 and char.class_resources[KEY] == prior


async def test_legacy_recovers_one_award_then_casts_it_on_real_exploration_route(client, db_session, cantrip_scene):
    session, caster, headers = cantrip_scene
    caster.level, caster.subclass = 2, 'Illusion'
    caster.cantrips = ['Mage Hand', 'Fire Bolt']
    await db_session.commit()
    character = f'/characters/{caster.id}'
    before = (await client.get(character, headers=headers)).json()
    assert before['derived']['illusion_cantrip']['needs_choice'] is False
    assert KEY not in before['class_resources']
    assert 'minor-illusion' not in (await client.get(f'{endpoint(session)}/{caster.id}', headers=headers)).json()['spells']
    request = {'request_id': str(uuid4()), 'expected_level': 2,
        'expected_session_revision': int(session.session_revision or 0)}
    result = await client.post(character+'/illusion-cantrip', headers=headers, json=request)
    assert result.status_code == 200 and result.json()['selected']['selection'] == 'automatic', result.text
    assert (await client.post(character+'/illusion-cantrip', headers=headers, json=request)).json() == result.json()
    await db_session.refresh(session)
    await db_session.refresh(caster)
    changed = {**request, 'request_id': str(uuid4()), 'expected_session_revision': session.session_revision}
    assert (await client.post(character+'/illusion-cantrip', headers=headers, json=changed)).status_code == 409
    command = {**make_request(session, caster, 'minor-illusion', ''), 'illusion_mode': 'image',
        'illusion_description': '小木箱', 'accompanying_sound': {'description': '木板轻响'}}
    cast = await client.post(endpoint(session), headers=headers, json=command)
    assert cast.status_code == 200 and cast.json()['status'] == 'resolved', cast.text
    view = (await client.get(f'{endpoint(session)}/{caster.id}', headers=headers)).json()
    assert view['observed_images'][0]['id'] == view['observed_sounds'][0]['id']
    assert caster.cantrips == ['Mage Hand', 'Fire Bolt']
