"""Native checks for 2014 Twinned Cure Wounds."""

from unittest.mock import AsyncMock
from uuid import uuid4

import pytest

from services.artificer_initiate_service import RESOURCE_KEY, SLOT_SOURCE, SOURCE_ID
from services.combat_turn_state_service import get_turn_state, save_turn_state
from services.ws_manager import ws_manager
from tests.integration.test_artificer_disguise import cantrip_scene, two_observers  # noqa: F401
from tests.integration.test_artificer_initiate_ready_cure_wounds import ready_body
from tests.integration.test_combat_disguise import open_battle
from tests.integration.test_combat_minor_illusion import send
from tests.integration.test_exploration_cure_wounds import prepare
from tests.integration.test_long_casting_counterspell import choice, prompt
from tests.integration.test_ready_illusions import end_turn
from tests.integration.test_weapon_shield_counterspell_186 import recorded_dice  # noqa: F401


pytestmark = pytest.mark.integration


async def pair(client, db, observers, module, user, *, counter=False):
    setup = await prepare(client, db, observers, module, user, resource=SLOT_SOURCE)
    session, caster, target, owner, guest = setup
    caster.level = 3
    caster.class_resources = {**caster.class_resources,
        'metamagic_known': ['twinned', 'distant'], 'sorcery_points': 2}
    caster.hp_current = 29
    caster.derived = {**caster.derived, 'hp_max': 30}
    target.hp_current = 0
    target.conditions = ['unconscious', 'prone']
    target.death_saves = {'successes': 1, 'failures': 1}
    if counter:
        target.hp_current, target.conditions, target.death_saves = 8, [], None
        target.char_class, target.level = 'Wizard', 5
        target.known_spells = target.prepared_spells = ['Counterspell']
        target.spell_slots = {'3rd': 1}
    combat = await open_battle(client, db, setup)
    combat.entity_positions = {**combat.entity_positions, caster.id: {'x': 4, 'y': 5, 'z': 0},
        target.id: {'x': 5, 'y': 5, 'z': 5}}
    await db.commit()
    request = ready_body(caster, combat, target.id, SLOT_SOURCE, 2)
    cast = {**{k: v for k, v in request.items() if k not in {'entity_id', 'action_type'}},
        'caster_id': caster.id, 'target_ids': [target.id, caster.id], 'metamagic': 'twinned'}
    return session, combat, caster, target, owner, guest, cast


@pytest.mark.parametrize('staged', [True, False])
async def test_twin_applies_one_roll_to_two_targets_with_one_payment_and_one_event(
        client, db_session, two_observers, sample_module, sample_user, recorded_dice, staged):
    session, combat, caster, target, owner, guest, cast = await pair(
        client, db_session, two_observers, sample_module, sample_user)
    if not staged:
        cast.update(spell_level=1, spell_resource=SOURCE_ID)
    route = f'/game/combat/{session.id}'
    set_dice, rolls = recorded_dice
    set_dice(damage=[4, 5] if staged else [4])
    socket = AsyncMock()
    await ws_manager.connect(session.id, target.user_id, socket)
    try:
        if staged:
            offered = (await send(client, route+'/spell-roll', owner, cast)).json()
            assert offered['dice_result']['target_count'] == 2 and not rolls
            await db_session.refresh(caster)
            assert caster.class_resources['sorcery_points'] == 2
            assert caster.spell_slots == {'1st': 2, '2nd': 1}
            endpoint, command = route+'/spell-confirm', {'pending_spell_id': offered['pending_spell_id']}
        else:
            endpoint, command = route+'/spell', cast
        assert (await client.post(endpoint, headers=guest, json=command)).status_code == 403
        settled = (await send(client, endpoint, owner, command)).json()
        assert settled['heal'] == (12 if staged else 7)
        assert not settled['is_aoe']
        assert [(row['target_id'], row['heal'], row['new_hp']) for row in settled['target_results']] == [
            (target.id, 12 if staged else 7, 12 if staged else 7), (caster.id, 1, 30)]
        frame, = [call.args[0] for call in socket.send_json.await_args_list if call.args[0].get('action') == 'spell']
        assert [(row['target_id'], row['new_hp']) for row in frame['target_results']] == [
            (target.id, 12 if staged else 7), (caster.id, 30)]
        assert 'twinned_roll_origin' not in str(frame)
        count = socket.send_json.await_count
        assert (await send(client, endpoint, owner, command)).json() == settled
        assert socket.send_json.await_count == count
    finally:
        await ws_manager.disconnect(socket)
    for row in (caster, target, combat):
        await db_session.refresh(row)
    assert get_turn_state(combat, caster.id)['action_used']
    assert (caster.hp_current, target.hp_current) == (30, 12 if staged else 7)
    assert target.conditions == ['prone'] and not target.death_saves
    assert caster.spell_slots == {'1st': 2, '2nd': int(not staged)}
    assert caster.class_resources[RESOURCE_KEY] == int(staged)
    assert caster.class_resources['sorcery_points'] == int(not staged)
    assert rolls == ([(8, 4), (8, 5)] if staged else [(8, 4)])


