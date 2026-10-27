"""Paid ray defenses close on absence without losing prior rays or rolling new ones."""
import asyncio
from copy import deepcopy
from uuid import uuid4

import pytest

from tests.integration.test_authoritative_combat_spells import spell_battle  # noqa: F401
from tests.integration.test_spell_hit_shield import shield_battle, choice  # noqa: F401
from tests.integration.test_ray_damage_reactions import start, KINDS
from tests.integration.test_ray_concentration import rays_from_result
from tests.integration.test_banishment_defense_recovery import mark_absent
from tests.integration.test_banishment_hit_protection_recovery import remove_position, forbid_roll

pytestmark = pytest.mark.integration


def saved_ray(states, source, kind):
    state = states[source]
    if kind == 'character':
        return state['pending_spell']
    if kind == 'ai':
        return state['ai_spell_continuation']['hit_resolution']
    context = state['pending_ready_spell_hit']['context']
    return context.get('pending') or context


@pytest.mark.parametrize('kind', KINDS)
@pytest.mark.parametrize('who', ['caster', 'target'])
@pytest.mark.parametrize('phase', ['shield', 'damage'])
@pytest.mark.parametrize('decline', [False, True])
async def test_absent_ray_defense_preserves_paid_cast(client, db_session, shield_battle,
        combat_server_dice, combat_turn_intent, monkeypatch, kind, who, phase, decline):
    session, caster, combat, headers, _, ward = shield_battle
    combat_server_dice(d20=[15], damage=[5])
    url, root_request, source, waiting, decision = await start(client, db_session, shield_battle,
        combat_turn_intent, monkeypatch, kind=kind, mode='shield_then_absorb' if phase == 'shield' else 'absorb_elements')
    snapshot = (await client.get(url, headers=headers)).json()
    prompt = snapshot['turn_states'][ward.id]['pending_attack_reaction']
    answer = choice(ward, combat, prompt, 'decline' if decline else 'shield' if phase == 'shield' else 'absorb_elements')
    await db_session.refresh(combat)
    original_states = deepcopy(combat.turn_states)
    participant = ward if who == 'target' else caster if source == caster.id else 'enemy'
    await mark_absent(db_session, session, combat, participant)
    await remove_position(db_session, combat, ward.id if who == 'target' else source)
    monkeypatch.setattr('services.dnd_dice.random.randint', forbid_roll)
    snapshot = (await client.get(url, headers=headers)).json()
    projected = snapshot['turn_states'][ward.id]['pending_attack_reaction']
    assert projected['options'] == [] and projected['can_react']
    assert projected['cancelled_action'] == 'ray_spell'
    one, two = await asyncio.gather(*(client.post(url+'/reaction', headers=headers, json=answer) for _ in range(2)))
    assert one.status_code == two.status_code == 200, (one.text, two.text)
    assert one.json() == two.json()
    done = one.json()
    assert not done.get('pending_defense') and not done.get('pending_movement')
    assert done['reaction_effect']['cancelled']
    rays = rays_from_result(kind, done)
    assert rays[0]['attack_roll'] == saved_ray(original_states, source, kind)['attack_roll']
    assert all(ray['damage'] == 0 for ray in rays)
    assert rays[0]['dice_detail']['cancelled']
    if phase == 'damage':
        assert rays[0]['dice_detail']['total'] == 10
    for obj in (ward, caster, combat, session):
        await db_session.refresh(obj)
    assert ward.hp_current == 100 and ward.spell_slots['1st'] == 3
    assert combat.turn_states[ward.id].get('reaction_used') == original_states[ward.id].get('reaction_used')
    paid = caster.spell_slots if source == caster.id else session.game_state['enemies'][0]['spell_slots']
    assert paid['2nd'] == 1
    assert not combat.turn_states[source].get('pending_spell')
    assert not combat.turn_states[source].get('ai_spell_continuation')
    assert not combat.turn_states[source].get('pending_ready_spell_hit')
    if who == 'target':
        assert ward.id not in combat.entity_positions
    if decision:
        assert decision.call_count == 1
    root_route = '/move' if kind.startswith('ready_') else '/ai-turn' if kind == 'ai' else '/spell-confirm'
    old = await client.post(url+root_route, headers=headers, json=root_request)
    if kind == 'ai':
        # AI turns are token-guarded, not replay endpoints. The saved child
        # returns the completed result, and a stale parent must not run again.
        assert old.status_code == 409 and combat.current_turn_index != 0, old.text
        return
    assert old.status_code == 200, old.text
    assert not old.json().get('pending_defense') and not old.json().get('pending_movement')


