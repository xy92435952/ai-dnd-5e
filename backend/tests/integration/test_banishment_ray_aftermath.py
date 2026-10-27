"""A paid ray retains HP and dice while absent participants finish child choices."""
import asyncio
from copy import deepcopy
from uuid import uuid4

import pytest

from tests.integration.test_authoritative_combat_spells import spell_battle  # noqa: F401
from tests.integration.test_spell_hit_shield import shield_battle, choice  # noqa: F401
from tests.integration.test_ray_damage_reactions import start, KINDS
from tests.integration.test_ray_concentration import configure_ward, save_choice, rays_from_result
from tests.integration.test_banishment_ray_defense import saved_ray
from tests.integration.test_banishment_defense_recovery import mark_absent, STATUSES
from tests.integration.test_banishment_hit_protection_recovery import remove_position, forbid_roll

pytestmark = pytest.mark.integration


async def concentration_stage(client, db, battle, dice, intent, monkeypatch, kind):
    _, _, combat, headers, _, ward = battle
    await configure_ward(db, ward)
    dice(d20=[15, 1], damage=[5])
    url, root, source, first, model = await start(client, db, battle, intent, monkeypatch, kind=kind, mode='concentration')
    await db.refresh(combat)
    await db.refresh(ward)
    pending = deepcopy(combat.turn_states[ward.id]['pending_indomitable'])
    ray = deepcopy(saved_ray(combat.turn_states, source, kind))
    assert ward.hp_current == 90 and ray['ray_damage']['application']['target_state']['damage'] == 10
    return dict(url=url, root=root, source=source, first=first, model=model, prompt=pending,
        ray=ray, answer=save_choice(ward, combat, pending))


async def verify_paid_ray(client, db, battle, case, kind, done):
    session, caster, combat, headers, _, ward = battle
    rays = rays_from_result(kind, done)
    original = case['ray']['ray_damage']['application']
    assert rays[0]['attack_roll'] == case['ray']['attack_roll']
    assert rays[0]['damage'] == original['target_state']['damage'] == 10
    assert rays[0]['raw_damage'] == original['result_damage']
    for key, value in original['dice_detail'].items():
        if key != 'concentration_check':
            assert rays[0]['dice_detail'][key] == value
    assert sum(r['damage'] for r in rays) == 10
    assert not done.get('pending_save') and not done.get('pending_defense') and not done.get('pending_movement')
    for obj in (session, caster, combat, ward):
        await db.refresh(obj)
    assert ward.hp_current == 90
    paid = caster.spell_slots if case['source'] == caster.id else session.game_state['enemies'][0]['spell_slots']
    assert paid['2nd'] == 1
    route = '/move' if kind.startswith('ready_') else '/ai-turn' if kind == 'ai' else '/spell-confirm'
    old = await client.post(case['url']+route, headers=headers, json=case['root'])
    if kind == 'ai':
        assert old.status_code == 409 and combat.current_turn_index != 0
        assert case['model'].call_count == 1
    else:
        assert old.status_code == 200 and not old.json().get('pending_save') and not old.json().get('pending_movement'), old.text
        root_rays = old.json()['ready_action_results'][-1]['dice_detail']['rays'] if kind.startswith('ready_') else old.json()['dice_detail']['rays']
        assert root_rays == rays
    return rays


@pytest.mark.parametrize('kind', KINDS)
@pytest.mark.parametrize('replacement', [None, 'Web'])
@pytest.mark.parametrize('status', STATUSES)
@pytest.mark.parametrize('decline', [False, True])
async def test_obsolete_ray_concentration_closes_without_undoing_paid_injury(client, db_session, shield_battle,
        combat_server_dice, combat_turn_intent, monkeypatch, kind, replacement, status, decline):
    session, _, combat, headers, _, ward = shield_battle
    case = await concentration_stage(client, db_session, shield_battle, combat_server_dice, combat_turn_intent, monkeypatch, kind)
    await mark_absent(db_session, session, combat, ward, status)
    ward.concentration = replacement
    await db_session.commit()
    if replacement is None:
        await remove_position(db_session, combat, ward.id)
    monkeypatch.setattr('services.dnd_dice.random.randint', forbid_roll)
    snapshot = (await client.get(case['url'], headers=headers)).json()
    prompt = snapshot['turn_states'][ward.id]['pending_indomitable']
    assert prompt['cancelled_action'] == 'concentration' and prompt['options'] == []
    assert 'continuation' not in prompt
    answer = {**case['answer'], **({'reaction_type': 'decline'} if decline else {})}
    a, b = await asyncio.gather(*(client.post(case['url']+'/reaction', headers=headers, json=answer) for _ in range(2)))
    assert a.status_code == b.status_code == 200, (a.text, b.text)
    assert a.json() == b.json()
    await verify_paid_ray(client, db_session, shield_battle, case, kind, a.json())
    check = a.json()['concentration_check']
    assert check['cancelled'] and not check['broke'] and check['spell_name'] == 'Bless'
    assert not a.json().get('dice_roll')
    assert ward.concentration == replacement and ward.class_resources['indomitable_remaining'] == 3


