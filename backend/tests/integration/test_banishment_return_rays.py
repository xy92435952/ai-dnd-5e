"""A paid ray cannot roll the next ray across unfinished arrival consequences."""
import asyncio
from copy import deepcopy
from uuid import uuid4

import pytest

from services.combat_death_save_service import turn_token
from tests.integration.test_authoritative_combat_spells import spell_battle  # noqa: F401
from tests.integration.test_spell_hit_shield import shield_battle  # noqa: F401
from tests.integration.test_banishment_return_spells import setup, prepare
from tests.integration.test_indomitable_hazards import choice

pytestmark = pytest.mark.integration


async def stage(db, battle, mode='damage'):
    session, caster, combat, headers, body, ward = battle
    passenger, url = await setup(db, battle, 'save' if mode == 'concentration' else 'shield' if mode == 'shield' else 'damage',
        ready=mode == 'ready')
    body.update(spell_name='灼热射线', spell_level=2, target_ids=[ward.id, 'target', 'target'])
    body.pop('aoe_center', None)
    if mode == 'rebuke':
        ward.known_spells = ['Hellish Rebuke']
    await db.commit()
    return passenger, url


@pytest.mark.parametrize('mode', ['damage', 'shield', 'concentration', 'rebuke', 'ready'])
async def test_first_ray_waits_for_return_before_retaliation_and_remaining_rays(client, db_session,
        shield_battle, combat_server_dice, mode):
    session, caster, combat, headers, _, ward = shield_battle
    passenger, url = await stage(db_session, shield_battle, mode)
    combat_server_dice(d20=[15, 1, 1], damage=[3])
    confirm = await prepare(client, shield_battle, url)
    first = await client.post(url+'/spell-confirm', headers=headers, json=confirm)
    assert first.status_code == 200, first.text
    current, answers = first.json(), []
    if mode in {'shield', 'concentration'}:
        snapshot = (await client.get(url, headers=headers)).json()
        prompt = snapshot['turn_states'][ward.id]['pending_attack_reaction' if mode == 'shield' else 'pending_indomitable']
        earlier = choice(ward, combat, prompt, 'decline')
        if mode == 'shield':
            earlier['target_id'] = caster.id
        reply = await client.post(url+'/reaction', headers=headers, json=earlier)
        assert reply.status_code == 200, reply.text
        current = reply.json()
        answers.append(earlier)
    assert current['return_spell'] and current['reaction_prompt']['reactor_character_id'] == passenger.id, current
    for entity in (ward, passenger, caster, session, combat):
        await db_session.refresh(entity)
    assert ward.hp_current == 94 and passenger.hp_current == 60 and caster.spell_slots['2nd'] == 1
    assert session.game_state['enemies'][0]['hp_current'] == 100
    seq = combat.turn_states[caster.id]['pending_spell']['ray_sequence']
    assert seq['index'] == 0 and not seq['results']
    paid = deepcopy(combat.turn_states[caster.id]['pending_spell']['ray_damage']['application'])
    token = turn_token(combat)
    snapshot = await client.get(url, headers=headers)
    for private in ('ray_pending', 'ray_cast_state', 'ray_damage', '_banishment_return_command', 'return_event_id'):
        assert private not in snapshot.text
    answer = choice(passenger, combat, current['reaction_prompt'], 'decline')
    answers.append(answer)
    combat_server_dice(d20=[15], damage=[3])
    replies = await asyncio.gather(*(client.post(url+'/reaction', headers=headers, json=answer) for _ in range(2)))
    assert all(reply.status_code == 200 for reply in replies), [reply.text for reply in replies]
    assert replies[0].json() == replies[1].json()
    current = replies[0].json()
    if mode in {'rebuke', 'ready'}:
        assert current['reaction_prompt']['reactor_character_id'] == ward.id, current
        await db_session.refresh(session)
        assert session.game_state['enemies'][0]['hp_current'] == 100
        next_choice = choice(ward, combat, current['reaction_prompt'], 'ready_move' if mode == 'ready' else 'decline')
        if mode == 'rebuke':
            next_choice['target_id'] = caster.id
        answers.append(next_choice)
        result = await client.post(url+'/reaction', headers=headers, json=next_choice)
        assert result.status_code == 200, result.text
        current = result.json()
    assert not current['pending_save'] and not current['reaction_prompt'], current
    root = await client.post(url+'/spell-confirm', headers=headers, json=confirm)
    assert root.status_code == 200 and not root.json()['pending_save'], root.text
    rays = root.json()['dice_detail']['rays']
    assert len(rays) == 3 and [ray['attack_roll']['d20'] for ray in rays] == [15, 15, 15]
    assert rays[0]['dice_detail'] == paid['dice_detail']
    for entity in (ward, passenger, caster, session, combat):
        await db_session.refresh(entity)
    assert ward.hp_current == 94 and passenger.hp_current == 57 and caster.spell_slots['2nd'] == 1
    assert session.game_state['enemies'][0]['hp_current'] == 88 and turn_token(combat) == token
    assert not combat.turn_states[caster.id].get('pending_spell')
    for answer in answers:
        replay = await client.post(url+'/reaction', headers=headers, json=answer)
        assert replay.status_code == 200 and not replay.json()['pending_save'], replay.text
        assert not replay.json()['reaction_prompt']


