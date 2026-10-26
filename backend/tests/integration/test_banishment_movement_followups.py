"""Paid movement maneuvers close absent saves/effects without new dice or costs."""
import asyncio
from copy import deepcopy

import pytest

from tests.integration.test_ready_precision import incoming_battle  # noqa: F401
from tests.integration.test_authoritative_combat_spells import spell_battle  # noqa: F401
from tests.integration.test_spell_hit_shield import shield_battle  # noqa: F401
from tests.integration.test_ready_hit_maneuvers import stage
from tests.integration.test_ready_trigger_choice import choice
from tests.integration.test_reaction_sweeping import ready_case, sweep_choice
from tests.integration.test_reaction_maneuvering import setup_ready, movement_choice
from tests.integration.test_banishment_defense_recovery import mark_absent
from tests.integration.test_banishment_hit_protection_recovery import remove_position, forbid_roll

pytestmark = pytest.mark.integration


async def banish(db, session, combat, participant, removed=True):
    await mark_absent(db, session, combat, participant, 'return_pending' if removed else 'active')
    if removed:
        await remove_position(db, combat, participant.id)


async def saved_save(client, db, fixture, dice, name, phase):
    resources = {'indomitable_remaining': 1}
    if phase in {'bardic', 'paid_bardic'}:
        resources['bardic_inspiration'] = {'die': 'd6', 'uses_remaining': 1, 'source_id': 'bard'}
    session, hero, actor, combat, headers, url, move, release, prompt = await stage(
        client, db, fixture, dice, name, resources=resources)
    option = next(o for o in prompt['options'] if o['type'] == name + '_attack'
        and (name != 'pushing' or o['maneuver_distance_ft'] == 15))
    command = {**choice(actor, combat, prompt, option['type']),
        **{k: option[k] for k in ('maneuver_item_key', 'maneuver_distance_ft') if k in option}}
    dice(d20=[1], damage=[5])
    response = await client.post(url+'/reaction', headers=headers, json=command)
    assert response.status_code == 200 and response.json()['pending_movement'], response.text
    prompt = response.json()['reaction_prompt']
    receipts = [('/move', move), ('/reaction', release), ('/reaction', command)]
    if phase == 'paid_bardic':
        dice(d20=[1], damage=[1])
        paid = choice(hero, combat, prompt, 'bardic_maneuver_save')
        response = await client.post(url+'/reaction', headers=headers, json=paid)
        assert response.status_code == 200, response.text
        prompt = response.json()['reaction_prompt']
        receipts.append(('/reaction', paid))
    assert prompt['trigger'] == ('maneuver_saving_throw' if phase == 'bardic' else 'failed_saving_throw')
    return session, hero, actor, combat, headers, url, receipts, prompt


async def finish(client, url, headers, command, receipts=()):
    replies = await asyncio.gather(*(client.post(url+'/reaction', headers=headers, json=command) for _ in range(2)))
    assert all(r.status_code == 200 for r in replies), [r.text for r in replies]
    assert replies[0].json() == replies[1].json()
    result = replies[0].json()
    assert not result['pending_movement'], result
    for path, body in [*receipts, ('/reaction', command)]:
        replay = await client.post(url+path, headers=headers, json=body)
        assert replay.status_code == 200 and not replay.json()['pending_movement'], replay.text
    return result


