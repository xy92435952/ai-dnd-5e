"""Cast identity migration must not confuse reading a legacy save with casting."""
from copy import deepcopy
from types import SimpleNamespace

import pytest

from services.concentration_identity_service import (
    INSTANCE_KEY, CHECK_KEY, bind_concentration_check, record_concentration_transition,
    saved_concentration_replaced, public_class_resources,
)


@pytest.mark.parametrize('npc', [False, True])
def test_legacy_adoption_same_cast_and_same_name_recast(npc):
    fields = dict(concentration='Bless', class_resources={'indomitable_remaining': 1})
    entity = fields if npc else SimpleNamespace(**fields)
    check = {'spell_name': 'Bless'}
    bind_concentration_check(entity, check)
    again = {}
    bind_concentration_check(entity, again)
    assert check[CHECK_KEY] == again[CHECK_KEY]
    assert not saved_concentration_replaced(entity, check)
    assert not saved_concentration_replaced(entity, {'spell_name': 'Bless'})
    record_concentration_transition(entity, 'Bless')
    assert saved_concentration_replaced(entity, check)
    assert saved_concentration_replaced(entity, {'spell_name': 'Bless'})
    assert public_class_resources(entity) == {'indomitable_remaining': 1}
    fresh = {}
    bind_concentration_check(entity, fresh)
    assert not saved_concentration_replaced(entity, fresh)


def test_resource_reset_is_not_proof_of_replacement():
    entity = SimpleNamespace(concentration='Bless', class_resources={})
    check = {}
    bind_concentration_check(entity, check)
    entity.class_resources = {'indomitable_remaining': 1}
    assert not saved_concentration_replaced(entity, check)


def test_ended_identity_retained_but_unrelated_manual_name_drift_is_not_authoritative():
    entity = SimpleNamespace(concentration='Bless', class_resources={})
    check = {}
    bind_concentration_check(entity, check)
    entity.concentration = 'Haste'
    assert not saved_concentration_replaced(entity, check)
    entity.concentration = None
    record_concentration_transition(entity, None)
    assert saved_concentration_replaced(entity, check)


def test_public_projection_cleans_nested_receipts_without_mutating_save():
    from api.combat._shared import _public_spell_save_prompt
    payload = {'class_resources': {INSTANCE_KEY: {'id': 'private'}, 'uses': 1,
            'condition_sources': {'blessed': [{'condition_clock': {'version': 1, 'duration': 2}}]}},
        'results': [{'check': {CHECK_KEY: 'private', 'd20': 1}}]}
    original = deepcopy(payload)
    public = _public_spell_save_prompt(payload)
    assert public == {'class_resources': {'uses': 1}, 'results': [{'check': {'d20': 1}}]}
    assert payload == original
