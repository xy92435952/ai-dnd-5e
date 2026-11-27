"""A paid enemy Absorb Elements pauses one Fire Bolt for an authorized Counterspell."""
import os
from uuid import uuid4

import pytest

from api.auth import create_token
from api.combat.schemas import ReactionRequest, SpellConfirmRequest
from models import User
from services.combat_reaction_command_service import reaction_command_payload
from services.gameplay_domain import read_gameplay_state, write_gameplay_state
from tests.integration.test_authoritative_combat_spells import spell_battle  # noqa: F401
from tests.integration.test_counterspell_check_210 import origin
from tests.integration.test_enemy_spell_shield_counters_188 import configure_casters, saved
from tests.integration.test_long_casting_counterspell import choice
from tests.integration.test_ready_enemy_weapon_shield_counters_189 import capture, request
from tests.integration.test_weapon_shield_counterspell_186 import recorded_dice  # noqa: F401


pytestmark = pytest.mark.integration


@pytest.mark.parametrize('mode', ['decline', 'counterspell'])
async def test_original_caster_can_answer_enemy_absorb_after_rolls_before_damage(
        client, db_session, spell_battle, recorded_dice, monkeypatch, mode):
    if directory := os.environ.get('C218_EVIDENCE_DIR'):
        monkeypatch.setenv('C189_EVIDENCE_DIR', directory)
    session, caster, combat, headers, proposal = spell_battle
    operator, (enemy_id,) = await configure_casters(db_session, spell_battle, missile=False)
    assert operator.id == caster.id
    (enemy,) = session.game_state['enemies']
    enemy = {
        **enemy,
        'known_spells': ['Absorb Elements'],
        'prepared_spells': ['Absorb Elements'],
        'spell_slots': {'1st': 1, '3rd': 1},
    }
    session.game_state = {**session.game_state, 'enemies': [enemy]}
    outsider = User(id=str(uuid4()), username=f'c218-{uuid4().hex[:10]}', password_hash='unused')
    db_session.add(outsider)
    await db_session.commit()
    outsider_headers = {'Authorization': f'Bearer {create_token(outsider.id, outsider.username)}'}
    rng, rolls = recorded_dice
    rng(d20=[10], damage=[3, 3])
    label = f'fire-absorb-{mode}'
    url = f'/game/combat/{session.id}'

    async def native(name, route='', body=None, *, identity=headers, status=200):
        result = await request(client, f'{label}-{name}', url + route, identity, body, status=status)
        if status == 200:
            assert 'pending_enemy_spell_absorb' not in str(result)
        return result

    declared = await native('original-proposal', '/spell-roll', proposal)
    assert not rolls
    confirm = {'pending_spell_id': declared['pending_spell_id']}
    waiting = await native('original-confirm', '/spell-confirm', confirm)
    paused = await saved(db_session, session, combat, caster, operator)
    raw_enemy = paused['enemies'][enemy_id]
    expected_rolls = [(20, 10), (10, 3), (10, 3)]
    assert rolls == expected_rolls
    confirm_key = f"spell-confirm:{confirm['pending_spell_id']}"
    confirm_payload = SpellConfirmRequest(**confirm).model_dump(exclude={'damage_values', 'bardic_inspiration_roll'})
    fingerprint = origin(session, combat, confirm_key, caster.id, confirm_payload)
    capture(f'{label}-observed-opening', {
        'hp': raw_enemy['hp_current'],
        'slots': raw_enemy['spell_slots'],
        'caster_slots': paused['caster_slots'],
        'dice': list(rolls),
        'pending_counterspell': bool(waiting.get('pending_counterspell')),
        'confirm_fingerprint': fingerprint,
    })
    assert await native('exact-opening-replay', '/spell-confirm', confirm) == waiting
    assert await saved(db_session, session, combat, caster, operator) == paused and rolls == expected_rolls
    assert waiting.get('pending_counterspell') and waiting['pending_save'] and waiting['pending_defense'], waiting
    assert (waiting.get('damage') or 0) == 0
    assert raw_enemy['hp_current'] == 100 and raw_enemy['spell_slots'] == {'1st': 0, '3rd': 1}
    assert paused['turn_states'][enemy_id]['reaction_used']
    caster_turn = paused['turn_states'][caster.id]
    assert caster_turn['action_used'] and not caster_turn['reaction_used']
    assert paused['caster_slots'] == {'1st': 3, '3rd': 1}
    assert 'fire_resistance' not in raw_enemy['conditions']

    (window,) = read_gameplay_state(session).adjudication.instant_counter_windows.values()
    assert [(frame.caster_id, frame.side, frame.spell_level) for frame in window.stack] == [(enemy_id, 'enemy', 1)]
    assert window.cast_state['origin']['receipt_key'] == confirm_key
    recorded_attack = window.pending_snapshot['attack_roll']
    assert (recorded_attack['d20'], recorded_attack['attack_total'], recorded_attack['target_ac']) == (10, 16, 15)
    assert recorded_attack['hit'] and window.pending_snapshot['single_damage']['rolled']
    assert not window.pending_snapshot['single_damage'].get('application')

    board = await native('authorized-board')
    prompt = board['turn_states'][caster.id]['pending_spell_reaction']
    assert waiting['reaction_prompt'] == prompt
    assert prompt['trigger'] == 'spell_cast' and prompt['caster_id'] == enemy_id
    assert prompt['spell_name'] in {'吸收元素', 'Absorb Elements'} and prompt['spell_level'] == 1
    assert [row['spell_slot_level'] for row in prompt['options']] == [3]
    attempts = {'spell_slot_level': 3} if mode == 'counterspell' else {}
    command = choice(caster, combat, prompt, mode, **attempts)
    await native('denied-other-player', '/reaction', command, identity=outsider_headers, status=403)
    await native('wrong-original-defender', '/reaction', {**command, 'target_id': str(uuid4())}, status=409)
    if mode == 'counterspell':
        await native('invalid-lower-ring', '/reaction', {**command, 'spell_slot_level': 1}, status=422)
        await native('unavailable-fourth-ring', '/reaction', {**command, 'spell_slot_level': 4}, status=409)
    assert await saved(db_session, session, combat, caster, operator) == paused and rolls == expected_rolls

    if mode == 'counterspell':
        state = read_gameplay_state(session)
        state.adjudication.combat_commands[confirm_key].fingerprint = '0' * 64
        write_gameplay_state(session, state)
        await db_session.commit()
        tampered = await saved(db_session, session, combat, caster, operator)
        await native('changed-original-confirm-receipt', '/reaction', command, status=409)
        assert await saved(db_session, session, combat, caster, operator) == tampered and rolls == expected_rolls
        state = read_gameplay_state(session)
        state.adjudication.combat_commands[confirm_key].fingerprint = fingerprint
        write_gameplay_state(session, state)
        await db_session.commit()

    child = await native('original-child', '/reaction', command)
    terminal = await native('terminal-parent', '/spell-confirm', confirm)
    final = await saved(db_session, session, combat, caster, operator)
    countered = mode == 'counterspell'
    damage = 6 if countered else 3
    effect = terminal['reaction_effect']
    assert child['reaction_effect'] == effect
    assert (effect['type'], effect['source'], effect['reactor_id'], effect['slot_used']) == (
        'absorb_elements', 'enemy_spell', enemy_id, '1st',
    )
    assert effect['counterspelled'] is countered and not effect['cancelled']
    assert effect['original_damage'] == 6 and effect['reduced_damage'] == damage
    assert effect['damage_prevented'] == 6 - damage
    assert terminal['dice_result']['enemy_absorptions'] == [effect]
    assert child['damage'] == terminal['damage'] == damage
    assert all(not result.get('pending_counterspell') and not result.get('pending_save')
               for result in (child, terminal))
    settled_attack = terminal['dice_result']['attack']
    assert settled_attack['d20'] == 10 and settled_attack['attack_total'] == 16 and settled_attack['hit']
    settled_enemy = final['enemies'][enemy_id]
    assert settled_enemy['hp_current'] == 100 - damage
    assert settled_enemy['spell_slots'] == {'1st': 0, '3rd': 1} and final['turn_states'][enemy_id]['reaction_used']
    assert ('fire_resistance' in settled_enemy['conditions']) is not countered
    assert final['caster_slots'] == {'1st': 3, '3rd': int(not countered)}
    assert final['turn_states'][caster.id]['reaction_used'] is countered
    child_key = f"reaction:{command['pending_reaction_id']}"
    child_fp = origin(session, combat, child_key, caster.id, reaction_command_payload(ReactionRequest(**command)))
    assert not read_gameplay_state(session).adjudication.instant_counter_windows
    for index in (1, 2):
        assert await native(f'exact-terminal-parent-{index}', '/spell-confirm', confirm) == terminal
        assert await native(f'exact-terminal-child-{index}', '/reaction', command) == child
    assert await native('exact-terminal-proposal', '/spell-roll', proposal) == declared
    assert await saved(db_session, session, combat, caster, operator) == final and rolls == expected_rolls
    capture(f'{label}-observed-final', {
        'hp': settled_enemy['hp_current'],
        'slots': settled_enemy['spell_slots'],
        'caster_slots': final['caster_slots'],
        'damage': damage,
        'effect': effect,
        'server_rolls': list(rolls),
        'confirm_fingerprint': fingerprint,
        'child_fingerprint': child_fp,
    })
