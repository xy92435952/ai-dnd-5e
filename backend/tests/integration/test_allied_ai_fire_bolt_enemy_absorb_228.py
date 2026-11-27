"""Delegated Fire Bolt waits for a real NPC's paid elemental defense."""

import json
import os
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest

from api.auth import create_token
from api.combat.schemas import ReactionRequest
from models import User
from services.ai_counterspell_service import identity
from services.character_control_service import is_ai_controlled
from services.combat_death_save_service import turn_token
from services.combat_reaction_command_service import reaction_command_payload
from services.combat_reaction_service import resolve_counterspell_eligibility
from services.enemy_absorb_elements_service import enemy_absorb_payment_choice
from services.gameplay_domain import read_gameplay_state, write_gameplay_state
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
FIRE_DICE = [(20, 10), (10, 3), (10, 5)]


def latest_combat_update(frames):
    return [
        event for frame in frames if frame['type'] == 'websocket.send'
        and (event := json.loads(frame['text'])).get('type') == 'combat_update'
    ][-1]


@pytest.mark.parametrize('mode', ['decline', 'counterspell', 'exhausted', 'shield-first'])
async def test_native_delegated_fire_bolt_opens_enemy_defense_once(
        client, app, engine, db_session, monkeypatch, authentic_absorber, mode):
    if evidence := os.environ.get('C228_EVIDENCE_DIR'):
        monkeypatch.setenv('C189_EVIDENCE_DIR', evidence)
    session, combat, caster, observer, enemy_id, host, guest, queue_dice, rolls = authentic_absorber
    caster.known_spells, caster.prepared_spells = [], []
    enemy, = session.game_state['enemies']
    if mode == 'exhausted':
        enemy = {**enemy, 'spell_slots': {'1st': 0}}
    if mode == 'shield-first':
        enemy = {**enemy, 'ac': 15, 'derived': {**(enemy.get('derived') or {}), 'ac': 15},
            'known_spells': ['Absorb Elements', 'Shield'], 'prepared_spells': ['Absorb Elements', 'Shield']}
    if mode in {'exhausted', 'shield-first'}:
        session.game_state = {**session.game_state, 'enemies': [enemy]}
    stranger = User(id=str(uuid4()), username=f'delegated-stranger-{uuid4().hex[:8]}', password_hash='unused')
    db_session.add(stranger)
    await db_session.commit()
    outsider = {'Authorization': f'Bearer {create_token(stranger.id, stranger.username)}'}
    url = f'/game/combat/{session.id}'

    async def native(label, endpoint='', payload=None, *, headers=host, status=200):
        return await request(client, f'ai-bolt-{mode}-{label}', url + endpoint, headers, payload, status=status)

    assert not is_ai_controlled(session, caster)
    controller = await request(client, f'ai-bolt-{mode}-original-controller',
        f'/game/sessions/{session.id}/characters/{caster.id}/controller', host,
        {'kind': 'ai', 'policy': 'assist'})
    assert controller['controller']['kind'] == 'ai'
    await db_session.refresh(session)
    assert is_ai_controlled(session, caster) and not is_ai_controlled(session, observer)
    selections = []

    async def choose(messages):
        line = next(line for line in messages[-1].content.splitlines() if line.startswith('本轮候选行动'))
        (selected,) = [row for row in json.loads(line.partition('：')[2])
            if row['action_type'] == 'spell' and row['target_id'] == enemy_id and row['spell_level'] == 0]
        selections.append(selected)
        return SimpleNamespace(content=json.dumps({'option_id': selected['option_id']}))

    planner = AsyncMock(side_effect=choose)
    monkeypatch.setattr('services.ai_combat_agent.get_llm', lambda **_: SimpleNamespace(ainvoke=planner))
    monkeypatch.setattr('api.combat.ai_turn_spell.narrate_action', AsyncMock(return_value=None))
    queue_dice(d20=[10], damage=[3, 5])
    rolls.clear()

    observer_to_caster = resolve_counterspell_eligibility(reactor=observer, caster_id=caster.id, combat=combat)
    observer_to_npc = resolve_counterspell_eligibility(reactor=observer, caster_id=enemy_id, combat=combat)
    assert observer_to_caster['distance_ft'] == 65 and observer_to_caster['reason'] == 'out_of_range'
    assert observer_to_npc['can_counterspell']
    (enemy,) = session.game_state['enemies']
    payment = enemy_absorb_payment_choice(session, combat, enemy, [{'damage_type': 'fire', 'damage': 8}])
    if mode == 'exhausted':
        assert payment is None
    else:
        assert (payment['slot_level'], payment['original_damage'], payment['reduced_damage']) == (1, 8, 4)
    original = {'combat_id': combat.id, 'expected_turn_token': turn_token(combat)}
    tokens = [headers['Authorization'].removeprefix('Bearer ') for headers in (host, guest)]
    async with peers(app, engine, monkeypatch, session.id, tokens) as sockets:
        offsets = [len(peer.messages) for peer in sockets]
        opening = await native('original-ai-turn', '/ai-turn', original)
        for peer in sockets:
            await peer.ping()
        frames = [peer.messages[offset:] for peer, offset in zip(sockets, offsets)]
        capture(f'ai-bolt-{mode}-actual-asgi', frames)

    paid = await saved(db_session, session, combat, caster, observer)
    enemy = paid['enemies'][enemy_id]
    opening_guest = await native('opening-guest-board', headers=guest)
    board_prompt = opening_guest['turn_states'].get(observer.id, {}).get('pending_spell_reaction')
    capture(f'ai-bolt-{mode}-opening-observed', {
        'candidate': selections, 'planner_calls': planner.await_count, 'rolls': rolls, 'payment': payment,
        'defender_hp': enemy['hp_current'], 'defender_slots': enemy['spell_slots'],
        'defender_reaction_used': bool(paid['turn_states'].get(enemy_id, {}).get('reaction_used')),
        'current_turn_index': combat.current_turn_index, 'guest_prompt': board_prompt,
        'counter_pending': opening.get('pending_counterspell'), 'defense_pending': opening.get('pending_defense'),
    })
    assert len(selections) == planner.await_count == 1
    assert opening['actor_id'] == caster.id and paid['turn_states'][caster.id]['action_used']
    assert paid['caster_slots'] == {'2nd': 2} and paid['operator_slots'] == {'3rd': 1}

    defense = mode != 'exhausted'
    absorb = mode in {'decline', 'counterspell'}
    countered = mode == 'counterspell'
    dice = FIRE_DICE if mode != 'shield-first' else [(20, 10)]
    assert rolls == dice
    terminal = opening
    if defense:
        assert opening.get('pending_counterspell') and opening.get('pending_defense')
        assert opening.get('pending_save') and combat.current_turn_index == 0
        assert enemy['hp_current'] == 100 and enemy['spell_slots'] == {'1st': 1}
        assert paid['turn_states'][enemy_id]['reaction_used'] and not opening.get('reaction_prompt')
        assert not (opening.get('damage') or 0)
        (window,) = windows(session).values()
        assert window.caster_id == window.stack[-1].caster_id == enemy_id
        assert window.reactor_id == observer.id and window.turn_token == original['expected_turn_token']
        hit = paid['turn_states'][caster.id]['ai_spell_continuation']['hit_resolution']
        assert hit['attack_roll']['d20'] == 10 and hit['spell_target'] == enemy_id
        if absorb:
            assert hit['single_damage']['raw_damage'] == 8 and not hit['single_damage'].get('application')
        key = identity(combat.id, original['expected_turn_token'])
        fingerprint = origin(session, combat, key, caster.id, original)
        assert window.cast_state['actor_name'] == enemy['name']
        host_event, guest_event = map(latest_combat_update, frames)
        assert host_event['event_id'] == guest_event['event_id']
        assert host_event['combat_revision'] == guest_event['combat_revision']
        assert host_event.get('reaction_prompt') is None
        event_prompt = guest_event['reaction_prompt']
        for prompt in (event_prompt, board_prompt):
            assert prompt['caster_id'] == enemy_id and prompt['reactor_character_id'] == observer.id
            assert prompt['pending_reaction_id'] == window.reaction_id and prompt['spell_level'] == 1
            spell_names = {'Absorb Elements', '吸收元素'} if absorb else {'Shield', '护盾术'}
            assert prompt['spell_name'] in spell_names
            assert [option['spell_slot_level'] for option in prompt['options']] == [3]
            assert prompt['context'].startswith(enemy['name'])
        host_board = await native('host-board')
        assert not host_board['turn_states'].get(observer.id, {}).get('pending_spell_reaction')
        assert window.reaction_id not in json.dumps([host_event, host_board, opening])
        for private in ('cast_state', 'pending_snapshot', 'ai_spell_continuation', 'instant_counter_windows'):
            assert private not in json.dumps(frames)
        for retry in (1, 2):
            assert await native(f'exact-wait-{retry}', '/ai-turn', original) == opening

        command = choice(observer, combat, board_prompt, 'counterspell' if countered else 'decline',
                         **({'spell_slot_level': 3} if countered else {}))
        await native('outsider-get', headers=outsider, status=403)
        await native('outsider-ai-turn', '/ai-turn', original, headers=outsider, status=403)
        await native('outsider-choice', '/reaction', command, headers=outsider, status=403)
        await native('host-cannot-take-private-choice', '/reaction', command, status=403)
        await native('wrong-caster', '/reaction', {**command, 'target_id': caster.id}, headers=guest, status=409)
        assert await saved(db_session, session, combat, caster, observer) == paid and rolls == dice
        if countered:
            state = read_gameplay_state(session)
            state.adjudication.combat_commands[key].fingerprint = '0' * 64
            write_gameplay_state(session, state)
            await db_session.commit()
            tampered = await saved(db_session, session, combat, caster, observer)
            await native('wrong-ai-fingerprint', '/ai-turn', original, status=409)
            await native('wrong-origin-choice', '/reaction', command, headers=guest, status=409)
            assert await saved(db_session, session, combat, caster, observer) == tampered and rolls == dice
            state = read_gameplay_state(session)
            state.adjudication.combat_commands[key].fingerprint = fingerprint
            write_gameplay_state(session, state)
            await db_session.commit()
        child = await native('real-guest-choice', '/reaction', command, headers=guest)
        assert not child.get('pending_defense') and not child.get('pending_counterspell')
        terminal = await native('terminal-original-ai', '/ai-turn', original)

    damage = {'decline': 4, 'counterspell': 8, 'exhausted': 8, 'shield-first': 0}[mode]
    assert not terminal.get('pending_counterspell') and not terminal.get('pending_defense')
    assert terminal['next_turn_index'] == 1 and terminal['actor_id'] == caster.id
    assert terminal['damage'] == damage and rolls == dice
    attack = terminal['dice_result']['attack']
    detail = terminal['dice_result']['dice']
    assert attack['d20'] == 10 and attack['hit'] is (mode != 'shield-first')
    if absorb:
        (effect,) = detail['enemy_absorptions']
        child_effect = dict(child['reaction_effect'])
        assert child_effect.pop('class_resources', {}) == {}
        assert effect == child_effect
        assert effect['type'] == 'absorb_elements' and effect['source'] == 'ai_enemy_spell_absorb'
        assert effect['reactor_id'] == enemy_id
        assert (effect['original_damage'], effect['reduced_damage'], effect['counterspelled']) == (8, damage, countered)
    else:
        assert not detail.get('enemy_absorptions')
    if mode != 'shield-first':
        assert detail['base_roll']['rolls'] == [3, 5]
    else:
        (shield,) = detail['enemy_shields']
        assert shield['caster_id'] == enemy_id and shield['hit_blocked'] and not shield['counterspelled']
        assert not detail.get('base_roll')
    settled = await saved(db_session, session, combat, caster, observer)
    enemy = settled['enemies'][enemy_id]
    assert enemy['hp_current'] == 100 - damage and enemy['spell_slots'] == {'1st': int(defense)}
    assert not {'fire_resistance', 'shield_spell'}.intersection(enemy['conditions'])
    rider = (enemy.get('class_resources') or {}).get('absorb_elements')
    if mode == 'decline':
        assert rider['damage_dice'] == '1d6' and rider['cast_turn_token'] == original['expected_turn_token']
        assert rider['eligible_turn_token'] == turn_token(combat)
    else:
        assert not rider
    assert settled['caster_slots'] == paid['caster_slots'] and settled['operator_slots'] == {'3rd': int(not countered)}
    assert combat.current_turn_index == 1 and not windows(session)
    assert not settled['turn_states'][caster.id].get('ai_spell_continuation')
    if defense:
        child_fingerprint = origin(session, combat, f"reaction:{command['pending_reaction_id']}", observer.id,
                                   reaction_command_payload(ReactionRequest(**command)))
        for retry in (1, 2):
            assert await native(f'exact-terminal-ai-{retry}', '/ai-turn', original) == terminal
            assert await native(f'exact-terminal-child-{retry}', '/reaction', command, headers=guest) == child
        capture(f'ai-bolt-{mode}-origin', {'root': fingerprint, 'child': child_fingerprint})
    assert await saved(db_session, session, combat, caster, observer) == settled
    assert len(selections) == planner.await_count == 1 and rolls == dice
    capture(f'ai-bolt-{mode}-terminal-observed', {'defender_hp': enemy['hp_current'], 'rolls': rolls,
        'defender_slots': enemy['spell_slots'], 'observer_slots': settled['operator_slots'],
        'turn_index': combat.current_turn_index, 'planner_calls': planner.await_count, 'damage': damage})
