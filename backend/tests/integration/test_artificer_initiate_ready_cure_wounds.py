"""Native combat coverage for a paid Artificer Initiate Cure Wounds held with Ready."""
from uuid import uuid4

import pytest

from models import Character
from services.artificer_initiate_service import READY_PAYMENT, RESOURCE_KEY, SLOT_SOURCE, SOURCE_ID
from services.cantrip_source_service import CAST_KEY
from services.character_control_service import set_character_control
from services.combat_death_save_service import turn_token
from services.combat_ready_trigger_service import PROMPT
from services.combat_turn_state_service import get_turn_state
from services.concentration_identity_service import INSTANCE_KEY
from services.long_casting_clock_service import enter_combat_clock
from tests.integration.test_artificer_disguise import attach, cantrip_scene, two_observers  # noqa: F401
from tests.integration.test_artificer_initiate_disguise import create
from tests.integration.test_combat_disguise import open_battle
from tests.integration.test_combat_minor_illusion import send
from tests.integration.test_instant_counterspell import counter_battle, spell_battle  # noqa: F401
from tests.integration.test_long_casting_counterspell import choice as counter_choice, prompt
from tests.integration.test_ready_illusions import choice, end_turn, movement, waiting_choice
from tests.integration.test_weapon_shield_counterspell_186 import recorded_dice  # noqa: F401


pytestmark = pytest.mark.integration
FEAT = {'name': 'Artificer Initiate', 'cantrip': 'Mending', 'spell': 'Cure Wounds', 'tool': 'smith'}


def ready_body(caster, combat, target_id, source, level):
    return {'request_id': str(uuid4()), 'combat_id': str(combat.id), 'entity_id': caster.id,
        'expected_turn_token': turn_token(combat), 'target_id': target_id, 'action_type': 'spell',
        'spell_name': 'cure-wounds', 'spell_level': level, 'spell_resource': source}


@pytest.mark.parametrize('source,rank,reachable', [(SOURCE_ID, 1, True), (SLOT_SOURCE, 2, True),
    (SOURCE_ID, 1, False)])
async def test_ready_cure_wounds_pays_at_declaration_and_releases_with_original_ability(
        client, db_session, two_observers, sample_module, sample_user, recorded_dice, source, rank, reachable):
    owner = two_observers[3]
    free = source == SOURCE_ID
    made = await create(client, db_session, sample_module, sample_user, owner, slot_caster=not free, feats=[FEAT])
    assert made.status_code == 200, made.text
    caster = await db_session.get(Character, made.json()['id'])
    if not free:
        caster.spell_slots = {'1st': 2, '2nd': 1}
    setup = await attach(db_session, two_observers, caster, sample_user)
    session, _, patient, owner, guest = setup
    combat = await open_battle(client, db_session, setup)
    combat.entity_positions = {**combat.entity_positions, caster.id: {'x': 4, 'y': 5, 'z': 0},
        patient.id: {'x': 2, 'y': 5, 'z': 5 if reachable else 6}}
    patient.hp_current = 8
    patient.derived = {**patient.derived, 'hp_max': 30}
    await db_session.commit()

    route = f'/game/combat/{session.id}'
    command = ready_body(caster, combat, patient.id, source, rank)
    assert (await client.post(route+'/ready-action', headers=guest, json=command)).status_code == 403
    if free:
        no_source = {key: value for key, value in command.items() if key != 'spell_resource'}
        rejected = await client.post(route+'/ready-action', headers=owner, json=no_source)
        assert rejected.status_code == 400 and '选择' in rejected.text
    set_dice, rolls = recorded_dice
    expected_dice = [4] if free else [4, 5]
    set_dice(damage=expected_dice)
    declared = await send(client, route+'/ready-action', owner, command)
    assert declared.json()['concentration_started'] and declared.json()['turn_state']['action_used']
    assert READY_PAYMENT not in declared.text and CAST_KEY not in declared.json()['ready_action']
    assert (await send(client, route+'/ready-action', owner, command)).json() == declared.json()
    wrong_source = SLOT_SOURCE if free else SOURCE_ID
    conflicting = await client.post(route+'/ready-action', headers=owner, json={**command, 'spell_resource': wrong_source})
    assert conflicting.status_code == 409
    for row in (caster, patient, combat):
        await db_session.refresh(row)
    expected_slots = {} if free else {'1st': 2, '2nd': 0}
    assert caster.spell_slots == expected_slots and caster.class_resources[RESOURCE_KEY] == int(not free)
    assert caster.concentration == '准备法术: 治愈创伤'
    assert patient.hp_current == 8 and not rolls
    guest_before = await client.get(route, headers=guest)
    assert READY_PAYMENT not in guest_before.text
    assert CAST_KEY not in (guest_before.json()['turn_states'][caster.id].get('ready_action') or {})
    assert 'artificer_initiate_casting' not in (
        guest_before.json()['entities'][caster.id].get('derived') or {})
    caster.ability_scores = {**caster.ability_scores, 'int': 6}
    caster.feats = []
    await db_session.commit()

    await end_turn(client, route, owner, combat)
    await db_session.refresh(combat)
    move = movement(combat, patient, 3)
    queued = await send(client, route+'/move', guest, move)
    assert queued.json()['pending_movement']
    reaction = await waiting_choice(client, route, owner, caster)
    guest_pending = (await client.get(route, headers=guest)).json()
    assert not guest_pending['turn_states'].get(caster.id, {}).get(PROMPT)
    accept = choice(caster, combat, reaction, 'ready_spell')
    assert (await client.post(route+'/reaction', headers=guest, json=accept)).status_code == 403
    released = await send(client, route+'/reaction', owner, accept)
    completed = await send(client, route+'/move', guest, move)
    result, = completed.json()['ready_action_results']
    assert result['applied'] is reachable
    for row in (caster, patient, combat):
        await db_session.refresh(row)
    assert get_turn_state(combat, caster.id)['reaction_used'] is reachable
    if reachable:
        assert result['heal'] == sum(expected_dice)+3
    else:
        assert '触及' in result['reason']
    assert patient.hp_current == (8+sum(expected_dice)+3 if reachable else 8)
    assert caster.concentration is None and not get_turn_state(combat, caster.id).get('ready_action')
    assert caster.spell_slots == expected_slots and caster.class_resources[RESOURCE_KEY] == int(not free)
    assert READY_PAYMENT not in released.text and READY_PAYMENT not in completed.text
    assert (await send(client, route+'/reaction', owner, accept)).json() == released.json()
    assert (await send(client, route+'/move', guest, move)).json() == completed.json()
    assert rolls == ([(8, die) for die in expected_dice] if reachable else [])