async def setup_choice(client, db, battle, dice, intent, monkeypatch, kind, mode='absorb_elements'):
    _, _, combat, headers, _, ward = battle
    dice(d20=[15], damage=[5])
    url, root, source, waiting, model = await start(client, db, battle, intent, monkeypatch, kind=kind, mode=mode)
    snapshot = (await client.get(url, headers=headers)).json()
    p = snapshot['turn_states'][ward.id]['pending_attack_reaction']
    return url, root, source, choice(ward, combat, p, 'shield' if mode == 'shield_then_absorb' else mode), model


@pytest.mark.parametrize('kind', KINDS)
@pytest.mark.parametrize('who', ['caster', 'target'])
@pytest.mark.parametrize('status', ['active', 'return_pending', 'departed'])
async def test_second_ray_cancellation_retains_first_paid_damage_and_old_choice(client, db_session,
        shield_battle, combat_server_dice, combat_turn_intent, monkeypatch, kind, who, status):
    session, caster, combat, headers, _, ward = shield_battle
    url, _, source, answer, _ = await setup_choice(client, db_session, shield_battle,
        combat_server_dice, combat_turn_intent, monkeypatch, kind)
    first_answer = {**answer, 'reaction_type': 'decline'}
    first = await client.post(url+'/reaction', headers=headers, json=first_answer)
    assert first.status_code == 200, first.text
    await db_session.refresh(combat)
    saved = deepcopy(saved_ray(combat.turn_states, source, kind))
    assert saved['ray_sequence']['index'] == 1
    prompt = (await client.get(url, headers=headers)).json()['turn_states'][ward.id]['pending_attack_reaction']
    answer = choice(ward, combat, prompt, 'absorb_elements')
    participant = ward if who == 'target' else caster if source == caster.id else 'enemy'
    await mark_absent(db_session, session, combat, participant, status)
    monkeypatch.setattr('services.dnd_dice.random.randint', forbid_roll)
    result = await client.post(url+'/reaction', headers=headers, json=answer)
    assert result.status_code == 200, result.text
    rays = rays_from_result(kind, result.json())
    assert rays[0] == saved['ray_sequence']['results'][0]
    assert rays[1]['attack_roll'] == saved['attack_roll']
    assert rays[1]['dice_detail']['total'] == saved['ray_damage']['dice_detail']['total']
    assert sum(ray['damage'] for ray in rays) == 10
    assert all(ray['dice_detail']['cancelled'] for ray in rays[1:])
    old = await client.post(url+'/reaction', headers=headers, json=first_answer)
    assert old.status_code == 200 and not old.json().get('pending_defense'), old.text
    assert rays_from_result(kind, old.json()) == rays
    await db_session.refresh(ward)
    assert ward.hp_current == 90 and ward.spell_slots['1st'] == 3


