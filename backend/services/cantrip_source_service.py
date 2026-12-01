"""Server-owned cantrip / Magical Secrets provenance and ability snapshots.

Old class lists remain authoritative; no missing class grants are invented.
Class learning takes priority. Paid releases retain
their original source and numbers even if a later character record changes.
"""
from copy import deepcopy
from fastapi import HTTPException
from schemas.mending_source import MendingSource
from services.character_feat_service import magic_initiate_learning
from services.dnd_data import SPELLCASTING_ABILITY
from services.dnd_rules import _normalize_class
from services.spell_component_service import field
from services.spell_reference_service import character_spell_index
from services.racial_cantrip_service import learned, SOURCE_ID
from services.improved_minor_illusion_learning_service import learned as learned_illusion, SOURCE_ID as ILLUSION_SOURCE_ID

LABELS = {'Wizard': '法师', 'Cleric': '牧师', 'Druid': '德鲁伊', 'Sorcerer': '术士',
          'Bard': '吟游诗人', 'Warlock': '邪术师', 'Fighter': '战士', 'Rogue': '游荡者',
          'Paladin': '圣武士', 'Ranger': '游侠', 'Artificer': '奇械师'}
CAST_KEY = 'cantrip_casting'


def illusion_source(caster):
    try:
        return learned_illusion(caster)
    except HTTPException:
        return None


def source_options(caster, spell_name, *, include_initiate_action=False):
    index = character_spell_index(caster)
    spell_id = index.identity_id(spell_name)
    if not spell_id:
        return []
    knows = lambda values: any(index.identity_id(name) == spell_id for name in values or [])
    cls = _normalize_class(field(caster, 'char_class', '') or '')
    spell_class = 'Wizard' if cls in ('Fighter', 'Rogue') else cls
    result = []
    from services.magical_secrets_learning_service import sources as secret_sources
    secrets = [row for row in secret_sources(caster) if row['spell_id'] == spell_id]
    from services.subclass_spell_service import cleric_domain_has_spell, ranger_bonus_has_spell
    if cleric_domain_has_spell(caster, spell_name, index=index):
        result.append({'id': 'class:Cleric', 'spellcasting_class': 'Cleric',
            'ability': 'wis', 'label': '领域常备 · 牧师（感知）'})
    elif ranger_bonus_has_spell(caster, spell_name, index=index):
        result.append({'id': 'class:Ranger', 'spellcasting_class': 'Ranger',
            'ability': 'wis', 'label': '子职业授予 · 游侠（感知）'})
    elif spell_class in SPELLCASTING_ABILITY and knows(field(caster, 'cantrips', [])) and not secrets:
        result.append({'id': f'class:{cls}', 'spellcasting_class': spell_class,
            'ability': SPELLCASTING_ABILITY[spell_class], 'label': f'职业学习 · {LABELS.get(cls, cls)}'})
    from services.artificer_initiate_service import SOURCE_ID as INITIATE_SOURCE_ID, knows as initiate_knows
    if initiate_knows(caster, spell_name, cantrip=not include_initiate_action):
        result.append({'id': INITIATE_SOURCE_ID, 'spellcasting_class': 'Artificer',
            'ability': 'int', 'label': '奇械师入门（智力）'})
    illusion = illusion_source(caster)
    if illusion and illusion['spell_id'] == spell_id:
        result.append({'id': ILLUSION_SOURCE_ID, 'spellcasting_class': 'Wizard',
            'ability': 'int', 'label': '精通次级幻影 · 法师（智力）'})
    for secret in secrets:
        result.append({key:secret[key] for key in ('id','spellcasting_class','ability')} | {'label':'魔法奥秘 · 吟游诗人（魅力）'})
    for entry in magic_initiate_learning(field(caster, 'feats', [])):
        origin = entry['spellcasting_class']
        if origin in SPELLCASTING_ABILITY and origin != 'Artificer' and knows(entry['cantrips']):
            option = {'id': f'magic_initiate:{origin}', 'spellcasting_class': origin,
                'ability': SPELLCASTING_ABILITY[origin], 'label': f'魔法学徒 · {LABELS.get(origin, origin)}'}
            if option not in result:
                result.append(option)
    from services.pact_tome_service import record, has_book
    tome = record(caster)
    if tome and spell_id in tome.spell_ids and has_book(caster, tome):
        result.append({'id': f'pact:tome:{tome.book_id}', 'spellcasting_class':'Warlock',
                       'ability':'cha', 'label':'契约恩赐 · 书契（魅力）'})
    racial = learned(caster)
    if racial and racial['spell_id'] == spell_id:
        result.append({'id': SOURCE_ID, 'spellcasting_class': 'Wizard', 'ability': 'int',
                       'label': '种族学习 · 高等精灵（智力）'})
    return result