@pytest.mark.parametrize('replace_hold', [False, True])
async def test_paid_ready_cure_wounds_follows_control_transfer_but_requires_original_hold(
        client, db_session, two_observers, sample_module, sample_user, recorded_dice, replace_hold):
    owner = two_observers[3]
    made = await create(client, db_session, sample_module, sample_user, owner, feats=[FEAT])
    assert made.status_code == 200, made.text
    caster = await db_session.get(Character, made.json()['id'])
    setup = await attach(db_session, two_observers, caster, sample_user)
    session, _, patient, owner, guest = setup
    combat = await open_battle(client, db_session, setup)
    combat.entity_positions = {**combat.entity_positions, caster.id: {'x': 4, 'y': 5, 'z': 0},
        patient.id: {'x': 2, 'y': 5, 'z': 0}}
    patient.hp_current = 8
    patient.derived = {**patient.derived, 'hp_max': 30}
    await db_session.commit()

    route = f'/game/combat/{session.id}'
    set_dice, rolls = recorded_dice
    set_dice(damage=[4])
    command = ready_body(caster, combat, patient.id, SOURCE_ID, 1)
    declared = await send(client, route+'/ready-action', owner, command)
    assert declared.json()['ready_action'] and not rolls
    await db_session.refresh(combat)
    await end_turn(client, route, owner, combat)
    for row in (session, caster, combat):
        await db_session.refresh(row)
    set_character_control(session, caster, user_id=None, policy='automatic')
    if replace_hold:
        caster.class_resources = {**caster.class_resources,
            INSTANCE_KEY: {**caster.class_resources[INSTANCE_KEY], 'id': str(uuid4())}}
    await db_session.commit()

    move = movement(combat, patient, 3)
    completed = await send(client, route+'/move', guest, move)
    assert not completed.json()['pending_movement']
    result, = completed.json()['ready_action_results']
    assert result['applied'] is not replace_hold
    if replace_hold:
        assert '已改变' in result['reason']
    for row in (caster, patient, combat):
        await db_session.refresh(row)
    assert patient.hp_current == (8 if replace_hold else 15)
    assert caster.class_resources[RESOURCE_KEY] == 0 and not caster.spell_slots
    assert get_turn_state(combat, caster.id)['reaction_used'] is not replace_hold
    assert caster.concentration == ('准备法术: 治愈创伤' if replace_hold else None)
    assert (await send(client, route+'/move', guest, move)).json() == completed.json()
    assert rolls == ([] if replace_hold else [(8, 4)])


async def test_counterspell_consumes_only_the_declared_free_use(client, db_session, counter_battle, recorded_dice):
    session, caster, combat, owner, _ = counter_battle
    caster.feats = [FEAT]
    caster.class_resources = {**(caster.class_resources or {}), RESOURCE_KEY: 1}
    enter_combat_clock(session, combat)
    await db_session.commit()
    route = f'/game/combat/{session.id}'
    command = ready_body(caster, combat, 'target', SOURCE_ID, 1)
    _, rolls = recorded_dice
    declared = await send(client, route+'/ready-action', owner, command)
    assert declared.json()['pending_counterspell'] and declared.json()['ready_action'] is None
    await db_session.refresh(caster)
    assert caster.class_resources[RESOURCE_KEY] == 0 and caster.spell_slots['1st'] == 3
    counter = await prompt(client, session, caster, owner)
    no_counter = counter_choice(caster, combat, counter, 'decline')
    settled = await send(client, route+'/reaction', owner, no_counter)
    assert not settled.json()['pending_counterspell'] and not rolls
    await db_session.refresh(caster)
    await db_session.refresh(combat)
    assert caster.concentration is None and not get_turn_state(combat, caster.id).get('ready_action')
    assert caster.class_resources[RESOURCE_KEY] == 0 and caster.spell_slots['1st'] == 3
    replay = await send(client, route+'/ready-action', owner, command)
    assert replay.json()['dice_result']['counterspelled'] and replay.json()['turn_state']['action_used']
    assert (await send(client, route+'/ready-action', owner, command)).json() == replay.json()
