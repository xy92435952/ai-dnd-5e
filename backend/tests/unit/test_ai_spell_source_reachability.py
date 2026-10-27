"""Fresh allied AI casts cannot fabricate a human defender by targeting an ally."""
from copy import deepcopy
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from services import combat_ai_spell_service as spells
from services.dnd_rules import calc_derived
from services.spell_service import spell_service


@pytest.mark.parametrize('name,level', [('灼热射线', 2), ('魔法飞弹', 1)])
async def test_real_ai_spell_admission_rejects_allied_human_before_cost_and_roll(monkeypatch, name, level):
    scores = {'str': 10, 'dex': 10, 'con': 10, 'int': 16, 'wis': 10, 'cha': 10}
    caster = SimpleNamespace(id='ally', name='Allied wizard', char_class='Wizard', subclass=None,
        level=5, ability_scores=scores, derived=calc_derived('Wizard', 5, scores), class_resources={},
        conditions=[], condition_durations={}, concentration=None, equipment={}, feats=[],
        known_spells=[name], spell_slots={'1st': 2, '2nd': 2})
    ward = {'id': 'human', 'hp_current': 30, 'conditions': [], 'class_resources': {'indomitable_remaining': 1}}
    enemy = {'id': 'foe', 'hp_current': 30, 'conditions': []}
    session = SimpleNamespace(id='session', game_state={'enemies': [enemy]})
    original = deepcopy(caster.spell_slots), deepcopy(ward), deepcopy(enemy)
    guard = Mock(wraps=spells._has_valid_ai_damage_target)
    monkeypatch.setattr(spells, '_has_valid_ai_damage_target', guard)
    def forbidden(*args, **kwargs):
        raise AssertionError('Invalid allied AI target must not roll or persist')
    result = await spells.resolve_ai_spell_action(None, session=session, actor_name=caster.name,
        is_enemy=False, caster=caster, actor_derived=caster.derived, decided_target_id=ward['id'],
        decided_reason='reachability audit', decision={'action_type': 'spell', 'action_name': name, 'spell_level': level},
        state=session.game_state, enemies=[enemy], enemies_alive=[enemy], all_characters=[ward],
        spell_service_obj=spell_service, roll_dice_func=forbidden, flag_modified_func=forbidden)
    assert result is None and guard.call_count == 1
    assert guard.call_args.kwargs['is_enemy'] is False
    assert (caster.spell_slots, ward, enemy) == original