@pytest.mark.parametrize('phase', ['cast', 'shield', 'concentration', 'arrival', 'rebuke'])
@pytest.mark.parametrize('after_commit', [False, True])
async def test_ray_return_transactions_retry_from_the_last_committed_boundary(client, db_session,
        shield_battle, combat_server_dice, monkeypatch, phase, after_commit):
    import importlib
    session, caster, combat, headers, _, ward = shield_battle
    passenger, url = await stage(db_session, shield_battle, phase)
    combat_server_dice(d20=[15, 1, 1], damage=[3])
    confirm = await prepare(client, shield_battle, url)
    endpoint, request, module_name = '/spell-confirm', confirm, 'api.combat.spell_rolls'
    if phase != 'cast':
        first = await client.post(url+endpoint, headers=headers, json=request)
        assert first.status_code == 200, first.text
        prompt = first.json()['reaction_prompt']
        if phase in {'shield', 'concentration'}:
            snapshot = (await client.get(url, headers=headers)).json()
            prompt = snapshot['turn_states'][ward.id]['pending_attack_reaction' if phase == 'shield' else 'pending_indomitable']
        if phase == 'rebuke':
            arrival = await client.post(url+'/reaction', headers=headers, json=choice(passenger, combat, prompt, 'decline'))
            assert arrival.status_code == 200, arrival.text
            prompt = arrival.json()['reaction_prompt']
        owner = passenger if phase == 'arrival' else ward
        endpoint, request = '/reaction', choice(owner, combat, prompt, 'decline')
        if phase in {'shield', 'rebuke'}:
            request['target_id'] = caster.id
        module_name = ('services.state_revision_service' if phase == 'arrival' else
            'services.combat_ray_aftermath_service' if phase == 'rebuke' else 'services.combat_ray_spell_service')
    module = importlib.import_module(module_name)
    # resume_ray_reaction imports commit_revisioned at the boundary.
    if phase in {'shield', 'concentration'}:
        module = importlib.import_module('services.state_revision_service')
    commit = module.commit_revisioned
    for entity in (caster, ward, passenger, session, combat):
        await db_session.refresh(entity)
    before = (caster.hp_current, ward.hp_current, passenger.hp_current, deepcopy(caster.spell_slots),
        deepcopy(session.game_state), deepcopy(combat.turn_states))
    async def fault(db, session, **kwargs):
        if after_commit:
            await commit(db, session, **kwargs)
        raise RuntimeError('ray return commit fault')
    monkeypatch.setattr(module, 'commit_revisioned', fault)
    # The unpaid proposal defers its first attack until confirmation. Keep
    # that hit before the original concentration/arrival failures.
    combat_server_dice(d20=[15, 1, 1] if phase == 'cast' else
        [1] if phase in {'shield', 'concentration'} else [15], damage=[3])
    with pytest.raises(RuntimeError, match='ray return commit fault'):
        await client.post(url+endpoint, headers=headers, json=request)
    monkeypatch.setattr(module, 'commit_revisioned', commit)
    for entity in (caster, ward, passenger, session, combat):
        await db_session.refresh(entity)
    if not after_commit:
        assert before == (caster.hp_current, ward.hp_current, passenger.hp_current, caster.spell_slots,
            session.game_state, combat.turn_states)
    combat_server_dice(d20=[15, 1, 1] if phase == 'cast' else
        [1] if phase in {'shield', 'concentration'} else [15], damage=[3])
    replies = await asyncio.gather(*(client.post(url+endpoint, headers=headers, json=request) for _ in range(2)))
    assert all(reply.status_code == 200 for reply in replies), [reply.text for reply in replies]
    assert replies[0].json() == replies[1].json()
    if phase in {'cast', 'shield', 'concentration'}:
        combat_server_dice(d20=[15], damage=[3])
        arrived = await client.post(url+'/reaction', headers=headers,
            json=choice(passenger, combat, replies[0].json()['reaction_prompt'], 'decline'))
        assert arrived.status_code == 200, arrived.text
    final = (await client.post(url+'/spell-confirm', headers=headers, json=confirm)).json()
    assert not final['pending_save'] and not final['reaction_prompt']
    assert len(final['dice_detail']['rays']) == 3
    for entity in (caster, ward, passenger, session):
        await db_session.refresh(entity)
    assert caster.spell_slots['2nd'] == 1 and ward.hp_current == 94 and passenger.hp_current == 57
    assert session.game_state['enemies'][0]['hp_current'] == 88


