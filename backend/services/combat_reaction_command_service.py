"""A reaction decision belongs to one saved trigger, never to the current UI target."""
from copy import deepcopy
from hashlib import sha256
import json
from types import SimpleNamespace

from fastapi import HTTPException
from models import Character
from services.combat_action_rules_service import can_take_reaction
from services.combat_reaction_prompt_service import build_reaction_prompt

REACTION_KEYS = ("pending_attack_reaction", "pending_spell_reaction")


def reaction_command_payload(req, *, spell_save=False):
    excluded = {'cutting_words_roll', 'bardic_inspiration_roll'}
    if getattr(req, 'ready_spell_target_ids', None) is None:
        excluded.add('ready_spell_target_ids')
    if getattr(req, 'feather_fall_target_ids', None) is None:
        excluded.add('feather_fall_target_ids')  # Old saved receipts omit the optional selection.
    if getattr(req, 'gwf_dice', None) is None:
        excluded.add('gwf_dice')
    for key in ('maneuver_move_path', 'maneuver_stand_up', 'evasive_footwork', 'spell_slot_level',
                'shield_source', 'rebuke_source', 'feather_fall_source', 'absorb_elements_source',
                'absorb_elements_damage_type', 'attack_maneuver',
                'automatic_reaction', 'metamagic'):
        if getattr(req, key, None) is None:
            excluded.add(key)
    if getattr(req, 'maneuver_item_key', None) is None:
        excluded.add('maneuver_item_key')
    if getattr(req, 'maneuver_distance_ft', None) is None:
        excluded.add('maneuver_distance_ft')
    if getattr(req, 'indomitable_die', None) is None:
        excluded.add('indomitable_die')  # Keep pre-selection receipts replayable.
    if spell_save:
        excluded.update({'pending_reaction_id', 'combat_id'})
    return req.model_dump(exclude=excluded)


def reaction_identity(combat, actor_id, pending):
    if pending.get("pending_reaction_id"):
        return pending["pending_reaction_id"]
    # Compatibility for an already-saved trigger. New triggers always carry a UUID.
    raw = json.dumps([str(combat.id), str(actor_id), pending], sort_keys=True, ensure_ascii=False)
    return "legacy-" + sha256(raw.encode()).hexdigest()


def strip_nested_ready_prompts(entry):
    """Keep actionable Ready prompts on the viewer-projected event only."""
    from services.ready_enemy_spell_shield_counterspell_service import FLAG as SPELL
    from services.ready_enemy_weapon_shield_service import FLAG as WEAPON

    def nested_fall(prompt):
        return (prompt or {}).get('reaction_move_feather_fall_counterspell') or (prompt or {}).get('reaction_move_fall')

    def is_owned_prompt(prompt):
        prompt = prompt or {}
        return (prompt.get(SPELL) or prompt.get(WEAPON) or prompt.get('area_push_feather_fall_counterspell')
            or nested_fall(prompt) or prompt.get('trigger') == 'ray_target_choice')

    if is_owned_prompt(entry.get('reaction_prompt')):
        entry.pop('reaction_prompt')
    state = entry.get('turn_state')
    if state:
        entry['turn_state'] = {key: value for key, value in state.items()
            if key not in {'pending_attack_reaction', 'pending_spell_reaction'} or not is_owned_prompt(value)}
        resolved = state.get('ready_action_resolved') or {}
        if nested_fall(resolved.get('reaction_prompt')):
            entry['turn_state']['ready_action_resolved'] = {
                key: value for key, value in resolved.items() if key != 'reaction_prompt'}


async def legacy_counterspell_choices(db, session, combat, actor, pending):
    """Recover ordinary Counterspell choices from the current state of an old reaction."""
    from schemas.long_casting_reaction import LongCounterFrame
    from services.long_casting_counterspell_service import _actors, counterspell_cast_modes, counterspell_options

    caster_id = pending.get('caster_id')
    if not session or not actor or not caster_id or str(caster_id) == str(actor.id):
        return [], '原反制法术的参与者已改变。'
    try:
        frame = LongCounterFrame(id=reaction_identity(combat, actor.id, pending), side='enemy',
            caster_id=str(caster_id), spell_name=str(pending.get('spell_name') or ''),
            spell_level=int(pending.get('spell_level') or 0))
    except (TypeError, ValueError):
        return [], '原反制法术的环级已失效。'
    actors = await _actors(db, session)
    _, error = counterspell_cast_modes(session, combat, actor, frame, actors)
    return (counterspell_options(actor, frame) if not error else []), error


