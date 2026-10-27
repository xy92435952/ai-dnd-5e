"""Rebuke's pre-cast and post-HP checkpoints preserve different paid state."""
import asyncio
from copy import deepcopy
from uuid import uuid4

import pytest

from tests.integration.test_active_protection import active_battle, protection_battle, incoming_battle, choice  # noqa: F401
from tests.integration.test_active_hit_confirmation import hit_battle  # noqa: F401
from tests.integration.test_active_after_damage import after_battle, begin as active_begin  # noqa: F401
from tests.integration.test_active_concentration import decision
from tests.integration.test_cross_character_ready import cross_ready  # noqa: F401
from tests.integration.test_character_rebuke import begin as ready_begin
from tests.integration.test_banishment_defense_recovery import mark_absent, STATUSES
from tests.integration.test_banishment_hit_protection_recovery import remove_position, forbid_roll
from tests.integration.test_legendary_protection import battle as legendary_battle, start as legendary_start  # noqa: F401

pytestmark = pytest.mark.integration


@pytest.fixture
def lifecycle_battle(request, family):
    return request.getfixturevalue('after_battle' if family == 'active' else 'cross_ready')


async def stage(client, db, battle, dice, family, *, concentration=False):
    if family == 'active':
        session, _, combat, host, caster, target, _ = battle
        guest = host
        if concentration:
            target.concentration = 'Bless'
            target.class_resources = {'indomitable_remaining': 1}
            await db.commit()
        url, root_request, first, rebuke = await active_begin(client, battle, dice)
        route = '/damage-roll'
    else:
        session, caster, target, combat, root_request, host, guest = battle
        url, first, rebuke = await ready_begin(client, db, battle, dice, concentration=concentration)
        route = '/move'
    for obj in (caster, target, combat):
        await db.refresh(obj)
    return dict(session=session, combat=combat, host=host, guest=guest, caster=caster, target=target,
        url=url, root_request=root_request, route=route, first=first, rebuke=rebuke,
        hp=(caster.hp_current, target.hp_current), resources=deepcopy(target.class_resources),
        states=deepcopy(combat.turn_states))


async def verify_parent(client, case):
    root = await client.post(case['url']+case['route'], headers=case['host'], json=case['root_request'])
    assert root.status_code == 200 and not root.json().get('pending_save') and not root.json().get('pending_movement'), root.text
    result = root.json()
    if case['route'] == '/damage-roll':
        assert result['total_damage'] == case['first']['total_damage']
        assert result['damage_rolls'] == case['first']['damage_rolls']
    else:
        assert result['ready_action_results'][0]['damage'] == case['first']['ready_action_results'][0]['damage']
    return result


@pytest.mark.parametrize('family', ['active', 'ready'])
@pytest.mark.parametrize('who', ['caster', 'target'])
@pytest.mark.parametrize('status', STATUSES)
@pytest.mark.parametrize('decline', [False, True])
@pytest.mark.parametrize('removed', [False, True])
async def test_absent_precast_rebuke_closes_without_starting_spell(client, db_session, lifecycle_battle,
        combat_server_dice, monkeypatch, family, who, status, decline, removed):
    case = await stage(client, db_session, lifecycle_battle, combat_server_dice, family)
    participant = case[who]
    await mark_absent(db_session, case['session'], case['combat'], participant, status)
    if removed:
        await remove_position(db_session, case['combat'], participant.id)
    monkeypatch.setattr('services.dnd_dice.random.randint', forbid_roll)
    snapshot = (await client.get(case['url'], headers=case['host'])).json()
    prompt = snapshot['turn_states'][case['caster'].id]['pending_attack_reaction']
    assert prompt['options'] == [] and prompt['can_react']
    assert prompt['cancelled_action'] == 'reaction_spell_unpaid'
    answer = {**case['rebuke'], **({'reaction_type': 'decline'} if decline else {})}
    results = await asyncio.gather(*(client.post(case['url']+'/reaction', headers=case['host'], json=answer) for _ in range(2)))
    assert results[0].status_code == 200, results[0].text
    done = results[0].json()
    assert results[1].status_code == 200 and results[1].json() == done
    assert not done['pending_save'] and not done.get('pending_movement')
    assert done['reaction_effect']['cancelled'] and done['reaction_effect']['cast_not_started']
    assert not done.get('dice_roll')
    await verify_parent(client, case)
    for obj in (case['caster'], case['target'], case['combat']):
        await db_session.refresh(obj)
    assert (case['caster'].hp_current, case['target'].hp_current) == case['hp']
    assert case['caster'].spell_slots['1st'] == 2
    assert not case['combat'].turn_states[case['caster'].id].get('reaction_used')
    assert case['combat'].turn_states[case['target'].id].get('reaction_used') == case['states'][case['target'].id].get('reaction_used')


