"""Explicit preparation and dismissal of Mage Armor; no model adjudication."""
from fastapi import HTTPException

from models import GameLog
from services.character_roster import CharacterRoster
from services.dnd_rules import get_effective_derived, _normalize_class
from services.mage_armor_service import active_mage_armor, apply_mage_armor, end_mage_armor, wearing_armor, mage_armor_target_state
from services.magic_initiate_spell_service import magic_initiate_spell_resource, consume_magic_initiate_spell_use
from services.spell_service import spell_service
from services.weapon_bond_service import plane_of
from services.world_state_service import current_location_id
from services.spell_material_service import material_error, plan_session_spell_material, pay_spell_material

SPELL = '魔法护甲'


def effect_id(target, effect):
    # Old saves have no per-cast ID; a new cast always receives a fresh UUID.
    return effect.get('effect_id') or f"legacy:{target.id}:{effect.get('source_id')}"


def can_cast(character, level=1):
    from services.third_caster_service import is_third_caster
    from services.third_caster_learning_service import third_caster_spell_access_error
    spell = spell_service.get(SPELL)
    free = magic_initiate_spell_resource(character, spell_name=SPELL, spell=spell, spell_level=level)
    if free and free['uses_remaining'] > 0:
        return True
    cls = _normalize_class(character.char_class)
    third = is_third_caster(cls, character.subclass, character.level)
    if third:
        return not third_caster_spell_access_error(character, SPELL, spell, level)
    if cls not in {'Wizard', 'Sorcerer'}:
        return False
    learned = character.prepared_spells if cls == 'Wizard' else character.known_spells
    return bool({'魔法护甲', 'mage armor'}.intersection(str(name).strip().casefold() for name in learned or []))


def casting_resources(character):
    spell = spell_service.get(SPELL)
    free = magic_initiate_spell_resource(character, spell_name=SPELL, spell=spell, spell_level=1)
    choices = []
    for level, key in enumerate(('1st', '2nd', '3rd', '4th', '5th', '6th', '7th', '8th', '9th'), 1):
        remaining = int((character.spell_slots or {}).get(key, 0))
        if level == 1 and free and free['uses_remaining'] > 0:
            choices.append({'level': 1, 'remaining': free['uses_remaining'], 'label': '魔法学徒免费次数'})
        elif remaining > 0 and can_cast(character, level):
            choices.append({'level': level, 'remaining': remaining, 'label': f'{level} 环法术位'})
    return choices


def target_error(session, caster, target):
    if 'dead' in (target.conditions or []) or int((target.death_saves or {}).get('failures', 0)) >= 3:
        return '目标已经死亡'
    if wearing_armor(target):
        return '目标正在穿戴护甲；盾牌可以保留'
    if plane_of(caster, session) != plane_of(target, session):
        return '目标不在同一位面'
    location = current_location_id(session)
    if ((caster.class_resources or {}).get('current_location_id', location)
            != (target.class_resources or {}).get('current_location_id', location)):
        return '目标不在同一场景，无法触及'
    return None


async def armor_options(db, session, caster, *, disabled_reason=None, combat=None):
    party = await CharacterRoster(db, session).party() if session else []
    resources = casting_resources(caster)
    targets, effects = [], []
    for target in party:
        effect = active_mage_armor(target)
        targets.append({'id': str(target.id), 'name': target.name, 'reason': target_error(session, caster, target),
                        'ac': get_effective_derived(target).get('ac'), 'active': bool(effect)})
        if effect and str(effect.get('source_id')) == str(caster.id):
            effects.append({'target_id': str(target.id), 'name': target.name, 'effect_id': effect_id(target, effect),
                            'duration_rounds': effect['duration_rounds']})
    combat_active = bool(session and session.combat_active)
    from services.combat_turn_state_service import get_turn_state
    turn = get_turn_state(combat, str(caster.id)) if combat else {}
    dismiss_reason = '解除需要一个完整动作；当前动作已经使用' if turn.get('action_used') or int(turn.get('attacks_made', 0)) > 0 else None
    return {'can_cast': can_cast(caster), 'resources': resources, 'targets': targets, 'effects': effects,
            'combat_active': combat_active, 'disabled_reason': disabled_reason or (None if session else '请先进入战役'),
            'cast_reason': '战斗中请使用施法面板' if combat_active else material_error(caster, spell_service.get(SPELL), others=[*party, *((session.game_state or {}).get('enemies') or [])] if session else party), 'dismiss_reason': dismiss_reason,
            'description': '在同一场景中接近并触及一名自愿接受防护的队伍角色；一个动作，持续8小时。解除由原施法者花费一个动作。'}


async def advance_exploration_action(db, session, source_id):
    """One six-second action; retain fractions without rounding each cast to a minute."""
    from services.exploration_interval_service import advance_exploration_interval
    return await advance_exploration_interval(db, session, source_id)


