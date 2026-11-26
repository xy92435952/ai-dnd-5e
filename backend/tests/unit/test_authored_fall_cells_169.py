"""Only validated current-scene author facts may create a combat drop ledger."""
from copy import deepcopy
from types import SimpleNamespace

import pytest
from pydantic import ValidationError

from schemas.authored_module import AuthoredCombatStart, AuthoredModule, CombatStartCell
from schemas.battlefield import BattlefieldCell
from services.game_combat_setup_service import (
    _authored_battlefield, _authored_start_positions, _grid_data_from_encounter_template,
)


def drop(**changes):
    return {'x': 3, 'y': 1, 'terrain': 'drop', 'label': 'Broken platform',
        'fall_from_z_ft': 20, 'landing_z_ft': 0, **changes}


def module():
    return SimpleNamespace(file_type='json', parsed_content={
        'authored_schema_version': 1, 'ruleset_id': 'dnd5e-2014',
        'setting': 'Tower', 'plot_summary': 'A known platform.',
        'monsters': [{'id': 'guard', 'name': 'Guard'}],
        'scenes': [{'id': 'ledge', 'name': 'Ledge', 'description': 'An explicit drop.', 'order': 0,
            'battlefield': {'cells': [drop(), {'x': 4, 'y': 2, 'terrain': 'wall', 'label': 'Wall'}]},
            'combat_start': {'party': [{'x': 2, 'y': 1, 'z': 20}],
                             'enemies': {'guard': [{'x': 10, 'y': 1}]}}},
            {'id': 'other', 'name': 'Other', 'description': 'A different site.', 'order': 1,
             'battlefield': {'cells': [drop(fall_from_z_ft=100)]}}]})


def test_formal_author_accepts_drop_and_schema_exposes_explicit_feet():
    content = deepcopy(module().parsed_content)
    content.pop('authored_schema_version')
    content.pop('ruleset_id')
    parsed = AuthoredModule.model_validate({'format': 'ai-dnd-5e.module', 'schema_version': 1,
        'ruleset_id': 'dnd5e-2014', 'name': 'Falling platform', 'content': content})
    cell = parsed.content.scenes[0].battlefield.cells[0]
    assert cell.fall_from_z_ft == 20 and cell.landing_z_ft == 0
    assert parsed.content.scenes[0].combat_start.party[0].z == 20
    schema = AuthoredModule.model_json_schema()['$defs']
    assert 'drop' in schema['BattlefieldCell']['properties']['terrain']['enum']
    assert 'fall_from_z_ft' in schema['BattlefieldCell']['properties']
    assert 'landing_z_ft' in schema['BattlefieldCell']['properties']
    assert 'z' in schema['CombatStartCell']['properties']


@pytest.mark.parametrize('changes', [
    {'fall_from_z_ft': None}, {'landing_z_ft': None},
    {'fall_from_z_ft': True}, {'landing_z_ft': False},
    {'fall_from_z_ft': '20'}, {'fall_from_z_ft': float('inf')},
    {'landing_z_ft': float('nan')}, {'landing_z_ft': -1},
    {'fall_from_z_ft': 0}, {'landing_z_ft': 21},
    {'terrain': 'hazard'}, {'damage_dice': '2d6', 'damage_type': 'bludgeoning'},
])
def test_drop_rejects_missing_untrusted_or_non_drop_height_facts(changes):
    with pytest.raises(ValidationError):
        BattlefieldCell.model_validate(drop(**changes))


@pytest.mark.parametrize('height', [True, '20', -1, float('inf'), float('nan'), 10001])
def test_author_start_height_is_strict_finite_and_bounded(height):
    with pytest.raises(ValidationError):
        CombatStartCell.model_validate({'x': 2, 'y': 1, 'z': height})


def test_loader_keeps_private_drop_separate_from_visible_cells_and_current_scene_only():
    authored = module()
    state = {'location_graph': {'current_location_id': 'ledge'}}
    before = deepcopy(authored.parsed_content)
    grid = _authored_battlefield(authored, state)
    assert grid['_authored_fall_cells'] == {'3_1': {
        'terrain': 'drop', 'label': 'Broken platform', 'fall_from_z_ft': 20, 'landing_z_ft': 0}}
    assert grid['3_1'] == {'terrain': 'drop', 'label': 'Broken platform', 'description': ''}
    assert grid['4_2']['terrain'] == 'wall'
    assert authored.parsed_content == before
    assert _authored_battlefield(authored, {'location_graph': {'current_location_id': 'unknown'}}) == {}
    assert _authored_battlefield(authored, {'location_graph': {'current_location_id': 'other'}})[
        '_authored_fall_cells']['3_1']['fall_from_z_ft'] == 100


@pytest.mark.parametrize('fault', ['file_type', 'version', 'ruleset'])
def test_model_or_wrong_version_cannot_create_trusted_fall_or_start_height(fault):
    authored = module()
    if fault == 'file_type':
        authored.file_type = 'txt'
    elif fault == 'version':
        authored.parsed_content['authored_schema_version'] = True
    else:
        authored.parsed_content['ruleset_id'] = 'other-rules'
    state = {'location_graph': {'current_location_id': 'ledge'}}
    assert '_authored_fall_cells' not in _authored_battlefield(authored, state)
    assert _authored_start_positions(state, authored, [SimpleNamespace(id='hero')],
        [{'id': 'enemy', 'source_monster_id': 'guard'}]) is None


def test_authored_start_keeps_explicit_height_and_old_xy_output_exact():
    authored = module()
    state = {'location_graph': {'current_location_id': 'ledge'}}
    actors, enemies = [SimpleNamespace(id='hero')], [{'id': 'enemy', 'source_monster_id': 'guard'}]
    assert _authored_start_positions(state, authored, actors, enemies) == {
        'hero': {'x': 2, 'y': 1, 'z': 20}, 'enemy': {'x': 10, 'y': 1}}
    authored.parsed_content['scenes'][0]['combat_start']['party'][0].pop('z')
    old_layout = deepcopy(authored.parsed_content['scenes'][0]['combat_start'])
    old_layout['objects'] = {'crate': {'x': 7, 'y': 2}}
    # Object position bindings hash this plain nested dump, without exclude_none.
    assert AuthoredCombatStart.model_validate(old_layout).model_dump(mode='json') == old_layout
    for height in (0, 10000):
        assert CombatStartCell.model_validate({'x': 2, 'y': 1, 'z': height}).model_dump()['z'] == height
    authored.file_type = 'txt'
    assert _authored_start_positions(state, authored, actors, enemies) == {
        'hero': {'x': 2, 'y': 1}, 'enemy': {'x': 10, 'y': 1}}


def test_loose_features_cannot_forge_private_drop_ledger_or_override_formal_facts():
    forged = {'3_1': {'fall_from_z_ft': 999, 'landing_z_ft': 0}}
    grid = _grid_data_from_encounter_template({'id': 'model-template',
        '_authored_fall_cells': forged,
        'terrain': [{**drop(fall_from_z_ft=999), 'cells': ['3_1'], '_authored_fall_cells': forged},
                    {'cells': ['_authored_fall_cells'], **forged}]})
    assert '_authored_fall_cells' not in grid
    grid.update(_authored_battlefield(module(), {'location_graph': {'current_location_id': 'ledge'}}))
    assert grid['_authored_fall_cells']['3_1']['fall_from_z_ft'] == 20
    assert 'fall_from_z_ft' not in grid['3_1']
