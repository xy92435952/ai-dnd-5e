"""A completed cast resumes its arrivals without repeating its damage or cost."""
import asyncio
from copy import deepcopy
from uuid import uuid4

import pytest
from sqlalchemy import select

from models import Character, CombatState, GameLog
from services.character_control_service import set_character_control
from services.combat_banishment_service import begin_banishment, LEDGER_KEY
from services.combat_death_save_service import turn_token
from services.dnd_rules import calc_derived
from tests.integration.test_authoritative_combat_spells import spell_battle  # noqa: F401
from tests.integration.test_spell_hit_shield import shield_battle  # noqa: F401
from tests.integration.test_indomitable_hazards import choice

pytestmark = pytest.mark.integration


async def setup(db, battle, mode='damage', *, ready=False):
    session, caster, combat, headers, body, ward = battle
    caster.char_class, caster.subclass, caster.level = 'Wizard', None, 9
    caster.derived = calc_derived('Wizard', 9, caster.ability_scores)
    caster.known_spells = caster.prepared_spells = ['Magic Missile', 'Bless', 'Burning Hands', 'Scorching Ray']
    caster.spell_slots = {'1st': 3, '2nd': 2}
    ward.known_spells = ['Shield'] if mode == 'shield' else []
    ward.class_resources = {}
    ward.concentration = 'Banishment' if mode != 'replace' else None
    caster.concentration = 'Banishment' if mode == 'replace' else None
    if mode == 'save':
        ward.char_class, ward.level = 'Fighter', 13
        ward.derived = {**calc_derived('Fighter', 13, ward.ability_scores), 'hp_max': 100}
        ward.class_resources = {'indomitable_remaining': 2}
    set_character_control(session, ward, user_id=caster.user_id)
    passenger = Character(id=str(uuid4()), session_id=session.id, user_id=caster.user_id,
        is_player=False, name='Returned fighter', race='Human', char_class='Fighter', level=13,
        ability_scores=deepcopy(ward.ability_scores), derived={'hp_max': 60, 'ac': 15, 'speed': 30}, hp_current=60,
        class_resources={'indomitable_remaining': 2, 'native_plane': 'astral'},
        conditions=[], condition_durations={}, spell_slots={'1st': 1})
    db.add(passenger)
    session.game_state = {**session.game_state, 'companion_ids': [ward.id, passenger.id]}
    set_character_control(session, passenger, user_id=caster.user_id)
    combat.entity_positions = {**combat.entity_positions, passenger.id: {'x': 7, 'y': 5}}
    combat.turn_order = [*combat.turn_order, {'character_id': passenger.id, 'name': passenger.name}]
    combat.grid_data = {'7_5': {'type': 'hazard', 'label': 'Arrival fire', 'damage_dice': '1d6',
        'damage_type': 'fire', 'save_dc': 20, 'save_ability': 'dex', 'half_on_save': True}}
    if ready:
        from services.combat_ready_action_service import build_ready_move_payload
        combat.turn_states = {ward.id: {'ready_action': build_ready_move_payload(
            actor_id=ward.id, actor_name=ward.name, target_id=passenger.id, target_name=passenger.name,
            move_from={'x': 6, 'y': 5}, move_to={'x': 6, 'y': 4}, move_distance=1)}}
    await begin_banishment(db, session=session, combat=combat,
        caster_id=caster.id if mode == 'replace' else ward.id, target_ids=[passenger.id],
        spell_level=4, cast_id='spell-return')
    body.update(spell_name='祝福' if mode == 'replace' else '灼热之手' if mode == 'save' else '魔法飞弹',
        spell_level=1, target_ids=[caster.id if mode == 'replace' else ward.id])
    if mode == 'save':
        body['aoe_center'] = '6_5'
    await db.commit()
    return passenger, f'/game/combat/{session.id}'


async def prepare(client, battle, url):
    reply = await client.post(url+'/spell-roll', headers=battle[3], json=battle[4])
    assert reply.status_code == 200, reply.text
    return {'pending_spell_id': reply.json()['pending_spell_id']}


