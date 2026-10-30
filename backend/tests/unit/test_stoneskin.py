from copy import deepcopy
from types import SimpleNamespace

import pytest
from fastapi import HTTPException

from services.rule_support_service import spell_support
from services.stoneskin_service import apply_stoneskin
from services.concentration_identity_service import INSTANCE_KEY


@pytest.mark.parametrize('name', ['Stoneskin', '石皮', '石皮术'])
def test_all_core_aliases_remain_gated_even_without_catalog_metadata(name):
    support = spell_support(name, {})
    assert support['status'] == 'unsupported' and support['combat_mode'] == 'unavailable'


@pytest.mark.parametrize('instance', [{}, {'id': 'old-cast', 'spell_name': '祝福'}])
def test_missing_or_stale_concentration_instance_cannot_create_permanent_effect(instance):
    caster = SimpleNamespace(id='caster', concentration='石皮', class_resources={INSTANCE_KEY: instance})
    target = SimpleNamespace(id='target', conditions=[], condition_durations={}, class_resources={})
    before = deepcopy((vars(caster), vars(target)))
    with pytest.raises(HTTPException) as error:
        apply_stoneskin(caster, target, spell_level=4)
    assert error.value.status_code == 409
    assert (vars(caster), vars(target)) == before