async def concentration_stage(client, db, battle, dice, family):
    case = await stage(client, db, battle, dice, family, concentration=True)
    dice(d20=[20, 1], damage=[6, 4])
    reply = await client.post(case['url']+'/reaction', headers=case['host'], json=case['rebuke'])
    assert reply.status_code == 200 and reply.json()['pending_save'], reply.text
    for obj in (case['target'], case['combat']):
        await db.refresh(obj)
    case['paid'] = reply.json()
    case['hp'] = (case['hp'][0], case['target'].hp_current)
    case['pending'] = deepcopy(case['combat'].turn_states[case['target'].id]['pending_indomitable'])
    assert case['pending']['continuation']['kind'] == 'concentration'
    assert case['pending']['continuation']['pending_hit']['reaction_spell_origin']
    case['answer'] = decision(case['target'], case['combat'], case['pending'], 'indomitable')
    return case


@pytest.mark.parametrize('family', ['active', 'ready'])
@pytest.mark.parametrize('concentration', [None, 'Web'])
@pytest.mark.parametrize('status', STATUSES)
@pytest.mark.parametrize('decline', [False, True])
async def test_obsolete_rebuke_concentration_preserves_paid_hp_and_replacement(client, db_session,
        lifecycle_battle, combat_server_dice, monkeypatch, family, concentration, status, decline):
    case = await concentration_stage(client, db_session, lifecycle_battle, combat_server_dice, family)
    target = case['target']
    await mark_absent(db_session, case['session'], case['combat'], target, status)
    target.concentration = concentration
    await db_session.commit()
    await remove_position(db_session, case['combat'], target.id)
    monkeypatch.setattr('services.dnd_dice.random.randint', forbid_roll)
    answer = {**case['answer'], **({'reaction_type': 'decline'} if decline else {})}
    response = await client.post(case['url']+'/reaction', headers=case['guest'], json=answer)
    assert response.status_code == 200 and not response.json()['pending_save'], response.text
    check = response.json()['concentration_check']
    assert check['cancelled'] and not check['broke'] and not check.get('indomitable')
    assert not response.json().get('dice_roll')
    old = await client.post(case['url']+'/reaction', headers=case['host'], json=case['rebuke'])
    assert old.status_code == 200 and not old.json()['pending_save'], old.text
    effect = old.json()['reaction_effect']
    assert effect['damage_dealt'] == case['paid']['reaction_effect']['damage_dealt']
    assert effect['damage_roll'] == case['paid']['reaction_effect']['damage_roll']
    assert effect['concentration_check']['cancelled'] and not effect.get('cancelled')
    assert old.json()['target_state']['concentration'] == concentration
    await verify_parent(client, case)
    for obj in (case['caster'], target):
        await db_session.refresh(obj)
    assert (case['caster'].hp_current, target.hp_current) == case['hp']
    assert case['caster'].spell_slots['1st'] == 1 and target.concentration == concentration
    assert target.class_resources['indomitable_remaining'] == case['resources']['indomitable_remaining']
    assert (await client.post(case['url']+'/reaction', headers=case['guest'], json=answer)).json() == response.json()


