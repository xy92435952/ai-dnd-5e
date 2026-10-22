"""Protection interrupts a paid counterattack, not its already-missed source attack."""
import asyncio
from copy import deepcopy
from uuid import uuid4

import pytest

from models import Character
from services.character_control_service import set_character_control
from services.combat_riposte_protection_service import FRAME
from services.dnd_rules import calc_derived
from tests.integration.test_cross_character_ready import cross_ready, incoming_battle  # noqa: F401
from tests.integration.test_character_riposte import begin
from tests.integration.test_commanders_protection import choice

pytestmark = pytest.mark.integration


async def add_guard(db, fixture, *, automatic=False):
    session, hero, target, combat, _, host, guest = fixture
    await db.refresh(combat)
    await db.refresh(session)
    guard = Character(id=str(uuid4()), session_id=session.id, name='Counterattack guard', is_player=False,
        race='Human', char_class='Fighter', level=3, fighting_style='Protection',
        ability_scores=deepcopy(hero.ability_scores), hp_current=30, conditions=[],
        derived=calc_derived('Fighter', 3, hero.ability_scores, fighting_style='Protection'),
        equipment={'shield': {'name': 'Shield', 'equipped': True}}, class_resources={})
    db.add(guard)
    await db.flush()
    if not automatic:
        set_character_control(session, guard, user_id=target.user_id)
    session.game_state = {**session.game_state, 'companion_ids': [*session.game_state['companion_ids'], guard.id]}
    combat.turn_order = [*combat.turn_order, {'character_id': guard.id, 'name': guard.name}]
    position = combat.entity_positions[target.id]
    combat.entity_positions = {**combat.entity_positions, guard.id: {'x': position['x'], 'y': position['y'] - 1}}
    await db.commit()
    return guard


async def prepare(client, db, fixture, dice, *, mode='hit', automatic=False, parent='move'):
    session, hero, target, combat, _, host, guest = fixture
    if parent == 'move':
        url, original, decision = await begin(client, db, fixture, dice, mode)
    else:
        from tests.integration.test_commanders_strike import begin as command
        url, body, attack, _ = await command(client, db, fixture, mode='riposte')
        dice(d20=[1], damage=[3])
        response = await client.post(url + '/reaction', headers=guest, json=attack)
        assert response.status_code == 200, response.text
        prompt = (await client.get(url, headers=host)).json()['turn_states'][hero.id]['pending_riposte']
        decision = choice(hero, combat, prompt, 'riposte')
        original = {'body': body, 'attack': attack}
        await db.refresh(target)
        target.concentration = None
        await db.commit()
    guard = await add_guard(db, fixture, automatic=automatic)
    return url, original, decision, guard


@pytest.mark.parametrize('parent,kind', [('move', 'use'), ('move', 'decline'), ('move', 'advantage'),
    ('move', 'automatic'), ('command', 'use'), ('command', 'decline')])
