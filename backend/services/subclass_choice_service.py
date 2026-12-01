"""Server-owned choices; client input is never treated as executable flags.

New definitions can be added as each class Goal lands. A definition records a
selection, not a completeness claim for the corresponding effect.
"""
from copy import deepcopy
from services.dnd_data import FIGHTING_STYLES
from services.battle_master_service import ARTISAN_TOOLS


def choice(level, label, options):
    return {'level': level, 'label': label, 'options': [
        {'id': key, 'label': title} for key, title in options], 'default': options[0][0]}


CHOICES = {
    'Fighter': {'Champion': {
        'additional_fighting_style': choice(10, '第二战斗风格', [
            (key, value['zh']) for key, value in FIGHTING_STYLES.items()]),
    }, 'Battle Master': {
        'student_of_war_tool': choice(3, '战争学徒：工匠工具熟练', [(key, names[1]) for key, names in ARTISAN_TOOLS.items()]),
    }},
    'Ranger': {'Hunter': {
        'hunter_prey': choice(3, '猎物克星', [('colossus_slayer', '巨像屠夫'), ('giant_killer', '巨人杀手'), ('horde_breaker', '灭族者')]),
        'hunter_defense': choice(7, '防守战术', [('escape_the_horde', '逃离兽群'), ('multiattack_defense', '多重攻击防御'), ('steel_will', '钢铁意志')]),
        'hunter_multiattack': choice(11, '多重攻击', [('volley', '万箭齐发'), ('whirlwind_attack', '旋风攻击')]),
        'hunter_superior_defense': choice(15, '高等防守', [('evasion', '反射闪避'), ('stand_against_the_tide', '逆流而上'), ('uncanny_dodge', '直觉闪避')]),
    }},
    'Druid': {'Land': {
        'circle_land': choice(2, '结社地形', [(key, label) for key, label in (
            ('forest', '森林'), ('arctic', '极地'), ('coast', '海岸'), ('desert', '沙漠'),
            ('grassland', '草原'), ('mountain', '山地'), ('swamp', '沼泽'), ('underdark', '幽暗地域'))]),
    }},
}


class SubclassChoiceError(ValueError):
    pass


def choice_catalog():
    return deepcopy(CHOICES)


def resolve_choices(cls, subclass, level, requested=None, *, existing=None, old_level=0, fighting_style=None):
    definitions = CHOICES.get(cls, {}).get(subclass, {})
    previous = dict(existing or {})
    previous = {key: value for key, value in previous.items()
                if key in definitions and value in {item['id'] for item in definitions[key]['options']}}
    selected = dict(requested or {})
    for key, value in selected.items():
        definition = definitions.get(key)
        if not definition or level < definition['level']:
            raise SubclassChoiceError('此子职业选择尚未解锁或不属于当前职业。')
        if value not in {entry['id'] for entry in definition['options']}:
            raise SubclassChoiceError(f"{definition['label']}包含无效选项。")
        if definition['level'] <= old_level and key in previous and value != previous[key]:
            raise SubclassChoiceError('已经确定的子职业分支不能通过升级任意替换。')
    resolved = {key: selected.get(key, previous.get(key, definition['default']))
                for key, definition in definitions.items() if level >= definition['level']}
    key = 'additional_fighting_style'
    if key in resolved and resolved[key] == fighting_style:
        if key in selected:
            raise SubclassChoiceError('第二战斗风格不能与已学会的风格相同。')
        resolved[key] = next(style for style in FIGHTING_STYLES if style != fighting_style)
    return resolved


def apply_choice_flags(effects, cls, subclass, level, choices, *, fighting_style=None):
    result = dict(effects)
    selected = resolve_choices(cls, subclass, level, existing=choices, fighting_style=fighting_style)
    if cls == 'Fighter' and subclass == 'Champion' and level >= 10:
        result['additional_fighting_style'] = selected['additional_fighting_style']
    if cls == 'Ranger' and subclass == 'Hunter' and level >= 3:
        result.pop('colossus_slayer', None)
        for key, value in selected.items():
            if key.startswith('hunter_'):
                result[value] = True
    if cls == 'Druid' and subclass == 'Land' and level >= 2:
        result['circle_land'] = selected['circle_land']
    return result


def preserve_learned_resources(character, recovered):
    """Long rest resets charges, never learned options or stable ownership IDs."""
    from services.improved_minor_illusion_learning_service import KEY as ILLUSION_GRANT_KEY
    from services.spell_reference_service import PREPARED_SPELLS_CONFIRMED
    previous = getattr(character, 'class_resources', None) or {}
    if 'maneuvers_known' not in previous and 'maneuvers' in previous:
        recovered['maneuvers_known'] = deepcopy(previous['maneuvers'])
    for key in ('feature_choices', 'maneuvers_known', 'metamagic_known', 'racial_cantrip', 'invocations_known',
                'pact_boon', 'pact_tome', 'pending_pact_tome', 'magical_secrets', 'mystic_arcanum', 'companion_id', 'third_caster_unrestricted_spells',
                'weapon_bonds', 'pending_weapon_bond', 'current_plane', 'spell_source_policy', 'spell_identity_record',
                PREPARED_SPELLS_CONFIRMED, ILLUSION_GRANT_KEY):
        if key in previous:
            recovered[key] = deepcopy(previous[key])
    return recovered