@pytest.mark.parametrize('family', ['active', 'ready'])
@pytest.mark.parametrize('who', ['caster', 'target'])
@pytest.mark.parametrize('kind', ['indomitable', 'decline'])
async def test_valid_paid_rebuke_concentration_finishes_even_when_a_participant_leaves(client, db_session,
        lifecycle_battle, combat_server_dice, family, who, kind):
    case = await concentration_stage(client, db_session, lifecycle_battle, combat_server_dice, family)
    await mark_absent(db_session, case['session'], case['combat'], case[who])
    await remove_position(db_session, case['combat'], case[who].id)
    combat_server_dice(d20=[20])
    answer = {**case['answer'], 'reaction_type': kind}
    response = await client.post(case['url']+'/reaction', headers=case['guest'], json=answer)
    assert response.status_code == 200 and not response.json()['pending_save'], response.text
    check = response.json()['concentration_check']
    assert not check.get('cancelled') and check['broke'] == (kind == 'decline')
    target = case['target']
    await db_session.refresh(target)
    assert target.hp_current == case['hp'][1]
    assert target.concentration == ('Bless' if kind == 'indomitable' else None)
    assert target.class_resources['indomitable_remaining'] == case['resources']['indomitable_remaining'] - int(kind == 'indomitable')
    old = (await client.post(case['url']+'/reaction', headers=case['host'], json=case['rebuke'])).json()
    assert old['reaction_effect']['concentration_check'] == check
    assert old['reaction_effect']['damage_dealt'] == case['paid']['reaction_effect']['damage_dealt']
    await verify_parent(client, case)
    assert (await client.post(case['url']+'/reaction', headers=case['guest'], json=answer)).json() == response.json()


@pytest.mark.parametrize('family', ['active', 'ready'])
@pytest.mark.parametrize('phase', ['precast', 'concentration'])
@pytest.mark.parametrize('fault', ['before', 'after'])
async def test_lifecycle_cancel_commits_with_its_parent(client, db_session, lifecycle_battle,
        combat_server_dice, monkeypatch, family, phase, fault):
    from services import state_revision_service as revisions
    from services import combat_active_after_damage_service as active
    case = await (concentration_stage if phase == 'concentration' else stage)(
        client, db_session, lifecycle_battle, combat_server_dice, family)
    participant = case['target'] if phase == 'concentration' else case['caster']
    await mark_absent(db_session, case['session'], case['combat'], participant)
    if phase == 'concentration':
        participant.concentration = 'Web'
        await db_session.commit()
    await remove_position(db_session, case['combat'], participant.id)
    module = active if family == 'active' else revisions
    original = module.commit_revisioned
    async def fail(db, session, **kwargs):
        if db.sync_session.info.get(revisions.COMBAT_BATCH_KEY):
            return await original(db, session, **kwargs)
        if fault == 'after':
            await original(db, session, **kwargs)
        raise RuntimeError('rebuke lifecycle commit fault')
    monkeypatch.setattr(module, 'commit_revisioned', fail)
    monkeypatch.setattr('services.dnd_dice.random.randint', forbid_roll)
    answer = case['answer'] if phase == 'concentration' else case['rebuke']
    headers = case['guest'] if phase == 'concentration' else case['host']
    with pytest.raises(RuntimeError, match='rebuke lifecycle commit fault'):
        await client.post(case['url']+'/reaction', headers=headers, json=answer)
    monkeypatch.setattr(module, 'commit_revisioned', original)
    await db_session.refresh(case['combat'])
    key = 'pending_indomitable' if phase == 'concentration' else 'pending_attack_reaction'
    assert bool(case['combat'].turn_states[participant.id].get(key)) == (fault == 'before')
    done = await client.post(case['url']+'/reaction', headers=headers, json=answer)
    assert done.status_code == 200 and not done.json()['pending_save'], done.text
    assert (await client.post(case['url']+'/reaction', headers=headers, json=answer)).json() == done.json()
    await verify_parent(client, case)
    for obj in (case['caster'], case['target']):
        await db_session.refresh(obj)
    assert (case['caster'].hp_current, case['target'].hp_current) == case['hp']
    assert case['caster'].spell_slots['1st'] == (1 if phase == 'concentration' else 2)


@pytest.mark.parametrize('family', ['active', 'ready'])
@pytest.mark.parametrize('field', ['target_id', 'combat_id', 'pending_reaction_id', 'pending_spell_id', 'reaction_type'])
async def test_absent_precast_choice_keeps_original_binding(client, db_session, lifecycle_battle,
        combat_server_dice, monkeypatch, family, field):
    case = await stage(client, db_session, lifecycle_battle, combat_server_dice, family)
    await mark_absent(db_session, case['session'], case['combat'], case['caster'])
    monkeypatch.setattr('services.dnd_dice.random.randint', forbid_roll)
    wrong = {**case['rebuke'], field: 'shield' if field == 'reaction_type' else str(uuid4())}
    rejected = await client.post(case['url']+'/reaction', headers=case['host'], json=wrong)
    assert rejected.status_code == 409, rejected.text
    await db_session.refresh(case['combat'])
    assert case['combat'].turn_states[case['caster'].id]['pending_attack_reaction']['pending_reaction_id'] == case['rebuke']['pending_reaction_id']
    done = await client.post(case['url']+'/reaction', headers=case['host'], json=case['rebuke'])
    assert done.status_code == 200 and done.json()['reaction_effect']['cast_not_started'], done.text
    await verify_parent(client, case)


