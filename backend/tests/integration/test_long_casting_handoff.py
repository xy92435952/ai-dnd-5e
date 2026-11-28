"""Formal controller/room commands resume a paid long-spell reaction atomically."""
import asyncio
from copy import deepcopy
from datetime import datetime
from uuid import uuid4

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from api.auth import create_token
from models import User, SessionMember, GameLog
from services.gameplay_domain import read_gameplay_state, controller_for
from services.spell_reference_service import PREPARED_SPELLS_CONFIRMED
from services.character_control_service import set_character_control
from services.combat_turn_state_service import get_turn_state, save_turn_state
from tests.integration.test_fighter_advanced_endpoints import fighter_battle  # noqa: F401
from tests.integration.test_long_casting_counterspell import setup, prompt, choice, react
from tests.integration.test_long_casting_player import start, view, post
from tests.integration.test_mending_executor import broken, world_tick

pytestmark = pytest.mark.integration


def url(s, c):
    return f'/game/sessions/{s.id}/characters/{c.id}/controller'


async def control(client, s, c, headers, kind='ai'):
    response = await client.post(url(s, c), headers=headers, json={'kind': kind})
    assert response.status_code == 200, response.text
    return response.json()


async def reload(db, *rows):
    for row in rows:
        await db.refresh(row)


async def test_formal_ai_handoff_resumes_once_and_old_receipts_remain_safe(client, db_session, fighter_battle):
    s, c, combat, headers = await setup(db_session, fighter_battle)
    original, first = await start(client, s, c, headers)
    pending = await prompt(client, s, c, headers)
    assert first['awaiting_reaction']
    switched = await control(client, s, c, headers)
    assert switched['controller']['kind'] == 'ai'
    assert await control(client, s, c, headers) == switched
    await reload(db_session, s, c, combat)
    assert get_turn_state(combat, c.id)['reaction_used'] and get_turn_state(combat, c.id)['action_used']
    assert c.spell_slots == {'3rd': 1, '4th': 1} and world_tick(s) == 0
    assert not get_turn_state(combat, c.id).get('pending_spell_reaction')
    assert read_gameplay_state(s).adjudication.long_castings[first['casting_id']].counter_window is None
    await control(client, s, c, headers, 'human')
    restored = await post(client, s, headers, 'start', original)
    assert restored['phase'] == 'casting' and not restored['awaiting_reaction'] and restored['credited_rounds'] == 1
    ai_choice = choice(c, combat, pending, spell_slot_level=3)
    receipt = await react(client, s, headers, ai_choice)
    assert receipt['phase'] == 'casting'
    different = await client.post(f'/game/combat/{s.id}/reaction', headers=headers, json=choice(c, combat, pending, 'decline'))
    assert different.status_code == 409
    await reload(db_session, c)
    assert c.spell_slots == {'3rd': 1, '4th': 1}


@pytest.mark.parametrize('invalid', ['policy_never', 'unprepared', 'no_slots', 'moved', 'lost_hold'])
async def test_changed_conditions_decline_without_new_reaction_cost(client, db_session, fighter_battle, invalid):
    s, c, combat, headers = await setup(db_session, fighter_battle)
    original, first = await start(client, s, c, headers)
    await reload(db_session, s, c, combat)
    if invalid == 'policy_never': c.class_resources = {'counterspell_policy': 'never'}
    if invalid == 'unprepared':
        c.prepared_spells = []
        c.class_resources = {**(c.class_resources or {}), PREPARED_SPELLS_CONFIRMED: True}
    if invalid == 'no_slots': c.spell_slots = {'3rd': 0, '4th': 0}
    if invalid == 'moved': combat.entity_positions = {**combat.entity_positions, 'target': {'x': 90, 'y': 90}}
    if invalid == 'lost_hold': c.concentration = None
    slots = deepcopy(c.spell_slots)
    await db_session.commit()
    await control(client, s, c, headers)
    await reload(db_session, s, c, combat)
    assert c.spell_slots == slots and not get_turn_state(combat, c.id).get('reaction_used')
    assert not get_turn_state(combat, c.id).get('pending_spell_reaction')
    row = read_gameplay_state(s).adjudication.long_castings[first['casting_id']]
    assert row.counter_window is None and row.credited_rounds == 1
    assert not broken(c)[0].get('repaired')
    assert (await post(client, s, headers, 'start', original))['awaiting_reaction'] is False


