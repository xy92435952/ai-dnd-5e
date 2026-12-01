"""Specific belongings, possession changes and observer-local physical evidence."""
from uuid import uuid4

import pytest

from services.combat_held_item_service import drop_held_item, pickup_ground_item
from services.combat_turn_state_service import get_turn_state
from services.dnd_rules import calc_derived
from services.gameplay_domain import read_gameplay_state
from tests.integration.test_burning_hands_147_acceptance import dice_spy
from tests.integration.test_combat_disguise import battle_action, command, open_battle
from tests.integration.test_combat_minor_illusion import send
from tests.integration.test_exploration_disguise import add_witness, apparent, cast_command, enable, interaction, submit
from tests.integration.test_exploration_illusion_interaction import observe, two_observers  # noqa: F401
from tests.integration.test_exploration_narrative_cantrips import cantrip_scene, endpoint  # noqa: F401
from tests.integration.test_ready_illusions import declaration, end_turn, movement, waiting_choice
from tests.integration.test_ready_trigger_choice import choice


pytestmark = pytest.mark.integration


async def equip(db, caster):
    await enable(db, caster)
    caster.equipment = {
        'weapons': [{'name': 'Dagger', 'equipped': True}],
        'gear': [{'name': 'Copper pin', 'exposed': True, 'instance_id': 'copper-pin'},
                 {'name': 'Hidden jewel', 'exposed': True, 'hidden': True, 'instance_id': 'private-gem'}],
    }
    await db.commit()


def item_key(view, target, name):
    return next(row['key'] for row in apparent(view, target)['items'] if row['description'] == name)


def physical_choice(view, name, description='佩着宽大的金色仪仗剑', outline='larger'):
    item = next(row for row in view['disguise_item_options'] if row['name'] == name)
    return {'item_id': item['item_id'], 'description': description, 'outline': outline}


async def test_item_touch_is_private_and_requires_a_real_outline_difference(
        client, db_session, two_observers, monkeypatch):
    session, caster, visitor, owner, guest = two_observers
    await equip(db_session, caster)
    other, other_headers = await add_witness(db_session, session, caster)
    before = await observe(client, session, caster, owner)
    assert [row['name'] for row in before['disguise_item_options']] == ['Copper pin', 'Dagger']
    await db_session.refresh(caster)
    assert 'instance_id' not in caster.equipment['weapons'][0]
    first_guest = await observe(client, session, visitor, guest)
    before_key = item_key(first_guest, caster, 'Dagger')
    larger = physical_choice(before, 'Dagger')
    cosmetic = physical_choice(before, 'Copper pin', '仿银色胸针', 'same')
    body = cast_command(before, caster,
        appearance={'height_inches': 0, 'build': 'same', 'outfit': 'ordinary', 'item_changes': [larger, cosmetic]})
    invalid = {**body, 'appearance': {**body['appearance'], 'item_changes': [
        {**cosmetic, 'item_id': 'private-gem'}]}}
    response = await client.post(endpoint(session), headers=owner, json=invalid)
    assert response.status_code == 400
    await db_session.refresh(caster)
    assert caster.spell_slots['1st'] == 2 and 'instance_id' not in caster.equipment['weapons'][0]
    cast = await submit(client, session, owner, body)
    assert larger['description'] not in cast.text and larger['item_id'] not in cast.text
    assert (await submit(client, session, owner, body)).content == cast.content
    guest_view = await observe(client, session, visitor, guest)
    initial_key = item_key(guest_view, caster, larger['description'])
    assert initial_key != before_key
    assert larger['item_id'] not in str(guest_view) and not any(s in str(guest_view)
        for s in ('Dagger', 'Copper pin', 'Hidden jewel', 'private-gem'))
    dice = dice_spy(monkeypatch)
    first = interaction(guest_view, visitor, caster, 'touch', item_key=item_key(guest_view, caster, cosmetic['description']))
    assert '没有提供' in (await submit(client, session, guest, first)).json()['narration']
    guest_view = await observe(client, session, visitor, guest)
    request = interaction(guest_view, visitor, caster, 'touch', item_key=initial_key)
    denied = await client.post(endpoint(session), headers=other_headers, json=request)
    assert denied.status_code == 403
    touched = await submit(client, session, guest, request)
    assert '手穿过了所见边缘' in touched.json()['narration'] and 'investigation' not in touched.json()
    assert (await submit(client, session, guest, request)).content == touched.content
    after = await observe(client, session, visitor, guest)
    assert apparent(after, caster)['discerned'] and item_key(after, caster, 'Dagger') == initial_key
    assert item_key(await observe(client, session, other, other_headers), caster, larger['description']) == initial_key
    assert not dice.call_count
    await db_session.refresh(caster)
    weapon, = caster.equipment['weapons']
    assert weapon['name'] == 'Dagger' and weapon['equipped']
    assert weapon['instance_id'].startswith('item_') and weapon['instance_id'] != larger['item_id']
    assert caster.spell_slots['1st'] == 1


