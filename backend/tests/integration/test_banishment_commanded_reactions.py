"""Saved commanded attacks and counterattacks never attack from an absent token."""
import asyncio
from copy import deepcopy

import pytest

from tests.integration.test_cross_character_ready import cross_ready, incoming_battle  # noqa: F401
from tests.integration.test_active_riposte import riposte_battle, active_battle, protection_battle  # noqa: F401
from tests.integration.test_reaction_weapon_dice import offered
from tests.integration.test_banishment_defense_recovery import mark_absent
from tests.integration.test_banishment_hit_protection_recovery import remove_position, forbid_roll

pytestmark = pytest.mark.integration


async def banish(db, session, combat, actor, removed=True):
    await mark_absent(db, session, combat, actor, 'return_pending' if removed else 'active')
    if removed: await remove_position(db, combat, actor if isinstance(actor, str) else actor.id)


async def complete(client, url, headers, body):
    replies = await asyncio.gather(*(client.post(url+'/reaction', headers=headers, json=body) for _ in range(2)))
    assert all(reply.status_code == 200 for reply in replies), [reply.text for reply in replies]
    result = replies[0].json()
    assert result == replies[1].json() and not result.get('pending_save') and not result.get('pending_movement')
    assert (await client.post(url+'/reaction', headers=headers, json=body)).json() == result
    return result


@pytest.mark.parametrize('kind', ['command', 'commander_guard', 'riposte_move', 'riposte_command'])
@pytest.mark.parametrize('removed', [False, True])
async def test_departing_guard_preserves_valid_paid_attack(client, db_session, cross_ready,
        combat_server_dice, kind, removed):
    from tests.integration.test_commanders_protection import prepare as command, choice
    from tests.integration.test_riposte_protection import prepare as riposte
    session, source, ally, combat, _, host, guest = cross_ready
    if kind in {'command', 'commander_guard'}:
        url, _, request, _, guard, target = await command(client, db_session, cross_ready,
            commander_guard=kind == 'commander_guard')
        actor, actor_headers, guard_headers = ally, guest, host
    else:
        url, _, request, guard = await riposte(client, db_session, cross_ready, combat_server_dice,
            parent='move' if kind == 'riposte_move' else 'command')
        actor, target, actor_headers, guard_headers = source, ally, host, guest
    first = await client.post(url+'/reaction', headers=actor_headers, json=request)
    assert first.status_code == 200 and first.json()['awaiting_attack'], first.text
    prompt = (await client.get(url, headers=guard_headers)).json()['turn_states'][guard.id]['pending_protection']
    await banish(db_session, session, combat, guard, removed)
    await db_session.refresh(target)
    hp = target.hp_current
    combat_server_dice(d20=[18], damage=[4, 3])
    await complete(client, url, guard_headers, choice(guard, combat, prompt))
    root = (await client.post(url+'/reaction', headers=actor_headers, json=request)).json()
    assert not root['pending_save'] and root['reaction_effect']['attack']['hit']
    assert not root['reaction_effect']['attack'].get('protection')
    assert root['reaction_effect']['damage'] > 0 and not root['reaction_effect'].get('cancelled')
    await db_session.refresh(combat)
    await db_session.refresh(target)
    assert target.hp_current == hp - root['reaction_effect']['damage']
    assert combat.turn_states[actor.id]['reaction_used'] and not combat.turn_states[guard.id].get('reaction_used')


@pytest.mark.parametrize('who', ['source', 'ally', 'target'])
@pytest.mark.parametrize('removed', [False, True])
async def test_new_command_never_offers_absent_participants(client, db_session, cross_ready, who, removed):
    from tests.integration.test_commanders_strike import begin
    session, source, ally, combat, _, host, guest = cross_ready
    url, body = await begin(client, db_session, cross_ready, declare=False)
    await banish(db_session, session, combat, {'source': source, 'ally': ally, 'target': 'enemy'}[who], removed)
    await db_session.refresh(source)
    resources = deepcopy(source.class_resources)
    reply = await client.post(url+'/maneuver', headers=host, json=body)
    if who == 'target':
        assert reply.status_code == 200, reply.text
        prompt = (await client.get(url, headers=guest)).json()['turn_states'][ally.id]['pending_commanders_attack']
        assert prompt['options'] and all(option['target_id'] != 'enemy' for option in prompt['options'])
    else:
        assert reply.status_code == (400 if who == 'source' else 409), reply.text
        await db_session.refresh(source)
        await db_session.refresh(combat)
        assert source.class_resources == resources and not combat.turn_states[source.id].get('bonus_action_used')


