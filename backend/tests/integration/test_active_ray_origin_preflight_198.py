"""Active Ray checks the actual proposal and confirmation before spending or rolling."""
from unittest.mock import AsyncMock

import pytest

from services.combat_command_service import combat_receipt
from services.dnd_rules import calc_derived
from services.gameplay_domain import read_gameplay_state, write_gameplay_state
from tests.integration.test_authoritative_combat_spells import spell_battle  # noqa: F401
from tests.integration.test_enemy_spell_shield_counters_188 import enemy_row, saved
from tests.integration.test_long_casting_counterspell import choice as counter_choice
from tests.integration.test_ray_target_choice import choice as pick_ray
from tests.integration.test_ready_enemy_weapon_shield_counters_189 import request
from tests.integration.test_weapon_shield_counterspell_186 import recorded_dice  # noqa: F401


async def replace_fingerprint(db, session, key, fingerprint):
    await db.refresh(session)
    original = combat_receipt(session, key).fingerprint
    state = read_gameplay_state(session)
    state.adjudication.combat_commands[key].fingerprint = fingerprint
    write_gameplay_state(session, state)
    await db.commit()
    return original


@pytest.mark.integration
async def test_active_ray_rejects_corrupted_original_receipts_before_confirm_and_pick(
        client, db_session, spell_battle, recorded_dice, monkeypatch):
    session, caster, combat, headers, body = spell_battle
    caster.char_class, caster.subclass, caster.level = 'Wizard', None, 5
    caster.ability_scores = {**caster.ability_scores, 'int': 16}
    caster.derived = calc_derived('Wizard', 5, caster.ability_scores)
    caster.known_spells = caster.prepared_spells = ['Scorching Ray', 'Counterspell']
    caster.spell_slots = {'2nd': 2, '3rd': 1}
    caster.equipment = {}
    first = enemy_row('target', 'First target', shield=True)
    second = enemy_row('second', 'Shield defender', shield=True)
    session.game_state = {**session.game_state, 'enemies': [first, second]}
    combat.entity_positions = {**combat.entity_positions, 'target': {'x': 7, 'y': 5}, 'second': {'x': 9, 'y': 8}}
    combat.turn_order = [*combat.turn_order, {'character_id': 'second', 'name': second['name'], 'is_enemy': True}]
    await db_session.commit()
    monkeypatch.setattr('api.combat.spell_rolls.narrate_action', AsyncMock(return_value=None))
    rng, rolls = recorded_dice
    rng(d20=[14, 10], damage=[2, 3, 4, 5])
    url = f'/game/combat/{session.id}'
    body.update(spell_name='Scorching Ray', spell_level=2, ray_targeting='sequential', target_ids=['target'])
    proposed = await request(client, 'b198-proposed', url + '/spell-roll', headers, body)
    payload = {'pending_spell_id': proposed['pending_spell_id']}
    roll_key = f"spell-roll:{body['request_id']}"
    confirm_key = f"spell-confirm:{payload['pending_spell_id']}"
    original = await replace_fingerprint(db_session, session, roll_key, '0' * 64)
    prepared = await saved(db_session, session, combat, caster, caster)
    await request(client, 'b198-stale-proposal-at-confirm', url + '/spell-confirm', headers, payload, status=409)
    assert not rolls and await saved(db_session, session, combat, caster, caster) == prepared
    assert prepared['caster_slots'] == {'2nd': 2, '3rd': 1}
    assert combat_receipt(session, confirm_key) is None
    await replace_fingerprint(db_session, session, roll_key, original)

    first_ray = await request(client, 'b198-confirmed-first', url + '/spell-confirm', headers, payload)
    choice = pick_ray(caster, combat, first_ray['reaction_prompt'], 'ray_target', 'second')
    assert rolls == [(20, 14), (6, 2), (6, 3)]
    for index, key in enumerate((confirm_key, roll_key)):
        original = await replace_fingerprint(db_session, session, key, '0' * 64)
        paused = await saved(db_session, session, combat, caster, caster)
        await request(client, f'b198-corrupted-before-picker-{index}', url + '/reaction', headers, choice, status=409)
        assert rolls == [(20, 14), (6, 2), (6, 3)]
        assert await saved(db_session, session, combat, caster, caster) == paused
        assert combat_receipt(session, f"reaction:{choice['pending_reaction_id']}") is None
        assert paused['caster_slots'] == {'2nd': 1, '3rd': 1}
        assert paused['enemies']['target']['hp_current'] == 95 and paused['enemies']['second']['hp_current'] == 100
        await replace_fingerprint(db_session, session, key, original)

    second_ray = await request(client, 'b198-restored-selection', url + '/reaction', headers, choice)
    assert second_ray['pending_counterspell'] and second_ray['reaction_prompt']['caster_id'] == 'second'
    decline = counter_choice(caster, combat, second_ray['reaction_prompt'], 'decline')
    resumed = await request(client, 'b198-decline-counter', url + '/reaction', headers, decline)
    assert not resumed.get('pending_counterspell') and resumed['reaction_prompt']['trigger'] == 'ray_target_choice'
    stop = pick_ray(caster, combat, resumed['reaction_prompt'], 'decline')
    done = await request(client, 'b198-stop-third', url + '/reaction', headers, stop)
    assert done['damage'] == 5 and not done['pending_save']
    assert rolls == [(20, 14), (6, 2), (6, 3), (20, 10)]
