"""Rage owns one concentration exit and its saved arrival consequences."""
from copy import deepcopy
from uuid import uuid4
from unittest.mock import AsyncMock

import pytest

from services.combat_concentration_effect_service import set_concentration_with_cleanup, track_concentration_condition
from services.combat_death_save_service import turn_token
from services.concentration_identity_service import INSTANCE_KEY
from services.combat_turn_state_service import DEFAULT_TURN_STATE
from tests.integration.test_fighter_advanced_endpoints import fighter_battle  # noqa: F401
from tests.integration.test_authoritative_combat_spells import spell_battle  # noqa: F401
from tests.integration.test_spell_hit_shield import shield_battle  # noqa: F401
from tests.integration.test_ai_spell_hit_shield import ai_shield_battle  # noqa: F401
from tests.integration.test_ai_scorching_ray import ai_rays, cast as ai_cast  # noqa: F401
from tests.integration.test_banishment_return_commands import setup as setup_return
from tests.integration.test_banishment_return_hazards import (  # noqa: F401
    turn_hazard_battle, hazard_battle, add_passenger, choice,
)

pytestmark = pytest.mark.integration


def request(hero, combat):
    return dict(feature_name='rage', entity_id=hero.id, combat_id=combat.id,
                expected_turn_token=turn_token(combat), request_id=str(uuid4()))


async def barbarian(db, hero, monkeypatch):
    hero.char_class = 'Barbarian'
    hero.class_resources = {**(hero.class_resources or {}), 'rage_remaining': 2}
    monkeypatch.setattr('api.combat.class_features.narrate_action', AsyncMock(return_value=None))
    await db.commit()


@pytest.mark.parametrize('ready', [False, True])
async def test_rage_clears_original_spell_and_replay_preserves_later_cast(
        client, db_session, fighter_battle, monkeypatch, ready):
    from services.combat_ready_action_service import build_ready_spell_payload
    s, hero, combat, headers = fighter_battle
    await barbarian(db_session, hero, monkeypatch)
    name = '准备法术: 魔法飞弹' if ready else 'Web'
    await set_concentration_with_cleanup(db_session, s, hero, name)
    if ready:
        combat.turn_states = {hero.id: {**DEFAULT_TURN_STATE, 'ready_action': build_ready_spell_payload(
            actor_id=hero.id, actor_name=hero.name, target_id='target', target_name='Target',
            spell_name='魔法飞弹', spell_level=1, slot_already_consumed=True, slot_key='1st',
            slots_remaining=0, concentration_spell_name=name)}}
    else:
        enemies = deepcopy(s.game_state['enemies'])
        enemies[0]['conditions'] = ['restrained']
        track_concentration_condition(enemies[0], 'restrained', caster_id=hero.id,
            spell_name='Web', condition_preexisting=False)
        s.game_state = {**s.game_state, 'enemies': enemies}
    await db_session.commit()
    original_identity = hero.class_resources[INSTANCE_KEY]['id']
    payload = request(hero, combat)
    url = f'/game/combat/{s.id}/class-feature'
    result = await client.post(url, headers=headers, json=payload)
    assert result.status_code == 200, result.text
    for obj in (s, hero, combat): await db_session.refresh(obj)
    assert hero.concentration is None
    assert hero.class_resources['rage_remaining'] == 1 and hero.class_resources['raging']
    assert hero.class_resources[INSTANCE_KEY]['id'] != original_identity
    assert hero.class_resources[INSTANCE_KEY]['spell_name'] is None
    assert result.json()['concentration_ended']
    assert result.json()['actor_state']['concentration'] is None
    assert combat.turn_states[hero.id]['bonus_action_used']
    assert 'ready_action' not in combat.turn_states[hero.id]
    assert INSTANCE_KEY not in result.text
    if ready:
        assert result.json()['ready_action_failed']['reason'] == 'raging'
    else:
        assert 'restrained' not in s.game_state['enemies'][0]['conditions']
    hero.class_resources = {**hero.class_resources, 'raging': False}
    await set_concentration_with_cleanup(db_session, s, hero, name)
    await db_session.commit()
    new_identity = deepcopy(hero.class_resources[INSTANCE_KEY])
    again = await client.post(url, headers=headers, json=payload)
    assert again.status_code == 200 and again.json() == result.json(), again.text
    await db_session.refresh(hero)
    assert hero.concentration == name and hero.class_resources[INSTANCE_KEY] == new_identity
    assert hero.class_resources['rage_remaining'] == 1 and not hero.class_resources['raging']