@pytest.mark.parametrize('stop', [False, True])
async def test_arrival_hands_back_to_sequential_target_choice(client, db_session, shield_battle, combat_server_dice, stop):
    session, caster, combat, headers, body, ward = shield_battle
    passenger, url = await stage(db_session, shield_battle)
    body.update(target_ids=[ward.id], ray_targeting='sequential')
    combat_server_dice(d20=[15, 1, 1], damage=[3])
    confirm = await prepare(client, shield_battle, url)
    first = await client.post(url+'/spell-confirm', headers=headers, json=confirm)
    assert first.status_code == 200, first.text
    arrival = choice(passenger, combat, first.json()['reaction_prompt'], 'decline')
    returned = await client.post(url+'/reaction', headers=headers, json=arrival)
    assert returned.status_code == 200, returned.text
    prompt = returned.json()['reaction_prompt']
    assert prompt['trigger'] == 'ray_target_choice' and prompt['reactor_character_id'] == caster.id
    combat_server_dice(d20=[15], damage=[3])
    choices = []
    for index in range(1 if stop else 2):
        answer = {**choice(caster, combat, prompt, 'decline' if stop else 'ray_target'),
            'target_id': None if stop else passenger.id}
        choices.append(answer)
        reply = await client.post(url+'/reaction', headers=headers, json=answer)
        assert reply.status_code == 200, reply.text
        prompt = reply.json()['reaction_prompt']
    assert not prompt
    root = (await client.post(url+'/spell-confirm', headers=headers, json=confirm)).json()
    assert len(root['dice_detail']['rays']) == (1 if stop else 3)
    for entity in (passenger, caster):
        await db_session.refresh(entity)
    assert passenger.hp_current == (57 if stop else 45) and caster.spell_slots['2nd'] == 1
    for answer in [arrival, *choices]:
        old = await client.post(url+'/reaction', headers=headers, json=answer)
        assert old.status_code == 200 and not old.json()['reaction_prompt'] and not old.json()['pending_save'], old.text