@pytest.mark.parametrize('kind', KINDS)
@pytest.mark.parametrize('who', ['caster', 'target'])
@pytest.mark.parametrize('decline', [False, True])
async def test_still_valid_ray_concentration_keeps_original_choice(client, db_session, shield_battle,
        combat_server_dice, combat_turn_intent, monkeypatch, kind, who, decline):
    session, caster, combat, headers, _, ward = shield_battle
    case = await concentration_stage(client, db_session, shield_battle, combat_server_dice, combat_turn_intent, monkeypatch, kind)
    participant = ward if who == 'target' else caster if case['source'] == caster.id else 'enemy'
    await mark_absent(db_session, session, combat, participant)
    await remove_position(db_session, combat, ward.id if who == 'target' else case['source'])
    combat_server_dice(d20=[20], damage=[5])
    if decline:
        monkeypatch.setattr('services.dnd_dice.random.randint', forbid_roll)
    snapshot = (await client.get(case['url'], headers=headers)).json()
    assert not snapshot['turn_states'][ward.id]['pending_indomitable'].get('cancellation_reason')
    answer = {**case['answer'], **({'reaction_type': 'decline'} if decline else {})}
    done = await client.post(case['url']+'/reaction', headers=headers, json=answer)
    assert done.status_code == 200, done.text
    await verify_paid_ray(client, db_session, shield_battle, case, kind, done.json())
    assert ward.concentration == (None if decline else 'Bless')
    assert ward.class_resources['indomitable_remaining'] == (3 if decline else 2)
    assert not done.json()['concentration_check'].get('cancelled')
    assert (await client.post(case['url']+'/reaction', headers=headers, json=answer)).json() == done.json()


async def aftermath_stage(client, db, battle, dice, intent, monkeypatch, kind):
    _, _, combat, headers, _, ward = battle
    dice(d20=[15], damage=[5])
    url, root, source, first, model = await start(client, db, battle, intent, monkeypatch, kind=kind, mode='after_damage')
    await db.refresh(combat)
    prompt = deepcopy(combat.turn_states[ward.id]['pending_attack_reaction'])
    ray = deepcopy(saved_ray(combat.turn_states, source, kind))
    return dict(url=url, root=root, source=source, first=first, model=model, prompt=prompt,
        ray=ray, answer=choice(ward, combat, prompt, 'hellish_rebuke'))


@pytest.mark.parametrize('kind', KINDS)
@pytest.mark.parametrize('who', ['caster', 'target'])
@pytest.mark.parametrize('decline', [False, True])
async def test_ray_precast_rebuke_closes_and_preserves_original_ray(client, db_session, shield_battle,
        combat_server_dice, combat_turn_intent, monkeypatch, kind, who, decline):
    session, caster, combat, headers, _, ward = shield_battle
    case = await aftermath_stage(client, db_session, shield_battle, combat_server_dice, combat_turn_intent, monkeypatch, kind)
    await mark_absent(db_session, session, combat, ward if who == 'target' else caster if case['source'] == caster.id else 'enemy')
    await remove_position(db_session, combat, ward.id if who == 'target' else case['source'])
    monkeypatch.setattr('services.dnd_dice.random.randint', forbid_roll)
    answer = {**case['answer'], **({'reaction_type': 'decline'} if decline else {})}
    done = await client.post(case['url']+'/reaction', headers=headers, json=answer)
    assert done.status_code == 200, done.text
    await verify_paid_ray(client, db_session, shield_battle, case, kind, done.json())
    assert done.json()['reaction_effect']['cast_not_started']
    assert ward.spell_slots['1st'] == 3 and not combat.turn_states[ward.id].get('reaction_used')
    assert (await client.post(case['url']+'/reaction', headers=headers, json=answer)).json() == done.json()