@pytest.mark.parametrize('mode', ['hazard', 'ready', 'chain'])
async def test_rage_waits_for_banishment_arrivals_and_updates_parent(
        client, db_session, turn_hazard_battle, combat_server_dice, monkeypatch, mode):
    s, hero, ward, combat, headers, url = turn_hazard_battle
    await setup_return(db_session, turn_hazard_battle, 'concentration', mode)
    await barbarian(db_session, hero, monkeypatch)
    combat.turn_states = {**combat.turn_states, hero.id: {
        **DEFAULT_TURN_STATE, **combat.turn_states.get(hero.id, {})}}
    await db_session.commit()
    payload = request(hero, combat)
    token = turn_token(combat)
    combat_server_dice(d20=[1], damage=[5])
    first = await client.post(url+'/class-feature', headers=headers, json=payload)
    assert first.status_code == 200 and first.json()['reaction_prompt'], first.text
    for obj in (s, hero, ward, combat): await db_session.refresh(obj)
    assert hero.concentration is None and hero.class_resources['rage_remaining'] == 1
    assert ward.hp_current == 60 and turn_token(combat) == token
    assert (await client.post(url+'/class-feature', headers=headers, json=payload)).json() == first.json()
    assert (await client.post(url+'/class-feature', headers=headers, json=request(hero, combat))).status_code == 409
    result = first
    answers = []
    while result.json()['reaction_prompt']:
        prompt = result.json()['reaction_prompt']
        actor = ward if prompt['reactor_character_id'] == ward.id else hero
        answer = choice(actor, combat, prompt, 'decline')
        answers.append(answer)
        result = await client.post(url+'/reaction', headers=headers, json=answer)
        assert result.status_code == 200, result.text
        assert len(answers) <= 2
    for obj in (s, hero, ward, combat): await db_session.refresh(obj)
    assert turn_token(combat) == token and hero.class_resources['rage_remaining'] == 1
    assert ward.hp_current == (60 if mode == 'ready' else 55)
    assert '_banishment_return_command' not in combat.grid_data
    root = await client.post(url+'/class-feature', headers=headers, json=payload)
    assert root.status_code == 200 and not root.json()['reaction_prompt'], root.text
    assert root.json()['class_resources']['rage_remaining'] == 1
    assert root.json()['turn_state'] == root.json()['dice_result']['turn_state']
    assert root.json()['actor_state'] == root.json()['target_state']
    for answer in answers:
        replay = await client.post(url+'/reaction', headers=headers, json=answer)
        assert replay.status_code == 200 and not replay.json()['reaction_prompt'], replay.text