@pytest.mark.parametrize('release', ['direct', 'ready'])
async def test_battle_uses_current_possession_and_same_physical_instance(
        client, db_session, two_observers, release):
    session, caster, visitor, owner, guest = two_observers
    await equip(db_session, caster)
    combat = await open_battle(client, db_session, two_observers)
    view = await observe(client, session, caster, owner)
    smaller = physical_choice(view, 'Dagger', '看起来只有一根银针长', 'smaller')
    url = f'/game/combat/{session.id}'
    ready = release == 'ready'
    body = (declaration(caster, combat, visitor.id, 'disguise') if ready
        else command(caster, combat, build='same'))
    body['disguise_cast']['appearance'].update(height_inches=0, build='same', outfit='ordinary', item_changes=[smaller])
    route = url+('/ready-action' if ready else '/spell')
    result = await send(client, route, owner, body)
    assert not any(value in result.text for value in (smaller['description'], smaller['item_id']))
    assert (await send(client, route, owner, body)).content == result.content
    for row in (caster, session, combat):
        await db_session.refresh(row)
    real_item_id = caster.equipment['weapons'][0]['instance_id']
    assert real_item_id.startswith('item_') and real_item_id != smaller['item_id']
    if not ready:
        view = await observe(client, session, visitor, guest)
        stale_item = item_key(view, caster, smaller['description'])
    ground = drop_held_item(session=session, combat=combat, entity=caster, item_id=real_item_id, source='voluntary')
    await db_session.commit()
    await end_turn(client, url, owner, combat)
    await db_session.refresh(combat)

    if ready:
        await send(client, url+'/move', guest, movement(combat, visitor, 3))
        ready_choice = await waiting_choice(client, url, owner, caster)
        await send(client, url+'/reaction', owner, choice(caster, combat, ready_choice, 'ready_spell'))
        for row in (caster, session, combat):
            await db_session.refresh(row)
    lost = await observe(client, session, visitor, guest)
    assert smaller['description'] not in str(apparent(lost, caster))
    if not ready:
        stale = battle_action(lost, visitor, caster, 'touch', item_key=stale_item)
        refused = await client.post(endpoint(session), headers=guest, json=stale)
        assert refused.status_code == 409
        await db_session.refresh(combat)
        assert not get_turn_state(combat, visitor.id)['action_used']
        picked = pickup_ground_item(session=session, combat=combat, entity=visitor, ground_item_id=ground['ground_item_id'])
        assert picked['item_id'] == real_item_id
        await db_session.commit()
        assert item_key(await observe(client, session, caster, owner), visitor, 'Dagger')
    effect = read_gameplay_state(session).adjudication.disguises[caster.id]
    assert effect.appearance.item_changes[0].item_id == real_item_id and caster.spell_slots['1st'] == 1


