"""Representative 1-5 builds through create/level-up/combat APIs and real rest settlement.
No model calls: this suite validates mechanics, not narrative quality or class balance.
"""
from tests.level_up_helpers import level_up_intent
from copy import deepcopy
from uuid import uuid4
from unittest.mock import AsyncMock
import pytest
from api.auth import create_token
from models import Character, CombatState
from services.dnd_rules import HIT_DICE, CLASS_SKILL_CHOICES, STARTING_SPELLS_COUNT, get_cantrips_count
from services.dnd_subclass_progression import subclass_options_for_class, subclass_unlock_level
from services.spell_service import spell_service
from api.game_routes.campaign import _apply_rest_to_character

pytestmark=pytest.mark.integration
FEATURES={'Barbarian':'rage','Bard':'bardic_inspiration','Druid':'wild_shape','Fighter':'second_wind',
          'Monk':'ki_patient_defense','Paladin':'lay_on_hands','Rogue':'cunning_action_dash'}
SPELLS={'Cleric':'治愈创伤','Sorcerer':'魔法飞弹','Warlock':'诡异诅咒','Wizard':'魔法飞弹'}

@pytest.mark.parametrize('cls',sorted(HIT_DICE))
async def test_created_level_one_to_five_build_uses_core_action_and_rest(cls,client,db_session,sample_user,sample_module,sample_session,monkeypatch,combat_server_dice):
    monkeypatch.setattr('api.combat.class_features.narrate_action',AsyncMock(return_value=None))
    headers={'Authorization':f'Bearer {create_token(sample_user.id,sample_user.username)}'}
    skill=CLASS_SKILL_CHOICES[cls]
    spells=[s['name'] for s in spell_service.get_for_class(cls,1) if s['level']==1]
    preferred=SPELLS.get(cls)
    if preferred in spells:spells.remove(preferred);spells.insert(0,preferred)
    options=subclass_options_for_class(cls)
    subclass=options[0] if subclass_unlock_level(cls)==1 and options else None
    if cls == 'Cleric':
        from services.spell_reference_service import SpellReferenceIndex
        from services.subclass_spell_service import cleric_domain_choices
        prepared = cleric_domain_choices(cls, subclass, 1, SpellReferenceIndex())
        spells = [name for name in spells if name not in prepared]
    create={'module_id':sample_module.id,'name':f'Core {cls}','race':'Human','char_class':cls,'level':1,
            'background':'Soldier','alignment':'Neutral',
            'ability_scores':{'str':15,'dex':13,'con':14,'int':12,'wis':10,'cha':8},
            'proficient_skills':skill['options'][:skill['count']], 'equipment_choice':0,
            'cantrips':[s['name'] for s in spell_service.get_cantrips_for_class(cls)][:get_cantrips_count(cls,1)],
            'known_spells':spells[:STARTING_SPELLS_COUNT.get(cls,0)]}
    if cls=='Fighter':create['fighting_style']='Defense'
    if subclass:create['subclass']=subclass
    response=await client.post('/characters/create',headers=headers,json=create)
    assert response.status_code==200,response.text
    character=await db_session.get(Character,response.json()['id'])
    first_hp=character.derived['hp_max']
    for level in range(2,6):
        payload={'use_average_hp':True}
        if level==4:payload['ability_score_increases']={'str':1,'con':1}
        if not character.subclass and level>=subclass_unlock_level(cls) and options:
            payload['subclass_choice']=options[0]
        if cls in {'Paladin','Ranger'} and level==2:payload['fighting_style_choice']='Defense'
        chosen=character.subclass or payload.get('subclass_choice','')
        if 'Battle Master' in chosen and level==3:payload['maneuver_choices']=['precision','trip','disarm']
        response=await client.post(f'/characters/{character.id}/level-up',headers=headers,json=level_up_intent(character, payload))
        assert response.status_code==200,(cls,level,response.text)
        await db_session.refresh(character)
        assert character.level==level
    assert character.derived['hp_max']>first_hp and character.derived['proficiency_bonus']==3
    session=sample_session
    session.player_character_id=character.id;session.combat_active=True;character.session_id=session.id
    character.hp_current=max(1,character.derived['hp_max']-8)
    if cls == 'Cleric':
        gear = character.equipment or {}
        character.equipment = {**gear, 'weapons': [
            {**item, 'held': False, 'equipped': False} if isinstance(item, dict) else item
            for item in gear.get('weapons', [])]}
    ally=Character(id=str(uuid4()),session_id=session.id,is_player=False,name='Ally',char_class='Fighter',level=1,
        race='Human',ability_scores=character.ability_scores,derived={'hp_max':12,'ac':12},hp_current=6,class_resources={})
    db_session.add(ally)
    session.game_state={**session.game_state,'companion_ids':[ally.id], 'enemies':[{'id':'foe','name':'Target','hp_current':100,'derived':{'hp_max':100,'ac':10}}]}
    combat=CombatState(session_id=session.id,round_number=1,current_turn_index=0,
        turn_order=[{'character_id':character.id,'is_player':True},{'character_id':'foe','is_enemy':True}],
        entity_positions={character.id:{'x':5,'y':5},ally.id:{'x':5,'y':6},'foe':{'x':6,'y':5}},turn_states={})
    db_session.add(combat);await db_session.commit()
    combat_server_dice(d20=[15],damage=[3])
    url=f'/game/combat/{session.id}'
    token=f'1:0:{character.id}'
    identity={'request_id':str(uuid4()),'combat_id':combat.id,'expected_turn_token':token}
    before_resources=deepcopy(character.class_resources)
    if cls in FEATURES:
        payload={**identity,'entity_id':character.id,'feature_name':FEATURES[cls]}
        if cls=='Druid':payload['form_name']='Wolf'
        if cls=='Bard':payload['target_id']=ally.id
        response=await client.post(url+'/class-feature',headers=headers,json=payload)
        assert response.status_code==200,response.text
        repeated=await client.post(url+'/class-feature',headers=headers,json=payload)
        assert repeated.json()==response.json()
    elif cls in SPELLS:
        payload={**identity,'caster_id':character.id,'spell_name':SPELLS[cls],'spell_level':1,
                 'target_ids':[character.id if cls=='Cleric' else 'foe']}
        if cls=='Warlock':payload['spell_level']=3
        if cls=='Sorcerer':payload['metamagic']='quickened'
        response=await client.post(url+'/spell',headers=headers,json=payload)
        assert response.status_code==200,response.text
    else:
        response=await client.post(url+'/action',headers=headers,json={**identity,'entity_id':character.id,
            'target_id':'foe','action_text':'普通攻击'})
        assert response.status_code==200,response.text
    await db_session.refresh(character);await db_session.refresh(combat)
    if cls=='Druid':assert character.class_resources['wild_shape_hp']==11
    if cls=='Sorcerer':assert character.class_resources['sorcery_points']==3
    if cls=='Monk':assert character.class_resources['ki_remaining']==4
    if cls=='Fighter':assert character.class_resources['second_wind_used']
    if cls=='Bard':assert character.class_resources['bardic_inspiration_remaining']==before_resources['bardic_inspiration_remaining']-1
    session.combat_active=False
    short=_apply_rest_to_character(character,'short')
    if cls=='Druid':assert character.class_resources['wild_shape_remaining']==2 and 'wild_shape_active' not in character.class_resources
    if cls=='Monk':assert character.class_resources['ki_remaining']==5
    if cls=='Fighter':assert not character.class_resources['second_wind_used']
    if cls=='Sorcerer':assert character.class_resources['sorcery_points']==3  # no short-rest refill
    if cls=='Warlock':assert character.spell_slots==character.derived['spell_slots_max']
    long=_apply_rest_to_character(character,'long')
    await db_session.commit();await db_session.refresh(character)
    assert character.hp_current==character.derived['hp_max']
    assert character.spell_slots==character.derived.get('spell_slots_max',{})
    if cls=='Sorcerer':assert character.class_resources['sorcery_points']==5
    assert short['name']==character.name and long['name']==character.name