async def paid_rebuke_stage(client, db, battle, dice, intent, monkeypatch, kind, phase):
    case = await aftermath_stage(client, db, battle, dice, intent, monkeypatch, kind)
    _, caster, combat, headers, _, _ = battle
    await db.refresh(caster)
    await configure_ward(db, caster)
    caster.concentration = 'Bless' if phase == 'concentration' else None
    caster.known_spells = ['Absorb Elements'] if phase == 'defense' else []
    caster.spell_slots = {**caster.spell_slots, '1st': 2}
    if phase == 'bardic':
        caster.class_resources = {**caster.class_resources, 'bardic_inspiration': {'die': 'd6', 'uses_remaining': 1}}
    await db.commit()
    dice(d20=[20, 1] if phase == 'concentration' else [20] if phase == 'defense' else [1], damage=[6, 4])
    paid = await client.post(case['url']+'/reaction', headers=headers, json=case['answer'])
    assert paid.status_code == 200 and paid.json()['pending_after_damage'], paid.text
    await db.refresh(combat)
    await db.refresh(caster)
    key = 'pending_reaction_save' if phase == 'bardic' else 'pending_attack_reaction' if phase == 'defense' else 'pending_indomitable'
    p = deepcopy(combat.turn_states[caster.id][key])
    case.update(rebuke=case['answer'], paid=paid.json(), caster_hp=caster.hp_current,
        caster_resources=deepcopy(caster.class_resources), child_prompt=p)
    case['answer'] = (choice(caster, combat, p, 'absorb_elements') if phase == 'defense' else
        save_choice(caster, combat, p, 'bardic_reaction_save' if phase == 'bardic' else 'indomitable'))
    return case


@pytest.mark.parametrize('kind,phase', [(kind, phase) for kind in ['character', 'ready_character']
    for phase in ['bardic', 'indomitable', 'defense', 'concentration']
    if not (kind == 'ready_character' and phase == 'defense')])
@pytest.mark.parametrize('who', ['source', 'ward'])
@pytest.mark.parametrize('decline', [False, True])
async def test_paid_rebuke_child_finishes_its_ray_without_refund_or_repeat(client, db_session, shield_battle,
        combat_server_dice, combat_turn_intent, monkeypatch, kind, phase, who, decline):
    session, caster, combat, headers, _, ward = shield_battle
    case = await paid_rebuke_stage(client, db_session, shield_battle, combat_server_dice, combat_turn_intent,
        monkeypatch, kind, phase)
    participant = caster if who == 'source' else ward
    await mark_absent(db_session, session, combat, participant)
    if phase == 'concentration' and who == 'source':
        caster.concentration = 'Web'
        await db_session.commit()
    await remove_position(db_session, combat, participant.id)
    valid_save = phase == 'concentration' and who == 'ward'
    if valid_save and not decline:
        combat_server_dice(d20=[20])
    else:
        monkeypatch.setattr('services.dnd_dice.random.randint', forbid_roll)
    answer = {**case['answer'], **({'reaction_type': 'decline'} if decline else {})}
    done = await client.post(case['url']+'/reaction', headers=headers, json=answer)
    assert done.status_code == 200, done.text
    await verify_paid_ray(client, db_session, shield_battle, case, kind, done.json())
    assert caster.hp_current == case['caster_hp'] and caster.spell_slots['1st'] == 2
    assert ward.spell_slots['1st'] == 2 and combat.turn_states[ward.id]['reaction_used']
    assert caster.class_resources['indomitable_remaining'] == (2 if valid_save and not decline else 3)
    if phase == 'bardic':
        assert caster.class_resources['bardic_inspiration']['uses_remaining'] == 1
    old = await client.post(case['url']+'/reaction', headers=headers, json=case['rebuke'])
    assert old.status_code == 200 and not old.json().get('pending_after_damage') and not old.json().get('pending_save'), old.text
    effect = old.json()['reaction_effect']
    assert not effect['awaiting_save'] and not effect['awaiting_damage']
    if phase == 'concentration':
        assert bool(effect['concentration_check'].get('cancelled')) == (who == 'source')
        assert caster.concentration == ('Web' if who == 'source' else None if decline else 'Bless')
    else:
        assert effect['cancelled']
    assert (await client.post(case['url']+'/reaction', headers=headers, json=answer)).json() == done.json()