@pytest.mark.parametrize('kind', ['riposte', 'commanders'])
@pytest.mark.parametrize('who', ['actor', 'target'])
@pytest.mark.parametrize('removed', [False, True])
@pytest.mark.parametrize('reroll', [False, True])
async def test_paid_weapon_dice_cancel_before_any_reroll_or_damage(client, db_session, incoming_battle,
        cross_ready, combat_server_dice, monkeypatch, kind, who, removed, reroll):
    session, source, actor, combat, headers, original, first, declaration = await offered(
        client, db_session, incoming_battle, cross_ready, combat_server_dice, kind)
    await db_session.refresh(combat)
    frame = combat.turn_states[source.id if kind == 'commanders' else actor.id][
        'pending_commanders_resolution' if kind == 'commanders' else 'pending_riposte_resolution']
    original_roll = deepcopy(frame['weapon_dice']['attack'])
    await banish(db_session, session, combat, actor if who == 'actor' else 'enemy', removed)
    for entity in (actor, source, combat, session): await db_session.refresh(entity)
    states, resources = deepcopy(combat.turn_states), deepcopy(source.class_resources)
    hp = session.game_state['enemies'][0]['hp_current']
    url = f'/game/combat/{session.id}'
    public = (await client.get(url, headers=headers)).json()['turn_states'][actor.id]['pending_weapon_dice']
    assert public['cancellation_reason'] == 'participant_absent' and not public['options']
    assert 'context' not in (public.get('weapon_dice') or {})
    assert 'pending_riposte_resolution' not in str(public) and 'pending_commanders_resolution' not in str(public)
    body = {**original, 'pending_reaction_id': first['reaction_prompt']['pending_reaction_id'],
        'reaction_type': 'gwf_reroll' if reroll else 'decline', **({'gwf_dice': [0]} if reroll else {})}
    monkeypatch.setattr('services.dnd_dice.random.randint', forbid_roll)
    result = await complete(client, url, headers, body)
    root = (await client.post(url+'/reaction', headers=headers, json=original)).json()
    assert not root['pending_save'] and root['reaction_effect']['cancelled']
    effect = root['reaction_effect']
    assert effect['damage'] == 0 and effect['attack_rolled'] and not effect['attack']['hit']
    assert effect['attack']['d20'] == original_roll['attack_roll']['d20']
    assert effect['damage_roll'] == original_roll['damage_roll'] == result['weapon_dice_choice']
    for entity in (actor, source, combat, session): await db_session.refresh(entity)
    assert source.class_resources == resources and session.game_state['enemies'][0]['hp_current'] == hp
    for identity in (actor.id, source.id):
        for key in ('reaction_used', 'attacks_made', 'attacks_forgone', 'bonus_action_used'):
            assert combat.turn_states[identity].get(key) == states[identity].get(key)
    assert 'pending_weapon_dice' not in str(combat.turn_states)
    assert 'pending_riposte_resolution' not in str(combat.turn_states) and 'pending_commanders_resolution' not in str(combat.turn_states)
    if declaration:
        replay = await client.post(url+'/maneuver', headers=cross_ready[-2], json=declaration)
        assert replay.status_code == 200 and not replay.json()['pending_save'], replay.text


