"""The user-selected production default, without a policy test override."""
from copy import deepcopy

import pytest

from services.combat_fireball_target_service import fireball_spread_paths
from tests.integration.test_authoritative_combat_spells import spell_battle  # noqa: F401
from tests.integration.test_spell_hit_shield import shield_battle  # noqa: F401
from tests.integration.test_burning_hands_147_acceptance import burning_battle, dice_spy, enemy, refresh  # noqa: F401
from tests.integration.test_fireball_149_acceptance import assert_public

pytestmark = pytest.mark.integration


async def test_default_radius_keeps_long_reachable_detour_boundary_and_original_receipt(
        client, db_session, burning_battle, combat_attack_intent, combat_server_dice, monkeypatch):
    session, caster, combat, headers, _, ally = burning_battle
    # No FIREBALL_SPREAD_RULE monkeypatch: the catalog and command must use
    # the actual selected default, rather than a conditional candidate fixture.
    catalog = await client.get('/game/spells', headers=headers)
    assert catalog.status_code == 200, catalog.text
    definition, = (row for row in catalog.json() if row.get('name_en') == 'Fireball')
    assert definition.get('fireball_spread_rule') == 'radius_only'
    caster.known_spells = caster.prepared_spells = ['火球术']
    caster.spell_slots = {'3rd': 2}
    caster.equipment = {'gear': ['Component Pouch']}
    identities = ['target', 'boundary', 'enclosed', 'outside']
    session.game_state = {**session.game_state, 'enemies': [enemy(identity) for identity in identities]}
    combat.turn_order = combat.turn_order[:2] + [
        {'character_id': identity, 'is_enemy': True} for identity in identities]
    combat.entity_positions = {caster.id: {'x': 2, 'y': 6}, ally.id: {'x': 2, 'y': 9},
        'target': {'x': 11, 'y': 6}, 'boundary': {'x': 8, 'y': 10},
        'enclosed': {'x': 7, 'y': 4}, 'outside': {'x': 12, 'y': 7}}
    combat.grid_data = {**combat.grid_data, **{f'9_{y}': 'wall' for y in range(4, 8)},
        '10_7': 'wall', **{f'{x}_{y}': 'wall' for x in range(6, 9) for y in range(3, 6)
            if (x, y) != (7, 4)}}
    await db_session.commit()
    paths = fireball_spread_paths({'x': 8, 'y': 6}, combat.grid_data)
    assert len(paths[(11, 6)])-1 == 5, '15ft radius member has a real 25ft reachable detour'
    assert (7, 4) not in paths and (12, 7) not in paths
    combat_server_dice(d20=[1], damage=[3])
    rolls = dice_spy(monkeypatch)
    command = await combat_attack_intent(session.id, {'caster_id': caster.id,
        'spell_name': '火球术', 'spell_level': 3, 'aoe_center': '8_6'})
    url = f'/game/combat/{session.id}/spell'
    final = await client.post(url, headers=headers, json=command)
    assert final.status_code == 200, final.text
    assert_public(final.json())
    assert final.json()['dice_detail']['area_center'] == {'x': 8, 'y': 6}
    assert {row['target_id']:row['damage'] for row in final.json()['target_results']} == {
        'target':24, 'boundary':24}
    assert final.json()['damage'] == 48
    await refresh(db_session, session, caster, combat, ally)
    assert {row['id']:row['hp_current'] for row in session.game_state['enemies']} == {
        'target':76, 'boundary':76, 'enclosed':100, 'outside':100}
    assert caster.hp_current == ally.hp_current == 100 and caster.spell_slots == {'3rd':1}
    calls = [call.args for call in rolls.call_args_list]
    assert calls.count((1,20)) == 2 and calls.count((1,6)) == 8 and len(calls) == 10
    before = deepcopy((session.game_state, session.combat_revision, combat.turn_states, caster.spell_slots))
    replay = await client.post(url, headers=headers, json=command)
    assert replay.status_code == 200 and replay.json() == final.json(), replay.text
    await refresh(db_session, session, caster, combat)
    assert before == (session.game_state, session.combat_revision, combat.turn_states, caster.spell_slots)
    assert calls == [call.args for call in rolls.call_args_list]
