"""World Absorb uses the original return event, never a synthetic initiative."""
from copy import deepcopy
from types import SimpleNamespace

import pytest
from fastapi import HTTPException

from models import Character, Session
from services.gameplay_domain import read_gameplay_state, write_gameplay_state
from services.long_casting_clock_service import world_tick
from services.combat_absorb_elements_service import advance_absorb_elements, eligible_absorb_rider, consume_absorb_rider


@pytest.fixture
def scene(monkeypatch):
    session = Session(id='world', user_id='owner', game_state={}, combat_active=False, current_scene='room')
    actor = Character(id='ward', name='Ward', char_class='Wizard', level=5, subclass=None,
        hp_current=100, ability_scores={'str':10,'dex':10,'con':10,'int':16,'wis':10,'cha':10},
        derived={'hp_max':100}, conditions=[], condition_durations={}, class_resources={},
        known_spells=['Absorb Elements'], prepared_spells=['Absorb Elements'],
        spell_slots={'1st':2,'3rd':1}, equipment={}, session_id='world', is_player=True, user_id='owner')
    async def others(*args, **kwargs): return [actor]
    async def operator(*args, **kwargs): return 'owner'
    monkeypatch.setattr('services.spell_component_service.session_component_others', others)
    monkeypatch.setattr('services.character_control_service.character_operator', operator)
    event={'id':'event','key':'cast','target_id':'ward','trigger_user_id':'owner',
        'hazard':{'damage_type':'fire','rolled_damage':12,'label':'Flames','save_half':True},
        'save':{'success':False,'d20':1,'total':1,'dc':12}}
    return session, actor, event


def advance_tick(session):
    state=read_gameplay_state(session)
    state.world.clock.subminute_rounds += 1
    write_gameplay_state(session,state)


async def test_world_payment_and_expiry_preserve_original_resistance_source(scene):
    from services.world_banishment_return_absorb import (
        offer_world_return_absorb, resolve_world_return_absorb, settle_world_return_absorb)
    from services.combat_absorb_elements_service import advance_world_absorb_character
    session, actor, event=scene
    actor.conditions=['fire_resistance']
    prompt=await offer_world_return_absorb(None,session,event,actor)
    assert prompt['damage_before']==6 and prompt['damage_after']==6
    assert [o['spell_slot_level'] for o in prompt['options']]==[1,3]
    req=SimpleNamespace(prompt_id=prompt['id'],reaction_type='absorb_elements',spell_slot_level=3)
    effect=await resolve_world_return_absorb(None,session,event,actor,prompt,req)
    assert effect['damage_dice']=='3d6' and actor.hp_current==100 and actor.spell_slots=={'1st':2,'3rd':0}
    assert effect['outcome'] == 'pending' and 'absorb_elements' not in actor.class_resources
    settle_world_return_absorb(session,event,actor,outcome='resolved')
    advance_world_absorb_character(actor,session)
    assert 'absorb_elements' in actor.class_resources
    advance_tick(session); advance_world_absorb_character(actor,session)
    assert 'absorb_elements' not in actor.class_resources and 'fire_resistance' in actor.conditions


@pytest.mark.parametrize('mutation',['slot','condition','budget','fact'])
async def test_unpayable_or_changed_original_choice_never_spends(scene,mutation):
    from services.world_banishment_return_absorb import offer_world_return_absorb, resolve_world_return_absorb
    from services.exploration_counter_context import budget,save_budget
    session,actor,event=scene
    prompt=await offer_world_return_absorb(None,session,event,actor)
    if mutation=='slot': actor.spell_slots={'1st':2,'3rd':0}
    if mutation=='condition': actor.conditions=['incapacitated']
    if mutation=='budget':
        clock=budget(session); clock.used.append(actor.id); save_budget(session,clock)
    if mutation=='fact': event['hazard']['rolled_damage']=18
    before=deepcopy((actor.spell_slots,actor.class_resources,actor.conditions,session.game_state))
    req=SimpleNamespace(prompt_id=prompt['id'],reaction_type='absorb_elements',spell_slot_level=3)
    with pytest.raises(HTTPException) as exc:
        await resolve_world_return_absorb(None,session,event,actor,prompt,req)
    assert exc.value.status_code==409
    assert (actor.spell_slots,actor.class_resources,actor.conditions,session.game_state)==before
    if mutation!='fact':
        req.reaction_type='decline'
        result=await resolve_world_return_absorb(None,session,event,actor,prompt,req)
        assert result['declined'] and (actor.spell_slots,actor.class_resources,actor.conditions,session.game_state)==before