@pytest.mark.parametrize('mode', ['damage', 'replace', 'shield', 'save'])
@pytest.mark.parametrize('direct', [False, True])
async def test_cast_completion_keeps_damage_resources_and_receipts(client, db_session, shield_battle,
        combat_server_dice, mode, direct):
    session, caster, combat, headers, body, ward = shield_battle
    passenger, url = await setup(db_session, shield_battle, mode)
    command = body if direct else await prepare(client, shield_battle, url)
    endpoint = '/spell' if direct else '/spell-confirm'
    combat_server_dice(d20=[1], damage=[3])
    first = await client.post(url+endpoint, headers=headers, json=command)
    assert first.status_code == 200, first.text
    current, answers = first.json(), []
    if mode in {'shield', 'save'}:
        snapshot = (await client.get(url, headers=headers)).json()
        prompt = snapshot['turn_states'][ward.id]['pending_attack_reaction' if mode == 'shield' else 'pending_indomitable']
        answer = choice(ward, combat, prompt, 'decline')
        if mode == 'shield':
            answer['target_id'] = caster.id
        answers.append(answer)
        next_reply = await client.post(url+'/reaction', headers=headers, json=answer)
        assert next_reply.status_code == 200, next_reply.text
        current = next_reply.json()
    assert current['return_spell'] and current['pending_save'], current
    assert current['reaction_prompt']['reactor_character_id'] == passenger.id
    for entity in (caster, ward, passenger, combat):
        await db_session.refresh(entity)
    original_hp, original_slots, token = ward.hp_current, deepcopy(caster.spell_slots), turn_token(combat)
    assert caster.spell_slots['1st'] == 2 and passenger.hp_current == 60
    assert original_hp == (100 if mode == 'replace' else 91 if mode == 'save' else 88)
    root = (await client.post(url+endpoint, headers=headers, json=command)).json()
    original_dice = deepcopy(root['dice_result'])
    assert root['action'] == 'reaction_prompt' and root['return_spell']
    snapshot = (await client.get(url, headers=headers)).json()
    assert not snapshot['turn_states'][caster.id].get('pending_spell')
    assert '_banishment_return_command' not in str(snapshot) and 'return_event_id' not in str(snapshot)
    assert (await client.post(url+'/end-turn', headers=headers, json={'combat_id': combat.id,
        'request_id': str(uuid4()), 'expected_turn_token': token})).status_code == 409
    answers.append(choice(passenger, combat, current['reaction_prompt'], 'decline'))
    replies = await asyncio.gather(*(client.post(url+'/reaction', headers=headers, json=answers[-1]) for _ in range(2)))
    assert all(reply.status_code == 200 for reply in replies), [reply.text for reply in replies]
    assert replies[0].json() == replies[1].json()
    assert replies[0].json()['return_spell'] and not replies[0].json()['pending_save']
    for entity in (caster, ward, passenger, combat):
        await db_session.refresh(entity)
    assert caster.spell_slots == original_slots and ward.hp_current == original_hp
    assert passenger.hp_current == 57 and turn_token(combat) == token
    assert combat.turn_states[caster.id]['action_used'] and '_banishment_return_command' not in combat.grid_data
    assert combat.grid_data[LEDGER_KEY]['casts']['spell-return']['targets'][passenger.id]['return_event']['status'] == 'complete'
    final = await client.post(url+endpoint, headers=headers, json=command)
    assert final.status_code == 200 and final.json()['action'] == 'spell', final.text
    assert final.json()['dice_result'] == original_dice and not final.json()['reaction_prompt']
    for answer in answers:
        replay = await client.post(url+'/reaction', headers=headers, json=answer)
        assert replay.status_code == 200 and not replay.json()['pending_save'], replay.text
        assert not replay.json()['reaction_prompt']
    logs = (await db_session.scalars(select(GameLog).where(GameLog.session_id == session.id,
        GameLog.role == 'player'))).all()
    assert len([log for log in logs if 'dice' in (log.dice_result or {})]) == 1


