"""Swords medium armor only: real Bard spells, paid recovery and exclusions."""
from copy import deepcopy
from datetime import datetime
from uuid import uuid4

import pytest

from api.auth import create_token
from models import SessionMember, User
from services.character_control_service import set_character_control
from services.dnd_rules import calc_derived
from tests.integration.test_authoritative_combat_spells import spell_battle  # noqa: F401

pytestmark = pytest.mark.integration
SPELL = '治愈创伤'  # Existing executor's canonical name for Bard's Cure Wounds.


async def reload(db, *rows):
    for row in rows:
        await db.refresh(row)


def mechanics(session, caster, combat):
    return deepcopy((caster.hp_current, caster.spell_slots, caster.equipment,
        caster.class_resources, caster.concentration, caster.conditions,
        caster.condition_durations, session.game_state, session.combat_revision,
        combat.turn_states))


async def bard(db, battle):
    session, caster, combat, headers, body = battle
    caster.char_class, caster.subclass, caster.level = 'Bard', 'Swords', 3
    caster.ability_scores = {**caster.ability_scores, 'cha':16}
    caster.derived = {**calc_derived('Bard', 3, caster.ability_scores, 'Swords'), 'hp_max':30}
    caster.hp_current = 1
    caster.known_spells, caster.prepared_spells = [SPELL], []
    caster.spell_slots = {'1st':4,'2nd':2}
    caster.class_resources = {'bardic_inspiration_remaining':3}
    caster.equipment = {'armor':[{'name':'Breastplate','equipped':True}]}
    body.update(spell_name=SPELL,spell_level=1,target_ids=[caster.id])
    await db.commit()
    return f'/game/combat/{session.id}', body


async def multiplayer(db, session, caster):
    guest = User(id=str(uuid4()),username='swords-driver-'+uuid4().hex[:8],password_hash='unused')
    db.add(guest)
    await db.flush()
    session.is_multiplayer, session.host_user_id = True, caster.user_id
    session.game_state = {**session.game_state,'multiplayer':{
        'game_started':True,'current_speaker_user_id':caster.user_id}}
    db.add_all([
        SessionMember(session_id=session.id,user_id=caster.user_id,character_id=caster.id,
            role='host',last_seen_at=datetime.utcnow()),
        SessionMember(session_id=session.id,user_id=guest.id,role='player',last_seen_at=datetime.utcnow()),
    ])
    set_character_control(session,caster,user_id=caster.user_id)
    await db.commit()
    return guest, {'Authorization':f'Bearer {create_token(guest.id,guest.username)}'}


@pytest.mark.parametrize('entry',['spell','spell-roll','ready-action'])
async def test_swords_medium_bard_spell_and_paid_receipt_follow_current_driver(
        client,db_session,spell_battle,monkeypatch,entry):
    session,caster,combat,headers,_=spell_battle
    url,body=await bard(db_session,spell_battle)
    guest,guest_headers=await multiplayer(db_session,session,caster)
    before=mechanics(session,caster,combat)
    public=await client.get(url,headers=headers)
    assert public.status_code==200,public.text
    actor=public.json()['entities'][caster.id]
    assert actor['spell_casting_block_reason'] is None
    assert 'equipment' not in actor and 'stat_block_armor' not in public.text
    await reload(db_session,session,caster,combat)
    assert mechanics(session,caster,combat)==before
    route=entry
    if entry=='ready-action':
        body.update(entity_id=caster.id,action_type='spell',target_id=caster.id,trigger='target_moves')
    first=await client.post(url+'/'+route,headers=headers,json=body)
    assert first.status_code==200,first.text
    if entry=='spell-roll':
        await reload(db_session,caster,combat)
        assert caster.spell_slots['1st']==4 and caster.hp_current==1
        assert not combat.turn_states[caster.id].get('action_used')
        route,body='spell-confirm',{'pending_spell_id':first.json()['pending_spell_id']}
        first=await client.post(url+'/'+route,headers=headers,json=body)
        assert first.status_code==200,first.text
    await reload(db_session,session,caster,combat)
    assert caster.spell_slots=={'1st':3,'2nd':2}
    assert caster.hp_current==(1 if entry=='ready-action' else 7)  # Saved d8=3 + Bard CHA3.
    assert caster.concentration==('准备法术: 治愈创伤' if entry=='ready-action' else None)
    assert bool(combat.turn_states[caster.id].get('ready_action')) is (entry=='ready-action')
    assert combat.turn_states[caster.id]['action_used']
    # Trusted changed-source fixture, not a supported respec/level-loss action.
    caster.subclass='Lore'
    await db_session.commit()
    blocked=await client.get(url,headers=headers)
    assert '没有中甲熟练' in blocked.json()['entities'][caster.id]['spell_casting_block_reason']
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
        raise AssertionError('Paid Swords armor replay must not roll again')
    monkeypatch.setattr(dnd_dice.random,'randint',no_roll)
    assert (await client.post(url+'/'+route,headers=headers,json=body)).status_code==403
    restored=await client.post(url+'/'+route,headers=guest_headers,json=body)
    assert restored.status_code==200 and not restored.json().get('cancelled'),restored.text
    assert (await client.post(url+'/'+route,headers=guest_headers,json=body)).json()==restored.json()
    await reload(db_session,session,caster,combat)
    assert mechanics(session,caster,combat)==saved


