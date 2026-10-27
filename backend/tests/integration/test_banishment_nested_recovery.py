"""Nested saved children survive transaction faults and a new human operator."""
from copy import deepcopy
from datetime import datetime
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest

from api.auth import create_token
from api.combat._shared import _broadcast_combat
from models import User, SessionMember
from schemas.ws_events import CombatUpdate
from services.character_control_service import set_character_control, reconcile_control_change
from services.ws_manager import ws_manager
from tests.integration.test_ready_move_defenses import maneuver_battle, trip_battle, battle, answer  # noqa: F401
from tests.integration.test_banishment_nested_aftermath import stage as opportunity_stage, leave
from tests.integration.test_banishment_nested_spells import stage as spell_stage
from tests.integration.test_banishment_defense_recovery import mark_absent
from tests.integration.test_banishment_hit_protection_recovery import remove_position, forbid_roll

pytestmark = pytest.mark.integration


async def stage(client, db, fixture, dice, family, phase):
    session, combat, _, _, headers, *_ = fixture
    if phase == 'opportunity':
        case = await opportunity_stage(client, db, fixture, dice, family)
        await leave(db, fixture, case, 'victim', True)
        case.update(ward=case['victim'], key='pending_indomitable', prompt=case['pending'])
    else:
        case = await spell_stage(client, db, fixture, dice, family, phase)
        await mark_absent(db, session, combat, case['ward'])
        await remove_position(db, combat, case['ward'].id)
        if phase == 'ray':
            case['ward'].concentration = 'Web'
            await db.commit()
    case['answer'] = answer(combat, case['ward'], case['prompt'], 'shield' if phase == 'shield' else 'indomitable')
    case['headers'] = headers
    await db.refresh(combat)
    case['positions'], case['states'] = deepcopy(combat.entity_positions), deepcopy(combat.turn_states)
    case['resources'], case['slots'] = deepcopy(case['ward'].class_resources), deepcopy(case['ward'].spell_slots)
    return case


async def verify(client, db, fixture, case, owner):
    _, combat, hero, _, host, *_ = fixture
    result = await client.post(case['url']+'/reaction', headers=owner, json=case['answer'])
    assert result.status_code == 200 and not result.json().get('pending_save') and not result.json().get('pending_movement'), result.text
    assert (await client.post(case['url']+'/reaction', headers=owner, json=case['answer'])).json() == result.json()
    root_auth = owner if hero.id == case['ward'].id else host
    replay = await client.post(case['url']+case['endpoint'], headers=root_auth, json=case['root'])
    assert replay.status_code == 200 and not replay.json().get('pending_save') and not replay.json().get('pending_movement'), replay.text
    for item in (combat, case['ward']):
        await db.refresh(item)
    assert case['ward'].hp_current == case['hp']
    assert case['ward'].spell_slots == case['slots']
    assert case['ward'].class_resources.get('indomitable_remaining') == case['resources'].get('indomitable_remaining')
    assert case['ward'].id not in combat.entity_positions
    assert all(not state.get('pending_movement_continuation') for state in combat.turn_states.values())
    for actor_id, state in case['states'].items():
        assert combat.turn_states[actor_id].get('reaction_used') == state.get('reaction_used')


