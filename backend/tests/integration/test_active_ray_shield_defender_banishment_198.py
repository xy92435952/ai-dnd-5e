"""An absent Shield defender cancels its active ray without cancelling the cast."""
from unittest.mock import AsyncMock

import pytest

from services.combat_banishment_service import begin_banishment, is_banished
from services.dnd_rules import calc_derived
from tests.integration.test_authoritative_combat_spells import spell_battle  # noqa: F401
from tests.integration.test_enemy_spell_shield_counters_188 import enemy_row
from tests.integration.test_long_casting_counterspell import choice as counter_choice
from tests.integration.test_ray_target_choice import choice as pick_ray
from tests.integration.test_ready_enemy_weapon_shield_counters_189 import request
from tests.integration.test_weapon_shield_counterspell_186 import recorded_dice  # noqa: F401


@pytest.mark.integration
async def test_active_sequential_ray_after_shield_target_is_banished(
        client, db_session, spell_battle, recorded_dice, monkeypatch):
    session, caster, combat, headers, body = spell_battle
    caster.char_class, caster.subclass, caster.level = 'Wizard', None, 5
    caster.ability_scores = {**caster.ability_scores, 'int': 16}
    caster.derived = calc_derived('Wizard', 5, caster.ability_scores)
    caster.known_spells = caster.prepared_spells = ['Scorching Ray', 'Counterspell']
    caster.spell_slots, caster.equipment = {'2nd': 2, '3rd': 1}, {}
    first = enemy_row('target', 'First Ray Target', shield=True)
    second = enemy_row('second-shield', 'Second Ray Shield Wizard', shield=True)
    session.game_state = {**session.game_state, 'enemies': [first, second]}
    combat.entity_positions = {**combat.entity_positions, 'target': {'x': 7, 'y': 5},
        'second-shield': {'x': 9, 'y': 8}}
    combat.turn_order = [*combat.turn_order,
        {'character_id': 'second-shield', 'name': second['name'], 'is_enemy': True}]
    await db_session.commit()
    monkeypatch.setattr('api.combat.spell_rolls.narrate_action', AsyncMock(return_value=None))

    rng, rolls = recorded_dice
    rng(d20=[14, 10, 14], damage=[2, 3, 1, 6])
    url = f'/game/combat/{session.id}'
    body.update(spell_name='Scorching Ray', spell_level=2, ray_targeting='sequential', target_ids=['target'])
    prepared = await request(client, 'active-away-roll', url + '/spell-roll', headers, body)
    confirm = {'pending_spell_id': prepared['pending_spell_id']}
    first_stage = await request(client, 'active-away-confirm', url + '/spell-confirm', headers, confirm)
    first, = first_stage['reaction_prompt']['ray_results']
    assert first['damage'] == 5 and first['target_id'] == 'target'
    choose = pick_ray(caster, combat, first_stage['reaction_prompt'], 'ray_target', 'second-shield')
    shield = await request(client, 'active-away-pick-second', url + '/reaction', headers, choose)
    assert shield['pending_counterspell'] and shield['reaction_prompt']['caster_id'] == 'second-shield'
    assert rolls == [(20, 14), (6, 2), (6, 3), (20, 10)]

    # Install a previously concentrated effect through the real banishment lifecycle.
    for entity in (session, combat, caster):
        await db_session.refresh(entity)
    caster.concentration = 'Banishment'
    await begin_banishment(db_session, session=session, combat=combat, caster_id=caster.id,
        target_ids=['second-shield'], spell_level=4, cast_id='saved-active-ray-banishment-198')
    await db_session.commit()
    assert 'second-shield' not in combat.entity_positions and is_banished(session.game_state['enemies'][1])
    close = counter_choice(caster, combat, shield['reaction_prompt'], 'decline')
    resumed = await request(client, 'active-away-decline', url + '/reaction', headers, close)
    assert not resumed.get('pending_counterspell') and resumed['pending_save']
    third = resumed['reaction_prompt']
    assert third['trigger'] == 'ray_target_choice' and third['ray_progress'] == {'current': 3, 'total': 3}
    assert 'second-shield' not in {option['target_id'] for option in third['options']}
    earlier, absent = third['ray_results']
    assert earlier == first and absent['target_id'] == 'second-shield'
    assert absent['damage'] == 0 and absent['attack_roll']['d20'] == 10 and absent['dice_detail']['cancelled']
    assert rolls == [(20, 14), (6, 2), (6, 3), (20, 10)]
    last = pick_ray(caster, combat, third, 'ray_target', 'target')
    done = await request(client, 'active-away-pick-third', url + '/reaction', headers, last)
    assert not done.get('pending_save')
    terminal = await request(client, 'active-away-terminal', url + '/spell-confirm', headers, confirm)
    assert [entry['damage'] for entry in terminal['dice_detail']['rays']] == [5, 0, 7]
    shield_effect, = terminal['dice_detail']['enemy_shields']
    assert shield_effect['cancelled'] and shield_effect['ray_index'] == 2
    assert await request(client, 'active-away-exact-terminal', url + '/spell-confirm', headers, confirm) == terminal
    for entity in (session, caster):
        await db_session.refresh(entity)
    assert {enemy['id']: enemy['hp_current'] for enemy in session.game_state['enemies']} == {'target': 88, 'second-shield': 100}
    assert session.game_state['enemies'][1]['spell_slots'] == {'1st': 0}
    assert caster.spell_slots == {'2nd': 1, '3rd': 1} and caster.concentration == 'Banishment'
    assert rolls == [(20, 14), (6, 2), (6, 3), (20, 10), (20, 14), (6, 1), (6, 6)]
