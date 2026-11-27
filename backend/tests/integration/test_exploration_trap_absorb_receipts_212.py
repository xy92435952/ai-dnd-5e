"""A native trap choice preserves the authored save, damage, action and reaction."""
from copy import deepcopy
from datetime import datetime, timezone
import json
import os
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest

from api.auth import create_token
from models import SessionMember, User
from services.character_control_service import set_character_control
from services.combat_command_service import combat_command_fingerprint
from services.combat_resistance_service import apply_character_damage_resistance
from services.dnd_rules import calc_derived
from services.exploration_counter_context import budget
from services.exploration_reaction_service import pending_exploration_reaction
from services.game_action_idempotency_service import ACTION_IDEMPOTENCY_STATE_KEY, action_payload_fingerprint
from services.gameplay_domain import read_gameplay_state
from services.langgraph_client import langgraph_client
from services.long_casting_clock_service import world_tick
from tests.integration.test_mending_targets import companion, scene
from tests.integration.test_ready_enemy_weapon_shield_counters_189 import capture, request
from tests.integration.test_weapon_shield_counterspell_186 import recorded_dice  # noqa: F401
from tests.integration.test_world_banishment_absorb_164 import public_only as no_other_absorb_internals, saved_state


pytestmark = pytest.mark.integration
ORIGINAL_CHOICE = {'text': 'Inspect the sprung valve', 'kind': 'explore'}
TRAP_PROMPT_PRIVATE = '_exploration_trap_absorb'


async def add_observer(db, session, wizard):
    guest = User(id=str(uuid4()), username=f'trap-212-{uuid4().hex[:8]}', password_hash='unused')
    db.add(guest)
    await db.flush()
    peer = await companion(db, session, wizard)
    peer.user_id, peer.is_player = guest.id, True
    session.is_multiplayer, session.host_user_id = True, session.user_id
    session.game_state = {**session.game_state, 'companion_ids': [peer.id], 'multiplayer': {
        'game_started': True, 'current_speaker_user_id': session.user_id,
        'online_user_ids': [session.user_id, guest.id], 'speak_round': 1,
    }}
    seen = datetime.now(timezone.utc).replace(tzinfo=None)
    db.add_all([
        SessionMember(session_id=session.id, user_id=session.user_id, character_id=wizard.id,
                      role='host', last_seen_at=seen),
        SessionMember(session_id=session.id, user_id=guest.id, character_id=peer.id,
                      role='player', last_seen_at=seen),
    ])
    set_character_control(session, wizard, user_id=session.user_id)
    set_character_control(session, peer, user_id=guest.id)
    return peer, {'Authorization': f'Bearer {create_token(guest.id, guest.username)}'}


def check_public(value):
    no_other_absorb_internals(value)
    assert TRAP_PROMPT_PRIVATE not in str(value)
    assert 'source_action_id' not in value


def action_fingerprint(session, action):
    return action_payload_fingerprint(session_id=session.id, user_id=session.user_id,
        character_id=action['character_id'], action_source='human_input', action_text=action['action_text'])


def action_receipt(session, action):
    return session.game_state[ACTION_IDEMPOTENCY_STATE_KEY][action['idempotency_key']]


async def change_action_fingerprint(db, session, action, fingerprint):
    state = deepcopy(session.game_state)
    state[ACTION_IDEMPOTENCY_STATE_KEY][action['idempotency_key']]['fingerprint'] = fingerprint
    session.game_state = state
    await db.commit()


def check_original_dice(response, wizard_id, save, final_damage):
    save_rows = [row for row in response['dice_display'] if row['kind'] == 'saving_throw']
    damage_rows = [row for row in response['dice_display'] if row['kind'] == 'damage']
    original_save, = save_rows
    original_damage, = damage_rows
    assert original_save['target_id'] == original_damage['target_id'] == wizard_id
    assert original_save['raw'] == save and original_save['dc'] == 15
    assert original_save['success'] is (save == 20)
    assert original_damage['rolls'] == [6] and original_damage['raw'] == 6
    assert original_damage['total'] == final_damage and original_damage['damage_type'] == 'fire'
    assert original_damage['halved'] is (save == 20)