async def test_riposte_pauses_before_roll_and_resumes_same_attack_once(client, db_session, cross_ready,
        combat_server_dice, monkeypatch, parent, kind):
    from services.combat_direct_attack_service import svc
    session, hero, target, combat, body, host, guest = cross_ready
    url, original, decision, guard = await prepare(client, db_session, cross_ready, combat_server_dice,
        automatic=kind == 'automatic', parent=parent)
    if kind == 'advantage':
        target.conditions = ['restrained']
        await db_session.commit()
    calls = []
    roll = svc.resolve_melee_attack
    def observe(**kwargs):
        calls.append(kwargs)
        return roll(**kwargs)
    monkeypatch.setattr(svc, 'resolve_melee_attack', observe)
    combat_server_dice(d20=[18, 2], damage=[4, 3])
    first = await client.post(url + '/reaction', headers=host, json=decision)
    assert first.status_code == 200, first.text
    first = first.json()
    assert FRAME not in str(first)
    await db_session.refresh(hero)
    assert hero.class_resources['superiority_dice_remaining'] == (3 if parent == 'move' else 2)
    if kind != 'automatic':
        assert first['awaiting_attack'] and not first.get('dice_roll') and calls == []
        assert (await client.post(url + '/reaction', headers=host, json=decision)).json() == first
        view = (await client.get(url, headers=guest)).json()
        assert FRAME not in str(view)
        prompt = view['turn_states'][guard.id]['pending_protection']
        assert prompt['attacker_id'] == hero.id and prompt['protected_id'] == target.id
        answer = choice(guard, combat, prompt, 'decline' if kind == 'decline' else 'protection')
        assert (await client.post(url + '/reaction', headers=host, json=answer)).status_code == 403
        assert (await client.post(url + '/reaction', headers=guest, json={**answer, 'target_id': 'enemy'})).status_code == 409
        replies = await asyncio.gather(*(client.post(url + '/reaction', headers=guest, json=answer) for _ in range(2)))
        assert all(r.status_code == 200 for r in replies), [r.text for r in replies]
        assert replies[0].json() == replies[1].json()
        result = replies[0].json()
        assert result['combat_revision'] == first['combat_revision'] + 1
        assert result['actor_state']['target_id'] == guard.id
        assert result['dice_roll']['result'] == (18 if kind in {'decline', 'advantage'} else 2)
        assert not result['awaiting_attack']
    root = (await client.post(url + '/reaction', headers=host, json=decision)).json()
    assert len(calls) == 1 and not root.get('awaiting_attack')
    assert not root['pending_save'] and not root.get('pending_movement')
    assert root['reaction_effect']['attack']['d20'] == (18 if kind in {'decline', 'advantage'} else 2)
    await db_session.refresh(combat)
    assert not combat.turn_states[hero.id].get(FRAME)
    assert combat.turn_states[hero.id]['reaction_used']
    assert bool(combat.turn_states[guard.id].get('reaction_used')) == (kind != 'decline')
    assert combat.turn_states[target.id]['attacks_made'] == 2
    if parent == 'move':
        moved = (await client.post(url + '/move', headers=host, json=body)).json()
        assert not moved['pending_movement'] and moved['entity_positions'][hero.id] == {'x': 6, 'y': 5}
    else:
        for suffix, request, headers in [('/maneuver', original['body'], host), ('/reaction', original['attack'], guest)]:
            previous = (await client.post(url + suffix, headers=headers, json=request)).json()
            assert not previous['pending_save'] and not previous['awaiting_attack']


@pytest.mark.parametrize('mode', ['target_save', 'both_target_first', 'both_actor_first'])
async def test_guard_then_riposte_concentration_choices_resume_move_and_all_receipts(client, db_session,
        cross_ready, combat_server_dice, mode):
    session, hero, target, combat, body, host, guest = cross_ready
    url, _, decision, guard = await prepare(client, db_session, cross_ready, combat_server_dice, mode=mode)
    first = await client.post(url + '/reaction', headers=host, json=decision)
    assert first.status_code == 200, first.text
    prompt = (await client.get(url, headers=guest)).json()['turn_states'][guard.id]['pending_protection']
    answer = choice(guard, combat, prompt)
    combat_server_dice(d20=[15, 15, 1, 1], damage=[4, 3])
    result = await client.post(url + '/reaction', headers=guest, json=answer)
    assert result.status_code == 200, result.text
    assert result.json()['pending_movement'] and not result.json()['awaiting_attack']
    participants = [(target, guest)] if mode == 'target_save' else (
        [(target, guest), (hero, host)] if mode == 'both_target_first' else [(hero, host), (target, guest)])
    for index, (actor, headers) in enumerate(participants):
        prompt = (await client.get(url, headers=headers)).json()['turn_states'][actor.id]['pending_indomitable']
        combat_server_dice(d20=[20], damage=[1])
        result = await client.post(url + '/reaction', headers=headers, json=choice(actor, combat, prompt, 'indomitable'))
        assert result.status_code == 200, result.text
        assert result.json()['pending_movement'] == (index + 1 < len(participants))
    for request, headers in [(decision, host), (answer, guest)]:
        replay = (await client.post(url + '/reaction', headers=headers, json=request)).json()
        assert not replay['pending_movement'] and not replay['pending_save'] and not replay['awaiting_attack']
        assert FRAME not in str(replay)
    await db_session.refresh(hero)
    await db_session.refresh(target)
    assert target.hp_current == (20 if mode == 'target_save' else 25)
    assert hero.hp_current == (30 if mode == 'target_save' else 25)
    assert hero.class_resources['superiority_dice_remaining'] == 3
    assert not (await client.post(url + '/move', headers=host, json=body)).json()['pending_movement']