@pytest.mark.parametrize('phase', ['precast', 'concentration'])
async def test_lifecycle_recovery_follows_controller_in_http_and_ws(client, db_session, cross_ready,
        combat_server_dice, monkeypatch, phase):
    from unittest.mock import AsyncMock
    from api.combat._shared import _broadcast_combat
    from schemas.ws_events import CombatUpdate
    from services.character_control_service import set_character_control
    from services.ws_manager import ws_manager
    case = await (concentration_stage if phase == 'concentration' else stage)(
        client, db_session, cross_ready, combat_server_dice, 'ready')
    actor = case['target'] if phase == 'concentration' else case['caster']
    other = case['caster'] if phase == 'concentration' else case['target']
    await mark_absent(db_session, case['session'], case['combat'], actor)
    if phase == 'concentration':
        actor.concentration = 'Web'
        await db_session.commit()
    key = 'pending_indomitable' if phase == 'concentration' else 'pending_attack_reaction'
    own, watcher = (case['guest'], case['host']) if phase == 'concentration' else (case['host'], case['guest'])
    answer = case['answer'] if phase == 'concentration' else case['rebuke']
    snapshot = (await client.get(case['url'], headers=own)).json()
    assert snapshot['turn_states'][actor.id][key]['cancellation_reason'] == 'participant_absent'
    assert 'reaction_spell_origin' not in str(snapshot)
    assert key not in (await client.get(case['url'], headers=watcher)).json()['turn_states'][actor.id]
    assert (await client.post(case['url']+'/reaction', headers=watcher, json=answer)).status_code == 403
    sent = AsyncMock()
    monkeypatch.setattr(ws_manager, 'send_to_user', sent)
    monkeypatch.setattr(ws_manager, 'online_users', AsyncMock(return_value=[actor.user_id, other.user_id]))
    await _broadcast_combat(case['session'], case['combat'], CombatUpdate(action='reaction'), db=db_session)
    views = {call.args[1]: call.args[2] for call in sent.await_args_list}
    assert key not in str(views[other.user_id])
    assert 'participant_absent' in str(views[actor.user_id])
    assert 'pending_movement_continuation' not in str(views)
    assert 'reaction_spell_origin' not in str(views)
    await db_session.refresh(case['session'])
    set_character_control(case['session'], actor, user_id=other.user_id)
    await db_session.commit()
    assert (await client.post(case['url']+'/reaction', headers=own, json=answer)).status_code == 403
    monkeypatch.setattr('services.dnd_dice.random.randint', forbid_roll)
    done = await client.post(case['url']+'/reaction', headers=watcher, json=answer)
    assert done.status_code == 200 and not done.json()['pending_save'], done.text
    assert (await client.post(case['url']+'/reaction', headers=own, json=answer)).status_code == 403
    assert (await client.post(case['url']+'/reaction', headers=watcher, json=answer)).json() == done.json()
    if phase == 'precast': case['host'] = watcher
    await verify_parent(client, case)


