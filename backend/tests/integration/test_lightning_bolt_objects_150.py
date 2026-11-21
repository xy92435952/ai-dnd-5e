"""Trusted author import and transactional Lightning Bolt ignition, not area geometry."""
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


async def test_author_lightning_bolt_ignition_rollback_reentry_and_public_get(
        client, db_session, sample_user, sample_character, upload_env, monkeypatch):
    from services.combat_lightning_bolt_object_service import prepare_lightning_bolt_object_targets, apply_lightning_bolt_ignition
    raw = content()
    raw['monsters'][0].update(hp=20, ac=12, cr='1/4')
    raw['gameplay_world']['entities']['crate']['object_combat'].update(magical=True, fire_response='immune')
    package = {'format': 'ai-dnd-5e.module', 'schema_version': 1, 'ruleset_id': 'dnd5e-2014',
        'name': 'Trusted Lightning Bolt ignition scene', 'content': raw}
    uploaded = await upload(client, sample_user, json.dumps(package).encode())
    assert uploaded.status_code == 200, uploaded.text
    module = await db_session.get(Module, uploaded.json()['id'])
    response = await client.post('/game/sessions', headers=auth(sample_user), json={
        'module_id': module.id, 'player_character_id': sample_character.id, 'companion_ids': []})
    assert response.status_code == 200, response.text
    sid = response.json()['session_id']
    session = await db_session.get(Session, sid)
    await init_combat(session=session, initial_enemies=[{'monster_id': 'guard', 'name': 'Guard'}],
        characters=[sample_character], module=module, db=db_session)
    await db_session.commit()
    combat = await db_session.scalar(select(CombatState).where(CombatState.session_id == sid))
    snapshot, = prepare_lightning_bolt_object_targets(session, combat, ['crate'])
    assert snapshot['kind'] == 'lightning_bolt_ignition'
    original_enemies, original_turns = deepcopy(session.game_state['enemies']), deepcopy(combat.turn_states)
    from services import dnd_rules
    with monkeypatch.context() as no_dice:
        no_dice.setattr(dnd_rules, 'roll_dice', lambda *_: pytest.fail('Ignition does not roll damage or saves'))
        apply_lightning_bolt_ignition(session, combat, snapshot, application_id='rolled-back-lightning_bolt')
        await db_session.flush()
        await db_session.rollback()
        await db_session.refresh(session)
        await db_session.refresh(combat)
        original = read_gameplay_state(session).world.entities['crate'].object_combat
        assert original.hp_current == 18 and not original.burning and not original.applications
        result = apply_lightning_bolt_ignition(session, combat, snapshot, application_id='committed-lightning_bolt')
        await db_session.commit()
        await db_session.refresh(session)
        saved = deepcopy(session.game_state)
        assert apply_lightning_bolt_ignition(session, combat, snapshot, application_id='committed-lightning_bolt') == result
        assert session.game_state == saved
    assert session.game_state['enemies'] == original_enemies and combat.turn_states == original_turns
    await db_session.refresh(sample_character)
    await db_session.refresh(module)
    await init_combat(session=session, initial_enemies=[{'monster_id': 'guard', 'name': 'Guard'}],
        characters=[sample_character], module=module, db=db_session)
    await db_session.commit()
    profile = read_gameplay_state(session).world.entities['crate'].object_combat
    assert profile.burning and profile.hp_current == 18 and len(profile.applications) == 1
    await db_session.refresh(sample_user)
    response = await client.get(f'/game/sessions/{sid}', headers=auth(sample_user))
    assert response.status_code == 200, response.text
    assert 'committed-lightning_bolt' not in response.text and 'snapshot_fingerprint' not in response.text
    assert 'lightning_bolt_ignition' not in response.text