async def test_same_ai_command_recovers_old_pending_ai_save_without_a_fake_control_change(client, db_session, fighter_battle):
    s, c, combat, headers = await setup(db_session, fighter_battle)
    _, first = await start(client, s, c, headers)
    await reload(db_session, s, c, combat)
    set_character_control(s, c, user_id=None)
    combat.turn_order = [{**entry, **({'is_player': False} if entry['character_id'] == c.id else {})} for entry in combat.turn_order]
    await db_session.commit()
    before = await view(client, s, c, headers)
    assert before['casting']['awaiting_reaction']  # Read never runs AI.
    switched = await control(client, s, c, headers)
    assert switched['combat_revision'] == before['combat_revision'] + 1
    await reload(db_session, s, c)
    assert c.spell_slots['3rd'] == 1
    assert read_gameplay_state(s).adjudication.long_castings[first['casting_id']].counter_window is None
    logs = (await db_session.scalars(select(GameLog).where(GameLog.session_id == s.id))).all()
    assert not any('已切换' in log.content for log in logs)


@pytest.mark.parametrize('fault', ['before_commit', 'after_commit'])
async def test_controller_commit_fault_retries_without_duplicate_resources(client, db_session, fighter_battle, monkeypatch, fault):
    s, c, combat, headers = await setup(db_session, fighter_battle)
    await start(client, s, c, headers)
    commit = AsyncSession.commit
    async def fail(instance):
        if fault == 'after_commit': await commit(instance)
        raise RuntimeError('injected control commit failure')
    with monkeypatch.context() as patch:
        patch.setattr(AsyncSession, 'commit', fail)
        with pytest.raises(RuntimeError, match='injected'):
            await control(client, s, c, headers)
    results = await asyncio.gather(control(client, s, c, headers), control(client, s, c, headers))
    assert results[0] == results[1]
    await reload(db_session, s, c, combat)
    assert controller_for(s, c).kind == 'ai' and c.spell_slots == {'3rd': 1, '4th': 1}
    assert s.session_revision == 2 and s.combat_revision == 2
    logs = (await db_session.scalars(select(GameLog).where(GameLog.session_id == s.id))).all()
    assert len([log for log in logs if '已切换' in log.content]) == 1
    assert len([log for log in logs if (log.dice_result or {}).get('type') == 'long_casting_counterspell']) == 1


async def multiplayer(db, battle, guest):
    s, c, combat, guest_headers = await setup(db, battle)
    host = User(id=str(uuid4()), username='casting-host-'+uuid4().hex[:8], password_hash='unused')
    db.add(host)
    await db.flush()
    s.is_multiplayer, s.host_user_id, s.room_code = True, host.id, 'LC30QA'
    s.game_state = {**s.game_state, 'multiplayer': {'game_started': True, 'current_speaker_user_id': guest.id}}
    db.add_all([SessionMember(session_id=s.id, user_id=host.id, role='host', last_seen_at=datetime.utcnow()),
        SessionMember(session_id=s.id, user_id=guest.id, character_id=c.id, role='player', last_seen_at=datetime.utcnow())])
    await db.commit()
    host_headers = {'Authorization': 'Bearer '+create_token(host.id, host.username)}
    return s, c, combat, guest_headers, host, host_headers


