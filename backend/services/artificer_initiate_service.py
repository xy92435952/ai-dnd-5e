"""TCE Artificer Initiate learning, spell provenance, and long-rest use."""
from functools import lru_cache

from fastapi import HTTPException

from services.battle_master_service import ARTISAN_TOOLS
from services.spell_component_service import field

FEAT_NAME = 'Artificer Initiate'
SOURCE_ID = 'artificer_initiate'
SLOT_SOURCE = 'artificer_initiate_slot'
RESOURCE_KEY = 'artificer_initiate_spell_uses_remaining'
FEAT_SOURCES = {SOURCE_ID, SLOT_SOURCE}
ACTION_SPELLS = {'Cure Wounds'}
READY_PAYMENT = 'artificer_initiate_ready_payment'
AI_ACTION_SOURCE = '_artificer_initiate_action_source'


def choice_catalog(spell_service):
    spells = spell_service.get_for_class('Artificer', 1)
    return {
        'cantrips': [{'name': spell['name'], 'name_en': spell.get('name_en')} for spell in spells if spell['level'] == 0],
        'spells': [{'name': spell['name'], 'name_en': spell.get('name_en')} for spell in spells if spell['level'] == 1],
        'tools': {key: names[1] for key, names in ARTISAN_TOOLS.items()},
    }


@lru_cache(maxsize=1)
def _spell_choices():
    from services.character_feat_service import _spell_name_lookup
    from services.spell_service import spell_service

    options = choice_catalog(spell_service)
    return _spell_name_lookup(options['cantrips']), _spell_name_lookup(options['spells'])


def normalize_choices(feat, *, required=False):
    from services.character_feat_service import CharacterFeatError

    if not isinstance(feat, dict):
        feat = {}
    cantrips, spells = _spell_choices()
    cantrip = cantrips.get(str(feat.get('cantrip') or '').strip().lower())
    spell = spells.get(str(feat.get('spell') or '').strip().lower())
    tool = feat.get('tool')
    if cantrip and spell and isinstance(tool, str) and tool in ARTISAN_TOOLS:
        return {'cantrip': cantrip, 'spell': spell, 'tool': tool}
    if required:
        raise CharacterFeatError(400, '奇械师入门需要分别选择一个奇械师戏法、一个一环法术和一种工匠工具。')
    return {}


def learned(caster):
    from services.character_feat_service import _canonical_feat_name, _feat_name

    for feat in field(caster, 'feats', []) or ():
        if _canonical_feat_name(_feat_name(feat)) == FEAT_NAME:
            return normalize_choices(feat)
    return {}


def knows(caster, name, *, cantrip=False):
    from services.spell_reference_service import character_spell_index

    selection = learned(caster).get('cantrip' if cantrip else 'spell')
    if not selection:
        return False
    try:
        index = character_spell_index(caster)
    except ValueError:
        return False
    return index.canonical(selection) == index.canonical(name)


def remaining(caster):
    value = (field(caster, 'class_resources', {}) or {}).get(RESOURCE_KEY)
    return int(value == 1 and type(value) is int)


def action_options(caster):
    selection = learned(caster)
    if not selection:
        return None
    from services.exploration_sleep_service import slot_access
    from services.spell_service import spell_service

    name = selection['spell']
    spell = spell_service.get(name) or {}
    if spell.get('name_en') not in ACTION_SPELLS:
        return None
    options = []
    if uses := remaining(caster):
        options.append({'level': 1, 'resource': SOURCE_ID, 'remaining': uses})
    for level in range(1, 10):
        slots = (caster.spell_slots or {}).get(spell_service.slot_key(level), 0)
        if level > 1 and slots <= 0:
            continue
        ordinary, magic_initiate = slot_access(caster, level, name)
        if ordinary and slots > 0 and not magic_initiate:
            options.append({'level': level, 'resource': 'slot', 'remaining': slots})
        if magic_initiate:
            options.append({'level': level, 'resource': 'magic_initiate', 'remaining': 1})
        if slots > 0:
            options.append({'level': level, 'resource': SLOT_SOURCE, 'remaining': slots})
    return {'spell': name, 'options': options}