@pytest.mark.parametrize('who', ['actor', 'target'])
@pytest.mark.parametrize('removed', [False, True])
@pytest.mark.parametrize('decline', [False, True])
async def test_unaccepted_command_cancels_without_spending_ally_reaction(client, db_session, cross_ready,
        combat_server_dice, monkeypatch, who, removed, decline):
    from tests.integration.test_commanders_strike import begin
    session, source, actor, combat, _, host, guest = cross_ready
    url, declaration, request, _ = await begin(client, db_session, cross_ready)
    await banish(db_session, session, combat, actor if who == 'actor' else 'enemy', removed)
    if decline: request['reaction_type'] = 'decline'
    await db_session.refresh(combat)
    await db_session.refresh(source)
    states, resources = deepcopy(combat.turn_states), deepcopy(source.class_resources)
    public = (await client.get(url, headers=guest)).json()['turn_states'][actor.id]['pending_commanders_attack']
    assert not any(opt['target_id'] == 'enemy' for opt in public['options'])
    monkeypatch.setattr('services.dnd_dice.random.randint', forbid_roll)
    result = await complete(client, url, guest, request)
    assert result['reaction_effect']['cancelled'] and result['reaction_effect']['damage'] == 0
    await db_session.refresh(combat)
    await db_session.refresh(source)
    assert not combat.turn_states[actor.id].get('reaction_used') and source.class_resources == resources
    assert combat.turn_states[source.id]['attacks_forgone'] == states[source.id]['attacks_forgone'] == 1
    assert not (await client.post(url+'/maneuver', headers=host, json=declaration)).json()['pending_save']


@pytest.mark.parametrize('who', ['actor', 'target'])
@pytest.mark.parametrize('removed', [False, True])
@pytest.mark.parametrize('decline', [False, True])
async def test_unaccepted_riposte_returns_to_original_miss_without_cost(client, db_session, riposte_battle,
        combat_server_dice, monkeypatch, who, removed, decline):
    from tests.integration.test_active_riposte import begin
    session, _, combat, headers, actor, target, origin = riposte_battle
    url, first, body = await begin(client, riposte_battle, combat_server_dice)
    await banish(db_session, session, combat, actor if who == 'actor' else target, removed)
    for entity in (actor, target, combat): await db_session.refresh(entity)
    resources, hp = deepcopy(actor.class_resources), target.hp_current
    public = (await client.get(url, headers=headers)).json()['turn_states'][actor.id]['pending_riposte']
    assert public['cancellation_reason'] == 'participant_absent' and not public['options']
    if decline: body['reaction_type'] = 'decline'
    monkeypatch.setattr('services.dnd_dice.random.randint', forbid_roll)
    result = await complete(client, url, headers, body)
    assert result['reaction_effect']['cancelled']
    root = (await client.post(url+'/attack-roll', headers=headers, json=origin)).json()
    assert not root['hit'] and not root['pending_riposte'] and not root['pending_save']
    assert root['d20'] == first['d20'] == 1
    for entity in (actor, target, combat): await db_session.refresh(entity)
    assert not combat.turn_states[actor.id].get('reaction_used')
    assert actor.class_resources == resources and target.hp_current == hp