@pytest.mark.parametrize('kind', ['character', 'ready_character'])
@pytest.mark.parametrize('outcome', ['obsolete', 'replacement', 'valid_success', 'valid_decline'])
async def test_ray_bardic_indomitable_and_defense_receipts_follow_final_concentration(client, db_session,
        shield_battle, combat_server_dice, combat_turn_intent, monkeypatch, kind, outcome):
    session, caster, combat, headers, _, ward = shield_battle
    case = await paid_rebuke_stage(client, db_session, shield_battle, combat_server_dice, combat_turn_intent,
        monkeypatch, kind, 'bardic')
    caster.concentration = 'Bless'
    # Ready already spent its reaction releasing the ray. It can still take
    # save choices, but cannot stage a new Absorb Elements defense.
    caster.known_spells = ['Absorb Elements'] if kind == 'character' else []
    await db_session.commit()
    old_requests = [case['rebuke'], case['answer']]
    combat_server_dice(damage=[1])
    bardic = await client.post(case['url']+'/reaction', headers=headers, json=case['answer'])
    assert bardic.status_code == 200, bardic.text
    snapshot = (await client.get(case['url'], headers=headers)).json()
    dex = save_choice(caster, combat, snapshot['turn_states'][caster.id]['pending_indomitable'])
    old_requests.append(dex)
    combat_server_dice(d20=[20, 1], damage=[5])
    saved = await client.post(case['url']+'/reaction', headers=headers, json=dex)
    assert saved.status_code == 200, saved.text
    if kind == 'character':
        snapshot = (await client.get(case['url'], headers=headers)).json()
        defense = choice(caster, combat, snapshot['turn_states'][caster.id]['pending_attack_reaction'], 'absorb_elements')
        old_requests.append(defense)
        combat_server_dice(d20=[1])
        paid = await client.post(case['url']+'/reaction', headers=headers, json=defense)
        assert paid.status_code == 200, paid.text
    await db_session.refresh(caster)
    await db_session.refresh(combat)
    hp = caster.hp_current
    assert hp == case['caster_hp'] - (2 if kind == 'character' else 5)
    prompt = combat.turn_states[caster.id]['pending_indomitable']
    answer = save_choice(caster, combat, prompt, 'decline' if outcome == 'valid_decline' else 'indomitable')
    await mark_absent(db_session, session, combat, caster if outcome in {'obsolete', 'replacement'} else ward)
    if outcome in {'obsolete', 'replacement'}:
        caster.concentration = 'Web' if outcome == 'replacement' else None
        await db_session.commit()
    if outcome == 'valid_success':
        combat_server_dice(d20=[20])
    else:
        monkeypatch.setattr('services.dnd_dice.random.randint', forbid_roll)
    done = await client.post(case['url']+'/reaction', headers=headers, json=answer)
    assert done.status_code == 200, done.text
    await verify_paid_ray(client, db_session, shield_battle, case, kind, done.json())
    replacement = 'Web' if outcome == 'replacement' else 'Bless' if outcome == 'valid_success' else None
    assert caster.hp_current == hp and caster.concentration == replacement
    assert caster.spell_slots['1st'] == (1 if kind == 'character' else 2)
    assert ward.spell_slots['1st'] == 2
    assert caster.class_resources['bardic_inspiration']['uses_remaining'] == 0
    assert caster.class_resources['indomitable_remaining'] == (1 if outcome == 'valid_success' else 2)
    for old_request in old_requests:
        old = await client.post(case['url']+'/reaction', headers=headers, json=old_request)
        assert old.status_code == 200 and not old.json().get('pending_save') and not old.json().get('pending_after_damage'), old.text
        assert rays_from_result(kind, old.json()) == rays_from_result(kind, done.json())
        effect = old.json()['reaction_effect']
        if old_request['reaction_type'] == 'absorb_elements':
            effect = effect['incoming_attack']
        else:
            assert not effect['awaiting_save'] and not effect['awaiting_damage'], (old_request['reaction_type'], effect)
        assert bool(effect['concentration_check'].get('cancelled')) == (outcome in {'obsolete', 'replacement'})
        assert old.json()['target_state']['concentration'] == replacement


