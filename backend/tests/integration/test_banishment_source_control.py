"""Saved human-origin spells keep their identity through source control changes."""
import asyncio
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
from tests.integration.test_banishment_saved_spell_hits import (  # noqa: F401
    spell_battle, shield_battle, start as start_hit, choice,
)
from tests.integration.test_banishment_ray_defense import setup_choice, saved_ray
from tests.integration.test_banishment_ray_aftermath import (
    concentration_stage, aftermath_stage, paid_rebuke_stage, verify_paid_ray,
)
from tests.integration.test_banishment_defense_recovery import mark_absent
from tests.integration.test_banishment_hit_protection_recovery import remove_position, forbid_roll

pytestmark = pytest.mark.integration
PHASES = ['hit', 'ray_defense', 'ray_concentration', 'rebuke_precast', 'rebuke_save', 'rebuke_concentration']


async def stage(client, db, battle, dice, intent, monkeypatch, kind, phase):
    session, caster, combat, headers, _, ward = battle
    if phase == 'hit':
        case = await start_hit(client, db, battle, dice, intent, monkeypatch, kind)
        case['answer'] = choice(ward, combat, case['prompt'], 'shield')
    elif phase == 'ray_defense':
        url, root, source, answer, model = await setup_choice(client, db, battle, dice, intent, monkeypatch, kind)
        case = dict(url=url, root=root, source=source, answer=answer, model=model)
    elif phase == 'ray_concentration':
        case = await concentration_stage(client, db, battle, dice, intent, monkeypatch, kind)
    elif phase == 'rebuke_precast':
        case = await aftermath_stage(client, db, battle, dice, intent, monkeypatch, kind)
    else:
        case = await paid_rebuke_stage(client, db, battle, dice, intent, monkeypatch, kind,
            'bardic' if phase == 'rebuke_save' else 'concentration')
    for entity in (session, caster, combat, ward):
        await db.refresh(entity)
    actor = caster if phase in {'rebuke_save', 'rebuke_concentration'} else ward
    key = 'pending_reaction_save' if phase == 'rebuke_save' else 'pending_indomitable' if phase in {
        'ray_concentration', 'rebuke_concentration'} else 'pending_attack_reaction'
    case.update(actor=actor, key=key, hp=(caster.hp_current, ward.hp_current),
        slots=(deepcopy(caster.spell_slots), deepcopy(ward.spell_slots)),
        resources=(deepcopy(caster.class_resources), deepcopy(ward.class_resources)),
        states=deepcopy(combat.turn_states))
    assert case['source'] == caster.id and combat.turn_states[actor.id][key]
    if phase != 'hit':
        case['ray'] = deepcopy(saved_ray(combat.turn_states, caster.id, kind))
    return case


async def transfer_source(db, battle, sample_user):
    session, caster, combat, host, _, ward = battle
    await db.refresh(session)
    guest = User(id=str(uuid4()), username='source-control-guest', password_hash='unused')
    db.add(guest)
    await db.flush()
    session.is_multiplayer, session.host_user_id = True, sample_user.id
    set_character_control(session, ward, user_id=sample_user.id)
    set_character_control(session, caster, user_id=None)
    db.add_all([SessionMember(session_id=session.id, user_id=sample_user.id, character_id=ward.id,
        role='host', last_seen_at=datetime.utcnow()),
        SessionMember(session_id=session.id, user_id=guest.id, character_id=caster.id,
            role='player', last_seen_at=datetime.utcnow())])
    await reconcile_control_change(db, session)
    await db.commit()
    return guest, {'Authorization': f'Bearer {create_token(guest.id, guest.username)}'}


