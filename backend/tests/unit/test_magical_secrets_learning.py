"""Rule boundary and immutable planning tests, not HTTP/casting acceptance."""
from copy import deepcopy
from types import SimpleNamespace

from fastapi import HTTPException
import pytest

from services.magical_secrets_learning_service import (
    KEY, available_grants, ordinary_capacity, record, select_grants, replace_secret, sources,
)
from services.spell_reference_service import SpellReferenceIndex, with_spell_identity_record
from services.spell_service import SPELL_REGISTRY


def bard(level=10, subclass='Lore', **changes):
    return {'char_class': 'Bard', 'subclass': subclass, 'level': level,
            'known_spells': [], 'cantrips': [], 'class_resources': {'bardic_inspiration_remaining': 2}, **changes}


def applied(character, plan, **changes):
    return {**character, **{key: deepcopy(plan[key]) for key in ('known_spells', 'cantrips', 'class_resources')}, **changes}


def sid(name):
    return SpellReferenceIndex().identity_id(name)


@pytest.mark.parametrize('level,ordinary,cantrips', [
    (1,4,2),(2,5,2),(3,6,2),(4,7,3),(5,8,3),(6,9,3),(7,10,3),(8,11,3),(9,12,3),
    (10,12,4),(11,13,4),(12,13,4),(13,14,4),(14,14,4),(15,15,4),(16,15,4),
    (17,16,4),(18,16,4),(19,16,4),(20,16,4),
])
def test_table_reserves_secrets_instead_of_adding_two_ordinary_spells(level, ordinary, cantrips):
    assert ordinary_capacity(level) == {'known_spells': ordinary, 'cantrips': cantrips}


@pytest.mark.parametrize('level,subclass,expected', [
    (5,'Lore',[]),(6,'Lore',['lore_6']),(9,'Valor',[]),(10,'Valor',['bard_10']),
    (14,'Lore',['lore_6','bard_10','bard_14']),(18,'Valor',['bard_10','bard_14','bard_18']),
])
def test_grants_follow_class_and_subclass_milestones(level, subclass, expected):
    assert list(available_grants(bard(level, subclass))) == expected


@pytest.mark.parametrize('name', sorted(SpellReferenceIndex().names_by_id.values()))
def test_catalog_identity_and_reviewed_level_both_gate_cross_class_selection(name):
    # Identity admission is tested across the real catalog; execution coverage
    # and components are deliberately not implied by accepting learning.
    other = 'Fireball' if sid(name) == sid('Magic Missile') else 'Magic Missile'
    if sid(name) == '5e_2014:spell:animate-dead':
        # The live catalog still says 5 instead of the reviewed 2014 level 3.
        # This batch must not silently grant that inconsistent definition.
        with pytest.raises(HTTPException):
            select_grants(bard(subclass='Valor'), {'bard_10': [name, other]})
        return
    plan = select_grants(bard(subclass='Valor'), {'bard_10': [name, other]})
    result = applied(bard(subclass='Valor'), plan)
    assert {item['spell_id'] for item in sources(result)} == {sid(name), sid(other)}
    assert all(item['ability'] == 'cha' and item['spellcasting_class'] == 'Bard' for item in sources(result))


@pytest.mark.parametrize('choices', [[], ['Fireball'], ['Fireball','Magic Missile','Light'],
    ['Magic Missile','魔法飞弹'], ['5e_2024:spell:fireball','Light'], ['invented','Light'],
    ['Cure Wounds','Light'], [None,'Light']])
def test_invalid_or_unidentified_selections_are_atomic(choices):
    character = bard()
    before = deepcopy(character)
    with pytest.raises(HTTPException):
        select_grants(character, {'bard_10': choices})
    assert character == before


@pytest.mark.parametrize('changes', [{'char_class':'Wizard'}, {'level':5}, {'subclass':'Valor'},
    {'multiclass_info': {'Bard': 6, 'Wizard': 14}}, {'level': True}, {'level': '6'}])
def test_no_inferred_lore_or_multiclass_grant(changes):
    with pytest.raises(HTTPException):
        select_grants(bard(**changes), {'lore_6':['Fireball','Magic Missile']})


@pytest.mark.parametrize('level',[6,10,20])
def test_old_lore_grant_keeps_its_third_level_ceiling(level):
    with pytest.raises(HTTPException):
        select_grants(bard(level), {'lore_6':['Greater Invisibility','Magic Missile']})
    assert select_grants(bard(level), {'lore_6':['Fireball','Magic Missile']})


