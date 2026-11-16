"""Trusted author import supplies Shatter facts and preserves one world ledger."""
from copy import deepcopy
import json

import pytest
from sqlalchemy import select

from models import CombatState, Module, Session
from services.game_combat_setup_service import init_combat
from services.gameplay_domain import read_gameplay_state
from tests.integration.test_authored_module_import import auth, upload, upload_env  # noqa: F401
from tests.unit.test_firebolt_object import content

pytestmark = pytest.mark.integration


async def test_author_import_to_battle_preserves_typed_object_damage_and_inorganic_body(
        client, db_session, sample_user, sample_character, upload_env):
    raw = content()
    raw['monsters'][0].update(hp=20, ac=12, cr='1/4', inorganic_body=True)
    raw['gameplay_world']['entities']['crate']['object_combat'].update(
        magical=False, thunder_response='resistant')
    package = {'format': 'ai-dnd-5e.module', 'schema_version': 1, 'ruleset_id': 'dnd5e-2014',
        'name': 'Trusted Shatter scene', 'content': raw}
    uploaded = await upload(client, sample_user, json.dumps(package).encode())
    assert uploaded.status_code == 200, uploaded.text
    module = await db_session.get(Module, uploaded.json()['id'])
    created = await client.post('/game/sessions', headers=auth(sample_user), json={
        'module_id': module.id, 'player_character_id': sample_character.id, 'companion_ids': []})
    assert created.status_code == 200, created.text
    session = await db_session.get(Session, created.json()['session_id'])
    await init_combat(session=session, initial_enemies=[{'monster_id': 'guard', 'name': 'Guard'}],
        characters=[sample_character], module=module, db=db_session)
    await db_session.commit()
    combat = await db_session.scalar(select(CombatState).where(CombatState.session_id == session.id))
    assert session.game_state['enemies'][0]['inorganic_body'] is True
    from services.combat_area_object_service import prepare_shatter_object_targets, apply_shatter_object_damage
    snapshot, = prepare_shatter_object_targets(session, combat, ['crate'])
    result = apply_shatter_object_damage(session, combat, snapshot, damage=7, application_id='original-area')
    assert result['damage_type'] == 'thunder' and result['damage'] == 3
    assert result['hp_current'] == 15 and not result['burning'] and not result['ignited']
    await db_session.commit()
    await db_session.refresh(session)
    saved = deepcopy(session.game_state)
    assert apply_shatter_object_damage(session, combat, snapshot, damage=7, application_id='original-area') == result
    assert session.game_state == saved
    await init_combat(session=session, initial_enemies=[{'monster_id': 'guard', 'name': 'Guard'}],
        characters=[sample_character], module=module, db=db_session)
    await db_session.commit()
    assert read_gameplay_state(session).world.entities['crate'].object_combat.hp_current == 15
    response = await client.get(f'/game/sessions/{session.id}', headers=auth(sample_user))
    assert response.status_code == 200, response.text
    assert 'inorganic_body' not in response.text and 'thunder_response' not in response.text
