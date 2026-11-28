import asyncio
from copy import deepcopy
import pytest
from sqlalchemy import select
from models import GameLog
from tests.integration.test_enemy_physical_weapons import enemy_battle, attack  # noqa: F401
from tests.integration.test_incoming_attack_timing import incoming_battle  # noqa: F401
from tests.integration.test_protection_style import protection_battle, choice as protection_choice  # noqa: F401
from tests.integration.test_legendary_protection import battle as legendary_battle, start  # noqa: F401
from tests.integration.test_ready_incoming_reactions import prepare_ready
from tests.integration.test_movement_incoming_reactions import choice
from tests.integration.test_damage_origin_paths import stone
from tests.integration.test_authored_module_import import upload_env,upload,PACKAGE  # noqa: F401
from services.game_combat_setup_service import build_enemy_from_module

pytestmark=pytest.mark.integration


async def test_author_import_preserves_structured_attack_facts(client,db_session,sample_user,upload_env):
    import json
    from models import Module
    from services.combat_enemy_weapon_service import available_enemy_actions
    package=json.loads(PACKAGE.read_text(encoding='utf-8'))
    package['content']['monsters'][0].update(weapon_attacks_magical=True,
        actions=[{'name':'Claw','natural':True,'type':'melee_attack','attack_kind':'weapon',
            'damage_dice':'1d6','damage_type':'slashing','attack_bonus':4}])
    response=await upload(client,sample_user,json.dumps(package).encode())
    assert response.status_code==200,response.text
    module=await db_session.get(Module,response.json()['id'])
    monster=module.parsed_content['monsters'][0]
    enemy=build_enemy_from_module(monster)
    assert enemy['weapon_attacks_magical'] is True
    assert available_enemy_actions(enemy)[0]['magical'] is True
    upload_env[1].assert_not_called()


async def test_legendary_save_does_not_inherit_weapon_trait(client,db_session,legendary_battle,
        boss_window_intent,combat_server_dice):
    session,guard,combat,headers,_,ward=legendary_battle
    await stone(db_session,session,ward)
    enemies=deepcopy(session.game_state['enemies'])
    enemies[0].update(weapon_attacks_magical=True)
    enemies[0]['legendary_actions'][0].update(attack_kind='weapon',save_ability='dex',save_dc=30,
        damage_dice='1d10')
    session.game_state={**session.game_state,'enemies':enemies}
    await db_session.commit()
    combat_server_dice(d20=[2],damage=[9])
    root,response=await start(client,legendary_battle,boss_window_intent)
    assert response['resolution']=='save',response
    assert 'magical' not in response['dice_result']


@pytest.mark.parametrize('kind,trait,explicit,expected',[
    ('weapon',True,None,9),('weapon',False,False,4),('weapon',None,None,9),
    ('spell',False,None,9),(None,True,None,9)])
async def test_imported_enemy_source_and_unknown_prompt_survive_reload(client,db_session,enemy_battle,
        combat_server_dice,kind,trait,explicit,expected):
    session,hero,old,combat,headers=enemy_battle
    hero.char_class,hero.level='Rogue',5
    await stone(db_session,session,hero)
    enemy=build_enemy_from_module({'name':'Source tester','hp':100,'speed':0,'weapon_attacks_magical':trait,
        'actions':[{'name':'Claw','natural':True,'type':'melee_attack','attack_kind':kind,'magical':explicit,
            'attack_bonus':8,'damage_dice':'1d10','damage_type':'slashing'}]})
    enemy['id']=old['id']
    session.game_state={**session.game_state,'enemies':[enemy]}
    await db_session.commit()
    combat_server_dice(d20=[15],damage=[9])
    response=await attack(client,enemy_battle)
    assert response.status_code==200 and response.json()['reaction_prompt'],response.text
    prompt=response.json()['reaction_prompt']
    unknown=kind is None or (kind=='weapon' and trait is None and explicit is None)
    assert bool(prompt.get('damage_resolution_components')) is unknown
    url=f'/game/combat/{session.id}'
    snapshot=(await client.get(url,headers=headers)).json()
    saved_prompt=snapshot['turn_states'][hero.id]['pending_attack_reaction']
    assert bool(saved_prompt.get('damage_resolution_components')) is unknown
    await db_session.refresh(session)
    enemies=deepcopy(session.game_state['enemies'])
    enemies[0]['weapon_attacks_magical']=not trait
    enemies[0]['actions'][0].update(magical=False,attack_kind='weapon')
    session.game_state={**session.game_state,'enemies':enemies}
    await db_session.commit()
    command={'character_id':hero.id,'combat_id':combat.id,'reaction_type':'decline',
        'pending_reaction_id':prompt['pending_reaction_id'],'target_id':enemy['id']}
    a,b=await asyncio.gather(*(client.post(url+'/reaction',headers=headers,json=command) for _ in range(2)))
    assert a.status_code==b.status_code==200,(a.text,b.text)
    assert a.json()==b.json()
    result=a.json()['reaction_effect']['incoming_attack']
    assert result['damage']==expected
    assert bool(result.get('damage_resolution_components')) is unknown
    await db_session.refresh(hero)
    assert hero.hp_current==100-expected
    if unknown:
        logs=(await db_session.scalars(select(GameLog).where(GameLog.session_id==session.id))).all()
        assert any((log.dice_result or {}).get('damage_resolution_components') for log in logs)