@pytest.mark.parametrize('name', ['trip', 'goading', 'menacing', 'disarm', 'pushing'])
@pytest.mark.parametrize('phase', ['bardic', 'indomitable'])
@pytest.mark.parametrize('who', ['source', 'target'])
@pytest.mark.parametrize('removed', [False, True])
@pytest.mark.parametrize('decline', [False, True])
async def test_paid_save_cancels_without_new_roll(client, db_session, incoming_battle, combat_server_dice,
        monkeypatch, name, phase, who, removed, decline):
    session, hero, actor, combat, headers, url, receipts, prompt = await saved_save(
        client, db_session, incoming_battle, combat_server_dice, name, phase)
    await banish(db_session, session, combat, actor if who == 'source' else hero, removed)
    await db_session.refresh(hero)
    await db_session.refresh(actor)
    hero_resources, actor_resources = deepcopy(hero.class_resources), deepcopy(actor.class_resources)
    monkeypatch.setattr('services.dnd_dice.random.randint', forbid_roll)
    snap = (await client.get(url, headers=headers)).json()
    key = 'pending_maneuver_save' if phase == 'bardic' else 'pending_indomitable'
    assert snap['turn_states'][hero.id][key]['cancellation_reason'] == 'participant_absent'
    assert snap['turn_states'][hero.id][key]['options'] == []
    assert 'movement_attack_continuation' not in str(snap)
    command = choice(hero, combat, prompt, 'decline' if decline else 'bardic_maneuver_save' if phase == 'bardic' else 'indomitable')
    result = await finish(client, url, headers, command, receipts)
    attack, = result['movement_result']['ready_action_results']
    assert attack['cancelled'] and attack['damage'] == 0 and attack['attack_result']['d20'] == 17
    assert result['reaction_effect']['save']['d20'] == 1
    await db_session.refresh(hero)
    await db_session.refresh(actor)
    await db_session.refresh(combat)
    await db_session.refresh(session)
    assert hero.hp_current == 50 and hero.class_resources == hero_resources
    assert actor.class_resources == actor_resources and actor_resources['superiority_dice_remaining'] == 2
    assert not set(hero.conditions) & {'prone', 'goaded', 'frightened'}
    assert not session.game_state.get('ground_items')
    assert key not in combat.turn_states[hero.id] and 'movement_attack_continuation' not in str(combat.turn_states)
    if removed:
        assert (actor.id if who == 'source' else hero.id) not in combat.entity_positions


@pytest.mark.parametrize('who', ['source', 'target'])
async def test_previously_spent_bardic_stays_spent(client, db_session, incoming_battle, combat_server_dice, monkeypatch, who):
    session, hero, actor, combat, headers, url, receipts, prompt = await saved_save(
        client, db_session, incoming_battle, combat_server_dice, 'trip', 'paid_bardic')
    await banish(db_session, session, combat, actor if who == 'source' else hero)
    await db_session.refresh(hero)
    resources = deepcopy(hero.class_resources)
    monkeypatch.setattr('services.dnd_dice.random.randint', forbid_roll)
    result = await finish(client, url, headers, choice(hero, combat, prompt, 'indomitable'), receipts)
    assert result['reaction_effect']['save']['bardic_inspiration']['roll'] == 1
    await db_session.refresh(hero)
    assert hero.class_resources == resources and hero.hp_current == 50


@pytest.mark.parametrize('who', ['source', 'target', 'secondary'])
@pytest.mark.parametrize('removed', [False, True])
async def test_sweep_after_primary_wait_skips_only_unsettled_effects(client, db_session, incoming_battle,
        combat_server_dice, monkeypatch, who, removed):
    session, hero, actor, target, target_id, combat, headers, url, move, release, first = await ready_case(
        client, db_session, incoming_battle, combat_server_dice, primary_defense=True)
    command = sweep_choice(actor, combat, first['reaction_prompt'], target_id)
    combat_server_dice(d20=[1], damage=[5])
    response = await client.post(url+'/reaction', headers=headers, json=command)
    assert response.status_code == 200, response.text
    defense = choice(hero, combat, response.json()['reaction_prompt'], 'decline')
    await banish(db_session, session, combat, {'source': actor, 'target': hero, 'secondary': target}[who], removed)
    monkeypatch.setattr('services.dnd_dice.random.randint', forbid_roll)
    result = await finish(client, url, headers, defense, [('/move', move), ('/reaction', release), ('/reaction', command)])
    attack, = result['movement_result']['ready_action_results']
    assert attack['sweeping_attack']['cancelled'] and attack['sweeping_attack']['total_damage'] == 0
    assert attack['sweeping_attack']['damage_roll']['total'] == 5
    await db_session.refresh(hero)
    await db_session.refresh(target)
    await db_session.refresh(actor)
    assert hero.hp_current == (44 if who == 'secondary' else 50) and target.hp_current == 50
    assert actor.class_resources['superiority_dice_remaining'] == 2


@pytest.mark.parametrize('who', ['source', 'secondary'])
async def test_cancel_secondary_defense_keeps_completed_primary(client, db_session, incoming_battle,
        combat_server_dice, monkeypatch, who):
    session, hero, actor, target, target_id, combat, headers, url, move, release, first = await ready_case(
        client, db_session, incoming_battle, combat_server_dice, defense='parry')
    command = sweep_choice(actor, combat, first['reaction_prompt'], target_id)
    combat_server_dice(d20=[1], damage=[5])
    response = await client.post(url+'/reaction', headers=headers, json=command)
    assert response.status_code == 200, response.text
    defense = choice(target, combat, response.json()['reaction_prompt'], 'parry')
    await banish(db_session, session, combat, actor if who == 'source' else target)
    monkeypatch.setattr('services.dnd_dice.random.randint', forbid_roll)
    result = await finish(client, url, headers, defense, [('/move', move), ('/reaction', release), ('/reaction', command)])
    attack, = result['movement_result']['ready_action_results']
    assert attack['damage'] == 6 and attack['sweeping_attack']['cancelled']
    await db_session.refresh(hero)
    await db_session.refresh(target)
    assert hero.hp_current == 44 and target.hp_current == 50 and target.class_resources['superiority_dice_remaining'] == 2