@pytest.mark.parametrize('kind', ['character', 'ready_character'])
@pytest.mark.parametrize('phase', PHASES)
@pytest.mark.parametrize('absent_actor', ['source', 'target'])
@pytest.mark.parametrize('controller', ['guest', 'ai'])
async def test_source_human_ai_human_transfer_preserves_paid_spell_and_current_permissions(client, db_session,
        shield_battle, combat_server_dice, combat_turn_intent, monkeypatch, sample_user, kind, phase, absent_actor, controller):
    session, caster, combat, host, _, ward = shield_battle
    case = await stage(client, db_session, shield_battle, combat_server_dice, combat_turn_intent, monkeypatch, kind, phase)
    guest, guest_auth = await transfer_source(db_session, shield_battle, sample_user)
    ai_view = (await client.get(case['url'], headers=host)).json()
    assert ai_view['turn_states'][case['actor'].id].get(case['key'])
    await db_session.refresh(combat)
    assert combat.turn_states == case['states']
    if controller == 'guest':
        set_character_control(session, caster, user_id=guest.id)
        await reconcile_control_change(db_session, session)
        await db_session.commit()
    absent = caster if absent_actor == 'source' else ward
    await mark_absent(db_session, session, combat, absent)
    await remove_position(db_session, combat, absent.id)
    if phase in {'ray_concentration', 'rebuke_concentration'} and case['actor'].id == absent.id:
        absent.concentration = None
        await db_session.commit()
    monkeypatch.setattr('services.dnd_dice.random.randint', forbid_roll)
    model = AsyncMock(side_effect=AssertionError('A saved cast must not request another AI decision'))
    monkeypatch.setattr('services.ai_combat_agent.get_ai_decision', model)
    guest_owns_choice = controller == 'guest' and case['actor'].id == caster.id
    auth = guest_auth if guest_owns_choice else host
    denied = host if guest_owns_choice else guest_auth
    answer = {**case['answer'], 'reaction_type': 'decline'}
    owner_view = (await client.get(case['url'], headers=auth)).json()
    other_view = (await client.get(case['url'], headers=denied)).json()
    assert owner_view['turn_states'][case['actor'].id].get(case['key'])
    assert not other_view['turn_states'][case['actor'].id].get(case['key'])
    assert (await client.post(case['url']+'/reaction', headers=denied, json=answer)).status_code == 403
    sent = AsyncMock()
    monkeypatch.setattr(ws_manager, 'send_to_user', sent)
    monkeypatch.setattr(ws_manager, 'online_users', AsyncMock(return_value=[sample_user.id, guest.id]))
    await _broadcast_combat(session, combat, CombatUpdate(action='reaction'), db=db_session)
    events = [(call.args[1], call.args[2]) for call in sent.await_args_list]
    owner_id = guest.id if guest_owns_choice else sample_user.id
    assert any(case['key'] in str(data) for uid, data in events if uid == owner_id)
    assert all(case['key'] not in str(data) for uid, data in events if uid != owner_id)
    assert all('_concentration_instance' not in str(data) for _, data in events)
    one, two = await asyncio.gather(*(client.post(case['url']+'/reaction', headers=auth, json=answer) for _ in range(2)))
    assert one.status_code == two.status_code == 200, (one.text, two.text)
    assert one.json() == two.json()
    done = one.json()
    assert not any(done.get(key) for key in ('pending_save', 'pending_defense', 'pending_movement', 'pending_after_damage'))
    for entity in (session, caster, combat, ward):
        await db_session.refresh(entity)
    assert (caster.hp_current, ward.hp_current) == case['hp']
    assert (caster.spell_slots, ward.spell_slots) == case['slots']
    for actor, before in zip((caster, ward), case['resources']):
        for key in ('indomitable_remaining', 'bardic_inspiration_remaining', 'bardic_inspiration'):
            assert (actor.class_resources or {}).get(key) == before.get(key)
    assert absent.id not in combat.entity_positions
    for actor in (caster, ward):
        assert combat.turn_states[actor.id].get('reaction_used') == case['states'][actor.id].get('reaction_used')
    guest_owns_root = controller == 'guest' and kind == 'character'
    root_auth = guest_auth if guest_owns_root else host
    root_denied = host if guest_owns_root else guest_auth
    route = '/move' if kind == 'ready_character' else '/spell-confirm'
    assert (await client.post(case['url']+route, headers=root_denied, json=case['root'])).status_code == 403
    old = await client.post(case['url']+route, headers=root_auth, json=case['root'])
    assert old.status_code == 200 and not old.json().get('pending_save') and not old.json().get('pending_movement'), old.text
    if phase not in {'hit', 'ray_defense'}:
        amended_battle = (*shield_battle[:3], root_auth, *shield_battle[4:])
        await verify_paid_ray(client, db_session, amended_battle, case, kind, done)
    if case.get('rebuke'):
        rebuke = await client.post(case['url']+'/reaction', headers=host, json=case['rebuke'])
        assert rebuke.status_code == 200 and not rebuke.json().get('pending_after_damage'), rebuke.text
    snapshot = deepcopy(combat.entity_positions), deepcopy(combat.turn_states)
    assert (await client.post(case['url']+'/reaction', headers=auth, json=answer)).json() == done
    await db_session.refresh(combat)
    assert (combat.entity_positions, combat.turn_states) == snapshot
    assert model.call_count == 0