RECOVERY_CASES = [('concentration', kind) for kind in KINDS] + [('rebuke', kind) for kind in ['character', 'ready_character']]


async def recovery_case(client, db, battle, dice, intent, monkeypatch, kind, phase):
    if phase == 'concentration':
        case = await concentration_stage(client, db, battle, dice, intent, monkeypatch, kind)
        actor = battle[-1]
    else:
        case = await paid_rebuke_stage(client, db, battle, dice, intent, monkeypatch, kind, 'bardic')
        actor = battle[1]
    await mark_absent(db, battle[0], battle[2], actor)
    if phase == 'concentration':
        actor.concentration = 'Web'
        await db.commit()
    await remove_position(db, battle[2], actor.id)
    return case, actor


@pytest.mark.parametrize('phase,kind', RECOVERY_CASES)
@pytest.mark.parametrize('after_commit', [False, True])
async def test_post_hp_recovery_commit_fault_does_not_repeat_either_spell(client, db_session, shield_battle,
        combat_server_dice, combat_turn_intent, monkeypatch, phase, kind, after_commit):
    from services import state_revision_service as revisions
    from services import combat_ai_spell_save_decision_service as ai_choices
    from services import combat_ray_aftermath_service as aftermath
    session, _, combat, headers, _, _ = shield_battle
    case, actor = await recovery_case(client, db_session, shield_battle, combat_server_dice, combat_turn_intent,
        monkeypatch, kind, phase)
    monkeypatch.setattr('services.dnd_dice.random.randint', forbid_roll)
    commit = revisions.commit_revisioned
    async def fail(db, session, **kwargs):
        if db.sync_session.info.get(revisions.COMBAT_BATCH_KEY):
            return await commit(db, session, **kwargs)
        if after_commit:
            await commit(db, session, **kwargs)
        raise RuntimeError('paid ray commit failed')
    for module in (revisions, ai_choices, aftermath):
        monkeypatch.setattr(module, 'commit_revisioned', fail)
    with pytest.raises(RuntimeError, match='paid ray commit failed'):
        await client.post(case['url']+'/reaction', headers=headers, json=case['answer'])
    for module in (revisions, ai_choices, aftermath):
        monkeypatch.setattr(module, 'commit_revisioned', commit)
    await db_session.refresh(combat)
    key = 'pending_indomitable' if phase == 'concentration' else 'pending_reaction_save'
    assert bool(combat.turn_states[actor.id].get(key)) == (not after_commit)
    done = await client.post(case['url']+'/reaction', headers=headers, json=case['answer'])
    assert done.status_code == 200, done.text
    await verify_paid_ray(client, db_session, shield_battle, case, kind, done.json())
    assert (await client.post(case['url']+'/reaction', headers=headers, json=case['answer'])).json() == done.json()


@pytest.mark.parametrize('kind', KINDS)
@pytest.mark.parametrize('field', ['target_id', 'combat_id', 'pending_reaction_id', 'pending_spell_id', 'ray_index', 'applied_target'])
async def test_ray_concentration_rejects_changed_request_or_checkpoint_before_any_reroll(client, db_session,
        shield_battle, combat_server_dice, combat_turn_intent, monkeypatch, kind, field):
    from sqlalchemy.orm.attributes import flag_modified
    session, _, combat, headers, _, ward = shield_battle
    case = await concentration_stage(client, db_session, shield_battle, combat_server_dice, combat_turn_intent, monkeypatch, kind)
    await mark_absent(db_session, session, combat, ward)
    await db_session.refresh(combat)
    before = deepcopy(combat.turn_states)
    wrong = deepcopy(case['answer'])
    if field in {'ray_index', 'applied_target'}:
        states = deepcopy(before)
        pending = saved_ray(states, case['source'], kind)
        if field == 'ray_index':
            pending['ray_sequence']['index'] += 1
        else:
            pending['ray_damage']['application']['target_state']['target_id'] = str(uuid4())
        combat.turn_states = states
        flag_modified(combat, 'turn_states')
        await db_session.commit()
    else:
        wrong[field] = str(uuid4())
    monkeypatch.setattr('services.dnd_dice.random.randint', forbid_roll)
    rejected = await client.post(case['url']+'/reaction', headers=headers, json=wrong)
    assert rejected.status_code == 409, rejected.text
    await db_session.refresh(ward)
    assert ward.hp_current == 90 and ward.concentration == 'Bless' and ward.class_resources['indomitable_remaining'] == 3
    combat.turn_states = before
    flag_modified(combat, 'turn_states')
    await db_session.commit()
    done = await client.post(case['url']+'/reaction', headers=headers, json={**case['answer'], 'reaction_type': 'decline'})
    assert done.status_code == 200, done.text
    await verify_paid_ray(client, db_session, shield_battle, case, kind, done.json())


