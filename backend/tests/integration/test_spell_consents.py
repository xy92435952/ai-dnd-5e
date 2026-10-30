"""Willingness via the real locked routes; Stoneskin is still internally gated."""
import asyncio
from copy import deepcopy
from uuid import uuid4

import pytest

from tests.integration.test_stoneskin import (
    fighter_battle, internal_stoneskin, prepare, friend, dust, consent_to,  # noqa: F401
)

pytestmark = pytest.mark.integration


def intent(fixture, target, action='request', version=0):
    _, hero, combat, _ = fixture
    return {'request_id': str(uuid4()), 'combat_id': combat.id, 'caster_id': hero.id,
            'target_id': target.id, 'action': action, 'expected_version': version}


async def test_request_keeps_default_admission_closed(client, db_session, fighter_battle):
    url, _ = await prepare(db_session, fighter_battle)
    target = await friend(db_session, fighter_battle)
    res = await client.post(url+'/spell-consent', headers=fighter_battle[3], json=intent(fighter_battle, target))
    assert res.status_code == 400 and '内部验收' in res.json()['detail']


@pytest.mark.parametrize('route', ['spell', 'spell-roll', 'ready-action'])
@pytest.mark.parametrize('status', ['missing', 'pending', 'declined', 'revoked'])
async def test_no_willingness_means_no_cost(client, db_session, fighter_battle, internal_stoneskin, route, status):
    _, hero, combat, headers = fighter_battle
    url, body = await prepare(db_session, fighter_battle)
    target = await friend(db_session, fighter_battle)
    if status != 'missing':
        for action, version in [('request', 0), *([('decline', 1)] if status == 'declined' else
                [('accept', 1), ('revoke', 2)] if status == 'revoked' else [])]:
            response = await client.post(url+'/spell-consent', headers=headers, json=intent(fighter_battle, target, action, version))
            assert response.status_code == 200, response.text
    body['target_id'] = target.id
    if route == 'ready-action':
        body.update(action_type='spell', trigger='target_moves')
    before = deepcopy((hero.equipment, hero.spell_slots, hero.class_resources, combat.turn_states))
    result = await client.post(url+'/'+route, headers=headers, json=body)
    assert result.status_code == 400 and '明确同意' in result.json()['detail'], result.text
    await db_session.refresh(hero)
    await db_session.refresh(combat)
    assert (hero.equipment, hero.spell_slots, hero.class_resources, combat.turn_states) == before


async def test_revoke_unpaid_proposal_and_stale_accept_cannot_restore(client, db_session, fighter_battle, internal_stoneskin):
    _, hero, combat, headers = fighter_battle
    url, body = await prepare(db_session, fighter_battle)
    target = await friend(db_session, fighter_battle)
    _, grant = await consent_to(client, fighter_battle, target)
    proposal = await client.post(url+'/spell-roll', headers=headers, json={**body, 'target_id': target.id})
    assert proposal.status_code == 200, proposal.text
    revoke = intent(fighter_battle, target, 'revoke', grant['version'])
    results = await asyncio.gather(*(client.post(url+'/spell-consent', headers=headers, json=revoke) for _ in range(2)))
    assert all(r.status_code == 200 for r in results) and results[0].json() == results[1].json()
    stale = await client.post(url+'/spell-consent', headers=headers,
        json=intent(fighter_battle, target, 'accept', grant['version']))
    assert stale.status_code == 409
    confirmation = await client.post(url+'/spell-confirm', headers=headers,
        json={'pending_spell_id': proposal.json()['pending_spell_id']})
    assert confirmation.status_code == 200 and confirmation.json()['cancelled'], confirmation.text
    await db_session.refresh(hero)
    await db_session.refresh(combat)
    assert dust(hero) == 2 and hero.spell_slots['4th'] == 2 and not hero.concentration
    assert not combat.turn_states[hero.id]['action_used']


@pytest.mark.parametrize('after_commit', [False, True])
async def test_accept_failure_retry_replays_without_overriding_later_revoke(client, db_session, fighter_battle,
        internal_stoneskin, monkeypatch, after_commit):
    from api.combat import spell_consents
    _, hero, combat, headers = fighter_battle
    url, _ = await prepare(db_session, fighter_battle)
    target = await friend(db_session, fighter_battle)
    request = await client.post(url+'/spell-consent', headers=headers, json=intent(fighter_battle, target))
    assert request.status_code == 200, request.text
    accept = intent(fighter_battle, target, 'accept', 1)
    original = spell_consents.commit_revisioned
    async def fault(db, session, **kwargs):
        if after_commit:
            await original(db, session, **kwargs)
        raise RuntimeError('consent response lost')
    monkeypatch.setattr(spell_consents, 'commit_revisioned', fault)
    with pytest.raises(RuntimeError, match='consent response lost'):
        await client.post(url+'/spell-consent', headers=headers, json=accept)
    snap = (await client.get(url, headers=headers)).json()
    assert snap['spell_consents'][0]['status'] == ('accepted' if after_commit else 'pending')
    monkeypatch.setattr(spell_consents, 'commit_revisioned', original)
    retry = await client.post(url+'/spell-consent', headers=headers, json=accept)
    assert retry.status_code == 200 and retry.json()['version'] == 2
    revoke = await client.post(url+'/spell-consent', headers=headers, json=intent(fighter_battle, target, 'revoke', 2))
    assert revoke.status_code == 200, revoke.text
    assert (await client.post(url+'/spell-consent', headers=headers, json=accept)).json() == retry.json()
    assert (await client.get(url, headers=headers)).json()['spell_consents'][0]['status'] == 'revoked'
    await db_session.refresh(hero)
    await db_session.refresh(combat)
    assert dust(hero) == 2 and hero.spell_slots['4th'] == 2 and not combat.turn_states


