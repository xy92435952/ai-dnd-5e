from copy import deepcopy
import json
import pytest

from services.combat_damage_origin_service import capture_enemy_attack_origin, enemy_attack_origin
from services.combat_enemy_weapon_service import available_enemy_actions, unarmed_action, enemy_action_derived
from services.game_combat_setup_service import build_enemy_from_module
from services.combat_resistance_service import resolve_typed_damage_resistance, resolve_incoming_damage_details
from services.combat_incoming_attack_service import capture_incoming_hit
from tests.unit.test_damage_origin import defender


@pytest.mark.parametrize('trait,kind,expected', [(True,'weapon',True),(False,'weapon',None),
    ('true','weapon',None),(1,'weapon',None),(True,None,None),(True,'special',None),
    (True,'Weapon',None),(None,'spell',True),(False,'spell',True)])
def test_only_explicit_rule_facts_classify_an_attack(trait,kind,expected):
    source={'name':'Magic claw +9','natural':True,'attack_bonus':9,'damage_type':'fire','attack_kind':kind}
    before=deepcopy(source)
    action=capture_enemy_attack_origin({'weapon_attacks_magical':trait},source)
    assert enemy_attack_origin(action) is expected and source==before


@pytest.mark.parametrize('explicit,expected',[(False,False),(True,True),('false',None),(0,None),(None,True)])
def test_per_action_override_and_invalid_values_are_not_replaced(explicit,expected):
    action=capture_enemy_attack_origin({'weapon_attacks_magical':True},
        {'attack_kind':'weapon','magical':explicit})
    assert enemy_attack_origin(action) is expected


@pytest.mark.parametrize('trait,expected',[(True,True),(False,False),(None,False),('true',False)])
def test_disarmed_fallback_obeys_magic_weapon_attack_trait(trait,expected):
    assert enemy_attack_origin(unarmed_action({'weapon_attacks_magical':trait})) is expected


def test_spell_attack_named_like_item_has_no_physical_weapon_dependency():
    enemy=build_enemy_from_module({'name':'Spell bearer','weapon_attacks_magical':True,
        'actions':[{'name':'Longsword','type':'melee_attack','attack_kind':'spell',
            'damage_dice':'2d8','damage_type':'force','attack_bonus':5}]})
    assert not enemy['equipment']['weapons']
    action=available_enemy_actions(enemy)[0]
    assert not action.get('required_weapon')
    assert enemy_action_derived(enemy,action)['_weapon_profile']['magical'] is True


@pytest.mark.parametrize('origin,amount,defenses,warn',[
    (None,7,{'resistances':['nonmagical_slashing']},7),
    ('false',7,{'immunities':['nonmagical_slashing']},7),
    (False,7,{'resistances':['nonmagical_slashing']},0),
    (True,7,{'resistances':['nonmagical_slashing']},0),
    (None,0,{'resistances':['nonmagical_slashing']},0),
    (None,7,{'resistances':['slashing','nonmagical_slashing']},0),
    (None,7,{'immunities':['all'],'resistances':['nonmagical_slashing']},0),
    (None,7,{'resistances':['nonmagical_bludgeoning']},0),
])
def test_warning_only_when_unknown_origin_leaves_relevant_defense_unapplied(origin,amount,defenses,warn):
    result=resolve_typed_damage_resistance(defender(**defenses),[
        {'damage':amount,'damage_type':'slashing','magical':origin}])
    assert result['components'][0].get('unverified_origin_damage',0)==warn


def test_mixed_hit_warns_only_about_unknown_part_after_reaction_and_reload():
    target=defender(resistances=['nonmagical_slashing'])
    pending=capture_incoming_hit(target,attacker_id='foe',attacker_name='Foe',attack_roll={'hit':True},
        damage=12,damage_type='slashing',is_ranged=False,damage_components=[
            {'damage':4,'damage_type':'slashing','magical':False},
            {'damage':4,'damage_type':'slashing','magical':True},
            {'damage':4,'damage_type':'slashing'}])
    result=resolve_incoming_damage_details(target,json.loads(json.dumps(pending)),
        reaction_type='uncanny_dodge')
    assert result['damage']==5 and result['components'][0]['unverified_origin_damage']==2
    assert resolve_incoming_damage_details(target,pending,hit_blocked=True)['components']==[]
