"""Damage metadata is explicit persisted mechanics, not narrative inference."""
from copy import deepcopy
import pytest
from pydantic import ValidationError
from schemas.physical_damage import PhysicalDamage

BASE = {'version': 1, 'breaks': [{'id': 'crack', 'description': 'A crack',
        'dimensions_inches': [12.0, 0.0, 0.0], 'parts_present': True}]}


@pytest.mark.parametrize('invalid', ['unknown_version', 'bool_version', 'negative', 'nan', 'infinite', 'zero',
    'missing_dimension', 'string_dimension', 'duplicate_id', 'implicit_parts', 'extra_effect'])
def test_ambiguous_or_unbounded_damage_is_rejected(invalid):
    raw = deepcopy(BASE)
    row = raw['breaks'][0]
    if invalid == 'unknown_version': raw['version'] = 2
    if invalid == 'bool_version': raw['version'] = True
    if invalid == 'negative': row['dimensions_inches'][0] = -1.0
    if invalid == 'nan': row['dimensions_inches'][0] = float('nan')
    if invalid == 'infinite': row['dimensions_inches'][0] = float('inf')
    if invalid == 'zero': row['dimensions_inches'] = [0.0, 0.0, 0.0]
    if invalid == 'missing_dimension': row['dimensions_inches'] = [1.0, 2.0]
    if invalid == 'string_dimension': row['dimensions_inches'][0] = '1'
    if invalid == 'duplicate_id': raw['breaks'].append(deepcopy(row))
    if invalid == 'implicit_parts': row.pop('parts_present')
    if invalid == 'extra_effect': row['restore_magic'] = True
    with pytest.raises(ValidationError): PhysicalDamage.model_validate(raw)


def test_authored_damage_json_roundtrip_preserves_fractional_size_and_old_fields_are_optional():
    raw = deepcopy(BASE)
    raw['breaks'][0]['dimensions_inches'][0] = 12.01
    damage = PhysicalDamage.model_validate(raw)
    assert PhysicalDamage.model_validate_json(damage.model_dump_json()) == damage
    assert not damage.breaks[0].repaired
