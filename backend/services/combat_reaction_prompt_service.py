"""Pure incoming-attack reaction choices shared by live prompts and saved snapshots."""
from services.combat_resistance_service import resolve_incoming_damage, resolve_incoming_damage_details
from services.combat_action_rules_service import can_take_reaction
from services.dnd_rules import _normalize_class
from services.combat_reaction_service import (
    absorb_elements_damage_choices, get_cutting_words_die,
    absorb_elements_resources, available_shield_slots, available_shield_feat,
    calculate_shield_prevention, calculate_uncanny_dodge_prevention,
)

def _absorb_effect(damage_type, level, before, after, *, mixed_total=False):
    damage_name = {'acid': '强酸', 'cold': '寒冷', 'fire': '火焰',
                   'lightning': '闪电', 'thunder': '雷鸣'}[damage_type]
    damage_label = '本次伤害合计' if mixed_total else f'本次{damage_name}伤害'
    return (f'{damage_label} {before} → {after}；{damage_name}抗性持续到你的下回合开始；'
            f'下回合首次近战命中附加 {level}d6 {damage_name}伤害')


def _actor_snapshot_for_attack_reaction(player, pending_reaction: dict):
    if not pending_reaction or pending_reaction.get("trigger") not in {"incoming_attack", "magic_missile"}:
        return player
    hp_before = pending_reaction.get("target_hp_before_damage")
    if not isinstance(hp_before, int):
        hp_before = getattr(player, "hp_current", 0)
    from services.combat_concentration_effect_service import _source_map
    return {
        "hp_current": hp_before,
        "death_saves": None,
        # Private eligibility input: an on-hit prohibition needs its actual
        # saved source, while HP/incapacitation still use the pre-injury facts.
        "condition_sources": _source_map(player),
        "conditions": pending_reaction.get(
            "target_conditions_before_damage",
            getattr(player, "conditions", None) or [],
        ),
    }