@pytest.mark.parametrize('phase', ['cast', 'shield', 'save', 'arrival'])
@pytest.mark.parametrize('after_commit', [False, True])
async def test_return_spell_commit_faults_and_concurrent_retries(client, db_session, shield_battle,
        combat_server_dice, monkeypatch, phase, after_commit):
    import importlib
    session, caster, combat, headers, _, ward = shield_battle
    passenger, url = await setup(db_session, shield_battle, phase if phase in {'shield', 'save'} else 'damage')
    confirm = await prepare(client, shield_battle, url)
    endpoint, request = '/spell-confirm', confirm
    service = 'api.combat.spell_rolls'
    combat_server_dice(d20=[1], damage=[3])
    if phase != 'cast':
        first = await client.post(url+endpoint, headers=headers, json=request)
        assert first.status_code == 200, first.text
        snapshot = (await client.get(url, headers=headers)).json()
        owner = passenger if phase == 'arrival' else ward
        prompt = snapshot['turn_states'][owner.id]['pending_attack_reaction' if phase == 'shield' else 'pending_indomitable']
        endpoint, request = '/reaction', choice(owner, combat, prompt, 'decline')
        if phase == 'shield':
            request['target_id'] = caster.id
        service = ('services.combat_spell_hit_reaction_service' if phase == 'shield' else
            'services.combat_spell_save_decision_service' if phase == 'save' else 'services.state_revision_service')
    module = importlib.import_module(service)
    commit = module.commit_revisioned
    async def fault(db, session, **kwargs):
        if after_commit:
            await commit(db, session, **kwargs)
        raise RuntimeError('spell return commit fault')
    monkeypatch.setattr(module, 'commit_revisioned', fault)
    with pytest.raises(RuntimeError, match='spell return commit fault'):
        await client.post(url+endpoint, headers=headers, json=request)
    for entity in (caster, ward, passenger, combat):
        await db_session.refresh(entity)
    assert caster.spell_slots['1st'] == (3 if phase == 'cast' and not after_commit else 2)
    assert passenger.hp_current == (57 if phase == 'arrival' and after_commit else 60)
    monkeypatch.setattr(module, 'commit_revisioned', commit)
    combat_server_dice(d20=[1], damage=[3])
    replies = await asyncio.gather(*(client.post(url+endpoint, headers=headers, json=request) for _ in range(2)))
    assert all(reply.status_code == 200 for reply in replies), [reply.text for reply in replies]
    assert replies[0].json() == replies[1].json()
    if phase != 'arrival':
        snapshot = (await client.get(url, headers=headers)).json()
        answer = choice(passenger, combat, snapshot['turn_states'][passenger.id]['pending_indomitable'], 'decline')
        done = await client.post(url+'/reaction', headers=headers, json=answer)
        assert done.status_code == 200 and not done.json()['reaction_prompt'], done.text
    root = await client.post(url+'/spell-confirm', headers=headers, json=confirm)
    assert root.status_code == 200 and root.json()['action'] == 'spell' and not root.json()['pending_save'], root.text
    for entity in (caster, ward, passenger):
        await db_session.refresh(entity)
    assert caster.spell_slots['1st'] == 2 and passenger.hp_current == 57
    assert ward.hp_current == (91 if phase == 'save' else 88)


async def test_completed_cast_arrival_ready_move_restores_the_spell_parent(client, db_session,
        shield_battle, combat_server_dice):
    session, caster, combat, headers, _, ward = shield_battle
    passenger, url = await setup(db_session, shield_battle, ready=True)
    confirm = await prepare(client, shield_battle, url)
    combat_server_dice(d20=[1], damage=[3])
    first = await client.post(url+'/spell-confirm', headers=headers, json=confirm)
    assert first.status_code == 200, first.text
    hazard = choice(passenger, combat, first.json()['reaction_prompt'], 'decline')
    second = await client.post(url+'/reaction', headers=headers, json=hazard)
    assert second.status_code == 200, second.text
    launch = choice(ward, combat, second.json()['reaction_prompt'], 'ready_move')
    third = await client.post(url+'/reaction', headers=headers, json=launch)
    assert third.status_code == 200 and not third.json()['reaction_prompt'], third.text
    for entity in (ward, caster, passenger, combat):
        await db_session.refresh(entity)
    assert (ward.hp_current, passenger.hp_current) == (88, 57) and caster.spell_slots['1st'] == 2
    assert combat.entity_positions[ward.id] == {'x': 6, 'y': 4}
    for endpoint, request in [('/spell-confirm', confirm), ('/reaction', hazard), ('/reaction', launch)]:
        replay = await client.post(url+endpoint, headers=headers, json=request)
        assert replay.status_code == 200 and not replay.json()['reaction_prompt'], replay.text
        assert replay.json()['banishment_return']['ready_action_results']


