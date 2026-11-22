from copy import deepcopy
from types import SimpleNamespace

import pytest

from services.feather_fall_service import (
    FeatherFallError, build_feather_fall_reaction_option, resolve_feather_fall_reaction,
)


@pytest.mark.parametrize('cls,subclass,level,known,prepared,book', [
    ('Fighter', 'Champion', 3, ['Feather Fall'], [], []),
    ('Rogue', 'Thief', 3, ['Feather Fall'], [], []),
    ('Fighter', 'Eldritch Knight', 2, ['Feather Fall'], [], []),
    ('Rogue', 'Arcane Trickster', 2, ['Feather Fall'], [], []),
    ('Fighter', 'Eldritch Knight', 3, [], ['Feather Fall'], []),
    ('Rogue', 'Arcane Trickster', 3, [], [], ['Feather Fall']),
])
def test_third_caster_requires_eligible_subclass_level_and_actually_learned_spell(
    cls, subclass, level, known, prepared, book,
):
    caster = SimpleNamespace(id='third-caster', char_class=cls, subclass=subclass, level=level,
        known_spells=known, prepared_spells=prepared, spellbook=book,
        class_resources={}, spell_slots={'1st': 2}, equipment={'gear': ['Small Feather']})
    event = {'damage_type': 'fall', 'final_damage': 6}
    original = deepcopy(vars(caster))
    assert build_feather_fall_reaction_option(caster, event) is None
    reaction = {}
    with pytest.raises(FeatherFallError):
        resolve_feather_fall_reaction(caster=caster, fall_event=event, reaction_state=reaction)
    assert vars(caster) == original and reaction == {}
