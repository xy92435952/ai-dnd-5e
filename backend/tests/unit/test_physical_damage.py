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


@pytest.mark.parametrize('position', [{'x': True, 'y': 0}, {'x': '1', 'y': 0}, {'x': -1, 'y': 0},
    {'x': 200, 'y': 0}, {'x': 1, 'y': 0, 'z': float('nan')}, {'x': 1, 'y': 0, 'z': -1}])
def test_touch_positions_require_bounded_explicit_coordinates(position):
    from schemas.physical_damage import TouchPosition
    with pytest.raises(ValidationError): TouchPosition.model_validate(position)


def test_narrative_cannot_author_or_reset_damage_but_module_world_can():
    from schemas.gameplay import WorldEntity, WorldState, WorldPatch
    entity = WorldEntity(id='broken-door', kind='object', name='Door', physical_damage=BASE)
    world = WorldState(entities={entity.id: entity})
    assert WorldState.model_validate_json(world.model_dump_json()).entities[entity.id].physical_damage is not None
    with pytest.raises(ValidationError): WorldPatch(entities=[entity])
    assert WorldPatch(entities=[WorldEntity(id=entity.id, kind=entity.kind, name=entity.name)]).entities[0].physical_damage is None


@pytest.mark.parametrize('version', [1, 6])
def test_world_targets_reject_version_one_and_unknown_executors(version):
    from schemas.long_casting import LongCastingExecution
    with pytest.raises(ValidationError):
        LongCastingExecution(kind='mending', version=version,
            target={'kind': 'world', 'entity_id': 'door', 'break_id': 'crack'}, target_snapshot={}, original_request={})


@pytest.mark.parametrize('version', [2, 3, 4, 5])
def test_supported_world_executor_versions_roundtrip_without_inferred_contact(version):
    from schemas.long_casting import LongCastingExecution
    source={'id':'class:Wizard','spellcasting_class':'Wizard','ability':'int'} if version>=4 else None
    record=LongCastingExecution(kind='mending',version=version,learning_source=source,
        target={'kind':'world','entity_id':'door','break_id':'crack'},target_snapshot={},original_request={})
    assert LongCastingExecution.model_validate_json(record.model_dump_json()).contacts == []


@pytest.mark.parametrize('invalid', ['old_version', 'distant', 'duplicate', 'unbounded', 'extra', 'missing_source'])
def test_casting_contacts_cannot_expand_legacy_or_remote_executor_permissions(invalid):
    from schemas.long_casting import LongCastingExecution
    contact={'target_key':'world:door','holder_id':'door','frame':'a'*64,
             'origin':{'x':1,'y':1},'destination':{'x':2,'y':1}}
    raw={'kind':'mending','version':5,'learning_source':{'id':'class:Wizard','spellcasting_class':'Wizard','ability':'int'},
         'target':{'kind':'world','entity_id':'door','break_id':'crack'},'target_snapshot':{},'original_request':{},
         'contacts':[contact]}
    if invalid=='old_version': raw['version']=4
    if invalid=='distant': raw.update(metamagic='distant',sorcery_points_paid=1)
    if invalid=='duplicate': raw['contacts'].append(deepcopy(contact))
    if invalid=='unbounded': contact['destination']['x']=200
    if invalid=='extra': contact['grants_sight']=True
    if invalid=='missing_source': raw['learning_source']=None
    with pytest.raises(ValidationError): LongCastingExecution.model_validate(raw)