@pytest.mark.parametrize('automatic', [False, True])
async def test_return_then_rebuke_incapacitates_caster_before_next_ray(client, db_session, shield_battle,
        combat_server_dice, automatic):
    session, caster, combat, headers, _, ward = shield_battle
    passenger, url = await stage(db_session, shield_battle, 'rebuke')
    caster.hp_current = 1
    if automatic:
        passenger.class_resources = {**passenger.class_resources, 'indomitable_remaining': 0}
    await db_session.commit()
    combat_server_dice(d20=[15, 1, 1], damage=[3])
    confirm = await prepare(client, shield_battle, url)
    first = await client.post(url+'/spell-confirm', headers=headers, json=confirm)
    assert first.status_code == 200, first.text
    current = first.json()
    if not automatic:
        arrived = await client.post(url+'/reaction', headers=headers,
            json=choice(passenger, combat, current['reaction_prompt'], 'decline'))
        assert arrived.status_code == 200, arrived.text
        current = arrived.json()
    assert current['reaction_prompt']['reactor_character_id'] == ward.id
    combat_server_dice(d20=[1], damage=[3])
    answer = {**choice(ward, combat, current['reaction_prompt'], 'hellish_rebuke'), 'target_id': caster.id}
    last = await client.post(url+'/reaction', headers=headers, json=answer)
    assert last.status_code == 200 and not last.json()['reaction_prompt'], last.text
    root = (await client.post(url+'/spell-confirm', headers=headers, json=confirm)).json()
    assert len(root['dice_detail']['rays']) == 1
    assert root['dice_detail']['interrupted']['remaining_rays'] == 2
    for entity in (caster, ward, passenger, session):
        await db_session.refresh(entity)
    assert caster.hp_current == 0 and caster.spell_slots['2nd'] == 1
    assert ward.hp_current == 94 and passenger.hp_current == 57 and ward.spell_slots['1st'] == 2
    assert session.game_state['enemies'][0]['hp_current'] == 100
    assert (await client.post(url+'/reaction', headers=headers, json=answer)).json() == last.json()


@pytest.mark.parametrize('enemy', [False, True])
async def test_later_ray_creates_a_second_arrival_and_advances_earlier_receipts(client, db_session,
        shield_battle, combat_server_dice, enemy):
    from models import Character
    from services.character_control_service import set_character_control
    from services.combat_banishment_service import begin_banishment
    session, caster, combat, headers, body, ward = shield_battle
    passenger, url = await stage(db_session, shield_battle)
    second = Character(id=str(uuid4()), session_id=session.id, user_id=caster.user_id, is_player=False,
        name='Second traveler', race='Human', char_class='Fighter', level=13, hp_current=60,
        ability_scores=deepcopy(ward.ability_scores), derived={'hp_max': 60, 'ac': 15, 'speed': 30},
        conditions=[], condition_durations={}, class_resources={'indomitable_remaining': 2, 'native_plane': 'astral'})
    db_session.add(second)
    session.game_state = {**session.game_state, 'companion_ids': [ward.id, passenger.id, second.id]}
    set_character_control(session, second, user_id=caster.user_id)
    combat.entity_positions = {**combat.entity_positions, second.id: {'x': 8, 'y': 5}}
    combat.turn_order = [*combat.turn_order, {'character_id': second.id, 'name': second.name}]
    combat.grid_data = {**combat.grid_data, '8_5': deepcopy(combat.grid_data['7_5'])}
    if enemy:
        source_id = 'target'
        session.game_state = {**session.game_state, 'enemies': [
            {**session.game_state['enemies'][0], 'concentration': 'Banishment'}]}
    else:
        source = Character(id=str(uuid4()), session_id=session.id, user_id=caster.user_id, is_player=False,
            name='Second banisher', race='Human', char_class='Wizard', level=9, hp_current=100,
            ability_scores=deepcopy(ward.ability_scores), derived=deepcopy(ward.derived),
            conditions=[], condition_durations={}, concentration='Banishment', class_resources={})
        source_id = source.id
        db_session.add(source)
        session.game_state = {**session.game_state, 'companion_ids': [ward.id, passenger.id, second.id, source.id]}
        set_character_control(session, source, user_id=caster.user_id)
        combat.entity_positions = {**combat.entity_positions, source.id: {'x': 6, 'y': 6}}
        combat.turn_order = [*combat.turn_order, {'character_id': source.id, 'name': source.name}]
    await begin_banishment(db_session, session=session, combat=combat, caster_id=source_id,
        target_ids=[second.id], spell_level=4, cast_id='second-ray-return')
    body['target_ids'] = [ward.id, source_id, 'target']
    await db_session.commit()
    combat_server_dice(d20=[15, 1, 1], damage=[3])
    confirm = await prepare(client, shield_battle, url)
    first = await client.post(url+'/spell-confirm', headers=headers, json=confirm)
    assert first.status_code == 200, first.text
    first_choice = choice(passenger, combat, first.json()['reaction_prompt'], 'decline')
    combat_server_dice(d20=[15, 1, 1], damage=[3])
    middle = await client.post(url+'/reaction', headers=headers, json=first_choice)
    assert middle.status_code == 200, middle.text
    assert middle.json()['reaction_prompt']['reactor_character_id'] == second.id
    await db_session.refresh(session)
    assert session.game_state['enemies'][0]['hp_current'] == (94 if enemy else 100)
    replay = await client.post(url+'/reaction', headers=headers, json=first_choice)
    assert replay.json() == middle.json()
    second_choice = choice(second, combat, middle.json()['reaction_prompt'], 'decline')
    combat_server_dice(d20=[15], damage=[3])
    last = await client.post(url+'/reaction', headers=headers, json=second_choice)
    assert last.status_code == 200 and not last.json()['reaction_prompt'], last.text
    root = (await client.post(url+'/spell-confirm', headers=headers, json=confirm)).json()
    assert len(root['dice_detail']['rays']) == 3
    hazards = root['banishment_return']['hazards']
    assert len(hazards) == 2 and {row['target_id'] for row in hazards} == {passenger.id, second.id}
    for entity in (caster, passenger, second, session):
        await db_session.refresh(entity)
    assert passenger.hp_current == second.hp_current == 57 and caster.spell_slots['2nd'] == 1
    assert session.game_state['enemies'][0]['hp_current'] == (88 if enemy else 94)
    for answer in (first_choice, second_choice):
        old = await client.post(url+'/reaction', headers=headers, json=answer)
        assert old.status_code == 200 and not old.json()['pending_save'] and not old.json()['reaction_prompt'], old.text
        assert old.json()['banishment_return']['hazards'] == hazards


