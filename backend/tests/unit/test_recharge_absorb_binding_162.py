"""Original recharge identities must be checked before any defensive payment."""
from copy import deepcopy
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from fastapi import HTTPException

from models import Character, CombatState
from services import combat_recharge_absorb_service as service
from services.combat_turn_state_service import get_turn_state


@pytest.fixture
async def offered(monkeypatch):
    actor = Character(id='ward', session_id='session', name='Ward', race='Human', char_class='Wizard',
        level=5, hp_current=30, ability_scores={'str':10,'dex':10,'con':10,'int':16,'wis':10,'cha':10},
        derived={'hp_max':30,'ac':12,'speed':30}, conditions=[], condition_durations={},
        known_spells=['Absorb Elements'], prepared_spells=['Absorb Elements'],
        spell_slots={'1st':1,'3rd':1}, class_resources={}, equipment={})
    combat = CombatState(id='combat', session_id='session', current_turn_index=0, round_number=1,
        turn_order=[{'character_id':'source','is_enemy':True},{'character_id':'ward'}],
        turn_states={}, entity_positions={'source':{'x':1,'y':1},'ward':{'x':3,'y':1}})
    event = {'target_id':'ward','target_type':'character','damage_type':'fire','damage':12,
        'save_result':{'ability':'dex','dc':15,'d20':1,'total':1,'success':False},
        'target_snapshot':{'id':'ward','hp_current':30},'defense_resolved':False}
    frame = {'id':'original-ability','version':1,'combat_id':'combat','turn_token':'1:0:source',
        'source_id':'source','source_name':'Dragon','phase':'defenses','target_index':0,
        'ability':{'id':'breath','name':'Fire Breath','damage_type':'fire'},
        'base_damage':12,'damage_roll':{'rolls':[6,6],'total':12},'targets':[event],
        'turn_order':deepcopy(combat.turn_order),'next_index':1}
    from services.combat_recharge_sequence_service import recharge_fingerprint
    frame['fingerprint']=recharge_fingerprint(frame)
    combat.turn_states = {'source':{service.PARENT:frame}}
    session = SimpleNamespace(id='session',game_state={})
    db = SimpleNamespace(get=AsyncMock(return_value=actor))
    from services import character_control_service, spell_component_service
    monkeypatch.setattr(character_control_service,'character_operator',AsyncMock(return_value='operator'))
    monkeypatch.setattr(spell_component_service,'session_component_others',AsyncMock(return_value=[]))
    public = await service.offer_recharge_absorb(db,session,combat,frame,event)
    assert public and {row['spell_slot_level'] for row in public['options']} == {1,3}
    return db,session,combat,frame,event,actor,public


@pytest.mark.parametrize('tamper', ['frame_id','saved_damage','saved_save','index','turn','target','next_index'])
async def test_recharge_changed_parent_rejects_before_payment_or_resume(offered,monkeypatch,tamper):
    db,session,combat,frame,event,actor,public = offered
    pending = get_turn_state(combat,actor.id)['pending_attack_reaction']
    req = SimpleNamespace(character_id=actor.id,combat_id=combat.id,pending_spell_id=None,
        pending_reaction_id=public['pending_reaction_id'],target_id='source',
        reaction_type='absorb_elements',spell_slot_level=3)
    if tamper == 'frame_id': frame['id']='replacement-ability'
    elif tamper == 'saved_damage': event['damage']=99
    elif tamper == 'saved_save': event['save_result']={**event['save_result'],'d20':20,'success':True}
    elif tamper == 'index': frame['target_index']=1
    elif tamper == 'turn': combat.current_turn_index=1
    elif tamper == 'next_index': frame['next_index']=99
    else: req.target_id='unrelated-target'
    from services import defense_counterspell_service
    payment = AsyncMock(side_effect=AssertionError('payment preceded parent validation'))
    resume = AsyncMock(side_effect=AssertionError('resumed replaced parent'))
    monkeypatch.setattr(defense_counterspell_service,'pay_defense_spell',payment)
    monkeypatch.setattr(service,'_resume',resume)
    before=deepcopy((combat.turn_states,actor.spell_slots,actor.hp_current,actor.class_resources))
    with pytest.raises(HTTPException) as failure:
        await service.resolve(db,session,combat,actor,req,pending)
    assert failure.value.status_code == 409
    assert (combat.turn_states,actor.spell_slots,actor.hp_current,actor.class_resources) == before
    payment.assert_not_awaited()
    resume.assert_not_awaited()


async def test_recharge_reoffer_and_public_lost_slot_keep_original_decline(offered,monkeypatch):
    db,session,combat,frame,event,actor,public=offered
    pending=deepcopy(get_turn_state(combat,actor.id)['pending_attack_reaction'])
    reoffer=await service.offer_recharge_absorb(db,session,combat,frame,event)
    assert reoffer['pending_reaction_id'] == public['pending_reaction_id']
    assert get_turn_state(combat,actor.id)['pending_attack_reaction'] == pending
    actor.spell_slots={'1st':0,'3rd':0}
    projected=await service.project_recharge_absorb(db,session,combat,actor,pending)
    assert projected['can_decline'] and projected['options'] == []
    assert service.FRAME not in str(projected) and 'save_result' not in str(projected)
    resume=AsyncMock(return_value={'damage':12,'pending_defense':False})
    monkeypatch.setattr(service,'_resume',resume)
    req=SimpleNamespace(character_id=actor.id,combat_id=combat.id,pending_spell_id=None,
        pending_reaction_id=public['pending_reaction_id'],target_id='source',
        reaction_type='decline',spell_slot_level=None)
    result=await service.resolve(db,session,combat,actor,req,pending)
    assert result['reaction_effect'] == {'declined':True}
    assert event['defense_resolved'] and event['damage'] == 12
    assert actor.spell_slots == {'1st':0,'3rd':0} and actor.hp_current == 30
    assert not get_turn_state(combat,actor.id).get('reaction_used')
    assert not get_turn_state(combat,actor.id).get('pending_attack_reaction')
    resume.assert_awaited_once()


async def test_recharge_explicit_unavailable_slot_preserves_saved_wait(offered,monkeypatch):
    db,session,combat,frame,event,actor,public=offered
    pending=get_turn_state(combat,actor.id)['pending_attack_reaction']
    req=SimpleNamespace(character_id=actor.id,combat_id=combat.id,pending_spell_id=None,
        pending_reaction_id=public['pending_reaction_id'],target_id='source',
        reaction_type='absorb_elements',spell_slot_level=2)
    resume=AsyncMock()
    monkeypatch.setattr(service,'_resume',resume)
    before=deepcopy((combat.turn_states,actor.spell_slots,actor.class_resources))
    with pytest.raises(HTTPException) as failure:
        await service.resolve(db,session,combat,actor,req,pending)
    assert failure.value.status_code == 409
    assert (combat.turn_states,actor.spell_slots,actor.class_resources) == before
    resume.assert_not_awaited()