async def test_spell_victory_waits_for_arrivals_created_by_cleanup(client, db_session, shield_battle, combat_server_dice):
    session, caster, combat, headers, body, ward = shield_battle
    passenger, url = await setup(db_session, shield_battle)
    body['target_ids'] = ['target']
    session.game_state = {**session.game_state, 'enemies': [{**session.game_state['enemies'][0], 'hp_current': 1}]}
    await db_session.commit()
    confirm = await prepare(client, shield_battle, url)
    combat_server_dice(d20=[1], damage=[3])
    first = await client.post(url+'/spell-confirm', headers=headers, json=confirm)
    assert first.status_code == 200 and not first.json()['combat_over'], first.text
    assert first.json()['return_spell'] and first.json()['reaction_prompt']
    answer = choice(passenger, combat, first.json()['reaction_prompt'], 'decline')
    last = await client.post(url+'/reaction', headers=headers, json=answer)
    assert last.status_code == 200 and last.json()['combat_over'], last.text
    await db_session.refresh(session)
    await db_session.refresh(passenger)
    assert not session.combat_active and passenger.hp_current == 57
    assert await db_session.scalar(select(CombatState).where(CombatState.session_id == session.id)) is None
    root = await client.post(url+'/spell-confirm', headers=headers, json=confirm)
    assert root.status_code == 200 and root.json()['combat_over'] and root.json()['damage'] == 12, root.text
    assert not root.json()['pending_save']


async def test_area_result_updates_hp_after_return_ready_hazard_without_rewriting_damage_dice(client,
        db_session, shield_battle, combat_server_dice):
    session, caster, combat, headers, _, ward = shield_battle
    passenger, url = await setup(db_session, shield_battle, 'save', ready=True)
    combat.grid_data = {**combat.grid_data, '6_4': {'type': 'hazard', 'damage_dice': '1d6', 'damage_type': 'fire'}}
    await db_session.commit()
    confirm = await prepare(client, shield_battle, url)
    combat_server_dice(d20=[1], damage=[3])
    first = await client.post(url+'/spell-confirm', headers=headers, json=confirm)
    assert first.status_code == 200, first.text
    snapshot = (await client.get(url, headers=headers)).json()
    save = choice(ward, combat, snapshot['turn_states'][ward.id]['pending_indomitable'], 'decline')
    cast = await client.post(url+'/reaction', headers=headers, json=save)
    assert cast.status_code == 200, cast.text
    original_dice = deepcopy(cast.json()['dice_result'])
    hazard = choice(passenger, combat, cast.json()['reaction_prompt'], 'decline')
    arrived = await client.post(url+'/reaction', headers=headers, json=hazard)
    assert arrived.status_code == 200, arrived.text
    ready = choice(ward, combat, arrived.json()['reaction_prompt'], 'ready_move')
    moved = await client.post(url+'/reaction', headers=headers, json=ready)
    assert moved.status_code == 200 and not moved.json()['reaction_prompt'], moved.text
    root = (await client.post(url+'/spell-confirm', headers=headers, json=confirm)).json()
    await db_session.refresh(ward)
    assert ward.hp_current == 88 and root['target_new_hp'] == 88
    assert root['aoe_results'][0]['hp_current'] == 88
    assert root['dice_result'] == original_dice and root['damage'] == 9


@pytest.mark.parametrize('shield', [False, True])
async def test_final_ray_completion_keeps_paid_ray_history(client, db_session, shield_battle, combat_server_dice, shield):
    session, caster, combat, headers, body, ward = shield_battle
    passenger, url = await setup(db_session, shield_battle, 'shield' if shield else 'damage')
    body.update(spell_name='灼热射线', spell_level=2, target_ids=['target', 'target', ward.id])
    await db_session.commit()
    combat_server_dice(d20=[1, 1, 15, 1, 1], damage=[3])
    confirm = await prepare(client, shield_battle, url)
    first = await client.post(url+'/spell-confirm', headers=headers, json=confirm)
    assert first.status_code == 200, first.text
    current, earlier = first.json(), None
    if shield:
        snapshot = (await client.get(url, headers=headers)).json()
        earlier = {**choice(ward, combat, snapshot['turn_states'][ward.id]['pending_attack_reaction'], 'decline'),
            'target_id': caster.id}
        result = await client.post(url+'/reaction', headers=headers, json=earlier)
        assert result.status_code == 200, result.text
        current = result.json()
    assert current['return_spell'] and current['reaction_prompt']['reactor_character_id'] == passenger.id, current
    original = (await client.post(url+'/spell-confirm', headers=headers, json=confirm)).json()['dice_detail']
    answer = choice(passenger, combat, current['reaction_prompt'], 'decline')
    last = await client.post(url+'/reaction', headers=headers, json=answer)
    assert last.status_code == 200 and not last.json()['reaction_prompt'], last.text
    for entity in (caster, ward, passenger):
        await db_session.refresh(entity)
    assert (ward.hp_current, passenger.hp_current) == (94, 57) and caster.spell_slots['2nd'] == 1
    root = await client.post(url+'/spell-confirm', headers=headers, json=confirm)
    # The final summary is written only after the last ray's arrival effects.
    assert root.json()['dice_detail']['rays'] == original['rays'] and len(original['rays']) == 3
    assert root.json()['dice_detail']['total'] == original['total']
    if earlier:
        replay = await client.post(url+'/reaction', headers=headers, json=earlier)
        assert replay.status_code == 200 and not replay.json()['pending_save'], replay.text


