import pytest

from models import Character
from schemas.gameplay import WorldEvent
from services.dnd_rules import calc_derived
from services.gameplay_domain import initialize_gameplay, read_gameplay_state, write_gameplay_state
from services.rest_service import close_hit_dice_window
from services.spell_service import spell_service
from tests.integration.test_campaign_character_commands import headers, intent

pytestmark = pytest.mark.asyncio


async def wizard(db, character):
    character.char_class = 'Wizard'
    character.level = 3
    character.ability_scores = {'str': 8, 'dex': 14, 'con': 12, 'int': 16, 'wis': 10, 'cha': 10}
    character.derived = calc_derived('Wizard', 3, character.ability_scores, None, race='Human')
    first = next(s['name'] for s in spell_service.get_for_class('Wizard') if s['level'] == 1)
    second = next(s['name'] for s in spell_service.get_for_class('Wizard') if s['level'] == 2)
    character.known_spells = [first, second]
    character.prepared_spells = [first]
    character.spell_slots = {'1st': 0, '2nd': 0}
    await db.commit()
    return first, second


async def prepare(client, character, auth, spells):
    body = await intent(client, character, auth, prepared_spells=spells)
    return await client.patch(f'/characters/{character.id}/prepared-spells', headers=auth, json=body), body


async def test_initial_preparation_advances_time_once_and_cannot_refresh_the_window(client, db_session, sample_session, sample_character, sample_user):
    first, second = await wizard(db_session, sample_character)
    initialize_gameplay(sample_session, [sample_character])
    await db_session.commit()
    auth = await headers(client, sample_user)
    result, body = await prepare(client, sample_character, auth, [first, second])
    assert result.status_code == 200, result.text
    assert result.json()['elapsed_minutes'] == result.json()['preparation_minutes'] == 3
    retry = await client.patch(f'/characters/{sample_character.id}/prepared-spells', headers=auth, json=body)
    assert retry.json() == result.json()
    await db_session.refresh(sample_session)
    initialize_gameplay(sample_session, [sample_character])
    await db_session.commit()
    denied, _ = await prepare(client, sample_character, auth, [second])
    assert denied.status_code == 409
    await db_session.refresh(sample_session)
    assert read_gameplay_state(sample_session).world.clock.elapsed_minutes == 3
    await db_session.refresh(sample_character)
    assert sample_character.spell_slots == {'1st': 0, '2nd': 0}


async def test_legacy_list_survives_and_only_eligible_long_rest_opens_preparation(client, db_session, sample_session, sample_character, sample_user):
    first, second = await wizard(db_session, sample_character)
    auth = await headers(client, sample_user)
    denied, _ = await prepare(client, sample_character, auth, [second])
    assert denied.status_code == 409
    short = await client.post(f'/game/sessions/{sample_session.id}/rest?rest_type=short', headers=auth, json={'request_id': 'short'})
    assert short.status_code == 200, short.text
    denied, _ = await prepare(client, sample_character, auth, [second])
    assert denied.status_code == 409
    rest = await client.post(f'/game/sessions/{sample_session.id}/rest', headers=auth, json={'request_id': 'long'})
    assert rest.status_code == 200, rest.text
    snapshot = await client.get(f'/game/sessions/{sample_session.id}', headers=auth)
    assert snapshot.json()['player']['preparation']['available'] is True
    prepared, _ = await prepare(client, sample_character, auth, [second])
    assert prepared.status_code == 200, prepared.text
    assert prepared.json()['world_time_minutes'] == 542
    denied_rest = await client.post(f'/game/sessions/{sample_session.id}/rest', headers=auth, json={'request_id': 'again'})
    assert denied_rest.status_code == 409
    denied, _ = await prepare(client, sample_character, auth, [first])
    assert denied.status_code == 409


async def test_world_event_interrupts_preparation_preserving_old_list_and_consumes_time_once(client, db_session, sample_session, sample_character, sample_user):
    first, second = await wizard(db_session, sample_character)
    state = initialize_gameplay(sample_session, [sample_character])
    state.world.events['alarm'] = WorldEvent(id='alarm', due_minute=1, description='Alarm', interrupts_rest=True)
    write_gameplay_state(sample_session, state)
    await db_session.commit()
    auth = await headers(client, sample_user)
    response, body = await prepare(client, sample_character, auth, [second])
    assert response.status_code == 200, response.text
    result = response.json()
    assert result['status'] == 'interrupted'
    assert result['prepared_spells'] == [first]
    assert result['elapsed_minutes'] == 1
    replay = await client.patch(f'/characters/{sample_character.id}/prepared-spells', headers=auth, json=body)
    assert replay.json() == result
    await db_session.refresh(sample_session)
    state = read_gameplay_state(sample_session)
    assert state.world.clock.elapsed_minutes == 1 and state.world.events['alarm'].fired
    assert state.rests.preparation_windows == {}


async def test_one_party_member_preparing_does_not_close_anothers_window(client, db_session, sample_session, sample_character, sample_user):
    first, second = await wizard(db_session, sample_character)
    ally = Character(session_id=sample_session.id, is_player=False, name='Mage', race='Human',
                     char_class='Wizard', level=3, hp_current=10, ability_scores={}, derived={})
    db_session.add(ally)
    await db_session.flush()
    await wizard(db_session, ally)
    initialize_gameplay(sample_session, [sample_character, ally])
    await db_session.commit()
    auth = await headers(client, sample_user)
    prepared, _ = await prepare(client, sample_character, auth, [second])
    assert prepared.status_code == 200
    other, _ = await prepare(client, ally, auth, [first, second])
    assert other.status_code == 200, other.text
    assert other.json()['world_time_minutes'] == 5


async def test_resuming_adventure_closes_preparation_and_same_list_is_a_noop(client, db_session, sample_session, sample_character, sample_user):
    first, second = await wizard(db_session, sample_character)
    initialize_gameplay(sample_session, [sample_character])
    await db_session.commit()
    auth = await headers(client, sample_user)
    same, _ = await prepare(client, sample_character, auth, [first])
    assert same.status_code == 200 and same.json()['status'] == 'unchanged'
    await db_session.refresh(sample_session)
    close_hit_dice_window(sample_session)
    await db_session.commit()
    denied, _ = await prepare(client, sample_character, auth, [second])
    assert denied.status_code == 409
    await db_session.refresh(sample_character)
    assert sample_character.prepared_spells == [first]


async def test_invalid_preparation_keeps_window_and_english_legacy_spell_can_be_prepared(client, db_session, sample_session, sample_character, sample_user):
    await wizard(db_session, sample_character)
    sample_character.known_spells = ['Magic Missile', 'Shield']
    sample_character.prepared_spells = ['Shield']
    initialize_gameplay(sample_session, [sample_character])
    await db_session.commit()
    auth = await headers(client, sample_user)
    invalid, _ = await prepare(client, sample_character, auth, ['Magic Missile', 'Magic Missile'])
    assert invalid.status_code == 400
    await db_session.refresh(sample_session)
    assert read_gameplay_state(sample_session).rests.preparation_windows
    assert read_gameplay_state(sample_session).world.clock.elapsed_minutes == 0
    prepared, _ = await prepare(client, sample_character, auth, ['Magic Missile'])
    assert prepared.status_code == 200 and prepared.json()['preparation_minutes'] == 1, prepared.text