def bind_spell(caster, spell, *, spell_name=None, saved=None, paid=False, derived=None, source_id=None):
    """Return a copy. saved is only a trusted pending/Ready record, never a request."""
    result = deepcopy(spell)
    bound = deepcopy(saved if saved is not None else result.get(CAST_KEY))
    if bound and paid:
        result[CAST_KEY] = bound
        return result
    identity_name = spell_name or spell.get('name_en') or spell.get('name')
    if result.get('level') != 0 and not bound and source_id is None and 'magical_secrets' not in (field(caster, 'class_resources', {}) or {}):
        from services.subclass_spell_service import cleric_domain_has_spell, ranger_bonus_has_spell
        if not (cleric_domain_has_spell(caster, identity_name) or ranger_bonus_has_spell(caster, identity_name)):
            return result
    from services.artificer_initiate_service import SOURCE_ID as INITIATE_SOURCE_ID
    options = source_options(caster, identity_name,
        include_initiate_action=source_id == INITIATE_SOURCE_ID and result.get('level') == 1)
    if source_id is not None:
        options = [row for row in options if row['id'] == source_id]
        if not options:
            raise HTTPException(409, '所选的法术学习来源已失效。')
    if not options:
        from services.pact_tome_service import record
        tome = record(caster)
        identity = character_spell_index(caster).identity_id(spell_name or spell.get('name_en') or spell.get('name'))
        if tome and identity in tome.spell_ids:
            raise HTTPException(400, '影之书不在身边，不能从书契来源施放此戏法。')
    if bound:
        old = bound['source']
        matching = next((row for row in options if row['id'] == old['id']), None)
        if not matching or {k: v for k, v in matching.items() if k != 'label'} != old:
            raise HTTPException(409, '原法术学习来源已失效，请重新选择；未支付本次施法成本。')
    elif options:
        source = {k: v for k, v in options[0].items() if k != 'label'}
        from services.dnd_rules import get_effective_derived
        if derived is None:
            derived = (field(caster, 'derived', {}) or {}) if isinstance(caster, dict) else get_effective_derived(caster)
        ability = source['ability']
        modifiers = dict(derived.get('ability_modifiers') or {})
        if ability not in modifiers:
            modifiers[ability] = (int((field(caster, 'ability_scores', {}) or {}).get(ability, 10))-10)//2
        proficiency = int(derived.get('proficiency_bonus', 2) or 2)
        bound = {'source': source, 'spell_ability': ability, 'ability_modifiers': modifiers,
            'spell_save_dc': 8 + proficiency + modifiers[ability],
            'spell_attack_bonus': proficiency + modifiers[ability]}
        # Class effects already included in the current derived calculation.
        if source['id'].startswith('class:') or source['id'] == ILLUSION_SOURCE_ID or (source['id'].startswith('magical_secrets:')
                and derived.get('spell_ability') == ability):
            for key in ('spell_save_dc', 'spell_attack_bonus'):
                if derived.get(key) is not None:
                    bound[key] = derived[key]
    if bound:
        result[CAST_KEY] = bound
    return result


def spell_derived(caster, spell, derived=None):
    if derived is None:
        from services.dnd_rules import get_effective_derived
        derived = get_effective_derived(caster)
    bound = spell.get(CAST_KEY)
    return {**derived, **{key: value for key, value in bound.items() if key != 'source'}} if bound else derived


def bound_source(spell):
    record = spell.get(CAST_KEY)
    return MendingSource(**record['source']) if record else None


def casting_previews(caster, derived):
    """Read-only public numbers for the same default origin used by casting."""
    result = {}
    index = character_spell_index(caster)
    names = list(field(caster, 'cantrips', []) or [])
    illusion = illusion_source(caster)
    if illusion:
        names.append(illusion['name'])
    for entry in magic_initiate_learning(field(caster, 'feats', [])):
        names.extend(entry['cantrips'])
    from services.artificer_initiate_service import SOURCE_ID as INITIATE_SOURCE_ID, learned as initiate_learning
    initiate = initiate_learning(caster)
    if initiate:
        names.append(initiate['cantrip'])
    from services.pact_tome_service import names as tome_names
    names.extend(tome_names(caster))
    from services.magical_secrets_learning_service import sources as secret_sources
    secrets = secret_sources(caster)
    names.extend(row['name'] for row in secrets)
    secret_ids = {row['spell_id'] for row in secrets}
    racial = learned(caster)
    if racial:
        names.append(racial['name'])
    for name in names:
        name = index.canonical(name)
        spell = index.catalog.get(name)
        if not spell or (spell.get('level') != 0 and index.identity_id(name) not in secret_ids):
            continue
        bound = bind_spell(caster, spell, spell_name=name, derived=derived).get(CAST_KEY)
        if bound:
            result[name] = {key: bound[key] for key in ('spell_save_dc', 'spell_attack_bonus', 'spell_ability')}
            result[name]['learning_source'] = bound['source']['id']
            from services.spell_component_service import component_definition
            if bound['source']['id'].startswith(('pact:tome:', 'magical_secrets:')) and component_definition(spell) is None:
                origin = '此书契戏法' if bound['source']['id'].startswith('pact:tome:') else '此魔法奥秘法术'
                result[name]['learning_error'] = origin + '的施法成分尚未核实，暂不能自动结算'
            if bound['source']['id'] == INITIATE_SOURCE_ID and component_definition(spell) is None:
                result[name]['learning_error'] = '此奇械师入门戏法的施法成分尚未核实，暂不能自动结算'
    return result