async def test_handoff_on_final_paid_action_completes_exactly_one_repair(client, db_session, fighter_battle):
    from services.long_casting_clock_service import advance_combat_clock
    from tests.integration.test_long_casting_player import body
    s, c, combat, headers = await setup(db_session, fighter_battle)
    s.game_state = {**s.game_state, 'enemies': [{**s.game_state['enemies'][0], 'class_resources': {'counterspell_policy': 'never'}}]}
    await db_session.commit()
    original, first = await start(client, s, c, headers)
    for index in range(2, 11):
        await reload(db_session, s, c, combat)
        combat.round_number = index
        await advance_combat_clock(db_session, s, combat, previous_round=index - 1)
        save_turn_state(combat, c.id, {'action_used': False, 'reaction_used': False})
        if index == 10:
            s.game_state = {**s.game_state, 'enemies': [{**s.game_state['enemies'][0], 'class_resources': {}}]}
        await db_session.commit()
        state = await view(client, s, c, headers)
        final_request = body(c, state, casting_id=first['casting_id'])
        result = await post(client, s, headers, 'continue', final_request)
    assert result['phase'] == 'ready' and result['awaiting_reaction']
    await control(client, s, c, headers)
    await reload(db_session, s, c, combat)
    row = read_gameplay_state(s).adjudication.long_castings[first['casting_id']]
    assert row.phase == 'completed' and row.counter_window is None and c.concentration is None
    assert broken(c)[0]['repaired'] and not broken(c)[1]['repaired']
    assert (await post(client, s, headers, 'continue', final_request))['phase'] == 'completed'
    assert (await post(client, s, headers, 'start', original))['phase'] == 'completed'
    assert c.spell_slots == {'3rd': 1, '4th': 1} and world_tick(s) == 9
    logs = (await db_session.scalars(select(GameLog).where(GameLog.session_id == s.id))).all()
    assert len([log for log in logs if (log.dice_result or {}).get('type') == 'mending']) == 1


async def test_automatic_decline_preserves_next_human_choice(client, db_session, fighter_battle):
    from tests.integration.test_mending_targets import companion
    s, c, combat, headers = await setup(db_session, fighter_battle)
    peer = await companion(db_session, s, c)
    peer.char_class, peer.level = 'Wizard', 7
    peer.known_spells = peer.prepared_spells = ['Counterspell']
    peer.spell_slots = {'3rd': 1}
    s.game_state = {**s.game_state, 'companion_ids': [peer.id]}
    set_character_control(s, peer, user_id=s.user_id)
    combat.entity_positions = {**combat.entity_positions, peer.id: {'x': 5, 'y': 6}}
    combat.turn_order = [*combat.turn_order, {'character_id': peer.id, 'name': peer.name, 'is_player': True}]
    c.class_resources = {'counterspell_policy': 'never'}
    await db_session.commit()
    _, first = await start(client, s, c, headers)
    await control(client, s, c, headers)
    await reload(db_session, s, c, peer, combat)
    window = read_gameplay_state(s).adjudication.long_castings[first['casting_id']].counter_window
    assert window and window.reactor_id == peer.id and c.spell_slots['3rd'] == 2
    assert not get_turn_state(combat, c.id).get('pending_spell_reaction')
    saved = await prompt(client, s, peer, headers)
    response = await react(client, s, headers, choice(peer, combat, saved))
    assert response['phase'] == 'casting' and not response['awaiting_reaction']
    await reload(db_session, peer)
    assert peer.spell_slots['3rd'] == 0


async def test_other_player_cannot_force_a_pending_human_choice_to_ai(client, db_session, fighter_battle, sample_user):
    s, c, combat, headers, _, host_headers = await multiplayer(db_session, fighter_battle, sample_user)
    _, first = await start(client, s, c, headers)
    response = await client.post(url(s, c), headers=host_headers, json={'kind': 'ai'})
    assert response.status_code == 403
    await reload(db_session, s, c)
    assert controller_for(s, c).kind == 'human' and c.spell_slots['3rd'] == 2
    assert read_gameplay_state(s).adjudication.long_castings[first['casting_id']].counter_window is not None