@pytest.mark.parametrize('fault', ['before', 'after'])
async def test_rage_and_return_choice_commit_faults_keep_one_cost(client, db_session,
        turn_hazard_battle, combat_server_dice, monkeypatch, fault):
    import api.combat.class_features as endpoint
    s, hero, ward, combat, headers, url = turn_hazard_battle
    await setup_return(db_session, turn_hazard_battle, 'concentration')
    await barbarian(db_session, hero, monkeypatch)
    payload = request(hero, combat)
    combat_server_dice(d20=[1], damage=[5])
    commit = endpoint.commit_revisioned
    async def fail(*args, **kwargs):
        if fault == 'after':
            await commit(*args, **kwargs)
        raise RuntimeError('rage exit commit fault')
    with monkeypatch.context() as patch:
        patch.setattr(endpoint, 'commit_revisioned', fail)
        with pytest.raises(RuntimeError, match='rage exit commit fault'):
            await client.post(url+'/class-feature', headers=headers, json=payload)
    await db_session.rollback()
    for obj in (s, hero, ward, combat): await db_session.refresh(obj)
    assert hero.class_resources['rage_remaining'] == (1 if fault == 'after' else 2)
    assert (hero.concentration is None) is (fault == 'after')
    first = await client.post(url+'/class-feature', headers=headers, json=payload)
    assert first.status_code == 200 and first.json()['reaction_prompt'], first.text
    answer = choice(ward, combat, first.json()['reaction_prompt'], 'decline')
    # The child imports commit_revisioned at call time.
    import services.state_revision_service as revisions
    commit = revisions.commit_revisioned
    with monkeypatch.context() as patch:
        patch.setattr(revisions, 'commit_revisioned', fail)
        with pytest.raises(RuntimeError, match='rage exit commit fault'):
            await client.post(url+'/reaction', headers=headers, json=answer)
    await db_session.rollback()
    for obj in (s, hero, ward, combat): await db_session.refresh(obj)
    assert ward.hp_current == (55 if fault == 'after' else 60)
    result = await client.post(url+'/reaction', headers=headers, json=answer)
    assert result.status_code == 200 and not result.json()['reaction_prompt'], result.text
    root = await client.post(url+'/class-feature', headers=headers, json=payload)
    assert root.status_code == 200 and not root.json()['reaction_prompt'], root.text
    for obj in (s, hero, ward, combat): await db_session.refresh(obj)
    assert hero.class_resources['rage_remaining'] == 1 and ward.hp_current == 55
    assert combat.turn_states[hero.id]['bonus_action_used']


@pytest.mark.parametrize('marker', ['resource', 'condition'])
async def test_ending_rage_costs_bonus_action_without_ending_another_spell(
        client, db_session, fighter_battle, monkeypatch, marker):
    s, hero, combat, headers = fighter_battle
    await barbarian(db_session, hero, monkeypatch)
    # A legacy inconsistent save must be allowed to end Rage without erasing its spell.
    if marker == 'resource': hero.class_resources = {**hero.class_resources, 'raging': True}
    else: hero.conditions = ['rage']
    hero.concentration = 'Web'
    await db_session.commit()
    payload = request(hero, combat)
    url = f'/game/combat/{s.id}/class-feature'
    first = await client.post(url, headers=headers, json=payload)
    assert first.status_code == 200, first.text
    for obj in (hero, combat): await db_session.refresh(obj)
    assert not hero.class_resources['raging'] and hero.class_resources['rage_remaining'] == 2
    assert combat.turn_states[hero.id]['bonus_action_used'] and hero.concentration == 'Web'
    assert 'rage' not in hero.conditions
    assert (await client.post(url, headers=headers, json=payload)).json() == first.json()
    rejected = await client.post(url, headers=headers, json=request(hero, combat))
    assert rejected.status_code == 400


@pytest.mark.parametrize('route', ['spell', 'spell-roll', 'ready-action'])
async def test_rage_blocks_new_cast_before_dice_or_payment(client, db_session, spell_battle, route, monkeypatch):
    s, caster, combat, headers, payload = spell_battle
    caster.class_resources = {**caster.class_resources, 'raging': True}
    await db_session.commit()
    before = deepcopy((caster.spell_slots, s.game_state, combat.turn_states))
    def no_roll(*args):
        raise AssertionError('Raging spell must not roll')
    monkeypatch.setattr('services.dnd_dice.random.randint', no_roll)
    if route == 'ready-action':
        payload.update(entity_id=caster.id, action_type='spell', trigger='target_moves', target_id='target')
    response = await client.post(f'/game/combat/{s.id}/{route}', headers=headers, json=payload)
    assert response.status_code == 400 and '狂暴' in response.text, response.text
    for obj in (s, caster, combat): await db_session.refresh(obj)
    assert (caster.spell_slots, s.game_state, combat.turn_states) == before
    snapshot = await client.get(f'/game/combat/{s.id}', headers=headers)
    assert '狂暴' in snapshot.json()['entities'][caster.id]['spell_casting_block_reason']


