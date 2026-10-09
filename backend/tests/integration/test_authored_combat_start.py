import json
from pathlib import Path
from types import SimpleNamespace

import pytest
from pydantic import ValidationError
from sqlalchemy import select

from models import CombatState
from schemas.authored_module import AuthoredModule
from services.game_combat_setup_service import init_combat, _authored_start_positions
from services.location_graph_service import build_location_graph_from_module

PACKAGE = Path(__file__).resolve().parents[3] / 'examples/modules/the-last-beacon.json'


async def test_explicit_monster_trigger_uses_current_authored_formation_without_extra_foes(
    db_session, sample_session, sample_module, sample_character,
):
    parsed = AuthoredModule.model_validate_json(PACKAGE.read_text(encoding='utf-8')).content.model_dump(mode='json')
    from services.authored_module_service import authored_rag_chunks
    assert 'combat_start' not in json.dumps(authored_rag_chunks(parsed))
    sample_module.parsed_content = parsed
    graph = build_location_graph_from_module(parsed)
    graph['current_location_id'] = 'tower'
    sample_session.game_state = {'location_graph': graph}
    await init_combat(session=sample_session, initial_enemies=[{'monster_id':'loy','name':'洛伊'}],
        characters=[sample_character],module=sample_module,db=db_session)
    combat = (await db_session.execute(select(CombatState).where(CombatState.session_id == sample_session.id))).scalar_one()
    enemies = sample_session.game_state['enemies']
    assert len(enemies) == 1
    assert enemies[0]['hp_max'] == 7
    assert combat.entity_positions == {sample_character.id:{'x':8,'y':4},enemies[0]['id']:{'x':9,'y':5}}
    assert enemies[0]['visual']['asset_id'] == 'monster-bandit-v1'
    # Moving elsewhere or spawning a different/extra enemy must not reuse this formation.
    party = [sample_character]
    assert _authored_start_positions({'location_graph':{'current_location_id':'harbor'}},sample_module,party,enemies) is None
    assert _authored_start_positions(sample_session.game_state,sample_module,party,[*enemies,{**enemies[0],'id':'second'}]) is None
    assert _authored_start_positions(sample_session.game_state,sample_module,party,[{'id':'other','source_monster_id':'unrelated'}]) is None
    assert _authored_start_positions(sample_session.game_state,sample_module,[SimpleNamespace(id=str(n)) for n in range(7)],enemies) is None


@pytest.mark.parametrize('invalid', ['outside','overlap','unknown_monster','empty','coerced'])
def test_invalid_authored_formation_is_rejected(invalid):
    package = json.loads(PACKAGE.read_text(encoding='utf-8'))
    layout = package['content']['scenes'][1]['combat_start']
    if invalid == 'outside': layout['party'][0]['x'] = 20
    if invalid == 'overlap': layout['enemies']['loy'][0] = dict(layout['party'][0])
    if invalid == 'unknown_monster': layout['enemies']['unknown'] = layout['enemies'].pop('loy')
    if invalid == 'empty': layout['enemies']['loy'] = []
    if invalid == 'coerced': layout['party'][0]['x'] = '8'
    with pytest.raises(ValidationError): AuthoredModule.model_validate(package)
