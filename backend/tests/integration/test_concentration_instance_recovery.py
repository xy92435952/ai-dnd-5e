"""An old paid injury cannot end a later cast with the same spell name."""
from copy import deepcopy
import asyncio
from uuid import uuid4

import pytest

from tests.integration.test_banishment_damage_concentration import (  # noqa: F401
    injury_battle, stage, concentration_battle, damage_battle, hit_battle, active_battle,
    protection_battle, incoming_battle, cross_ready,
)
from tests.integration.test_banishment_defense_recovery import mark_absent
from tests.integration.test_banishment_hit_protection_recovery import remove_position, forbid_roll
from services.combat_concentration_effect_service import set_concentration_with_cleanup, track_concentration_condition
from services.combat_turn_state_service import save_turn_state
from services.concentration_identity_service import CHECK_KEY
from tests.integration.test_banishment_ray_aftermath import (  # noqa: F401
    spell_battle, shield_battle, concentration_stage, paid_rebuke_stage, verify_paid_ray, KINDS,
)
from tests.integration.test_banishment_moving_hazards import (  # noqa: F401
    moving_family, hazard_battle, battle, trip_battle, maneuver_battle, pushing_battle,
    start as start_moving_hazard, finish as finish_moving_hazard, choice,
)
from tests.integration.test_hazard_concentration_choices import hazard_from_root

pytestmark = pytest.mark.integration


async def replace_concentration(db, case, name=None):
    victim = case['victim']
    name = name or case['spell']
    await db.refresh(case['session'])
    await set_concentration_with_cleanup(db, case['session'], victim, name)
    victim.conditions = [*(victim.conditions or []), 'blessed']
    track_concentration_condition(victim, 'blessed', caster_id=victim.id, spell_name=name,
        condition_preexisting=False, spell_level=1)
    await db.commit()
    return name


@pytest.mark.parametrize('family', ['active', 'incoming'])
@pytest.mark.parametrize('decline', [False, True])
@pytest.mark.parametrize('absent', [False, True])
async def test_same_name_new_cast_survives_old_absent_concentration_choice(client, db_session, injury_battle,
        combat_server_dice, monkeypatch, family, decline, absent):
    case = await stage(client, db_session, injury_battle, combat_server_dice, family)
    original = deepcopy(case['pending']['save_result'])
    if absent:
        await mark_absent(db_session, case['session'], case['combat'], case['victim'])
        await remove_position(db_session, case['combat'], case['victim'].id)
    await replace_concentration(db_session, case)
    monkeypatch.setattr('services.dnd_dice.random.randint', forbid_roll)
    snapshot = (await client.get(case['url'], headers=case['headers'])).json()
    assert '_concentration_instance' not in str(snapshot)
    p = snapshot['turn_states'][case['victim'].id]['pending_indomitable']
    assert p['options'] == [] and p['cancelled_action'] == 'concentration', p
    answer = {**case['answer'], **({'reaction_type': 'decline'} if decline else {})}
    done, duplicate = await asyncio.gather(*(client.post(case['url']+'/reaction',
        headers=case['headers'], json=answer) for _ in range(2)))
    assert done.status_code == 200, done.text
    assert duplicate.json() == done.json()
    check = done.json()['concentration_check']
    assert check['cancelled'] and not check['broke'] and check['d20'] == original['d20']
    await db_session.refresh(case['victim'])
    victim = case['victim']
    assert victim.concentration == case['spell'] and 'blessed' in victim.conditions
    assert victim.hp_current == case['hp'] and victim.class_resources['indomitable_remaining'] == 1
    assert victim.class_resources['condition_sources']['blessed'][0]['spell_name'] == case['spell']
    assert '_concentration_instance' not in done.text
    assert (await client.post(case['url']+'/reaction', headers=case['headers'], json=answer)).json() == done.json()
    root = await client.post(case['url']+case['route'], headers=case['headers'], json=case['original'])
    assert root.status_code == 200 and not root.json()['pending_save'], root.text
    assert root.json()['concentration_check']['cancelled'] and root.json()['target_state']['hp_current'] == case['hp']