def build_reaction_prompt(
    player_check,
    player_ts: dict,
    target_id,
    actor_name: str,
    actor_id: str,
    total_damage: int,
    result_obj,
    *, combat=None, session=None, component_others=(), include_empty=False,
):
    """Build the reaction prompt shown when the player is targeted."""
    if not player_check:
        return False, False, None

    if str(target_id) != str(player_check.id):
        return False, False, None

    if player_ts.get("reaction_used"):
        return True, False, None
    pending_reaction = player_ts.get("pending_attack_reaction") or {}
    missile = pending_reaction.get('trigger') == 'magic_missile'
    if not can_take_reaction(_actor_snapshot_for_attack_reaction(player_check, pending_reaction)):
        return True, False, None

    p_derived_r = player_check.derived or {}
    p_cls = _normalize_class(player_check.char_class)
    p_level = player_check.level or 1
    known_spells = set(player_check.known_spells or []) | set(player_check.prepared_spells or [])
    p_slots = dict(player_check.spell_slots or {})
    event = (pending_reaction.get('events') or [{}])[0]
    # Temporary movement AC and cover belong to the captured attack, even
    # after the request-local movement window has closed for a player choice.
    incoming_ac = event.get('target_ac')
    if incoming_ac is None:
        incoming_ac = (result_obj.attack_roll if result_obj else {}).get('target_ac')
    if incoming_ac is None:
        incoming_ac = p_derived_r.get('ac', 10)
    available_reactions = []
    from services.combat_parry_service import parry_option
    parry = parry_option(player_check, pending_reaction)
    if parry:
        available_reactions.append(parry)

    shield_slots = available_shield_slots(player_check)
    shield_feat = available_shield_feat(player_check)
    if shield_slots or shield_feat:
        shield_preview = calculate_shield_prevention(pending_reaction)
        shield_effect = {
            "type": "shield",
            "effect": "+5 AC（持续到你的下个回合开始）",
            "resulting_ac": incoming_ac + (0 if 'shield_spell' in pending_reaction.get('target_conditions_before_damage', []) else 5),
            "damage_prevented": shield_preview["damage_prevented"],
            "blocked_attacks": shield_preview["blocked_attacks"],
        }
        available_reactions.extend({
            **shield_effect,
            "id": "shield",
            "name": f"护盾术 · {shield_level}环",
            "cost": f"反应 + {shield_level}环法术位（剩余{p_slots[shield_key]}）",
            "slot_level": shield_key,
            "spell_slot_level": shield_level,
            "slots_remaining": p_slots[shield_key],
        } for shield_key, shield_level in shield_slots)
        if shield_feat:
            uses = shield_feat['uses_remaining']
            source = shield_feat['resource_source']
            available_reactions.append({
                **shield_effect,
                'id': 'shield_magic_initiate',
                'name': '护盾术 · 魔法学徒',
                'shield_source': source,
                'resource_source': source,
                'uses_remaining': uses,
                'cost': f'反应 + 魔法学徒次数（剩余{uses}，长休恢复）',
            })

    absorb_previews = absorb_elements_damage_choices(pending_reaction, player_check)
    absorb_sources = absorb_elements_resources(player_check) if absorb_previews else []
    for absorb_preview in absorb_previews:
        for resource in absorb_sources:
            slot_level = resource['spell_slot_level']
            source = resource.get('absorb_elements_source')
            available_reactions.append({
                **resource,
                "id": "absorb_elements",
                "name": '吸收元素 · 魔法学徒' if source else f"吸收元素 · {slot_level}环",
                "type": "absorb_elements",
                "cost": (f"反应 + 魔法学徒次数（剩余{resource['uses_remaining']}，长休恢复）" if source
                    else f"反应 + {slot_level}环法术位（剩余{resource['slots_remaining']}）"),
                "slot_level_number": slot_level,
                "effect": _absorb_effect(absorb_preview['damage_type'], slot_level,
                    absorb_preview['original_damage'], absorb_preview['reduced_damage']),
                "damage_type": absorb_preview["damage_type"],
                "absorb_elements_damage_type": absorb_preview["damage_type"],
                "damage_prevented": absorb_preview["damage_prevented"],
                "reduced_damage": absorb_preview["reduced_damage"],
                "extra_damage_dice": f"{slot_level}d6",
            })

    if p_cls == "Rogue" and p_level >= 5:
        dodge_preview = calculate_uncanny_dodge_prevention(pending_reaction)
        available_reactions.append({
            "id": "uncanny_dodge",
            "name": "Uncanny Dodge",
            "type": "uncanny_dodge",
            "cost": "reaction",
            "effect": f"将此次攻击的伤害减半（{dodge_preview['original_damage']} → {dodge_preview['reduced_damage']}）",
            "reduced_damage": dodge_preview["reduced_damage"],
            "damage_prevented": dodge_preview["damage_prevented"],
        })

    cutting_die = get_cutting_words_die(player_check)
    if cutting_die:
        attack_total = result_obj.attack_roll.get("attack_total", 0) if result_obj else 0
        incoming_damage = int(pending_reaction.get('damage_roll_before',
            (pending_reaction or {}).get("incoming_damage") or total_damage or 0))
        available_reactions.append({
            "id": "cutting_words",
            "name": "Cutting Words",
            "type": "cutting_words",
            "cost": f"reaction + Bardic Inspiration {cutting_die}",
            "die": cutting_die,
            "effect": (
                f"Roll {cutting_die} and subtract it from the attack "
                f"({attack_total} vs AC{p_derived_r.get('ac', 10)})."
            ),
        })
        if incoming_damage > 0:
            available_reactions.append({
                "id": "cutting_words_damage",
                "name": "Cutting Words: Damage",
                "type": "cutting_words_damage",
                "cost": f"reaction + Bardic Inspiration {cutting_die}",
                "die": cutting_die,
                "damage_roll_before": incoming_damage,
                "effect": (
                    f"Roll {cutting_die} and subtract it from the damage "
                    f"roll ({incoming_damage} damage)."
                ),
            })

    from services.hellish_rebuke_service import knows_rebuke, rebuke_slots, infernal_rebuke_available
    if can_take_reaction(player_check) and knows_rebuke(player_check):
        available_reactions.extend({
            "id": "hellish_rebuke",
            "name": f"地狱斥责（{level}环）",
            "type": "hellish_rebuke",
            "cost": f"反应 + {level}环法术位",
            "slot_level": key,
            "spell_slot_level": level,
            "slots_remaining": p_slots[key],
            "effect": f"对攻击者造成 {level + 1}d10 火焰伤害（敏捷豁免成功减半）",
            "damage_dice": f"{level + 1}d10",
        } for key, level in rebuke_slots(player_check))
    if can_take_reaction(player_check) and infernal_rebuke_available(player_check):
        available_reactions.append({'id': 'hellish_rebuke', 'type': 'hellish_rebuke',
            'name': '地狱斥责（地狱传承·二环）', 'rebuke_source': 'infernal_legacy',
            'spell_slot_level': 2, 'uses_remaining': 1, 'damage_dice': '3d10',
            'cost': '反应 + 种族次数（长休恢复，不消耗法术位）',
            'effect': '使用魅力：对攻击者造成3d10火焰伤害，敏捷豁免成功减半'})

    stage = pending_reaction.get("resolution_stage")
    if stage == "before_hit_confirmation":
        available_reactions = [item for item in available_reactions if item['type'] == 'shield']
        for item in available_reactions:
            item['effect'] += '；' + ('抵消本次魔法飞弹的全部伤害' if missile else
                '可挡下本次攻击' if item['blocked_attacks'] else '本次攻击仍会命中')
    elif stage == "before_damage":
        available_reactions = [item for item in available_reactions if item["type"] != "hellish_rebuke"]
        if pending_reaction.get('confusion_damage'):
            available_reactions = [item for item in available_reactions if item['type'] == 'absorb_elements']
        elif pending_reaction.get('hit_confirmed'):
            available_reactions = [item for item in available_reactions if item['type'] not in {'shield', 'cutting_words'}]
    elif stage == "after_damage":
        available_reactions = [item for item in available_reactions if item["type"] == "hellish_rebuke"]

    if pending_reaction.get('is_attack') is False and stage == 'before_damage':
        # Fixed retaliation is damage, not a new attack or a damage roll.
        allowed = {'absorb_elements'}
        if pending_reaction.get('damage_rolled') and not pending_reaction.get('area_shared_cutting_words_complete'):
            allowed.add('cutting_words_damage')
        available_reactions = [item for item in available_reactions if item['type'] in allowed]

    if (getattr(player_check,'class_resources',None) or {}).get('wild_shape_active') and (getattr(player_check,'level',1) or 1) < 18:
        available_reactions = [item for item in available_reactions if item['type'] not in {'shield', 'absorb_elements', 'hellish_rebuke', 'counterspell', 'feather_fall'}]

    from services.combat_reaction_spell_timing_service import SPELL_REACTIONS, reaction_spell_error
    if reaction_spell_error(combat, player_check.id, player_ts):
        available_reactions = [item for item in available_reactions if item['type'] not in SPELL_REACTIONS]

    from services.combat_reaction_component_service import (
        reaction_component_error, subtle_reaction_error, subtle_reaction_option,
    )
    reactions = available_reactions
    available_reactions = [item for item in reactions
        if not reaction_component_error(player_check, item['type'], others=component_others)]
    for kind in ('shield', 'absorb_elements', 'hellish_rebuke'):
        if not any(item['type'] == kind for item in reactions):
            continue
        if not subtle_reaction_error(session, player_check, kind):
            available_reactions.extend(subtle_reaction_option(item) for item in reactions if item['type'] == kind)

    if not available_reactions and not include_empty:
        return True, False, None

    damage_without_reaction = total_damage
    origin_components = []
    if pending_reaction.get("damage_basis") == "raw_v1" and stage != 'before_hit_confirmation':
        preview = resolve_incoming_damage_details(player_check, pending_reaction)
        damage_without_reaction = preview['damage']
        origin_components = [part for part in preview['components'] if part.get('unverified_origin_damage')]
        for reaction in available_reactions:
            if reaction["type"] not in {"shield", "uncanny_dodge", "absorb_elements"}:
                continue
            if reaction["type"] == "absorb_elements":
                preview = next(item for item in absorb_previews if item['damage_type'] == reaction['damage_type'])
                prevention = preview['damage_prevented'] if preview['affected_attack_index'] == 0 else 0
                after = damage_without_reaction - prevention
            else:
                after = resolve_incoming_damage(player_check, pending_reaction,
                    reaction_type=reaction["type"],
                    damage_prevented=reaction.get("damage_prevented", 0),
                    hit_blocked=bool(reaction.get("blocked_attacks")))
            reaction["damage_after_reaction"] = after
            reaction["damage_prevented"] = max(0, damage_without_reaction - after)
            if reaction["type"] == "absorb_elements":
                reaction["effect"] = _absorb_effect(reaction['damage_type'],
                    reaction['slot_level_number'], damage_without_reaction, after, mixed_total=True)

    from services.spell_casting_state_service import spell_casting_block_reason
    return True, bool(available_reactions), {
        'spell_casting_block_reason': spell_casting_block_reason(player_check),
        **({'trigger': 'magic_missile', 'spell_name': pending_reaction.get('spell_name')} if missile else {}),
        "is_attack": pending_reaction.get('is_attack', True),
        "damage_source": pending_reaction.get('damage_source'),
        **({key: pending_reaction[key] for key in ('spell_name', 'ray_progress') if key in pending_reaction}
            if pending_reaction.get('damage_source') == 'spell' else {}),
        "pending_reaction_id": pending_reaction.get("pending_reaction_id"),
        "resolution_stage": stage,
        "can_react": True,
        "reaction_used": player_ts.get("reaction_used", False),
        **({} if missile else {"attack_roll": result_obj.attack_roll.get("attack_total", 0) if result_obj else 0,
            "player_ac": incoming_ac}),
        "incoming_damage": total_damage,
        "damage_basis": pending_reaction.get("damage_basis"),
        "damage_without_reaction": damage_without_reaction,
        **({'damage_resolution_components': origin_components} if origin_components else {}),
        "target_hp_before_damage": pending_reaction.get("target_hp_before_damage"),
        "target_hp_after_damage": (pending_reaction.get("events") or [{}])[-1].get("hp_after"),
        "target_temporary_hp_before_damage": pending_reaction.get("target_temporary_hp_before_damage"),
        "target_wild_shape_hp_before_damage": pending_reaction.get("target_wild_shape_hp_before_damage"),
        "attacker_name": actor_name,
        "attacker_id": actor_id,
        "reactor_character_id": str(player_check.id),
        "target_id": actor_id,
        "spell_slots": p_slots,
        "available_reactions": available_reactions,
        "options": [
            {
                "type": reaction["type"],
                **({"spell_slot_level": reaction["spell_slot_level"]} if reaction.get("spell_slot_level") else {}),
                **({key: reaction[key] for key in ('id', 'shield_source', 'resource_source')}
                    if reaction.get('shield_source') else {}),
                **({'rebuke_source': reaction['rebuke_source']} if reaction.get('rebuke_source') else {}),
                **({key: reaction[key] for key in ('absorb_elements_source', 'resource_source', 'uses_remaining', 'cost')}
                    if reaction.get('absorb_elements_source') else {}),
                **({'absorb_elements_damage_type': reaction['absorb_elements_damage_type']}
                    if reaction['type'] == 'absorb_elements' else {}),
                **({'metamagic': reaction['metamagic'], 'cost': reaction['cost']}
                    if reaction.get('metamagic') else {}),
                "target_id": actor_id,
                "character_id": str(player_check.id),
                "label": (reaction['name'] if reaction['type'] == 'absorb_elements'
                    else f"{reaction['name']} - {reaction.get('effect', '')}".strip(" -")),
            }
            for reaction in available_reactions
        ],
    }