async def test_swords_unpaid_confirmation_rechecks_grant_without_spending_or_healing(
        client,db_session,spell_battle):
    session,caster,combat,headers,_=spell_battle
    url,body=await bard(db_session,spell_battle)
    proposed=await client.post(url+'/spell-roll',headers=headers,json=body)
    assert proposed.status_code==200,proposed.text
    request={'pending_spell_id':proposed.json()['pending_spell_id']}
    caster.subclass='Lore'  # Fixture-only source loss; stale derived cache remains.
    await db_session.commit()
    cancelled=await client.post(url+'/spell-confirm',headers=headers,json=request)
    assert cancelled.status_code==200 and cancelled.json()['cancelled'],cancelled.text
    assert '中甲熟练' in cancelled.json()['narration']
    await reload(db_session,session,caster,combat)
    assert caster.spell_slots=={'1st':4,'2nd':2} and caster.hp_current==1
    assert caster.concentration is None
    assert not combat.turn_states[caster.id].get('action_used')
    assert not combat.turn_states[caster.id].get('pending_spell')
    caster.subclass='Swords'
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
    assert caster.hp_current==7 and caster.spell_slots=={'1st':3,'2nd':2}
    assert combat.turn_states[caster.id]['action_used']


@pytest.mark.parametrize('boundary,entry,reason',[
    ('shield','spell','没有盾牌熟练'),
    ('heavy','spell-roll','没有重甲熟练'),
    ('level2','ready-action','没有中甲熟练'),
])
async def test_swords_armor_grant_excludes_shield_heavy_and_precollege_zero_cost(
        client,db_session,spell_battle,monkeypatch,boundary,entry,reason):
    session,caster,combat,headers,_=spell_battle
    url,body=await bard(db_session,spell_battle)
    if boundary=='shield':
        caster.equipment={**caster.equipment,'shield':{'name':'Shield','equipped':True}}
    elif boundary=='heavy':
        caster.equipment={'armor':[{'name':'Plate','equipped':True}]}
    else:
        caster.level=2  # Persisted inconsistent level/subclass fixture must not gain the level3 grant.
    if entry=='ready-action':
        body.update(entity_id=caster.id,action_type='spell',target_id=caster.id,trigger='target_moves')
    await db_session.commit()
    saved=mechanics(session,caster,combat)
    from services import dnd_dice
    def no_roll(*_):
        raise AssertionError('Armor rejection must occur before spell dice')
    monkeypatch.setattr(dnd_dice.random,'randint',no_roll)
    rejected=await client.post(url+'/'+entry,headers=headers,json=body)
    assert rejected.status_code==400 and reason in rejected.text,rejected.text
    await reload(db_session,session,caster,combat)
    assert mechanics(session,caster,combat)==saved
