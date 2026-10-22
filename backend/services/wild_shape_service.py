"""Supported terrestrial Wild Shape forms; ordinary equipment remains untouched."""
from services.dnd_data import WILD_SHAPE_FORMS

FORMS = {
    'Wolf': {**WILD_SHAPE_FORMS['Wolf'], 'label':'狼', 'str':12,'dex':15,'con':12,'size':'Medium'},
    'Black Bear': {'label':'黑熊','cr':0.5,'hp':19,'ac':11,'speed':40,'str':15,'dex':10,'con':14,'size':'Medium',
        'attack':{'name':'撕咬','bonus':3,'damage':'1d6+2','type':'piercing'},
        'second_attack':{'name':'爪击','bonus':3,'damage':'2d4+2','type':'slashing'},'multiattack':2},
    'Bear': {**WILD_SHAPE_FORMS['Bear'],'label':'棕熊','str':19,'dex':10,'con':16,'size':'Large',
        'attack':{'name':'撕咬','bonus':5,'damage':'1d8+4','type':'piercing'},
        'second_attack':{'name':'爪击','bonus':5,'damage':'2d6+4','type':'slashing'}},
    'Dire Wolf': {**WILD_SHAPE_FORMS['Dire Wolf'],'label':'恐狼','str':17,'dex':15,'con':15,'size':'Large'},
}


def _get(entity, key, default=None):
    return entity.get(key, default) if isinstance(entity, dict) else getattr(entity, key, default)


def active_form(entity):
    return FORMS.get((_get(entity, 'class_resources', {}) or {}).get('wild_shape_active'))


def form_options(entity):
    from services.dnd_character_rules import _normalize_class
    level=int(_get(entity,'level',1) or 1)
    if _normalize_class(_get(entity,'char_class','')) != 'Druid' or level < 2:
        return []
    effects=(_get(entity,'derived',{}) or {}).get('subclass_effects',{})
    maximum=max(0.5 if level >= 4 else 0.25, effects.get('wild_shape_max_cr',0))
    if level >= 8: maximum=max(1,maximum)
    return [{'value':name,'label':form['label'], 'hp':form['hp'],'ac':form['ac'],'speed':form['speed'],
             'detail':f"HP {form['hp']} · AC {form['ac']} · {form['speed']} 尺"}
            for name,form in FORMS.items() if form['cr'] <= maximum]


def derived_in_form(entity, derived):
    form=active_form(entity)
    if not form:return derived
    physical = {a:(form[a]-10)//2 for a in ('str','dex','con')}
    saves = {**derived.get('saving_throws',{}), **{a:physical[a]+derived.get('saving_throws',{}).get(a,derived.get('ability_modifiers',{}).get(a,0))-derived.get('ability_modifiers',{}).get(a,0) for a in physical}}
    return {**derived,'saving_throws':saves,'ac':form['ac'],'base_speed':form['speed'],'size':form['size'],
        'attack_bonus':form['attack']['bonus'],'ranged_attack_bonus':0,
        'natural_weapon_damage':form['attack']['damage'],'damage_type':form['attack']['type'],'wild_shape_attacks':form.get('multiattack',1),
        'ability_modifiers':{**derived.get('ability_modifiers',{}), **{a:(form[a]-10)//2 for a in ('str','dex','con')}}}


def natural_weapon(entity, attack_index=0):
    form=active_form(entity)
    if not form:return None
    attack=form.get('second_attack',form['attack']) if attack_index else form['attack']
    return {'name':attack['name'],'damage':attack['damage'],'damage_type':attack['type'],
            'natural':True,'properties':[],'equipped':True}


def end_form(entity):
    resources=dict(_get(entity,'class_resources',{}) or {})
    for key in ('wild_shape_active','wild_shape_hp','wild_shape_rounds'):resources.pop(key,None)
    if isinstance(entity,dict):entity['class_resources']=resources
    else:entity.class_resources=resources
    from services.mage_armor_service import end_mage_armor_on_equipment_change
    end_mage_armor_on_equipment_change(entity)


def tick_form(entity, elapsed_rounds=1):
    resources=dict(_get(entity,'class_resources',{}) or {})
    if not resources.get('wild_shape_active'):return
    rounds=int(resources.get('wild_shape_rounds',max(1,int(_get(entity,'level',2))//2)*600)) - elapsed_rounds
    if rounds<=0 or 'unconscious' in (_get(entity,'conditions',[]) or []):
        end_form(entity)
    else:
        resources['wild_shape_rounds']=rounds
        if isinstance(entity,dict):entity['class_resources']=resources
        else:entity.class_resources=resources
