"""NPC choices are recorded; a player never answers for a non-party creature."""
import asyncio
from copy import deepcopy
from uuid import uuid4
from unittest.mock import AsyncMock

import pytest
from services.spell_consent_service import LEDGER_KEY
from tests.integration.test_stoneskin import fighter_battle, internal_stoneskin, prepare, dust, friend  # noqa: F401
from tests.integration.test_stoneskin_encounter_clock import enemy_cast_setup

pytestmark = pytest.mark.integration


def command(fixture, *, caster=None, target='target', action='request', version=0):
    _, hero, combat, _ = fixture
    return dict(request_id=str(uuid4()), combat_id=combat.id, caster_id=caster or hero.id,
                target_id=target, action=action, expected_version=version)


async def policy(db, session, value):
    enemies = deepcopy(session.game_state['enemies'])
    enemies[0]['ai_behavior'] = {} if value is None else {'stoneskin_willingness': value}
    session.game_state = {**session.game_state, 'enemies': enemies}
    await db.commit()


@pytest.mark.parametrize('choice,expected', [(None,'declined'), ('refuse','declined'),
    ('same_side','declined'), ('any_caster','accepted'), ('TRUE','declined'), (True,'declined')])
async def test_npc_request_uses_explicit_policy_without_cost_or_player_choice(
        client, db_session, fighter_battle, internal_stoneskin, choice, expected):
    session, hero, combat, headers = fighter_battle
    url, _ = await prepare(db_session, fighter_battle)
    await policy(db_session, session, choice)
    intent = command(fighter_battle)
    responses = await asyncio.gather(*(client.post(url+'/spell-consent', headers=headers, json=intent) for _ in range(2)))
    assert all(r.status_code == 200 for r in responses), [r.text for r in responses]
    assert responses[0].json() == responses[1].json()
    assert responses[0].json()['status'] == expected and responses[0].json()['version'] == 1
    await db_session.refresh(hero)
    await db_session.refresh(combat)
    assert dust(hero) == 2 and hero.spell_slots['4th'] == 2 and not combat.turn_states
    assert next(iter(combat.grid_data[LEDGER_KEY].values()))['decision_source'] == 'authored_npc_policy'
    snapshot = (await client.get(url, headers=headers)).json()
    assert snapshot['spell_consents'][0]['can_decide'] is False
    assert snapshot['spell_consents'][0]['status'] == expected
    assert LEDGER_KEY not in snapshot['grid_data']
    assert not any(key in str(snapshot['spell_consents']) for key in ('decision_source','npc_policy','target_control'))


@pytest.mark.parametrize('action', ['accept', 'decline', 'revoke', 'npc_request'])
async def test_even_host_cannot_impersonate_npc(client, db_session, fighter_battle, internal_stoneskin, action):
    session, hero, _, headers = fighter_battle
    url, _ = await prepare(db_session, fighter_battle)
    await policy(db_session, session, 'any_caster')
    assert (await client.post(url+'/spell-consent', headers=headers, json=command(fighter_battle))).status_code == 200
    body = command(fighter_battle, action=action, version=1) if action != 'npc_request' else command(
        fighter_battle, caster='target', target=hero.id)
    result = await client.post(url+'/spell-consent', headers=headers, json=body)
    assert result.status_code == 403, result.text


@pytest.mark.parametrize('two_stage', [False, True])
async def test_player_casts_to_consented_npc_once(client, db_session, fighter_battle, internal_stoneskin, two_stage):
    session, hero, _, headers = fighter_battle
    url, body = await prepare(db_session, fighter_battle)
    await policy(db_session, session, 'any_caster')
    assert (await client.post(url+'/spell-consent', headers=headers, json=command(fighter_battle))).status_code == 200
    body['target_id'] = 'target'
    endpoint = '/spell'
    if two_stage:
        proposed = await client.post(url+'/spell-roll', headers=headers, json=body)
        assert proposed.status_code == 200, proposed.text
        body, endpoint = {'pending_spell_id': proposed.json()['pending_spell_id']}, '/spell-confirm'
    responses = await asyncio.gather(*(client.post(url+endpoint, headers=headers, json=body) for _ in range(2)))
    assert all(r.status_code == 200 for r in responses), [r.text for r in responses]
    assert responses[0].json() == responses[1].json()
    await db_session.refresh(session)
    await db_session.refresh(hero)
    assert dust(hero) == 1 and hero.spell_slots['4th'] == 1
    assert session.game_state['enemies'][0]['condition_durations']['stoneskin']['duration_rounds'] == 600