async def test_removed_party_reactor_is_declined_without_spending_on_control_change(client, db_session, fighter_battle):
    from tests.integration.test_mending_targets import companion
    s, c, combat, headers = await setup(db_session, fighter_battle, defend=False)
    peer = await companion(db_session, s, c)
    peer.char_class, peer.level = 'Wizard', 7
    peer.known_spells = peer.prepared_spells = ['Counterspell']
    peer.spell_slots = {'3rd': 1}
    s.game_state = {**s.game_state, 'companion_ids': [peer.id]}
    set_character_control(s, peer, user_id=s.user_id)
    combat.entity_positions = {**combat.entity_positions, peer.id: {'x': 5, 'y': 6}}
    combat.turn_order = [*combat.turn_order, {'character_id': peer.id, 'name': peer.name, 'is_player': True}]
    await db_session.commit()
    _, first = await start(client, s, c, headers)
    await reload(db_session, s, c, combat)
    assert read_gameplay_state(s).adjudication.long_castings[first['casting_id']].counter_window.reactor_id == peer.id
    s.game_state = {**s.game_state, 'companion_ids': []}
    set_character_control(s, peer, user_id=None)
    await db_session.commit()
    await control(client, s, c, headers)
    await reload(db_session, s, peer, combat)
    assert peer.spell_slots == {'3rd': 1} and not get_turn_state(combat, peer.id).get('reaction_used')
    row = read_gameplay_state(s).adjudication.long_castings[first['casting_id']]
    assert row.phase == 'interrupted' and row.counter_window is None


async def test_failure_after_spending_rolls_back_control_and_spell_resources(client, db_session, fighter_battle, monkeypatch):
    import services.long_casting_counterspell_service as counter
    s, c, combat, headers = await setup(db_session, fighter_battle)
    _, first = await start(client, s, c, headers)
    spend = counter._spend
    def fail(*args, **kwargs):
        spend(*args, **kwargs)
        raise RuntimeError('injected after reaction spend')
    with monkeypatch.context() as patch:
        patch.setattr(counter, '_spend', fail)
        with pytest.raises(RuntimeError, match='injected after'):
            await control(client, s, c, headers)
    await reload(db_session, s, c, combat)
    assert controller_for(s, c).kind == 'human' and c.spell_slots == {'3rd': 2, '4th': 1}
    assert not get_turn_state(combat, c.id).get('reaction_used')
    assert read_gameplay_state(s).adjudication.long_castings[first['casting_id']].counter_window is not None
    await control(client, s, c, headers)
    await reload(db_session, c)
    assert c.spell_slots['3rd'] == 1


async def test_formal_leave_then_claim_restores_cast_for_new_player(client, db_session, fighter_battle, sample_user):
    s, c, combat, guest_headers, host, host_headers = await multiplayer(db_session, fighter_battle, sample_user)
    original, first = await start(client, s, c, guest_headers)
    private = await client.get(f'/game/sessions/{s.id}/casting/{c.id}', headers=host_headers)
    assert private.status_code == 403
    left = await client.post(f'/game/rooms/{s.id}/leave', headers=guest_headers)
    assert left.status_code == 200, left.text
    denied = await client.post(f'/game/sessions/{s.id}/casting/start', headers=guest_headers, json=original)
    assert denied.status_code == 403
    claimed = await client.post(f'/game/rooms/{s.id}/claim-character', headers=host_headers, json={'character_id': c.id})
    assert claimed.status_code == 200, claimed.text
    current = await view(client, s, c, host_headers)
    assert current['casting']['casting_id'] == first['casting_id'] and not current['casting']['awaiting_reaction']
    assert (await post(client, s, host_headers, 'start', original))['credited_rounds'] == 1
    await post(client, s, host_headers, 'cancel', {'request_id': str(uuid4()), 'character_id': c.id, 'casting_id': first['casting_id']})
    await reload(db_session, s, c, combat)
    assert controller_for(s, c).user_id == host.id and c.spell_slots == {'3rd': 1, '4th': 1}
    assert get_turn_state(combat, c.id)['action_used'] and world_tick(s) == 0
