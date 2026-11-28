from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock
import pytest
from fastapi import HTTPException
from services.combat_core_spell_service import apply_core_spell, validate_core_spell, validate_teleport, wake_magical_sleep
from services.combat_condition_duration_service import tick_enemy_conditions, tick_character_conditions
from services.dnd_rules import apply_character_damage
from services.condition_time_service import advance_ordinary_condition_time


def creature(id, hp, **extra):
    return dict(id=id, name=id, hp_current=hp, conditions=[], condition_durations={}, **extra)


@pytest.mark.asyncio
async def test_sleep_pool_orders_skips_immune_and_preserves_hp_and_upcasts():
    targets=[creature('big',20),creature('elf',1,race='Half-Elf'),creature('small',3),
        creature('ally',7),creature('undead',1,creature_type='undead'),
        creature('immune',2,condition_immunities=['charmed'])]
    roller=Mock(return_value={'total':10,'notation':'7d8','rolls':[1,1,1,1,2,2,2]})
    result=await apply_core_spell(AsyncMock(),kind='sleep',caster_id='caster',spell_level=2,
        enemies=targets,target_ids=[t['id'] for t in targets],roller=roller)
    roller.assert_called_once_with('7d8')
    assert [r['target_id'] for r in result.aoe_results if r['applied']]==['small','ally']
    assert result.dice_detail['pool_remaining']==0
    assert targets[0]['hp_current']==20 and 'unconscious' not in targets[0]['conditions']
    assert 'prone' in targets[2]['conditions']
    tick_enemy_conditions(targets[2])
    assert targets[2]['condition_durations']['unconscious'] == 10
    assert advance_ordinary_condition_time(targets[2], elapsed_rounds=10) == ['unconscious']
    assert 'unconscious' not in targets[2]['conditions'] and 'magical_sleep' not in targets[2]['condition_durations']
    assert not wake_magical_sleep(targets[3],0)
    assert wake_magical_sleep(targets[3],1) and 'prone' in targets[3]['conditions']


@pytest.mark.asyncio
async def test_sleep_targets_are_derived_from_center_including_friend_and_not_client_list():
    positions={'caster':{'x':0,'y':0},'enemy':{'x':19,'y':0},'ally':{'x':18,'y':2},'far':{'x':19,'y':6}}
    enemies=[creature(key,10) for key in positions]
    ids=await validate_core_spell(AsyncMock(),name='Sleep',spell={},caster={},caster_id='caster',
        positions=positions,grid={},enemies=enemies,target_ids=['enemy'],aoe_center='18_0')
    assert ids==['enemy','ally']  # Targets may be beyond 90ft; only the center uses the range.


@pytest.mark.parametrize('destination,grid,conditions', [
    ('0_0',{},[]),('7_0',{},[]),('2_0',{'1_0':'wall'},[]),('2_0',{},['blinded']),
    ('-1_0',{},[]),('2_0',{'2_0':'total_cover'},[]),('20_0',{},[])])
def test_teleport_rejects_invalid_destination(destination,grid,conditions):
    with pytest.raises(HTTPException):
        validate_teleport(caster={'conditions':conditions},caster_id='caster',positions={'caster':{'x':0,'y':0}},grid=grid,destination=destination)


def test_teleport_can_cross_half_cover_and_difficult_ground_without_path_cost():
    point=validate_teleport(caster={},caster_id='caster',positions={'caster':{'x':0,'y':0}},
        grid={'1_0':'half_cover','2_0':'difficult'},destination='6_0')
    assert point=={'x':6,'y':0}


@pytest.mark.asyncio
async def test_spare_dying_stabilizes_without_healing_or_reviving_dead():
    target=creature('friend',0,death_saves={'successes':1,'failures':2})
    positions={'caster':{'x':0,'y':0},'friend':{'x':1,'y':0}}
    kwargs=dict(name='Spare the Dying',spell={},caster={},caster_id='caster',positions=positions,
        grid={},enemies=[target],target_ids=['friend'])
    await validate_core_spell(AsyncMock(),**kwargs)
    result=await apply_core_spell(AsyncMock(),kind='stabilize',caster_id='caster',spell_level=0,enemies=[target],target_ids=['friend'])
    assert target['hp_current']==0 and target['death_saves']['stable']
    assert 'unconscious' in target['conditions'] and result.result_heal==0
    target['death_saves']={'failures':3}
    with pytest.raises(HTTPException): await validate_core_spell(AsyncMock(),**kwargs)
    target['death_saves']={}
    target['creature_type']='construct'
    with pytest.raises(HTTPException): await validate_core_spell(AsyncMock(),**kwargs)


