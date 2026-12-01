"""Purely visual accessories share Disguise Self's original effect and permissions."""
from copy import deepcopy
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest

from services.combat_death_save_service import turn_token
from services.combat_turn_state_service import get_turn_state
from services.dnd_rules import calc_derived
from services.gameplay_domain import read_gameplay_state, write_gameplay_state
from services.long_casting_clock_service import advance_clock_interval
from services.world_state_service import advance_world_time
from tests.integration.test_ai_illusions import command as ai_command, pick, setup
from tests.integration.test_burning_hands_147_acceptance import dice_spy
from tests.integration.test_combat_disguise import battle_action, command, open_battle
from tests.integration.test_combat_minor_illusion import send
from tests.integration.test_disguise_belongings import item_key
from tests.integration.test_exploration_disguise import add_witness, apparent, cast_command, enable, interaction, submit
from tests.integration.test_exploration_disguise_observers import npc
from tests.integration.test_exploration_illusion_interaction import observe, two_observers  # noqa: F401
from tests.integration.test_exploration_narrative_cantrips import cantrip_scene, endpoint  # noqa: F401
from tests.integration.test_ready_illusions import declaration, end_turn, movement, waiting_choice
from tests.integration.test_ready_trigger_choice import choice


pytestmark = pytest.mark.integration
HAT = '一顶银边宽檐帽'


def appearance(*accessories):
    return {'height_inches': 0, 'build': 'same', 'outfit': 'ordinary', 'illusory_accessories': list(accessories)}


async def test_touch_recast_and_dismiss_are_private_and_create_no_object(
        client, db_session, two_observers, monkeypatch):
    session, caster, visitor, owner, guest = two_observers
    await enable(db_session, caster)
    other, other_auth = await add_witness(db_session, session, caster)
    equipment = deepcopy(caster.equipment)
    world_objects = set(read_gameplay_state(session).world.entities)

    view = await observe(client, session, caster, owner)
    bad = cast_command(view, caster, appearance=appearance('帽子\n靴子'))
    assert (await client.post(endpoint(session), headers=owner, json=bad)).status_code == 422
    first = cast_command(view, caster, appearance=appearance(f'  {HAT}  ', '铜扣披肩'))
    cast = await submit(client, session, owner, first)
    assert cast.json()['status'] == 'resolved' and HAT not in cast.text
    assert (await submit(client, session, owner, first)).content == cast.content
    visitor_view = await observe(client, session, visitor, guest)
    old_key = item_key(visitor_view, caster, HAT)
    assert item_key(await observe(client, session, other, other_auth), caster, HAT) == old_key
    foreign = interaction(visitor_view, other, caster, 'touch', item_key=old_key)
    assert (await client.post(endpoint(session), headers=other_auth, json=foreign)).status_code == 409

    check = interaction(visitor_view, visitor, caster, 'touch', item_key=old_key)
    assert (await client.post(endpoint(session), headers=other_auth, json=check)).status_code == 403
    rolls = dice_spy(monkeypatch)
    touched = await submit(client, session, guest, check)
    assert '触不到对应的实物' in touched.json()['narration'] and 'investigation' not in touched.json()
    assert (await submit(client, session, guest, check)).content == touched.content
    seen = apparent(await observe(client, session, visitor, guest), caster)
    assert seen['discerned'] and HAT not in str(seen)
    assert item_key(await observe(client, session, other, other_auth), caster, HAT) == old_key
    assert not rolls.call_count

    next_view = await observe(client, session, caster, owner)
    await submit(client, session, owner, cast_command(next_view, caster, appearance=appearance(HAT, HAT)))
    visible = await observe(client, session, visitor, guest)
    current = apparent(visible, caster)
    keys = {item['key'] for item in current['items'] if item['description'] == HAT}
    assert len(keys) == 2 and old_key not in keys and not current.get('discerned')
    stale = interaction(visible, visitor, caster, 'touch', item_key=old_key)
    assert (await client.post(endpoint(session), headers=guest, json=stale)).status_code == 409
    assert (await observe(client, session, visitor, guest))['world_tick'] == visible['world_tick']

    current = await observe(client, session, caster, owner)
    await submit(client, session, owner, interaction(current, caster, caster, 'dismiss',
        effect_id=current['dismissible_disguise_id']))
    assert HAT not in str(apparent(await observe(client, session, visitor, guest), caster))
    await db_session.refresh(caster)
    await db_session.refresh(session)
    assert caster.equipment == equipment and caster.spell_slots == {'1st': 0, '2nd': 1}
    assert set(read_gameplay_state(session).world.entities) == world_objects
    assert not session.game_state.get('ground_items')