async def ai_action_options(db, session, combat, caster, party, enemies):
    """Offer only live, affordable targets and payments for delegated feat casting."""
    from services.combat_core_spell_service import validate_core_spell
    from services.dnd_rules import get_effective_hp_max
    from services.spell_material_service import material_error
    from services.spell_service import spell_service

    offers = action_options(caster)
    payments = [row for row in (offers or {}).get('options', ()) if row['resource'] in FEAT_SOURCES]
    if not payments:
        return []
    name = offers['spell']
    spell = spell_service.get(name)
    positions, grid = combat.entity_positions or {}, combat.grid_data or {}
    combatants = {str(row.get('character_id')) for row in combat.turn_order or ()}
    participants = [*party, *enemies]
    options = []
    for target in party:
        maximum = get_effective_hp_max(target)
        if str(target.id) not in combatants or target.hp_current >= maximum:
            continue
        ids = [str(target.id)]
        try:
            await validate_core_spell(db, session=session, name=name, spell=spell, caster=caster,
                caster_id=str(caster.id), positions=positions, grid=grid, enemies=enemies, target_ids=ids)
        except HTTPException:
            continue
        for row in payments:
            resource, level = row['resource'], row['level']
            if material_error(caster, spell, others=participants, target_ids=ids, spell_resource=resource):
                continue
            score = 120 if target.hp_current <= 0 else 65 if target.hp_current / maximum < .5 else 10
            payment = '奇械师入门免费次数' if resource == SOURCE_ID else f'奇械师入门 · {level}环法术位'
            options.append({'action_type': 'spell', 'action_name': name, 'target_id': ids[0],
                'spell_level': level, 'move_first': False, 'payment': payment,
                'reason': '救起倒地同伴' if target.hp_current <= 0 else '治疗负伤同伴',
                '_score': score, AI_ACTION_SOURCE: resource})
    return options


def validate_action_selection(caster, spell, level, resource):
    name = spell.get('name_en')
    if resource is not None:
        validate_action_resource(caster, spell, level, resource)
    elif name in ACTION_SPELLS and knows(caster, name):
        from services.exploration_sleep_service import slot_access
        ordinary, magic_initiate = slot_access(caster, level, spell.get('name') or name)
        if not ordinary and not magic_initiate:
            raise HTTPException(400, '请选择奇械师入门的免费次数或法术位。')


def validate_action_resource(caster, spell, level, resource):
    name = spell.get('name_en')
    if (resource not in FEAT_SOURCES or name not in ACTION_SPELLS or spell.get('level') != 1
            or spell.get('rules_version', '5e_2014') != '5e_2014' or not knows(caster, name)):
        raise HTTPException(400, '当前不能通过奇械师入门施放所选法术。')
    if resource == SOURCE_ID and (level != 1 or not remaining(caster)):
        raise HTTPException(400, '没有可用的奇械师入门一环免费次数。')


def require_ready_payment(session, combat, actor, ready):
    """Verify the held spell against the paid declaration and original concentration."""
    from services.cantrip_source_service import CAST_KEY
    from services.combat_command_service import combat_command_fingerprint, combat_receipt
    from services.concentration_identity_service import INSTANCE_KEY

    payment = ready.get(READY_PAYMENT)
    origin = ready.get('ready_declaration_origin') or {}
    request = origin.get('payload') or {}
    casting = ready.get(CAST_KEY) or {}
    source = request.get('spell_resource')
    if payment is None and source is None and (
            ready.get('spell_level') == 0 or (casting.get('source') or {}).get('id') != SOURCE_ID):
        return None
    key = origin.get('key')
    record = combat_receipt(session, key) if key else None
    original = ((record.response or {}).get('ready_action') or {}) if record else {}
    hold = (actor.class_resources or {}).get(INSTANCE_KEY) or {}
    if (source not in FEAT_SOURCES or not isinstance(payment, dict)
            or key != f"ready:{request.get('request_id')}" or not request.get('request_id')
            or request.get('combat_id') != str(combat.id) or request.get('entity_id') != str(actor.id)
            or record is None or record.actor_character_id != str(actor.id) or record.combat_id != str(combat.id)
            or record.fingerprint != combat_command_fingerprint(request)
            or payment.get('resource_source') != source or payment.get('spell_level') != ready.get('spell_level')
            or not payment.get('hold_id') or payment['hold_id'] != hold.get('id')
            or (casting.get('source') or {}).get('id') != SOURCE_ID
            or any(ready.get(field) != original.get(field) for field in (
                READY_PAYMENT, CAST_KEY, 'spell_name', 'spell_level', 'target_id', 'slot_already_consumed', 'slot_key'))):
        raise HTTPException(409, '奇械师入门的原准备施法、资源或专注已改变，请刷新。')
    return payment


def resource_result(caster):
    return {'resource_source': SOURCE_ID, 'resource_key': RESOURCE_KEY, 'uses_remaining': remaining(caster)}


def spend(caster, spell_name):
    if not knows(caster, spell_name) or not remaining(caster):
        raise HTTPException(400, '没有可用的奇械师入门施法次数。')
    caster.class_resources = {**(caster.class_resources or {}), RESOURCE_KEY: 0}
