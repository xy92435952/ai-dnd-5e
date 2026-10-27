"""Commit recovery and current operators for the remaining saved parent families."""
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
from services.combat_concentration_effect_service import set_concentration_with_cleanup
from services.ws_manager import ws_manager
from tests.integration.test_ready_move_defenses import maneuver_battle, trip_battle, battle  # noqa: F401
from tests.integration.test_pushing_indomitable_hazards import pushing_battle  # noqa: F401
from tests.integration.test_banishment_pushing_aftermath import stage as direct_stage
from tests.integration.test_banishment_deep_rebuke import stage as deep_stage
from tests.integration.test_banishment_defense_recovery import mark_absent
from tests.integration.test_banishment_hit_protection_recovery import remove_position, forbid_roll

pytestmark = pytest.mark.integration
CASES = [('direct', 'hit_concentration'), ('direct', 'rebuke_save'), ('direct', 'rebuke_concentration'),
    ('pushing', 'concentration'), ('pushing', 'precast'), ('pushing', 'save'), ('normal', 'bardic')]


@pytest.fixture
def recovery_battle(request, family):
    return request.getfixturevalue('maneuver_battle' if family == 'normal' else 'pushing_battle')


async def stage(client, db, fixture, dice, monkeypatch, family, phase):
    case = (await direct_stage(client, db, fixture, dice, phase) if family == 'direct' else
        await deep_stage(client, db, fixture, dice, monkeypatch, family, phase))
    gone = case['reactor'] if 'concentration' in phase else case['ward']
    await mark_absent(db, case['session'], case['combat'], gone)
    await remove_position(db, case['combat'], gone.id)
    if 'concentration' in phase:
        await db.refresh(case['session'])
        await set_concentration_with_cleanup(db, case['session'], case['reactor'], 'Web')
        await db.commit()
    for entity in (case['hero'], case['ward'], case['source'], case['combat']):
        await db.refresh(entity)
    case['before'] = {entity.id: (entity.hp_current, deepcopy(entity.spell_slots), deepcopy(entity.class_resources))
        for entity in (case['hero'], case['ward'], case['source'])}
    case['states'] = deepcopy(case['combat'].turn_states)
    case['positions'] = deepcopy(case['combat'].entity_positions)
    case['gone_id'] = gone.id
    return case


async def verify(client, db, case, owner):
    done = await client.post(case['url']+'/reaction', headers=owner, json=case['answer'])
    assert done.status_code == 200 and not any(done.json().get(key) for key in
        ('pending_save', 'pending_pushing', 'pending_movement')), done.text
    assert (await client.post(case['url']+'/reaction', headers=owner, json=case['answer'])).json() == done.json()
    for endpoint, command in case['roots']:
        headers = owner if endpoint == '/reaction' and command['character_id'] == case['reactor'].id else case['headers']
        old = await client.post(case['url']+endpoint, headers=headers, json=command)
        assert old.status_code == 200 and not any(old.json().get(key) for key in
            ('pending_save', 'pending_pushing', 'pending_movement')), old.text
    for entity in (case['hero'], case['ward'], case['source']):
        await db.refresh(entity)
        hp, slots, resources = case['before'][entity.id]
        assert entity.hp_current == hp and entity.spell_slots == slots
        for key in ('indomitable_remaining', 'superiority_dice_remaining', 'bardic_inspiration'):
            assert entity.class_resources.get(key) == resources.get(key)
    await db.refresh(case['combat'])
    assert case['gone_id'] not in case['combat'].entity_positions
    assert all(not state.get('pending_movement_continuation') for state in case['combat'].turn_states.values())
    for identity, state in case['states'].items():
        assert case['combat'].turn_states[identity].get('reaction_used') == state.get('reaction_used')