async def project_pending_reactions(db, combat, turn_states=None):
    states = deepcopy(turn_states if turn_states is not None else combat.turn_states or {})
    component_session = None
    component_others = ()
    if getattr(combat, 'session_id', None) and any(
            state.get(key) for state in states.values() for key in REACTION_KEYS):
        from models import Session
        from services.spell_component_service import session_component_others
        component_session = await db.get(Session, combat.session_id)
        component_others = await session_component_others(db, component_session)
    if component_session is not None:
        from services.instant_counterspell_service import windows
        from services.weapon_shield_counterspell_service import ACTIVE_WEAPON_HIT, parent_matches
        for window in windows(component_session).values():
            context = window.cast_state
            if (window.combat_id == str(combat.id) and window.reactor_id
                    and context.get('parent_kind') == ACTIVE_WEAPON_HIT and parent_matches(combat, window)):
                pending = states.get(context['parent_id'], {}).get('pending_attack')
                if pending is not None:
                    pending['pending_counterspell'] = True
    for actor_id, state in states.items():
        if getattr(combat, 'session_id', None):
            from models import Session
            from services.combat_maneuver_save_service import movement_save_absence
            from services.combat_banishment_service import is_banished
            for key in ('pending_maneuver_save', 'pending_indomitable', 'pending_maneuver_move', 'pending_reaction_save'):
                pending = state.get(key)
                if not pending:
                    continue
                session = await db.get(Session, combat.session_id)
                actor = await db.get(Character, actor_id)
                # Public snapshots may already have stripped the continuation.
                original = (combat.turn_states or {}).get(actor_id, {}).get(key) or {}
                if key in {'pending_indomitable', 'pending_reaction_save'}:
                    from services.combat_rebuke_absence_service import rebuke_save_absent
                    if await rebuke_save_absent(db, session, original.get('continuation') or {}):
                        pending.update(options=[], can_react=True, cancellation_reason='participant_absent',
                            cancelled_action='reaction_spell',
                            context='地狱斥责参与者已离场。结束未结算的伤害，保留原骰点和已付反应、法术位，不消耗吟游激励或不屈。')
                        continue
                if key == 'pending_reaction_save':
                    continue
                if key == 'pending_indomitable':
                    from services.combat_hazard_absence_service import cancelled_hazard_stage
                    from services.combat_concentration_absence_service import damage_concentration_cancellation_reason
                    from services.concentration_identity_service import saved_concentration_replaced
                    stage = cancelled_hazard_stage(actor, original.get('continuation') or {})
                    reason = damage_concentration_cancellation_reason(actor, original.get('continuation') or {})
                    if reason:
                        stage = 'concentration'
                    if stage:
                        replaced = stage == 'concentration' and saved_concentration_replaced(actor, (original.get('continuation') or {}).get('check') or {})
                        pending.update(options=[], can_react=True, cancellation_reason='concentration_replaced' if replaced else 'participant_absent', cancelled_action=stage,
                            context='角色已离场。结束未结算的环境伤害，保留原骰点和已付移动消耗，不消耗不屈。'
                            if stage == 'hazard' else '原专注已结束或被替换。保留已结算伤害，关闭旧专注等待，不消耗不屈。')
                        continue
                absent = is_banished(actor) if key == 'pending_maneuver_move' else any(
                    await movement_save_absence(db, session, combat, actor, original))
                if absent:
                    pending.update(options=[], can_react=True, cancellation_reason='participant_absent',
                        context='参与者已离场。结束本次移动，保留已结算伤害和已付成本，不消耗新的反应或资源。'
                        if key == 'pending_maneuver_move' else '攻击者或目标已离场。结束原攻击，保留原骰点和已付成本，不消耗吟游激励或不屈。')
        if state.get('pending_protection') and getattr(combat, 'session_id', None):
            from models import Session
            from services.combat_banishment_service import is_banished
            from services.combat_incoming_attack_service import incoming_damage_source
            session = await db.get(Session, combat.session_id)
            pending = state['pending_protection']
            guard = await db.get(Character, actor_id)
            source = await incoming_damage_source(db, session, pending['attacker_id'])
            target = await db.get(Character, pending['protected_id'])
            if is_banished(source) or is_banished(target) or is_banished(guard):
                pending.update(options=[], can_react=True,
                    context='参与者已离场。确认结束本次护卫，不消耗反应；仍可进行的原行动将继续。')
        if state.get('pending_riposte') and getattr(combat, 'session_id', None):
            from models import Session
            from services.combat_ai_reaction_policy_service import automatic_riposte_choice
            session = await db.get(Session, combat.session_id)
            actor = await db.get(Character, actor_id)
            pending = state['pending_riposte']
            automatic = await automatic_riposte_choice(db, session, combat, actor, pending)
            pending.pop('automatic_reaction', None)
            if automatic:
                pending['automatic_reaction'] = automatic
        if getattr(combat, 'session_id', None) and any(state.get(key) for key in (
                'pending_weapon_dice', 'pending_commanders_attack', 'pending_riposte')):
            from models import Session
            from services.combat_reaction_attack_absence_service import reaction_attack_absence
            session = await db.get(Session, combat.session_id)
            for key in ('pending_weapon_dice', 'pending_commanders_attack', 'pending_riposte'):
                pending = state.get(key)
                if not pending or (key == 'pending_weapon_dice' and not pending.get('weapon_dice_parent')):
                    continue
                actor = await db.get(Character, actor_id)
                target_id = pending.get('attacker_id') or pending.get('target_id')
                absent = any(await reaction_attack_absence(db, session, actor, target_id))
                if absent:
                    pending.update(options=[], can_react=True, cancellation_reason='participant_absent',
                        context='攻击参与者已离场。结束原攻击，保留原骰点与已付成本，不新增反应、优势骰或伤害。')
                elif key == 'pending_commanders_attack':
                    options = []
                    for option in pending.get('options', []):
                        if not any(await reaction_attack_absence(db, session, actor, option.get('target_id'))):
                            options.append(option)
                    pending['options'] = options
        for key in ('pending_ready_trigger', 'pending_opportunity_trigger'):
            if state.get(key):
                from services.combat_reaction_attack_maneuver_service import project_launch_options
                actor = await db.get(Character, actor_id)
                project_launch_options(actor, combat, state[key])
        if state.get('pending_opportunity_trigger'):
            actor = await db.get(Character, actor_id)
            if not actor or int(actor.hp_current or 0) <= 0 or state.get('reaction_used') or not can_take_reaction(actor):
                state['pending_opportunity_trigger'].update(options=[],
                    context='当前无法发动借机攻击。可以忽略这次机会，继续原移动；不会再消耗反应。')
        if state.get('pending_movement_maneuver'):
            from services.battle_master_service import known_maneuvers
            actor = await db.get(Character, actor_id)
            from models import Session
            from services.combat_movement_attack_absence_service import movement_attack_absence
            session = await db.get(Session, combat.session_id) if getattr(combat, 'session_id', None) else None
            frame = (combat.turn_states or {}).get(actor_id, {}).get('movement_attack_continuation') or {}
            absent = session and frame and any(await movement_attack_absence(db, session, actor, frame))
            if absent:
                state['pending_movement_maneuver'].update(options=[], can_react=True,
                    cancellation_reason='participant_absent',
                    context='攻击者或目标已离场。确认结束原攻击，保留原骰点和已付成本，不再消耗资源或结算伤害。')
            elif state['pending_movement_maneuver'].get('maneuver_stage') == 'hit':
                from services.combat_movement_hit_maneuver_service import project_movement_hit_options
                project_movement_hit_options(actor, state['pending_movement_maneuver'])
            elif state['pending_movement_maneuver'].get('maneuver_stage') != 'gwf' and (not actor or 'precision' not in known_maneuvers(actor) or (actor.class_resources or {}).get('superiority_dice_remaining', 0) <= 0):
                state['pending_movement_maneuver'].update(options=[],
                    context='当前无法使用精准攻击。可以放弃战技，按已保存的原攻击骰继续结算。')
        if not any(state.get(key) for key in REACTION_KEYS):
            continue
        actor = await db.get(Character, actor_id)
        for key in REACTION_KEYS:
            pending = state.get(key)
            if not isinstance(pending, dict):
                continue
            if key == 'pending_attack_reaction' and actor and component_session:
                original = (combat.turn_states or {}).get(actor_id, {}).get(key) or {}
                if ((original.get('recharge_absorb') or original.get('boss_save_absorb'))
                        and original.get('pending_reaction_id') == pending.get('pending_reaction_id')):
                    from services.combat_recharge_absorb_service import project_recharge_absorb
                    state[key] = await project_recharge_absorb(db, component_session, combat, actor, original)
                    continue
            if key == 'pending_attack_reaction' and pending.get('trigger') == 'fall_damage':
                from services.combat_fall_move_service import project_fall_prompt
                original = (combat.turn_states or {}).get(actor_id, {}).get(key) or {}
                if original.get('_combat_fall_event') and original.get('pending_reaction_id') == pending.get('pending_reaction_id'):
                    state[key] = await project_fall_prompt(db, component_session, combat, actor, original)
                    continue
            if key == 'pending_attack_reaction' and pending.get('trigger') == 'hazard_absorb':
                from services.combat_hazard_absorb_service import project_hazard_absorption
                original = (combat.turn_states or {}).get(actor_id, {}).get(key) or {}
                saved = original if original.get('pending_reaction_id') == pending.get('pending_reaction_id') else pending
                state[key] = project_hazard_absorption(actor, combat, saved, session=component_session,
                    component_others=component_others)
                continue
            if pending.get('trigger') == 'area_shared_damage':
                from models import Session
                from services.combat_area_cutting_words_service import project_area_shared_damage
                session = await db.get(Session, combat.session_id)
                state[key] = await project_area_shared_damage(db, session, combat, actor, pending)
                continue
            if pending.get('trigger') == 'ray_target_choice':
                from models import Session
                from services.combat_ray_target_service import project_ray_target_choice
                session = await db.get(Session, combat.session_id)
                state[key] = await project_ray_target_choice(db, session, combat, actor, pending)
                continue
            identity = reaction_identity(combat, actor_id, pending)
            if key == 'pending_spell_reaction' and pending.get('instant_spell_id') and actor:
                from models import Session
                from services.instant_counterspell_service import project
                session = await db.get(Session, combat.session_id)
                state[key] = await project(db, session, combat, actor, pending)
                continue
            if key == 'pending_spell_reaction' and pending.get('long_casting_id'):
                from models import Session
                from services.long_casting_counterspell_service import project_long_counterspell
                session = await db.get(Session, combat.session_id)
                state[key] = await project_long_counterspell(db, session, combat, actor, pending)
                continue
            prompt = None
            if actor and getattr(combat, 'session_id', None) and key == 'pending_attack_reaction':
                from models import Session
                from services.combat_incoming_attack_service import incoming_attack_absent
                from services.combat_rebuke_absence_service import rebuke_trigger_absent
                session = await db.get(Session, combat.session_id)
                if session and await rebuke_trigger_absent(db, session, actor, pending):
                    state[key] = {**pending, 'can_react': True, 'options': [], 'cancellation_reason': 'participant_absent',
                        'cancelled_action': 'reaction_spell_unpaid',
                        'context': '地狱斥责参与者已离场。结束未发动的反应机会，保留此前伤害，不消耗反应或法术位。',
                        'pending_reaction_id': identity, 'combat_id': str(combat.id),
                        'reactor_character_id': str(actor_id)}
                    continue
                if session and await incoming_attack_absent(db, session, actor, pending, combat=combat):
                    from services.combat_spell_hit_absence_service import saved_spell_defense_kind
                    spell_kind = saved_spell_defense_kind(pending, combat)
                    if spell_kind:
                        state[key] = {**pending, 'can_react': True, 'options': [], 'cancellation_reason': 'participant_absent',
                            'cancelled_action': spell_kind, 'pending_reaction_id': identity, 'combat_id': str(combat.id),
                            'reactor_character_id': str(actor_id),
                            'context': '参与者已离场。结束本束射线，保留此前伤害、原骰及已付法术位，不消耗防御资源。'
                            if spell_kind == 'ray_spell' else '参与者已离场。结束本次法术，保留原骰及已付施法资源，不消耗护盾术。'}
                        continue
                    state[key] = {**pending, 'can_react': True, 'options': [], 'cancellation_reason': 'participant_absent',
                        'context': '攻击者或目标已离场。确认结束本次攻击，不消耗防御反应或资源。',
                        'pending_reaction_id': identity, 'combat_id': str(combat.id),
                        'reactor_character_id': str(actor_id)}
                    if pending.get('damage_source') == 'hellish_rebuke':
                        state[key].update(cancelled_action='reaction_spell',
                            context='地狱斥责参与者已离场。结束未结算的伤害，保留原骰点和已付反应、法术位，不消耗减伤资源。')
                    continue
            if actor and not state.get("reaction_used"):
                if key == "pending_attack_reaction":
                    event = (pending.get("events") or [{}])[0]
                    _, _, prompt = build_reaction_prompt(actor, state, actor_id,
                        pending.get("attacker_name", "Enemy"), pending.get("attacker_id"),
                        pending.get("incoming_damage", 0), SimpleNamespace(attack_roll=event), combat=combat,
                        session=component_session, component_others=component_others, include_empty=True)
                elif pending.get('trigger') == 'spell_cast':
                    options, error = await legacy_counterspell_choices(db, component_session, combat, actor, pending)
                    prompt = {'can_react': True, 'target_id': pending.get('caster_id'), 'options': options}
                    if error:
                        prompt['context'] = error + ' 可放弃反应继续结算。'
            # An unapplied hit must always expose a decline path even if its
            # optional resources disappeared through an older save/update path.
            fallback = {"can_react": pending.get("resolution_stage") in {"before_damage", "before_hit_confirmation"}
                or bool(pending.get('active_after_damage_owner_id') or pending.get('ray_after_origin'))
                or pending.get('trigger') == 'spell_cast', "options": []}
            state[key] = {**pending, **(prompt or fallback),
                "pending_reaction_id": identity, "combat_id": str(combat.id),
                "reactor_character_id": str(actor_id)}
    return states