def test_cantrips_keep_both_grant_quotas_distinct():
    ordinary_spells = ['Detect Magic','Sleep','Feather Fall','Thunderwave','Invisibility','Shatter',
        'Blindness/Deafness','Fear','Dispel Magic','Greater Invisibility','Polymorph','Confusion']
    character = bard(known_spells=ordinary_spells, cantrips=['Mending','Mage Hand','Light','Minor Illusion'])
    before = deepcopy(character)
    plan = select_grants(character, {'bard_10':['Fire Bolt','Sacred Flame'], 'lore_6':['Thorn Whip','Eldritch Blast']})
    assert character == before
    assert plan['known_spells'] == ordinary_spells and len(plan['cantrips']) == 8
    assert plan['ordinary_remaining'] == {'known_spells': 0, 'cantrips': 0}
    assert plan['unselected_grants'] == []
    rows = sources(applied(character, plan))
    assert sum(v['counts_against_known'] for v in rows) == 2
    assert len({v['id'] for v in rows}) == 4


def test_missing_legacy_record_never_migrates_on_read_and_requires_explicit_adoption():
    character = bard(known_spells=['Magic Missile','Sleep'], cantrips=['Mending'])
    before = deepcopy(character)
    assert record(character) is None and sources(character) == []
    with pytest.raises(HTTPException):
        select_grants(character, {'bard_10':['Magic Missile','Sleep']})
    plan = select_grants(character, {'bard_10':['Magic Missile','Sleep']}, adopt_existing=True)
    assert plan['known_spells'] == character['known_spells']
    assert plan['cantrips'] == character['cantrips'] and character == before
    assert {v['spell_id'] for v in sources(applied(character, plan))} == {sid('Magic Missile'), sid('Sleep')}


def test_legacy_over_quota_cannot_receive_free_additional_slots():
    ordinary = ['Detect Magic','Sleep','Feather Fall','Thunderwave','Invisibility','Shatter',
        'Blindness/Deafness','Fear','Dispel Magic','Greater Invisibility','Polymorph','Confusion',
        'Cure Wounds','Healing Word']
    ordinary = [next(name for name, spell in SPELL_REGISTRY.items() if spell.get('name_en') == english)
                for english in ordinary]
    character = bard(known_spells=ordinary)
    before = deepcopy(character)
    with pytest.raises(HTTPException) as exc:
        select_grants(character, {'bard_10':['Fireball','Magic Missile']})
    assert '普通诗人名额' in exc.value.detail and character == before
    adopted = select_grants(character, {'bard_10':['Sleep','Feather Fall']}, adopt_existing=True)
    assert adopted['known_spells'] == ordinary and adopted['ordinary_remaining']['known_spells'] == 0


def test_no_duplicate_grant_or_cross_grant_identity():
    character = bard()
    character = applied(character, select_grants(character, {'lore_6':['Fireball','Magic Missile']}))
    before = deepcopy(character)
    for selection in ({'lore_6':['Light','Mending']}, {'bard_10':['Fireball','Light']}):
        with pytest.raises(HTTPException):
            select_grants(character, selection, adopt_existing=True)
    assert character == before


def test_new_policy_blocks_new_grants_but_not_previously_saved_ones():
    character = bard()
    choices = {'bard_10':['Toll the Dead','Magic Missile']}
    plan = select_grants(character, choices, policy={'allowed_books':['PHB2014','XGE']})
    character = applied(character, plan)
    character['class_resources']['spell_source_policy'] = {'allowed_books':['PHB2014']}
    assert record(character) and len(sources(character)) == 2
    with pytest.raises(HTTPException):
        select_grants(bard(), choices, policy={'allowed_books':['PHB2014']})


@pytest.mark.parametrize('grant', ['lore_6', 'bard_10'])
def test_replacement_is_bard_only_and_retains_original_quota(grant):
    character = bard()
    character = applied(character, select_grants(character, {grant:['Fireball','Magic Missile']}))
    before = deepcopy(character)
    update = replace_secret(character, 'Fireball', 'Sleep', next_level=11)
    assert character == before
    updated = applied(character, update, level=11)
    row = record(updated).grants[grant].slots[0]
    assert row.initial_spell_id == sid('Fireball') and row.spell_id == sid('Sleep')
    assert row.replacements[0].bard_level == 11
    assert sources(updated)[0]['counts_against_known'] == (grant == 'bard_10')
    assert update['ordinary_remaining']['known_spells'] == 13
    with pytest.raises(HTTPException):
        replace_secret(updated, 'Sleep', 'Fireball', next_level=12)