async def test_rebuke_can_cause_another_return_before_the_remaining_rays(client, db_session,
        shield_battle, combat_server_dice):
    from models import Character
    from services.character_control_service import set_character_control
    from services.combat_banishment_service import begin_banishment
    session, caster, combat, headers, _, ward = shield_battle
    passenger, url = await stage(db_session, shield_battle, 'rebuke')
    second = Character(id=str(uuid4()), session_id=session.id, user_id=caster.user_id, is_player=False,
        name='Caster captive', race='Human', char_class='Fighter', level=13, hp_current=60,
        ability_scores=deepcopy(ward.ability_scores), derived={'hp_max': 60, 'ac': 15, 'speed': 30},
        conditions=[], condition_durations={}, class_resources={'indomitable_remaining': 2, 'native_plane': 'astral'})
    db_session.add(second)
    caster.hp_current, caster.concentration = 100, 'Banishment'
    session.game_state = {**session.game_state, 'companion_ids': [ward.id, passenger.id, second.id]}
    set_character_control(session, second, user_id=caster.user_id)
    combat.entity_positions = {**combat.entity_positions, second.id: {'x': 8, 'y': 5}}
    combat.turn_order = [*combat.turn_order, {'character_id': second.id, 'name': second.name}]
    combat.grid_data = {**combat.grid_data, '8_5': deepcopy(combat.grid_data['7_5'])}
    await begin_banishment(db_session, session=session, combat=combat, caster_id=caster.id,
        target_ids=[second.id], spell_level=4, cast_id='rebuke-ray-return')
    await db_session.commit()
    combat_server_dice(d20=[15, 1, 1], damage=[3])
    confirm = await prepare(client, shield_battle, url)
    first = await client.post(url+'/spell-confirm', headers=headers, json=confirm)
    assert first.status_code == 200, first.text
    arrival = choice(passenger, combat, first.json()['reaction_prompt'], 'decline')
    returned = await client.post(url+'/reaction', headers=headers, json=arrival)
    assert returned.status_code == 200, returned.text
    combat_server_dice(d20=[1], damage=[3])
    rebuke = {**choice(ward, combat, returned.json()['reaction_prompt'], 'hellish_rebuke'), 'target_id': caster.id}
    waiting = await client.post(url+'/reaction', headers=headers, json=rebuke)
    assert waiting.status_code == 200, waiting.text
    assert waiting.json()['reaction_prompt']['reactor_character_id'] == second.id, waiting.text
    for entity in (caster, session):
        await db_session.refresh(entity)
    assert caster.hp_current == 94 and caster.concentration is None
    assert session.game_state['enemies'][0]['hp_current'] == 100
    second_choice = choice(second, combat, waiting.json()['reaction_prompt'], 'decline')
    combat_server_dice(d20=[15], damage=[3])
    done = await client.post(url+'/reaction', headers=headers, json=second_choice)
    assert done.status_code == 200 and not done.json()['reaction_prompt'], done.text
    root = (await client.post(url+'/spell-confirm', headers=headers, json=confirm)).json()
    assert len(root['dice_detail']['rays']) == 3 and len(root['banishment_return']['hazards']) == 2
    for entity in (caster, ward, passenger, second, session):
        await db_session.refresh(entity)
    assert caster.hp_current == 94 and caster.spell_slots['2nd'] == 1 and ward.spell_slots['1st'] == 2
    assert passenger.hp_current == second.hp_current == 57 and session.game_state['enemies'][0]['hp_current'] == 88
    for answer in (arrival, rebuke, second_choice):
        old = await client.post(url+'/reaction', headers=headers, json=answer)
        assert old.status_code == 200 and not old.json()['reaction_prompt'] and not old.json()['pending_save'], old.text
        assert len(old.json()['banishment_return']['hazards']) == 2