@pytest.mark.parametrize('who', ['source', 'target'])
@pytest.mark.parametrize('removed', [False, True])
async def test_cancel_primary_does_not_start_paid_push(client, db_session, incoming_battle, combat_server_dice,
        monkeypatch, who, removed):
    session, hero, actor, combat, headers, url, move, release, prompt = await stage(client, db_session,
        incoming_battle, combat_server_dice, 'pushing', resources={'maneuvers_known': ['parry'], 'superiority_dice_remaining': 2})
    command = {**choice(actor, combat, prompt, 'pushing_attack'), 'maneuver_distance_ft': 15}
    combat_server_dice(d20=[1], damage=[5])
    response = await client.post(url+'/reaction', headers=headers, json=command)
    assert response.status_code == 200, response.text
    defense = choice(hero, combat, response.json()['reaction_prompt'], 'parry')
    await banish(db_session, session, combat, actor if who == 'source' else hero, removed)
    monkeypatch.setattr('services.dnd_dice.random.randint', forbid_roll)
    result = await finish(client, url, headers, defense, [('/move', move), ('/reaction', release), ('/reaction', command)])
    attack, = result['movement_result']['ready_action_results']
    assert attack['damage'] == 0 and attack['maneuver_effect']['cancelled'] and attack['maneuver_effect']['distance_ft'] == 0
    await db_session.refresh(hero)
    assert hero.hp_current == 50 and hero.class_resources['superiority_dice_remaining'] == 2


@pytest.mark.parametrize('who', ['source', 'target', 'beneficiary'])
async def test_cancelled_primary_or_absent_beneficiary_never_offers_movement(client, db_session, incoming_battle,
        combat_server_dice, monkeypatch, who):
    session, hero, actor, ally, combat, headers, url, move, release, command, first = await setup_ready(
        client, db_session, incoming_battle, combat_server_dice, parry=True)
    await banish(db_session, session, combat, {'source': actor, 'target': hero, 'beneficiary': ally}[who])
    monkeypatch.setattr('services.dnd_dice.random.randint', forbid_roll)
    result = await finish(client, url, headers, choice(hero, combat, first['reaction_prompt'], 'decline'),
        [('/move', move), ('/reaction', release), ('/reaction', command)])
    attack, = result['movement_result']['ready_action_results']
    assert attack['maneuver_effect']['cancelled']
    await db_session.refresh(hero)
    await db_session.refresh(combat)
    assert hero.hp_current == (39 if who == 'beneficiary' else 50)
    assert not combat.turn_states[ally.id].get('reaction_used') and 'pending_maneuver_move' not in str(combat.turn_states)


@pytest.mark.parametrize('removed', [False, True])
@pytest.mark.parametrize('decline', [False, True])
async def test_absent_beneficiary_closes_issued_movement_without_new_reaction(client, db_session, incoming_battle,
        combat_server_dice, monkeypatch, removed, decline):
    session, hero, actor, ally, combat, headers, url, move, release, command, first = await setup_ready(
        client, db_session, incoming_battle, combat_server_dice)
    await banish(db_session, session, combat, ally, removed)
    monkeypatch.setattr('services.dnd_dice.random.randint', forbid_roll)
    body = movement_choice(ally, combat, first['reaction_prompt'], decline=decline)
    if not decline:
        preview = await client.post(url+'/reaction-move-preview', headers=headers, json=body)
        assert preview.status_code == 409, preview.text
    snapshot = (await client.get(url, headers=headers)).json()
    assert snapshot['turn_states'][ally.id]['pending_maneuver_move']['cancellation_reason'] == 'participant_absent'
    result = await finish(client, url, headers, body, [('/move', move), ('/reaction', release), ('/reaction', command)])
    attack, = result['movement_result']['ready_action_results']
    assert attack['damage'] == 11 and attack['maneuver_effect']['cancelled']
    await db_session.refresh(hero)
    await db_session.refresh(combat)
    assert hero.hp_current == 39 and not combat.turn_states[ally.id].get('reaction_used')
    assert combat.turn_states[ally.id]['movement_used'] == 3
    if removed:
        assert ally.id not in combat.entity_positions