@pytest.mark.parametrize('phase', ['accept', 'guard'])
@pytest.mark.parametrize('stage', ['before_commit', 'after_commit'])
async def test_counterattack_guard_choices_recover_from_commit_faults(client, db_session, cross_ready,
        combat_server_dice, monkeypatch, phase, stage):
    from services import state_revision_service
    session, hero, target, combat, body, host, guest = cross_ready
    url, _, decision, guard = await prepare(client, db_session, cross_ready, combat_server_dice)
    request, headers = decision, host
    if phase == 'guard':
        response = await client.post(url + '/reaction', headers=host, json=decision)
        assert response.status_code == 200, response.text
        prompt = (await client.get(url, headers=guest)).json()['turn_states'][guard.id]['pending_protection']
        request, headers = choice(guard, combat, prompt), guest
    combat_server_dice(d20=[15, 15], damage=[4, 3])
    commit = state_revision_service.commit_revisioned
    async def fault(db, current_session, **kwargs):
        if stage == 'after_commit':
            await commit(db, current_session, **kwargs)
        raise RuntimeError('riposte protection outer commit fault')
    monkeypatch.setattr(state_revision_service, 'commit_revisioned', fault)
    with pytest.raises(RuntimeError, match='riposte protection outer commit fault'):
        await client.post(url + '/reaction', headers=headers, json=request)
    monkeypatch.setattr(state_revision_service, 'commit_revisioned', commit)
    await db_session.refresh(hero)
    await db_session.refresh(target)
    assert hero.class_resources['superiority_dice_remaining'] == (4 if phase == 'accept' and stage == 'before_commit' else 3)
    assert target.hp_current == (20 if phase == 'guard' and stage == 'after_commit' else 30)
    combat_server_dice(d20=[15, 15], damage=[4, 3])
    recovered = await client.post(url + '/reaction', headers=headers, json=request)
    assert recovered.status_code == 200, recovered.text
    assert (await client.post(url + '/reaction', headers=headers, json=request)).json() == recovered.json()
    if phase == 'accept':
        prompt = (await client.get(url, headers=guest)).json()['turn_states'][guard.id]['pending_protection']
        result = await client.post(url + '/reaction', headers=guest, json=choice(guard, combat, prompt))
        assert result.status_code == 200, result.text
    await db_session.refresh(target)
    assert target.hp_current == 20
    assert not (await client.post(url + '/move', headers=host, json=body)).json()['pending_movement']


@pytest.mark.parametrize('invalid', ['incapacitated', 'range', 'target_removed', 'shield_lost'])
async def test_invalid_saved_counterattack_finishes_without_retargeting_or_repayment(client, db_session,
        cross_ready, combat_server_dice, invalid):
    session, hero, target, combat, body, host, guest = cross_ready
    url, _, decision, guard = await prepare(client, db_session, cross_ready, combat_server_dice)
    first = await client.post(url + '/reaction', headers=host, json=decision)
    assert first.status_code == 200, first.text
    prompt = (await client.get(url, headers=guest)).json()['turn_states'][guard.id]['pending_protection']
    await db_session.refresh(combat)
    await db_session.refresh(hero)
    if invalid == 'incapacitated': hero.conditions = ['incapacitated']
    if invalid == 'range': combat.entity_positions = {**combat.entity_positions, target.id: {'x': 15, 'y': 15}}
    if invalid == 'target_removed': await db_session.delete(target)
    if invalid == 'shield_lost': guard.equipment = {}
    await db_session.commit()
    combat_server_dice(d20=[15], damage=[4, 3])
    answer = choice(guard, combat, prompt, 'decline')
    if invalid != 'incapacitated':
        blocked = await client.post(url + '/reaction', headers=guest, json={**answer, 'reaction_type': 'protection'})
        assert blocked.status_code == 409, blocked.text
    result = await client.post(url + '/reaction', headers=guest, json=answer)
    assert result.status_code == 200, result.text
    root = (await client.post(url + '/reaction', headers=host, json=decision)).json()
    assert not root['awaiting_attack'] and not root['pending_movement']
    if invalid == 'shield_lost':
        assert root['reaction_effect']['attack']['hit']
    else:
        assert root['reaction_effect']['resolution'] == 'interrupted'
        assert not root.get('dice_roll') and root['reaction_effect']['attack_rolled'] is False
    await db_session.refresh(hero)
    await db_session.refresh(combat)
    assert hero.class_resources['superiority_dice_remaining'] == 3
    assert not combat.turn_states[hero.id].get(FRAME)
    assert not (await client.post(url + '/move', headers=host, json=body)).json()['pending_movement']