async def test_ray_return_uses_current_controller_for_http_and_ws(client, db_session,
        shield_battle, combat_server_dice, monkeypatch):
    from datetime import datetime
    from unittest.mock import AsyncMock
    from api.auth import create_token
    from models import User, SessionMember
    from services.character_control_service import set_character_control
    from services.ws_manager import ws_manager
    session, caster, combat, headers, _, _ = shield_battle
    passenger, url = await stage(db_session, shield_battle)
    guest = User(id=str(uuid4()), username='ray-return-guest', password_hash='unused')
    db_session.add(guest)
    await db_session.flush()
    session.is_multiplayer, session.host_user_id = True, caster.user_id
    passenger.user_id, passenger.is_player = guest.id, True
    set_character_control(session, passenger, user_id=guest.id)
    db_session.add_all([SessionMember(session_id=session.id, user_id=caster.user_id, character_id=caster.id,
        role='host', last_seen_at=datetime.utcnow()), SessionMember(session_id=session.id, user_id=guest.id,
        character_id=passenger.id, role='player', last_seen_at=datetime.utcnow())])
    await db_session.commit()
    guest_headers = {'Authorization': f'Bearer {create_token(guest.id, guest.username)}'}
    sent = AsyncMock()
    monkeypatch.setattr(ws_manager, 'send_to_user', sent)
    monkeypatch.setattr(ws_manager, 'online_users', AsyncMock(return_value=[caster.user_id, guest.id]))
    combat_server_dice(d20=[15, 1, 1], damage=[3])
    confirm = await prepare(client, shield_battle, url)
    first = await client.post(url+'/spell-confirm', headers=headers, json=confirm)
    assert first.status_code == 200 and first.json()['pending_save'] and not first.json()['reaction_prompt'], first.text
    mine = await client.get(url, headers=guest_headers)
    answer = choice(passenger, combat, mine.json()['turn_states'][passenger.id]['pending_indomitable'], 'decline')
    assert (await client.post(url+'/reaction', headers=headers, json=answer)).status_code == 403
    for entity in (session, passenger):
        await db_session.refresh(entity)
    set_character_control(session, passenger, user_id=caster.user_id)
    await db_session.commit()
    assert (await client.post(url+'/reaction', headers=guest_headers, json=answer)).status_code == 403
    combat_server_dice(d20=[15], damage=[3])
    done = await client.post(url+'/reaction', headers=headers, json=answer)
    assert done.status_code == 200 and not done.json()['reaction_prompt'], done.text
    assert (await client.post(url+'/reaction', headers=guest_headers, json=answer)).status_code == 403
    packets = [call.args[2] for call in sent.await_args_list]
    assert packets and any(packet.get('reaction_prompt') for packet in packets)
    for packet in [first.json(), mine.json(), done.json(), *packets]:
        for private in ('_concentration_instance', '_banishment_return_command', 'return_event_id',
                'ray_pending', 'ray_cast_state', 'ray_damage', 'ray_after_origin'):
            assert private not in str(packet)