@pytest.mark.parametrize('phase', ['bardic', 'indomitable'])
@pytest.mark.parametrize('change', ['identity', 'target', 'turn', 'position', 'depth'])
async def test_absent_save_does_not_bypass_original_binding(client, db_session, incoming_battle,
        combat_server_dice, phase, change):
    session, hero, actor, combat, headers, url, receipts, prompt = await saved_save(
        client, db_session, incoming_battle, combat_server_dice, 'trip', phase)
    await banish(db_session, session, combat, actor)
    body = choice(hero, combat, prompt, 'decline')
    await db_session.refresh(combat)
    if change == 'identity': body['pending_reaction_id'] += '-wrong'
    if change == 'target': body['target_id'] = actor.id
    if change == 'turn': combat.round_number += 1
    if change == 'position': combat.entity_positions = {**combat.entity_positions, hero.id: {'x': 18, 'y': 10}}
    if change == 'depth':
        states = deepcopy(combat.turn_states)
        states[actor.id]['movement_attack_continuation']['movement_depth'] = 7
        combat.turn_states = states
    await db_session.commit()
    reply = await client.post(url+'/reaction', headers=headers, json=body)
    assert reply.status_code == 409, reply.text
    await db_session.refresh(combat)
    key = 'pending_maneuver_save' if phase == 'bardic' else 'pending_indomitable'
    assert combat.turn_states[hero.id].get(key)


async def test_cancelled_indomitable_still_rejects_unrolled_die(client, db_session, incoming_battle, combat_server_dice):
    session, hero, actor, combat, headers, url, _, prompt = await saved_save(
        client, db_session, incoming_battle, combat_server_dice, 'trip', 'indomitable')
    await banish(db_session, session, combat, actor)
    body = {**choice(hero, combat, prompt, 'indomitable'), 'indomitable_die': 'other'}
    assert (await client.post(url+'/reaction', headers=headers, json=body)).status_code == 400
    await finish(client, url, headers, choice(hero, combat, prompt, 'decline'))


async def boundary_case(client, db, fixture, dice, phase):
    if phase in {'bardic', 'indomitable'}:
        session, hero, actor, combat, headers, url, receipts, prompt = await saved_save(client, db, fixture, dice, 'trip', phase)
        await banish(db, session, combat, actor)
        body = choice(hero, combat, prompt, 'bardic_maneuver_save' if phase == 'bardic' else 'indomitable')
        return session, hero, actor, combat, headers, url, receipts, body, 50
    if phase == 'move':
        session, hero, actor, ally, combat, headers, url, move, release, command, first = await setup_ready(client, db, fixture, dice)
        await banish(db, session, combat, ally)
        return session, ally, actor, combat, headers, url, [('/move', move), ('/reaction', release), ('/reaction', command)], movement_choice(ally, combat, first['reaction_prompt']), 50
    if phase in {'sweep', 'sweep_primary'}:
        session, hero, actor, target, target_id, combat, headers, url, move, release, first = await ready_case(
            client, db, fixture, dice, defense='parry', primary_defense=phase == 'sweep_primary')
        command = sweep_choice(actor, combat, first['reaction_prompt'], target_id)
        dice(d20=[1], damage=[5])
        response = await client.post(url+'/reaction', headers=headers, json=command)
        assert response.status_code == 200, response.text
        await banish(db, session, combat, actor)
        reactor = hero if phase == 'sweep_primary' else target
        body = choice(reactor, combat, response.json()['reaction_prompt'], 'parry')
        return session, reactor, actor, combat, headers, url, [('/move', move), ('/reaction', release), ('/reaction', command)], body, 50
    session, hero, actor, combat, headers, url, move, release, prompt = await stage(client, db, fixture, dice, 'pushing',
        resources={'maneuvers_known': ['parry'], 'superiority_dice_remaining': 2})
    command = {**choice(actor, combat, prompt, 'pushing_attack'), 'maneuver_distance_ft': 15}
    dice(d20=[1], damage=[5])
    response = await client.post(url+'/reaction', headers=headers, json=command)
    assert response.status_code == 200, response.text
    await banish(db, session, combat, actor)
    return session, hero, actor, combat, headers, url, [('/move', move), ('/reaction', release), ('/reaction', command)], choice(hero, combat, response.json()['reaction_prompt'], 'parry'), 50