async def test_combat_contact_costs_one_action_and_distinguishes_smaller_outline(client, db_session, two_observers):
    session, caster, visitor, owner, guest = two_observers
    await equip(db_session, caster)
    combat = await open_battle(client, db_session, two_observers)
    before = await observe(client, session, caster, owner)
    change = physical_choice(before, 'Dagger', '像一枚小别针', 'smaller')
    body = command(caster, combat, build='same')
    body['disguise_cast']['appearance'].update(height_inches=0, outfit='ordinary', item_changes=[change])
    url = f'/game/combat/{session.id}'
    await send(client, url+'/spell', owner, body)
    await db_session.refresh(combat)
    await end_turn(client, url, owner, combat)
    await db_session.refresh(combat)
    projection = await observe(client, session, visitor, guest)
    request = battle_action(projection, visitor, caster, 'touch',
        item_key=item_key(projection, caster, change['description']))
    touched = await submit(client, session, guest, request)
    assert '手提前碰到了实际边缘' in touched.json()['narration']
    assert (await submit(client, session, guest, request)).content == touched.content
    await db_session.refresh(combat)
    turn = get_turn_state(combat, visitor.id)
    assert turn['action_used'] and not turn.get('object_interaction_used')


async def test_packed_then_drawn_and_transferred_uses_the_current_holder(client, db_session, two_observers):
    session, caster, visitor, owner, guest = two_observers
    await equip(db_session, caster)
    caster.equipment = {**caster.equipment, 'weapons': [{'name': 'Dagger', 'equipped': False}]}
    await db_session.commit()
    view = await observe(client, session, caster, owner)
    change = physical_choice(view, 'Dagger')
    body = cast_command(view, caster,
        appearance={'height_inches': 0, 'build': 'same', 'outfit': 'ordinary', 'item_changes': [change]})
    await submit(client, session, owner, body)

    async def hold(actor, headers, held):
        await db_session.refresh(actor)
        await db_session.refresh(session)
        req = {'item_name': 'Dagger', 'item_index': 0, 'item_category': 'weapon', 'held': held,
            'item_snapshot': actor.equipment['weapons'][0], 'request_id': str(uuid4()),
            'expected_session_revision': session.session_revision}
        return await send(client, f'/characters/{actor.id}/held-item', headers, req)

    projection = await observe(client, session, visitor, guest)
    assert change['description'] not in str(apparent(projection, caster))
    draw = await hold(caster, owner, True)
    real_item_id = draw.json()['item_id']
    assert real_item_id.startswith('item_') and real_item_id != change['item_id']
    assert item_key(await observe(client, session, visitor, guest), caster, change['description'])
    await hold(caster, owner, False)
    await db_session.refresh(session)
    transfer = {'item_name': 'Dagger', 'item_category': 'weapon', 'target_character_id': visitor.id,
        'request_id': str(uuid4()), 'expected_session_revision': session.session_revision}
    await send(client, f'/characters/{caster.id}/transfer-item', owner, transfer)
    drawn = await hold(visitor, guest, True)
    assert drawn.json()['item_id'] == real_item_id
    assert item_key(await observe(client, session, caster, owner), visitor, 'Dagger')
    await hold(visitor, guest, False)
    await db_session.refresh(session)
    returned = {**transfer, 'target_character_id': caster.id, 'request_id': str(uuid4()),
        'expected_session_revision': session.session_revision}
    await send(client, f'/characters/{visitor.id}/transfer-item', guest, returned)
    assert (await hold(caster, owner, True)).json()['item_id'] == real_item_id
    assert item_key(await observe(client, session, visitor, guest), caster, change['description'])


