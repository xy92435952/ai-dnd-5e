"""PHB domain grants through creation, progression, preparation and casting."""
from uuid import uuid4

import pytest

from models import Character
from schemas.character_requests import PreparedSpellsRequest
from services.combat_command_service import remember_combat_response
from services.dnd_data import CLERIC_DOMAIN_SPELLS
from services.dnd_rules import calc_derived
from services.exploration_activity_service import activity_summary, begin_activity
from services.gameplay_domain import initialize_gameplay, read_gameplay_state
from tests.integration.test_ai_illusions import command as ai_command, pick, setup
from tests.integration.test_campaign_character_commands import headers, intent
from tests.integration.test_character_progression_endpoints import _class_cantrip_names, _spell_name_by_english
from tests.integration.test_combat_disguise import command, open_battle
from tests.integration.test_combat_minor_illusion import send
from tests.integration.test_exploration_disguise import cast_command, submit
from tests.integration.test_exploration_illusion_interaction import observe, two_observers  # noqa: F401
from tests.integration.test_exploration_narrative_cantrips import cantrip_scene, endpoint  # noqa: F401
from tests.integration.test_ready_illusions import choice, declaration, end_turn, movement, waiting_choice
from tests.integration.test_spell_preparation_timing import prepare

pytestmark = pytest.mark.integration


async def trickery(db, actor, *, subclass='Trickery', wis=16):
    actor.char_class, actor.subclass = 'Cleric', subclass
    actor.level = 1
    actor.known_spells = actor.prepared_spells = actor.cantrips = []
    actor.ability_scores = {**actor.ability_scores, 'wis': wis, 'int': 6, 'cha': 6}
    actor.derived = calc_derived('Cleric', 1, actor.ability_scores, subclass, race=actor.race)
    actor.spell_slots = {'1st': 2}
    await db.commit()