@pytest.mark.parametrize('phase,kind', RECOVERY_CASES)
async def test_post_hp_choices_follow_controller_and_keep_continuations_private(client, db_session, shield_battle,
        combat_server_dice, combat_turn_intent, monkeypatch, sample_user, phase, kind):
    from datetime import datetime
    from unittest.mock import AsyncMock
    from api.auth import create_token
    from api.combat._shared import _broadcast_combat
    from models import User, SessionMember
    from schemas.ws_events import CombatUpdate
    from services.character_control_service import set_character_control
    from services.ws_manager import ws_manager
    session, caster, combat, host, _, ward = shield_battle
    case, actor = await recovery_case(client, db_session, shield_battle, combat_server_dice, combat_turn_intent,
        monkeypatch, kind, phase)
    for obj in (session, combat, caster, ward):
        await db_session.refresh(obj)
    guest = User(id=str(uuid4()), username='paid-ray-guest', password_hash='not-a-login')
    db_session.add(guest)
    await db_session.flush()
    session.is_multiplayer, session.host_user_id = True, sample_user.id
    actor.is_player, actor.user_id = True, guest.id
    set_character_control(session, actor, user_id=guest.id)
    other = caster if actor.id == ward.id else ward
    db_session.add_all([SessionMember(session_id=session.id, user_id=sample_user.id, character_id=other.id,
        role='host', last_seen_at=datetime.utcnow()), SessionMember(session_id=session.id, user_id=guest.id,
        character_id=actor.id, role='player', last_seen_at=datetime.utcnow())])
    await db_session.commit()
    guest_headers = {'Authorization': f'Bearer {create_token(guest.id, guest.username)}'}
    sent = AsyncMock()
    monkeypatch.setattr(ws_manager, 'send_to_user', sent)
    monkeypatch.setattr(ws_manager, 'online_users', AsyncMock(return_value=[sample_user.id, guest.id]))
    key = 'pending_indomitable' if phase == 'concentration' else 'pending_reaction_save'
    host_state = (await client.get(case['url'], headers=host)).json()
    guest_state = (await client.get(case['url'], headers=guest_headers)).json()
    assert key not in str(host_state)
    assert guest_state['turn_states'][actor.id][key]['cancellation_reason'] == 'participant_absent'
    await _broadcast_combat(session, combat, CombatUpdate(action='reaction'), db=db_session)
    assert sent.await_count == 2
    for call in sent.await_args_list:
        event = str(call.args[2])
        for private in ('ray_damage', 'ray_sequence', 'ray_after_origin', 'reaction_spell_origin', 'continuation'):
            assert private not in event
        assert (key in event) == (call.args[1] == guest.id)
    monkeypatch.setattr('services.dnd_dice.random.randint', forbid_roll)
    assert (await client.post(case['url']+'/reaction', headers=host, json=case['answer'])).status_code == 403
    done = await client.post(case['url']+'/reaction', headers=guest_headers, json=case['answer'])
    assert done.status_code == 200, done.text
    await db_session.refresh(session)
    set_character_control(session, actor, user_id=sample_user.id)
    await db_session.commit()
    assert (await client.post(case['url']+'/reaction', headers=guest_headers, json=case['answer'])).status_code == 403
    old = await client.post(case['url']+'/reaction', headers=host, json=case['answer'])
    assert old.status_code == 200 and not old.json().get('pending_save'), old.text
    await verify_paid_ray(client, db_session, shield_battle, case, kind, old.json())