@pytest.mark.parametrize('case,save,final_damage', [
    ('upcast', 1, 3), ('decline', 1, 6), ('saved-half-upcast', 20, 1), ('empty', 1, 6),
    ('innate-fire-resistance', 1, 3), ('immune-fire', 1, 0),
])
async def test_authored_fire_trap_original_action_and_absorption_stay_linked(
        client, db_session, sample_user, sample_session, sample_character, recorded_dice,
        monkeypatch, case, save, final_damage):
    session, wizard = sample_session, sample_character
    if directory := os.environ.get('C212_EVIDENCE_DIR'):
        monkeypatch.setenv('C189_EVIDENCE_DIR', directory)
    label = f'trap-absorb-{case}'
    should_prompt = case not in {'empty', 'immune-fire'}
    accepts = case in {'upcast', 'saved-half-upcast', 'innate-fire-resistance'}
    slots = {'1st': 0, '3rd': 0} if case == 'empty' else {'1st': 2, '3rd': 1}
    wizard.char_class, wizard.subclass, wizard.level = 'Wizard', None, 5
    wizard.ability_scores = {'str': 10, 'dex': 10, 'con': 14, 'int': 16, 'wis': 10, 'cha': 10}
    wizard.derived = {**calc_derived('Wizard', 5, wizard.ability_scores), 'hp_max': 30}
    wizard.hp_current = 30
    wizard.equipment, wizard.class_resources = {}, {}
    wizard.conditions, wizard.condition_durations = [], {}
    wizard.known_spells = wizard.prepared_spells = ['Absorb Elements']
    wizard.spell_slots = slots
    if case == 'innate-fire-resistance':
        wizard.race = 'Tiefling'
        wizard.derived = {**wizard.derived, 'resistances': ['fire']}
        assert apply_character_damage_resistance(wizard, 6, 'fire') == (3, True)
    elif case == 'immune-fire':
        wizard.derived = {**wizard.derived, 'immunities': ['fire']}
        assert apply_character_damage_resistance(wizard, 6, 'fire') == (0, True)
    host = {'Authorization': f'Bearer {create_token(sample_user.id, sample_user.username)}'}
    positions = {wizard.id: {'x': 5, 'y': 5}}
    guest = None
    if case == 'upcast':
        peer, guest = await add_observer(db_session, session, wizard)
        positions[peer.id] = {'x': 6, 'y': 5}
    scene(session, wizard, positions)
    await db_session.commit()
    tick = world_tick(session)
    assert not session.combat_active and wizard.id not in budget(session).used

    trap_id = str(uuid4())
    trap = {'id': trap_id, 'name': 'Furnace valve trap', 'save_ability': 'dex', 'save_dc': 15,
            'half_on_save': save == 20, 'damage_dice': '1d6', 'damage_type': 'fire'}
    dm = AsyncMock(return_value={'success': True, 'result': json.dumps({
        'action_type': 'exploration', 'narrative': 'Turning the stuck furnace valve triggers a trap.',
        'needs_check': {'required': False}, 'state_delta': {'trap_triggers': [{
            'target_id': wizard.id, 'trap': trap}]},
        'player_choices': [ORIGINAL_CHOICE],
    })})
    monkeypatch.setattr(langgraph_client, 'call_dm_agent', dm)
    choose_dice, rolls = recorded_dice
    choose_dice(d20=[save], damage=[6])
    url = f'/game/sessions/{session.id}'
    action = {'session_id': session.id, 'character_id': wizard.id,
        'action_text': 'I carefully turn the closed furnace valve.', 'idempotency_key': str(uuid4())}

    async def native(step, path, body=None, *, auth=host, status=200):
        reply = await request(client, f'{label}-{step}', path, auth, body, status=status)
        if status == 200:
            check_public(reply)
        return reply

    opening = await native('actual-root-action', '/game/action', action)
    waiting_state = await saved_state(db_session, session, wizard)
    replay = await native('same-root-action-initial', '/game/action', action)
    assert replay == opening
    assert await saved_state(db_session, session, wizard) == waiting_state
    dm.assert_awaited_once()
    assert rolls == [(20, save), (6, 6)] and wizard.spell_slots == slots
    assert not session.combat_active and world_tick(session) == tick
    receipt = deepcopy(action_receipt(session, action))
    fingerprint = action_fingerprint(session, action)
    assert receipt['fingerprint'] == fingerprint and receipt['user_id'] == session.user_id
    prompt = opening.get('exploration_reaction_prompt')
    opening_facts = {'hp': wizard.hp_current, 'slots': wizard.spell_slots,
        'dice': list(rolls), 'tick': world_tick(session), 'prompt': prompt,
        'trap': (session.game_state.get('trap_states') or {}).get(trap_id), 'fingerprint': fingerprint}
    capture(f'{label}-opening-observed', opening_facts)

    if should_prompt:
        assert prompt and prompt['type'] == 'absorb_elements', opening_facts
        assert not opening['player_choices'] and wizard.hp_current == 30
        assert opening_facts['trap'] is None and 'absorb_elements' not in wizard.class_resources
        assert prompt['reactor_character_id'] == wizard.id and prompt['target_character_id'] == wizard.id
        levels = {option['spell_slot_level'] for option in prompt['options'] if option['type'] == 'absorb_elements'}
        assert levels == {1, 3}
        expected_before = 3 if save == 20 or case == 'innate-fire-resistance' else 6
        expected_resisted = 3 if case == 'innate-fire-resistance' else expected_before // 2
        assert prompt['damage_before'] == expected_before and prompt['damage_after'] == expected_resisted
        pending = pending_exploration_reaction(session)
        assert pending['id'] == prompt['id']
        origin = pending[TRAP_PROMPT_PRIVATE]
        assert origin['target_id'] == wizard.id and origin['world_tick'] == tick
        assert origin['trap']['id'] == trap_id and origin['prompt_id'] == prompt['id']
        assert origin['source_action_id']
        assert origin['resolution']['save']['d20'] == save
        assert origin['resolution']['damage_roll']['rolls'] == [6]
        assert origin['resolution']['final_damage'] == (3 if save == 20 else 6)
        assert not origin['resolution']['mutates_hp']
        assert origin['fingerprint'] == combat_command_fingerprint({
            key: value for key, value in origin.items() if key != 'fingerprint'})
        assert str(wizard.id) not in budget(session).used
        view = await native('board-while-waiting', url)
        assert view['game_state']['pending_exploration_reaction']['id'] == prompt['id']
        child_path = url + '/exploration-reaction'
        choice = {'prompt_id': prompt['id'], 'character_id': wizard.id,
            'reaction_type': 'absorb_elements' if accepts else 'decline',
            **({'spell_slot_level': 3} if accepts else {})}
        if guest:
            stranger_view = await native('other-player-board-while-waiting', url, auth=guest)
            assert not stranger_view['game_state'].get('pending_exploration_reaction')
            await native('other-player-choice-denied', child_path, choice, auth=guest, status=403)
            await native('stale-prompt-id', child_path, {**choice, 'prompt_id': str(uuid4())}, status=409)
            await native('unavailable-slot', child_path, {**choice, 'spell_slot_level': 2}, status=409)
            await native('changed-root-input', '/game/action',
                         {**action, 'action_text': 'I turn the opposite valve.'}, status=409)
            assert await saved_state(db_session, session, wizard) == waiting_state and rolls == [(20, save), (6, 6)]
            await change_action_fingerprint(db_session, session, action, '0' * 64)
            corrupt = await saved_state(db_session, session, wizard)
            await native('changed-origin-fingerprint', child_path, choice, status=409)
            assert await saved_state(db_session, session, wizard) == corrupt and rolls == [(20, save), (6, 6)]
            await change_action_fingerprint(db_session, session, action, fingerprint)
        child = await native('actual-choice', child_path, choice)
        assert not child.get('exploration_reaction_prompt') and child['target_state']['hp_current'] == 30 - final_damage
        check_original_dice(child, wizard.id, save, final_damage)
        if accepts:
            effect = child['reaction_effect']
            assert effect['slot_level'] == 3 and effect['slot_used'] == '3rd'
            assert effect['damage_type'] == 'fire' and effect['damage_dice'] == '3d6'
            assert effect['reaction_used'] and effect['remaining_slots'] == {'1st': 2, '3rd': 0}
        terminal_state = await saved_state(db_session, session, wizard)
        changed_choice = {**choice, 'spell_slot_level': 1} if accepts else {**choice, 'reaction_type': 'absorb_elements'}
        await native('different-choice-after-completion', child_path, changed_choice, status=409)
        for number in (1, 2):
            assert await native(f'same-terminal-choice-{number}', child_path, choice) == child
    else:
        assert not prompt and wizard.hp_current == 30 - final_damage, opening_facts
        terminal_state = waiting_state

    roots = [await native(f'same-terminal-root-{number}', '/game/action', action) for number in (1, 2)]
    assert roots[0] == roots[1] and not roots[0].get('exploration_reaction_prompt')
    assert roots[0]['narrative'] == opening['narrative']
    assert any(item['text'] == ORIGINAL_CHOICE['text'] for item in roots[0]['player_choices'])
    check_original_dice(roots[0], wizard.id, save, final_damage)
    assert await saved_state(db_session, session, wizard) == terminal_state
    assert not pending_exploration_reaction(session) and world_tick(session) == tick
    assert action_receipt(session, action)['fingerprint'] == fingerprint
    stored = session.game_state['trap_states'][trap_id]
    assert stored['triggered'] and stored['last_target_id'] == wizard.id
    assert stored['last_trigger']['saved'] is (save == 20)
    assert stored['last_trigger']['damage'] == final_damage and stored['last_trigger']['damage_type'] == 'fire'
    assert wizard.hp_current == 30 - final_damage and wizard.spell_slots == (
        {'1st': 2, '3rd': 0} if accepts else slots)
    assert (wizard.id in budget(session).used) is accepts
    if accepts:
        rider = wizard.class_resources['absorb_elements']
        assert rider['slot_level'] == 3 and rider['damage_dice'] == '3d6' and rider['damage_type'] == 'fire'
        assert 'fire_resistance' in wizard.conditions
    else:
        assert 'absorb_elements' not in wizard.class_resources
    if should_prompt:
        receipt = read_gameplay_state(session).adjudication.reactions[choice['prompt_id']]
        assert receipt['character_id'] == wizard.id and receipt['reaction_type'] == choice['reaction_type']
        assert receipt.get('spell_slot_level') == choice.get('spell_slot_level')
    assert rolls == [(20, save), (6, 6)]
    dm.assert_awaited_once()
    capture(f'{label}-terminal-observed', {'hp': wizard.hp_current, 'slots': wizard.spell_slots,
        'rider': wizard.class_resources.get('absorb_elements'), 'trap': stored, 'dice': rolls,
        'reaction_spent': wizard.id in budget(session).used, 'tick': world_tick(session)})