def test_temporary_hp_damage_wakes_sleep_but_lethal_damage_keeps_zero_hp_unconscious():
    char=SimpleNamespace(hp_current=10, derived={'hp_max':10}, conditions=['unconscious','prone'],
        condition_durations={'unconscious':10,'magical_sleep':{'source_id':'mage'}},
        class_resources={'temporary_hp':5}, death_saves={})
    apply_character_damage(char,2)
    assert char.hp_current==10 and 'unconscious' not in char.conditions
    char.conditions=['unconscious']
    char.condition_durations={'unconscious':10,'magical_sleep':{'source_id':'mage'}}
    apply_character_damage(char,13)
    assert char.hp_current==0 and 'unconscious' in char.conditions


def test_2014_bonus_spell_restricts_other_leveled_action_spells_both_orders():
    from services.combat_spell_roll_service import validate_spell_turn_state, CombatSpellRollError
    with pytest.raises(CombatSpellRollError): validate_spell_turn_state({'bonus_spell_cast':True},is_cantrip=False)
    with pytest.raises(CombatSpellRollError): validate_spell_turn_state({'leveled_action_spell_cast':True},action_cost='bonus')
    validate_spell_turn_state({'bonus_spell_cast':True},is_cantrip=True)


@pytest.mark.asyncio
async def test_control_spell_records_real_dc_and_can_end_on_repeat_save():
    from services.combat_spell_effect_service import apply_control_spell_to_target
    from services.combat_repeat_save_service import resolve_repeat_save_end_of_turn_saves
    enemy=creature('guard',20,derived={'saving_throws':{'wis':0}})
    await apply_control_spell_to_target(AsyncMock(),[enemy],'guard',session_id='session',
        condition_name='paralyzed',save_ability='wis',spell_save_dc=17,duration_rounds=10,
        caster_id='wizard',spell_name='Hold Person',is_concentration=True,
        d20_roller=lambda _: {'rolls':[1],'total':1})
    assert enemy['condition_durations']['paralyzed']['save_dc']==17
    assert enemy['condition_durations']['paralyzed']['duration_rounds']==10
    result=resolve_repeat_save_end_of_turn_saves(enemy,d20_value=20)
    assert result[0]['ended'] and 'paralyzed' not in enemy['conditions']


@pytest.mark.asyncio
async def test_ai_sleep_uses_the_same_hp_pool_for_both_sides():
    from services.combat_ai_spell_service import resolve_ai_spell_action
    enemies=[creature('mage',30,spell_slots={'1st':1},
        equipment={'gear':[{'name':'Component Pouch','quantity':1}]}),creature('friend',3)]
    character=SimpleNamespace(id='hero',name='Hero',hp_current=7,conditions=[],condition_durations={},race='Human',concentration=None)
    db=SimpleNamespace(get=AsyncMock(return_value=character))
    session=SimpleNamespace(game_state={'enemies':enemies})
    result=await resolve_ai_spell_action(db,session=session,actor_name='Mage',is_enemy=True,caster=enemies[0],
        actor_derived={},decided_target_id='hero',decided_reason='',decision={'action_type':'spell','action_name':'睡眠'},
        state=session.game_state,enemies=enemies,enemies_alive=enemies,all_characters=[{'id':'hero','hp_current':7}],
        positions={'mage':{'x':0,'y':0},'hero':{'x':8,'y':0},'friend':{'x':9,'y':0}},grid_data={},
        flag_modified_func=lambda *_:None,roll_dice_func=lambda expr:{'total':10,'notation':expr,'rolls':[2]*5})
    assert result.dice_detail['sleep_pool']==10 and enemies[0]['spell_slots']['1st']==0
    assert 'unconscious' in enemies[1]['conditions'] and 'unconscious' in character.conditions


@pytest.mark.parametrize('as_dict', [False, True])
def test_sleep_expiry_does_not_wake_dying_creature(as_dict):
    fields = creature('friend', 0)
    fields.update(conditions=['unconscious','prone'], condition_durations={'unconscious':1,'magical_sleep':{'source_id':'mage'}}, class_resources={})
    target = fields if as_dict else SimpleNamespace(**fields)
    removed = tick_enemy_conditions(target) if as_dict else tick_character_conditions(target)
    assert 'unconscious' not in removed
    assert 'unconscious' in (target['conditions'] if as_dict else target.conditions)
    assert not (target['condition_durations'] if as_dict else target.condition_durations)
