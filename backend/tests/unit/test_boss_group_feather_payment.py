from copy import deepcopy
import json

import pytest

from models import Character
from services.combat_feather_fall_service import (
    begin_combat_feather_fall, combat_feather_fall_option, finish_combat_feather_fall,
    prepare_combat_feather_fall_group, require_combat_feather_fall_payment,
)
from services.feather_fall_motion_service import KEY
from services.feather_fall_service import FeatherFallError
from tests.unit.test_combat_feather_fall_169 import battle


def test_v2_paid_five_of_six_and_legitimate_later_subset():
    session, combat, caster, first, drop = battle()
    targets, events = [first], [drop]
    for number in range(1, 6):
        actor = Character(id=f'fall-{number}', name=f'Fallback {number}', session_id=session.id,
            hp_current=30, conditions=[], class_resources={})
        point = {'x': 2+number, 'y': 1, 'z': 20}
        combat.entity_positions[actor.id] = point
        targets.append(actor)
        events.append({**drop, 'id': f'drop-{number}', 'target_id': actor.id, 'position': point})
    first_ids = [actor.id for actor in targets[:5]]
    extra = targets[5]
    extra_id = extra.id
    extra.char_class, extra.level = 'Bard', 3
    extra.known_spells, extra.spell_slots = ['Feather Fall'], {'1st': 1}
    extra.equipment = {'gear': ['Small Feather']}
    snapshot = prepare_combat_feather_fall_group(session, combat, events, targets,
        group_id='g1', cast_id='g1:first')
    option = combat_feather_fall_option(session, combat, caster, snapshot, target_entities=targets)
    assert option['target_ids'] == [*first_ids, extra_id] and option['max_targets'] == 5
    saved = deepcopy((session.game_state, combat.turn_states, caster.spell_slots))
    for invalid in [[], [*first_ids, extra_id], [extra_id, extra_id], ['unrelated-turn']]:
        with pytest.raises(FeatherFallError):
            begin_combat_feather_fall(session, combat, caster, snapshot, invalid,
                cast_id='g1:first', target_entities=targets)
    assert (session.game_state, combat.turn_states, caster.spell_slots) == saved
    payment = begin_combat_feather_fall(session, combat, caster, snapshot, first_ids,
        cast_id='g1:first', target_entities=targets)
    assert payment['target_ids'] == first_ids
    assert caster.spell_slots == {'1st': 1}
    session.game_state = json.loads(json.dumps(session.game_state))
    for invalid in [[extra_id], list(reversed(first_ids))]:
        with pytest.raises(FeatherFallError):
            require_combat_feather_fall_payment(session, combat, 'g1:first', caster.id, snapshot, invalid, payment)
    resolved = finish_combat_feather_fall(session, combat, caster, snapshot, first_ids,
        cast_id='g1:first', target_entities=targets, payment=payment)
    assert [row['character_id'] for row in resolved['feather_fall_descents']] == first_ids
    assert all(row['protected'] for row in resolved['feather_fall_descents'])
    remaining = prepare_combat_feather_fall_group(session, combat, events[5:], [extra],
        group_id='g1', cast_id='g1:next')
    rescue = begin_combat_feather_fall(session, combat, extra, remaining, [extra_id],
        cast_id='g1:next', target_entities=[extra])
    effect = finish_combat_feather_fall(session, combat, extra, remaining, [extra_id],
        cast_id='g1:next', target_entities=[extra], payment=rescue)
    assert [row['character_id'] for row in effect['feather_fall_descents']] == [extra_id]
    assert extra.spell_slots == {'1st': 0} and caster.spell_slots == {'1st': 1}
    assert set(session.game_state[KEY]['casts']) == {'g1:first','g1:next'}
    assert session.game_state[KEY]['combat_binding']['cast_ids'] == ['g1:first','g1:next']
