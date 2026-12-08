"""
api.combat.ai_turn_context — AI 回合决策所需上下文的准备器。

这里只做数据收集与整理，不做 AI 决策本身。
"""
from models import Character, Session, CombatState
from services.character_roster import CharacterRoster
from services.character_control_service import is_ai_controlled
from services.dnd_rules import _normalize_class, get_effective_derived, get_effective_hp_max, get_life_state, get_temporary_hp


async def build_ai_turn_context(db, session: Session, combat: CombatState, actor_id: str, actor_name: str, enemies: list):
    """构造 AI 决策所需的快照上下文。"""
    is_enemy = actor_id in [e["id"] for e in enemies]
    actor_derived = {}
    actor_hp = 1
    e = None
    achar = None

    if is_enemy:
        e = next((x for x in enemies if x["id"] == actor_id), None)
        if e:
            actor_derived = e.get("derived", {})
            actor_hp = e.get("hp_current", 0)
    else:
        achar = await db.get(Character, actor_id)
        if achar:
            actor_derived = get_effective_derived(achar)
            actor_hp = achar.hp_current

    _roster = CharacterRoster(db, session)
    player = await _roster.player()
    party_alive = []
    from services.combat_turn_state_service import get_turn_state
    from services.weapon_bond_service import plane_of
    combatants = {str(entry.get('character_id')) for entry in (combat.turn_order or [])} if combat else set()
    from services.combat_banishment_service import is_banished
    party = await _roster.party()
    for c in party:
        if is_banished(c):
            continue
        derived = get_effective_derived(c)
        party_alive.append({
            "id": c.id, "name": c.name, "char_class": c.char_class, "level": c.level,
            "hp_current": c.hp_current, "hp_max": derived.get("hp_max", c.hp_current),
            "ac": derived.get("ac", 10), "derived": derived,
            "conditions": c.conditions or [], "concentration": c.concentration,
            "condition_durations": c.condition_durations or {},
            "death_saves": c.death_saves,
            "life_state": get_life_state(c),
            "known_spells": c.known_spells or [], "cantrips": c.cantrips or [],
            "spell_slots": c.spell_slots or {}, "is_player": not is_ai_controlled(session, c),
            "equipment": c.equipment or {},
            "temporary_hp": get_temporary_hp(c),
            "turn_state": dict(get_turn_state(combat, c.id)) if combat else {},
            "in_combat": str(c.id) in combatants,
            "current_plane": plane_of(c, session),
        })
    companions_alive = [c for c in party_alive if str(c["id"]) != str(session.player_character_id) and c['hp_current'] > 0]

    from services.world_entity_reconciliation import enemy_is_combatant
    enemies_alive = [x for x in enemies if enemy_is_combatant(x) and not is_banished(x)]

    all_characters = []
    all_characters.extend(party_alive)

    actor_full = dict(actor_derived)
    actor_full["id"] = actor_id
    actor_full["name"] = actor_name
    if is_enemy and e:
        from services.combat_enemy_weapon_service import available_enemy_actions, unarmed_action
        from services.combat_enemy_ammunition_service import _is_attack_action
        actual_actions = e.get('actions', [])
        if e.get('physical_weapons_version'):
            attacks = available_enemy_actions(e, include_stowed=True, others=[*enemies, *party_alive])
            actual_actions = (attacks or [unarmed_action(e)]) + [action for action in e.get('actions', [])
                if isinstance(action, dict) and not _is_attack_action(action)]
        shown_actions = [{key: value for key, value in action.items() if not key.startswith('_')}
            for action in (actual_actions or [unarmed_action(e)])]
        actor_full.update({
            "hp_current": e.get("hp_current", 0), "hp_max": e.get("hp_max", e.get("derived", {}).get("hp_max", 10)),
            "ac": e.get("ac", e.get("derived", {}).get("ac", 10)),
            "actions": shown_actions + list(e.get("recharge_abilities", [])), "speed": e.get("speed", 30),
            "equipment": e.get('equipment') or {},
            "recharge_abilities": e.get("recharge_abilities", []),
            "tactics": e.get("tactics", ""), "type": e.get("type", ""),
            "tactical_role": e.get("tactical_role"),
            "known_spells": e.get("known_spells", []),
            "class_resources": dict(e.get('class_resources') or {}),
            "prepared_spells": e.get("prepared_spells", []),
            "cantrips": e.get("cantrips", []),
            "spell_slots": e.get("spell_slots", {}),
            "concentration": e.get("concentration"),
            "conditions": e.get('conditions') or [],
            "condition_durations": e.get('condition_durations') or {},
            "ai_behavior": e.get('ai_behavior') or {},
            "ability_scores": e.get('ability_scores') or {},
            "special_abilities": e.get('special_abilities') or [],
            "guard_position": e.get('guard_position'),
        })
    elif achar:
        from services.subclass_spell_service import known_spell_fields, prepared_spell_fields
        from services.cantrip_source_service import illusion_source
        bonus_cantrip = illusion_source(achar)
        effective_actor_derived = get_effective_derived(achar)
        actor_full.update({
            "hp_current": achar.hp_current, "hp_max": get_effective_hp_max(achar),
            "ac": effective_actor_derived.get("ac", 10), "char_class": achar.char_class, "level": achar.level,
            "subclass": achar.subclass, "class_resources": dict(achar.class_resources or {}),
            **known_spell_fields(achar),
            "cantrips": [*(achar.cantrips or []), *([bonus_cantrip['name']] if bonus_cantrip else [])],
            "spell_slots": achar.spell_slots or {}, "speed": effective_actor_derived.get('speed', 30),
            "conditions": achar.conditions or [],
            "condition_durations": achar.condition_durations or {},
            "death_saves": achar.death_saves, "life_state": get_life_state(achar),
            "equipment": achar.equipment or {}, "personality": achar.personality or "",
            "actions": [{"name": w.get("name", "武器"), "type": "melee_attack",
                         "damage_dice": w.get("damage", "1d8"), "attack_bonus": actor_derived.get("attack_bonus", 2)}
                        for w in (achar.equipment or {}).get("weapons", [])],
            **prepared_spell_fields(achar),
        })

    if combat is not None:
        from api.combat._shared import _get_ts
        actor_full['turn_state'] = dict(_get_ts(combat, actor_id))
        if (caster := e if is_enemy else achar) is not None:
            from services.combat_ai_illusion_service import illusion_sources, planned_illusion_triggers
            from services.exploration_disguise_service import subject_disguise
            from services.gameplay_domain import read_gameplay_state
            state = read_gameplay_state(session)
            if disguise := subject_disguise(session, state, caster, combat):
                actor_full['_dismiss_disguise_id'] = disguise.cast_id
            if sources := illusion_sources(session, combat, caster, participants=[*all_characters, *enemies]):
                actor_full['_illusion_sources'] = sources
                if triggers := planned_illusion_triggers(session, combat, caster, [*party, *enemies]):
                    actor_full['_illusion_ready_triggers'] = triggers
        if e:
            from services.combat_ai_ready_control_service import MENU, enemy_control_spell_options
            if options := enemy_control_spell_options(session, combat, e, party, enemies):
                actor_full[MENU] = options
        if achar and is_ai_controlled(session, achar):
            from services.combat_ai_cure_wounds_service import cure_wounds_options
            if options := await cure_wounds_options(db, session, combat, achar, party, enemies):
                actor_full['_cure_wounds_options'] = options
    actor_full['current_plane'] = plane_of(e if is_enemy else achar, session)
    actor_full['scene_plane'] = plane_of(None, session)

    return {
        "is_enemy": is_enemy,
        "actor_derived": actor_derived,
        "actor_hp": actor_hp,
        "enemy_ref": e,
        "ally_ref": achar,
        "player": player,
        "companions_alive": companions_alive,
        "enemies_alive": enemies_alive,
        "all_characters": all_characters,
        "actor_full": actor_full,
    }
