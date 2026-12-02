"""Saved initial spell saves, resolved before the spell's target effects.

The caller owns the spell's resource/receipt transaction and continuation. This
phase never applies damage or conditions and never re-rolls a completed target.
"""
from copy import deepcopy
from dataclasses import dataclass

from fastapi import HTTPException

from models import Character
from services.character_control_service import is_ai_controlled
from services.combat_condition_immunity_service import is_condition_immune
from services.combat_control_rules_service import control_immunity, spell_control_rule
from services.combat_death_save_service import turn_token
from services.combat_spell_effect_service import roll_spell_save, resolve_spell_condition, spell_applies_condition
from services.combat_turn_state_service import get_turn_state, save_turn_state
from services.indomitable_service import PENDING_INDOMITABLE, build_indomitable_prompt, can_reroll_save


@dataclass
class SpellSavePending(Exception):
    prompt: dict
    context: dict | None = None


async def needs_human_spell_save_phase(db, session, target_ids, *, include_bardic=False):
    from services.indomitable_service import indomitable_remaining
    from services.bardic_inspiration_service import get_bardic_inspiration_die
    for target_id in target_ids:
        character = await db.get(Character, target_id)
        if (character is not None and str(character.session_id) == str(session.id)
                and (indomitable_remaining(character) or (include_bardic and get_bardic_inspiration_die(character)))
                and not is_ai_controlled(session, character)):
            return True
    return False


async def advance_spell_save_phase(db, *, session, combat, caster_id, spell_name, spell,
        target_ids, spell_save_dc, origin, phase=None, use_bardic_inspiration=False,
        bardic_inspiration_roll=None, bardic_target_id=None, enemies=None, d20_roller=None,
        shatter_inorganic_ids=None, area_save_cover=None, additional_disadvantage=None):
    ability = spell.get('save')
    if not ability:
        return None, None
    signature = {'caster_id': str(caster_id), 'spell_name': spell_name, 'save_ability': ability,
        'save_dc': spell_save_dc, 'targets': list(dict.fromkeys(str(key) for key in target_ids)), 'origin': origin}
    if additional_disadvantage:
        signature['save_disadvantage'] = dict(additional_disadvantage)
    if phase is None:
        phase = {'signature': deepcopy(signature), 'remaining': list(signature['targets']),
            'results': {}, 'bardic_spent': False}
        if shatter_inorganic_ids is not None:
            phase['shatter_inorganic_ids'] = list(shatter_inorganic_ids)
        if area_save_cover is not None:
            # Area membership and its release geometry were saved before any
            # Counterspell/save choice. Never recompute that paid geometry.
            phase['save_cover'] = deepcopy(area_save_cover)
        from services.combat_acid_splash_service import is_acid_splash
        if is_acid_splash(spell):
            from services.combat_spell_cover_service import analyze_spell_save_cover
            # All targets share the original release geometry, including those
            # whose save follows another target's human reaction window.
            phase['save_cover'] = {target_id: analyze_spell_save_cover(
                grid_data=combat.grid_data or {}, positions=combat.entity_positions or {},
                caster_id=caster_id, target_id=target_id, spell=spell,
                save_ability=ability, direct_target=True) for target_id in signature['targets']}
    else:
        phase = deepcopy(phase)
        if phase['signature'] != signature:
            raise HTTPException(409, '待处理法术的豁免上下文已经改变，请刷新。')
    condition = resolve_spell_condition(spell_name, spell)[0] if spell_applies_condition(spell.get('type'), spell_name, spell) else None
    enemies = enemies if enemies is not None else (session.game_state or {}).get('enemies', [])
    control_rule = spell_control_rule(spell)
    offers_bardic = (origin.get('source') == 'ready_spell' or origin.get('single_rider')
        or (control_rule and control_rule.initial_bardic_choice and not origin.get('bardic_receipt')))
    while phase.get('pending_target') or phase['remaining']:
        resuming_bardic = phase.pop('pending_target', None)
        target_id = resuming_bardic or phase['remaining'].pop(0)
        enemy = next((entity for entity in enemies if str(entity.get('id')) == target_id), None)
        character = None if enemy is not None else await db.get(Character, target_id)
        if character is not None and str(character.session_id) != str(session.id):
            raise HTTPException(403, '法术目标不属于当前战役。')
        if character is None and enemy is None:
            raise HTTPException(409, '待处理法术目标已不存在，请刷新。')
        if not resuming_bardic and control_rule and (immunity := control_immunity(control_rule, enemy or character)):
            phase['results'][target_id] = {'success': True, 'unaffected': immunity}
            continue
        immune = bool(condition and is_condition_immune(enemy or character, condition))
        bardic_state = {'spent': phase['bardic_spent']}
        from services.combat_spell_cover_service import spell_save_cover_bonus
        # Older saved phases have no cover fact; do not rebuild one from a
        # changed battlefield while resuming an already paid spell.
        cover_bonus = spell_save_cover_bonus((phase.get('save_cover') or {}).get(target_id))
        saved = phase['results'][target_id] if resuming_bardic else await roll_spell_save(db, enemies, target_id, save_ability=ability, spell_save_dc=spell_save_dc,
            use_bardic_inspiration=use_bardic_inspiration, bardic_inspiration_roll=bardic_inspiration_roll,
            bardic_target_id=bardic_target_id, bardic_spend_state=bardic_state, caster_id=caster_id,
            combat=combat, session=session, d20_roller=d20_roller, allow_auto_indomitable=not immune,
            allow_legendary_resistance=not immune,
            save_cover_bonus=cover_bonus, poison_save=bool(spell.get('poison_save')
                or condition == 'poisoned' or spell.get('name_en') == 'Poison Spray'),
            shatter_inorganic=target_id in phase.get('shatter_inorganic_ids', []),
            additional_disadvantage=(signature.get('save_disadvantage') or {}).get(target_id))
        phase['bardic_spent'] = bardic_state['spent']
        phase['results'][target_id] = saved
        if offers_bardic and not resuming_bardic and character is not None and not immune:
            from services.combat_ready_bardic_save_service import offer_spell_bardic_save
            prompt = offer_spell_bardic_save(session, combat, character, spell_name, origin, phase, saved)
            if prompt:
                return phase, prompt
        if (character is not None and not immune and not is_ai_controlled(session, character)
                and can_reroll_save(character, saved)):
            prompt = build_indomitable_prompt(character, combat, saved, context=f'{spell_name}豁免',
                continuation={'kind': 'spell_save', 'turn_token': turn_token(combat),
                    **({'movement_owner_id': str(origin['ready_action'].get('_movement_owner_id') or target_id)}
                        if origin.get('source') == 'ready_spell' else {}),
                    'origin': deepcopy(origin), 'target_id': target_id, 'phase': deepcopy(phase)})
            state = get_turn_state(combat, target_id)
            state[PENDING_INDOMITABLE] = prompt
            save_turn_state(combat, target_id, state)
            return phase, prompt
    return phase, None


def accept_spell_save_choice(continuation, save):
    """Return the saved phase with this target's final chosen result."""
    phase = deepcopy(continuation['phase'])
    target_id = continuation['target_id']
    if target_id not in phase['results'] or target_id in phase['remaining']:
        raise HTTPException(409, '法术豁免选择已失效，请刷新。')
    phase['results'][target_id] = deepcopy(save)
    return phase
