"""Known dark target squares remain legal and impose unseen-target disadvantage."""
from copy import deepcopy

import pytest

from services.dnd_rules import calc_derived
from tests.integration.test_authoritative_combat_spells import spell_battle  # noqa: F401

pytestmark = pytest.mark.integration


@pytest.mark.parametrize('spell_name,level,x', [
    ('灼热射线', 2, 7), ('冰刃', 0, 7), ('电击抓握', 0, 6),
])
async def test_dark_creature_uses_low_d20_in_each_named_spell(
        client, db_session, spell_battle, combat_server_dice, spell_name, level, x):
    session, caster, combat, headers, body = spell_battle
    caster.cantrips = caster.known_spells = [spell_name]
    caster.level = 5
    caster.derived = calc_derived('Wizard', 5, caster.ability_scores)
    caster.spell_slots = {'1st': 3, '2nd': 2}
    combat.entity_positions = {caster.id: {'x': 5, 'y': 5}, 'target': {'x': x, 'y': 5}}
    combat.grid_data = {f'{x}_5': 'darkness'}
    body.update(spell_name=spell_name, spell_level=level)
    await db_session.commit()
    combat_server_dice(d20=[20, 1, 20, 1, 20, 1], damage=[3])
    url = f'/game/combat/{session.id}'
    proposed = await client.post(url+'/spell-roll', headers=headers, json=body)
    assert proposed.status_code == 200, proposed.text
    request = {'pending_spell_id': proposed.json()['pending_spell_id']}
    result = await client.post(url+'/spell-confirm', headers=headers, json=request)
    assert result.status_code == 200, result.text
    assert result.json()['damage'] == 0, 'Dark target uses the lower roll, including every ray'
    for row in (session, caster, combat):
        await db_session.refresh(row)
    target = session.game_state['enemies'][0]
    assert target['hp_current'] == 100
    assert not target.get('conditions')
    assert caster.spell_slots == {'1st': 3, '2nd': 1 if level else 2}
    before = deepcopy((session.game_state, caster.spell_slots, combat.turn_states))
    replay = await client.post(url+'/spell-confirm', headers=headers, json=request)
    assert replay.json() == result.json()
    for row in (session, caster, combat):
        await db_session.refresh(row)
    assert (session.game_state, caster.spell_slots, combat.turn_states) == before