async def test_spell_return_current_controller_and_private_http_ws(client, db_session,
        shield_battle, combat_server_dice, monkeypatch):
    from datetime import datetime
    from unittest.mock import AsyncMock
    from api.auth import create_token
    from models import User, SessionMember
    from services.ws_manager import ws_manager
    session, caster, combat, headers, _, _ = shield_battle
    passenger, url = await setup(db_session, shield_battle)
    guest = User(id=str(uuid4()), username='spell-return-guest', password_hash='unused')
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
    confirm = await prepare(client, shield_battle, url)
    combat_server_dice(d20=[1], damage=[3])
    first = await client.post(url+'/spell-confirm', headers=headers, json=confirm)
    assert first.status_code == 200 and not first.json()['reaction_prompt'], first.text
    assert first.json()['pending_save']
    mine = await client.get(url, headers=guest_headers)
    prompt = mine.json()['turn_states'][passenger.id]['pending_indomitable']
    answer = choice(passenger, combat, prompt, 'decline')
    assert (await client.post(url+'/reaction', headers=headers, json=answer)).status_code == 403
    for entity in (session, passenger):
        await db_session.refresh(entity)
    set_character_control(session, passenger, user_id=caster.user_id)
    await db_session.commit()
    assert (await client.post(url+'/reaction', headers=guest_headers, json=answer)).status_code == 403
    done = await client.post(url+'/reaction', headers=headers, json=answer)
    assert done.status_code == 200 and not done.json()['reaction_prompt'], done.text
    assert (await client.post(url+'/reaction', headers=guest_headers, json=answer)).status_code == 403
    packets = [call.args[2] for call in sent.await_args_list]
    assert packets and any(packet.get('reaction_prompt') for packet in packets)
    for packet in [first.json(), mine.json(), done.json(), *packets]:
        for private in ('_concentration_instance', '_banishment_return_command', 'return_event_id'):
            assert private not in str(packet)


async def test_earlier_targets_save_receipts_follow_the_arrival_instead_of_old_spell_wait(client, db_session,
        shield_battle, combat_server_dice):
    session, caster, combat, headers, body, ward = shield_battle
    passenger, url = await setup(db_session, shield_battle, 'save')
    second = Character(id=str(uuid4()), session_id=session.id, user_id=caster.user_id, is_player=False,
        name='Second defender', race='Human', char_class='Fighter', level=13, hp_current=50,
        ability_scores=deepcopy(ward.ability_scores), derived=deepcopy(ward.derived),
        conditions=[], condition_durations={}, class_resources={'indomitable_remaining': 2})
    db_session.add(second)
    session.game_state = {**session.game_state, 'companion_ids': [ward.id, passenger.id, second.id]}
    set_character_control(session, second, user_id=caster.user_id)
    combat.entity_positions = {**combat.entity_positions, second.id: {'x': 6, 'y': 6}}
    combat.turn_order = [*combat.turn_order, {'character_id': second.id, 'name': second.name}]
    body['target_ids'] = [ward.id, second.id]
    await db_session.commit()
    confirm = await prepare(client, shield_battle, url)
    combat_server_dice(d20=[1], damage=[3])
    first = await client.post(url+'/spell-confirm', headers=headers, json=confirm)
    assert first.status_code == 200, first.text
    answers = []
    for actor in (ward, second):
        snapshot = (await client.get(url, headers=headers)).json()
        answer = choice(actor, combat, snapshot['turn_states'][actor.id]['pending_indomitable'], 'decline')
        answers.append(answer)
        reply = await client.post(url+'/reaction', headers=headers, json=answer)
        assert reply.status_code == 200, reply.text
    earlier = await client.post(url+'/reaction', headers=headers, json=answers[0])
    assert earlier.status_code == 200 and earlier.json()['return_spell'], earlier.text
    assert earlier.json()['reaction_prompt']['reactor_character_id'] == passenger.id
    answers.append(choice(passenger, combat, earlier.json()['reaction_prompt'], 'decline'))
    done = await client.post(url+'/reaction', headers=headers, json=answers[-1])
    assert done.status_code == 200 and not done.json()['reaction_prompt'], done.text
    for answer in answers:
        replay = await client.post(url+'/reaction', headers=headers, json=answer)
        assert replay.status_code == 200 and not replay.json()['pending_save'], replay.text
        assert not replay.json()['reaction_prompt']
    for actor in (ward, second, passenger):
        await db_session.refresh(actor)
    assert (ward.hp_current, second.hp_current, passenger.hp_current) == (91, 41, 57)


