"""Audited 2014 component facts and read-only fresh-cast eligibility.

Metadata is not execution coverage. Unreviewed spells remain unknown. Material
providers/costs are implemented separately; do not infer that M is free.
Paid Ready releases and paid continuations must not repeat casting checks.
"""
from copy import deepcopy
from functools import lru_cache
import json
from pathlib import Path

from fastapi import HTTPException


def field(entity, key, default=None):
    return entity.get(key, default) if isinstance(entity, dict) else getattr(entity, key, default)


def build_component_index(document):
    from services.spell_identity_service import identity_for_id
    if document.get('manifest_version') != 1 or document.get('rules_version') != '5e_2014':
        raise ValueError('Unknown component manifest version')
    index = {}
    for row in document['entries']:
        from services.spell_source_evidence_service import reviewed_translation_header, reviewed_original_book_header
        source = document['sources'].get(row.get('source_key'), {})
        verified = (row['verification'] == 'official_component_header_only' and source.get('url') in {
                'https://media.dndbeyond.com/compendium-images/srd/5.1/SRD_CC_v5.1.pdf',
                'https://www.dndbeyond.com/spells/2368-absorb-elements'}
            or reviewed_translation_header(row, source, kind='component')
            or reviewed_original_book_header(row, source, kind='component'))
        identity = identity_for_id(row['spell_id'])
        parts = row['components']
        if (not identity or row['spell_id'] in index or row['rules_version'] != '5e_2014'
                or type(row['level']) is not int or not 0 <= row['level'] <= 4
                or not parts or parts != [part for part in ('V', 'S', 'M') if part in parts]
                or ('M' in parts) != bool(row['material_text'])
                or not verified
                or row['source_key'] not in document['sources']
                or row['source_url'].split('#')[0] != document['sources'][row['source_key']]['url']):
            raise ValueError(f'Invalid audited components: {row["spell_id"]}')
        index[row['spell_id']] = deepcopy(row)
    pending = [row['spell_id'] for row in document['pending']]
    if len(set(pending)) != len(pending) or set(pending) & set(index):
        raise ValueError('Ambiguous reviewed/pending components')
    return index


@lru_cache(maxsize=1)
def _component_index():
    root = Path(__file__).resolve().parents[1] / 'data'
    base = build_component_index(json.loads((root/'spell_components_2014.json').read_text(encoding='utf-8')))
    extra = build_component_index(json.loads((root/'cantrip_components_2014.json').read_text(encoding='utf-8')))
    if base.keys() & extra.keys():
        raise ValueError('Cantrip supplement duplicates a component identity')
    return {**base, **extra}


def component_definition(spell):
    from services.spell_identity_service import identity_for_catalog_spell
    spell = spell or {}
    identity = identity_for_catalog_spell(spell.get('name'), spell)
    row = _component_index().get(identity['spell_id']) if identity else None
    # Known catalog mistakes must not acquire a source-verified annotation.
    if row is None or ('level' in spell and (type(spell['level']) is not int or spell['level'] != row['level'])):
        return None
    return {key: deepcopy(value) for key, value in row.items() if key != 'source_key'}


def subtle_spell_components(spell):
    """Remove V and S only when the 2014 spell's components are verified."""
    definition = component_definition(spell)
    if definition is None:
        raise HTTPException(409, '无法确认此法术的成分，不能应用精妙超魔。')
    return [part for part in definition['components'] if part not in ('V', 'S')]


def spell_components_after_waiver(spell, waived_components):
    definition = component_definition(spell)
    if definition is None:
        raise HTTPException(409, '无法确认该法术原有成分，不能应用怪物施法成分减免。')
    return [part for part in definition['components'] if part not in waived_components]


