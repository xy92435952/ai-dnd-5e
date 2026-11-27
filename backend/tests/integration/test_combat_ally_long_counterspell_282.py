"""Native combat long-spell reactions between separate party controllers."""
from datetime import datetime
from uuid import uuid4

import pytest

from api.auth import create_token
from models import SessionMember, User
from services.character_control_service import set_character_control
from services.combat_turn_state_service import get_turn_state
from services.gameplay_domain import read_gameplay_state
from tests.integration.test_fighter_advanced_endpoints import fighter_battle  # noqa: F401
from tests.integration.test_long_casting_counterspell import choice, prompt, react, setup
from tests.integration.test_long_casting_handoff import control
from tests.integration.test_long_casting_player import post, start
from tests.integration.test_mending_executor import broken, world_tick
from tests.integration.test_mending_targets import companion


pytestmark = pytest.mark.integration


async def setup_allied_wizards(db, battle, *, root_prepared=False, companion_ai=False):
    session, caster, combat, host = await setup(db, battle, defend=root_prepared)
    guest = User(id=str(uuid4()), username=f'long-counter-{uuid4().hex[:8]}', password_hash='unused')
    db.add(guest)
    await db.flush()
    peer = await companion(db, session, caster)
    peer.char_class, peer.level = 'Wizard', 7
    peer.known_spells = peer.prepared_spells = ['Counterspell']
    peer.spell_slots = {'3rd': 1, '4th': 1}
    db.add_all([
        SessionMember(session_id=session.id, user_id=session.user_id, character_id=caster.id,
            role='host', last_seen_at=datetime.utcnow()),
        SessionMember(session_id=session.id, user_id=guest.id, character_id=peer.id,
            role='player', last_seen_at=datetime.utcnow()),
    ])
    session.is_multiplayer, session.host_user_id = True, session.user_id
    session.game_state = {**session.game_state, 'companion_ids': [peer.id],
        'enemies': [{**enemy, 'known_spells': [], 'prepared_spells': [], 'spell_slots': {}}
            for enemy in session.game_state['enemies']]}
    set_character_control(session, caster, user_id=session.user_id)
    set_character_control(session, peer, user_id=None if companion_ai else guest.id)
    combat.entity_positions = {**combat.entity_positions, peer.id: {'x': 5, 'y': 6}}
    combat.turn_order = [*combat.turn_order, {'character_id': peer.id, 'name': peer.name,
        'is_player': not companion_ai, 'is_enemy': False}]
    await db.commit()
    guest_headers = {'Authorization': f'Bearer {create_token(guest.id, guest.username)}'}
    return session, caster, peer, combat, host, guest_headers