def has_pending_reaction(states):
    return any(any((state.get(key) or {}).get("can_react")
                   or (state.get(key) or {}).get("resolution_stage") in {"before_damage", "before_hit_confirmation"} for key in REACTION_KEYS)
               or state.get('pending_weapon_dice') or state.get('pending_rally_choice') or state.get('pending_rally_resolution')
               or state.get('pending_temporary_hp_choice') or state.get('pending_temporary_hp_resolution')
               or state.get("pending_bardic_spell_save_reaction") or state.get('pending_indomitable')
               or state.get('pending_maneuver_save') or state.get('pending_reaction_save') or state.get('pending_riposte') or state.get('pending_maneuver_move')
               or state.get('pending_protection') or state.get('pending_commanders_attack') or state.get('pending_commanders_resolution')
               or state.get('pending_legendary_resolution') or state.get('pending_ready_trigger') or state.get('pending_opportunity_trigger') or state.get('pending_movement_maneuver')
               or state.get('pending_movement_attack') or state.get('movement_attack_aftermath') or state.get('pending_movement_push') or state.get('pending_movement_maneuvering')
               or state.get('pending_attack_declaration') or state.get('pending_active_hit') or state.get('pending_spell_hit') or state.get('pending_ready_spell_hit') or state.get('pending_active_damage') or state.get('pending_active_aftermath')
               or state.get('pending_riposte_resolution') or state.get('pending_active_miss') or state.get('pending_shove_fall')
               or state.get('pending_movement_continuation') for state in states.values())


