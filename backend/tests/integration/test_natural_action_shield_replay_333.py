"""Combat text receipts follow the original attack through Shield."""

from datetime import datetime, timezone
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest

from api.auth import create_token
from models import SessionMember, User
from services.character_control_service import set_character_control
from services.gameplay_domain import read_gameplay_state
from tests.integration.test_active_hit_confirmation import hit_battle  # noqa: F401
from tests.integration.test_active_protection import (
    active_battle, incoming_battle, protection_battle,  # noqa: F401
)
from tests.integration.test_enemy_shield_187 import add_countercasters, configure_enemy, snapshot
from tests.integration.test_weapon_shield_counterspell_186 import recorded_dice  # noqa: F401


pytestmark = pytest.mark.integration


@pytest.mark.parametrize('mode', ['guest-shield', 'npc-shield', 'npc-shield-countered'])
async def test_text_attack_receipt_follows_shield_without_reexecuting_the_declaration(
        client, db_session, hit_battle, sample_user, recorded_dice, monkeypatch, mode):
    session, guard, combat, host_headers, ward, actor, origin = hit_battle
    guard.fighting_style = 'Defense'
    npc = mode != 'guest-shield'
    counter = mode == 'npc-shield-countered'
    if npc:
        target_id = await configure_enemy(db_session, hit_battle, 'block')
        await add_countercasters(db_session, hit_battle, nest=False)
    else:
        target_id = ward.id
        ward.char_class, ward.level = 'Wizard', 5
        ward.known_spells = ward.prepared_spells = ['Shield']
        ward.spell_slots = {'1st': 1}

    guest = User(id=str(uuid4()), username=f'text-shield-{uuid4().hex[:10]}', password_hash='unused')
    db_session.add(guest)
    await db_session.flush()
    session.is_multiplayer, session.host_user_id = True, sample_user.id
    ward.user_id, ward.is_player = guest.id, True
    set_character_control(session, ward, user_id=guest.id)
    db_session.add_all([
        SessionMember(session_id=session.id, user_id=sample_user.id, character_id=guard.id,
            role='host', last_seen_at=datetime.now(timezone.utc)),
        SessionMember(session_id=session.id, user_id=guest.id, character_id=ward.id,
            role='player', last_seen_at=datetime.now(timezone.utc)),
    ])
    await db_session.commit()
    guest_headers = {'Authorization': f'Bearer {create_token(guest.id, guest.username)}'}

    parser = AsyncMock(return_value={'actions': [{'type': 'attack', 'target_id': target_id}, {'type': 'dodge'}]})
    monkeypatch.setattr('services.action_parser.parse_combat_action', parser)
    monkeypatch.setattr('services.input_guard.classify_player_input',
        AsyncMock(return_value={'verdict': 'allowed'}))
    set_dice, rolls = recorded_dice
    set_dice(d20=[10], damage=[3])
    text = {'session_id': session.id, 'character_id': actor.id, 'combat_id': combat.id,
        'expected_turn_token': origin['expected_turn_token'], 'idempotency_key': str(uuid4()),
        'action_text': 'Attack and then dodge.'}
    url = f'/game/combat/{session.id}'
    first = await client.post('/game/action', headers=host_headers, json=text)
    assert first.status_code == 200, first.text
    waiting = first.json()
    assert waiting['awaiting_resolution']
    original_die, = waiting['dice_display']
    assert original_die['raw'] == 10 and original_die['outcome'] == '命中'
    assert rolls == [(20, 10)]
    assert (await client.post('/game/action', headers=host_headers, json=text)).json() == waiting

    board = (await client.get(url, headers=guest_headers)).json()
    key = 'pending_spell_reaction' if npc else 'pending_attack_reaction'
    prompt = board['turn_states'][ward.id][key]
    host_board = (await client.get(url, headers=host_headers)).json()
    assert not host_board['turn_states'].get(ward.id, {}).get(key)
    reaction = {'character_id': ward.id, 'combat_id': combat.id, 'pending_reaction_id': prompt['pending_reaction_id'],
        'target_id': target_id if npc else actor.id,
        'reaction_type': 'counterspell' if counter else 'decline' if npc else 'shield'}
    if counter:
        reaction['spell_slot_level'] = 3
    elif not npc:
        reaction['spell_slot_level'] = 1
    wrong = await client.post(url + '/reaction', headers=host_headers, json=reaction)
    assert wrong.status_code == 403, wrong.text
    done = await client.post(url + '/reaction', headers=guest_headers, json=reaction)
    assert done.status_code == 200, done.text
    if counter:
        attack_id = waiting['combat_update']['turn_states'][actor.id]['pending_attack']['pending_attack_id']
        resumed = await client.post('/game/action', headers=host_headers, json=text)
        assert resumed.status_code == 200, resumed.text
        assert resumed.json()['awaiting_resolution']
        pending_roll = resumed.json()['combat_update']['turn_states'][actor.id]['pending_attack']
        assert pending_roll['pending_attack_id'] == attack_id and not pending_roll.get('pending_defense')
        assert rolls == [(20, 10)]
        damage = await client.post(url + '/damage-roll', headers=host_headers, json={'pending_attack_id': attack_id})
        assert damage.status_code == 200 and damage.json()['total_damage'] == 6, damage.text

    settled = await snapshot(db_session, session, combat, actor, ward)
    assert not read_gameplay_state(session).adjudication.instant_counter_windows
    assert not settled['turn_states'][actor.id].get('pending_attack')
    assert not settled['turn_states'][actor.id].get('dodging')
    if npc:
        defender = next(row for row in session.game_state['enemies'] if row['id'] == target_id)
        assert defender['hp_current'] == (94 if counter else 100)
        assert defender['spell_slots'] == {'1st': 0}
        assert ('shield_spell' in defender['conditions']) is not counter
        assert ward.spell_slots == {'3rd': int(not counter)}
    else:
        assert ward.hp_current == 30 and ward.spell_slots == {'1st': 0}
        assert 'shield_spell' in ward.conditions
    assert settled['turn_states'][actor.id]['attacks_made'] == 1

    replay = await client.post('/game/action', headers=host_headers, json=text)
    assert replay.status_code == 200, replay.text
    result = replay.json()
    assert parser.await_count == 1 and rolls == ([(20, 10), (8, 3)] if counter else [(20, 10)])
    assert not result['combat_update']['turn_states'][actor.id].get('pending_attack')
    assert (await client.post('/game/action', headers=host_headers, json=text)).json() == result
    assert (await client.post(url + '/reaction', headers=guest_headers, json=reaction)).json() == done.json()
    assert await snapshot(db_session, session, combat, actor, ward) == settled
    die, *damage_rows = result['dice_display']
    assert (result['awaiting_resolution'], die['raw'], die['against'], die['outcome']) == (
        False, 10, 'AC 15' if counter else 'AC 20' if npc else 'AC 19', '命中' if counter else '未命中')
    assert [row['total'] for row in damage_rows] == ([6] if counter else [])
    assert not result['combat_update']['reaction_pending']
    assert result['combat_update']['combat_revision'] == waiting['combat_update']['combat_revision']
    assert 'combat_attack_receipt' not in first.text and 'combat_attack_receipt' not in replay.text
    foreign = await client.post('/game/action', headers=guest_headers, json=text)
    assert foreign.status_code == 409, foreign.text

    if mode == 'npc-shield':
        from services.long_casting_clock_service import finish_combat_clock

        await finish_combat_clock(db_session, session, combat)
        await db_session.delete(combat)
        await db_session.commit()
        closed_replay = await client.post('/game/action', headers=host_headers, json=text)
        assert closed_replay.status_code == 200 and closed_replay.json() == result, closed_replay.text
    elif not npc:
        set_character_control(session, actor, user_id=guest.id)
        await db_session.commit()
        former_owner = await client.post('/game/action', headers=host_headers, json=text)
        assert former_owner.status_code == 403, former_owner.text
    assert parser.await_count == 1
