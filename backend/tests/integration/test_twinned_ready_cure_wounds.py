"""Ready pays a Twinned cast before the movement trigger, then selects two contacts."""

from uuid import uuid4

import pytest

from models import Character
from services.artificer_initiate_service import RESOURCE_KEY, SLOT_SOURCE, SOURCE_ID
from services.character_control_service import set_character_control
from services.combat_ready_trigger_service import PROMPT
from services.combat_turn_state_service import get_turn_state
from services.concentration_identity_service import INSTANCE_KEY
from tests.integration.test_artificer_disguise import cantrip_scene, two_observers  # noqa: F401
from tests.integration.test_artificer_initiate_ready_cure_wounds import ready_body
from tests.integration.test_combat_disguise import open_battle
from tests.integration.test_combat_minor_illusion import send
from tests.integration.test_exploration_cure_wounds import prepare
from tests.integration.test_long_casting_counterspell import choice as counter_choice, prompt as counter_prompt
from tests.integration.test_ready_illusions import choice, end_turn, movement, waiting_choice
from tests.integration.test_weapon_shield_counterspell_186 import recorded_dice  # noqa: F401


pytestmark = pytest.mark.integration


async def battlefield(client, db, observers, module, user, *, counter=False, ally_height=5, points=2):
    actors = await prepare(client, db, observers, module, user, resource=SLOT_SOURCE)
    session, caster, mover, owner, guest = actors
    caster.level = 3
    caster.hp_current = 29
    caster.derived = {**caster.derived, 'hp_max': 30}
    caster.class_resources = {**caster.class_resources, 'metamagic_known': ['twinned', 'distant'],
        'sorcery_points': points}
    if counter:
        mover.char_class, mover.level = 'Wizard', 5
        mover.known_spells = mover.prepared_spells = ['Counterspell']
        mover.spell_slots = {'3rd': 1}
    combat = await open_battle(client, db, actors)
    ally = Character(id=str(uuid4()), session_id=session.id, user_id=user.id, is_player=False,
        name='Wounded ally', race='Human', char_class='Fighter', level=1, hp_current=0,
        ability_scores={stat: 10 for stat in ('str', 'dex', 'con', 'int', 'wis', 'cha')},
        derived={'hp_max': 30, 'ac': 12}, conditions=['unconscious', 'prone'],
        death_saves={'successes': 1, 'failures': 1})
    db.add(ally)
    state = session.game_state or {}
    sentry, = state['enemies']
    hidden = {**sentry, 'id': 'hidden-patient', 'name': 'Hidden patient', 'conditions': ['hidden']}
    session.game_state = {**state, 'companion_ids': list(dict.fromkeys([*(state.get('companion_ids') or []), ally.id])),
        'enemies': [sentry, hidden]}
    combat.turn_order = [*combat.turn_order,
        {'character_id': ally.id, 'name': ally.name, 'is_player': False, 'initiative': 7},
        {'character_id': hidden['id'], 'name': hidden['name'], 'is_enemy': True, 'initiative': 6}]
    combat.grid_data = {}
    combat.entity_positions = {**combat.entity_positions, caster.id: {'x': 4, 'y': 5, 'z': 0},
        mover.id: {'x': 8, 'y': 5, 'z': 0}, ally.id: {'x': 5, 'y': 5, 'z': ally_height},
        hidden['id']: {'x': 3, 'y': 5, 'z': 0}}
    await db.commit()
    return session, combat, caster, mover, ally, owner, guest