async def test_new_legacy_lookalike_cannot_reuse_the_first_item_identity(client, db_session, two_observers):
    session, caster, visitor, owner, guest = two_observers
    await equip(db_session, caster)
    view = await observe(client, session, caster, owner)
    change = physical_choice(view, 'Dagger')
    first = cast_command(view, caster,
        appearance={'height_inches': 0, 'build': 'same', 'outfit': 'ordinary', 'item_changes': [change]})
    await submit(client, session, owner, first)
    shown = await observe(client, session, visitor, guest)
    old_key = item_key(shown, caster, change['description'])
    await db_session.refresh(caster)
    real = caster.equipment['weapons'][0]
    visitor.equipment = {'weapons': [real]}
    caster.equipment = {**caster.equipment, 'weapons': [{'name': 'Dagger', 'equipped': True}]}
    await db_session.commit()
    before = await observe(client, session, visitor, guest)
    assert item_key(before, caster, 'Dagger') != old_key
    stale = interaction(before, visitor, caster, 'touch', item_key=old_key)
    assert (await client.post(endpoint(session), headers=guest, json=stale)).status_code == 409
    view = await observe(client, session, caster, owner)
    assert physical_choice(view, 'Dagger') == change  # Same visible legacy row and selection, different physical piece.
    second = cast_command(view, caster, appearance=first['appearance'])
    await submit(client, session, owner, second)
    await db_session.refresh(caster)
    await db_session.refresh(visitor)
    assert caster.equipment['weapons'][0]['instance_id'] != visitor.equipment['weapons'][0]['instance_id']


@pytest.mark.parametrize('answer', ['decline', 'counterspell'])
async def test_exploration_counterspell_keeps_the_paid_item_binding(client, db_session, two_observers, answer):
    session, caster, reactor, owner, guest = two_observers
    await equip(db_session, caster)
    reactor.char_class, reactor.level = 'Wizard', 5
    reactor.derived = calc_derived(reactor.char_class, reactor.level, reactor.ability_scores)
    reactor.known_spells = reactor.prepared_spells = ['Counterspell']
    reactor.spell_slots = {'3rd': 1}
    await db_session.commit()
    view = await observe(client, session, caster, owner)
    change = physical_choice(view, 'Dagger')
    body = cast_command(view, caster,
        appearance={'height_inches': 0, 'build': 'same', 'outfit': 'ordinary', 'item_changes': [change]})
    waiting = await submit(client, session, owner, body)
    assert waiting.json()['status'] == 'pending_counterspell'
    await db_session.refresh(caster)
    real_id = caster.equipment['weapons'][0]['instance_id']
    assert real_id != change['item_id'] and caster.spell_slots['1st'] == 1
    shared = (await client.get(f'/game/sessions/{session.id}', headers=guest)).json()
    assert change['description'] not in str(shared)
    assert item_key(await observe(client, session, reactor, guest), caster, 'Dagger')
    prompt = shared['game_state']['pending_exploration_reaction']
    reaction = {'prompt_id': prompt['id'], 'character_id': reactor.id, 'reaction_type': answer}
    if answer == 'counterspell':
        reaction['spell_slot_level'] = 3
    route = f'/game/sessions/{session.id}/exploration-reaction'
    settled = await send(client, route, guest, reaction)
    assert (await send(client, route, guest, reaction)).content == settled.content
    receipt = await submit(client, session, owner, body)
    assert receipt.json()['status'] == ('resolved' if answer == 'decline' else 'countered')
    await db_session.refresh(session)
    effect = read_gameplay_state(session).adjudication.disguises.get(caster.id)
    if answer == 'decline':
        assert effect.appearance.item_changes[0].item_id == real_id
        assert item_key(await observe(client, session, reactor, guest), caster, change['description'])
    else:
        assert effect is None


async def test_spell_roll_rejects_invented_equipment_before_it_changes_state(client, db_session, two_observers):
    session, caster, _, owner, _ = two_observers
    await equip(db_session, caster)
    combat = await open_battle(client, db_session, two_observers)
    body = command(caster, combat)
    body['disguise_cast']['appearance']['item_changes'] = [{'item_id': 'not-mine', 'description': '军刀', 'outline': 'larger'}]
    refused = await client.post(f'/game/combat/{session.id}/spell-roll', headers=owner, json=body)
    assert refused.status_code == 400
    for row in (caster, combat):
        await db_session.refresh(row)
    assert caster.spell_slots['1st'] == 2 and 'instance_id' not in caster.equipment['weapons'][0]
    assert not get_turn_state(combat, caster.id).get('pending_spell')
