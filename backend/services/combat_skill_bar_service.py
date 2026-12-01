from typing import Any

from services.combat_two_weapon_service import get_two_weapon_fighting_error
from services.dnd_rules import _normalize_class
from services.combat_reaction_service import available_shield_feat, available_shield_slots


def build_skill_bar(player: Any) -> list[dict[str, Any]]:
    """
    根据玩家职业 / 等级 / 法术位 / 资源生成 10 个数字快捷键与额外操作入口。
    key 1-9+0 对应位置 0-9。
    """
    derived = player.derived or {}
    cls = _normalize_class(player.char_class or "")
    level = player.level or 1
    slots = player.spell_slots or {}
    has_slot_1 = slots.get("1st", 0) > 0
    resources = {
        **(derived.get("class_resources", {}) or {}),
        **(getattr(player, "class_resources", None) or {}),
    }
    conditions = {str(condition).lower() for condition in (getattr(player, "conditions", None) or [])}
    offhand_error = get_two_weapon_fighting_error(player)

    bar: list[dict[str, Any]] = []
    help_action = {
        "k": "help", "label": "协助", "glyph": "☉",
        "cost": "动作", "key": "6", "kind": "action", "available": True,
    }

    bar.append({
        "k": "atk", "label": "普通攻击", "glyph": "⚔", "cost": "动作",
        "key": "1", "kind": "attack", "available": True,
    })

    if cls == "Paladin":
        bar.append({
            "k": "smite", "label": "神圣斩击", "glyph": "✦",
            "cost": "附赠·1环", "key": "2", "kind": "spell",
            "available": has_slot_1,
            "reason": None if has_slot_1 else "需要 1 环法术位",
            "dmg_hint": "+2d8 光耀",
        })
    elif cls == "Rogue":
        bar.append({
            "k": "sneak", "label": "偷袭", "glyph": "✧",
            "cost": "被动", "key": "2", "kind": "attack",
            "available": True,
            "dmg_hint": f"+{(level + 1) // 2}d6（优势或盟友相邻）",
        })
    elif cls == "Fighter":
        from services.class_resource_rules import remaining_uses, get_action_surge_uses
        actual_resources = getattr(player, 'class_resources', None) or {}
        surge_resources = actual_resources if 'action_surge_used' in actual_resources or 'action_surge_remaining' in actual_resources else resources
        action_surge_left = remaining_uses(surge_resources, 'action_surge_remaining', 'action_surge_used', get_action_surge_uses(level))
        bar.append({
            "k": "action_surge", "label": "行动激发", "glyph": "⚡",
            "cost": "免费", "key": "2", "kind": "free",
            "available": level >= 2 and action_surge_left > 0,
            "reason": "战士 2 级解锁" if level < 2 else None if action_surge_left > 0 else "次数已用完，短休或长休后恢复",
            "dmg_hint": f'剩余 {action_surge_left} 次；每回合一次，可在动作前、中、后启用',
        })
    elif cls == "Barbarian":
        rage_left = resources.get("rage_remaining", 2)
        bar.append({
            "k": "rage", "label": "狂暴", "glyph": "☠",
            "cost": "附赠", "key": "2", "kind": "bonus",
            "available": rage_left > 0,
            "reason": None if rage_left > 0 else "本长休已用完",
        })
    elif cls == "Wizard":
        bar.append({
            "k": "firebolt", "label": "火焰射线", "glyph": "✴",
            "cost": "动作（戏法）", "key": "2", "kind": "spell",
            "available": True,
            "dmg_hint": "1d10 火焰",
        })
    elif cls == "Cleric":
        bar.append({
            "k": "sacred_flame", "label": "神焰", "glyph": "✶",
            "cost": "动作（戏法）", "key": "2", "kind": "spell",
            "available": True,
            "dmg_hint": "1d8 光耀",
        })
    elif cls == "Monk":
        ki_left = resources.get("ki_remaining", 0)
        bar.append({
            "k": "ki_flurry", "label": "连击飞拳", "glyph": "✥",
            "cost": "附赠·1气", "key": "2", "kind": "bonus",
            "available": ki_left > 0,
            "reason": None if ki_left > 0 else "需要 1 气",
        })
    else:
        bar.append({
            "k": "off_attack", "label": "副手攻击", "glyph": "⚔",
            "cost": "附赠", "key": "2", "kind": "bonus",
            "available": offhand_error is None,
            "reason": offhand_error,
        })

    bar.append({
        "k": "shove", "label": "猛力推撞", "glyph": "↦",
        "cost": "动作", "key": "3", "kind": "attack", "available": True,
    })

    if cls in ("Cleric", "Paladin", "Bard", "Druid"):
        bar.append({
            "k": "bless", "label": "祝福", "glyph": "✧",
            "cost": "动作·1环", "key": "4", "kind": "spell",
            "available": has_slot_1,
            "reason": None if has_slot_1 else "需要 1 环法术位",
        })
    elif cls == "Wizard":
        shield_feat = available_shield_feat(player)
        shield_cost = "法术位或魔法学徒次数" if shield_feat else "1环及以上法术位"
        bar.append({
            "k": "shield", "label": "护盾术", "glyph": "✡",
            "cost": f"反应·{shield_cost}", "key": "4", "kind": "spell",
            "available": False,
            "reason": "受到攻击命中或被魔法飞弹选中时，可选择可用施法来源。"
                if shield_feat or available_shield_slots(player)
                else "需要准备护盾术并有可用法术位，或有可用的魔法学徒次数。",
        })
    elif cls == "Monk" and level >= 2:
        ki_left = resources.get("ki_remaining", 0)
        bar.append({
            "k": "ki_patient_defense", "label": "Patient Defense", "glyph": "PD",
            "cost": "bonus/1 ki", "key": "4", "kind": "bonus",
            "available": ki_left > 0,
            "reason": None if ki_left > 0 else "Requires 1 ki",
        })
    else:
        bar.append({
            "k": "dodge", "label": "闪避", "glyph": "⊙",
            "cost": "动作", "key": "4", "kind": "action", "available": True,
        })

    if cls == "Paladin":
        lay_left = _lay_on_hands_remaining(resources, level)
        bar.append({
            "k": "lay", "label": "治疗魔掌", "glyph": "☩",
            "cost": "动作", "key": "5", "kind": "action",
            "available": lay_left > 0,
            "reason": None if lay_left > 0 else "已用完本日",
            "dmg_hint": f"剩余 {lay_left} HP",
        })
    elif cls in ("Cleric", "Druid", "Bard"):
        bar.append({
            "k": "heal", "label": "治疗伤口", "glyph": "✚",
            "cost": "动作·1环", "key": "5", "kind": "spell",
            "available": has_slot_1,
            "reason": None if has_slot_1 else "需要 1 环法术位",
            "dmg_hint": "1d8 + 施法能力",
        })
    elif cls == "Fighter":
        second_wind_left = 0 if resources.get("second_wind_used") else resources.get("second_wind_remaining", 1)
        bar.append({
            "k": "second_wind", "label": "再接再厉", "glyph": "✚",
            "cost": "附赠", "key": "5", "kind": "bonus",
            "available": second_wind_left > 0,
            "reason": None if second_wind_left > 0 else "本短休已用完",
            "dmg_hint": "1d10 + 等级",
        })
    else:
        bar.append({
            "k": "pot", "label": "治疗药剂", "glyph": "⚱",
            "cost": "动作", "key": "5", "kind": "item", "available": True,
            "dmg_hint": "2d4 + 2",
        })

    if cls == "Paladin" and level >= 3:
        bar.append({
            "k": "divine_sense", "label": "神性感知", "glyph": "◉",
            "cost": "动作", "key": "6", "kind": "action", "available": True,
        })
        lay_left = _lay_on_hands_remaining(resources, level)
        if lay_left >= 5 and "poisoned" in conditions:
            bar[-1] = {
                "k": "lay_on_hands_cure_poison", "label": "Cure Poison", "glyph": "LP",
                "cost": "action/5 pool", "key": "6", "kind": "action", "available": True,
            }
        elif lay_left >= 5 and ("disease" in conditions or "diseased" in conditions):
            bar[-1] = {
                "k": "lay_on_hands_cure_disease", "label": "Cure Disease", "glyph": "LD",
                "cost": "action/5 pool", "key": "6", "kind": "action", "available": True,
            }
    elif cls == "Rogue" and level >= 2:
        bar.append({
            "k": "cunning_action_hide", "label": "狡诈隐匿", "glyph": "⊿",
            "cost": "附赠", "key": "6", "kind": "bonus", "available": True,
        })
    elif cls == "Bard":
        inspiration_left = resources.get("bardic_inspiration_remaining", 0)
        bar.append({
            "k": "bardic_inspiration", "label": "Bardic Inspiration", "glyph": "BI",
            "cost": "bonus", "key": "6", "kind": "bonus",
            "available": inspiration_left > 0,
            "reason": None if inspiration_left > 0 else "No uses remaining",
            "requires_target": True,
            "target_type": "ally",
        })
    elif cls == "Wizard" and level >= 2:
        bar.append({
            "k": "portent", "label": "预言之兆", "glyph": "☄",
            "cost": "免费", "key": "6", "kind": "bonus",
            "available": bool(resources.get("portent_dice", [])),
        })
    else:
        bar.append(help_action)

    if cls == "Monk" and level >= 2:
        ki_left = resources.get("ki_remaining", 0)
        bar.append({
            "k": "ki_step_of_the_wind_dash", "label": "Step Dash", "glyph": "SD",
            "cost": "bonus/1 ki", "key": "7", "kind": "bonus",
            "available": ki_left > 0,
            "reason": None if ki_left > 0 else "Requires 1 ki",
        })
        bar.append({
            "k": "ki_step_of_the_wind_disengage", "label": "Step Disengage", "glyph": "SW",
            "cost": "bonus/1 ki", "key": "8", "kind": "bonus",
            "available": ki_left > 0,
            "reason": None if ki_left > 0 else "Requires 1 ki",
        })
    elif cls == "Rogue" and level >= 2:
        bar.append({
            "k": "cunning_action_dash", "label": "狡诈冲刺", "glyph": "»",
            "cost": "附赠", "key": "7", "kind": "move", "available": True,
        })
        bar.append({
            "k": "cunning_action_disengage", "label": "狡诈脱离", "glyph": "↶",
            "cost": "附赠", "key": "8", "kind": "move", "available": True,
        })
    else:
        bar.append({
            "k": "dash", "label": "冲刺", "glyph": "»",
            "cost": "动作", "key": "7", "kind": "move", "available": True,
        })
        bar.append({
            "k": "disg", "label": "脱离接战", "glyph": "↶",
            "cost": "动作", "key": "8", "kind": "move", "available": True,
        })
    bar.append({
        "k": "grapple", "label": "擒抱", "glyph": "⛓",
        "cost": "动作", "key": "9", "kind": "attack", "available": True,
    })
    if "grappled" in conditions:
        bar.append({
            "k": "grapple_escape", "label": "脱困", "glyph": "↺",
            "cost": "动作", "key": "0", "kind": "action", "available": True,
            "reason": None,
            "requires_target": False,
            "target_type": "none",
        })
    else:
        bar.append({
            "k": "pot_heal", "label": "治疗药剂", "glyph": "⚱",
            "cost": "动作", "key": "0", "kind": "item", "available": True,
        })

    if cls == 'Druid' and level >= 2:
        from services.wild_shape_service import form_options
        active = resources.get('wild_shape_active')
        bonus = bool(active or derived.get('subclass_effects',{}).get('combat_wild_shape'))
        remaining = resources.get('wild_shape_remaining',2)
        bar[5] = {'k':'wild_shape_end' if active else 'wild_shape','label':'恢复原形' if active else '野性变身',
            'glyph':'♧','cost':'附赠' if bonus else '动作','key':'6','kind':'bonus' if bonus else 'action',
            'available':bool(active or remaining>0),'reason':None if active or remaining>0 else '次数耗尽，休息后恢复',
            'form_choices':[] if active else form_options(player), 'dmg_hint':f'剩余 {remaining} 次'}
        if active:
            bar[0] = {**bar[0],'label':'天生武器攻击'}
            for i,item in enumerate(bar):
                if item['kind']=='spell' or item['kind']=='item':
                    bar[i]={**item,'available':False,'reason':'野性变身中请先恢复原形'}
    rescue = resources.get('rescue_target')
    bar=bar[:10]
    if not any(action['k'] == 'help' for action in bar):
        bar.append({**help_action, 'key': ''})
    bar.append({'k':'release_rescue' if rescue else 'rescue_drag','label':'放下同伴' if rescue else '救援拖拽',
        'glyph':'援','key':'','kind':'free' if rescue else 'action','cost':'免费' if rescue else '动作',
        'available':not bool(resources.get('wild_shape_active')),'requires_target':not bool(rescue),
        'target_type':'ally' if not rescue else 'none','allows_downed_target':True,
        'desc':('免费放下同伴，停止拖拽。同伴留在当前格，生命值和稳定状态不变。' if rescue else
            '自订简化规则：一个动作和一只空手扶住同等或更小体型的倒地同伴，基础移动代价翻倍；不自动稳定或治疗。两人到撤离区且伤者稳定后才算安全撤离。')})
    from services.dnd_rules import get_effective_derived
    if get_effective_derived(player).get('subclass_effects', {}).get('war_magic'):
        bar.append({'k': 'war_magic', 'label': '战争魔法攻击', 'glyph': '⚔', 'cost': '附赠',
            'key': '', 'kind': 'bonus', 'available': True, 'requires_target': True, 'target_type': 'enemy',
            'desc': '用动作施放戏法后，附赠动作进行一次武器攻击；18级后动作法术也可触发。'})
    if get_effective_derived(player).get('subclass_effects', {}).get('arcane_charge'):
        bar.append({'k': 'arcane_charge', 'label': '奥能冲锋', 'glyph': '✦', 'cost': '免费',
            'key': '', 'kind': 'free', 'available': True, 'requires_target': False, 'requires_destination': True,
            'desc': '动作如潮所在回合，可在额外动作之前或之后瞬移一次，落点须为30尺内可见空格。不消耗移动力，不触发借机攻击。'})
    if get_effective_derived(player).get('subclass_effects', {}).get('weapon_bond'):
        bonds = (player.class_resources or {}).get('weapon_bonds', [])
        if bonds:
            bar.append({'k': 'weapon_recall', 'label': '召回绑定武器', 'glyph': '✧', 'cost': '附赠',
                'key': '', 'kind': 'bonus', 'available': True, 'requires_target': False,
                'weapon_choices': [{'value': b['weapon_id'], 'label': b['name']} for b in bonds],
                'desc': '以附赠动作将一把绑定武器召回空手。同一位面内不限距离；每次仅召回一把。'})
    from services.spell_reference_service import character_spell_names
    from services.character_feat_service import magic_initiate_learning
    from services.eldritch_invocation_service import has_mask_of_many_faces
    has_spells = bool(character_spell_names(player, ('known_spells', 'prepared_spells', 'cantrips'))
                      or magic_initiate_learning(getattr(player, 'feats', None) or [])
                      or has_mask_of_many_faces(player))
    has_spell_slots = any((value or 0) > 0 for value in [*slots.values(), *(derived.get('spell_slots_max') or {}).values()])
    if has_spells or has_spell_slots:
        shaped = bool(resources.get('wild_shape_active'))
        bar.append({'k': 'spell', 'label': '法术书', 'glyph': '✦', 'key': '',
            'kind': 'spell', 'cost': '选择法术', 'available': not shaped, 'requires_target': False,
            'reason': '野性变身中请先恢复原形' if shaped else None,
            'desc': '查看已准备法术与戏法，选择目标和施法环级。打开法术书不消耗动作，确认施法时按所选法术结算。'})
    from services.spell_casting_state_service import spell_casting_block_reason
    if casting_reason := spell_casting_block_reason(player):
        for item in bar:
            # Opening the spellbook is read-only; 2014 Divine Smite is not a
            # spell despite the legacy HUD's shared presentation kind.
            if item['k'] in {'firebolt', 'sacred_flame', 'bless', 'heal', 'shield'}:
                item.update(available=False, reason=casting_reason)
    return bar


def _lay_on_hands_remaining(resources: dict[str, Any], level: int) -> int:
    return resources.get("lay_on_hands_remaining", resources.get("lay_on_hands_pool", level * 5))