async def test_expiry_and_truesight_use_the_same_view(client, db_session, two_observers):
    session, caster, visitor, owner, guest = two_observers
    await enable(db_session, caster)
    start = await observe(client, session, caster, owner)
    await submit(client, session, owner, cast_command(start, caster, appearance=appearance(HAT)))
    visitor.derived = {**visitor.derived, 'senses': {'truesight': 30}}
    await db_session.commit()
    accurate = apparent(await observe(client, session, visitor, guest), caster)
    assert accurate['discerned'] and HAT not in str(accurate)
    visitor.derived = {**visitor.derived, 'senses': {}}
    await db_session.refresh(session)
    advance_world_time(session, 59, source_action_id='phantom-59-minutes')
    for index in range(9):
        await advance_clock_interval(db_session, session, f'phantom-final-minute-{index}')
    await db_session.commit()
    edge = await observe(client, session, visitor, guest)
    fading = item_key(edge, caster, HAT)
    assert edge['world_tick'] == 600
    await db_session.refresh(session)
    await advance_clock_interval(db_session, session, 'phantom-expiry')
    await db_session.commit()
    expired = await observe(client, session, visitor, guest)
    assert expired['world_tick'] == 601 and HAT not in str(apparent(expired, caster))
    old = interaction(expired, visitor, caster, 'touch', item_key=fading)
    assert (await client.post(endpoint(session), headers=guest, json=old)).status_code == 409


@pytest.mark.parametrize('ready', [False, True])
async def test_native_battle_keeps_accessories_private_until_cast_resolves(
        client, db_session, two_observers, ready):
    session, caster, visitor, owner, guest = two_observers
    await enable(db_session, caster)
    combat = await open_battle(client, db_session, two_observers)
    url = f'/game/combat/{session.id}'
    body = declaration(caster, combat, visitor.id, 'disguise') if ready else command(caster, combat)
    body['disguise_cast']['appearance'] = appearance(HAT)
    path = url+('/ready-action' if ready else '/spell')
    receipt = await send(client, path, owner, body)
    assert HAT not in receipt.text
    assert (await send(client, path, owner, body)).content == receipt.content
    await db_session.refresh(combat)
    if ready:
        assert HAT not in str(apparent(await observe(client, session, visitor, guest), caster))
    await end_turn(client, url, owner, combat)
    await db_session.refresh(combat)
    if ready:
        move = movement(combat, visitor, 3)
        await send(client, url+'/move', guest, move)
        prompt = await waiting_choice(client, url, owner, caster)
        release = await send(client, url+'/reaction', owner, choice(caster, combat, prompt, 'ready_spell'))
        assert HAT not in release.text and not release.json()['pending_movement']
        settled = await send(client, url+'/move', guest, move)
        assert HAT not in settled.text and settled.json()['ready_action_results'][0]['applied']
    view = await observe(client, session, visitor, guest)
    key = item_key(view, caster, HAT)
    if not ready:
        touch = battle_action(view, visitor, caster, 'touch', item_key=key)
        result = await submit(client, session, guest, touch)
        assert '触不到对应的实物' in result.json()['narration']
        await db_session.refresh(combat)
        assert get_turn_state(combat, visitor.id)['action_used']
    await db_session.refresh(caster)
    assert caster.spell_slots['1st'] == 1 and caster.concentration is None


@pytest.mark.parametrize('ready', [False, True])
async def test_automated_combat_only_uses_the_engine_hat_choice(
        client, db_session, two_observers, monkeypatch, ready):
    session, caster, visitor, owner, guest = two_observers
    combat = await setup(client, db_session, two_observers)
    url = f'/game/combat/{session.id}'
    model, seen = pick(monkeypatch, '朴素便装与一顶窄檐软帽', action='ready_spell' if ready else 'spell')
    body = ai_command(combat)
    initial = await send(client, url+'/ai-turn', owner, body)
    assert '窄檐软帽' not in initial.text and (await send(client, url+'/ai-turn', owner, body)).content == initial.content
    assert model.ainvoke.await_count == 1 and len(seen) == 1
    assert not any('illusory_accessories' in row for row in seen[0])
    if ready:
        assert '窄檐软帽' not in str(apparent(await observe(client, session, visitor, guest), caster))
        await db_session.refresh(combat)
        released = await send(client, url+'/move', guest, movement(combat, visitor, 3))
        assert released.json()['ready_action_results'][0]['applied']
    visitor_view = await observe(client, session, visitor, guest)
    assert item_key(visitor_view, caster, '窄檐软帽')
    await db_session.refresh(session)
    effect = read_gameplay_state(session).adjudication.disguises[caster.id]
    assert effect.appearance.illusory_accessories == ['窄檐软帽']