@pytest.mark.parametrize('phase', ['bardic', 'indomitable', 'move', 'sweep', 'sweep_primary', 'push'])
@pytest.mark.parametrize('after_commit', [False, True])
async def test_cancellation_atomic_with_parent_receipts(client, db_session, incoming_battle, combat_server_dice,
        monkeypatch, phase, after_commit):
    from services import state_revision_service
    session, reactor, actor, combat, headers, url, receipts, body, hp = await boundary_case(
        client, db_session, incoming_battle, combat_server_dice, phase)
    await db_session.refresh(reactor)
    resources = deepcopy(reactor.class_resources)
    monkeypatch.setattr('services.dnd_dice.random.randint', forbid_roll)
    commit = state_revision_service.commit_revisioned
    async def fault(db, session, **kwargs):
        if db.sync_session.info.get(state_revision_service.COMBAT_BATCH_KEY):
            return await commit(db, session, **kwargs)
        if after_commit:
            await commit(db, session, **kwargs)
        raise RuntimeError('followup response lost')
    monkeypatch.setattr(state_revision_service, 'commit_revisioned', fault)
    with pytest.raises(RuntimeError, match='followup response lost'):
        await client.post(url+'/reaction', headers=headers, json=body)
    monkeypatch.setattr(state_revision_service, 'commit_revisioned', commit)
    await db_session.refresh(combat)
    key = {'bardic': 'pending_maneuver_save', 'indomitable': 'pending_indomitable', 'move': 'pending_maneuver_move'}.get(phase, 'pending_attack_reaction')
    assert bool(combat.turn_states[reactor.id].get(key)) is (not after_commit)
    assert ('pending_movement_continuation' in str(combat.turn_states)) is (not after_commit)
    await finish(client, url, headers, body, receipts)
    await db_session.refresh(reactor)
    await db_session.refresh(actor)
    assert reactor.hp_current == hp and reactor.class_resources == resources
    assert actor.class_resources['superiority_dice_remaining'] == 2


@pytest.mark.parametrize('phase', ['bardic', 'indomitable', 'move'])
async def test_cancellation_and_replay_follow_current_operator(client, db_session, incoming_battle,
        combat_server_dice, sample_user, phase):
    from datetime import datetime
    from uuid import uuid4
    from api.auth import create_token
    from models import User, SessionMember
    from services.character_control_service import set_character_control
    session, reactor, actor, combat, host, url, _, body, _ = await boundary_case(
        client, db_session, incoming_battle, combat_server_dice, phase)
    await db_session.refresh(session)
    guest = User(id=str(uuid4()), username='absent-followup-guest', password_hash='unused')
    db_session.add(guest)
    await db_session.flush()
    session.is_multiplayer, session.host_user_id = True, sample_user.id
    set_character_control(session, reactor, user_id=guest.id)
    db_session.add_all([SessionMember(session_id=session.id, user_id=sample_user.id, role='host', last_seen_at=datetime.utcnow()),
        SessionMember(session_id=session.id, user_id=guest.id, character_id=reactor.id, role='player', last_seen_at=datetime.utcnow())])
    await db_session.commit()
    guest_headers = {'Authorization': f'Bearer {create_token(guest.id, guest.username)}'}
    key = {'bardic': 'pending_maneuver_save', 'indomitable': 'pending_indomitable', 'move': 'pending_maneuver_move'}[phase]
    host_view = (await client.get(url, headers=host)).json()
    guest_view = (await client.get(url, headers=guest_headers)).json()
    assert not host_view['turn_states'][reactor.id].get(key)
    assert guest_view['turn_states'][reactor.id][key]['cancellation_reason'] == 'participant_absent'
    assert (await client.post(url+'/reaction', headers=host, json=body)).status_code == 403
    result = await finish(client, url, guest_headers, body)
    await db_session.refresh(session)
    set_character_control(session, reactor, user_id=sample_user.id)
    await db_session.commit()
    assert (await client.post(url+'/reaction', headers=guest_headers, json=body)).status_code == 403
    replay = (await client.post(url+'/reaction', headers=host, json=body)).json()
    if phase == 'move':
        # The host also controls the original attacker; its Ready condition
        # is private to that operator, not to the movement beneficiary.
        ready = replay['movement_result']['ready_action_results'][0]
        guest_ready = result['movement_result']['ready_action_results'][0]
        for owned, public in ((ready, guest_ready), (ready['turn_state']['ready_action_resolved'],
                guest_ready['turn_state']['ready_action_resolved'])):
            for field in ('trigger', 'trigger_match', 'condition_text'):
                assert field in owned and field not in public
                owned.pop(field)
    assert replay == result