@pytest.mark.parametrize('kwargs', [{'next_level':10},{'next_level':12},{'next_level':True},
    {'next_level':11,'other_replacements':1},{'next_level':11,'other_replacements':True}])
def test_replacement_cannot_respec_or_bypass_shared_level_up_budget(kwargs):
    character = bard()
    character = applied(character, select_grants(character, {'bard_10':['Fireball','Magic Missile']}))
    with pytest.raises(HTTPException):
        replace_secret(character, 'Fireball', 'Sleep', **kwargs)


@pytest.mark.parametrize('old,new', [('Fireball','Magic Missile'),('Sleep','Light'),('Fireball','Misty Step'),
    ('Fireball','Cure Wounds'),('Fireball','Light'),('Fire Bolt','Sleep')])
def test_replacement_rejects_duplicates_wrong_list_unreviewed_and_cantrips(old,new):
    character = bard()
    character = applied(character, select_grants(character,
        {'bard_10':['Fireball','Magic Missile'], 'lore_6':['Fire Bolt','Light']}))
    before = deepcopy(character)
    with pytest.raises(HTTPException):
        replace_secret(character, old, new, next_level=11)
    assert character == before


def test_runtime_wrong_bard_list_does_not_override_official_srd(monkeypatch):
    index = SpellReferenceIndex()
    spell = index.catalog[index.canonical('Misty Step')]
    monkeypatch.setitem(spell, 'classes', [*spell['classes'], 'Bard'])
    character = bard()
    granted = applied(character, select_grants(character, {'lore_6':['Misty Step','Magic Missile']}))
    assert record(granted)  # Legal when explicitly learned from another class.
    with pytest.raises(HTTPException):
        select_grants(bard(known_spells=['Misty Step']), {'lore_6':['Fireball','Magic Missile']})


@pytest.mark.parametrize('corruption', ['version','rules','level','class','subclass','missing','duplicate','alias',
    'wrong_list','same_level','future','extra','multiclass'])
def test_corrupt_saved_grants_fail_closed_without_repair(corruption):
    character = bard()
    character = applied(character, select_grants(character, {'lore_6':['Fireball','Magic Missile']}))
    saved = character['class_resources'][KEY]
    slot = saved['grants']['lore_6']['slots'][0]
    if corruption == 'version': saved['version'] = 2
    elif corruption == 'rules': saved['rules_version'] = '5e_2024'
    elif corruption == 'level': character['level'] = 5
    elif corruption == 'class': character['char_class'] = 'Wizard'
    elif corruption == 'subclass': character['subclass'] = 'Valor'
    elif corruption == 'missing': character['known_spells'] = []
    elif corruption == 'duplicate': saved['grants']['lore_6']['slots'][1] = deepcopy(slot)
    elif corruption == 'alias': slot['initial_spell_id'] = 'Fireball'
    elif corruption == 'extra': slot['ability'] = 'int'
    elif corruption == 'multiclass': character['multiclass_info'] = {'Bard':6,'Wizard':4}
    else:
        slot['replacements'] = [{'bard_level': 6 if corruption == 'same_level' else 11 if corruption == 'future' else 7,
                                'spell_id': sid('Misty Step' if corruption == 'wrong_list' else 'Sleep')}]
        character['known_spells'][0] = 'Misty Step' if corruption == 'wrong_list' else 'Sleep'
    before = deepcopy(character)
    with pytest.raises(HTTPException) as exc:
        record(character)
    assert exc.value.status_code == 409 and character == before


def test_alias_and_catalog_rename_preserve_names_ids_and_grant(monkeypatch):
    character = bard(known_spells=['旧飞弹', 'Sleep'])
    character['class_resources']['spell_identity_record'] = {'version':1,'bindings':{'旧飞弹':sid('Magic Missile')}}
    plan = select_grants(character, {'bard_10':['旧飞弹','Sleep']}, adopt_existing=True)
    character = applied(character, plan)
    old = SpellReferenceIndex().canonical('Magic Missile')
    spell = deepcopy(SPELL_REGISTRY[old])
    monkeypatch.delitem(SPELL_REGISTRY, old)
    monkeypatch.setitem(SPELL_REGISTRY, '新译飞弹', spell)
    assert character['known_spells'] == ['旧飞弹', 'Sleep']
    assert sources(character)[0]['name'] == '新译飞弹'
    changed = replace_secret(character, 'Magic Missile', 'Feather Fall', next_level=11)
    assert changed['known_spells'][1] == 'Sleep' and character['known_spells'][0] == '旧飞弹'


