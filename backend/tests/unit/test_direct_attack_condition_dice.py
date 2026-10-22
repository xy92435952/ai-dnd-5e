import pytest

from services.combat_service import CombatService


@pytest.mark.parametrize('own,target,distance,external_adv,external_dis,expected', [
    ([], ['restrained'], 1, False, True, 18),
    (['poisoned'], ['restrained'], 1, False, True, 18),
    (['poisoned'], [], 1, False, False, 2),
    (['invisible'], [], 1, False, True, 18),
    ([], ['prone'], 1, False, False, 18),
    ([], ['prone'], 2, False, False, 2),
    ([], ['prone'], 2, True, False, 18),
    ([], ['prone'], 1, False, True, 18),
])
def test_shared_direct_attack_combines_condition_and_external_sources_before_rolling(
        combat_server_dice, own, target, distance, external_adv, external_dis, expected):
    combat_server_dice(d20=[18, 2], damage=[1])
    result = CombatService.resolve_melee_attack(attacker_derived={'attack_bonus': 0, 'hit_die': 6},
        target_derived={'ac': 30}, attacker_conditions=own, target_conditions=target,
        distance=distance, advantage=external_adv, disadvantage=external_dis)
    roll = result.attack_roll
    assert roll['d20'] == expected
    cancelled = bool(roll['advantage_sources'] and roll['disadvantage_sources'])
    if cancelled:
        assert not roll['advantage'] and not roll['disadvantage'] and 'other_roll' not in roll
    else:
        assert roll['d20_rolls'] == [18, 2]