@pytest.mark.parametrize('level,roll,removed', [(1, None, True), (5, 11, True), (5, 10, False)])
async def test_dispel_uses_the_actual_disguise_level_without_exposing_private_appearance(
        client, db_session, two_observers, combat_server_dice, monkeypatch, level, roll, removed):
    session, caster, visitor, owner, guest = two_observers
    await enable(db_session, caster)
    original_slots = {**caster.spell_slots, '5th': 1}
    caster.spell_slots = original_slots
    visitor.char_class, visitor.level = 'Wizard', 5
    visitor.ability_scores = {**visitor.ability_scores, 'int': 18}
    visitor.derived = calc_derived('Wizard',5,visitor.ability_scores)
    visitor.known_spells = visitor.prepared_spells = ['Dispel Magic']
    visitor.spell_slots = {'3rd': 1}
    await db_session.commit()
    combat = await open_battle(client, db_session, two_observers)
    url = f'/game/combat/{session.id}'
    cast = command(caster, combat, level=level)
    cast['disguise_cast']['appearance'] = appearance(HAT)
    await send(client, url+'/spell', owner, cast)
    await db_session.refresh(session)
    original = read_gameplay_state(session).adjudication.disguises[caster.id].cast_id
    await db_session.refresh(combat)
    await end_turn(client, url, owner, combat)
    await db_session.refresh(combat)
    combat_server_dice(d20=[] if roll is None else [roll])
    rolls = dice_spy(monkeypatch)
    dispel = {'combat_id': combat.id, 'caster_id': visitor.id, 'expected_turn_token': turn_token(combat),
        'request_id': str(uuid4()), 'spell_name': '消除魔法', 'spell_level': 3, 'target_id': caster.id}
    response = await send(client, url+'/spell', guest, dispel)
    assert (await send(client, url+'/spell', guest, dispel)).content == response.content
    assert not any(value in response.text for value in (HAT, original, 'Disguise Self', '易容术'))
    outcome, = response.json()['dice_detail']['dispel_results']
    assert outcome['spell_level'] == level and outcome['status'] == ('ended' if removed else 'failed')
    assert (None if not roll else 15) == (outcome['check']['dc'] if outcome['check'] else None)
    assert rolls.call_count == (0 if roll is None else 1)
    await db_session.refresh(session)
    assert (caster.id not in read_gameplay_state(session).adjudication.disguises) is removed
    assert (HAT not in str(apparent(await observe(client, session, visitor, guest), caster))) is removed
    await db_session.refresh(visitor)
    assert visitor.spell_slots == {'3rd': 0}


async def test_npc_only_receives_the_observed_accessory_description(client, db_session, two_observers, monkeypatch):
    session, caster, _, owner, _ = two_observers
    await enable(db_session, caster)
    state = read_gameplay_state(session)
    npc(state, 'guard', 7)
    npc(state, 'sentinel', 8, truesight=20)
    write_gameplay_state(session, state)
    await db_session.commit()
    choose = AsyncMock(return_value='{"choices":{"1":"watch_appearance"}}')
    monkeypatch.setattr('services.exploration_npc_ruling_service.request_reactions', choose)
    view = await observe(client, session, caster, owner)
    await submit(client, session, owner, cast_command(view, caster, appearance=appearance(HAT)))
    menu, = choose.await_args.args[1].values()
    assert HAT in menu['appearance']
    assert 'illusory_accessories' not in str(menu) and caster.id not in str(menu)
    await db_session.refresh(session)
    observed = read_gameplay_state(session).adjudication.disguises[caster.id].npc_observations
    assert not observed['guard'].recognized and observed['sentinel'].truesight