@pytest.mark.parametrize('kind', ['weapon','spell',None])
async def test_legendary_captures_trait_before_protection_pause(client,db_session,legendary_battle,
        boss_window_intent,combat_server_dice,kind):
    session,guard,combat,headers,_,ward=legendary_battle
    await stone(db_session,session,ward)
    enemies=deepcopy(session.game_state['enemies'])
    enemies[0]['weapon_attacks_magical']=True
    enemies[0]['legendary_actions'][0].update(attack_kind=kind,damage_dice='1d10')
    session.game_state={**session.game_state,'enemies':enemies}
    await db_session.commit()
    root,first=await start(client,legendary_battle,boss_window_intent)
    assert first['resolution']=='before_attack'
    await db_session.refresh(session)
    enemies=deepcopy(session.game_state['enemies'])
    enemies[0]['weapon_attacks_magical']=False
    enemies[0]['legendary_actions'][0].update(magical=False)
    session.game_state={**session.game_state,'enemies':enemies}
    await db_session.commit()
    combat_server_dice(d20=[18],damage=[9])
    url=f'/game/combat/{session.id}'
    command=protection_choice(guard,combat,first['reaction_prompt'],'decline')
    result=await client.post(url+'/reaction',headers=headers,json=command)
    assert result.status_code==200,result.text
    assert (await client.post(url+'/reaction',headers=headers,json=command)).json()==result.json()
    final=await client.post(url+'/legendary-action',headers=headers,json=root)
    assert final.status_code==200 and not final.json()['pending_save'],final.text
    await db_session.refresh(ward)
    assert ward.hp_current==21
    logs=(await db_session.scalars(select(GameLog).where(GameLog.session_id==session.id))).all()
    assert any((log.dice_result or {}).get('damage_resolution_components') for log in logs) is (kind is None)


async def test_ready_monster_preserves_captured_magic_trait(client,db_session,incoming_battle,combat_server_dice):
    session,hero,combat,headers,_=incoming_battle
    body=await prepare_ready(db_session,incoming_battle)
    await stone(db_session,session,hero)
    enemies=deepcopy(session.game_state['enemies'])
    enemies[0]['weapon_attacks_magical']=True
    enemies[0]['actions']=[{'name':'Claw','natural':True,'type':'melee_attack','attack_kind':'weapon',
        'attack_bonus':8,'damage_dice':'1d10','damage_type':'slashing'}]
    session.game_state={**session.game_state,'enemies':enemies}
    await db_session.commit()
    combat_server_dice(d20=[19],damage=[9])
    url=f'/game/combat/{session.id}'
    first=await client.post(url+'/move',headers=headers,json=body)
    assert first.status_code==200 and first.json()['pending_movement'],first.text
    await db_session.refresh(session)
    enemies=deepcopy(session.game_state['enemies'])
    enemies[0]['weapon_attacks_magical']=False
    session.game_state={**session.game_state,'enemies':enemies}
    await db_session.commit()
    command=choice(hero,combat,first.json()['reaction_prompt'],'decline')
    result=await client.post(url+'/reaction',headers=headers,json=command)
    assert result.status_code==200 and not result.json()['pending_movement'],result.text
    await db_session.refresh(hero)
    assert hero.hp_current==21
    assert (await client.post(url+'/reaction',headers=headers,json=command)).json()==result.json()