@pytest.mark.parametrize('kind', ['command', 'riposte_move', 'riposte_command'])
@pytest.mark.parametrize('who', ['actor', 'target'])
@pytest.mark.parametrize('removed', [False, True])
async def test_paid_attack_waiting_for_protection_cancels_without_roll(client, db_session, cross_ready,
        combat_server_dice, monkeypatch, kind, who, removed):
    from tests.integration.test_commanders_protection import prepare as command, choice
    from tests.integration.test_riposte_protection import prepare as riposte
    session, source, ally, combat, _, host, guest = cross_ready
    if kind == 'command':
        url, declaration, request, _, guard, target = await command(client, db_session, cross_ready)
        actor, actor_headers, guard_headers = ally, guest, host
    else:
        url, declaration, request, guard = await riposte(client, db_session, cross_ready, combat_server_dice,
            parent='move' if kind == 'riposte_move' else 'command')
        actor, target, actor_headers, guard_headers = source, ally, host, guest
    first = await client.post(url+'/reaction', headers=actor_headers, json=request)
    assert first.status_code == 200 and first.json()['awaiting_attack'], first.text
    prompt = (await client.get(url, headers=guard_headers)).json()['turn_states'][guard.id]['pending_protection']
    await banish(db_session, session, combat, actor if who == 'actor' else target, removed)
    for entity in (source, actor, target, combat): await db_session.refresh(entity)
    hp, resources = target.hp_current, deepcopy(actor.class_resources)
    monkeypatch.setattr('services.dnd_dice.random.randint', forbid_roll)
    await complete(client, url, guard_headers, choice(guard, combat, prompt))
    root = (await client.post(url+'/reaction', headers=actor_headers, json=request)).json()
    assert not root['pending_save'] and root['reaction_effect']['cancelled'] and root['reaction_effect']['damage'] == 0
    assert not root['reaction_effect']['attack_rolled']
    for entity in (actor, target, combat): await db_session.refresh(entity)
    assert target.hp_current == hp and actor.class_resources == resources
    assert not combat.turn_states[guard.id].get('reaction_used') and combat.turn_states[actor.id]['reaction_used']
    origins = ([('/maneuver', declaration, host)] if kind == 'command' else
        [('/move', cross_ready[4], host)] if kind == 'riposte_move' else
        [('/maneuver', declaration['body'], host), ('/reaction', declaration['attack'], guest)])
    for path, body, auth in origins:
        replay = await client.post(url+path, headers=auth, json=body)
        assert replay.status_code == 200 and not replay.json()['pending_save'] and not replay.json().get('pending_movement'), replay.text


@pytest.mark.parametrize('paid', [False, True])
@pytest.mark.parametrize('removed', [False, True])
async def test_departing_commander_does_not_withdraw_granted_attack(client, db_session, incoming_battle, cross_ready,
        combat_server_dice, paid, removed):
    from tests.integration.test_commanders_strike import begin
    if paid:
        session, source, actor, combat, headers, original, first, declaration = await offered(
            client, db_session, incoming_battle, cross_ready, combat_server_dice, 'commanders')
        url = f'/game/combat/{session.id}'
        body = {**original, 'pending_reaction_id': first['reaction_prompt']['pending_reaction_id'], 'reaction_type': 'decline'}
    else:
        session, source, actor, combat, _, _, headers = cross_ready
        url, declaration, original, _ = await begin(client, db_session, cross_ready)
        body = original
    await banish(db_session, session, combat, source, removed)
    combat_server_dice(d20=[15], damage=[4])
    await complete(client, url, headers, body)
    root = (await client.post(url+'/reaction', headers=headers, json=original)).json()
    assert root['reaction_effect']['attack']['hit'] and root['reaction_effect']['damage'] > 0
    await db_session.refresh(combat)
    await db_session.refresh(source)
    assert combat.turn_states[actor.id]['reaction_used'] and source.class_resources['superiority_dice_remaining'] == 3
    assert not (await client.post(url+'/maneuver', headers=cross_ready[-2], json=declaration)).json()['pending_save']


@pytest.mark.parametrize('kind', ['riposte', 'commanders'])
@pytest.mark.parametrize('change', ['identity', 'target', 'spell', 'turn', 'position', 'duplicate_dice', 'invalid_die'])
async def test_absent_paid_attack_still_rejects_unrelated_choice(client, db_session, incoming_battle, cross_ready,
        combat_server_dice, monkeypatch, kind, change):
    session, source, actor, combat, headers, original, first, _ = await offered(
        client, db_session, incoming_battle, cross_ready, combat_server_dice, kind)
    await banish(db_session, session, combat, actor)
    await db_session.refresh(combat)
    body = {**original, 'pending_reaction_id': first['reaction_prompt']['pending_reaction_id'],
        'reaction_type': 'gwf_reroll', 'gwf_dice': [0]}
    if change == 'identity': body['pending_reaction_id'] += '-wrong'
    if change == 'target': body['target_id'] = source.id
    if change == 'spell': body['pending_spell_id'] = 'wrong-spell'
    if change == 'turn': combat.round_number += 1
    if change == 'position': combat.entity_positions = {**combat.entity_positions, 'enemy': {'x': 18, 'y': 11}}
    if change == 'duplicate_dice': body['gwf_dice'] = [0, 0]
    if change == 'invalid_die': body['gwf_dice'] = [2]
    await db_session.commit()
    states = deepcopy(combat.turn_states)
    monkeypatch.setattr('services.dnd_dice.random.randint', forbid_roll)
    response = await client.post(f'/game/combat/{session.id}/reaction', headers=headers, json=body)
    assert response.status_code == 409, response.text
    await db_session.refresh(combat)
    assert combat.turn_states == states