async def test_policy_change_invalidates_unpaid_cast_and_old_receipt(client, db_session, fighter_battle, internal_stoneskin):
    session, hero, _, headers = fighter_battle
    url, body = await prepare(db_session, fighter_battle)
    await policy(db_session, session, 'any_caster')
    intent = command(fighter_battle)
    grant = await client.post(url+'/spell-consent', headers=headers, json=intent)
    assert grant.status_code == 200, grant.text
    proposal = await client.post(url+'/spell-roll', headers=headers, json={**body, 'target_id':'target'})
    assert proposal.status_code == 200, proposal.text
    await db_session.refresh(session)
    await policy(db_session, session, 'refuse')
    assert (await client.post(url+'/spell-consent', headers=headers, json=intent)).json() == grant.json()
    assert (await client.get(url, headers=headers)).json()['spell_consents'][0]['status'] == 'expired'
    result = await client.post(url+'/spell-confirm', headers=headers, json={'pending_spell_id':proposal.json()['pending_spell_id']})
    assert result.status_code == 200 and result.json()['cancelled'], result.text
    await db_session.refresh(hero)
    assert dust(hero) == 2 and hero.spell_slots['4th'] == 2
    again = await client.post(url+'/spell-consent', headers=headers, json=command(fighter_battle, version=1))
    assert again.status_code == 200 and again.json()['status'] == 'declined', again.text


@pytest.mark.parametrize('choice,accepted', [(None,False), ('same_side',True), ('any_caster',True)])
async def test_npc_caster_requests_ally_willingness_before_payment(client, db_session, fighter_battle,
        internal_stoneskin, monkeypatch, choice, accepted):
    session, _, combat, headers = fighter_battle
    url, body = await enemy_cast_setup(db_session, fighter_battle, monkeypatch, 'other_enemy')
    enemies = deepcopy(session.game_state['enemies'])
    if choice:
        enemies[1]['ai_behavior'] = {'stoneskin_willingness': choice}
    session.game_state = {**session.game_state, 'enemies': enemies}
    await db_session.commit()
    result = await client.post(url, headers=headers, json=body)
    assert result.status_code == 200, result.text
    await db_session.refresh(session)
    await db_session.refresh(combat)
    caster, target = session.game_state['enemies']
    assert caster['spell_slots']['4th'] == (1 if accepted else 2)
    assert ('stoneskin' in target.get('conditions', [])) is accepted
    if accepted:
        assert target['condition_durations']['stoneskin']['duration_rounds'] == 599
    assert next(iter(combat.grid_data[LEDGER_KEY].values()))['status'] == ('accepted' if accepted else 'declined')
    assert (await client.get(url.removesuffix('/ai-turn'), headers=headers)).json()['spell_consents'] == []


@pytest.mark.parametrize('allow', [True, False])
async def test_npc_request_to_player_waits_for_player_then_rechecks_next_turn(client, db_session,
        fighter_battle, internal_stoneskin, monkeypatch, combat_turn_intent, allow):
    from api.combat import ai_turn_spell
    from unittest.mock import Mock
    session, hero, _, headers = fighter_battle
    ai_url, body = await enemy_cast_setup(db_session, fighter_battle, monkeypatch, 'other_party')
    url = ai_url.removesuffix('/ai-turn')
    hp_before = hero.hp_current
    counterspell = Mock(wraps=ai_turn_spell.build_counterspell_prompt)
    monkeypatch.setattr(ai_turn_spell, 'build_counterspell_prompt', counterspell)
    first = await client.post(ai_url, headers=headers, json=body)
    assert first.status_code == 200, first.text
    assert not first.json()['attack_result'] and first.json()['damage'] == 0
    counterspell.assert_not_called()  # An intent request is not a spell being cast.
    await db_session.refresh(hero)
    assert hero.hp_current == hp_before
    snap = (await client.get(url, headers=headers)).json()
    assert snap['spell_consents'][0]['status'] == 'pending' and snap['spell_consents'][0]['can_decide']
    await db_session.refresh(session)
    assert session.game_state['enemies'][0]['spell_slots']['4th'] == 2
    choice = await client.post(url+'/spell-consent', headers=headers, json=command(fighter_battle,
        caster='target', target=hero.id, action='accept' if allow else 'decline', version=1))
    assert choice.status_code == 200, choice.text
    ended = await client.post(url+'/end-turn', headers=headers, json=await combat_turn_intent(session.id))
    assert ended.status_code == 200, ended.text
    result = await client.post(ai_url, headers=headers, json={**body, 'expected_turn_token':'2:1:target'})
    assert result.status_code == 200, result.text
    await db_session.refresh(session)
    await db_session.refresh(hero)
    assert session.game_state['enemies'][0]['spell_slots']['4th'] == (1 if allow else 2)
    assert ('stoneskin' in hero.conditions) is allow