@pytest.mark.parametrize('trait', [True,None])
async def test_immediate_ai_unknown_origin_has_a_durable_explanation(client,db_session,enemy_battle,
        combat_server_dice,trait):
    session,hero,enemy,combat,headers=enemy_battle
    hero.char_class,hero.level='Fighter',1
    await stone(db_session,session,hero)
    enemies=deepcopy(session.game_state['enemies'])
    enemies[0].update(weapon_attacks_magical=trait,actions=[{'name':'Claw','natural':True,
        'type':'melee_attack','attack_kind':'weapon','attack_bonus':8,'damage_dice':'1d10','damage_type':'slashing'}])
    session.game_state={**session.game_state,'enemies':enemies}
    await db_session.commit()
    combat_server_dice(d20=[15],damage=[9])
    response=await attack(client,enemy_battle)
    assert response.status_code==200 and response.json()['damage']==9,response.text
    await db_session.refresh(hero)
    assert hero.hp_current==91
    logs=(await db_session.scalars(select(GameLog).where(GameLog.session_id==session.id))).all()
    evidence=[log for log in logs if (log.dice_result or {}).get('damage_resolution_components')]
    assert len(evidence)==(1 if trait is None else 0)
    if evidence:
        assert evidence[0].dice_result['damage_resolution_components'][0]['unverified_origin_damage']==9


@pytest.mark.parametrize('trait', [True,None])
async def test_opportunity_magic_trait_and_immediate_unknown_log(client,db_session,incoming_battle,
        combat_server_dice,trait):
    from tests.integration.test_movement_incoming_reactions import prepare
    session,hero,combat,headers,_=incoming_battle
    body=await prepare(db_session,incoming_battle)
    hero.class_resources={}
    await stone(db_session,session,hero)
    enemies=deepcopy(session.game_state['enemies'])
    enemies[0].update(weapon_attacks_magical=trait,actions=[{'name':'Claw','natural':True,
        'type':'melee_attack','attack_kind':'weapon','attack_bonus':8,'damage_dice':'1d10','damage_type':'slashing'}])
    session.game_state={**session.game_state,'enemies':enemies}
    await db_session.commit()
    combat_server_dice(d20=[19],damage=[9])
    url=f'/game/combat/{session.id}/move'
    result=await client.post(url,headers=headers,json=body)
    assert result.status_code==200 and not result.json().get('pending_movement'),result.text
    assert (await client.post(url,headers=headers,json=body)).json()==result.json()
    await db_session.refresh(hero)
    assert hero.hp_current==21
    logs=(await db_session.scalars(select(GameLog).where(GameLog.session_id==session.id))).all()
    evidence=[(log.dice_result or {}).get('incoming_attack',{}).get('damage_resolution_components') for log in logs]
    assert any(evidence) is (trait is None)


def bind_greatsword(enemy, action_origin, weapon_origin):
    enemy['actions'] = [{
        'name': 'Greatsword', 'type': 'melee_attack', 'attack_kind': 'weapon',
        'weapon_instance_id': 'bound-sword', 'attack_bonus': 8, 'damage_dice': '1d10',
        'damage_type': 'slashing', 'magical': action_origin,
    }]
    enemy['equipment'] = {'weapons': [{
        'name': 'Greatsword', 'instance_id': 'bound-sword', 'quantity': 1, 'equipped': True,
        'magical': weapon_origin,
    }]}
    enemy['physical_weapons_version'] = 1


@pytest.mark.parametrize('action_origin,weapon_origin,damage,unknown', [
    pytest.param(None, False, 4, False, id='null-action-ordinary-item'),
    pytest.param(None, True, 9, False, id='null-action-magical-item'),
    pytest.param(None, None, 9, True, id='null-action-unknown-item'),
    pytest.param('false', False, 9, True, id='malformed-action-stays-unknown'),
    pytest.param(False, True, 4, False, id='explicit-action-takes-precedence'),
    pytest.param(True, False, 9, False, id='explicit-magical-action-takes-precedence'),
])
async def test_bound_weapon_origin_from_original_hit_survives_reaction(
        client, db_session, enemy_battle, combat_server_dice, action_origin, weapon_origin, damage, unknown):
    session, hero, _, combat, headers = enemy_battle
    hero.char_class, hero.level = 'Rogue', 5
    await stone(db_session, session, hero)
    enemies = deepcopy(session.game_state['enemies'])
    bind_greatsword(enemies[0], action_origin, weapon_origin)
    session.game_state = {**session.game_state, 'enemies': enemies}
    await db_session.commit()

    url = f'/game/combat/{session.id}'
    combat_server_dice(d20=[15], damage=[9])
    hit = await attack(client, enemy_battle)
    assert hit.status_code == 200 and hit.json()['reaction_prompt'], hit.text
    first_prompt = hit.json()['reaction_prompt']
    snapshot = await client.get(url, headers=headers)
    assert snapshot.status_code == 200
    prompt = snapshot.json()['turn_states'][hero.id]['pending_attack_reaction']
    assert prompt['pending_reaction_id'] == first_prompt['pending_reaction_id']
    await db_session.refresh(hero)
    await db_session.refresh(session)
    assert hero.hp_current == 100
    enemies = deepcopy(session.game_state['enemies'])
    enemies[0]['equipment']['weapons'][0]['magical'] = not weapon_origin
    session.game_state = {**session.game_state, 'enemies': enemies}
    await db_session.commit()

    original = {**choice(hero, combat, prompt, 'decline'), 'target_id': enemies[0]['id']}
    first, retry = await asyncio.gather(*(client.post(url+'/reaction', headers=headers, json=original) for _ in range(2)))
    assert first.status_code == retry.status_code == 200, (first.text, retry.text)
    assert retry.json() == first.json()
    incoming = first.json()['reaction_effect']['incoming_attack']
    assert incoming['damage'] == damage
    for frame in (first_prompt, prompt, incoming):
        assert bool(frame.get('damage_resolution_components')) is unknown
    await db_session.refresh(hero)
    assert hero.hp_current == 100 - damage