@pytest.mark.parametrize('kind', ['riposte', 'commanders'])
@pytest.mark.parametrize('after_commit', [False, True])
async def test_paid_cancellation_and_parent_receipts_survive_commit_fault(client, db_session, incoming_battle,
        cross_ready, combat_server_dice, monkeypatch, kind, after_commit):
    from services import combat_commanders_service, combat_riposte_protection_service
    service = combat_riposte_protection_service if kind == 'riposte' else combat_commanders_service
    session, source, actor, combat, headers, original, first, _ = await offered(
        client, db_session, incoming_battle, cross_ready, combat_server_dice, kind)
    await banish(db_session, session, combat, 'enemy')
    await db_session.refresh(source)
    resources = deepcopy(source.class_resources)
    url = f'/game/combat/{session.id}'
    body = {**original, 'pending_reaction_id': first['reaction_prompt']['pending_reaction_id'],
        'reaction_type': 'gwf_reroll', 'gwf_dice': [0]}
    monkeypatch.setattr('services.dnd_dice.random.randint', forbid_roll)
    commit = service.commit_revisioned
    async def fault(db, session, **kwargs):
        if after_commit: await commit(db, session, **kwargs)
        raise RuntimeError('cancelled reaction response lost')
    monkeypatch.setattr(service, 'commit_revisioned', fault)
    with pytest.raises(RuntimeError, match='cancelled reaction response lost'):
        await client.post(url+'/reaction', headers=headers, json=body)
    monkeypatch.setattr(service, 'commit_revisioned', commit)
    await db_session.refresh(combat)
    assert bool(combat.turn_states[actor.id].get('pending_weapon_dice')) is (not after_commit)
    await complete(client, url, headers, body)
    root = (await client.post(url+'/reaction', headers=headers, json=original)).json()
    assert not root['pending_save'] and root['reaction_effect']['cancelled'] and root['reaction_effect']['damage'] == 0
    await db_session.refresh(source)
    assert source.class_resources == resources


@pytest.mark.parametrize('kind', ['riposte', 'commanders'])
async def test_absent_weapon_choice_is_private_and_follows_operator(client, db_session, incoming_battle,
        cross_ready, combat_server_dice, monkeypatch, kind):
    from services.character_control_service import set_character_control
    session, source, actor, combat, headers, original, first, _ = await offered(
        client, db_session, incoming_battle, cross_ready, combat_server_dice, kind)
    other = cross_ready[-1] if kind == 'riposte' else cross_ready[-2]
    other_id = cross_ready[2].user_id if kind == 'riposte' else cross_ready[1].user_id
    await banish(db_session, session, combat, actor)
    url = f'/game/combat/{session.id}'
    body = {**original, 'pending_reaction_id': first['reaction_prompt']['pending_reaction_id'], 'reaction_type': 'decline'}
    view = (await client.get(url, headers=other)).json()
    assert 'pending_weapon_dice' not in str(view) and 'pending_riposte_resolution' not in str(view)
    assert (await client.post(url+'/reaction', headers=other, json=body)).status_code == 403
    await db_session.refresh(session)
    set_character_control(session, actor, user_id=other_id)
    await db_session.commit()
    assert (await client.post(url+'/reaction', headers=headers, json=body)).status_code == 403
    monkeypatch.setattr('services.dnd_dice.random.randint', forbid_roll)
    await complete(client, url, other, body)
    assert (await client.post(url+'/reaction', headers=headers, json=body)).status_code == 403
    root = await client.post(url+'/reaction', headers=other, json=original)
    assert root.status_code == 200 and not root.json()['pending_save'], root.text