@pytest.mark.parametrize('who', ['caster', 'target'])
@pytest.mark.parametrize('decline', [False, True])
async def test_enemy_attack_rebuke_cannot_target_absent_participant(client, db_session, incoming_battle,
        combat_server_dice, monkeypatch, who, decline):
    from tests.integration.test_incoming_attack_timing import ai_turn
    session, caster, combat, headers, model = incoming_battle
    caster.known_spells, caster.concentration = ['Hellish Rebuke'], None
    await db_session.commit()
    combat_server_dice(d20=[15], damage=[4])
    first = await ai_turn(client, incoming_battle)
    assert first['reaction_prompt']['resolution_stage'] == 'after_damage'
    await db_session.refresh(caster)
    await db_session.refresh(combat)
    hp = caster.hp_current
    slots = dict(caster.spell_slots)
    answer = choice(caster, combat, first['reaction_prompt'], 'decline' if decline else 'hellish_rebuke')
    await mark_absent(db_session, session, combat, caster if who == 'caster' else 'enemy')
    await remove_position(db_session, combat, caster.id if who == 'caster' else 'enemy')
    monkeypatch.setattr('services.dnd_dice.random.randint', forbid_roll)
    url = f'/game/combat/{session.id}'
    done = await client.post(url+'/reaction', headers=headers, json=answer)
    assert done.status_code == 200 and done.json()['reaction_effect']['cast_not_started'], done.text
    assert (await client.post(url+'/reaction', headers=headers, json=answer)).json() == done.json()
    await db_session.refresh(caster)
    await db_session.refresh(session)
    await db_session.refresh(combat)
    assert caster.hp_current == hp and caster.spell_slots == slots
    assert session.game_state['enemies'][0]['hp_current'] == 100
    assert not combat.turn_states[caster.id].get('pending_attack_reaction')
    assert not combat.turn_states[caster.id].get('reaction_used')
    assert model.await_count == 1


@pytest.mark.parametrize('outcome', ['obsolete', 'replacement', 'valid_success', 'valid_decline'])
async def test_old_paid_save_and_defense_receipts_finish_their_rebuke_concentration(client, db_session,
        after_battle, combat_server_dice, monkeypatch, outcome):
    case = await stage(client, db_session, after_battle, combat_server_dice, 'active', concentration=True)
    target, combat = case['target'], case['combat']
    target.known_spells = ['Absorb Elements']
    target.class_resources = {**target.class_resources, 'bardic_inspiration': {'die': 'd6', 'uses_remaining': 1}}
    await db_session.commit()
    combat_server_dice(d20=[11], damage=[6, 4])
    cast = await client.post(case['url']+'/reaction', headers=case['host'], json=case['rebuke'])
    assert cast.status_code == 200, cast.text
    bardic = decision(target, combat, cast.json()['reaction_prompt'], 'bardic_reaction_save')
    combat_server_dice(damage=[6])
    save = await client.post(case['url']+'/reaction', headers=case['host'], json=bardic)
    assert save.status_code == 200 and save.json()['reaction_effect']['awaiting_damage'], save.text
    defense = choice(target, combat, save.json()['reaction_prompt'], 'absorb_elements')
    combat_server_dice(d20=[1])
    paid = await client.post(case['url']+'/reaction', headers=case['host'], json=defense)
    assert paid.status_code == 200 and paid.json()['pending_concentration'], paid.text
    await db_session.refresh(target)
    await db_session.refresh(combat)
    hp = target.hp_current
    answer = decision(target, combat, combat.turn_states[target.id]['pending_indomitable'])
    await mark_absent(db_session, case['session'], combat, target)
    obsolete = outcome in {'obsolete', 'replacement'}
    replacement = 'Web' if outcome == 'replacement' else 'Bless' if outcome == 'valid_success' else None
    if obsolete:
        target.concentration = replacement
    await db_session.commit()
    if outcome == 'valid_success':
        combat_server_dice(d20=[20])
    else:
        if outcome == 'valid_decline': answer['reaction_type'] = 'decline'
        monkeypatch.setattr('services.dnd_dice.random.randint', forbid_roll)
    done = await client.post(case['url']+'/reaction', headers=case['host'], json=answer)
    assert done.status_code == 200 and not done.json()['pending_save'], done.text
    for old_request in [case['rebuke'], bardic, defense]:
        old = await client.post(case['url']+'/reaction', headers=case['host'], json=old_request)
        assert old.status_code == 200 and not old.json()['pending_save'], old.text
        effect = old.json()['reaction_effect']
        if old_request is defense:
            assert bool(effect['incoming_attack']['concentration_check'].get('cancelled')) == obsolete
            assert effect['incoming_attack']['target_state']['concentration'] == replacement
        else:
            assert not effect['awaiting_save'] and not effect['awaiting_damage']
            assert bool(effect['concentration_check'].get('cancelled')) == obsolete
            assert not effect.get('cancelled')
        assert old.json()['target_state']['concentration'] == replacement
    await verify_parent(client, case)
    await db_session.refresh(target)
    assert target.hp_current == hp and target.concentration == replacement
    assert target.spell_slots['1st'] == 1
    assert target.class_resources['bardic_inspiration']['uses_remaining'] == 0
    assert target.class_resources['indomitable_remaining'] == int(outcome != 'valid_success')


