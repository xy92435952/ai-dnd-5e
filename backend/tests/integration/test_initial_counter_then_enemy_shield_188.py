import pytest

from services.gameplay_domain import read_gameplay_state
from tests.integration.test_authoritative_combat_spells import spell_battle  # noqa: F401
from tests.integration.test_enemy_spell_shield_counters_188 import (
    configure_casters, enemy_row, recorded_dice, request, saved,  # noqa: F401
)
from tests.integration.test_long_casting_counterspell import choice


@pytest.mark.integration
@pytest.mark.parametrize('case', ['fire-bolt', 'magic-missile'])
async def test_original_cast_counter_then_live_enemy_shield(
    client, db_session, spell_battle, recorded_dice, case,
):
    session, caster, combat, headers, origin = spell_battle
    _, (target_id,) = await configure_casters(db_session, spell_battle, missile=False)
    missile = case == 'magic-missile'
    if missile:
        origin.update(spell_name='魔法飞弹', spell_level=1)
    interrupter = enemy_row('initial-interrupter', 'Hostile Counterspell Wizard', shield=False)
    interrupter.update(char_class='Wizard', level=5, known_spells=['Counterspell'],
        prepared_spells=['Counterspell'], spell_slots={'3rd': 1})
    session.game_state = {**session.game_state, 'enemies': [*session.game_state['enemies'], interrupter]}
    combat.turn_order = [*combat.turn_order, {'character_id': interrupter['id'],
        'name': interrupter['name'], 'is_enemy': True}]
    combat.entity_positions = {**combat.entity_positions, interrupter['id']: {'x': 8, 'y': 4}}
    await db_session.commit()

    set_dice, rolls = recorded_dice
    set_dice(d20=[10], damage=[3])
    url = f'/game/combat/{session.id}'
    prepared = await request(client, f'{case}-initial-spell-roll', url + '/spell-roll', headers, origin)
    confirm = {'pending_spell_id': prepared['pending_spell_id']}
    waiting = await request(client, f'{case}-initial-confirm', url + '/spell-confirm', headers, confirm)
    assert waiting['pending_save'] and not rolls
    first_prompt = waiting['reaction_prompt']
    assert first_prompt['caster_id'] == interrupter['id'] and first_prompt['spell_level'] == 3
    before = await saved(db_session, session, combat, caster, caster)
    assert before['caster_slots'] == {'1st': 3 - int(missile), '3rd': 1}
    assert before['enemies'][target_id]['spell_slots'] == {'1st': 1}
    assert before['enemies'][interrupter['id']]['spell_slots'] == {'3rd': 0}
    assert before['enemies'][target_id]['hp_current'] == 100
    (original_window,) = read_gameplay_state(session).adjudication.instant_counter_windows.values()
    assert original_window.engine == 'player'

    counter = choice(caster, combat, first_prompt, 'counterspell', spell_slot_level=3)
    result = await request(client, f'{case}-counter-original-cast', url + '/reaction', headers, counter)
    assert not result.get('pending_counterspell') and not result.get('pending_defense')
    state = await saved(db_session, session, combat, caster, caster)
    enemy = state['enemies'][target_id]
    assert (result['damage'], enemy['hp_current'], enemy['spell_slots']) == (0, 100, {'1st': 0})
    assert 'shield_spell' in enemy['conditions'] and state['turn_states'][target_id]['reaction_used']
    assert state['caster_slots'] == {'1st': 3 - int(missile), '3rd': 0}
    assert state['turn_states'][caster.id]['action_used'] and state['turn_states'][caster.id]['reaction_used']
    assert rolls == ([] if missile else [(20, 10)])
    effect = result['dice_detail']['enemy_shields'][0]
    assert effect['caster_id'] == target_id
    if missile:
        assert result['dice_result']['attack'] is None and effect['spell_blocked']
    else:
        attack = result['dice_result']['attack']
        assert not attack['hit'] and attack['target_ac'] == 20 and attack['d20'] == 10
    assert not read_gameplay_state(session).adjudication.instant_counter_windows
    root = await request(client, f'{case}-exact-parent', url + '/spell-confirm', headers, confirm)
    assert root['damage'] == 0 and root['dice_detail'] == result['dice_detail']
    assert await request(client, f'{case}-same-parent', url + '/spell-confirm', headers, confirm) == root
    assert await request(client, f'{case}-exact-counter', url + '/reaction', headers, counter) == result
    assert await saved(db_session, session, combat, caster, caster) == state
