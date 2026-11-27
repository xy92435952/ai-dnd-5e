"""Native Ice Storm shares its roll before each target's typed defense."""
from copy import deepcopy
import os

import pytest

from services.combat_banishment_service import begin_banishment, is_banished
from services.gameplay_domain import read_gameplay_state
from tests.integration.test_authoritative_combat_spells import spell_battle  # noqa: F401
from tests.integration.test_spell_hit_shield import shield_battle  # noqa: F401
from tests.integration.test_burning_hands_147_acceptance import burning_battle, dice_spy  # noqa: F401
from tests.integration.test_ice_storm_152_acceptance import ice_battle, assert_public  # noqa: F401
from tests.integration.test_ice_storm_cw_http_152 import two_bards, state  # noqa: F401
from tests.integration.test_enemy_spell_shield_counters_188 import request
from tests.integration.test_long_casting_counterspell import choice


pytestmark = pytest.mark.integration


@pytest.mark.parametrize('answer, npc_damage', [('decline', 10), ('counterspell', 16), ('depart', 0)])
async def test_mixed_area_freezes_saves_and_cutting_words_before_npc_absorb(
        client, db_session, two_bards, combat_server_dice, monkeypatch, answer, npc_damage):
    if directory := os.environ.get('B219_EVIDENCE_DIR'):
        monkeypatch.setenv('C188_EVIDENCE_DIR', directory)
    session, caster, combat, headers, body, ward, bards = two_bards
    caster.known_spells = caster.prepared_spells = [body['spell_name'], 'Counterspell']
    caster.spell_slots = {'3rd': 1, **caster.spell_slots}
    targets = deepcopy(session.game_state['enemies'])
    targets[0].pop('resistances')  # The NPC starts without cold resistance.
    targets[0].update(char_class='Wizard', level=5, known_spells=['Absorb Elements'],
        prepared_spells=['Absorb Elements'], spell_slots={'1st': 1}, concentration='Bless')
    session.game_state = {**session.game_state, 'enemies': targets}
    await db_session.commit()
    combat_server_dice(d20=[20, 1, 11], damage=[4, 4, 3, 3, 3, 3, 4, 2])
    rng = dice_spy(monkeypatch)
    actors = [caster, ward, *bards]
    url = f'/game/combat/{session.id}'

    async def native(label, route='', payload=None):
        result = await request(client, f'mixed-{answer}-{label}', url + route, headers, payload)
        assert_public(result)
        return result

    proposal = await native('prepare', '/spell-roll', body)
    confirm = {'pending_spell_id': proposal['pending_spell_id']}
    initial = await native('confirm', '/spell-confirm', confirm)
    assert initial['pending_save'] and initial['pending_defense'] and not initial.get('pending_counterspell')
    at_cutting_words = await state(db_session, session, combat, actors)
    original = combat.turn_states[caster.id]['pending_spell']['area_sequence']['shared_damage']
    dice = deepcopy(original['dice'])
    assert original['raw'] == 20 and [(row['damage_type'], row['damage'])
        for row in dice['damage_components']] == [('bludgeoning', 8), ('cold', 12)]
    assert at_cutting_words['game_state']['enemies'][0]['spell_slots'] == {'1st': 1}
    assert at_cutting_words['game_state']['enemies'][0]['hp_current'] == ward.hp_current == 100
    assert rng.call_count == 8

    for index, bard in enumerate(bards):
        board = await native(f'bard-{index}-board')
        prompt = board['turn_states'][bard.id]['pending_attack_reaction']
        command = {'character_id': bard.id, 'combat_id': combat.id, 'target_id': caster.id,
            'pending_reaction_id': prompt['pending_reaction_id'], 'reaction_type': 'cutting_words_damage'}
        waiting = await native(f'bard-{index}-choice', '/reaction', command)
        assert waiting['reaction_effect']['cutting_words']['roll'] == [4, 2][index]

    paused = await state(db_session, session, combat, actors)
    npc = paused['game_state']['enemies'][0]
    assert waiting.get('pending_counterspell') and waiting['pending_defense'], waiting
    assert not waiting.get('pending_concentration') and not waiting.get('damage')
    assert ward.hp_current == npc['hp_current'] == 100 and npc['concentration'] == 'Bless'
    assert npc['spell_slots'] == {'1st': 0} and paused['turn_states']['target']['reaction_used']
    assert caster.spell_slots == {'3rd': 1, '4th': 1, '5th': 1}
    assert not any((log.get('dice_result') or {}).get('type') == 'concentration' for log in paused['logs'])
    assert rng.call_count == 10
    window, = read_gameplay_state(session).adjudication.instant_counter_windows.values()
    seq = window.pending_snapshot['area_sequence']
    assert seq['phase'] == 'defenses' and not any(row.get('application') for row in seq['checkpoints'].values())
    assert seq['shared_damage'] == {'raw': 20, 'dice': dice, 'reduction': 4}
    checkpoint = window.pending_snapshot['area_damage']
    assert checkpoint['save_result']['d20'] == 1
    assert [(row['damage_type'], row['damage']) for row in checkpoint['components']] == [
        ('bludgeoning', 4), ('cold', 12)]

    waiting_root = await native('exact-waiting-root', '/spell-confirm', confirm)
    board = await native('caster-board')
    prompt = board['turn_states'][caster.id]['pending_spell_reaction']
    assert waiting_root['reaction_prompt'] == prompt
    if answer == 'depart':
        # Apply a previously concentrated effect through the real Banishment lifecycle.
        caster.concentration = 'Banishment'
        await begin_banishment(db_session, session=session, combat=combat, caster_id=caster.id,
            target_ids=['target'], spell_level=4, cast_id='saved-area-absorb-banishment-219')
        await db_session.commit()
        assert 'target' not in combat.entity_positions and is_banished(session.game_state['enemies'][0])
        assert session.game_state['enemies'][0]['concentration'] is None
    command = choice(caster, combat, prompt, 'decline' if answer == 'depart' else answer,
        **({'spell_slot_level': 3} if answer == 'counterspell' else {}))
    terminal_child = await native('answer', '/reaction', command)
    terminal = await native('exact-root', '/spell-confirm', confirm)
    assert not terminal.get('pending_save') and not terminal.get('pending_defense')
    rows = {row['target_id']: row for row in terminal['target_results']}
    expected_damage = {ward.id: 5}
    if answer != 'depart':
        expected_damage['target'] = npc_damage
        assert rows['target']['save']['d20'] == 1
        assert [(row['damage_type'], row['damage']) for row in rows['target']['damage_components']] == [
            ('bludgeoning', 4), ('cold', npc_damage - 4)]
    assert {key: row['damage'] for key, row in rows.items()} == expected_damage
    assert rows[ward.id]['save']['d20'] == 20
    effect, = terminal['dice_result']['enemy_absorptions']
    assert (effect['damage_type'], effect['original_damage']) == ('cold', 16)
    assert effect['counterspelled'] is (answer == 'counterspell')
    assert effect['cancelled'] is (answer == 'depart')
    if answer != 'depart':
        assert effect['reduced_damage'] == npc_damage
    done = await state(db_session, session, combat, actors)
    final_npc = done['game_state']['enemies'][0]
    assert ward.hp_current == 95 and final_npc['hp_current'] == 100 - npc_damage
    assert final_npc['spell_slots'] == {'1st': 0}
    assert final_npc['concentration'] == (None if answer == 'depart' else 'Bless')
    assert caster.spell_slots == {'3rd': int(answer != 'counterspell'), '4th': 1, '5th': 1}
    checks = [log['dice_result'] for log in done['logs'] if (log['dice_result'] or {}).get('type') == 'concentration']
    if answer == 'depart':
        assert not checks and is_banished(final_npc)
    else:
        check, = checks
        assert check['target_id'] == 'target' and check['d20'] == 11 and check['dc'] == 10 and not check['broke']
    assert not read_gameplay_state(session).adjudication.instant_counter_windows
    calls = [call.args for call in rng.call_args_list]
    expected_d20s = 2 if answer == 'depart' else 3
    assert calls.count((1, 20)) == expected_d20s and calls.count((1, 8)) == 4 and calls.count((1, 6)) == 4
    assert len(calls) == 8 + expected_d20s
    assert await native('exact-child-again', '/reaction', command) == terminal_child
    assert await native('exact-root-again', '/spell-confirm', confirm) == terminal
    assert await native('exact-proposal-again', '/spell-roll', body) == proposal
    assert await state(db_session, session, combat, actors) == done
    assert [call.args for call in rng.call_args_list] == calls
