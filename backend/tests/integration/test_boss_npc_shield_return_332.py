"""A resolved NPC Shield choice follows its boss hit through Banishment return."""
from copy import deepcopy

import pytest

from services.combat_banishment_service import LEDGER_KEY, begin_banishment
from tests.integration.test_authored_boss_npc_shield_332 import WIZARD, WAITING, open_attack, prepare
from tests.integration.test_boss_feather_fall_179 import enemy, get, native_boss, post, state, upload_env  # noqa: F401
from tests.integration.test_long_casting_counterspell import choice as counter_choice
from tests.integration.test_indomitable_hazards import choice as save_choice


@pytest.mark.integration
@pytest.mark.parametrize('native_boss', ['two-falls', 'lair-cast'], indirect=True, ids=['legendary', 'lair'])
async def test_countered_npc_shield_keeps_return_hazard_receipts_current(client, db_session, native_boss):
    battle = native_boss
    await prepare(db_session, battle, observer=True)
    session, combat, traveler = battle.session, battle.combat, battle.peer
    enemies = deepcopy(session.game_state['enemies'])
    next(actor for actor in enemies if actor['id'] == WIZARD)['concentration'] = 'Banishment'
    session.game_state = {**session.game_state, 'enemies': enemies}
    traveler.level = 9
    traveler.class_resources = {**(traveler.class_resources or {}), 'indomitable_remaining': 1}
    position = combat.entity_positions[traveler.id]
    tile = f"{position['x']}_{position['y']}"
    combat.grid_data = {**combat.grid_data, tile: {'type': 'hazard', 'damage_dice': '1d6',
        'damage_type': 'fire', 'save_dc': 20, 'save_ability': 'dex', 'half_on_save': True}}
    await begin_banishment(db_session, session=session, combat=combat, caster_id=WIZARD,
        target_ids=[traveler.id], spell_level=4, cast_id='b332-npc-banishment')
    await db_session.commit()

    battle.queues[20].extend([1, 1])
    battle.queues[6].append(3)
    endpoint, original, opened, at = await open_attack(client, db_session, battle)
    assert opened['pending_counterspell']
    snapshot = await get(client, battle, 'npc-shield-observer', battle.guest)
    prompt = snapshot['turn_states'][battle.rescuer.id]['pending_spell_reaction']
    counter = counter_choice(battle.rescuer, combat, prompt, 'counterspell', spell_slot_level=3)
    result = await post(client, battle, 'countered-shield-return', '/reaction', battle.guest, counter)
    assert result['reaction_effect']['counterspelled']
    assert result['concentration_check']['broke']
    assert result['return_boss'] == battle.kind

    parent = await post(client, battle, 'boss-hazard-pending', endpoint, battle.host, original)
    hazard = parent['reaction_prompt']
    assert hazard['reactor_character_id'] == traveler.id
    command = save_choice(traveler, combat, hazard, 'decline')
    await post(client, battle, 'accept-return-hazard', '/reaction', battle.host, command)
    terminal = await post(client, battle, 'boss-hazard-complete', endpoint, battle.host, original)
    replay = await post(client, battle, 'shield-choice-hazard-complete', '/reaction', battle.guest, counter)
    await state(db_session, battle)

    assert not any(terminal.get(key) or replay.get(key) for key in WAITING)
    assert not terminal[f'{battle.kind}_action']['awaiting_reaction']
    assert not replay[f'{battle.kind}_action']['awaiting_reaction']
    assert 'hazards' in terminal['banishment_return'] and len(terminal['banishment_return']['hazards']) == 1
    assert replay['banishment_return'] == terminal['banishment_return']
    assert replay['reaction_effect']['counterspelled']
    assert terminal['total_damage'] == 4 and enemy(battle, WIZARD)['hp_current'] == 96
    assert enemy(battle, WIZARD).get('concentration') is None
    assert enemy(battle, WIZARD)['spell_slots'] == {'1st': 0, '2nd': 0}
    assert battle.rescuer.spell_slots == {'3rd': 0}
    assert traveler.hp_current == 97 and combat.entity_positions[traveler.id] == position
    assert combat.grid_data[LEDGER_KEY]['casts']['b332-npc-banishment']['targets'][traveler.id]['status'] == 'returned'
    assert battle.rolls[at:] == [(20, 12), (6, 4), (20, 1), (6, 3), (20, 1)]