@pytest.mark.parametrize('who', ['caster', 'target'])
@pytest.mark.parametrize('decline', [False, True])
async def test_precast_cancel_keeps_paid_legendary_attack_and_guard_receipt(client, db_session,
        legendary_battle, boss_window_intent, combat_server_dice, monkeypatch, who, decline):
    from services.character_control_service import set_character_control
    session, guard, combat, headers, _, caster = legendary_battle
    set_character_control(session, caster, user_id=session.user_id)
    caster.known_spells, caster.spell_slots, caster.concentration = ['Hellish Rebuke'], {'1st': 2}, None
    await db_session.commit()
    root_request, first = await legendary_start(client, legendary_battle, boss_window_intent)
    guard_request = choice(guard, combat, first['reaction_prompt'], 'decline')
    url = f'/game/combat/{session.id}'
    combat_server_dice(d20=[15], damage=[4])
    hit = await client.post(url+'/reaction', headers=headers, json=guard_request)
    assert hit.status_code == 200, hit.text
    prompt = hit.json()['reaction_prompt']
    assert prompt['resolution_stage'] == 'after_damage'
    paid_attack = deepcopy(hit.json()['legendary_action']['attack'])
    await db_session.refresh(caster)
    hp = caster.hp_current
    answer = choice(caster, combat, prompt, 'decline' if decline else 'hellish_rebuke')
    await mark_absent(db_session, session, combat, caster if who == 'caster' else 'enemy')
    await remove_position(db_session, combat, caster.id if who == 'caster' else 'enemy')
    monkeypatch.setattr('services.dnd_dice.random.randint', forbid_roll)
    done = await client.post(url+'/reaction', headers=headers, json=answer)
    assert done.status_code == 200 and not done.json()['pending_save'], done.text
    assert done.json()['reaction_effect']['cast_not_started']
    for route, request in [('/legendary-action', root_request), ('/reaction', guard_request), ('/reaction', answer)]:
        old = await client.post(url+route, headers=headers, json=request)
        assert old.status_code == 200 and not old.json()['pending_save'], old.text
        attack = old.json().get('legendary_action', old.json())
        assert attack['attack'] == paid_attack and attack['damage'] == hit.json()['legendary_action']['damage']
    for obj in (caster, combat, session):
        await db_session.refresh(obj)
    assert caster.hp_current == hp and caster.spell_slots['1st'] == 2
    assert not combat.turn_states[caster.id].get('reaction_used')
    assert session.game_state['enemies'][0]['hp_current'] == 100
    assert session.game_state['enemies'][0]['legendary_action_uses_remaining'] == 2


@pytest.mark.parametrize('change', ['resources', 'reaction_used', 'shape'])
async def test_obsolete_unpaid_rebuke_needs_no_current_cast_resources(client, db_session, after_battle,
        combat_server_dice, monkeypatch, change):
    case = await stage(client, db_session, after_battle, combat_server_dice, 'active')
    caster, combat = case['caster'], case['combat']
    await mark_absent(db_session, case['session'], combat, caster)
    if change == 'resources': caster.known_spells, caster.spell_slots = [], {'1st': 0}
    if change == 'shape': caster.class_resources = {**caster.class_resources, 'wild_shape_active': True}
    if change == 'reaction_used':
        await db_session.refresh(combat)
        combat.turn_states = {**combat.turn_states, caster.id: {**combat.turn_states[caster.id], 'reaction_used': True}}
    await db_session.commit()
    monkeypatch.setattr('services.dnd_dice.random.randint', forbid_roll)
    done = await client.post(case['url']+'/reaction', headers=case['host'], json=case['rebuke'])
    assert done.status_code == 200 and done.json()['reaction_effect']['cast_not_started'], done.text
    await verify_parent(client, case)
    for obj in (caster, combat):
        await db_session.refresh(obj)
    assert caster.spell_slots['1st'] == (0 if change == 'resources' else 2)
    assert bool(combat.turn_states[caster.id].get('reaction_used')) == (change == 'reaction_used')