async def test_declining_first_guard_offers_second_and_refreshes_both_receipts(client, db_session,
        cross_ready, combat_server_dice):
    session, hero, target, combat, body, host, guest = cross_ready
    url, _, decision, guard = await prepare(client, db_session, cross_ready, combat_server_dice, mode='target_save')
    second = await add_guard(db_session, cross_ready)
    first = await client.post(url + '/reaction', headers=host, json=decision)
    assert first.status_code == 200, first.text
    prompt = (await client.get(url, headers=guest)).json()['turn_states'][guard.id]['pending_protection']
    decline = choice(guard, combat, prompt, 'decline')
    result = await client.post(url + '/reaction', headers=guest, json=decline)
    assert result.status_code == 200, result.text
    assert result.json()['awaiting_attack'] and not result.json().get('dice_roll')
    prompt = (await client.get(url, headers=guest)).json()['turn_states'][second.id]['pending_protection']
    accept = choice(second, combat, prompt)
    combat_server_dice(d20=[15, 15, 1], damage=[4, 3])
    result = await client.post(url + '/reaction', headers=guest, json=accept)
    assert result.status_code == 200, result.text
    prompt = (await client.get(url, headers=guest)).json()['turn_states'][target.id]['pending_indomitable']
    combat_server_dice(d20=[20], damage=[1])
    result = await client.post(url + '/reaction', headers=guest, json=choice(target, combat, prompt, 'indomitable'))
    assert result.status_code == 200, result.text
    for request, headers in [(decision, host), (decline, guest), (accept, guest)]:
        replay = (await client.post(url + '/reaction', headers=headers, json=request)).json()
        assert not replay['pending_movement'] and not replay['awaiting_attack'] and not replay['pending_save']


async def test_guard_privacy_and_current_controllers_survive_reconnect(client, db_session, cross_ready,
        combat_server_dice, monkeypatch):
    from unittest.mock import AsyncMock
    from services.ws_manager import ws_manager
    session, hero, target, combat, body, host, guest = cross_ready
    url, _, decision, guard = await prepare(client, db_session, cross_ready, combat_server_dice)
    sent = AsyncMock()
    monkeypatch.setattr(ws_manager, 'send_to_user', sent)
    monkeypatch.setattr(ws_manager, 'online_users', AsyncMock(return_value=[hero.user_id, target.user_id]))
    first = await client.post(url + '/reaction', headers=host, json=decision)
    assert first.status_code == 200, first.text
    by_user = {str(call.args[1]): call.args[2] for call in sent.await_args_list}
    assert FRAME not in str(by_user)
    assert 'pending_protection' in by_user[target.user_id]['combat']['turn_states'][guard.id]
    assert 'pending_protection' not in by_user[hero.user_id]['combat']['turn_states'][guard.id]
    prompt = (await client.get(url, headers=guest)).json()['turn_states'][guard.id]['pending_protection']
    answer = choice(guard, combat, prompt)
    await db_session.refresh(session)
    set_character_control(session, guard, user_id=hero.user_id)
    set_character_control(session, hero, user_id=target.user_id)
    await db_session.commit()
    assert (await client.post(url + '/reaction', headers=guest, json=answer)).status_code == 403
    combat_server_dice(d20=[15, 15], damage=[4, 3])
    result = await client.post(url + '/reaction', headers=host, json=answer)
    assert result.status_code == 200, result.text
    assert not result.json()['pending_movement']
    assert (await client.post(url + '/reaction', headers=host, json=decision)).status_code == 403
    replay = await client.post(url + '/reaction', headers=guest, json=decision)
    assert replay.status_code == 200, replay.text
    assert not replay.json()['pending_movement'] and not replay.json()['awaiting_attack']
    assert (await client.post(url + '/move', headers=guest, json=body)).status_code == 200


