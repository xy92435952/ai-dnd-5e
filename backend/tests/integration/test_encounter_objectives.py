import json
from pathlib import Path
from types import SimpleNamespace
import pytest
from pydantic import ValidationError
from sqlalchemy import select
from models import CombatState
from schemas.authored_module import AuthoredModule
from schemas.encounter_objective import EncounterObjective
from services.encounter_objectives import objective_progress
from services.game_combat_setup_service import init_combat
from api.combat._shared import _build_combat_snapshot

PACKAGE = Path(__file__).resolve().parents[3] / 'examples/modules/the-last-beacon.json'


@pytest.mark.parametrize('definition', [
    {'kind':'hold_rounds'}, {'kind':'hold_rounds','rounds':True},
    {'kind':'hold_rounds','rounds':2,'cells':[{'x':1,'y':1}]},
    {'kind':'reach_zone','cells':[{'x':20,'y':1}]},
    {'kind':'reach_zone','cells':[{'x':1,'y':1},{'x':1,'y':1}]},
])
def test_invalid_objectives_rejected(definition):
    with pytest.raises(ValidationError): EncounterObjective(id='escape', title='撤退', **definition)


def test_zone_counts_original_participants_and_requires_conscious_presence():
    combat = SimpleNamespace(grid_data={'_authored_objective': {'definition': {
        'id':'zone', 'title':'抵达出口', 'kind':'reach_zone', 'cells':[{'x':2,'y':2}]},
        'participant_ids':['a','b']}}, entity_positions={'a':{'x':2,'y':2},'b':{'x':2,'y':2}}, round_number=5)
    entities = {'a':{'hp_current':3},'b':{'hp_current':0}}
    assert objective_progress(combat, entities)['current'] == 1
    assert not objective_progress(combat, entities)['condition_met']
    entities['b']['hp_current'] = 1
    assert objective_progress(combat, entities)['condition_met']
    del entities['b']
    assert objective_progress(combat, entities) is None


async def test_author_objective_survives_reload_and_snapshot_does_not_end_combat(
    db_session, sample_session, sample_module, sample_character,
):
    authored = json.loads(PACKAGE.read_text(encoding='utf-8'))
    authored['content']['scenes'][1]['objective'] = {'id':'hold', 'title':'等待援军', 'kind':'hold_rounds', 'rounds':2}
    sample_module.parsed_content = AuthoredModule.model_validate(authored).content.model_dump(mode='json')
    sample_session.game_state = {'location_graph': {'current_location_id':'tower'}}
    await init_combat(session=sample_session, initial_enemies=[{'monster_id':'loy','name':'洛伊'}],
                      characters=[sample_character], module=sample_module, db=db_session)
    combat = await db_session.scalar(select(CombatState).where(CombatState.session_id == sample_session.id))
    await db_session.commit()
    await db_session.refresh(combat)
    snapshot = await _build_combat_snapshot(db_session, sample_session, combat)
    assert snapshot['objective_progress']['current'] == 0
    combat.round_number = 3
    await db_session.commit()
    snapshot = await _build_combat_snapshot(db_session, sample_session, combat)
    assert snapshot['objective_progress']['condition_met']
    assert snapshot['objective_progress']['scope'] == 'progress_only'
    assert sample_session.combat_active


async def test_zone_targets_use_battlefield_keys_and_preserve_existing_terrain(
    db_session, sample_session, sample_module, sample_character, monkeypatch,
):
    authored = json.loads(PACKAGE.read_text(encoding='utf-8'))
    authored['content']['scenes'][1]['objective'] = {
        'id': 'exit', 'title': '抵达出口', 'kind': 'reach_zone',
        'cells': [{'x': 18, 'y': 5}, {'x': 18, 'y': 6}],
    }
    sample_module.parsed_content = AuthoredModule.model_validate(authored).content.model_dump(mode='json')
    sample_session.game_state = {'location_graph': {'current_location_id': 'tower'}}
    hazard = {'terrain': 'hazard', 'label': '火堆'}
    monkeypatch.setattr('services.game_combat_setup_service._grid_data_from_encounter_template',
                        lambda _: {'18_5': dict(hazard)})
    await init_combat(session=sample_session, initial_enemies=[{'monster_id': 'loy', 'name': '洛伊'}],
                      characters=[sample_character], module=sample_module, db=db_session)
    await db_session.commit()
    combat = await db_session.scalar(select(CombatState).where(CombatState.session_id == sample_session.id))
    await db_session.refresh(combat)
    snapshot = await _build_combat_snapshot(db_session, sample_session, combat)
    assert snapshot['grid_data']['18_6'] == {'terrain': 'objective', 'label': '抵达出口'}
    assert snapshot['grid_data']['18_5'] == hazard
    assert snapshot['objective_progress']['target'] == 1