async def assert_no_pending_reaction(db, combat):
    if has_pending_reaction(await project_pending_reactions(db, combat)):
        raise HTTPException(409, "请先完成待处理反应选择")


def require_reaction_trigger(combat, actor_id, req, state):
    candidates = [state.get(key) or {} for key in REACTION_KEYS]
    pending = next((item for item in candidates if item and reaction_identity(combat, actor_id, item) == req.pending_reaction_id), None)
    if not pending or str(combat.id) != req.combat_id:
        raise HTTPException(409, "反应触发事件已变化，请刷新战斗状态")
    trigger = pending.get("trigger")
    from services.counterspell_cutting_words_service import CHECK_CHOICES

    if trigger in CHECK_CHOICES:
        target_id = pending.get('caster_id')
        if req.reaction_type not in {trigger, 'decline'} or req.target_id != target_id:
            raise HTTPException(409, '当前选择必须绑定原反制检定及对应施法者。')
        return pending, target_id
    if req.reaction_type in CHECK_CHOICES:
        raise HTTPException(409, '当前没有对应的反制检定选择。')
    if req.reaction_type != "decline":
        stage = pending.get("resolution_stage")
        if ((stage == "before_damage" and req.reaction_type == "hellish_rebuke")
                or (stage == 'before_hit_confirmation' and req.reaction_type != 'shield')
                or (stage == "after_damage" and req.reaction_type != "hellish_rebuke")):
            raise HTTPException(409, "所选反应不属于当前伤害阶段")
    if req.reaction_type != "decline" and (req.reaction_type == "counterspell") != (trigger == "spell_cast"):
        raise HTTPException(409, "所选反应与触发事件不一致")
    target_id = pending.get("caster_id") if trigger == "spell_cast" else pending.get("attacker_id")
    if req.target_id is not None and str(req.target_id) != str(target_id):
        raise HTTPException(409, "反应目标必须是触发事件中的攻击者或施法者")
    return pending, target_id