async def test_target_selected_after_arrival_can_offer_another_characters_shield(client, db_session,
        shield_battle, combat_server_dice):
    session, caster, combat, headers, body, ward = shield_battle
    passenger, url = await stage(db_session, shield_battle)
    body.update(target_ids=[ward.id], ray_targeting='sequential')
    passenger.known_spells = ['Shield']
    await db_session.commit()
    combat_server_dice(d20=[15, 1, 1], damage=[3])
    confirm = await prepare(client, shield_battle, url)
    first = await client.post(url+'/spell-confirm', headers=headers, json=confirm)
    assert first.status_code == 200, first.text
    arrival = choice(passenger, combat, first.json()['reaction_prompt'], 'decline')
    returned = await client.post(url+'/reaction', headers=headers, json=arrival)
    assert returned.status_code == 200, returned.text
    combat_server_dice(d20=[15], damage=[3])
    selected = {**choice(caster, combat, returned.json()['reaction_prompt'], 'ray_target'), 'target_id': passenger.id}
    defense = await client.post(url+'/reaction', headers=headers, json=selected)
    assert defense.status_code == 200, defense.text
    assert defense.json()['reaction_prompt']['reactor_character_id'] == passenger.id
    assert defense.json()['pending_defense']
    declined = {**choice(passenger, combat, defense.json()['reaction_prompt'], 'decline'), 'target_id': caster.id}
    third = await client.post(url+'/reaction', headers=headers, json=declined)
    assert third.status_code == 200 and third.json()['reaction_prompt']['trigger'] == 'ray_target_choice', third.text
    stop = {**choice(caster, combat, third.json()['reaction_prompt'], 'decline'), 'target_id': None}
    done = await client.post(url+'/reaction', headers=headers, json=stop)
    assert done.status_code == 200 and not done.json()['reaction_prompt'], done.text
    for answer in (arrival, selected, declined, stop):
        old = await client.post(url+'/reaction', headers=headers, json=answer)
        assert old.status_code == 200 and not old.json()['pending_defense'] and not old.json()['pending_save'], old.text
    await db_session.refresh(passenger)
    assert passenger.hp_current == 51 and passenger.spell_slots['1st'] == 1


@pytest.mark.parametrize('direct', [False, True])
async def test_automatic_arrival_uses_the_attack_roll_entry_and_finishes_one_cast(client, db_session,
        shield_battle, combat_server_dice, direct):
    from sqlalchemy import select
    from models import GameLog
    session, caster, combat, headers, body, ward = shield_battle
    passenger, url = await stage(db_session, shield_battle)
    passenger.class_resources = {**passenger.class_resources, 'indomitable_remaining': 0}
    await db_session.commit()
    combat_server_dice(d20=[15, 1, 1, 15, 15], damage=[3])
    request, endpoint = (body, '/spell') if direct else (await prepare(client, shield_battle, url), '/spell-confirm')
    first = await client.post(url+endpoint, headers=headers, json=request)
    if direct:
        # The compatibility route intentionally rejects attack-roll spells.
        assert first.status_code == 400, first.text
        for entity in (caster, ward, passenger):
            await db_session.refresh(entity)
        assert caster.spell_slots['2nd'] == 2 and ward.hp_current == 100 and passenger.hp_current == 60
        return
    assert first.status_code == 200 and not first.json()['reaction_prompt'], first.text
    assert len(first.json()['dice_detail']['rays']) == 3
    old = await client.post(url+endpoint, headers=headers, json=request)
    assert old.status_code == 200 and old.json() == first.json()
    for entity in (caster, ward, passenger, session):
        await db_session.refresh(entity)
    assert caster.spell_slots['2nd'] == 1 and ward.hp_current == 94 and passenger.hp_current == 57
    assert session.game_state['enemies'][0]['hp_current'] == 88
    logs = (await db_session.scalars(select(GameLog).where(GameLog.session_id == session.id))).all()
    assert len([log for log in logs if (log.dice_result or {}).get('rays')]) == 1