async def test_twin_rejects_invalid_pair_and_unavailable_payment_before_any_dice(
        client, db_session, two_observers, sample_module, sample_user, recorded_dice):
    session, combat, caster, target, owner, _, cast = await pair(
        client, db_session, two_observers, sample_module, sample_user)
    route = f'/game/combat/{session.id}/spell-roll'
    for change in (
            {'target_ids': [target.id]}, {'target_ids': [target.id, target.id]},
            {'target_ids': [target.id, caster.id, 'third']}, {'target_id': caster.id},
            {'metamagic': None}, {'spell_resource': SOURCE_ID},
            {'spell_name': 'Shield', 'spell_resource': None}):
        assert (await client.post(route, headers=owner,
            json={**cast, **change, 'request_id': str(uuid4())})).status_code == 400
    combat.entity_positions = {**combat.entity_positions, target.id: {'x': 5, 'y': 5, 'z': 6}}
    await db_session.commit()
    blocked = await client.post(route, headers=owner, json=cast)
    assert blocked.status_code == 400 and '5 尺' in blocked.text
    combat.entity_positions = {**combat.entity_positions, target.id: {'x': 5, 'y': 5, 'z': 5}}
    caster.class_resources = {**caster.class_resources, 'sorcery_points': 1}
    await db_session.commit()
    blocked = await client.post(route, headers=owner, json=cast)
    assert blocked.status_code == 400 and '2 点' in blocked.text
    await db_session.refresh(caster)
    await db_session.refresh(combat)
    assert caster.spell_slots == {'1st': 2, '2nd': 1} and caster.class_resources[RESOURCE_KEY] == 1
    assert caster.class_resources['sorcery_points'] == 1 and not recorded_dice[1]
    assert not get_turn_state(combat, caster.id).get('action_used')


@pytest.mark.parametrize('outcome', ['decline', 'counterspell', 'out_of_reach'])
async def test_twin_retains_paid_pair_and_rank_across_counterspell(
        client, db_session, two_observers, sample_module, sample_user, recorded_dice, outcome):
    session, combat, caster, target, owner, guest, cast = await pair(
        client, db_session, two_observers, sample_module, sample_user, counter=True)
    set_dice, rolls = recorded_dice
    set_dice(damage=[4, 5])
    route = f'/game/combat/{session.id}'
    offered = (await send(client, route+'/spell-roll', owner, cast)).json()
    confirmation = {'pending_spell_id': offered['pending_spell_id']}
    await db_session.refresh(combat)
    state = get_turn_state(combat, caster.id)
    original = state['pending_spell']
    save_turn_state(combat, caster.id, {**state,
        'pending_spell': {**original, 'target_ids': [caster.id, target.id]}})
    await db_session.commit()
    rejected = await client.post(route+'/spell-confirm', headers=owner, json=confirmation)
    assert rejected.status_code == 409
    save_turn_state(combat, caster.id, state)
    await db_session.commit()
    waiting = (await send(client, route+'/spell-confirm', owner, confirmation)).json()
    assert waiting['pending_save'] and not rolls
    await db_session.refresh(caster)
    await db_session.refresh(combat)
    assert caster.class_resources['sorcery_points'] == 0 and caster.spell_slots == {'1st': 2, '2nd': 0}
    caster.class_resources = {**caster.class_resources, 'metamagic_known': ['distant', 'subtle']}
    caster.feats = []
    if outcome == 'out_of_reach':
        combat.entity_positions = {**combat.entity_positions, target.id: {'x': 5, 'y': 5, 'z': 6}}
    await db_session.commit()
    reaction = await prompt(client, session, target, guest)
    countered = outcome == 'counterspell'
    command = choice(target, combat, reaction, 'counterspell' if countered else 'decline',
        spell_slot_level=3 if countered else None)
    settled = (await send(client, route+'/reaction', guest, command)).json()
    assert (await send(client, route+'/reaction', guest, command)).json() == settled
    final = (await send(client, route+'/spell-confirm', owner, confirmation)).json()
    assert (await send(client, route+'/spell-confirm', owner, confirmation)).json() == final
    for row in (target, caster):
        await db_session.refresh(row)
    healed = outcome == 'decline'
    assert target.hp_current == (20 if healed else 8) and caster.hp_current == (30 if healed else 29)
    assert caster.class_resources['sorcery_points'] == 0 and caster.spell_slots == {'1st': 2, '2nd': 0}
    assert rolls == ([(8, 4), (8, 5)] if healed else [])



