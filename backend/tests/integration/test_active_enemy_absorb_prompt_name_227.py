"""Active NPC Absorb Elements identifies its caster only in the owned reaction prompt."""

import json
import os
from uuid import uuid4

import pytest

from api.auth import create_token
from api.combat.schemas import ReactionRequest, SpellConfirmRequest
from models import User
from services.combat_death_save_service import turn_token
from services.combat_reaction_command_service import reaction_command_payload
from services.instant_counterspell_service import windows
from tests.integration.test_c207_control_presence import engine  # noqa: F401
from tests.integration.test_counterspell_check_210 import origin
from tests.integration.test_enemy_absorb_direct_or_ray_218 import authentic_absorber, upload_env  # noqa: F401
from tests.integration.test_enemy_spell_shield_counters_188 import saved
from tests.integration.test_long_casting_counterspell import choice
from tests.integration.test_ready_enemy_weapon_shield_counters_189 import capture, request
from tests.integration.test_ready_missiles_mixed_shields_real_asgi_195 import peers
from tests.integration.test_weapon_shield_counterspell_186 import recorded_dice  # noqa: F401


pytestmark = pytest.mark.integration
FIRE_BOLT_DICE = [(20, 10), (10, 3), (10, 5)]


def combat_update(stream):
    return [
        event for frame in stream if frame['type'] == 'websocket.send'
        and (event := json.loads(frame['text'])).get('type') == 'combat_update'
    ][-1]