@pytest.mark.parametrize('kind', KINDS)
@pytest.mark.parametrize('mode', ['uncanny_dodge', 'cutting_words_damage'])
async def test_cancelled_defense_preserves_nonspell_resources(client, db_session, shield_battle,
        combat_server_dice, combat_turn_intent, monkeypatch, kind, mode):
    session, _, combat, headers, _, ward = shield_battle
    url, _, _, answer, _ = await setup_choice(client, db_session, shield_battle,
        combat_server_dice, combat_turn_intent, monkeypatch, kind, mode)
    await mark_absent(db_session, session, combat, ward)
    before = deepcopy(ward.class_resources)
    monkeypatch.setattr('services.dnd_dice.random.randint', forbid_roll)
    result = await client.post(url+'/reaction', headers=headers, json=answer)
    assert result.status_code == 200 and result.json()['reaction_effect']['cancelled'], result.text
    await db_session.refresh(ward)
    assert ward.hp_current == 100 and ward.class_resources == before


@pytest.mark.parametrize('kind', KINDS)
@pytest.mark.parametrize('after_commit', [False, True])
async def test_cancelled_ray_commit_failure_retries_original_paid_cast(client, db_session, shield_battle,
        combat_server_dice, combat_turn_intent, monkeypatch, kind, after_commit):
    from services import state_revision_service as revisions
    from services import combat_ai_spell_save_decision_service as ai_choices
    session, _, combat, headers, _, ward = shield_battle
    url, _, _, answer, _ = await setup_choice(client, db_session, shield_battle,
        combat_server_dice, combat_turn_intent, monkeypatch, kind)
    await mark_absent(db_session, session, combat, ward)
    monkeypatch.setattr('services.dnd_dice.random.randint', forbid_roll)
    commit = revisions.commit_revisioned
    async def fail(db, session, **kwargs):
        if after_commit:
            await commit(db, session, **kwargs)
        raise RuntimeError('ray absence commit failed')
    monkeypatch.setattr(revisions, 'commit_revisioned', fail)
    monkeypatch.setattr(ai_choices, 'commit_revisioned', fail)
    with pytest.raises(RuntimeError, match='ray absence commit failed'):
        await client.post(url+'/reaction', headers=headers, json=answer)
    monkeypatch.setattr(revisions, 'commit_revisioned', commit)
    monkeypatch.setattr(ai_choices, 'commit_revisioned', commit)
    done = await client.post(url+'/reaction', headers=headers, json=answer)
    assert done.status_code == 200 and not done.json().get('pending_defense'), done.text
    replay = await client.post(url+'/reaction', headers=headers, json=answer)
    assert replay.json() == done.json()
    await db_session.refresh(ward)
    assert ward.hp_current == 100 and ward.spell_slots['1st'] == 3


@pytest.mark.parametrize('kind', KINDS)
@pytest.mark.parametrize('field', ['target_id', 'combat_id', 'pending_reaction_id', 'pending_spell_id', 'reaction_type'])
async def test_absent_ray_rejects_changed_identity_or_damage_stage(client, db_session, shield_battle,
        combat_server_dice, combat_turn_intent, monkeypatch, kind, field):
    session, _, combat, headers, _, ward = shield_battle
    url, _, _, answer, _ = await setup_choice(client, db_session, shield_battle,
        combat_server_dice, combat_turn_intent, monkeypatch, kind)
    await mark_absent(db_session, session, combat, ward)
    monkeypatch.setattr('services.dnd_dice.random.randint', forbid_roll)
    wrong = {**answer, field: 'shield' if field == 'reaction_type' else str(uuid4())}
    rejected = await client.post(url+'/reaction', headers=headers, json=wrong)
    assert rejected.status_code == 409, rejected.text
    done = await client.post(url+'/reaction', headers=headers, json=answer)
    assert done.status_code == 200 and done.json()['reaction_effect']['cancelled'], done.text


