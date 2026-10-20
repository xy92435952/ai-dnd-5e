import json
from pathlib import Path
from types import SimpleNamespace
import pytest
from pydantic import ValidationError
from schemas.authored_module import AuthoredModule
from services.combat_battlefield_brief import battlefield_brief, objective_aware_enemy_decision
from services.combat_grid_service import ai_move_toward
from services.combat_movement_cost_service import build_movement_cost_breakdown, movement_blocked_cells

PACKAGE = Path(__file__).resolve().parents[3] / 'examples/modules/mine-evacuation.json'


def test_mine_package_is_importable_and_has_authoritative_terrain():
    module = AuthoredModule.model_validate_json(PACKAGE.read_text(encoding='utf-8'))
    scene = module.content.scenes[0]
    assert scene.objective.rounds == 3 and scene.battlefield.theme == 'mine'
    assert len(scene.objective.cells) >= module.content.recommended_party_size


@pytest.mark.parametrize('change', ['reward', 'wall', 'duplicate'])
def test_author_rejects_unresolvable_rewards_or_inaccessible_cells(change):
    module = json.loads(PACKAGE.read_text(encoding='utf-8'))
    scene = module['content']['scenes'][0]
    if change == 'reward':
        scene['objective']['reward_ids'] = ['nonexistent']
    elif change == 'wall':
        scene['battlefield']['cells'].append({'x': 1, 'y': 4, 'terrain': 'wall', 'label': '堵死出口'})
    else:
        scene['battlefield']['cells'].append(scene['battlefield']['cells'][0])
    with pytest.raises(ValidationError):
        AuthoredModule.model_validate(module)


def test_ai_cannot_walk_through_walls_or_spend_more_than_budget():
    grid = {'3_3': {'terrain': 'wall'}, '3_4': {'terrain': 'difficult'}, '4_3': {'terrain': 'hazard'}}
    positions = {'a': {'x': 2, 'y': 3}, 'b': {'x': 8, 'y': 3}}
    result = ai_move_toward(positions['a'], positions['b'], 3, positions, 'a', grid_data=grid)
    if result:
        assert not movement_blocked_cells(grid, positions['a'], result)
        cost = build_movement_cost_breakdown(grid, positions['a'], result)
        assert cost['movement_cost'] == result['steps'] <= 3
        assert all(c['cell'] != '4_3' for c in cost['path'])
    sealed = {f'{x}_{y}': 'wall' for x in range(1, 4) for y in range(2, 5) if (x, y) != (2, 3)}
    assert ai_move_toward(positions['a'], positions['b'], 6, positions, 'a', grid_data=sealed) is None


def test_exit_interception_avoids_total_cover_and_preserves_healing_decisions():
    combat = SimpleNamespace(round_number=4, entity_positions={}, grid_data={
        '2_2': 'total_cover',
        '_authored_objective': {'definition': {'id': 'exit', 'title': '撤离', 'kind': 'reach_zone',
            'resolution': 'automatic', 'cells': [{'x': 0, 'y': 2}], 'success_text': 'secret', 'reward_ids': ['hidden']},
            'participant_ids': ['near', 'visible']}})
    characters = [{'id': 'near', 'name': '近处', 'hp_current': 12}, {'id': 'visible', 'name': '可见', 'hp_current': 12}]
    positions = {'enemy': {'x': 3, 'y': 2}, 'near': {'x': 1, 'y': 2}, 'visible': {'x': 3, 'y': 4}}
    args = dict(combat=combat, actor={'id': 'enemy'}, characters=characters, positions=positions)
    result = objective_aware_enemy_decision(**args, decision={'action_type': 'attack', 'target_id': 'near'})
    assert result['target_id'] == 'visible'
    healing = {'action_type': 'spell', 'action_name': 'Cure Wounds'}
    assert objective_aware_enemy_decision(**args, decision=healing) == healing
    brief = json.dumps(battlefield_brief(combat, characters))
    assert 'secret' not in brief and 'hidden' not in brief