@pytest.mark.parametrize('changed', [False, True])
async def test_ready_release_rechecks_npc_choice_without_charging_again(client, db_session,
        fighter_battle, internal_stoneskin, combat_turn_intent, monkeypatch, changed):
    from tests.ready_trigger_helpers import post_ai_with_ready_release
    session, hero, _, headers = fighter_battle
    url, body = await prepare(db_session, fighter_battle)
    await policy(db_session, session, 'any_caster')
    assert (await client.post(url+'/spell-consent', headers=headers, json=command(fighter_battle))).status_code == 200
    declared = await client.post(url+'/ready-action', headers=headers,
        json={**body, 'target_id':'target', 'action_type':'spell', 'trigger':'target_moves'})
    assert declared.status_code == 200, declared.text
    await db_session.refresh(session)
    if changed:
        await policy(db_session, session, 'refuse')
    ended = await client.post(url+'/end-turn', headers=headers, json=await combat_turn_intent(session.id))
    assert ended.status_code == 200, ended.text
    monkeypatch.setattr('services.ai_combat_agent.get_ai_decision', AsyncMock(return_value={
        'action_type':'disengage', 'target_id':hero.id, '_planned':True, '_destination':{'x':6,'y':6}, 'reason':'fixed'}))
    result = await post_ai_with_ready_release(client, url, headers=headers, json={'expected_turn_token':'1:1:target'})
    assert result.status_code == 200, result.text
    await db_session.refresh(session)
    await db_session.refresh(hero)
    assert dust(hero) == 1 and hero.spell_slots['4th'] == 1
    assert ('stoneskin' in session.game_state['enemies'][0]['conditions']) is (not changed), result.text


@pytest.mark.parametrize('after_commit', [False, True])
async def test_npc_answer_and_request_receipt_commit_atomically(client, db_session, fighter_battle,
        internal_stoneskin, monkeypatch, after_commit):
    from api.combat import spell_consents
    session, hero, combat, headers = fighter_battle
    url, _ = await prepare(db_session, fighter_battle)
    await policy(db_session, session, 'any_caster')
    body = command(fighter_battle)
    original = spell_consents.commit_revisioned
    async def fail(db, session, **kwargs):
        if after_commit:
            await original(db, session, **kwargs)
        raise RuntimeError('npc willingness commit fault')
    monkeypatch.setattr(spell_consents, 'commit_revisioned', fail)
    with pytest.raises(RuntimeError, match='npc willingness commit fault'):
        await client.post(url+'/spell-consent', headers=headers, json=body)
    monkeypatch.setattr(spell_consents, 'commit_revisioned', original)
    await db_session.refresh(combat)
    assert bool(combat.grid_data.get(LEDGER_KEY)) is after_commit
    retry = await client.post(url+'/spell-consent', headers=headers, json=body)
    assert retry.status_code == 200 and retry.json()['status'] == 'accepted' and retry.json()['version'] == 1, retry.text
    assert (await client.post(url+'/spell-consent', headers=headers, json=body)).json() == retry.json()
    await db_session.refresh(hero)
    assert dust(hero) == 2 and hero.spell_slots['4th'] == 2


async def test_multiplayer_npc_request_is_private_to_target_controller(client, db_session, fighter_battle,
        internal_stoneskin, monkeypatch):
    from models import User, SessionMember
    from api.auth import create_token
    from services.character_control_service import set_character_control
    session, hero, _, host_headers = fighter_battle
    target = await friend(db_session, fighter_battle)
    guest = User(username='npc-consent-guest', password_hash='unused')
    db_session.add(guest)
    await db_session.flush()
    target.user_id = guest.id
    session.is_multiplayer, session.host_user_id = True, hero.user_id
    db_session.add_all([SessionMember(session_id=session.id, user_id=hero.user_id, character_id=hero.id, role='host'),
        SessionMember(session_id=session.id, user_id=guest.id, character_id=target.id, role='player')])
    await db_session.commit()
    ai_url, body = await enemy_cast_setup(db_session, fighter_battle, monkeypatch, 'other_party')
    monkeypatch.setattr('services.ai_combat_agent.get_ai_decision', AsyncMock(return_value={
        'action_type':'spell', 'action_name':'石皮', 'spell_level':4, 'target_id':target.id, '_planned':True}))
    url = ai_url.removesuffix('/ai-turn')
    guest_headers = {'Authorization': 'Bearer '+create_token(guest.id, guest.username)}
    result = await client.post(ai_url, headers=host_headers, json=body)
    assert result.status_code == 200, result.text
    assert (await client.get(url, headers=host_headers)).json()['spell_consents'] == []
    snapshot = (await client.get(url, headers=guest_headers)).json()
    assert snapshot['spell_consents'][0]['can_decide']
    accept = command(fighter_battle, caster='target', target=target.id, action='accept', version=1)
    assert (await client.post(url+'/spell-consent', headers=host_headers, json=accept)).status_code == 403
    accepted = await client.post(url+'/spell-consent', headers=guest_headers, json=accept)
    assert accepted.status_code == 200, accepted.text
    await db_session.refresh(session)
    set_character_control(session, target, user_id=hero.user_id)
    await db_session.commit()
    current = (await client.get(url, headers=host_headers)).json()['spell_consents'][0]
    assert current['status'] == 'expired'
    assert (await client.post(url+'/spell-consent', headers=guest_headers, json=accept)).status_code == 403
    assert (await client.get(url, headers=host_headers)).json()['spell_consents'][0]['status'] == 'expired'