@pytest.mark.parametrize('kind', KINDS)
async def test_absent_ray_uses_current_controller_and_private_ws_projection(client, db_session, shield_battle,
        combat_server_dice, combat_turn_intent, monkeypatch, sample_user, kind):
    from datetime import datetime
    from unittest.mock import AsyncMock
    from api.auth import create_token
    from api.combat._shared import _broadcast_combat
    from models import User, SessionMember
    from schemas.ws_events import CombatUpdate
    from services.character_control_service import set_character_control
    from services.ws_manager import ws_manager
    session, caster, combat, host, _, ward = shield_battle
    url, _, _, answer, _ = await setup_choice(client, db_session, shield_battle,
        combat_server_dice, combat_turn_intent, monkeypatch, kind)
    for obj in (session, caster, combat, ward):
        await db_session.refresh(obj)
    guest = User(id=str(uuid4()), username='ray-absence-guest', password_hash='not-a-login')
    db_session.add(guest)
    await db_session.flush()
    session.is_multiplayer, session.host_user_id = True, sample_user.id
    ward.is_player, ward.user_id = True, guest.id
    set_character_control(session, ward, user_id=guest.id)
    db_session.add_all([SessionMember(session_id=session.id, user_id=sample_user.id, character_id=caster.id,
        role='host', last_seen_at=datetime.utcnow()), SessionMember(session_id=session.id, user_id=guest.id,
        character_id=ward.id, role='player', last_seen_at=datetime.utcnow())])
    await db_session.commit()
    await mark_absent(db_session, session, combat, ward)
    guest_headers = {'Authorization': f'Bearer {create_token(guest.id, guest.username)}'}
    sent = AsyncMock()
    monkeypatch.setattr(ws_manager, 'send_to_user', sent)
    monkeypatch.setattr(ws_manager, 'online_users', AsyncMock(return_value=[sample_user.id, guest.id]))
    await _broadcast_combat(session, combat, CombatUpdate(action='reaction'), db=db_session)
    host_state = (await client.get(url, headers=host)).json()
    guest_state = (await client.get(url, headers=guest_headers)).json()
    assert 'pending_attack_reaction' not in str(host_state)
    assert guest_state['turn_states'][ward.id]['pending_attack_reaction']['cancelled_action'] == 'ray_spell'
    for call in sent.await_args_list:
        event = str(call.args[2])
        for private in ('ray_damage', 'ray_sequence', 'hit_resolution', 'ray_cast_state'):
            assert private not in event
        if call.args[1] == sample_user.id:
            assert 'pending_attack_reaction' not in event
        else:
            assert 'ray_spell' in event
    assert sent.await_count == 2
    assert (await client.post(url+'/reaction', headers=host, json=answer)).status_code == 403
    monkeypatch.setattr('services.dnd_dice.random.randint', forbid_roll)
    done = await client.post(url+'/reaction', headers=guest_headers, json=answer)
    assert done.status_code == 200 and done.json()['reaction_effect']['cancelled'], done.text
    await db_session.refresh(session)
    set_character_control(session, ward, user_id=sample_user.id)
    await db_session.commit()
    assert (await client.post(url+'/reaction', headers=guest_headers, json=answer)).status_code == 403
    replay = await client.post(url+'/reaction', headers=host, json=answer)
    assert replay.status_code == 200 and replay.json()['reaction_effect']['cancelled'], replay.text


