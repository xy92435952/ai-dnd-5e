"""Native Ready Fire Bolt controls for enemy Shield's trigger forecast."""
import pytest

from tests.integration.test_authoritative_combat_spells import spell_battle  # noqa: F401
from tests.integration.test_ready_enemy_weapon_shield_counters_189 import saved
from tests.integration.test_ready_spell_enemy_shield_counter_receipts_194 import open_attack
from tests.integration.test_spell_hit_shield import shield_battle  # noqa: F401
from tests.integration.test_weapon_shield_counterspell_186 import recorded_dice  # noqa: F401


@pytest.mark.integration
@pytest.mark.parametrize(
    'd20,damage_dice,hit,crit,damage',
    [(1, [], False, False, 0), (16, [3, 4], True, False, 7), (20, [3, 4, 2, 1], True, True, 10)],
)
async def test_ready_fire_bolt_does_not_spend_enemy_shield_on_unchangeable_hit(
        client, db_session, shield_battle, combat_turn_intent, recorded_dice, monkeypatch,
        d20, damage_dice, hit, crit, damage):
    session, caster, combat, _, _, observer = shield_battle
    rng, rolls = recorded_dice

    def predetermined_attack(**_):
        rng(d20=[d20], damage=damage_dice)

    _, _, planner, _, _, _, _, released, actual_rolls = await open_attack(
        client, db_session, shield_battle, combat_turn_intent, (predetermined_attack, rolls),
        monkeypatch, f'ready-fire-bolt-control-{d20}', 'human', True)
    assert not released.get('pending_counterspell')
    ready, = (released.get('movement_result') or released)['ready_action_results']
    assert not ready.get('reaction_effect')
    assert ready['attack_result']['d20'] == d20
    assert ready['attack_result']['target_ac'] == 15
    assert ready['attack_result']['hit'] is hit and ready['attack_result']['is_crit'] is crit
    assert ready['damage'] == damage and ready['turn_state']['reaction_used']
    after = await saved(db_session, session, combat, caster, observer)
    assert after['enemy']['hp_current'] == 100 - damage
    assert after['enemy']['spell_slots'] == {'1st': 1}
    assert not after['turns']['target']['reaction_used']
    assert 'shield_spell' not in after['enemy']['conditions']
    assert after['positions']['target'] == {'x': 6, 'y': 5}
    assert after['ally_slots'] == {'3rd': 1} and caster.concentration is None
    assert actual_rolls == [(20, d20), *((10, die) for die in damage_dice)]
    assert planner.await_count == 1