async def test_current_target_operator_and_private_snapshots(client, db_session, fighter_battle, internal_stoneskin):
    from api.auth import create_token
    from models import User, SessionMember
    from services.character_control_service import set_character_control
    session, hero, combat, headers = fighter_battle
    url, body = await prepare(db_session, fighter_battle)
    target = await friend(db_session, fighter_battle)
    guest = User(username='consent-guest', password_hash='unused')
    spectator = User(username='consent-spectator', password_hash='unused')
    db_session.add_all([guest, spectator])
    await db_session.flush()
    target.user_id = guest.id
    session.is_multiplayer, session.host_user_id = True, hero.user_id
    db_session.add_all([SessionMember(session_id=session.id, user_id=hero.user_id, character_id=hero.id, role='host'),
        SessionMember(session_id=session.id, user_id=guest.id, character_id=target.id, role='player'),
        SessionMember(session_id=session.id, user_id=spectator.id, role='player')])
    await db_session.commit()
    guest_headers = {'Authorization': f'Bearer {create_token(guest.id, guest.username)}'}
    spectator_headers = {'Authorization': f'Bearer {create_token(spectator.id, spectator.username)}'}
    request_body = intent(fighter_battle, target)
    assert (await client.post(url+'/spell-consent', headers=guest_headers, json=request_body)).status_code == 403
    assert (await client.post(url+'/spell-consent', headers=headers, json=request_body)).status_code == 200
    accept_body = intent(fighter_battle, target, 'accept', 1)
    assert (await client.post(url+'/spell-consent', headers=headers, json=accept_body)).status_code == 403
    assert (await client.post(url+'/spell-consent', headers=spectator_headers, json=accept_body)).status_code == 403
    assert (await client.post(url+'/spell-consent', headers=guest_headers, json=accept_body)).status_code == 200
    for auth, decision in [(headers, False), (guest_headers, True), (spectator_headers, None)]:
        snap = (await client.get(url, headers=auth)).json()
        assert '_spell_consents' not in snap['grid_data']
        assert not any(key in str(snap['spell_consents']) for key in ['target_control', 'caster_control', guest.id, hero.user_id])
        if decision is None:
            assert snap['spell_consents'] == []
        else:
            assert snap['spell_consents'][0]['can_decide'] is decision
    await db_session.refresh(session)
    # Away and back must not resurrect an old human decision.
    set_character_control(session, target, user_id=hero.user_id)
    set_character_control(session, target, user_id=guest.id)
    await db_session.commit()
    snap = (await client.get(url, headers=guest_headers)).json()
    assert snap['spell_consents'][0]['status'] == 'expired'
    assert (await client.post(url+'/spell', headers=headers, json={**body, 'target_id': target.id})).status_code == 400
    # Old receipts are historical only, even for the returning controller.
    assert (await client.post(url+'/spell-consent', headers=guest_headers, json=accept_body)).status_code == 200
    assert (await client.get(url, headers=guest_headers)).json()['spell_consents'][0]['status'] == 'expired'
    await db_session.refresh(hero)
    assert dust(hero) == 2
    fresh = await client.post(url+'/spell-consent', headers=headers, json=intent(fighter_battle, target, 'request', 2))
    assert fresh.status_code == 200 and fresh.json()['version'] == 3, fresh.text
    accepted = await client.post(url+'/spell-consent', headers=guest_headers, json=intent(fighter_battle, target, 'accept', 3))
    assert accepted.status_code == 200, accepted.text
    cast = await client.post(url+'/spell', headers=headers, json={**body, 'target_id': target.id})
    assert cast.status_code == 200, cast.text


async def test_pending_choice_can_be_declined_out_of_turn_and_request_cannot_reset_it(client, db_session,
        fighter_battle, internal_stoneskin):
    _, _, combat, headers = fighter_battle
    url, _ = await prepare(db_session, fighter_battle)
    target = await friend(db_session, fighter_battle)
    request = await client.post(url+'/spell-consent', headers=headers, json=intent(fighter_battle, target))
    assert request.status_code == 200, request.text
    combat.current_turn_index = 1
    await db_session.commit()
    decline = await client.post(url+'/spell-consent', headers=headers, json=intent(fighter_battle, target, 'decline', 1))
    assert decline.status_code == 200, decline.text
    requested_again = await client.post(url+'/spell-consent', headers=headers, json=intent(fighter_battle, target, 'request', 2))
    assert requested_again.status_code == 200 and requested_again.json()['status'] == 'declined'
    await db_session.refresh(combat)
    assert not combat.turn_states