@pytest.mark.parametrize('ready', [False, True])
async def test_absent_target_can_be_replaced_for_remaining_sequential_rays(client, db_session, shield_battle,
        combat_server_dice, combat_turn_intent, monkeypatch, ready):
    from tests.integration.test_ready_scorching_ray import prepare
    from tests.integration.test_ray_target_choice import choice as next_choice, prompt as target_prompt
    from tests.ready_trigger_helpers import post_with_ready_release
    session, caster, combat, headers, body, ward = shield_battle
    caster.known_spells, caster.spell_slots = ['Scorching Ray'], {'2nd': 2}
    ward.known_spells = ['Absorb Elements']
    await db_session.commit()
    combat_server_dice(d20=[15], damage=[5])
    url = f'/game/combat/{session.id}'
    if ready:
        _, root, _ = await prepare(client, db_session, shield_battle, combat_turn_intent,
            kind='character', ray_targeting='sequential')
        waiting = await post_with_ready_release(client, url, '/move', headers=headers, json=root)
    else:
        body.update(spell_name='灼热射线', spell_level=2, target_ids=[ward.id], ray_targeting='sequential')
        rolled = await client.post(url+'/spell-roll', headers=headers, json=body)
        root = {'pending_spell_id': rolled.json()['pending_spell_id']}
        waiting = await client.post(url+'/spell-confirm', headers=headers, json=root)
    assert waiting.status_code == 200, waiting.text
    snapshot = (await client.get(url, headers=headers)).json()
    answer = choice(ward, combat, snapshot['turn_states'][ward.id]['pending_attack_reaction'], 'absorb_elements')
    await mark_absent(db_session, session, combat, ward)
    await remove_position(db_session, combat, ward.id)
    with monkeypatch.context() as patch:
        patch.setattr('services.dnd_dice.random.randint', forbid_roll)
        cancelled = await client.post(url+'/reaction', headers=headers, json=answer)
    assert cancelled.status_code == 200, cancelled.text
    p = await target_prompt(client, url, headers, caster)
    assert p['ray_progress']['current'] == 2
    assert p['ray_results'][0]['dice_detail']['cancelled']
    assert ward.id not in {o['target_id'] for o in p['options']}
    combat_server_dice(d20=[15], damage=[5])
    moved = await client.post(url+'/reaction', headers=headers, json=next_choice(caster, combat, p, 'ray_target', 'target'))
    assert moved.status_code == 200, moved.text
    p = await target_prompt(client, url, headers, caster)
    done = await client.post(url+'/reaction', headers=headers, json=next_choice(caster, combat, p, 'decline'))
    assert done.status_code == 200 and not done.json().get('pending_movement'), done.text
    rays = rays_from_result('ready_character' if ready else 'character', done.json())
    assert [r['damage'] for r in rays] == [0, 10]
    old = await client.post(url+'/reaction', headers=headers, json=answer)
    assert old.status_code == 200 and not old.json().get('pending_save'), old.text
    assert rays_from_result('ready_character' if ready else 'character', old.json()) == rays
    for obj in (caster, ward, combat):
        await db_session.refresh(obj)
    assert caster.spell_slots['2nd'] == 1 and ward.spell_slots['1st'] == 3
    assert ward.hp_current == 100 and ward.id not in combat.entity_positions


@pytest.mark.parametrize('kind', KINDS)
async def test_legacy_shield_prompt_cancels_even_after_defense_resources_change(client, db_session, shield_battle,
        combat_server_dice, combat_turn_intent, monkeypatch, kind):
    from services.combat_turn_state_service import get_turn_state, save_turn_state
    session, _, combat, headers, _, ward = shield_battle
    url, _, _, answer, _ = await setup_choice(client, db_session, shield_battle,
        combat_server_dice, combat_turn_intent, monkeypatch, kind, 'shield_then_absorb')
    await mark_absent(db_session, session, combat, ward)
    await db_session.refresh(combat)
    state = get_turn_state(combat, ward.id)
    state['pending_attack_reaction'].pop('ray_progress')
    state.update(reaction_used=True, bonus_spell_cast=True)
    save_turn_state(combat, ward.id, state)
    ward.spell_slots = {'1st': 0}
    await db_session.commit()
    monkeypatch.setattr('services.dnd_dice.random.randint', forbid_roll)
    snapshot = (await client.get(url, headers=headers)).json()
    p = snapshot['turn_states'][ward.id]['pending_attack_reaction']
    assert p['cancelled_action'] == 'ray_spell' and p['options'] == []
    done = await client.post(url+'/reaction', headers=headers, json=answer)
    assert done.status_code == 200 and done.json()['reaction_effect']['cancelled'], done.text
    await db_session.refresh(ward)
    assert ward.hp_current == 100 and ward.spell_slots['1st'] == 0