@pytest.mark.parametrize('reverse', [False, True])
async def test_commanded_miss_then_guarded_riposte_completes_both_saves(client, db_session, cross_ready,
        combat_server_dice, reverse):
    session, hero, target, combat, _, host, guest = cross_ready
    url, original, decision, guard = await prepare(client, db_session, cross_ready, combat_server_dice, parent='command')
    await db_session.refresh(hero)
    await db_session.refresh(target)
    hero.concentration = target.concentration = 'Bless'
    target.class_resources = {**target.class_resources, 'temporary_hp': 5, 'temporary_hp_source': 'armor_of_agathys',
        'armor_of_agathys_active': True, 'armor_of_agathys_damage': 5}
    await db_session.commit()
    first = await client.post(url + '/reaction', headers=host, json=decision)
    assert first.status_code == 200, first.text
    prompt = (await client.get(url, headers=guest)).json()['turn_states'][guard.id]['pending_protection']
    answer = choice(guard, combat, prompt)
    combat_server_dice(d20=[15, 15, 1, 1], damage=[4, 3])
    protected = await client.post(url + '/reaction', headers=guest, json=answer)
    assert protected.status_code == 200, protected.text
    owners = [(hero, host), (target, guest)]
    if reverse: owners.reverse()
    for index, (owner, headers) in enumerate(owners):
        prompt = (await client.get(url, headers=headers)).json()['turn_states'][owner.id]['pending_indomitable']
        combat_server_dice(d20=[20], damage=[1])
        result = await client.post(url + '/reaction', headers=headers, json=choice(owner, combat, prompt, 'indomitable'))
        assert result.status_code == 200, result.text
        assert result.json()['pending_save'] == (index == 0)
    for suffix, request, headers in [('/reaction', decision, host), ('/reaction', answer, guest),
            ('/reaction', original['attack'], guest), ('/maneuver', original['body'], host)]:
        replay = (await client.post(url + suffix, headers=headers, json=request)).json()
        assert not replay['pending_save'] and not replay['awaiting_attack'] and FRAME not in str(replay)
    root = (await client.post(url + '/reaction', headers=host, json=decision)).json()
    incoming = root['reaction_effect']['incoming_attack']
    assert not incoming['concentration_check']['broke']
    assert not incoming['target_state']['retaliation']['concentration_check']['broke']
    await db_session.refresh(hero)
    assert hero.class_resources['superiority_dice_remaining'] == 2


async def test_same_guard_can_decline_original_command_then_protect_its_attacker_from_riposte(client,
        db_session, cross_ready, combat_server_dice):
    from tests.integration.test_commanders_protection import prepare as commanded
    session, hero, target, combat, _, host, guest = cross_ready
    url, body, attack, _, guard, _ = await commanded(client, db_session, cross_ready, mode='riposte')
    first = await client.post(url + '/reaction', headers=guest, json=attack)
    assert first.status_code == 200, first.text
    prompt = (await client.get(url, headers=host)).json()['turn_states'][guard.id]['pending_protection']
    decline = choice(guard, combat, prompt, 'decline')
    combat_server_dice(d20=[1], damage=[3])
    missed = await client.post(url + '/reaction', headers=host, json=decline)
    assert missed.status_code == 200, missed.text
    decision = choice(hero, combat, missed.json()['reaction_prompt'], 'riposte')
    paused = await client.post(url + '/reaction', headers=host, json=decision)
    assert paused.status_code == 200 and paused.json()['awaiting_attack'], paused.text
    prompt = (await client.get(url, headers=host)).json()['turn_states'][guard.id]['pending_protection']
    answer = choice(guard, combat, prompt)
    assert prompt['protected_id'] == target.id and prompt['attacker_id'] == hero.id
    combat_server_dice(d20=[18, 2], damage=[3])
    result = await client.post(url + '/reaction', headers=host, json=answer)
    assert result.status_code == 200 and not result.json()['pending_save'], result.text
    for suffix, request, headers in [('/reaction', decision, host), ('/reaction', answer, host),
            ('/reaction', decline, host), ('/reaction', attack, guest), ('/maneuver', body, host)]:
        replay = (await client.post(url + suffix, headers=headers, json=request)).json()
        assert not replay['pending_save'] and not replay['awaiting_attack'] and FRAME not in str(replay)