async def finish_armor_cast(db, session, caster, target, *, request_id, spell_level, outcome):
    await advance_exploration_action(db, session, f'armor:{request_id}')
    if outcome not in {'countered', 'cancelled'}:
        party = await CharacterRoster(db, session).party()
        if not any(member.id == target.id for member in party) or target_error(session, caster, target):
            outcome = 'cancelled'
    if outcome in {'countered', 'cancelled'}:
        target_state = mage_armor_target_state(target)
        narration = f'{caster.name}的魔法护甲未生效，保留已付的施法资源。'
    else:
        target_state = apply_mage_armor(target, caster.id, spell_level=spell_level)
        narration = f'{caster.name}触及{target.name}并施放魔法护甲，当前 AC {target_state["ac"]}；持续8小时，无需专注。'
    db.add(GameLog(session_id=session.id, role='system', content=narration, log_type='system'))
    result = {'operation': 'cast', 'narration': narration, 'target_state': target_state, 'turn_state': None,
              'remaining_slots': dict(caster.spell_slots or {}), 'elapsed_seconds': 6}
    if outcome is not None:
        result.update(pending_counterspell=False, counterspell_outcome=outcome)
    return result


async def resolve_armor_command(db, session, caster, req, *, user_id, combat=None):
    from services.combat_action_rules_service import validate_can_take_action, CombatActionRuleError
    from services.combat_turn_state_service import get_turn_state, save_turn_state
    if not session:
        raise HTTPException(409, '请先进入战役，再施放或解除魔法护甲。')
    try:
        validate_can_take_action(caster)
    except CombatActionRuleError as exc:
        raise HTTPException(exc.status_code, exc.detail) from exc
    party = {str(member.id): member for member in await CharacterRoster(db, session).party()}
    target = party.get(req.target_id)
    if target is None:
        raise HTTPException(400, '请选择本队伍角色。')
    turn = get_turn_state(combat, str(caster.id)) if combat else None
    if turn is not None:
        from services.combat_action_rules_service import require_slow_action
        require_slow_action(caster, turn, 'action')
    if turn and (turn.get('action_used') or int(turn.get('attacks_made', 0)) > 0):
        raise HTTPException(400, '解除魔法护甲需要一个完整动作；当前动作已经使用。')
    if req.operation == 'cast':
        if session.combat_active:
            raise HTTPException(409, '战斗中请通过施法面板施放魔法护甲。')
        from services.metamagic_service import tune_spell
        spell = tune_spell(caster, spell_service.get(SPELL))
        if 'silenced' in (caster.conditions or []):
            raise HTTPException(400, '魔法护甲需要言语成分，沉默中无法施放。')
        if not can_cast(caster, req.spell_level):
            raise HTTPException(400, '尚未学习或准备魔法护甲，请先检查角色法术列表。')
        if reason := target_error(session, caster, target):
            raise HTTPException(400, reason)
        material_plan = await plan_session_spell_material(db, session, caster, spell)
        from services.long_casting_action_service import stop_casting_for_activity
        await stop_casting_for_activity(db, session, caster, activity='other_action')
        free = magic_initiate_spell_resource(caster, spell_name=SPELL, spell=spell, spell_level=req.spell_level)
        if free and free['uses_remaining'] > 0:
            consume_magic_initiate_spell_use(caster)
        else:
            slots, error = spell_service.consume_slot(caster.spell_slots, req.spell_level)
            if error:
                raise HTTPException(400, error)
            caster.spell_slots = slots
        pay_spell_material(caster, material_plan, session=session)
        from services.exploration_mage_armor_counterspell import begin_armor_counterspell
        outcome = await begin_armor_counterspell(db, session, caster, target, req, user_id)
        if outcome == 'waiting':
            return {'operation': 'cast', 'narration': '魔法护甲已支付施法资源，等待反制选择。',
                    'target_state': mage_armor_target_state(target), 'turn_state': None,
                    'remaining_slots': dict(caster.spell_slots or {}), 'elapsed_seconds': 0,
                    'pending_counterspell': True}
        return await finish_armor_cast(db, session, caster, target,
            request_id=req.request_id, spell_level=req.spell_level, outcome=outcome)
    else:
        effect = active_mage_armor(target)
        if not effect or str(effect.get('source_id')) != str(caster.id):
            raise HTTPException(400, '只能解除自己施放且仍在持续的魔法护甲。')
        if req.effect_id != effect_id(target, effect):
            raise HTTPException(409, '这次魔法护甲已改变，请刷新后重新选择；未消耗动作。')
        if not combat:
            from services.long_casting_action_service import stop_casting_for_activity
            await stop_casting_for_activity(db, session, caster, activity='other_action')
        end_mage_armor(target)
        if combat:
            turn['action_used'] = True
            save_turn_state(combat, str(caster.id), turn)
        else:
            await advance_exploration_action(db, session, f'armor-end:{req.request_id}')
        target_state = mage_armor_target_state(target)
        narration = f'{caster.name}用一个动作解除了对{target.name}施放的魔法护甲。'
    db.add(GameLog(session_id=session.id, role='system', content=narration,
                   log_type='combat' if combat else 'system'))
    return {'operation': req.operation, 'narration': narration, 'target_state': target_state,
            'turn_state': turn, 'remaining_slots': dict(caster.spell_slots or {}), 'elapsed_seconds': 0 if combat else 6}