async def test_unpaid_cast_becomes_cancelled_then_old_confirmation_stays_free(client, db_session, spell_battle):
    s, caster, combat, headers, payload = spell_battle
    url = f'/game/combat/{s.id}'
    first = await client.post(url+'/spell-roll', headers=headers, json=payload)
    assert first.status_code == 200, first.text
    confirm = {'pending_spell_id': first.json()['pending_spell_id']}
    caster.class_resources = {**caster.class_resources, 'raging': True}
    await db_session.commit()
    result = await client.post(url+'/spell-confirm', headers=headers, json=confirm)
    assert result.status_code == 200 and result.json()['cancelled'], result.text
    assert '狂暴' in result.json()['narration']
    for obj in (caster, combat): await db_session.refresh(obj)
    assert caster.spell_slots['1st'] == 3 and not combat.turn_states[caster.id]['action_used']
    caster.class_resources = {**caster.class_resources, 'raging': False}
    await db_session.commit()
    assert (await client.post(url+'/spell-confirm', headers=headers, json=confirm)).json() == result.json()


@pytest.mark.parametrize('invalid', ['bonus', 'uses', 'class'])
async def test_rejected_rage_does_not_end_concentration(client, db_session, fighter_battle, monkeypatch, invalid):
    s, hero, combat, headers = fighter_battle
    await barbarian(db_session, hero, monkeypatch)
    await set_concentration_with_cleanup(db_session, s, hero, 'Web')
    if invalid == 'bonus': combat.turn_states = {hero.id: {**DEFAULT_TURN_STATE, 'bonus_action_used': True}}
    if invalid == 'uses': hero.class_resources = {**hero.class_resources, 'rage_remaining': 0}
    if invalid == 'class': hero.char_class = 'Fighter'
    await db_session.commit()
    before = deepcopy((hero.concentration, hero.class_resources, combat.turn_states, s.game_state))
    result = await client.post(f'/game/combat/{s.id}/class-feature', headers=headers, json=request(hero, combat))
    assert result.status_code == 400, result.text
    for obj in (s, hero, combat): await db_session.refresh(obj)
    assert (hero.concentration, hero.class_resources, combat.turn_states, s.game_state) == before


async def test_rage_removes_only_its_source_of_a_shared_condition(client, db_session, fighter_battle, monkeypatch):
    s, hero, combat, headers = fighter_battle
    await barbarian(db_session, hero, monkeypatch)
    await set_concentration_with_cleanup(db_session, s, hero, 'Web')
    enemies = deepcopy(s.game_state['enemies'])
    victim = enemies[0]
    victim['conditions'] = ['restrained']
    track_concentration_condition(victim, 'restrained', caster_id=hero.id, spell_name='Web', condition_preexisting=False)
    track_concentration_condition(victim, 'restrained', caster_id='other-caster', spell_name='Web', condition_preexisting=True)
    s.game_state = {**s.game_state, 'enemies': enemies}
    await db_session.commit()
    result = await client.post(f'/game/combat/{s.id}/class-feature', headers=headers, json=request(hero, combat))
    assert result.status_code == 200, result.text
    await db_session.refresh(s)
    victim = s.game_state['enemies'][0]
    assert victim['conditions'] == ['restrained']
    assert [row['caster_id'] for row in victim['condition_sources']['restrained']] == ['other-caster']


