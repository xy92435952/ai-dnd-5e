"""An ordinary terrain reaction must obey a Druid's confirmed preparation."""
from copy import deepcopy
import os

import pytest

from services.dnd_rules import calc_derived
from services.gameplay_domain import initialize_gameplay
from services.spell_reference_service import PREPARED_SPELLS_CONFIRMED
from services.spell_service import spell_service
from tests.integration.test_indomitable_hazards import choice, hazard_battle  # noqa: F401
from tests.integration.test_ready_enemy_weapon_shield_counters_189 import capture, request
from tests.integration.test_spell_preparation_timing import prepare
from tests.integration.test_weapon_shield_counterspell_186 import recorded_dice  # noqa: F401
from tests.integration.test_world_banishment_absorb_164 import saved_state


pytestmark = pytest.mark.integration


async def test_confirmed_druid_preparation_controls_native_fire_hazard_reaction(
        client, db_session, hazard_battle, recorded_dice, monkeypatch):
    session, druid, combat, headers, move = hazard_battle
    if directory := os.environ.get('C217_EVIDENCE_DIR'):
        monkeypatch.setenv('C189_EVIDENCE_DIR', directory)
    druid.char_class, druid.subclass, druid.level = 'Druid', None, 5
    druid.ability_scores = dict(str=10, dex=10, con=14, int=10, wis=16, cha=10)
    druid.derived = {**calc_derived('Druid', 5, druid.ability_scores), 'hp_max': 60}
    druid.class_resources, druid.equipment, druid.conditions = {}, {}, []
    druid.concentration = None
    druid.spell_slots = {'1st': 2, '3rd': 1}
    other_spell = next(spell['name'] for spell in spell_service.get_for_class('Druid')
                       if spell['name_en'] == 'Cure Wounds')
    druid.known_spells = ['Absorb Elements', other_spell]
    druid.prepared_spells = ['Absorb Elements']
    # The fixture has a dormant authored terrain map. Confirm daily preparation
    # with the supported character command before enabling that encounter.
    session.combat_active = False
    initialize_gameplay(session, [druid])
    await db_session.commit()
    prepared, command = await prepare(client, druid, headers, [other_spell])
    capture('hazard-preparation-native', prepared.json(), status=prepared.status_code, request=command)
    assert prepared.status_code == 200 and prepared.json()['status'] == 'completed', prepared.text
    await db_session.refresh(druid)
    assert druid.class_resources[PREPARED_SPELLS_CONFIRMED] is True
    assert druid.prepared_spells == [other_spell]
    assert 'Absorb Elements' in druid.known_spells
    await db_session.refresh(session)
    assert not session.combat_active
    session.combat_active = True
    await db_session.commit()
    url = f'/game/combat/{session.id}'
    rng, rolls = recorded_dice
    rng(d20=[1], damage=[6])

    async def snapshot():
        identity = await saved_state(db_session, session, druid)
        await db_session.refresh(combat)
        return identity, deepcopy(combat.entity_positions), deepcopy(combat.turn_states), list(rolls)

    opening = await request(client, 'hazard-original-move', url + '/move', headers, move)
    before = await snapshot()
    check = await request(client, 'hazard-board', url, headers)
    pending = check['turn_states'][druid.id].get('pending_attack_reaction')
    capture('hazard-observed-original', {'hp': druid.hp_current, 'slots': druid.spell_slots,
        'prepared': druid.prepared_spells, 'known': druid.known_spells,
        'preparation_confirmed': druid.class_resources[PREPARED_SPELLS_CONFIRMED],
        'positions': combat.entity_positions, 'pending_prompt': pending, 'dice': list(rolls)})
    assert await snapshot() == before
    assert sorted(rolls) == [(6, 6), (20, 1)]

    if pending:
        # Use the actual route-owned event ID returned by the existing backend,
        # as an already-saved environment prompt can also reach this receiver.
        assert pending['trigger'] == 'hazard_absorb' and pending['incoming_damage'] == 6
        selected = choice(druid, combat, pending, 'absorb_elements', target_id=druid.id, spell_slot_level=3)
        attempted = await client.post(url + '/reaction', headers=headers, json=selected)
        capture('hazard-direct-unprepared-choice', attempted.json(), status=attempted.status_code, request=selected)
        after = await snapshot()
        capture('hazard-direct-unprepared-facts', {'hp': druid.hp_current, 'slots': druid.spell_slots,
            'positions': combat.entity_positions, 'reaction_used': combat.turn_states[druid.id].get('reaction_used'),
            'dice': rolls, 'status': attempted.status_code})
        assert attempted.status_code == 409, (attempted.status_code, druid.hp_current, druid.spell_slots)
        assert after == before, 'An unavailable reaction cannot mutate the pending hazard.'
    assert not pending and not opening.get('pending_movement'), 'Unprepared Absorb Elements must offer no new choice.'
    assert druid.hp_current == 54 and druid.spell_slots == {'1st': 2, '3rd': 1}
    assert combat.entity_positions[druid.id] == {'x': 3, 'y': 1}
    assert combat.turn_states[druid.id]['movement_used'] == 2
    assert not combat.turn_states[druid.id].get('reaction_used')
    result, = opening['hazard_results']
    assert result['saving_throw']['d20'] == 1 and not result['saving_throw']['success']
    assert result['rolled_damage'] == result['final_damage'] == 6
    for retry in (1, 2):
        assert await request(client, f'hazard-replay-original-{retry}', url + '/move', headers, move) == opening
    assert await snapshot() == before