async def test_victory_cleanup_appends_arrivals_to_earlier_ray_return_history(client, db_session,
        shield_battle, combat_server_dice):
    from models import Character
    from services.character_control_service import set_character_control
    from services.combat_banishment_service import begin_banishment
    session, caster, combat, headers, _, ward = shield_battle
    passenger, url = await stage(db_session, shield_battle)
    second = Character(id=str(uuid4()), session_id=session.id, user_id=caster.user_id, is_player=False,
        name='Victory traveler', race='Human', char_class='Fighter', level=13, hp_current=60,
        ability_scores=deepcopy(ward.ability_scores), derived={'hp_max': 60, 'ac': 15, 'speed': 30},
        conditions=[], condition_durations={}, class_resources={'indomitable_remaining': 2, 'native_plane': 'astral'})
    db_session.add(second)
    session.game_state = {**session.game_state, 'companion_ids': [ward.id, passenger.id, second.id],
        'enemies': [{**session.game_state['enemies'][0], 'hp_current': 1, 'concentration': 'Banishment'}]}
    set_character_control(session, second, user_id=caster.user_id)
    combat.entity_positions = {**combat.entity_positions, second.id: {'x': 8, 'y': 5}}
    combat.turn_order = [*combat.turn_order, {'character_id': second.id, 'name': second.name}]
    combat.grid_data = {**combat.grid_data, '8_5': deepcopy(combat.grid_data['7_5'])}
    # The final ray must defeat the actual source. Encounter exit alone
    # preserves a living source and hands its still-active cast to the world.
    await begin_banishment(db_session, session=session, combat=combat, caster_id='target',
        target_ids=[second.id], spell_level=4, cast_id='victory-ray-return')
    await db_session.commit()
    combat_server_dice(d20=[15, 1, 1], damage=[3])
    confirm = await prepare(client, shield_battle, url)
    first = await client.post(url+'/spell-confirm', headers=headers, json=confirm)
    assert first.status_code == 200, first.text
    arrival = choice(passenger, combat, first.json()['reaction_prompt'], 'decline')
    combat_server_dice(d20=[15, 1], damage=[3])
    victory = await client.post(url+'/reaction', headers=headers, json=arrival)
    assert victory.status_code == 200, victory.text
    assert not victory.json()['combat_over'] and victory.json()['reaction_prompt']['reactor_character_id'] == second.id
    final_choice = choice(second, combat, victory.json()['reaction_prompt'], 'decline')
    done = await client.post(url+'/reaction', headers=headers, json=final_choice)
    assert done.status_code == 200 and done.json()['combat_over'], done.text
    for endpoint, request in [('/spell-confirm', confirm), ('/reaction', arrival), ('/reaction', final_choice)]:
        old = await client.post(url+endpoint, headers=headers, json=request)
        assert old.status_code == 200 and old.json()['combat_over'], old.text
        hazards = old.json()['banishment_return']['hazards']
        assert len(hazards) == 2 and {row['target_id'] for row in hazards} == {passenger.id, second.id}
    for entity in (caster, passenger, second):
        await db_session.refresh(entity)
    assert caster.spell_slots['2nd'] == 1 and passenger.hp_current == second.hp_current == 57