@pytest.mark.parametrize('legacy', [False, True])
async def test_rage_parent_can_be_recovered_after_formal_leave_and_claim(client, db_session,
        turn_hazard_battle, combat_server_dice, monkeypatch, legacy):
    from datetime import datetime
    from api.auth import create_token
    from models import User, SessionMember
    from services.character_control_service import set_character_control
    from services.ws_manager import ws_manager
    s, hero, ward, combat, host_headers, url = turn_hazard_battle
    await setup_return(db_session, turn_hazard_battle, 'concentration')
    await barbarian(db_session, hero, monkeypatch)
    host_id = s.user_id
    guest = User(id=str(uuid4()), username='rage-controller', password_hash='unused')
    db_session.add(guest)
    await db_session.flush()
    s.is_multiplayer, s.host_user_id = True, host_id
    hero.user_id = guest.id
    set_character_control(s, hero, user_id=guest.id)
    set_character_control(s, ward, user_id=host_id)
    db_session.add_all([
        SessionMember(session_id=s.id, user_id=host_id, role='host', last_seen_at=datetime.utcnow()),
        SessionMember(session_id=s.id, user_id=guest.id, role='player', character_id=hero.id, last_seen_at=datetime.utcnow()),
    ])
    await db_session.commit()
    guest_headers = {'Authorization': f'Bearer {create_token(guest.id, guest.username)}'}
    sent = AsyncMock()
    monkeypatch.setattr(ws_manager, 'send_to_user', sent)
    monkeypatch.setattr(ws_manager, 'online_users', AsyncMock(return_value=[host_id, guest.id]))
    payload = request(hero, combat)
    if legacy: payload.pop('request_id')
    combat_server_dice(d20=[1], damage=[5])
    first = await client.post(url+'/class-feature', headers=guest_headers, json=payload)
    assert first.status_code == 200 and first.json()['pending_save'], first.text
    assert first.json()['reaction_prompt'] is None
    assert (await client.post(url+'/class-feature', headers=guest_headers, json=payload)).json() == first.json()
    assert (await client.post(url+'/class-feature', headers=host_headers, json=payload)).status_code == 403
    snap = (await client.get(url, headers=host_headers)).json()
    pending = snap['turn_states'][ward.id]['pending_indomitable']
    assert pending['pending_reaction_id'] not in first.text
    assert all(pending['pending_reaction_id'] not in str(call.args[2])
        for call in sent.await_args_list if call.args[1] == guest.id)
    assert (await client.post(f'/game/rooms/{s.id}/leave', headers=guest_headers)).status_code == 200
    claimed = await client.post(f'/game/rooms/{s.id}/claim-character', headers=host_headers,
        json={'character_id': hero.id})
    assert claimed.status_code == 200, claimed.text
    assert (await client.post(url+'/class-feature', headers=guest_headers, json=payload)).status_code == 403
    recovered = await client.post(url+'/class-feature', headers=host_headers, json=payload)
    assert recovered.status_code == 200 and recovered.json()['pending_save'], recovered.text
    done = await client.post(url+'/reaction', headers=host_headers, json=choice(ward, combat, pending, 'decline'))
    assert done.status_code == 200 and not done.json()['pending_save'], done.text
    if not legacy:
        final = await client.post(url+'/class-feature', headers=host_headers, json=payload)
        assert final.status_code == 200 and not final.json()['pending_save'], final.text
    for obj in (s, hero, ward, combat): await db_session.refresh(obj)
    assert hero.class_resources['rage_remaining'] == 1 and ward.hp_current == 55
    assert all(INSTANCE_KEY not in str(call.args[2]) and '_banishment_return_command' not in str(call.args[2])
        for call in sent.await_args_list)


async def test_rage_return_ready_attack_defense_updates_root_and_paid_children(client, db_session,
        turn_hazard_battle, combat_server_dice, monkeypatch):
    s, hero, ward, combat, headers, url = turn_hazard_battle
    await setup_return(db_session, turn_hazard_battle, 'concentration', 'ready')
    combat.turn_states = {hero.id: {**DEFAULT_TURN_STATE, **combat.turn_states[hero.id]}}
    ward.known_spells, ward.spell_slots = ['Shield'], {'1st': 2}
    ward.derived = {**ward.derived, 'ac': 15}
    await barbarian(db_session, hero, monkeypatch)
    payload = request(hero, combat)
    first = await client.post(url+'/class-feature', headers=headers, json=payload)
    assert first.status_code == 200 and first.json()['reaction_prompt'], first.text
    launch = choice(hero, combat, first.json()['reaction_prompt'], 'ready_attack')
    combat_server_dice(d20=[18], damage=[3])
    second = await client.post(url+'/reaction', headers=headers, json=launch)
    assert second.status_code == 200, second.text
    snapshot = (await client.get(url, headers=headers)).json()
    prompt = snapshot['turn_states'][ward.id]['pending_attack_reaction']
    defense = choice(ward, combat, prompt, 'shield')
    done = await client.post(url+'/reaction', headers=headers, json=defense)
    assert done.status_code == 200 and not done.json()['reaction_prompt'], done.text
    for obj in (hero, ward, combat): await db_session.refresh(obj)
    assert hero.class_resources['rage_remaining'] == 1 and ward.spell_slots['1st'] == 1
    assert ward.hp_current < 60
    root = await client.post(url+'/class-feature', headers=headers, json=payload)
    assert root.status_code == 200 and not root.json()['reaction_prompt'], root.text
    assert root.json()['turn_state']['reaction_used'] and root.json()['turn_state']['bonus_action_used']
    assert root.json()['dice_result']['turn_state'] == root.json()['turn_state']
    assert root.json()['actor_state']['conditions'] == hero.conditions
    state = deepcopy((hero.class_resources, ward.hp_current, ward.spell_slots, combat.turn_states))
    for path, body in [('class-feature', payload), ('reaction', launch), ('reaction', defense)]:
        replay = await client.post(url+'/'+path, headers=headers, json=body)
        assert replay.status_code == 200 and not replay.json()['reaction_prompt'], replay.text
    for obj in (hero, ward, combat): await db_session.refresh(obj)
    assert (hero.class_resources, ward.hp_current, ward.spell_slots, combat.turn_states) == state