@pytest.mark.parametrize('indomitable', [False, True])
async def test_bardic_decision_and_later_save_keep_separate_receipts_through_return(client, db_session,
        shield_battle, combat_server_dice, monkeypatch, indomitable):
    from datetime import datetime
    from unittest.mock import AsyncMock
    from api.auth import create_token
    from models import SessionMember, User
    session, caster, combat, headers, _, ward = shield_battle
    passenger, url = await setup(db_session, shield_battle, 'save')
    guest = User(id=str(uuid4()), username='bardic-return-guest', password_hash='unused')
    db_session.add(guest)
    await db_session.flush()
    ward.user_id, ward.is_player = guest.id, True
    set_character_control(session, ward, user_id=guest.id)
    guest_headers = {'Authorization': f'Bearer {create_token(guest.id, guest.username)}'}
    session.is_multiplayer, session.host_user_id = True, caster.user_id
    db_session.add(SessionMember(session_id=session.id, user_id=caster.user_id, character_id=caster.id,
        role='host', last_seen_at=datetime.utcnow()))
    db_session.add(SessionMember(session_id=session.id, user_id=guest.id, character_id=ward.id,
        role='player', last_seen_at=datetime.utcnow()))
    ward.class_resources = {'indomitable_remaining': 2 if indomitable else 0,
        'bardic_inspiration': {'die': 'd6', 'uses_remaining': 1, 'source_character_id': caster.id}}
    await db_session.commit()
    monkeypatch.setattr('api.combat.reactions.narrate_action', AsyncMock(return_value=None))
    confirm = await prepare(client, shield_battle, url)
    combat_server_dice(d20=[1], damage=[3])
    first = await client.post(url+'/spell-confirm', headers=headers, json=confirm)
    assert first.status_code == 200 and first.json()['action'] == 'reaction_prompt', first.text
    bardic = {'character_id': ward.id, 'target_id': ward.id, 'pending_spell_id': confirm['pending_spell_id'],
        'reaction_type': 'bardic_spell_save'}
    reply = await client.post(url+'/reaction', headers=guest_headers, json=bardic)
    assert reply.status_code == 200, reply.text
    if indomitable:
        snapshot = (await client.get(url, headers=guest_headers)).json()
        save = choice(ward, combat, snapshot['turn_states'][ward.id]['pending_indomitable'], 'decline')
        reply = await client.post(url+'/reaction', headers=guest_headers, json=save)
        assert reply.status_code == 200, reply.text
    snapshot = (await client.get(url, headers=headers)).json()
    answer = choice(passenger, combat, snapshot['turn_states'][passenger.id]['pending_indomitable'], 'decline')
    done = await client.post(url+'/reaction', headers=headers, json=answer)
    assert done.status_code == 200 and not done.json()['pending_save'], done.text
    for path, request in [('/spell-confirm', confirm), ('/reaction', bardic), ('/reaction', answer)]:
        replay = await client.post(url+path, headers=guest_headers if request == bardic else headers, json=request)
        assert replay.status_code == 200 and not replay.json()['reaction_prompt'], replay.text
        assert replay.json()['return_spell'] and not replay.json()['pending_save']
    for actor in (caster, ward, passenger):
        await db_session.refresh(actor)
    assert caster.spell_slots['1st'] == 2 and ward.class_resources['bardic_inspiration']['uses_remaining'] == 0
    assert (ward.hp_current, passenger.hp_current) == (91, 57)