@pytest.mark.parametrize('parent', ['move', 'command'])
@pytest.mark.parametrize('who', ['actor', 'target'])
async def test_nested_riposte_weapon_choice_returns_all_the_way_to_root(client, db_session, cross_ready,
        combat_server_dice, monkeypatch, parent, who):
    from tests.integration.test_riposte_protection import prepare, choice
    session, actor, target, combat, move, host, guest = cross_ready
    url, original, attack, guard = await prepare(client, db_session, cross_ready, combat_server_dice, parent=parent)
    await db_session.refresh(actor)
    actor.fighting_style = 'Great Weapon Fighting'
    actor.equipment = {'weapons': [{'name': 'Greatsword', 'equipped': True}]}
    await db_session.commit()
    first = await client.post(url+'/reaction', headers=host, json=attack)
    assert first.status_code == 200, first.text
    prompt = (await client.get(url, headers=guest)).json()['turn_states'][guard.id]['pending_protection']
    protect = choice(guard, combat, prompt, 'decline')
    combat_server_dice(d20=[15], damage=[1, 2])
    result = await client.post(url+'/reaction', headers=guest, json=protect)
    assert result.status_code == 200 and result.json()['pending_save'], result.text
    prompt = (await client.get(url, headers=host)).json()['turn_states'][actor.id]['pending_weapon_dice']
    await banish(db_session, session, combat, actor if who == 'actor' else target)
    for entity in (actor, target): await db_session.refresh(entity)
    hp, resources = target.hp_current, deepcopy(actor.class_resources)
    monkeypatch.setattr('services.dnd_dice.random.randint', forbid_roll)
    selected = {**choice(actor, combat, prompt, 'gwf_reroll'), 'gwf_dice': [0]}
    await complete(client, url, host, selected)
    for body, auth in [(attack, host), (protect, guest)]:
        replay = await client.post(url+'/reaction', headers=auth, json=body)
        assert replay.status_code == 200 and not replay.json()['pending_save'], replay.text
    origins = [('/move', move, host)] if parent == 'move' else [('/maneuver', original['body'], host), ('/reaction', original['attack'], guest)]
    for path, body, auth in origins:
        replay = await client.post(url+path, headers=auth, json=body)
        assert replay.status_code == 200 and not replay.json()['pending_save'] and not replay.json().get('pending_movement'), replay.text
    for entity in (actor, target, combat): await db_session.refresh(entity)
    assert target.hp_current == hp and actor.class_resources == resources
    assert 'pending_riposte_resolution' not in str(combat.turn_states)


@pytest.mark.parametrize('who', ['actor', 'target'])
async def test_active_riposte_weapon_choice_preserves_original_miss(client, db_session, riposte_battle,
        combat_server_dice, monkeypatch, who):
    from tests.integration.test_active_riposte import begin
    session, _, combat, headers, actor, target, original = riposte_battle
    actor.fighting_style = 'Great Weapon Fighting'
    actor.equipment = {'weapons': [{'name': 'Greatsword', 'equipped': True}]}
    await db_session.commit()
    url, first, attack = await begin(client, riposte_battle, combat_server_dice)
    combat_server_dice(d20=[15], damage=[1, 2])
    result = await client.post(url+'/reaction', headers=headers, json=attack)
    assert result.status_code == 200, result.text
    prompt = (await client.get(url, headers=headers)).json()['turn_states'][actor.id]['pending_weapon_dice']
    await banish(db_session, session, combat, actor if who == 'actor' else target)
    monkeypatch.setattr('services.dnd_dice.random.randint', forbid_roll)
    body = {**attack, 'pending_reaction_id': prompt['pending_reaction_id'], 'reaction_type': 'gwf_reroll', 'gwf_dice': [0]}
    await complete(client, url, headers, body)
    root = (await client.post(url+'/attack-roll', headers=headers, json=original)).json()
    assert not root['pending_save'] and not root['pending_riposte'] and root['d20'] == first['d20'] == 1
    replay = (await client.post(url+'/reaction', headers=headers, json=attack)).json()
    assert replay['reaction_effect']['cancelled'] and replay['reaction_effect']['damage'] == 0