async def test_revoke_paid_ready_before_release_never_applies_or_refunds(client, db_session, fighter_battle,
        internal_stoneskin, combat_turn_intent):
    from tests.ready_trigger_helpers import post_with_ready_release
    _, hero, combat, headers = fighter_battle
    url, body = await prepare(db_session, fighter_battle)
    target = await friend(db_session, fighter_battle)
    combat.turn_order = [combat.turn_order[0], {'character_id': target.id, 'name': target.name, 'is_player': True}, combat.turn_order[1]]
    combat.entity_positions = {**combat.entity_positions, target.id: {'x': 4, 'y': 6}}
    await db_session.commit()
    await consent_to(client, fighter_battle, target)
    declared = await client.post(url+'/ready-action', headers=headers,
        json={**body, 'target_id': target.id, 'action_type': 'spell', 'trigger': 'target_moves'})
    assert declared.status_code == 200, declared.text
    revoked = await client.post(url+'/spell-consent', headers=headers, json=intent(fighter_battle, target, 'revoke', 2))
    assert revoked.status_code == 200, revoked.text
    ended = await client.post(url+'/end-turn', headers=headers, json=await combat_turn_intent(fighter_battle[0].id))
    assert ended.status_code == 200, ended.text
    moved = await post_with_ready_release(client, url, '/move', headers=headers,
        json={'entity_id': target.id, 'to_x': 5, 'to_y': 6, **await combat_turn_intent(fighter_battle[0].id)})
    assert moved.status_code == 200, moved.text
    for entity in (hero, target):
        await db_session.refresh(entity)
    assert dust(hero) == 1 and hero.spell_slots['4th'] == 1
    assert 'stoneskin' not in target.conditions


async def test_revoke_permission_does_not_end_already_cast_effect(client, db_session, fighter_battle, internal_stoneskin):
    _, hero, _, headers = fighter_battle
    url, body = await prepare(db_session, fighter_battle)
    target = await friend(db_session, fighter_battle)
    await consent_to(client, fighter_battle, target)
    cast = await client.post(url+'/spell', headers=headers, json={**body, 'target_id': target.id})
    assert cast.status_code == 200, cast.text
    revoked = await client.post(url+'/spell-consent', headers=headers, json=intent(fighter_battle, target, 'revoke', 2))
    assert revoked.status_code == 200, revoked.text
    await db_session.refresh(target)
    await db_session.refresh(hero)
    assert 'stoneskin' in target.conditions and hero.concentration
    assert dust(hero) == 1


@pytest.mark.parametrize('accepted', [False, True])
async def test_ai_caster_cannot_assume_companion_consent(client, db_session, fighter_battle,
        internal_stoneskin, monkeypatch, accepted):
    from tests.integration.test_ai_control_handoff_budget import setup, control
    _, hero, _, headers = fighter_battle
    url, _ = await prepare(db_session, fighter_battle)
    _, base, decision = await setup(client, db_session, fighter_battle, monkeypatch)
    target = await friend(db_session, fighter_battle)
    await control(client, fighter_battle, 'ai')
    if accepted:
        await consent_to(client, fighter_battle, target)
    decision.return_value = {'action_type': 'spell', 'action_name': '石皮', 'spell_level': 4,
        'target_id': target.id, '_planned': True}
    response = await client.post(url+'/ai-turn', headers=headers, json={'expected_turn_token': base['expected_turn_token']})
    assert response.status_code == 200, response.text
    await db_session.refresh(hero)
    await db_session.refresh(target)
    assert dust(hero) == (1 if accepted else 2) and hero.spell_slots['4th'] == (1 if accepted else 2)
    assert ('stoneskin' in target.conditions) is accepted


async def test_ai_recipient_requires_explicit_current_driver_decision(client, db_session, fighter_battle, internal_stoneskin):
    from services.character_control_service import set_character_control
    session, hero, _, headers = fighter_battle
    url, body = await prepare(db_session, fighter_battle)
    target = await friend(db_session, fighter_battle)
    set_character_control(session, target, user_id=None, policy='assist')
    await db_session.commit()
    cast_body = {**body, 'target_id': target.id}
    assert (await client.post(url+'/spell', headers=headers, json=cast_body)).status_code == 400
    await consent_to(client, fighter_battle, target)
    snap = (await client.get(url, headers=headers)).json()
    assert snap['spell_consents'][0]['can_decide'] is True
    cast = await client.post(url+'/spell', headers=headers, json=cast_body)
    assert cast.status_code == 200, cast.text
    await db_session.refresh(hero)
    await db_session.refresh(target)
    assert dust(hero) == 1 and 'stoneskin' in target.conditions