def occupied_casting_hands(caster, others=()):
    from services.combat_held_item_service import occupied_hands
    from services.combat_grapple_rules_service import grapple_sources
    from services.dnd_rules import normalize_conditions
    equipment = field(caster, 'equipment', {}) or {}
    if not isinstance(equipment, dict) or any(not isinstance(equipment.get(key, []), list)
                                             for key in ('weapons', 'gear')):
        raise HTTPException(409, '手持物品记录无法识别，请先检查角色装备；未消耗本次施法资源。')
    identity = str(field(caster, 'id'))
    rescue = str((field(caster, 'class_resources', {}) or {}).get('rescue_target') or '')
    targets = {str(field(target, 'id')) for target in others
        if 'grappled' in normalize_conditions(field(target, 'conditions', []) or [])
        and identity in grapple_sources(field(target, 'condition_durations', {}) or {})}
    targets.discard(rescue)
    return occupied_hands(caster) + len(targets)


async def session_component_others(db, session, *, enemies=None):
    """Actual party/encounter state, never the reduced AI or public projection."""
    from services.character_roster import CharacterRoster
    others = await CharacterRoster(db, session).party() if session is not None else []
    others.extend(((session.game_state or {}).get('enemies') or [])
                  if enemies is None and session is not None else enemies or [])
    return others


def validate_verbal_component(caster, spell, *, unknown_requires_verbal=False):
    from services.dnd_rules import normalize_conditions
    definition = component_definition(spell)
    verbal = 'V' in definition['components'] if definition else unknown_requires_verbal
    if verbal and {'silenced', 'gagged'} & set(normalize_conditions(field(caster, 'conditions', []) or [])):
        raise HTTPException(400, '此法术需要言语成分，沉默或被堵住嘴时无法施放。')


def _war_caster_hand(caster):
    from services.combat_held_item_service import held_items
    from services.feat_effect_service import get_feat_list_effect_value, has_feat_effect
    granted = get_feat_list_effect_value(field(caster, 'feats', []), 'War Caster', 'somatic_weapon_shield', False)
    granted = granted or has_feat_effect(field(caster, 'derived', {}), 'War Caster', 'somatic_weapon_shield')
    # Older server-derived snapshots contain only this feat's concentration
    # effect. Its canonical identity still grants the same physical exception.
    granted = granted or has_feat_effect(field(caster, 'derived', {}), 'War Caster', 'concentration_advantage')
    shield = (field(caster, 'equipment', {}) or {}).get('shield')
    return granted and (any(item['category'] == 'weapon' for item in held_items(caster))
                        or isinstance(shield, dict) and shield.get('equipped') is not False)


def validate_spell_components(caster, spell, *, others=()):
    definition = component_definition(spell)
    if definition is None:
        return
    validate_component_parts(caster, definition['components'], others=others)
    if definition['spell_id'] == '5e_2014:spell:burning-hands' and 'S' in definition['components']:
        # Project ruling 2026-11-16: both hands perform this spell's gesture.
        # Only actual weapon/shield occupation is waived by War Caster.
        from services.combat_held_item_service import held_items
        hands = occupied_casting_hands(caster, others)
        if _war_caster_hand(caster):
            shield = (field(caster, 'equipment', {}) or {}).get('shield')
            hands -= sum(row['category'] == 'weapon' for row in held_items(caster))
            hands -= int(isinstance(shield, dict) and shield.get('equipped') is not False)
        if hands > 0:
            raise HTTPException(400, '燃烧之手需要双手完成姿势；请先收起物品或结束擒抱。战争施法者仅豁免武器和盾牌占手。')


def validate_component_parts(caster, parts, *, others=()):
    """Validate trusted, source-audited parts; never accept client metadata."""
    from services.dnd_rules import normalize_conditions
    if 'V' in parts and {'silenced', 'gagged'} & set(normalize_conditions(field(caster, 'conditions', []) or [])):
        raise HTTPException(400, '此法术需要言语成分，沉默或被堵住嘴时无法施放。')
    # With M, the actual material/focus hand can also perform S. Its provider
    # must be planned by the material service; never demand a second hand here.
    if 'S' not in parts or 'M' in parts:
        return
    hands = occupied_casting_hands(caster, others)
    if hands > 2 or hands >= 2 and not _war_caster_hand(caster):
        raise HTTPException(400, '此法术没有材料成分，但姿势成分需要一只空手；请先收起手持物品或结束擒抱。战争施法者可使用持武器或盾牌的手。')