@pytest.mark.parametrize('family,phase', CASES)
@pytest.mark.parametrize('fault', ['before', 'after'])
async def test_remaining_parent_retries_at_commit_boundary(client, db_session, recovery_battle,
        combat_server_dice, monkeypatch, family, phase, fault):
    from services import state_revision_service as revisions
    from services import combat_pushing_move_continuation_service as pushing
    from services import combat_reaction_move_continuation_service as moving
    from services import combat_ray_aftermath_service as ray
    from services import combat_ai_spell_save_decision_service as spell
    from services import combat_concentration_decision_service as concentration
    from services import combat_reaction_spell_save_service as rebuke
    from services import combat_active_aftermath_service as active
    from services import combat_active_after_damage_service as after
    from api.combat import reactions
    case = await stage(client, db_session, recovery_battle, combat_server_dice, monkeypatch, family, phase)
    original = revisions.commit_revisioned
    async def fail(db, session, **kwargs):
        if db.sync_session.info.get(revisions.COMBAT_BATCH_KEY):
            return await original(db, session, **kwargs)
        if fault == 'after':
            await original(db, session, **kwargs)
        raise RuntimeError('remaining parent commit fault')
    monkeypatch.setattr('services.dnd_dice.random.randint', forbid_roll)
    with monkeypatch.context() as patch:
        for module in (revisions, pushing, moving, ray, spell, concentration, rebuke, active, after, reactions):
            patch.setattr(module, 'commit_revisioned', fail)
        with pytest.raises(RuntimeError, match='remaining parent commit fault'):
            await client.post(case['url']+'/reaction', headers=case['headers'], json=case['answer'])
    await db_session.refresh(case['combat'])
    assert bool(case['combat'].turn_states[case['reactor'].id].get(case['key'])) == (fault == 'before')
    if fault == 'before':
        assert case['combat'].turn_states == case['states'] and case['combat'].entity_positions == case['positions']
    await verify(client, db_session, case, case['headers'])


@pytest.mark.parametrize('family,phase', CASES)
async def test_remaining_parent_transfers_current_choices_and_replays(client, db_session, recovery_battle,
        combat_server_dice, monkeypatch, sample_user, family, phase):
    case = await stage(client, db_session, recovery_battle, combat_server_dice, monkeypatch, family, phase)
    session, combat, reactor = case['session'], case['combat'], case['reactor']
    # Paid child requests can update the session's receipt ledger; controller
    # writes must start from that persisted session, not the fixture's snapshot.
    await db_session.refresh(session)
    guest = User(id=str(uuid4()), username='aftermath-guest', password_hash='unused')
    db_session.add(guest)
    await db_session.flush()
    session.is_multiplayer, session.host_user_id = True, sample_user.id
    set_character_control(session, case['hero'], user_id=sample_user.id)
    set_character_control(session, reactor, user_id=guest.id)
    db_session.add_all([SessionMember(session_id=session.id, user_id=sample_user.id,
        character_id=case['hero'].id, role='host', last_seen_at=datetime.utcnow()),
        SessionMember(session_id=session.id, user_id=guest.id, character_id=reactor.id,
            role='player', last_seen_at=datetime.utcnow())])
    await reconcile_control_change(db_session, session)
    await db_session.commit()
    owner = {'Authorization': f'Bearer {create_token(guest.id, guest.username)}'}
    monkeypatch.setattr('services.dnd_dice.random.randint', forbid_roll)
    model = AsyncMock(side_effect=AssertionError('Saved frame must not request another decision'))
    monkeypatch.setattr('services.ai_combat_agent.get_ai_decision', model)
    own = (await client.get(case['url'], headers=owner)).json()
    other = (await client.get(case['url'], headers=case['headers'])).json()
    assert own['turn_states'][reactor.id].get(case['key'])
    assert not other['turn_states'][reactor.id].get(case['key'])
    assert 'continuation' not in str(own['turn_states'][reactor.id][case['key']])
    denied = await client.post(case['url']+'/reaction', headers=case['headers'], json=case['answer'])
    assert denied.status_code == 403, denied.text
    sent = AsyncMock()
    monkeypatch.setattr(ws_manager, 'send_to_user', sent)
    monkeypatch.setattr(ws_manager, 'online_users', AsyncMock(return_value=[sample_user.id, guest.id]))
    await _broadcast_combat(session, combat, CombatUpdate(action='reaction'), db=db_session)
    events = [(call.args[1], call.args[2]) for call in sent.await_args_list]
    assert any(case['key'] in str(data) for uid, data in events if uid == guest.id)
    assert all(case['key'] not in str(data) for uid, data in events if uid != guest.id)
    assert all('continuation' not in str((data.get('combat') or {}).get('turn_states', {}).get(reactor.id, {}).get(case['key']))
        for _, data in events)
    await verify(client, db_session, case, owner)
    assert not model.call_count