@pytest.mark.parametrize('first',[True,False])
def test_same_tick_entry_first_real_own_turn_enables_one_rider(scene,first):
    from services.combat_absorb_elements_service import apply_world_absorb_elements_state, prepare_absorb_elements_combat, bind_world_absorb_elements
    session,actor,_=scene
    apply_world_absorb_elements_state(actor,'cold',3,session=session)
    original=actor.class_resources['absorb_elements']['cast_id']
    prepare_absorb_elements_combat(actor,session)
    order=[{'character_id':'ward'},{'character_id':'enemy'}]
    combat=SimpleNamespace(id='new',turn_order=order,current_turn_index=0 if first else 1,round_number=1)
    bind_world_absorb_elements(actor,session,combat)
    assert actor.class_resources['absorb_elements']['cast_id']==original
    assert eligible_absorb_rider(actor,combat) is None
    if not first: assert 'cold_resistance' in actor.conditions
    combat.current_turn_index=0
    advance_absorb_elements(actor,combat,phase='start')
    rider=eligible_absorb_rider(actor,combat)
    assert rider['damage_dice']=='3d6' and 'cold_resistance' not in actor.conditions
    consume_absorb_rider(actor,rider)
    assert eligible_absorb_rider(actor,combat) is None


def test_late_entry_does_not_recreate_expired_source_or_legacy_world_record(scene):
    from services.combat_absorb_elements_service import apply_world_absorb_elements_state, prepare_absorb_elements_combat, bind_world_absorb_elements
    session,actor,_=scene
    apply_world_absorb_elements_state(actor,'cold',1,session=session)
    advance_tick(session); prepare_absorb_elements_combat(actor,session)
    combat=SimpleNamespace(id='new',turn_order=[{'character_id':'ward'}],current_turn_index=0,round_number=1)
    bind_world_absorb_elements(actor,session,combat)
    assert not actor.conditions and 'absorb_elements' not in actor.class_resources
    actor.class_resources={'absorb_elements':{'damage_type':'fire','damage_dice':'4d6'}}
    prepare_absorb_elements_combat(actor,session)
    assert 'absorb_elements' not in actor.class_resources


@pytest.mark.parametrize('kind',['zero','immune','unsupported'])
async def test_no_window_without_actual_eligible_element_damage(scene,kind):
    from services.world_banishment_return_absorb import offer_world_return_absorb
    session,actor,event=scene
    if kind=='zero': event['hazard']['rolled_damage']=0
    if kind=='immune': actor.derived={'hp_max':100,'immunities':['fire']}
    if kind=='unsupported': event['hazard']['damage_type']='poison'
    before=deepcopy((actor.class_resources,session.game_state,event))
    assert await offer_world_return_absorb(None,session,event,actor) is None
    assert (actor.class_resources,session.game_state,event)==before


def test_missing_legacy_resource_is_not_materialized_by_world_or_entry(scene):
    from services.combat_absorb_elements_service import advance_world_absorb_character, prepare_absorb_elements_combat, bind_world_absorb_elements
    session,actor,_=scene
    actor.class_resources=None
    for function,args in [(advance_world_absorb_character,(actor,session)),
            (prepare_absorb_elements_combat,(actor,session)),
            (bind_world_absorb_elements,(actor,session,SimpleNamespace(id='new',turn_order=[])))]:
        function(*args)
        assert actor.class_resources is None