@pytest.mark.parametrize('family', ['active', 'incoming'])
@pytest.mark.parametrize('recast', [False, True])
async def test_legacy_pending_check_distinguishes_adoption_from_recast(client, db_session,
        injury_battle, combat_server_dice, monkeypatch, family, recast):
    case = await stage(client, db_session, injury_battle, combat_server_dice, family)
    state = deepcopy(case['combat'].turn_states[case['victim'].id])
    state['pending_indomitable']['continuation']['check'].pop(CHECK_KEY)
    save_turn_state(case['combat'], case['victim'].id, state)
    await db_session.commit()
    if recast:
        await replace_concentration(db_session, case)
    monkeypatch.setattr('services.dnd_dice.random.randint', forbid_roll)
    done = await client.post(case['url']+'/reaction', headers=case['headers'],
        json={**case['answer'], 'reaction_type': 'decline'})
    assert done.status_code == 200, done.text
    assert bool(done.json()['concentration_check'].get('cancelled')) is recast
    await db_session.refresh(case['victim'])
    assert case['victim'].concentration == (case['spell'] if recast else None)
    assert case['victim'].hp_current == case['hp']


@pytest.mark.parametrize('family', ['active', 'incoming'])
@pytest.mark.parametrize('after_commit', [False, True])
async def test_same_name_recovery_commit_fault_keeps_new_cast(client, db_session, injury_battle,
        combat_server_dice, monkeypatch, family, after_commit):
    from services import combat_active_aftermath_service as active, combat_concentration_decision_service as incoming
    case = await stage(client, db_session, injury_battle, combat_server_dice, family)
    await replace_concentration(db_session, case)
    module = active if family == 'active' else incoming
    commit = module.commit_revisioned
    async def fail(db, session, **kwargs):
        if after_commit:
            await commit(db, session, **kwargs)
        raise RuntimeError('new concentration commit fault')
    monkeypatch.setattr(module, 'commit_revisioned', fail)
    monkeypatch.setattr('services.dnd_dice.random.randint', forbid_roll)
    with pytest.raises(RuntimeError, match='new concentration commit fault'):
        await client.post(case['url']+'/reaction', headers=case['headers'], json=case['answer'])
    monkeypatch.setattr(module, 'commit_revisioned', commit)
    await db_session.refresh(case['combat'])
    assert bool(case['combat'].turn_states[case['victim'].id].get('pending_indomitable')) is not after_commit
    done = await client.post(case['url']+'/reaction', headers=case['headers'], json=case['answer'])
    assert done.status_code == 200 and done.json()['concentration_check']['cancelled'], done.text
    await db_session.refresh(case['victim'])
    assert case['victim'].hp_current == case['hp'] and case['victim'].concentration == case['spell']
    assert case['victim'].class_resources['indomitable_remaining'] == 1
    assert 'blessed' in case['victim'].conditions
    assert (await client.post(case['url']+'/reaction', headers=case['headers'], json=case['answer'])).json() == done.json()


@pytest.mark.parametrize('family', ['active', 'incoming'])
async def test_replacement_choice_and_ws_follow_current_controller(client, db_session, injury_battle,
        combat_server_dice, monkeypatch, sample_user, family):
    from datetime import datetime
    from unittest.mock import AsyncMock
    from api.auth import create_token
    from api.combat._shared import _broadcast_combat
    from models import User, SessionMember
    from schemas.ws_events import CombatUpdate
    from services.character_control_service import set_character_control
    from services.ws_manager import ws_manager
    case = await stage(client, db_session, injury_battle, combat_server_dice, family)
    await replace_concentration(db_session, case)
    session, actor, combat = case['session'], case['victim'], case['combat']
    guest = User(id=str(uuid4()), username='identity-guest', password_hash='unused')
    db_session.add(guest)
    await db_session.flush()
    session.is_multiplayer, session.host_user_id = True, sample_user.id
    set_character_control(session, actor, user_id=guest.id)
    db_session.add_all([SessionMember(session_id=session.id, user_id=sample_user.id, role='host', last_seen_at=datetime.utcnow()),
        SessionMember(session_id=session.id, user_id=guest.id, character_id=actor.id, role='player', last_seen_at=datetime.utcnow())])
    await db_session.commit()
    auth = {'Authorization': f'Bearer {create_token(guest.id, guest.username)}'}
    assert (await client.post(case['url']+'/reaction', headers=case['headers'], json=case['answer'])).status_code == 403
    sent = AsyncMock()
    monkeypatch.setattr(ws_manager, 'send_to_user', sent)
    monkeypatch.setattr(ws_manager, 'online_users', AsyncMock(return_value=[sample_user.id, guest.id]))
    await _broadcast_combat(session, combat, CombatUpdate(action='reaction'), db=db_session)
    events = [(call.args[1], call.args[2]) for call in sent.await_args_list]
    assert events and all('_concentration_instance' not in str(data) for _, data in events)
    assert all('pending_indomitable' not in str(data) for uid, data in events if uid == sample_user.id)
    assert any('concentration_replaced' in str(data) for uid, data in events if uid == guest.id)
    monkeypatch.setattr('services.dnd_dice.random.randint', forbid_roll)
    done = await client.post(case['url']+'/reaction', headers=auth, json=case['answer'])
    assert done.status_code == 200 and done.json()['concentration_check']['cancelled'], done.text
    await db_session.refresh(session)
    set_character_control(session, actor, user_id=sample_user.id)
    await db_session.commit()
    assert (await client.post(case['url']+'/reaction', headers=auth, json=case['answer'])).status_code == 403
    assert (await client.post(case['url']+'/reaction', headers=case['headers'], json=case['answer'])).json() == done.json()