def test_plan_and_rest_do_not_alias_nested_resources():
    from services.subclass_choice_service import preserve_learned_resources
    character = bard()
    character = applied(character, select_grants(character, {'bard_10':['Fireball','Magic Missile']}))
    before = deepcopy(character)
    reset = preserve_learned_resources(SimpleNamespace(**character), {})
    assert reset[KEY] == character['class_resources'][KEY]
    reset[KEY]['grants']['bard_10']['slots'][0]['initial_spell_id'] = 'changed'
    assert character == before


def test_saved_identity_conflict_cannot_be_used_for_explicit_legacy_adoption():
    character = bard(known_spells=['Sleep'])
    character['class_resources'] = with_spell_identity_record({}, character['known_spells'], [])
    character['class_resources']['spell_identity_record']['bindings']['Sleep'] = sid('Fireball')
    with pytest.raises(HTTPException):
        select_grants(character, {'bard_10':['Sleep','Magic Missile']}, adopt_existing=True)


def test_two_secret_slots_cannot_claim_replacement_on_the_same_bard_level():
    character = bard()
    character = applied(character, select_grants(character, {'lore_6':['Fireball','Magic Missile']}))
    slots = character['class_resources'][KEY]['grants']['lore_6']['slots']
    slots[0]['replacements'] = [{'bard_level':7, 'spell_id':sid('Sleep')}]
    slots[1]['replacements'] = [{'bard_level':7, 'spell_id':sid('Feather Fall')}]
    character['known_spells'] = ['Sleep','Feather Fall']
    with pytest.raises(HTTPException) as exc:
        record(character)
    assert exc.value.status_code == 409


def test_two_successive_replacements_cannot_restore_cross_class_selection():
    character = bard()
    character = applied(character, select_grants(character, {'lore_6':['Fireball','Magic Missile']}))
    character = applied(character, replace_secret(character, 'Fireball', 'Sleep', next_level=11), level=11)
    character = applied(character, replace_secret(character, 'Sleep', 'Feather Fall', next_level=12), level=12)
    slot = record(character).grants['lore_6'].slots[0]
    assert [item.bard_level for item in slot.replacements] == [11,12]
    assert slot.initial_spell_id == sid('Fireball')
    with pytest.raises(HTTPException):
        replace_secret(character, 'Feather Fall', 'Fireball', next_level=13)


def test_spell_version_or_level_drift_cannot_borrow_bard_membership(monkeypatch):
    index = SpellReferenceIndex()
    character = bard()
    character = applied(character, select_grants(character, {'lore_6':['Fireball','Magic Missile']}))
    sleep = index.catalog[index.canonical('Sleep')]
    monkeypatch.setitem(sleep, 'level', 2)
    with pytest.raises(HTTPException):
        replace_secret(character, 'Fireball', 'Sleep', next_level=11)
    monkeypatch.setitem(sleep, 'level', 1)
    monkeypatch.setitem(sleep, 'rules_version', '5e_2024')
    with pytest.raises(HTTPException):
        replace_secret(character, 'Fireball', 'Sleep', next_level=11)


def test_explicit_adoption_rejects_cross_list_placement_and_partial_pair():
    with pytest.raises(HTTPException):
        select_grants(bard(known_spells=['Mending']), {'bard_10':['Mending','Light']}, adopt_existing=True)
    with pytest.raises(HTTPException):
        select_grants(bard(), {'bard_10':['Light']}, adopt_existing=True)


@pytest.mark.parametrize('version', [True, '1', 1.0, None])
def test_persisted_version_cannot_coerce_to_v1(version):
    character = bard()
    character = applied(character, select_grants(character, {'bard_10':['Fireball','Magic Missile']}))
    character['class_resources'][KEY]['version'] = version
    with pytest.raises(HTTPException) as exc:
        record(character)
    assert exc.value.status_code == 409


def test_omitted_policy_still_honors_unbound_character_policy():
    character = bard(class_resources={'spell_source_policy': {'allowed_books':['PHB2014']}})
    with pytest.raises(HTTPException):
        select_grants(character, {'bard_10':['Toll the Dead','Magic Missile']})
    assert select_grants(character, {'bard_10':['Toll the Dead','Magic Missile']},
                         policy={'allowed_books':['PHB2014','XGE']})