@pytest.mark.parametrize('kind', KINDS)
@pytest.mark.parametrize('phase', ['concentration', 'rebuke'])
async def test_second_paid_ray_keeps_first_ray_and_previous_receipt(client, db_session, shield_battle,
        combat_server_dice, combat_turn_intent, monkeypatch, kind, phase):
    session, _, combat, headers, _, ward = shield_battle
    if phase == 'concentration':
        await configure_ward(db_session, ward)
        combat_server_dice(d20=[15, 20, 15, 1], damage=[5])
    else:
        combat_server_dice(d20=[15], damage=[5])
    url, root, source, _, _ = await start(client, db_session, shield_battle, combat_turn_intent,
        monkeypatch, kind=kind, mode='concentration' if phase == 'concentration' else 'after_damage')
    previous = None
    if phase == 'rebuke':
        p = (await client.get(url, headers=headers)).json()['turn_states'][ward.id]['pending_attack_reaction']
        previous = choice(ward, combat, p, 'decline')
        result = await client.post(url+'/reaction', headers=headers, json=previous)
        assert result.status_code == 200, result.text
    await db_session.refresh(combat)
    ray = deepcopy(saved_ray(combat.turn_states, source, kind))
    assert ray['ray_sequence']['index'] == 1
    key = 'pending_indomitable' if phase == 'concentration' else 'pending_attack_reaction'
    p = combat.turn_states[ward.id][key]
    answer = save_choice(ward, combat, p) if phase == 'concentration' else choice(ward, combat, p, 'hellish_rebuke')
    await mark_absent(db_session, session, combat, ward)
    if phase == 'concentration':
        ward.concentration = 'Web'
        await db_session.commit()
    await remove_position(db_session, combat, ward.id)
    monkeypatch.setattr('services.dnd_dice.random.randint', forbid_roll)
    done = await client.post(url+'/reaction', headers=headers, json=answer)
    assert done.status_code == 200 and not done.json().get('pending_save') and not done.json().get('pending_movement'), done.text
    rays = rays_from_result(kind, done.json())
    expected_first = deepcopy(ray['ray_sequence']['results'][0])
    # The private checkpoint may keep cast identity; public results must not.
    expected_first['target_state'].get('class_resources', {}).pop('_concentration_instance', None)
    assert rays[0] == expected_first
    assert '_concentration_instance' not in str(rays)
    assert rays[1]['attack_roll'] == ray['attack_roll'] and rays[1]['damage'] == 10
    assert sum(r['damage'] for r in rays) == 20
    if previous:
        old = await client.post(url+'/reaction', headers=headers, json=previous)
        assert old.status_code == 200 and rays_from_result(kind, old.json()) == rays
    await db_session.refresh(ward)
    assert ward.hp_current == 80 and ward.spell_slots['1st'] == 3


