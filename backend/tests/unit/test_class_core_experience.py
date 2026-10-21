from types import SimpleNamespace as NS
from copy import deepcopy
import pytest
from fastapi import HTTPException
from services.dnd_rules import calc_derived, get_class_resource_defaults, get_effective_derived, apply_character_damage, apply_character_healing
from services.combat_class_feature_service import resolve_combat_class_feature, CombatClassFeatureError
from services.combat_service import CombatService
from services.wild_shape_service import form_options, natural_weapon, tick_form
from services.metamagic_service import tune_spell, spend_metamagic
from services.spell_service import spell_service
from services.combat_spell_effect_service import resolve_spell_condition_duration


def hero(cls='Druid',level=2,subclass=None):
    scores={'str':10,'dex':14,'con':14,'int':12,'wis':16,'cha':16}
    derived=calc_derived(cls,level,scores,subclass=subclass)
    return NS(id='hero',name='Hero',char_class=cls,level=level,subclass=subclass,ability_scores=scores,
        derived=derived,hp_current=derived['hp_max'],class_resources=get_class_resource_defaults(cls,level,subclass),
        conditions=[],condition_durations={},death_saves=None,concentration=None,equipment={},spell_slots=deepcopy(derived.get('spell_slots_max',{})))


def shape(player,form,monkeypatch,**turn):
    monkeypatch.setattr('services.combat_turn_state_service.flag_modified',lambda *a:None)
    state=dict(action_used=False,bonus_action_used=False,movement_max=6,movement_used=0,attacks_made=0,**turn)
    return resolve_combat_class_feature(feature='wild_shape',form_name=form,player=player,player_id='hero',
        combat=NS(turn_states={}),turn_state=state,combat_service=CombatService(),roll_dice_fn=lambda _:None)


def test_forms_level_gate_choice_and_unchanged_original_stats(monkeypatch):
    player=hero()
    original=deepcopy(player.derived)
    assert [o['value'] for o in form_options(player)]==['Wolf']
    with pytest.raises(CombatClassFeatureError):shape(player,'Bear',monkeypatch)
    assert player.class_resources['wild_shape_remaining']==2
    result=shape(player,'Wolf',monkeypatch)
    assert result.turn_state['action_used'] and result.turn_state['movement_max']==8
    assert player.derived==original and get_effective_derived(player)['ac']==13
    assert get_effective_derived(player)['attack_bonus']==4
    assert player.class_resources['wild_shape_hp']==11
    assert player.class_resources['wild_shape_rounds']==600
    tick_form(player,600)
    assert 'wild_shape_active' not in player.class_resources
    assert get_effective_derived(player)['ac']==original['ac']
    assert not form_options(hero(level=1))
    assert 'Black Bear' in [o['value'] for o in form_options(hero(level=4))]


def test_moon_form_bonus_action_bite_then_claw_and_temp_hp_before_form(monkeypatch):
    player=hero(subclass='Circle of the Moon')
    result=shape(player,'Bear',monkeypatch)
    assert result.turn_state['bonus_action_used'] and not result.turn_state['action_used']
    assert natural_weapon(player)['damage']=='1d8+4'
    assert natural_weapon(player,1)['damage']=='2d6+4'
    original_hp=player.hp_current
    player.class_resources={**player.class_resources,'temporary_hp':5,'wild_shape_hp':3}
    damage=apply_character_damage(player,4)
    assert damage['damage_to_wild_shape_hp']==0 and damage['temporary_hp_after']==1
    apply_character_healing(player,5)
    assert player.class_resources['wild_shape_hp']==8 and player.hp_current==original_hp
    apply_character_damage(player,12)
    assert 'wild_shape_active' not in player.class_resources and player.hp_current==original_hp-3


def test_metamagic_validates_class_level_type_points_and_extends_real_duration():
    caster=hero('Sorcerer',3)
    spell=spell_service.get('魔法飞弹')
    tuned=tune_spell(caster,spell,'quickened')
    assert tuned['casting_time']=='bonus_action' and spell['casting_time']=='action'
    spend_metamagic(caster,'quickened')
    assert caster.class_resources['sorcery_points']==1
    with pytest.raises(HTTPException):tune_spell(caster,spell,'quickened')
    with pytest.raises(HTTPException):tune_spell(hero('Wizard',3),spell,'extended')
    with pytest.raises(HTTPException):tune_spell(hero('Sorcerer',2),spell,'quickened')
    with pytest.raises(HTTPException):tune_spell(caster,spell,'extended')
    control=spell_service.get('网')
    extended=tune_spell(caster,control,'extended')
    assert resolve_spell_condition_duration('网',extended)==1200
    assert resolve_spell_condition_duration('网',control)==600


def test_form_cannot_cast_but_retains_concentration(monkeypatch):
    player=hero();player.concentration='祝福'
    shape(player,'Wolf',monkeypatch)
    with pytest.raises(HTTPException):tune_spell(player,spell_service.get('引导'))
    assert player.concentration=='祝福'


async def test_expired_form_restores_movement_without_refunding_spent_distance(monkeypatch):
    from unittest.mock import AsyncMock
    from services.combat_turn_limits_service import refresh_form_turn_limits
    player=hero()
    result=shape(player,'Wolf',monkeypatch)
    state={**result.turn_state,'movement_used':5}
    tick_form(player,600)
    state=await refresh_form_turn_limits(NS(get=AsyncMock(return_value=player)),None,None,'hero',state)
    assert state['movement_max']==6 and state['movement_used']==5 and state['attacks_max']==1


def test_natural_weapon_critical_adds_only_dice_not_modifier(monkeypatch):
    from unittest.mock import Mock
    from services.combat_attack_service import resolve_melee_attack
    monkeypatch.setattr('services.combat_attack_service.roll_attack',lambda *a,**k:dict(hit=True,is_crit=True,is_fumble=False,attack_total=25,target_ac=10))
    roll=Mock(side_effect=[{'total':12},{'total':8}])
    monkeypatch.setattr('services.combat_attack_service.roll_dice',roll)
    result=resolve_melee_attack({'natural_weapon_damage':'2d6+4'},{'ac':10})
    assert result.damage==20
    assert [args.args[0] for args in roll.call_args_list]==['2d6+4','2d6']