@pytest.mark.parametrize('free', [False, True])
async def test_twinned_ready_selects_two_recipients_at_release_and_replays(
        client, db_session, two_observers, sample_module, sample_user, recorded_dice, free):
    session, combat, caster, mover, ally, owner, guest = await battlefield(
        client, db_session, two_observers, sample_module, sample_user, points=1 if free else 2)
    route = f'/game/combat/{session.id}'
    rank, source = (1, SOURCE_ID) if free else (2, SLOT_SOURCE)
    body = {**ready_body(caster, combat, mover.id, source, rank), 'metamagic': 'twinned'}
    set_dice, rolls = recorded_dice
    natural = [4] if free else [4, 5]
    set_dice(damage=natural)
    denied = await client.post(route+'/ready-action', headers=owner,
        json={key: value for key, value in body.items() if key != 'request_id'})
    assert denied.status_code == 422
    declared = await send(client, route+'/ready-action', owner, body)
    assert declared.json()['concentration_started'] and not rolls
    assert declared.json()['ready_action']['sorcery_points_paid'] == rank
    assert 'ready_twinned_cast' not in declared.text
    assert (await send(client, route+'/ready-action', owner, body)).json() == declared.json()
    for row in (caster, combat):
        await db_session.refresh(row)
    assert caster.class_resources['sorcery_points'] == 0
    assert caster.class_resources[RESOURCE_KEY] == int(not free)
    assert caster.spell_slots == {'1st': 2, '2nd': int(free)}
    caster.class_resources = {**caster.class_resources, 'metamagic_known': ['distant', 'subtle']}
    caster.ability_scores = {**caster.ability_scores, 'int': 6}
    caster.feats = []
    await db_session.commit()

    await end_turn(client, route, owner, combat)
    await db_session.refresh(combat)
    moving = movement(combat, mover, 9)
    queued = await send(client, route+'/move', guest, moving)
    assert queued.json()['pending_movement'] and not rolls
    prompt = await waiting_choice(client, route, owner, caster)
    selection = prompt['release_targets']
    assert selection['min_targets'] == selection['max_targets'] == 2
    assert {row['id'] for row in selection['candidates']} == {caster.id, ally.id}
    guest_view = (await client.get(route, headers=guest)).json()
    assert not guest_view['turn_states'].get(caster.id, {}).get(PROMPT)
    accept = choice(caster, combat, prompt, 'ready_spell')
    for ids, expected in (([ally.id], 400), ([ally.id, ally.id], 400), ([ally.id, 'hidden-patient'], 409)):
        response = await client.post(route+'/reaction', headers=owner, json={**accept, 'ready_spell_target_ids': ids})
        assert response.status_code == expected, response.text
    accept['ready_spell_target_ids'] = [ally.id, caster.id]
    if not free:
        await db_session.refresh(combat)
        original = combat.entity_positions
        combat.entity_positions = {**original, ally.id: {'x': 5, 'y': 5, 'z': 6}}
        await db_session.commit()
        unavailable = await client.post(route+'/reaction', headers=owner, json=accept)
        assert unavailable.status_code == 400 and not rolls
        combat.entity_positions = original
        await db_session.refresh(ally)
        conditions = ally.conditions
        ally.conditions = [*conditions, 'hidden']
        await db_session.commit()
        concealed = await client.post(route+'/reaction', headers=owner, json=accept)
        assert concealed.status_code == 409 and not rolls
        ally.conditions = conditions
        await db_session.commit()
    assert (await client.post(route+'/reaction', headers=guest, json=accept)).status_code == 403
    released = await send(client, route+'/reaction', owner, accept)
    final = await send(client, route+'/move', guest, moving)
    result, = final.json()['ready_action_results']
    healed = sum(natural) + 3
    assert result['applied']
    assert [(entry['target_id'], entry['heal']) for entry in result['target_results']] == [
        (ally.id, healed), (caster.id, 1)]
    assert 'ready_twinned_cast' not in released.text and 'ready_twinned_cast' not in final.text
    assert (await send(client, route+'/reaction', owner, accept)).json() == released.json()
    assert (await send(client, route+'/move', guest, moving)).json() == final.json()
    for row in (caster, mover, ally, combat):
        await db_session.refresh(row)
    assert (caster.hp_current, mover.hp_current, ally.hp_current) == (30, 8, healed)
    assert ally.conditions == ['prone'] and not ally.death_saves
    assert caster.spell_slots == {'1st': 2, '2nd': int(free)}
    assert caster.class_resources['sorcery_points'] == 0 and not caster.concentration
    turn_state = get_turn_state(combat, caster.id)
    assert turn_state['reaction_used'] and not turn_state.get('ready_action')
    assert rolls == [(8, value) for value in natural]


@pytest.mark.parametrize('countered', [False, True])
async def test_twinned_ready_counterspell_keeps_the_paid_declaration(
        client, db_session, two_observers, sample_module, sample_user, recorded_dice, countered):
    session, combat, caster, mover, ally, owner, guest = await battlefield(
        client, db_session, two_observers, sample_module, sample_user, counter=True)
    route = f'/game/combat/{session.id}'
    body = {**ready_body(caster, combat, mover.id, SLOT_SOURCE, 2), 'metamagic': 'twinned'}
    _, rolls = recorded_dice
    waiting = await send(client, route+'/ready-action', owner, body)
    assert waiting.json()['pending_counterspell'] and not rolls
    await db_session.refresh(caster)
    await db_session.refresh(combat)
    assert caster.class_resources['sorcery_points'] == 0 and caster.spell_slots['2nd'] == 0
    reactor = await counter_prompt(client, session, mover, guest)
    command = counter_choice(mover, combat, reactor, 'counterspell' if countered else 'decline',
        spell_slot_level=3 if countered else None)
    result = await send(client, route+'/reaction', guest, command)
    assert (await send(client, route+'/reaction', guest, command)).json() == result.json()
    original = await send(client, route+'/ready-action', owner, body)
    assert bool(original.json().get('ready_action')) is not countered
    assert (await send(client, route+'/ready-action', owner, body)).json() == original.json()
    for row in (caster, ally, mover, combat):
        await db_session.refresh(row)
    assert bool(caster.concentration) is not countered
    assert get_turn_state(combat, caster.id)['action_used']
    assert not get_turn_state(combat, caster.id).get('reaction_used')
    assert mover.spell_slots['3rd'] == int(not countered)
    assert caster.class_resources['sorcery_points'] == 0 and caster.spell_slots['2nd'] == 0
    assert (caster.hp_current, ally.hp_current) == (29, 0) and not rolls