@pytest.mark.parametrize('ready', [False, True])
async def test_obsolete_paid_ray_concentration_can_continue_with_a_new_target(client, db_session, shield_battle,
        combat_server_dice, combat_turn_intent, monkeypatch, ready):
    from tests.integration.test_ready_scorching_ray import prepare
    from tests.integration.test_ray_target_choice import choice as next_choice, prompt as target_prompt
    from tests.ready_trigger_helpers import post_with_ready_release
    session, caster, combat, headers, body, ward = shield_battle
    await configure_ward(db_session, ward)
    caster.known_spells, caster.spell_slots = ['Scorching Ray'], {'2nd': 2}
    ward.known_spells = []
    await db_session.commit()
    combat_server_dice(d20=[15, 1], damage=[5])
    url = f'/game/combat/{session.id}'
    if ready:
        _, root, _ = await prepare(client, db_session, shield_battle, combat_turn_intent, kind='character', ray_targeting='sequential')
        waiting = await post_with_ready_release(client, url, '/move', headers=headers, json=root)
    else:
        body.update(spell_name='灼热射线', spell_level=2, target_ids=[ward.id], ray_targeting='sequential')
        rolled = await client.post(url+'/spell-roll', headers=headers, json=body)
        waiting = await client.post(url+'/spell-confirm', headers=headers, json={'pending_spell_id': rolled.json()['pending_spell_id']})
    assert waiting.status_code == 200, waiting.text
    p = (await client.get(url, headers=headers)).json()['turn_states'][ward.id]['pending_indomitable']
    answer = save_choice(ward, combat, p)
    await mark_absent(db_session, session, combat, ward)
    ward.concentration = 'Web'
    await db_session.commit()
    await remove_position(db_session, combat, ward.id)
    with monkeypatch.context() as patch:
        patch.setattr('services.dnd_dice.random.randint', forbid_roll)
        closed = await client.post(url+'/reaction', headers=headers, json=answer)
    assert closed.status_code == 200, closed.text
    p = await target_prompt(client, url, headers, caster)
    assert p['ray_results'][0]['damage'] == 10
    assert ward.id not in {o['target_id'] for o in p['options']}
    combat_server_dice(d20=[15], damage=[5])
    following = await client.post(url+'/reaction', headers=headers, json=next_choice(caster, combat, p, 'ray_target', 'target'))
    assert following.status_code == 200, following.text
    p = await target_prompt(client, url, headers, caster)
    done = await client.post(url+'/reaction', headers=headers, json=next_choice(caster, combat, p, 'decline'))
    assert done.status_code == 200 and not done.json().get('pending_save') and not done.json().get('pending_movement'), done.text
    rays = rays_from_result('ready_character' if ready else 'character', done.json())
    assert [r['damage'] for r in rays] == [10, 10]
    await db_session.refresh(ward)
    assert ward.hp_current == 90 and ward.concentration == 'Web' and ward.class_resources['indomitable_remaining'] == 3


@pytest.mark.parametrize('who', ['source', 'ward'])
async def test_return_rebuke_keeps_two_cast_identities_in_the_same_ray(client, db_session, shield_battle,
        combat_server_dice, combat_turn_intent, monkeypatch, who):
    session, caster, combat, headers, _, ward = shield_battle
    case = await aftermath_stage(client, db_session, shield_battle, combat_server_dice, combat_turn_intent, monkeypatch, 'character')
    await db_session.refresh(caster)
    caster.known_spells = ['Scorching Ray', 'Hellish Rebuke']
    caster.spell_slots = {**caster.spell_slots, '1st': 1}
    caster_hp = caster.hp_current
    await configure_ward(db_session, ward)
    ward.concentration = None
    await db_session.commit()
    combat_server_dice(d20=[20], damage=[6, 4])
    first = await client.post(case['url']+'/reaction', headers=headers, json=case['answer'])
    assert first.status_code == 200, first.text
    p = (await client.get(case['url'], headers=headers)).json()['turn_states'][caster.id]['pending_attack_reaction']
    counter = choice(caster, combat, p, 'hellish_rebuke')
    combat_server_dice(d20=[1], damage=[3, 4])
    second = await client.post(case['url']+'/reaction', headers=headers, json=counter)
    assert second.status_code == 200, second.text
    p = (await client.get(case['url'], headers=headers)).json()['turn_states'][ward.id]['pending_indomitable']
    answer = save_choice(ward, combat, p)
    await mark_absent(db_session, session, combat, caster if who == 'source' else ward)
    monkeypatch.setattr('services.dnd_dice.random.randint', forbid_roll)
    done = await client.post(case['url']+'/reaction', headers=headers, json=answer)
    assert done.status_code == 200, done.text
    await verify_paid_ray(client, db_session, shield_battle, case, 'character', done.json())
    assert caster.hp_current == caster_hp - 5 and caster.spell_slots['1st'] == 0 and ward.spell_slots['1st'] == 2
    assert ward.class_resources['indomitable_remaining'] == 3
    effects = [(await client.post(case['url']+'/reaction', headers=headers, json=req)).json()['reaction_effect']
        for req in (case['answer'], counter, answer)]
    assert effects[0]['damage_dealt'] == 5 and not effects[0].get('cancelled')
    assert effects[0]['damage_roll']['total'] == 10
    assert all(effect['cancelled'] and effect['damage_dealt'] == 0 and effect['damage_roll']['total'] == 7 for effect in effects[1:])
