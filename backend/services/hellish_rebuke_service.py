"""2014 Hellish Rebuke: explicit spell-slot or Infernal Legacy payment.

Source: https://www.dndbeyond.com/sources/dnd/basic-rules-2014/spells#HellishRebuke
Infernal Legacy: https://www.dndbeyond.com/sources/dnd/basic-rules-2014/races#TieflingTraits
"""
from copy import deepcopy

from fastapi import HTTPException

from services.combat_core_spell_service import field
from services.combat_reaction_service import SLOT_LEVELS
from services.dnd_rules import roll_dice

INFERNAL_REBUKE_USED = 'infernal_legacy_rebuke_used'


def has_infernal_rebuke(caster):
    # Only the project's PHB race, never a fuzzy match for an expanded lineage.
    return (str(field(caster, 'race', '')).strip().lower() in {'tiefling', '提夫林'}
        and int(field(caster, 'level', 1) or 1) >= 3)


def infernal_rebuke_available(caster):
    return has_infernal_rebuke(caster) and not (field(caster, 'class_resources', {}) or {}).get(INFERNAL_REBUKE_USED)


def rebuke_save_dc(caster, payment):
    from services.dnd_rules import get_effective_derived, proficiency_bonus
    derived = get_effective_derived(caster)
    if payment.get('rebuke_source') == 'infernal_legacy':
        scores = field(caster, 'ability_scores', {}) or {}
        cha = (derived.get('ability_modifiers') or {}).get('cha', (int(scores.get('cha', 10)) - 10) // 2)
        return 8 + proficiency_bonus(int(field(caster, 'level', 1) or 1)) + int(cha)
    return int(derived.get('spell_save_dc') or 13)


def knows_rebuke(caster):
    names = [*(field(caster, 'known_spells', []) or []), *(field(caster, 'prepared_spells', []) or [])]
    return any(str(name).strip().lower().replace('_', ' ') in
        {'hellish rebuke', '地狱烈焰', '地狱斥责'} for name in names)


def rebuke_slots(caster):
    slots = field(caster, 'spell_slots', {}) or {}
    return [(key, level) for key, level in SLOT_LEVELS.items() if int(slots.get(key) or 0) > 0]


def choose_rebuke_slot(caster, level=None, *, source=None):
    if source == 'infernal_legacy':
        if level not in {None, 2}:
            raise HTTPException(400, '地狱传承固定以二环施放地狱斥责。')
        if not infernal_rebuke_available(caster):
            raise HTTPException(400, '地狱传承不可用：需要3级提夫林且完成长休后尚未使用。')
        return {'slot_used': None, 'slot_level': 2, 'rebuke_source': source,
            'resource_key': INFERNAL_REBUKE_USED, 'uses_remaining': 0, 'spellcasting_ability': 'cha'}
    if source is not None or not knows_rebuke(caster):
        raise HTTPException(400, '法术位施放需要另外学会地狱斥责；种族次数不能转换为法术位施放。')
    choice = next((item for item in rebuke_slots(caster) if level is None or item[1] == level), None)
    if choice is None:
        raise HTTPException(400, '所选环级没有可用法术位。')
    return {'slot_used': choice[0], 'slot_level': choice[1]}


def pay_rebuke(caster, level=None, *, source=None, metamagic=None, session=None):
    payment = choose_rebuke_slot(caster, level, source=source)
    if metamagic is not None:
        if metamagic != 'subtle':
            raise HTTPException(409, '该地狱斥责超魔选项不可用。')
        from services.combat_reaction_component_service import require_reaction_components
        require_reaction_components(caster, 'hellish_rebuke', metamagic=metamagic, session=session)
    if source == 'infernal_legacy':
        caster.class_resources = {**(caster.class_resources or {}), INFERNAL_REBUKE_USED: True}
    else:
        slots = dict(caster.spell_slots or {})
        slots[payment['slot_used']] -= 1
        caster.spell_slots = slots
    if metamagic == 'subtle':
        from services.metamagic_service import spend_metamagic
        spend_metamagic(caster, metamagic)
        payment.update(metamagic=metamagic, sorcery_points_paid=1)
    return payment


def _require_rebuke_enemy(enemies, target_id):
    target = next((enemy for enemy in enemies if str(enemy['id']) == str(target_id)), None)
    if target is None or int(target.get('hp_current') or 0) <= 0:
        raise HTTPException(409, '地狱斥责的原目标已不可用。')
    return target


def roll_paid_enemy_rebuke(session, target_id, *, slot_level, spell_save_dc):
    """Freeze a paid Rebuke's fire damage and save before any damage reaction."""
    from services.combat_evasion_service import resolve_save_damage
    from services.combat_legendary_resistance_service import maybe_use_legendary_resistance
    from services.combat_reaction_service import calculate_reaction_save
    from services.indomitable_service import maybe_auto_reroll_save

    state = session.game_state or {}
    enemies = state.get('enemies', [])
    original_target = _require_rebuke_enemy(enemies, target_id)
    target = deepcopy(original_target)
    damage_roll = roll_dice(f'{slot_level + 1}d10')
    save = calculate_reaction_save(target.get('derived', {}), ability='dex', dc=spell_save_dc,
        d20=roll_dice('1d20')['rolls'][0], conditions=target.get('conditions', []),
        condition_durations=target.get('condition_durations', {}), target=target)
    save = maybe_auto_reroll_save(target, save, is_enemy=True)
    save = maybe_use_legendary_resistance(target, save, reason='reaction_save')
    reduction = resolve_save_damage(damage_roll['total'], save_result=save,
        save_ability='dex', half_on_save=True, target=target)
    if save.get('indomitable') or save.get('legendary_resistance_used'):
        session.game_state = {**state, 'enemies': [
            target if enemy is original_target else enemy for enemy in enemies]}
    return {
        'target_id': str(target_id), 'target_name': target['name'], 'slot_level': slot_level,
        'spell_save_dc': spell_save_dc, 'damage_roll': damage_roll, 'save': save,
        'damage_type': 'fire', 'damage_before_resistance': reduction['damage'],
    }


async def apply_paid_enemy_rebuke(db, session, caster, checkpoint):
    """Apply the saved injury to the current enemy record in the caller's transaction."""
    from services.combat_spell_effect_service import apply_spell_damage_to_target

    target_id = checkpoint['target_id']
    enemies = deepcopy((session.game_state or {}).get('enemies', []))
    _require_rebuke_enemy(enemies, target_id)
    damage_roll, save = checkpoint['damage_roll'], checkpoint['save']
    damage_before_resistance = checkpoint['damage_before_resistance']
    target_state, _ = await apply_spell_damage_to_target(db, session.id, enemies, target_id,
        damage_before_resistance, save_result=save, spell_name='Hellish Rebuke',
        spell={'damage_type': 'fire'}, session=session)
    target_name = checkpoint['target_name']
    effect = {'damage_dealt': target_state['damage'], 'rolled_damage': damage_roll['total'],
        'damage_roll': damage_roll, 'damage_type': 'fire', 'damage_before_resistance': damage_before_resistance,
        'save_success': save['success'], 'save': save, 'target': target_name, 'target_id': target_id}
    count = checkpoint['slot_level'] + 1
    dice = {'faces': 10, 'result': damage_roll['total'], 'rolls': damage_roll['rolls'],
        'count': count, 'label': f'地狱斥责 {count}d10'}
    narration = f"{caster.name} 使用地狱斥责，对 {target_name} 造成 {effect['damage_dealt']} 点火焰伤害。"
    return effect, target_state, dice, narration


async def resolve_paid_enemy_rebuke(db, session, caster, target_id, *, slot_level, spell_save_dc):
    """Resolve without an intervening defense when the parent has no damage window."""
    checkpoint = roll_paid_enemy_rebuke(session, target_id, slot_level=slot_level, spell_save_dc=spell_save_dc)
    return await apply_paid_enemy_rebuke(db, session, caster, checkpoint)