@pytest.mark.parametrize('weapon_origin,damage', [(False, 4), (True, 9)])
async def test_opportunity_reads_physical_item_when_action_origin_is_null(
        client, db_session, incoming_battle, combat_server_dice, weapon_origin, damage):
    from tests.integration.test_movement_incoming_reactions import prepare

    session, hero, combat, headers, _ = incoming_battle
    request = await prepare(db_session, incoming_battle)
    hero.class_resources = {}
    await stone(db_session, session, hero)
    enemies = deepcopy(session.game_state['enemies'])
    bind_greatsword(enemies[0], None, weapon_origin)
    session.game_state = {**session.game_state, 'enemies': enemies}
    await db_session.commit()

    combat_server_dice(d20=[19], damage=[9])
    url = f'/game/combat/{session.id}/move'
    response = await client.post(url, headers=headers, json=request)
    assert response.status_code == 200 and not response.json().get('pending_movement'), response.text
    assert (await client.post(url, headers=headers, json=request)).json() == response.json()
    await db_session.refresh(hero)
    await db_session.refresh(combat)
    assert hero.hp_current == 30 - damage
    assert combat.entity_positions[hero.id] == {'x': 8, 'y': 5}
    logs = (await db_session.scalars(select(GameLog).where(GameLog.session_id == session.id))).all()
    assert not any((row.dice_result or {}).get('incoming_attack', {}).get('damage_resolution_components')
                   for row in logs)


@pytest.mark.parametrize('stage', ['before_commit','after_commit'])
async def test_unknown_reaction_fault_does_not_lose_explanation_or_repeat_hp(client,db_session,enemy_battle,
        combat_server_dice,monkeypatch,stage):
    from api.combat import reactions
    session,hero,enemy,combat,headers=enemy_battle
    hero.char_class,hero.level='Rogue',5
    await stone(db_session,session,hero)
    enemies=deepcopy(session.game_state['enemies'])
    enemies[0]['actions']=[{'name':'Claw','natural':True,'type':'melee_attack','attack_kind':'weapon',
        'attack_bonus':8,'damage_dice':'1d10','damage_type':'slashing'}]
    session.game_state={**session.game_state,'enemies':enemies}
    await db_session.commit()
    combat_server_dice(d20=[15],damage=[9])
    first=await attack(client,enemy_battle)
    assert first.status_code==200,first.text
    command=choice(hero,combat,first.json()['reaction_prompt'],'uncanny_dodge')
    url=f'/game/combat/{session.id}/reaction'
    commit=reactions.commit_revisioned
    async def fault(db,session,**kwargs):
        if stage=='after_commit':
            await commit(db,session,**kwargs)
        raise RuntimeError('unknown-origin-fault')
    monkeypatch.setattr(reactions,'commit_revisioned',fault)
    with pytest.raises(RuntimeError,match='unknown-origin-fault'):
        await client.post(url,headers=headers,json=command)
    monkeypatch.setattr(reactions,'commit_revisioned',commit)
    await db_session.refresh(hero)
    assert hero.hp_current==(96 if stage=='after_commit' else 100)
    result=await client.post(url,headers=headers,json=command)
    assert result.status_code==200,result.text
    evidence=result.json()['reaction_effect']['incoming_attack']['damage_resolution_components'][0]
    assert evidence['unverified_origin_damage']==4 and evidence['reaction_reduction']==5
    assert (await client.post(url,headers=headers,json=command)).json()==result.json()
    await db_session.refresh(hero)
    assert hero.hp_current==96
