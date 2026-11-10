"""Verified domain armor grants through actual commands and paid recovery.

Changing subclass below is a trusted test fixture change to exercise rechecking;
it does not claim the product supports dropping a level or changing domains.
"""
from copy import deepcopy
from datetime import datetime
from uuid import uuid4

import pytest

from api.auth import create_token
from models import SessionMember, User
from services.character_control_service import set_character_control
from services.dnd_rules import calc_derived
from tests.integration.test_authoritative_combat_spells import spell_battle  # noqa: F401
from tests.integration.test_war_domain_armor import cleric

pytestmark = pytest.mark.integration
DOMAINS = ['Tempest', 'Nature']


async def reload(db, *rows):
    for row in rows:
        await db.refresh(row)


def mechanics(session, caster, combat):
    return deepcopy((caster.spell_slots, caster.equipment, caster.class_resources,
        caster.concentration, caster.conditions, caster.condition_durations,
        session.game_state, session.combat_revision, combat.turn_states))


async def domain_fixture(db, battle, domain):
    session, caster, combat, headers, _ = battle
    url, body = await cleric(db, battle)
    caster.subclass = domain
    caster.derived = calc_derived('Cleric', 1, caster.ability_scores, domain)
    guest = User(id=str(uuid4()), username='domain-driver-'+uuid4().hex[:8], password_hash='unused')
    db.add(guest)
    await db.flush()
    session.is_multiplayer, session.host_user_id = True, caster.user_id
    session.game_state = {**session.game_state, 'multiplayer':{
        'game_started':True, 'current_speaker_user_id':caster.user_id}}
    db.add_all([
        SessionMember(session_id=session.id, user_id=caster.user_id, character_id=caster.id,
            role='host', last_seen_at=datetime.utcnow()),
        SessionMember(session_id=session.id, user_id=guest.id, role='player', last_seen_at=datetime.utcnow()),
    ])
    set_character_control(session, caster, user_id=caster.user_id)
    await db.commit()
    return url, body, guest, {'Authorization':f'Bearer {create_token(guest.id,guest.username)}'}


@pytest.mark.parametrize('domain', DOMAINS)
@pytest.mark.parametrize('entry', ['spell', 'spell-roll', 'ready-action'])
async def test_domain_plate_paid_cast_replay_checks_current_driver_before_receipt(
        client, db_session, spell_battle, monkeypatch, domain, entry):
    session, caster, combat, headers, _ = spell_battle
    url, request, guest, guest_headers = await domain_fixture(db_session, spell_battle, domain)
    before = mechanics(session,caster,combat)
    public = await client.get(url,headers=headers)
    assert public.status_code == 200,public.text
    actor = public.json()['entities'][caster.id]
    assert actor['spell_casting_block_reason'] is None
    assert 'equipment' not in actor and 'stat_block_armor' not in public.text
    await reload(db_session,session,caster,combat)
    assert mechanics(session,caster,combat)==before
    route = entry
    if entry == 'ready-action':
        request.update(entity_id=caster.id, action_type='spell', target_id=caster.id, trigger='target_moves')
    first = await client.post(url+'/'+route,headers=headers,json=request)
    assert first.status_code == 200,first.text
    if entry == 'spell-roll':
        await reload(db_session,caster,combat)
        assert caster.spell_slots['1st']==3
        assert not combat.turn_states[caster.id].get('action_used')
        route,request = 'spell-confirm',{'pending_spell_id':first.json()['pending_spell_id']}
        first = await client.post(url+'/'+route,headers=headers,json=request)
        assert first.status_code == 200,first.text
    await reload(db_session,session,caster,combat)
    assert caster.spell_slots['1st']==2
    assert combat.turn_states[caster.id]['action_used']
    assert caster.concentration==('准备法术: 祝福' if entry=='ready-action' else '祝福')
    assert ('blessed' in caster.conditions) is (entry!='ready-action')
    assert bool(combat.turn_states[caster.id].get('ready_action')) is (entry=='ready-action')
    # Trusted changed-source fixture; no claim of a legal character respec API.
    caster.subclass='Light'
    await db_session.commit()
    blocked=await client.get(url,headers=headers)
    assert '没有重甲熟练' in blocked.json()['entities'][caster.id]['spell_casting_block_reason']
    # Actual controller and host transfer routes change who may recover the
    # already paid command. A fresh AI turn/cast is not submitted.
    switched=await client.post(f'/game/sessions/{session.id}/characters/{caster.id}/controller',
        headers=headers,json={'kind':'ai'})
    assert switched.status_code==200,switched.text
    transferred=await client.post(f'/game/rooms/{session.id}/transfer',headers=headers,
        json={'new_host_user_id':guest.id})
    assert transferred.status_code==200,transferred.text
    await reload(db_session,session,caster,combat)
    saved=mechanics(session,caster,combat)
    from services import dnd_dice
    def no_roll(*_):
        raise AssertionError('Paid armor-source recovery must not roll again')
    monkeypatch.setattr(dnd_dice.random,'randint',no_roll)
    denied=await client.post(url+'/'+route,headers=headers,json=request)
    assert denied.status_code==403,denied.text
    restored=await client.post(url+'/'+route,headers=guest_headers,json=request)
    assert restored.status_code==200,restored.text
    assert not restored.json().get('cancelled')
    assert (await client.post(url+'/'+route,headers=guest_headers,json=request)).json()==restored.json()
    await reload(db_session,session,caster,combat)
    assert mechanics(session,caster,combat)==saved
    assert caster.spell_slots['1st']==2