@pytest.mark.parametrize('kind', KINDS)
async def test_paid_ray_keeps_same_name_replacement_and_original_receipts(client, db_session,
        shield_battle, combat_server_dice, combat_turn_intent, monkeypatch, kind):
    session, _, combat, headers, _, victim = shield_battle
    case = await concentration_stage(client, db_session, shield_battle, combat_server_dice,
        combat_turn_intent, monkeypatch, kind)
    await mark_absent(db_session, session, combat, victim)
    await remove_position(db_session, combat, victim.id)
    await replace_concentration(db_session, dict(session=session, victim=victim, spell='Bless'))
    monkeypatch.setattr('services.dnd_dice.random.randint', forbid_roll)
    done = await client.post(case['url']+'/reaction', headers=headers, json=case['answer'])
    assert done.status_code == 200, done.text
    await verify_paid_ray(client, db_session, shield_battle, case, kind, done.json())
    assert done.json()['concentration_check']['cancelled']
    assert victim.concentration == 'Bless' and 'blessed' in victim.conditions
    assert victim.class_resources['indomitable_remaining'] == 3
    assert '_concentration_instance' not in done.text
    assert (await client.post(case['url']+'/reaction', headers=headers, json=case['answer'])).json() == done.json()


@pytest.mark.parametrize('kind', ['character', 'ready_character'])
async def test_paid_rebuke_does_not_clear_a_new_same_name_concentration(client, db_session,
        shield_battle, combat_server_dice, combat_turn_intent, monkeypatch, kind):
    session, caster, combat, headers, _, ward = shield_battle
    case = await paid_rebuke_stage(client, db_session, shield_battle, combat_server_dice,
        combat_turn_intent, monkeypatch, kind, 'concentration')
    await mark_absent(db_session, session, combat, caster)
    await replace_concentration(db_session, dict(session=session, victim=caster, spell='Bless'))
    monkeypatch.setattr('services.dnd_dice.random.randint', forbid_roll)
    done = await client.post(case['url']+'/reaction', headers=headers, json=case['answer'])
    assert done.status_code == 200, done.text
    await verify_paid_ray(client, db_session, shield_battle, case, kind, done.json())
    assert caster.hp_current == case['caster_hp'] and caster.concentration == 'Bless'
    assert caster.class_resources['indomitable_remaining'] == 3 and 'blessed' in caster.conditions
    assert caster.spell_slots['1st'] == ward.spell_slots['1st'] == 2
    old = await client.post(case['url']+'/reaction', headers=headers, json=case['rebuke'])
    assert old.status_code == 200 and old.json()['reaction_effect']['concentration_check']['cancelled'], old.text
    assert (await client.post(case['url']+'/reaction', headers=headers, json=case['answer'])).json() == done.json()


async def test_paid_hazard_preserves_same_name_new_cast_and_movement_receipt(client, db_session,
        moving_family, combat_server_dice, monkeypatch):
    case, prompt = await start_moving_hazard(client, db_session, moving_family, combat_server_dice, 'valid')
    session, actor, combat, headers, url, *_ = case
    hp = actor.hp_current
    await mark_absent(db_session, session, combat, actor)
    await remove_position(db_session, combat, actor.id)
    await replace_concentration(db_session, dict(session=session, victim=actor, spell='Bless'))
    resources = deepcopy(actor.class_resources)
    monkeypatch.setattr('services.dnd_dice.random.randint', forbid_roll)
    snapshot = (await client.get(url, headers=headers)).json()
    assert snapshot['turn_states'][actor.id]['pending_indomitable']['cancellation_reason'] == 'concentration_replaced'
    result, root = await finish_moving_hazard(client, case, choice(actor, combat, prompt, 'indomitable'))
    hazard = hazard_from_root(moving_family[0], root)
    assert hazard['concentration_check']['cancelled'] and hazard['final_damage'] == 5
    await db_session.refresh(actor)
    await db_session.refresh(combat)
    assert actor.hp_current == hp and actor.class_resources == resources
    assert actor.concentration == 'Bless' and 'blessed' in actor.conditions
    assert actor.id not in combat.entity_positions
    assert '_concentration_instance' not in str(result) and '_concentration_instance' not in str(root)