@pytest.mark.parametrize('name,who', [('sweeping', 'source'), ('sweeping', 'secondary'), ('maneuvering', 'secondary')])
async def test_opportunity_followup_cancellation_keeps_primary_and_ai_plan(client, db_session, shield_battle,
        combat_turn_intent, combat_server_dice, monkeypatch, name, who):
    from tests.integration.test_opportunity_precision import prepare
    from tests.integration.test_reaction_sweeping import add_secondary
    session, actor, combat, headers, url, origin, decision = await prepare(
        client, db_session, shield_battle, combat_turn_intent, monkeypatch)
    actor.class_resources = {**actor.class_resources, 'maneuvers_known': [name]}
    ally = await add_secondary(db_session, session, combat, actor, {'x': 7, 'y': 6}, defense='parry' if name == 'sweeping' else None)
    await db_session.commit()
    first = await client.post(url+'/ai-turn', headers=headers, json=origin)
    release = choice(actor, combat, first.json()['reaction_prompt'], 'opportunity_attack')
    combat_server_dice(d20=[17], damage=[3])
    hit = await client.post(url+'/reaction', headers=headers, json=release)
    assert hit.status_code == 200, hit.text
    command = {**choice(actor, combat, hit.json()['reaction_prompt'], name+'_attack'), 'target_id': ally.id}
    combat_server_dice(d20=[1], damage=[5])
    response = await client.post(url+'/reaction', headers=headers, json=command)
    assert response.status_code == 200, response.text
    await banish(db_session, session, combat, actor if who == 'source' else ally)
    body = (choice(ally, combat, response.json()['reaction_prompt'], 'parry') if name == 'sweeping'
        else movement_choice(ally, combat, response.json()['reaction_prompt'], path=[{'x': 6, 'y': 6}]))
    with monkeypatch.context() as guard:
        guard.setattr('services.dnd_dice.random.randint', forbid_roll)
        await finish(client, url, headers, body, [('/reaction', release), ('/reaction', command)])
    await db_session.refresh(session)
    await db_session.refresh(ally)
    await db_session.refresh(actor)
    assert session.game_state['enemies'][0]['hp_current'] == (94 if name == 'sweeping' else 89)
    assert ally.hp_current == 50 and actor.class_resources['superiority_dice_remaining'] == 2
    replay = await client.post(url+'/ai-turn', headers=headers, json=origin)
    assert replay.status_code == 200 and decision.await_count == 1, replay.text


@pytest.mark.parametrize('who', ['source', 'target'])
async def test_already_granted_movement_survives_source_or_original_target_absence(client, db_session, incoming_battle,
        combat_server_dice, who):
    session, hero, actor, ally, combat, headers, url, move, release, command, first = await setup_ready(
        client, db_session, incoming_battle, combat_server_dice)
    await banish(db_session, session, combat, actor if who == 'source' else hero)
    body = movement_choice(ally, combat, first['reaction_prompt'])
    await finish(client, url, headers, body, [('/move', move), ('/reaction', release), ('/reaction', command)])
    await db_session.refresh(hero)
    await db_session.refresh(combat)
    assert hero.hp_current == 39 and combat.entity_positions[ally.id] == {'x': 12, 'y': 4}
    assert combat.turn_states[ally.id]['reaction_used']


async def test_new_maneuver_offer_excludes_absent_beneficiary_even_with_old_position(client, db_session,
        incoming_battle, combat_server_dice):
    from tests.integration.test_ready_postroll_precision import prepare, trigger
    from tests.integration.test_reaction_sweeping import add_secondary
    session, hero, combat, _, _ = incoming_battle
    actor, move, url, headers = await prepare(client, db_session, incoming_battle)
    actor.class_resources = {**actor.class_resources, 'maneuvers_known': ['maneuvering']}
    ally = await add_secondary(db_session, session, combat, actor, {'x': 10, 'y': 4})
    await db_session.commit()
    await banish(db_session, session, combat, ally, removed=False)
    combat_server_dice(d20=[17], damage=[3])
    first, _ = await trigger(client, url, headers, actor, combat, move)
    prompt = first['reaction_prompt']
    assert prompt['maneuver_stage'] == 'hit'
    assert ally.id not in [option.get('target_id') for option in prompt['options']]
