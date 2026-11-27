"""A departed Absorb Elements defender cannot stop another Thunderwave push."""
from copy import deepcopy
import os

import pytest

from services.combat_banishment_service import begin_banishment, is_banished
from services.gameplay_domain import read_gameplay_state
from tests.integration.test_authoritative_combat_spells import spell_battle  # noqa: F401
from tests.integration.test_spell_hit_shield import shield_battle  # noqa: F401
from tests.integration.test_burning_hands_147_acceptance import burning_battle, dice_spy  # noqa: F401
from tests.integration.test_ice_storm_cw_http_152 import state
from tests.integration.test_enemy_spell_shield_counters_188 import request
from tests.integration.test_long_casting_counterspell import choice
from tests.integration.test_thunderwave_148_acceptance import thunder_battle, assert_public  # noqa: F401


@pytest.mark.integration
async def test_failed_save_on_departing_defender_does_not_interrupt_other_thunderwave_push(
        client, db_session, thunder_battle, combat_server_dice, monkeypatch):
    if directory := os.environ.get('B219_EVIDENCE_DIR'):
        monkeypatch.setenv('C188_EVIDENCE_DIR', directory)
    session, caster, combat, headers, body, ward = thunder_battle
    caster.known_spells = caster.prepared_spells = [body['spell_name'], 'Counterspell']
    caster.spell_slots = {'3rd': 1, **caster.spell_slots}
    targets = deepcopy(session.game_state['enemies'])
    targets[0].update(char_class='Wizard', level=5, known_spells=['Absorb Elements'],
        prepared_spells=['Absorb Elements'], spell_slots={'1st': 1})
    session.game_state = {**session.game_state, 'enemies': targets}
    await db_session.commit()
    combat_server_dice(d20=[1, 1], damage=[6, 6])
    rng = dice_spy(monkeypatch)
    url = f'/game/combat/{session.id}'

    async def native(label, route, payload):
        result = await request(client, f'thunderwave-absent-{label}', url + route, headers, payload)
        assert_public(result)
        return result

    proposal = await native('prepare', '/spell-roll', body)
    confirm = {'pending_spell_id': proposal['pending_spell_id']}
    waiting = await native('confirm', '/spell-confirm', confirm)
    paused = await state(db_session, session, combat, [caster, ward])
    assert waiting.get('pending_counterspell') and waiting['pending_defense'], waiting
    assert paused['game_state']['enemies'][0]['spell_slots'] == {'1st': 0}
    assert paused['game_state']['enemies'][0]['hp_current'] == ward.hp_current == 100
    assert combat.entity_positions[ward.id] == {'x': 5, 'y': 4}
    window, = read_gameplay_state(session).adjudication.instant_counter_windows.values()
    saved = window.pending_snapshot
    assert saved['area_damage']['save_result']['d20'] == 1
    assert saved['area_sequence']['shared_damage']['raw'] == 12
    assert 'push_state' not in saved['area_sequence']

    # The actual condition lifecycle moves this participant out of the scene.
    caster.concentration = 'Banishment'
    await begin_banishment(db_session, session=session, combat=combat, caster_id=caster.id,
        target_ids=['target'], spell_level=4, cast_id='saved-thunderwave-absorb-banishment-219')
    await db_session.commit()
    assert 'target' not in combat.entity_positions
    assert is_banished(session.game_state['enemies'][0])
    child = choice(caster, combat, waiting['reaction_prompt'], 'decline')
    settled = await native('child', '/reaction', child)
    terminal = await native('replayed-root', '/spell-confirm', confirm)
    assert not terminal.get('pending_save') and not terminal.get('pending_movement')
    row, = terminal['target_results']
    assert row['target_id'] == ward.id and row['damage'] == 12 and row['save']['d20'] == 1
    assert row['save']['ability'] == 'con' and not row['save']['success']
    assert row['forced_movement']['distance_ft'] == 10
    assert row['forced_movement']['to'] == {'x': 7, 'y': 2}
    cancelled, = terminal['dice_result']['enemy_absorptions']
    assert cancelled['cancelled'] and cancelled['damage_type'] == 'thunder'
    after = await state(db_session, session, combat, [caster, ward])
    assert combat.entity_positions[ward.id] == {'x': 7, 'y': 2}
    assert 'target' not in combat.entity_positions and ward.hp_current == 88
    assert after['game_state']['enemies'][0]['hp_current'] == 100
    assert after['game_state']['enemies'][0]['spell_slots'] == {'1st': 0}
    assert not read_gameplay_state(session).adjudication.instant_counter_windows
    assert [call.args for call in rng.call_args_list] == [(1, 20), (1, 20), (1, 8), (1, 8)]
    assert await native('replayed-child', '/reaction', child) == settled
    assert await native('replayed-root-again', '/spell-confirm', confirm) == terminal
    assert await state(db_session, session, combat, [caster, ward]) == after
