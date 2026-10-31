"""Actual AI turns honor player casting intent, action budgets and durable retries."""
import asyncio
from copy import deepcopy
from datetime import datetime, timedelta
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from sqlalchemy import select

from models import GameLog, SessionMember
from services.combat_death_save_service import turn_token
from services.combat_turn_state_service import get_turn_state, save_turn_state
from services.gameplay_domain import read_gameplay_state
from services.long_casting_clock_service import enter_combat_clock
from services.character_control_service import set_character_control
from tests.integration.test_fighter_advanced_endpoints import fighter_battle  # noqa: F401
from tests.integration.test_mending_executor import equip, broken, world_tick
from tests.integration.test_mending_targets import companion
from tests.integration.test_long_casting_player import start, view, post, body
from tests.integration.test_long_casting_handoff import control, reload, multiplayer
from tests.integration.test_long_casting_counterspell import prompt, choice, react

pytestmark = pytest.mark.integration


def mock_enemy_turn(monkeypatch, caster_id):
    async def decide(**kwargs):
        assert kwargs['actor']['id'] != caster_id, 'A saved casting intent must not call the model'
        return {'action_type':'end_turn', '_planned':True}
    decision = AsyncMock(side_effect=decide)
    monkeypatch.setattr('services.ai_combat_agent.get_ai_decision', decision)
    return decision


async def setup(client, db, battle, monkeypatch):
    s, c, combat, headers = battle
    equip(c)
    enter_combat_clock(s, combat)
    await db.commit()
    decision = mock_enemy_turn(monkeypatch, c.id)
    original, first = await start(client, s, c, headers)
    await control(client, s, c, headers)
    return s, c, combat, headers, original, first, decision


async def ai(client, db, s, combat, headers, payload=None):
    await db.refresh(combat)
    req = payload or {'combat_id':combat.id, 'expected_turn_token':turn_token(combat)}
    response = await client.post(f'/game/combat/{s.id}/ai-turn', headers=headers, json=req)
    assert response.status_code == 200, response.text
    assert '_ai_long_casting_id' not in response.text and 'target_snapshot' not in response.text
    return req, response.json()


async def round_two(client, db, s, combat, headers):
    await ai(client, db, s, combat, headers)  # Already-paid first turn: no second casting credit.
    await ai(client, db, s, combat, headers)  # Enemy turn advances the real clock.
    await db.refresh(combat)
    assert combat.round_number == 2 and combat.current_turn_index == 0


async def test_entire_minute_uses_real_turns_and_replays_without_calling_caster_model(client, db_session, fighter_battle, monkeypatch):
    s, c, combat, headers, original, first, decision = await setup(client, db_session, fighter_battle, monkeypatch)
    for round_number in range(1, 11):
        request, result = await ai(client, db_session, s, combat, headers)
        assert result['spell_result']['credited_rounds'] == round_number
        _, retry = await ai(client, db_session, s, combat, headers, request)
        assert retry == result
        await reload(db_session, s, c, combat)
        row = read_gameplay_state(s).adjudication.long_castings[first['casting_id']]
        assert row.credited_rounds == round_number and combat.current_turn_index == 1
        assert bool(broken(c)[0].get('repaired')) == (round_number == 10)
        assert not broken(c)[1].get('repaired')
        await ai(client, db_session, s, combat, headers)
    await reload(db_session, s, c, combat)
    assert world_tick(s) == 10 and c.concentration is None and decision.await_count == 10
    assert c.spell_slots == {'1st':4, '2nd':2} and c.equipment['gold'] == 5
    assert c.equipment['gear'][0]['quantity'] == 2 and c.equipment['gear'][1]['charges'] == 0
    assert result['spell_result']['phase'] == 'completed'
    await control(client, s, c, headers, 'human')
    assert (await post(client, s, headers, 'start', original))['phase'] == 'completed'
    logs = (await db_session.scalars(select(GameLog).where(GameLog.session_id == s.id))).all()
    assert sum((row.dice_result or {}).get('type') == 'mending' for row in logs) == 1
    assert sum((row.dice_result or {}).get('type') == 'ai_long_casting' for row in logs) == 9