async def test_delayed_twin_finishes_its_original_pair_without_paying_again(
        client, db_session, two_observers, sample_module, sample_user, recorded_dice):
    session, combat, caster, target, owner, guest, cast = await pair(
        client, db_session, two_observers, sample_module, sample_user)
    combat.turn_order = combat.turn_order[:2]
    target.hp_current, target.conditions, target.death_saves = 8, [], None
    caster.conditions = ['slowed']
    await db_session.commit()
    set_dice, rolls = recorded_dice
    set_dice(d20=[11, 20], damage=[4, 5])
    route = f'/game/combat/{session.id}'
    deferred = (await send(client, route+'/spell', owner, cast)).json()
    assert deferred['dice_detail']['slow_spell_delayed']
    await db_session.refresh(caster)
    await db_session.refresh(combat)
    assert caster.class_resources['sorcery_points'] == 0 and rolls == [(20, 11)]
    await end_turn(client, route, owner, combat)
    await db_session.refresh(combat)
    await end_turn(client, route, guest, combat)
    await db_session.refresh(combat)
    frame, = get_turn_state(combat, caster.id)['_slow_delayed_spell']
    confirmation = {'pending_spell_id': frame['completion_id']}
    snapshot = (await client.get(route, headers=owner)).json()
    completion, = snapshot['turn_states'][caster.id]['slow_spell_completions']
    assert completion['target_selection_locked'] and completion['target_ids'] == [target.id, caster.id]
    changed = await client.post(route+'/spell-confirm', headers=owner,
        json={**confirmation, 'completion_target_ids': [caster.id, target.id]})
    assert changed.status_code == 400
    assert not any(faces == 8 for faces, _ in rolls)
    settled = (await send(client, route+'/spell-confirm', owner, confirmation)).json()
    assert [row['new_hp'] for row in settled['target_results']] == [20, 30]
    assert (await send(client, route+'/spell-confirm', owner, confirmation)).json() == settled
    await db_session.refresh(caster)
    assert caster.class_resources['sorcery_points'] == 0 and caster.spell_slots == {'1st': 2, '2nd': 0}
    assert [value for faces, value in rolls if faces == 8] == [4, 5]


async def test_twin_rolls_back_the_first_heal_when_second_application_fails(
        client, db_session, two_observers, sample_module, sample_user, recorded_dice, monkeypatch):
    from fastapi import HTTPException
    from services import combat_spell_application_service as application

    session, combat, caster, target, owner, _, cast = await pair(
        client, db_session, two_observers, sample_module, sample_user)
    route = f'/game/combat/{session.id}'
    restore = application.apply_spell_heal_to_target

    async def interrupted(db, target_id, heal, **options):
        if target_id == caster.id:
            raise HTTPException(503, 'Injected second healing failure')
        return await restore(db, target_id, heal, **options)

    offered = (await send(client, route+'/spell-roll', owner, cast)).json()
    confirmation = {'pending_spell_id': offered['pending_spell_id']}
    set_dice, rolls = recorded_dice
    set_dice(damage=[4, 5])
    with monkeypatch.context() as interruption:
        interruption.setattr(application, 'apply_spell_heal_to_target', interrupted)
        failed = await client.post(route+'/spell-confirm', headers=owner, json=confirmation)
    assert failed.status_code == 503
    for row in (caster, target, combat):
        await db_session.refresh(row)
    assert target.hp_current == 0 and caster.hp_current == 29
    assert caster.spell_slots == {'1st': 2, '2nd': 1} and caster.class_resources['sorcery_points'] == 2
    assert not get_turn_state(combat, caster.id).get('action_used')
    set_dice(damage=[4, 5])
    settled = (await send(client, route+'/spell-confirm', owner, confirmation)).json()
    assert [row['new_hp'] for row in settled['target_results']] == [12, 30]
    assert (await send(client, route+'/spell-confirm', owner, confirmation)).json() == settled
    await db_session.refresh(caster)
    assert caster.spell_slots == {'1st': 2, '2nd': 0} and caster.class_resources['sorcery_points'] == 0
    assert rolls == [(8, 4), (8, 5)] * 2



async def test_learned_twin_uses_charisma_and_can_heal_a_legal_hostile(
        client, db_session, two_observers, sample_module, sample_user, recorded_dice):
    session, combat, caster, target, owner, _, cast = await pair(
        client, db_session, two_observers, sample_module, sample_user)
    caster.feats = []
    caster.known_spells = ['Cure Wounds']
    enemy = {**session.game_state['enemies'][0], 'hp_current': 8, 'hp_max': 13, 'creature_type': 'construct'}
    combat.entity_positions = {**combat.entity_positions, enemy['id']: {'x': 4, 'y': 6, 'z': 0}}
    combat.grid_data = {}
    session.game_state = {**session.game_state, 'enemies': [enemy]}
    await db_session.commit()
    cast.pop('spell_resource')
    cast['target_ids'] = [target.id, enemy['id']]
    route = f'/game/combat/{session.id}/spell'
    set_dice, rolls = recorded_dice
    set_dice(damage=[4, 5])
    rejected = await client.post(route, headers=owner, json=cast)
    assert rejected.status_code == 400 and not rolls
    session.game_state = {**session.game_state, 'enemies': [{**enemy, 'creature_type': 'humanoid'}]}
    await db_session.commit()
    settled = (await send(client, route, owner, {**cast, 'request_id': str(uuid4())})).json()
    assert [(row['target_id'], row['heal']) for row in settled['target_results']] == [(target.id, 13), (enemy['id'], 5)]
    assert rolls == [(8, 4), (8, 5)]
    await db_session.refresh(session)
    await db_session.refresh(caster)
    assert session.game_state['enemies'][0]['hp_current'] == 13
    assert caster.hp_current == 29 and caster.spell_slots == {'1st': 2, '2nd': 0}