@pytest.mark.parametrize('family', ['normal', 'deep'])
@pytest.mark.parametrize('phase', ['opportunity', 'shield', 'ray'])
@pytest.mark.parametrize('fault', ['before', 'after'])
async def test_nested_absence_retries_after_commit_boundary(client, db_session, maneuver_battle,
        combat_server_dice, monkeypatch, family, phase, fault):
    from services import state_revision_service as revisions
    from services import combat_concentration_decision_service as concentration
    from services import combat_ray_aftermath_service as ray
    from services import combat_ai_spell_save_decision_service as spell
    from services import combat_reaction_move_continuation_service as movement
    from api.combat import reactions
    case = await stage(client, db_session, maneuver_battle, combat_server_dice, family, phase)
    original = revisions.commit_revisioned
    async def fail(db, session, **kwargs):
        if db.sync_session.info.get(revisions.COMBAT_BATCH_KEY):
            return await original(db, session, **kwargs)
        if fault == 'after':
            await original(db, session, **kwargs)
        raise RuntimeError('nested absence commit fault')
    monkeypatch.setattr('services.dnd_dice.random.randint', forbid_roll)
    with monkeypatch.context() as patch:
        for module in (revisions, concentration, ray, spell, movement, reactions):
            patch.setattr(module, 'commit_revisioned', fail)
        with pytest.raises(RuntimeError, match='nested absence commit fault'):
            await client.post(case['url']+'/reaction', headers=case['headers'], json=case['answer'])
    combat = maneuver_battle[1]
    await db_session.refresh(combat)
    assert bool(combat.turn_states[case['ward'].id].get(case['key'])) == (fault == 'before')
    if fault == 'before':
        assert combat.turn_states == case['states'] and combat.entity_positions == case['positions']
    await verify(client, db_session, maneuver_battle, case, case['headers'])


@pytest.mark.parametrize('phase', ['opportunity', 'shield', 'ray'])
async def test_deep_nested_child_follows_current_human_operator_in_http_and_ws(client, db_session,
        maneuver_battle, combat_server_dice, monkeypatch, sample_user, phase):
    session, combat, hero, _, host, *_ = maneuver_battle
    case = await stage(client, db_session, maneuver_battle, combat_server_dice, 'deep', phase)
    ward = case['ward']
    guest = User(id=str(uuid4()), username='nested-guest', password_hash='unused')
    db_session.add(guest)
    await db_session.flush()
    session.is_multiplayer, session.host_user_id = True, sample_user.id
    set_character_control(session, hero, user_id=sample_user.id)
    set_character_control(session, ward, user_id=guest.id)
    db_session.add_all([SessionMember(session_id=session.id, user_id=sample_user.id,
        character_id=hero.id if hero.id != ward.id else None, role='host', last_seen_at=datetime.utcnow()),
        SessionMember(session_id=session.id, user_id=guest.id, character_id=ward.id,
            role='player', last_seen_at=datetime.utcnow())])
    await reconcile_control_change(db_session, session)
    await db_session.commit()
    owner = {'Authorization': f'Bearer {create_token(guest.id, guest.username)}'}
    monkeypatch.setattr('services.dnd_dice.random.randint', forbid_roll)
    model = AsyncMock(side_effect=AssertionError('Saved continuation must not call a model'))
    monkeypatch.setattr('services.ai_combat_agent.get_ai_decision', model)
    visible = (await client.get(case['url'], headers=owner)).json()
    hidden = (await client.get(case['url'], headers=host)).json()
    assert visible['turn_states'][ward.id].get(case['key'])
    assert not hidden['turn_states'][ward.id].get(case['key'])
    assert case['key'] not in str(hidden)
    assert 'continuation' not in str(visible['turn_states'][ward.id].get(case['key']))
    assert (await client.post(case['url']+'/reaction', headers=host, json=case['answer'])).status_code == 403
    sent = AsyncMock()
    monkeypatch.setattr(ws_manager, 'send_to_user', sent)
    monkeypatch.setattr(ws_manager, 'online_users', AsyncMock(return_value=[sample_user.id, guest.id]))
    await _broadcast_combat(session, combat, CombatUpdate(action='reaction'), db=db_session)
    events = [(call.args[1], call.args[2]) for call in sent.await_args_list]
    assert any(case['key'] in str(data) for uid, data in events if uid == guest.id)
    assert all(case['key'] not in str(data) for uid, data in events if uid != guest.id)
    assert all('outer_frames' not in str(data) and 'pending_hit' not in str(data) for _, data in events)
    await verify(client, db_session, maneuver_battle, case, owner)
    assert not model.call_count