@pytest.mark.parametrize('domain', DOMAINS)
async def test_domain_grant_changed_before_confirm_cancels_without_new_cost(
        client, db_session, spell_battle, domain):
    session,caster,combat,headers,_=spell_battle
    url,body,_,_=await domain_fixture(db_session,spell_battle,domain)
    proposal=await client.post(url+'/spell-roll',headers=headers,json=body)
    assert proposal.status_code==200,proposal.text
    request={'pending_spell_id':proposal.json()['pending_spell_id']}
    await reload(db_session,session,caster,combat)
    assert caster.spell_slots['1st']==3 and caster.concentration is None
    equipment=deepcopy(caster.equipment)
    # Fixture-only loss of the trusted grant; derived still has the old grant.
    caster.subclass='Light'
    await db_session.commit()
    cancelled=await client.post(url+'/spell-confirm',headers=headers,json=request)
    assert cancelled.status_code==200 and cancelled.json()['cancelled'],cancelled.text
    assert '熟练' in cancelled.json()['narration']
    await reload(db_session,session,caster,combat)
    assert caster.spell_slots['1st']==3 and caster.equipment==equipment
    assert caster.concentration is None and 'blessed' not in caster.conditions
    assert not combat.turn_states[caster.id].get('pending_spell')
    assert not combat.turn_states[caster.id].get('action_used')
    # Restoring a trusted source permits a new command, but cannot revive the
    # old cancellation receipt or charge for it later.
    caster.subclass=domain
    await db_session.commit()
    saved=mechanics(session,caster,combat)
    assert (await client.post(url+'/spell-confirm',headers=headers,json=request)).json()==cancelled.json()
    await reload(db_session,session,caster,combat)
    assert mechanics(session,caster,combat)==saved
    fresh=await client.post(url+'/spell-roll',headers=headers,json={**body,'request_id':str(uuid4())})
    assert fresh.status_code==200,fresh.text
    done=await client.post(url+'/spell-confirm',headers=headers,
        json={'pending_spell_id':fresh.json()['pending_spell_id']})
    assert done.status_code==200 and not done.json().get('cancelled'),done.text
    await reload(db_session,caster,combat)
    assert caster.spell_slots['1st']==2 and caster.concentration=='祝福'
    assert caster.conditions==['blessed'] and combat.turn_states[caster.id]['action_used']