async def test_character_options_creation_and_upgrade_preserve_domain_grants(
        client, db_session, sample_module, sample_user):
    options = await client.get('/characters/options')
    assert options.status_code == 200, options.text
    domain_details = options.json()['subclass_bonus_spell_details']
    for domain, tiers in CLERIC_DOMAIN_SPELLS.items():
        assert list(domain_details[domain]) == ['1', '3', '5', '7', '9']
        for level, names in tiers.items():
            rows = domain_details[domain][str(level)]
            assert [row['name_en'] for row in rows] == names
            assert all(row['always_prepared'] and row['level'] == (level + 1) // 2 for row in rows)
    assert domain_details['Trickery']['1'][0]['catalogued'] is False

    auth = await headers(client, sample_user)
    disguise, mirror = map(_spell_name_by_english, ('Disguise Self', 'Mirror Image'))
    electives = list(map(_spell_name_by_english, ('Bless', 'Cure Wounds', 'Healing Word', 'Guiding Bolt')))
    request = {'module_id': sample_module.id, 'name': 'Domain Cleric', 'race': 'Human',
        'char_class': 'Cleric', 'subclass': 'Trickery', 'level': 1,
        'ability_scores': {'str': 10, 'dex': 14, 'con': 13, 'int': 8, 'wis': 15, 'cha': 10},
        'proficient_skills': ['洞悉', '宗教'], 'cantrips': _class_cantrip_names('Cleric')[:3],
        'known_spells': [disguise, *electives[1:]]}
    duplicate = await client.post('/characters/create', headers=auth, json=request)
    assert duplicate.status_code == 400 and '领域法术已经常备' in duplicate.text, duplicate.text
    created = await client.post('/characters/create', headers=auth, json={**request, 'known_spells': electives})
    assert created.status_code == 200, created.text
    card = created.json()
    assert card['always_prepared_spells'] == [disguise]
    assert card['prepared_spells'] == [*electives, disguise] and card['known_spells'] == electives
    for old_level in (1, 2):
        upgraded = await client.post(f"/characters/{card['id']}/level-up", headers=auth, json={
            'expected_level': old_level, 'request_id': str(uuid4()), 'use_average_hp': True,
        })
        assert upgraded.status_code == 200, upgraded.text
    detail = await client.get(f"/characters/{card['id']}", headers=auth)
    assert detail.status_code == 200, detail.text
    assert detail.json()['always_prepared_spells'] == [disguise, mirror]
    stored = await db_session.get(Character, card['id'])
    assert stored.prepared_spells == electives


async def test_domain_spell_costs_no_daily_preparation_time_or_capacity(
        client, db_session, sample_session, sample_character, sample_user):
    await trickery(db_session, sample_character, wis=10)
    sample_character.prepared_spells = ['Disguise Self']
    initialize_gameplay(sample_session, [sample_character])
    await db_session.commit()
    auth = await headers(client, sample_user)
    bless, disguise = map(_spell_name_by_english, ('Bless', 'Disguise Self'))
    snapshot = await client.get(f'/game/sessions/{sample_session.id}', headers=auth)
    assert snapshot.status_code == 200, snapshot.text
    assert snapshot.json()['player']['always_prepared_spells'] == [disguise]
    response, body = await prepare(client, sample_character, auth, [bless, disguise])
    assert response.status_code == 200, response.text
    data = response.json()
    assert data['status'] == 'completed' and data['max_prepared'] == 1
    assert data['preparation_minutes'] == data['elapsed_minutes'] == 1
    assert data['prepared_spells'] == [bless, disguise]
    assert data['always_prepared_spells'] == [disguise]
    replay = await client.patch(f'/characters/{sample_character.id}/prepared-spells', headers=auth, json=body)
    assert replay.content == response.content
    await db_session.refresh(sample_character)
    assert sample_character.prepared_spells == [bless] and sample_character.spell_slots == {'1st': 2}


async def test_old_daily_preparation_activity_finishes_with_original_timing(
        client, db_session, sample_session, sample_character, sample_user):
    await trickery(db_session, sample_character)
    initialize_gameplay(sample_session, [sample_character])
    await db_session.commit()
    auth = await headers(client, sample_user)
    bless, disguise = map(_spell_name_by_english, ('Bless', 'Disguise Self'))
    selected = [bless, disguise]
    body = await intent(client, sample_character, auth, prepared_spells=selected)
    activity = begin_activity(sample_session, sample_character, request_id=body['request_id'], kind='preparation',
        rounds=20, payload={'selected': selected},
        context={'result': {'prepared_spells': selected, 'max_prepared': 4, 'preparation_type': 'prepared'}})
    request = PreparedSpellsRequest.model_validate(body)
    remember_combat_response(sample_session, key=f'character-command:{sample_character.id}:{request.request_id}',
        combat_id='exploration', actor_id=sample_character.id,
        payload={'kind': 'update_prepared_spells', 'character_id': sample_character.id, **request.model_dump()},
        response={'pending_activity': activity_summary(activity)})
    await db_session.commit()

    response = await client.patch(f'/characters/{sample_character.id}/prepared-spells', headers=auth, json=body)
    assert response.status_code == 200, response.text
    data = response.json()
    assert data['status'] == 'completed' and data['preparation_minutes'] == data['elapsed_minutes'] == 2
    assert data['prepared_spells'] == selected and data['always_prepared_spells'] == [disguise]
    await db_session.refresh(sample_character)
    assert sample_character.prepared_spells == [bless]


@pytest.mark.parametrize('mode', ['exploration', 'battle', 'ready', 'delegated'])
async def test_trickery_disguise_uses_wisdom_and_one_slot_without_saved_spell_lists(
        client, db_session, two_observers, monkeypatch, mode):
    session, caster, visitor, owner, guest = two_observers
    route = f'/game/combat/{session.id}'
    if mode == 'delegated':
        combat = await setup(client, db_session, two_observers)
        await trickery(db_session, caster)
        model, _ = pick(monkeypatch, '一身旅行斗篷')
        request = ai_command(combat)
        done = await send(client, route + '/ai-turn', owner, request)
        assert (await send(client, route + '/ai-turn', owner, request)).content == done.content
        assert model.ainvoke.await_count == 1
    else:
        await trickery(db_session, caster)
        if mode == 'exploration':
            view = await observe(client, session, caster, owner)
            assert view['disguise_slots'] == [{'level': 1, 'resource': 'slot', 'remaining': 2}]
            request = cast_command(view, caster)
            done = await submit(client, session, owner, request)
            assert (await submit(client, session, owner, request)).content == done.content
        else:
            combat = await open_battle(client, db_session, two_observers)
            if mode == 'battle':
                rolled = await send(client, route + '/spell-roll', owner, command(caster, combat))
                request = {'pending_spell_id': rolled.json()['pending_spell_id']}
                done = await send(client, route + '/spell-confirm', owner, request)
                assert (await send(client, route + '/spell-confirm', owner, request)).content == done.content
            else:
                request = declaration(caster, combat, visitor.id, 'disguise')
                await send(client, route + '/ready-action', owner, request)
                await db_session.refresh(session)
                await db_session.refresh(combat)
                assert not read_gameplay_state(session).adjudication.disguises
                await end_turn(client, route, owner, combat)
                await db_session.refresh(combat)
                moved = await send(client, route + '/move', guest, movement(combat, visitor, 3))
                assert moved.json()['pending_movement']
                prompt = await waiting_choice(client, route, owner, caster)
                reaction = choice(caster, combat, prompt, 'ready_spell')
                done = await send(client, route + '/reaction', owner, reaction)
                assert (await send(client, route + '/reaction', owner, reaction)).content == done.content
    await db_session.refresh(session)
    await db_session.refresh(caster)
    effect = read_gameplay_state(session).adjudication.disguises[caster.id]
    assert effect.spell_save_dc == 13 and caster.spell_slots == {'1st': 1}
    assert caster.known_spells == caster.prepared_spells == []


async def test_other_domains_cannot_cast_disguise_using_legacy_spell_lists(
        client, db_session, two_observers):
    session, caster, _, owner, _ = two_observers
    await trickery(db_session, caster, subclass='Life')
    caster.prepared_spells = caster.known_spells = ['Disguise Self']
    await db_session.commit()
    view = await observe(client, session, caster, owner)
    assert not view.get('disguise_slots')
    denied = await client.post(endpoint(session), headers=owner, json=cast_command(view, caster))
    assert denied.status_code == 400, denied.text
    await db_session.refresh(session)
    assert not read_gameplay_state(session).adjudication.disguises
    await db_session.refresh(caster)
    assert caster.spell_slots == {'1st': 2}