async def test_ai_character_cannot_start_a_spell_during_rage(client, db_session, fighter_battle, monkeypatch):
    from tests.integration.test_ai_control_handoff_budget import setup, control
    from tests.integration.test_mage_armor import knight
    _, caster, _, headers = fighter_battle
    url, _ = await knight(db_session, fighter_battle)
    _, base, decisions = await setup(client, db_session, fighter_battle, monkeypatch)
    decisions.return_value = {'action_type': 'spell', 'action_name': '魔法护甲', 'spell_level': 1,
        'target_id': caster.id, '_planned': True}
    caster.class_resources = {**caster.class_resources, 'raging': True}
    await db_session.commit()
    await control(client, fighter_battle, 'ai')
    result = await client.post(url+'/ai-turn', headers=headers, json={'expected_turn_token': base['expected_turn_token']})
    assert result.status_code == 200, result.text
    await db_session.refresh(caster)
    assert caster.spell_slots['1st'] == 3 and 'mage_armor' not in caster.conditions


@pytest.mark.parametrize('paid', [False, True])
async def test_rage_rechecks_unpaid_counterspell_but_preserves_paid_receipt(client, db_session,
        ai_rays, combat_server_dice, combat_reaction_intent, paid):
    from services.character_control_service import set_character_control
    s, combat, headers, ward, decisions = ai_rays
    ward.known_spells = ward.prepared_spells = ['Counterspell']
    ward.spell_slots = {'3rd': 1}
    set_character_control(s, ward, user_id=ward.user_id)
    await db_session.commit()
    combat_server_dice(d20=[15], damage=[3])
    waiting = await ai_cast(client, ai_rays)
    assert waiting['reaction_prompt']['trigger'] == 'spell_cast'
    body = await combat_reaction_intent(s.id, {'character_id': ward.id, 'reaction_type': 'counterspell'})
    url = f'/game/combat/{s.id}/reaction'
    if paid:
        first = await client.post(url, headers=headers, json=body)
        assert first.status_code == 200, first.text
    ward.class_resources = {**ward.class_resources, 'raging': True}
    await db_session.commit()
    replay = await client.post(url, headers=headers, json=body)
    if paid:
        assert replay.status_code == 200 and replay.json()['class_resources']['raging'], replay.text
        # The original effect is replayed with the current public resource view.
        assert {k: v for k, v in replay.json().items() if k != 'class_resources'} == {
            k: v for k, v in first.json().items() if k != 'class_resources'}
    else:
        assert replay.status_code == 409 and '狂暴' in replay.text, replay.text
        declined = await client.post(url, headers=headers, json={**body, 'reaction_type': 'decline'})
        assert declined.status_code == 200, declined.text
        assert (await ai_cast(client, ai_rays))['damage'] == 18
    await db_session.refresh(ward)
    assert ward.spell_slots['3rd'] == int(not paid) and decisions.await_count == 1
