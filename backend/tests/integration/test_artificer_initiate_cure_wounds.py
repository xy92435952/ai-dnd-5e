from uuid import uuid4

import pytest

from models import Character
from services.artificer_initiate_service import RESOURCE_KEY, SLOT_SOURCE, SOURCE_ID
from services.combat_death_save_service import turn_token
from tests.integration.test_artificer_disguise import attach, cantrip_scene, two_observers  # noqa: F401
from tests.integration.test_artificer_initiate_disguise import create
from tests.integration.test_combat_disguise import open_battle
from tests.integration.test_weapon_shield_counterspell_186 import recorded_dice  # noqa: F401

pytestmark = pytest.mark.integration


@pytest.mark.parametrize('source,rank', [(SOURCE_ID, 1), (SLOT_SOURCE, 2)])
async def test_artificer_initiate_cure_wounds_uses_intelligence_and_one_payment(
        client, db_session, two_observers, sample_module, sample_user, recorded_dice, source, rank):
    host = two_observers[3]
    free = source == SOURCE_ID
    feat = {'name': 'Artificer Initiate', 'cantrip': 'Mending', 'spell': 'Cure Wounds', 'tool': 'smith'}
    made = await create(client, db_session, sample_module, sample_user, host, slot_caster=not free, feats=[feat])
    assert made.status_code == 200, made.text
    caster = await db_session.get(Character, made.json()['id'])
    if not free:
        caster.spell_slots = {'1st': 2, '2nd': 1}
    setup = await attach(db_session, two_observers, caster, sample_user)
    session, _, patient, host, guest = setup
    combat = await open_battle(client, db_session, setup)
    caster_point = {'x': 5, 'y': 5, 'z': 10}
    patient_point = {'x': 6, 'y': 5, 'z': 15}
    combat.entity_positions = {**combat.entity_positions, caster.id: caster_point, patient.id: patient_point}
    patient.hp_current = 0
    patient.death_saves = {'successes': 1, 'failures': 1}
    patient.conditions = ['unconscious', 'prone']
    patient.derived = {**patient.derived, 'hp_max': 30}
    await db_session.commit()

    base = f'/game/combat/{session.id}'
    body = {'request_id': str(uuid4()), 'combat_id': str(combat.id), 'caster_id': caster.id,
        'expected_turn_token': turn_token(combat), 'spell_name': 'cure-wounds', 'spell_level': rank,
        'target_ids': [patient.id], 'spell_resource': source}
    projection = (await client.get(base, headers=host)).json()
    offers = projection['entities'][caster.id]['derived']['artificer_initiate_casting']
    assert offers['spell'] == '治愈创伤'
    assert {(row['resource'], row['level']) for row in offers['options']} == (
        {(SOURCE_ID, 1)} if free else {(SOURCE_ID, 1), (SLOT_SOURCE, 1), (SLOT_SOURCE, 2)})
    guest_view = (await client.get(base, headers=guest)).json()
    assert 'artificer_initiate_casting' not in guest_view['entities'][caster.id]['derived']
    assert (await client.post(base + '/spell-roll', headers=guest, json=body)).status_code == 403
    no_source = {key: value for key, value in body.items() if key != 'spell_resource'}
    denied = await client.post(base + '/spell-roll', headers=host, json=no_source)
    assert denied.status_code == 400 and '选择' in denied.text
    invalid = await client.post(base + '/spell-roll', headers=host, json={**body, 'target_ids': [caster.id, patient.id]})
    assert invalid.status_code == 400, invalid.text
    combat.entity_positions = {**combat.entity_positions, patient.id: {**patient_point, 'z': 16}}
    await db_session.commit()
    invalid = await client.post(base + '/spell-roll', headers=host, json=body)
    assert invalid.status_code == 400 and '触及' in invalid.text, invalid.text
    combat.entity_positions = {**combat.entity_positions, patient.id: patient_point}
    patient.race = 'Construct'
    await db_session.commit()
    invalid = await client.post(base + '/spell-roll', headers=host, json=body)
    assert invalid.status_code == 400 and 'construct' in invalid.text, invalid.text
    patient.race = 'Human'
    await db_session.commit()
    await db_session.refresh(caster)
    assert caster.class_resources[RESOURCE_KEY] == 1

    choose_dice, rolls = recorded_dice
    choose_dice(damage=[4] if free else [4, 5])
    if free:
        staged = await client.post(base + '/spell-roll', headers=host, json=body)
        assert staged.status_code == 200 and not rolls, staged.text
        endpoint = base + '/spell-confirm'
        command = {'pending_spell_id': staged.json()['pending_spell_id']}
    else:
        endpoint, command = base + '/spell', body
    response = await client.post(endpoint, headers=host, json=command)
    assert response.status_code == 200, response.text
    data = response.json()
    expected_heal = 7 if free else 12
    assert data['heal'] == expected_heal, data
    assert data['spell_resource']['resource_source'] == source
    await db_session.refresh(caster)
    await db_session.refresh(patient)
    assert patient.hp_current == expected_heal and not patient.death_saves
    assert 'unconscious' not in patient.conditions and 'prone' in patient.conditions
    assert caster.class_resources[RESOURCE_KEY] == int(not free)
    assert caster.spell_slots == ({} if free else {'1st': 2, '2nd': 0})
    replay = await client.post(endpoint, headers=host, json=command)
    assert replay.status_code == 200 and replay.json() == data
    assert rolls == ([(8, 4)] if free else [(8, 4), (8, 5)])


async def test_cure_wounds_heals_live_encounter_creature_in_same_transaction(client, db_session, two_observers,
        sample_module, sample_user, recorded_dice):
    host = two_observers[3]
    feat = {'name': 'Artificer Initiate', 'cantrip': 'Mending', 'spell': 'Cure Wounds', 'tool': 'smith'}
    made = await create(client, db_session, sample_module, sample_user, host, feats=[feat])
    assert made.status_code == 200, made.text
    caster = await db_session.get(Character, made.json()['id'])
    setup = await attach(db_session, two_observers, caster, sample_user)
    session = setup[0]
    combat = await open_battle(client, db_session, setup)
    enemy, = session.game_state['enemies']
    enemy = {**enemy, 'hp_current': 5, 'hp_max': 20, 'creature_type': 'humanoid'}
    session.game_state = {**session.game_state, 'enemies': [enemy]}
    combat.entity_positions = {**combat.entity_positions, caster.id: {'x': 5, 'y': 5}, enemy['id']: {'x': 6, 'y': 5}}
    await db_session.commit()
    dice, rolls = recorded_dice
    dice(damage=[5])
    endpoint = f'/game/combat/{session.id}/spell'
    body = {'request_id': str(uuid4()), 'combat_id': str(combat.id), 'caster_id': caster.id,
        'expected_turn_token': turn_token(combat), 'spell_name': 'Cure Wounds', 'spell_level': 1,
        'target_ids': [enemy['id']], 'spell_resource': SOURCE_ID}
    done = await client.post(endpoint, headers=host, json=body)
    assert done.status_code == 200 and done.json()['heal'] == 8, done.text
    await db_session.refresh(session)
    assert session.game_state['enemies'][0]['hp_current'] == 13
    assert (await client.post(endpoint, headers=host, json=body)).json() == done.json()
    assert rolls == [(8, 5)]