@pytest.mark.parametrize('invalid', ['material', 'hold', 'target', 'unlearned', 'partial_attack', 'bonus_spell'])
async def test_invalid_continuation_ends_without_another_credit_or_new_cost(client, db_session, fighter_battle, monkeypatch, invalid):
    s, c, combat, headers, _, first, decision = await setup(client, db_session, fighter_battle, monkeypatch)
    await round_two(client, db_session, s, combat, headers)
    await reload(db_session, c, combat)
    if invalid == 'material': c.equipment = {**c.equipment, 'gear':c.equipment['gear'][1:]}
    if invalid == 'hold': c.concentration = None
    if invalid == 'unlearned': c.cantrips = []
    if invalid == 'target':
        equipment = deepcopy(c.equipment)
        equipment['gear'][1]['physical_damage']['breaks'][0]['description'] = 'changed damage'
        c.equipment = equipment
    state = get_turn_state(combat, c.id)
    if invalid == 'partial_attack': state['attacks_made'] = 1
    if invalid == 'bonus_spell': state['bonus_spell_cast'] = True
    save_turn_state(combat, c.id, state)
    await db_session.commit()
    _, result = await ai(client, db_session, s, combat, headers)
    assert result['spell_result']['phase'] == 'interrupted'
    await reload(db_session, s, c, combat)
    assert read_gameplay_state(s).adjudication.long_castings[first['casting_id']].credited_rounds == 1
    assert c.spell_slots == {'1st':4, '2nd':2} and c.concentration is None
    assert combat.current_turn_index == 1 and decision.await_count == 1
    assert not get_turn_state(combat, c.id).get('long_spell_cast')


async def test_concurrent_drivers_and_queued_extra_action_cannot_accelerate_cast(client, db_session, fighter_battle, monkeypatch):
    s, c, combat, headers, _, first, _ = await setup(client, db_session, fighter_battle, monkeypatch)
    await round_two(client, db_session, s, combat, headers)
    state = get_turn_state(combat, c.id)
    state['additional_actions_remaining'] = 1
    save_turn_state(combat, c.id, state)
    await db_session.commit()
    await db_session.refresh(s)
    revisions = (s.session_revision, s.combat_revision)
    req = {'combat_id':combat.id, 'expected_turn_token':turn_token(combat)}
    responses = await asyncio.gather(*(client.post(f'/game/combat/{s.id}/ai-turn', headers=headers, json=req) for _ in range(2)))
    assert all(r.status_code == 200 for r in responses), [r.text for r in responses]
    assert responses[0].json() == responses[1].json()
    await reload(db_session, s, combat)
    assert read_gameplay_state(s).adjudication.long_castings[first['casting_id']].credited_rounds == 2
    assert combat.current_turn_index == 1 and combat.round_number == 2
    assert (s.session_revision, s.combat_revision) == (revisions[0]+1, revisions[1]+1)
    assert get_turn_state(combat, c.id)['actions_completed'] == 1


@pytest.mark.parametrize('after_commit', [False, True])
@pytest.mark.parametrize('final_round', [False, True])
async def test_lost_commit_response_retries_same_turn_once(client, db_session, fighter_battle, monkeypatch, after_commit, final_round):
    from api.combat import ai_turn
    from services.state_revision_service import COMBAT_BATCH_KEY
    s, c, combat, headers, _, first, _ = await setup(client, db_session, fighter_battle, monkeypatch)
    await round_two(client, db_session, s, combat, headers)
    if final_round:
        for _ in range(8):
            await ai(client, db_session, s, combat, headers)
            await ai(client, db_session, s, combat, headers)
    await db_session.refresh(combat)
    previous = 9 if final_round else 1
    req = {'combat_id':combat.id, 'expected_turn_token':turn_token(combat)}
    commit = ai_turn.commit_revisioned
    async def fault(db, session, **kwargs):
        if db.sync_session.info.get(COMBAT_BATCH_KEY):
            return await commit(db, session, **kwargs)
        if after_commit: await commit(db, session, **kwargs)
        raise RuntimeError('lost AI casting response')
    with monkeypatch.context() as patch:
        patch.setattr(ai_turn, 'commit_revisioned', fault)
        with pytest.raises(RuntimeError, match='lost AI casting response'):
            await client.post(f'/game/combat/{s.id}/ai-turn', headers=headers, json=req)
    await reload(db_session, s, c, combat)
    assert read_gameplay_state(s).adjudication.long_castings[first['casting_id']].credited_rounds == previous + int(after_commit)
    assert bool(broken(c)[0].get('repaired')) == (final_round and after_commit)
    _, result = await ai(client, db_session, s, combat, headers, req)
    assert result['spell_result']['credited_rounds'] == previous + 1
    await reload(db_session, s, c, combat)
    assert bool(broken(c)[0].get('repaired')) == final_round
    assert combat.current_turn_index == 1
    logs = (await db_session.scalars(select(GameLog).where(GameLog.session_id == s.id))).all()
    assert sum((row.dice_result or {}).get('type') == 'ai_long_casting' for row in logs) == previous
    assert sum((row.dice_result or {}).get('type') == 'mending' for row in logs) == int(final_round)


