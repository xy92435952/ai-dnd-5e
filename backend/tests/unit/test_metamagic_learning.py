from types import SimpleNamespace
import pytest
from fastapi import HTTPException
from services.metamagic_learning_service import capacity, known_options, learn_options, learning_view
from services.metamagic_service import tune_spell
from services.subclass_choice_service import preserve_learned_resources

@pytest.mark.parametrize('level,count', [(1,0),(2,0),(3,2),(9,2),(10,3),(16,3),(17,4),(20,4)])
def test_2014_capacity(level,count):
    assert capacity('术士',level)==count
    assert capacity('Wizard',level)==0

@pytest.mark.parametrize('requested', [[], ['distant'], ['distant','distant'], ['distant','invalid'], ['distant','subtle','quickened']])
def test_creation_rejects_wrong_counts_unknown_and_duplicates(requested):
    with pytest.raises(HTTPException): learn_options('Sorcerer',3,requested)

def test_legacy_choices_are_read_only_and_empty_explicit_is_not_preset():
    resources={'sorcery_points':0}
    assert known_options('Sorcerer',20,resources)==['quickened','extended']
    assert resources=={'sorcery_points':0}
    assert known_options('Sorcerer',3,{'metamagic_known':[]})==[]
    assert learn_options('Sorcerer',10,resources=resources,old_level=9)==['quickened','extended']
    assert learn_options('Sorcerer',3)==['quickened','extended']

@pytest.mark.parametrize('saved', ['distant', ['distant','distant'], ['invented'], ['distant','subtle','extended']])
def test_corrupt_records_are_not_silently_replaced(saved):
    with pytest.raises(HTTPException) as error: known_options('Sorcerer',3,{'metamagic_known':saved})
    assert error.value.status_code==409

def test_growth_keeps_prior_choices_and_rest_does_not_erase_learning():
    old={'metamagic_known':['subtle','distant'],'sorcery_points':0,'tag':'untouched'}
    with pytest.raises(HTTPException):
        learn_options('Sorcerer',10,['quickened','distant','extended'],resources=old,old_level=9)
    new=learn_options('Sorcerer',10,['quickened','distant','subtle'],resources=old,old_level=9)
    assert new==['subtle','distant','quickened']
    hero=SimpleNamespace(char_class='Sorcerer',level=10,class_resources={**old,'metamagic_known':new})
    result=preserve_learned_resources(hero,{'sorcery_points':10})
    assert result['metamagic_known']==new and result['sorcery_points']==10
    assert old['sorcery_points']==0 and old['metamagic_known']==['subtle','distant']
    assert learning_view(hero)['remaining']==0

def test_foreign_class_cannot_choose_or_use_sorcerer_options():
    with pytest.raises(HTTPException): learn_options('Wizard',20,['subtle','distant'])
    with pytest.raises(HTTPException): learn_options('Sorcerer',2,['subtle','distant'])

def test_existing_executors_require_known_choice_but_keep_legacy_preset():
    spell={'name':'魔法飞弹','name_en':'Magic Missile','casting_time':'action','level':1}
    hero=SimpleNamespace(char_class='Sorcerer',level=3,class_resources={'sorcery_points':3,'metamagic_known':['distant','subtle']})
    with pytest.raises(HTTPException,match='尚未学习'): tune_spell(hero,spell,'quickened')
    assert hero.class_resources['sorcery_points']==3
    hero.class_resources={'sorcery_points':3}
    assert tune_spell(hero,spell,'quickened')['casting_time']=='bonus_action'
    assert hero.class_resources=={'sorcery_points':3}
    with pytest.raises(HTTPException,match='尚未学习'): tune_spell(hero,spell,'distant')
    hero.class_resources['metamagic_known'] = ['distant', 'subtle']
    with pytest.raises(HTTPException,match='尚未接入'): tune_spell(hero,spell,'distant')
