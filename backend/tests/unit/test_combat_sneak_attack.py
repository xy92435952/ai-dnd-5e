from types import SimpleNamespace

import pytest

from services.combat_sneak_attack_service import eligible, available, record_sneak_attack, roll_sneak_attack, weapon_qualifies
from services.combat_weapon_profile_service import build_weapon_profile


@pytest.mark.parametrize('weapon,ranged,expected', [
    ('Dagger', False, True), ('Dagger', True, True), ('Rapier', False, True),
    ('Shortbow', True, True), ('Longsword', False, False), ('Javelin', True, False),
    ('Handaxe', True, False), (None, False, False),
])
def test_selected_weapon_must_be_finesse_or_ranged_weapon(weapon, ranged, expected):
    profile = build_weapon_profile({'ability_modifiers': {'str': 4, 'dex': 1}},
        {'name': weapon} if weapon else None, is_ranged=ranged)
    assert weapon_qualifies(profile) is expected
    if weapon == 'Dagger':
        assert profile['ability'] == 'str'  # Dexterity use is not required.
    if weapon:
        assert weapon_qualifies({'name': weapon}) is expected  # Legacy captured profile.
    assert not weapon_qualifies({'name': 'Unknown custom blade'})


def scenario(**overrides):
    actor = {'id': 'rogue', 'hp_current': 20}
    target = {'id': 'target', 'hp_current': 20}
    friend = {'id': 'friend', 'hp_current': 20}
    return dict(actor=actor, target=target, target_is_enemy=True, party=[actor, friend], enemies=[target],
        positions={'rogue': {'x': 0, 'y': 0}, 'target': {'x': 1, 'y': 0}, 'friend': {'x': 2, 'y': 0}},
        profile={'name': 'Dagger'}, attack_roll={}, **overrides)


@pytest.mark.parametrize('adv,dis,near,expected', [
    (False, False, True, True), (False, False, False, False),
    (True, False, False, True), (False, True, True, False),
    (True, True, True, True), (True, True, False, False),
])
def test_effective_roll_and_adjacent_enemy_of_target(adv, dis, near, expected):
    data = scenario()
    data['attack_roll'] = {'advantage': adv, 'disadvantage': dis}
    if not near:
        data['positions']['friend'] = {'x': 4, 'y': 0}
    assert eligible(**data) is expected


@pytest.mark.parametrize('condition', ['unconscious', 'incapacitated', 'paralyzed', 'stunned'])
def test_incapacitated_friend_cannot_enable_sneak_attack(condition):
    data = scenario()
    data['party'][1]['conditions'] = [condition]
    assert not eligible(**data)


@pytest.mark.parametrize('change', ['no_position', 'other_plane', 'zero_hp'])
def test_friend_must_be_present_and_able_to_act(change):
    data = scenario()
    if change == 'no_position': data['positions'].pop('friend')
    if change == 'other_plane': data['party'][1]['class_resources'] = {'current_plane': 'ethereal'}
    if change == 'zero_hp': data['party'][1]['hp_current'] = 0
    assert not eligible(**data)


def test_opponent_of_party_target_can_qualify_even_when_not_an_ally():
    data = scenario()
    target = data['target']
    data.update(target_is_enemy=False, party=[data['actor'], target], enemies=[data['party'][1]])
    assert eligible(**data)
    data['enemies'] = []
    assert not eligible(**data)


@pytest.mark.parametrize('selection,expected', [('advantage', True), ('disadvantage', False)])
def test_server_d20_selection_is_authoritative(selection, expected):
    data = scenario()
    data['positions']['friend'] = {'x': 8, 'y': 0}
    data['attack_roll'] = {'d20_selection': selection, 'd20_rolls': [15, 15]}
    assert eligible(**data) is expected


@pytest.mark.parametrize('mode,expected', [('duel', True), ('far', False), ('ally', False), ('incapacitated_ally', False)])
def test_swashbuckler_needs_close_duel_without_other_creatures(mode, expected):
    data = scenario(swashbuckler=True)
    data['positions']['friend'] = {'x': -4, 'y': 0}
    if mode == 'far': data['positions']['target'] = {'x': 3, 'y': 0}
    if mode in {'ally', 'incapacitated_ally'}: data['positions']['friend'] = {'x': -1, 'y': 0}
    if mode == 'incapacitated_ally': data['party'][1]['conditions'] = ['paralyzed']
    assert eligible(**data) is expected


def test_usage_survives_action_counter_reset_but_other_turn_and_combat_allow_it(monkeypatch):
    from services import combat_damage_bonus_service as damage_service
    monkeypatch.setattr(damage_service, 'roll_dice', lambda expr: {'total': 6, 'rolls': [3, 3]})
    actor = SimpleNamespace(level=3, class_resources={'feature_choices': {'kept': True}})
    context = {'combat_id': 'one', 'turn_token': '1:0:rogue', 'eligible': True}
    assert roll_sneak_attack(actor, context, is_crit=True)['damage'] == 12
    assert not available(actor, context)
    assert roll_sneak_attack(actor, context) is None
    assert available(actor, {**context, 'turn_token': '1:1:fighter'})
    assert available(actor, {**context, 'combat_id': 'two'})
    assert actor.class_resources['feature_choices'] == {'kept': True}


def test_blocked_or_deferred_hit_does_not_spend_usage(monkeypatch):
    from services import combat_damage_bonus_service as damage_service
    monkeypatch.setattr(damage_service, 'roll_dice', lambda expr: {'total': 3, 'rolls': [3]})
    actor = SimpleNamespace(level=1, class_resources={})
    context = {'combat_id': 'one', 'turn_token': '1:1:fighter', 'eligible': True}
    assert roll_sneak_attack(actor, {**context, 'eligible': False}) is None
    assert roll_sneak_attack(actor, context, consume=False)['damage'] == 3
    assert available(actor, context)
    record_sneak_attack(actor, context)
    assert not available(actor, context)