@pytest.mark.parametrize('decision', ['counterspell', 'decline'])
async def test_active_absorb_prompt_names_actual_enemy_for_eligible_guest(
        client, app, engine, monkeypatch, db_session, authentic_absorber, decision):
    if evidence := os.environ.get('C227_EVIDENCE_DIR'):
        monkeypatch.setenv('C189_EVIDENCE_DIR', evidence)
    session, combat, caster, reactor, enemy_id, host, guest, queue_dice, rolls = authentic_absorber
    stranger = User(id=str(uuid4()), username=f'absorb-stranger-{uuid4().hex[:8]}', password_hash='unused')
    db_session.add(stranger)
    await db_session.commit()
    outsider = {'Authorization': f'Bearer {create_token(stranger.id, stranger.username)}'}
    url = f'/game/combat/{session.id}'

    async def native(label, endpoint='', payload=None, *, headers=host, status=200):
        return await request(client, f'absorb-name-{decision}-{label}', url + endpoint, headers, payload, status=status)

    queue_dice(d20=[10], damage=[3, 5])
    rolls.clear()
    proposal = {'caster_id': caster.id, 'target_ids': [enemy_id], 'spell_name': 'Fire Bolt',
        'spell_level': 0, 'combat_id': combat.id, 'expected_turn_token': turn_token(combat),
        'request_id': str(uuid4())}
    opening = await native('original-roll', '/spell-roll', proposal)
    assert not rolls
    confirm = {'pending_spell_id': opening['pending_spell_id']}
    tokens = [headers['Authorization'].removeprefix('Bearer ') for headers in (host, guest)]

    async with peers(app, engine, monkeypatch, session.id, tokens) as sockets:
        offsets = [len(peer.messages) for peer in sockets]
        waiting = await native('original-confirm', '/spell-confirm', confirm)
        assert waiting['pending_counterspell'] and waiting['reaction_prompt'] is None
        assert rolls == FIRE_BOLT_DICE
        for peer in sockets:
            await peer.ping()
        streams = [peer.messages[offset:] for peer, offset in zip(sockets, offsets)]
        capture(f'absorb-name-{decision}-actual-asgi', streams)
        host_event, guest_event = map(combat_update, streams)
        assert host_event['event_id'] == guest_event['event_id']
        assert host_event['combat_revision'] == guest_event['combat_revision']
        assert host_event['reaction_prompt'] is None

    paid = await saved(db_session, session, combat, caster, reactor)
    enemy = paid['enemies'][enemy_id]
    assert enemy['hp_current'] == 100 and enemy['spell_slots'] == {'1st': 1}
    assert paid['turn_states'][enemy_id]['reaction_used']
    assert paid['operator_slots'] == {'3rd': 1}
    (window,) = windows(session).values()
    assert window.caster_id == enemy_id and window.stack[-1].caster_id == enemy_id
    assert window.cast_state['actor_name'] == enemy['name'] == 'Elemental guardian'
    assert window.pending_snapshot['attack_roll']['d20'] == 10
    assert window.pending_snapshot['single_damage']['raw_damage'] == 8

    parent_key = f"spell-confirm:{confirm['pending_spell_id']}"
    assert window.cast_state['origin']['receipt_key'] == parent_key
    confirm_payload = SpellConfirmRequest(**confirm).model_dump(
        exclude={'damage_values', 'bardic_inspiration_roll'})
    parent_fingerprint = origin(session, combat, parent_key, caster.id, confirm_payload)
    host_board = await native('host-board')
    guest_board = await native('guest-board', headers=guest)
    await native('outsider-board-denied', headers=outsider, status=403)
    board_prompt = guest_board['turn_states'][reactor.id]['pending_spell_reaction']
    event_prompt = guest_event['reaction_prompt']
    for prompt in (board_prompt, event_prompt):
        assert prompt['caster_id'] == enemy_id and prompt['reactor_character_id'] == reactor.id
        assert prompt['spell_name'] in {'Absorb Elements', '吸收元素'} and prompt['spell_level'] == 1
        assert [option['spell_slot_level'] for option in prompt['options']] == [3]
    assert board_prompt['pending_reaction_id'] == event_prompt['pending_reaction_id'] == window.reaction_id
    assert not host_board['turn_states'].get(reactor.id, {}).get('pending_spell_reaction')
    assert window.reaction_id not in json.dumps([waiting, host_board, host_event])
    assert all(key not in json.dumps(streams) for key in ('pending_snapshot', 'cast_state', 'enemy_absorb_effect'))
    assert await native('exact-waiting-confirm', '/spell-confirm', confirm) == waiting
    countered = decision == 'counterspell'
    command = choice(reactor, combat, board_prompt, decision, **({'spell_slot_level': 3} if countered else {}))
    await native('wrong-operator', '/reaction', command, status=403)
    await native('outsider-reaction-denied', '/reaction', command, headers=outsider, status=403)
    await native('wrong-caster-id', '/reaction', {**command, 'target_id': caster.id}, headers=guest, status=409)
    assert await saved(db_session, session, combat, caster, reactor) == paid and rolls == FIRE_BOLT_DICE

    child = await native('actual-guest-choice', '/reaction', command, headers=guest)
    terminal = await native('original-terminal-confirm', '/spell-confirm', confirm)
    damage = 8 if countered else 4
    assert not child.get('pending_counterspell') and not terminal.get('pending_counterspell')
    assert child['damage'] == terminal['damage'] == damage
    (effect,) = terminal['dice_result']['enemy_absorptions']
    assert effect == child['reaction_effect']
    assert effect['reactor_id'] == enemy_id and effect['counterspelled'] is countered
    assert terminal['dice_result']['attack']['d20'] == 10
    assert terminal['dice_result']['dice']['base_roll']['rolls'] == [3, 5]
    settled = await saved(db_session, session, combat, caster, reactor)
    enemy = settled['enemies'][enemy_id]
    assert enemy['hp_current'] == 100 - damage and enemy['spell_slots'] == {'1st': 1}
    assert ('fire_resistance' in enemy['conditions']) is (not countered)
    assert settled['operator_slots'] == {'3rd': int(not countered)}
    assert settled['caster_slots'] == paid['caster_slots'] == {'2nd': 2}
    assert not windows(session)
    child_key = f"reaction:{command['pending_reaction_id']}"
    child_fingerprint = origin(session, combat, child_key, reactor.id,
                               reaction_command_payload(ReactionRequest(**command)))
    for retry in (1, 2):
        assert await native(f'exact-terminal-parent-{retry}', '/spell-confirm', confirm) == terminal
        assert await native(f'exact-terminal-child-{retry}', '/reaction', command, headers=guest) == child
    assert await native('exact-historical-proposal', '/spell-roll', proposal) == opening
    assert await saved(db_session, session, combat, caster, reactor) == settled and rolls == FIRE_BOLT_DICE
    capture(f'absorb-name-{decision}-observed', {
        'npc_name': enemy['name'], 'npc_id': enemy_id, 'guest_id': reactor.id,
        'guest_get_context': board_prompt['context'], 'guest_ws_context': event_prompt['context'],
        'host_ws_prompt': host_event['reaction_prompt'], 'dice': rolls, 'damage': damage,
        'npc_final_hp': enemy['hp_current'], 'npc_final_slots': enemy['spell_slots'],
        'guest_final_slots': settled['operator_slots'], 'confirm_fingerprint': parent_fingerprint,
        'choice_fingerprint': child_fingerprint,
    })

    expected = f"{enemy['name']}正在施放{board_prompt['spell_name']}"
    assert board_prompt['context'].startswith(expected)
    assert event_prompt['context'].startswith(expected)