async def test_human_reclaims_and_continues_original_cast_after_ai_step(client, db_session, fighter_battle, monkeypatch):
    s, c, combat, headers, original, first, _ = await setup(client, db_session, fighter_battle, monkeypatch)
    await round_two(client, db_session, s, combat, headers)
    await ai(client, db_session, s, combat, headers)
    await control(client, s, c, headers, 'human')
    state = await view(client, s, c, headers)
    assert state['casting']['credited_rounds'] == 2
    await ai(client, db_session, s, combat, headers)  # Enemy ends; now a human turn.
    state = await view(client, s, c, headers)
    continued = await post(client, s, headers, 'continue', body(c, state, casting_id=first['casting_id']))
    assert continued['credited_rounds'] == 3
    assert (await post(client, s, headers, 'start', original))['credited_rounds'] == 3
    await post(client, s, headers, 'cancel', {'character_id':c.id, 'casting_id':first['casting_id'], 'request_id':str(uuid4())})


@pytest.mark.parametrize('final_round', [False, True])
@pytest.mark.parametrize('defend', [False, True])
async def test_human_counterspell_wait_survives_ai_retry_then_ends_paid_turn(client, db_session, fighter_battle, monkeypatch, final_round, defend):
    s, c, combat, headers, _, first, _ = await setup(client, db_session, fighter_battle, monkeypatch)
    await round_two(client, db_session, s, combat, headers)
    if final_round:
        for _ in range(8):
            await ai(client, db_session, s, combat, headers)
            await ai(client, db_session, s, combat, headers)
    await db_session.refresh(combat)
    credits = 10 if final_round else 2
    await reload(db_session, s, c)
    peer = await companion(db_session, s, c)
    peer.char_class, peer.level = 'Wizard', 7
    peer.known_spells = peer.prepared_spells = ['Counterspell']
    peer.spell_slots = {'3rd':1}
    set_character_control(s, peer, user_id=s.user_id)
    enemies = deepcopy(s.game_state['enemies'])
    enemies[0].update(known_spells=['Counterspell'], prepared_spells=['Counterspell'], spell_slots={'3rd':1},
        char_class='Wizard', level=7, equipment={}, class_resources={})
    s.game_state = {**s.game_state, 'companion_ids':[peer.id], 'enemies':enemies}
    combat.entity_positions = {**combat.entity_positions, peer.id:{'x':4,'y':5}}
    await db_session.commit()
    req, waiting = await ai(client, db_session, s, combat, headers)
    assert waiting['reaction_prompt']['reactor_id'] == peer.id
    assert waiting['spell_result']['credited_rounds'] == credits
    _, again = await ai(client, db_session, s, combat, headers, req)
    assert again == waiting
    pending = await prompt(client, s, peer, headers)
    await react(client, s, headers, choice(peer, combat, pending, 'counterspell' if defend else 'decline'))
    _, finished = await ai(client, db_session, s, combat, headers, req)
    assert finished['next_turn_index'] == 1 and not finished['reaction_prompt']
    assert (await ai(client, db_session, s, combat, headers, req))[1] == finished
    await reload(db_session, s, c, peer, combat)
    assert peer.spell_slots == {'3rd':int(not defend)} and s.game_state['enemies'][0]['spell_slots']['3rd'] == 0
    saved = read_gameplay_state(s).adjudication.long_castings[first['casting_id']]
    assert saved.credited_rounds == credits
    assert saved.phase == ('completed' if final_round else 'casting') if defend else saved.phase == 'interrupted'
    assert bool(broken(c)[0].get('repaired')) == (final_round and defend)


async def test_current_multiplayer_driver_can_recover_prior_driver_receipt(client, db_session, fighter_battle, sample_user, monkeypatch):
    s, c, combat, guest_headers, host, host_headers = await multiplayer(db_session, fighter_battle, sample_user)
    s.game_state = {**s.game_state, 'enemies':[{**s.game_state['enemies'][0], 'class_resources':{'counterspell_policy':'never'}}]}
    await db_session.commit()
    mock_enemy_turn(monkeypatch, c.id)
    _, first = await start(client, s, c, guest_headers)
    await control(client, s, c, guest_headers)
    req, first_turn = await ai(client, db_session, s, combat, host_headers)
    denied = await client.post(f'/game/combat/{s.id}/ai-turn', headers=guest_headers, json=req)
    assert denied.status_code == 403
    members = (await db_session.scalars(select(SessionMember).where(SessionMember.session_id == s.id))).all()
    for member in members:
        member.last_seen_at = datetime.utcnow() - timedelta(minutes=5) if member.user_id == host.id else datetime.utcnow()
    await db_session.commit()
    _, recovered = await ai(client, db_session, s, combat, guest_headers, req)
    assert recovered == first_turn
    denied = await client.post(f'/game/combat/{s.id}/ai-turn', headers=host_headers, json=req)
    assert denied.status_code == 403
    await ai(client, db_session, s, combat, guest_headers)
    _, continued = await ai(client, db_session, s, combat, guest_headers)
    assert continued['spell_result']['casting_id'] == first['casting_id'] and continued['spell_result']['credited_rounds'] == 2