@pytest.mark.parametrize('mode', ['declined', 'unreachable', 'automatic', 'changed_hold'])
async def test_twinned_ready_boundaries_preserve_reaction_until_a_valid_release(
        client, db_session, two_observers, sample_module, sample_user, recorded_dice, mode):
    session, combat, caster, mover, ally, owner, guest = await battlefield(
        client, db_session, two_observers, sample_module, sample_user, ally_height=6 if mode=='unreachable' else 5)
    route = f'/game/combat/{session.id}'
    set_dice, rolls = recorded_dice
    set_dice(damage=[4, 5])
    body = {**ready_body(caster, combat, mover.id, SLOT_SOURCE, 2), 'metamagic': 'twinned'}
    await send(client, route+'/ready-action', owner, body)
    await db_session.refresh(combat)
    await end_turn(client, route, owner, combat)
    for row in (session, caster, combat):
        await db_session.refresh(row)
    if mode == 'automatic':
        set_character_control(session, caster, user_id=None, policy='automatic')
    if mode == 'changed_hold':
        caster.class_resources = {**caster.class_resources,
            INSTANCE_KEY: {**caster.class_resources[INSTANCE_KEY], 'id': str(uuid4())}}
    await db_session.commit()
    moving = movement(combat, mover, 9)
    moved = await send(client, route+'/move', guest, moving)
    if mode == 'declined':
        assert moved.json()['pending_movement']
        prompt = await waiting_choice(client, route, owner, caster)
        no = choice(caster, combat, prompt, 'decline')
        released = await send(client, route+'/reaction', owner, no)
        assert (await send(client, route+'/reaction', owner, no)).json() == released.json()
        moved = await send(client, route+'/move', guest, moving)
        assert moved.json()['ready_action_results'][0]['reason'] == 'declined_trigger'
    else:
        assert not moved.json().get('pending_movement')
    for row in (caster, ally, combat):
        await db_session.refresh(row)
    state = get_turn_state(combat, caster.id)
    assert caster.class_resources['sorcery_points'] == 0 and caster.spell_slots['2nd'] == 0
    assert bool(state.get('reaction_used')) is (mode == 'automatic')
    if mode == 'automatic':
        outcome, = moved.json()['ready_action_results']
        assert [(row['target_id'], row['heal']) for row in outcome['target_results']] == [(ally.id, 12), (caster.id, 1)]
        assert caster.hp_current == 30 and ally.hp_current == 12 and rolls == [(8, 4), (8, 5)]
    else:
        assert caster.hp_current == 29 and ally.hp_current == 0 and not rolls
        assert bool(state.get('ready_action')) is (mode != 'changed_hold')



async def test_twinned_ready_rolls_back_the_first_recipient_on_release_failure(
        client, db_session, two_observers, sample_module, sample_user, recorded_dice, monkeypatch):
    from fastapi import HTTPException
    from services import combat_spell_application_service as application

    session, combat, caster, mover, ally, owner, guest = await battlefield(
        client, db_session, two_observers, sample_module, sample_user)
    route = f'/game/combat/{session.id}'
    await send(client, route+'/ready-action', owner,
        {**ready_body(caster, combat, mover.id, SLOT_SOURCE, 2), 'metamagic': 'twinned'})
    await db_session.refresh(combat)
    await end_turn(client, route, owner, combat)
    await db_session.refresh(combat)
    moving = movement(combat, mover, 9)
    assert (await send(client, route+'/move', guest, moving)).json()['pending_movement']
    prompt = await waiting_choice(client, route, owner, caster)
    cast = {**choice(caster, combat, prompt, 'ready_spell'), 'ready_spell_target_ids': [ally.id, caster.id]}
    original = application.apply_spell_heal_to_target

    async def fail_second(db, target_id, heal, **options):
        if target_id == caster.id:
            raise HTTPException(503, 'Injected second recipient failure')
        return await original(db, target_id, heal, **options)

    set_dice, rolls = recorded_dice
    set_dice(damage=[4, 5])
    with monkeypatch.context() as interruption:
        interruption.setattr(application, 'apply_spell_heal_to_target', fail_second)
        failed = await client.post(route+'/reaction', headers=owner, json=cast)
    assert failed.status_code == 503, failed.text
    for row in (caster, ally, combat):
        await db_session.refresh(row)
    assert (caster.hp_current, ally.hp_current) == (29, 0)
    assert caster.class_resources['sorcery_points'] == caster.spell_slots['2nd'] == 0
    assert caster.concentration and not get_turn_state(combat, caster.id).get('reaction_used')
    assert (await waiting_choice(client, route, owner, caster))['pending_reaction_id'] == prompt['pending_reaction_id']
    set_dice(damage=[4, 5])
    applied = await send(client, route+'/reaction', owner, cast)
    assert (await send(client, route+'/reaction', owner, cast)).json() == applied.json()
    final = await send(client, route+'/move', guest, moving)
    outcome, = final.json()['ready_action_results']
    assert [row['heal'] for row in outcome['target_results']] == [12, 1]
    assert rolls == [(8, 4), (8, 5)] * 2