@pytest.mark.parametrize('reply', ['decline', 'counterspell', 'counter-counterspell', 'handoff'])
async def test_human_ally_reacts_to_combat_mending(client, db_session, fighter_battle, monkeypatch, reply):
    def unexpected_roll(_dice):
        pytest.fail('A third- or fourth-level Counterspell against this cantrip or third-level spell needs no roll')

    monkeypatch.setattr('services.long_casting_counterspell_service.roll_dice', unexpected_roll)
    db = db_session
    session, caster, peer, combat, host, guest = await setup_allied_wizards(
        db, fighter_battle, root_prepared=reply == 'counter-counterspell')
    root_request, opened = await start(client, session, caster, host)
    assert opened['phase'] == 'casting' and opened['credited_rounds'] == 1
    assert opened['awaiting_reaction'], 'Eligible human ally was omitted from the combat Mending window'
    waiting = await prompt(client, session, peer, guest)
    assert waiting['caster_id'] == caster.id and waiting['reactor_character_id'] == peer.id
    assert waiting['spell_name'] == 'Mending' and waiting['spell_level'] == 0
    assert await prompt(client, session, peer, guest) == waiting
    assert [item['spell_slot_level'] for item in waiting['options']] == [3, 4]
    host_board = await client.get(f'/game/combat/{session.id}', headers=host)
    assert host_board.status_code == 200, host_board.text
    turn_states = host_board.json()['turn_states']
    assert not (turn_states.get(peer.id) or {}).get('pending_spell_reaction')
    assert not (turn_states.get(caster.id) or {}).get('pending_spell_reaction')

    await db.refresh(peer)
    await db.refresh(combat)
    assert peer.spell_slots == {'3rd': 1, '4th': 1}
    assert not get_turn_state(combat, peer.id).get('reaction_used')
    hostile_request = choice(peer, combat, waiting, spell_slot_level=4)
    reaction_url = f'/game/combat/{session.id}/reaction'
    denied = await client.post(reaction_url, headers=host, json=hostile_request)
    assert denied.status_code == 403, denied.text
    wrong_target = await client.post(reaction_url, headers=guest, json={**hostile_request, 'target_id': 'target'})
    assert wrong_target.status_code == 409, wrong_target.text
    wrong_caster = await client.post(reaction_url, headers=host,
        json={**hostile_request, 'character_id': caster.id})
    assert wrong_caster.status_code == 409, wrong_caster.text
    assert await post(client, session, host, 'start', root_request) == opened

    paid = reply in {'counterspell', 'counter-counterspell'}
    if reply == 'handoff':
        response = await control(client, session, peer, guest)
        assert response['controller']['kind'] == 'ai'
        assert await control(client, session, peer, guest) == response
        await db.refresh(session)
        await db.refresh(peer)
        await db.refresh(combat)
        saved = read_gameplay_state(session).adjudication.long_castings[opened['casting_id']]
        assert saved.phase == 'casting' and saved.counter_window is None
        assert peer.spell_slots == {'3rd': 1, '4th': 1}
        assert not get_turn_state(combat, peer.id).get('reaction_used')
        await control(client, session, peer, guest, kind='human')
        original_choice = choice(peer, combat, waiting, 'decline')
        resolution = await react(client, session, guest, original_choice)
    else:
        original_choice = hostile_request if paid else choice(peer, combat, waiting, 'decline')
        resolution = await react(client, session, guest, original_choice)
    assert await react(client, session, guest, original_choice) == resolution
    assert resolution['credited_rounds'] == 1
    if reply == 'counter-counterspell':
        assert resolution['phase'] == 'casting' and resolution['awaiting_reaction']
        nested = await prompt(client, session, caster, host)
        assert nested['caster_id'] == peer.id and nested['spell_name'] == 'Counterspell'
        assert nested['spell_level'] == 4
        nested_choice = choice(caster, combat, nested, spell_slot_level=4)
        resolution = await react(client, session, host, nested_choice)
        assert await react(client, session, host, nested_choice) == resolution

    expected = 'interrupted' if reply == 'counterspell' else 'casting'
    assert resolution['phase'] == expected and not resolution['awaiting_reaction']
    recovered = await post(client, session, host, 'start', root_request)
    assert recovered['phase'] == expected and recovered['credited_rounds'] == 1
    assert not recovered['awaiting_reaction']
    assert await post(client, session, host, 'start', root_request) == recovered
    for actor in (session, caster, peer, combat):
        await db.refresh(actor)
    saved = read_gameplay_state(session).adjudication.long_castings[opened['casting_id']]
    assert saved.counter_window is None
    assert peer.spell_slots == {'3rd': 1, '4th': int(not paid)}
    assert bool(get_turn_state(combat, peer.id).get('reaction_used')) == paid
    assert caster.spell_slots == {'3rd': 2, '4th': int(reply != 'counter-counterspell')}
    assert bool(get_turn_state(combat, caster.id).get('reaction_used')) == (reply == 'counter-counterspell')
    assert get_turn_state(combat, caster.id)['action_used']
    assert (caster.concentration is None) == (expected == 'interrupted')
    assert world_tick(session) == 0 and combat.current_turn_index == 0
    assert not broken(caster)[0].get('repaired')


async def test_long_spell_does_not_prompt_its_own_caster_or_a_friendly_ai(client, db_session, fighter_battle):
    session, caster, peer, combat, host, _ = await setup_allied_wizards(
        db_session, fighter_battle, root_prepared=True, companion_ai=True)
    request, casting = await start(client, session, caster, host)
    assert casting['phase'] == 'casting' and casting['credited_rounds'] == 1
    assert not casting['awaiting_reaction']
    assert await post(client, session, host, 'start', request) == casting
    for actor in (session, caster, peer, combat):
        await db_session.refresh(actor)
    for actor in (caster, peer):
        turn = get_turn_state(combat, actor.id)
        assert not turn.get('pending_spell_reaction') and not turn.get('reaction_used')
    assert peer.spell_slots == {'3rd': 1, '4th': 1} and caster.spell_slots == {'3rd': 2, '4th': 1}
