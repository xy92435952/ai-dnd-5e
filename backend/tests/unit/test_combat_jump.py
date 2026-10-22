from types import SimpleNamespace

import pytest
from fastapi import HTTPException

from services.combat_jump_service import jump_profile, plan_long_jump
from services.dnd_rules import calc_derived


def athlete(level=7, strength=18, subclass='Champion'):
    scores = dict(str=strength, dex=14, con=14, int=10, wis=10, cha=10)
    return SimpleNamespace(id='hero', char_class='Fighter', subclass=subclass, level=level,
        ability_scores=scores, equipment={}, class_resources={}, conditions=[],
        derived=calc_derived('Fighter', level, scores, subclass))


@pytest.mark.parametrize('level,strength,expected', [(6, 18, 18), (7, 18, 22), (20, 20, 25), (7, 9, 8)])
def test_champion_actual_level_and_strength_determine_running_distance_only(level, strength, expected):
    profile = jump_profile(athlete(level, strength))
    assert profile['running_long_jump_feet'] == expected
    assert profile['standing_long_jump_feet'] == strength / 2
    assert profile['running_high_jump_feet'] == max(0, 3 + (strength - 10) // 2)


def test_actual_form_strength_and_no_stale_champion_flag():
    actor = athlete(6)
    actor.derived['subclass_effects']['running_long_jump_bonus_feet'] = 100
    assert jump_profile(actor)['running_long_jump_feet'] == 18
    actor.char_class, actor.subclass = 'Druid', 'Moon'
    actor.class_resources = {'wild_shape_active': 'Bear'}
    assert jump_profile(actor)['running_long_jump_feet'] == 19


def test_approach_costs_ground_terrain_but_airborne_and_landing_do_not():
    actor = athlete()
    result = plan_long_jump(actor, 'running', {'x': 1, 'y': 1}, {'x': 7, 'y': 1},
        {'2_1': 'difficult', '4_1': 'difficult', '7_1': 'difficult'}, {})
    assert result['movement_cost'] == 7 and result['difficult_terrain_extra'] == 1
    assert result['jump']['takeoff'] == {'x': 3, 'y': 1}
    assert result['jump']['jump_distance_feet'] == 20
    assert result['jump']['landing_difficult']


@pytest.mark.parametrize('mode,end', [('running', 3), ('standing', 3), ('running', 8)])
def test_invalid_takeoff_or_distance_cannot_use_skill_roll_as_free_extra_distance(mode, end):
    with pytest.raises(HTTPException):
        plan_long_jump(athlete(), mode, {'x': 1, 'y': 1}, {'x': end, 'y': 1}, {}, {})


def test_movement_receipt_fingerprint_preserves_old_commands_without_jump():
    from api.combat.schemas import MoveRequest
    from services.combat_evasive_service import move_command_payload
    request = MoveRequest(entity_id='hero', to_x=2, to_y=1)
    assert 'jump_mode' not in move_command_payload(request)
    assert 'evasive_footwork' not in move_command_payload(request)


@pytest.mark.parametrize('bad', ['flying', 'standing'])
def test_jump_request_requires_known_mode_and_full_authority_envelope(bad):
    from api.combat.schemas import MoveRequest
    from pydantic import ValidationError
    with pytest.raises(ValidationError):
        MoveRequest(entity_id='hero', to_x=2, to_y=1, jump_mode=bad)
