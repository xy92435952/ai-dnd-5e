import re


ATTACK_WORDS = ("攻击", "打", "砍", "劈", "刺", "射", "开火", "attack", "strike", "shoot")
MOVE_WORDS = ("移动", "靠近", "冲", "跑", "走到", "接近", "move", "approach", "charge")
RANGED_WORDS = ("弓", "弩", "射", "远程", "火焰箭", "firebolt", "ray", "shoot")
NON_LETHAL_WORDS = ('打晕', '击晕', '非致命', '活捉', '刀背', '手下留情', 'knock out', 'knockout', 'non-lethal', 'nonlethal')
PARLEY_WORDS = ('劝降', '放下武器', '投降', '威吓停手', '说服停火', 'parley', 'surrender')
PROP_NAMES = {
    'brazier': ('火盆', 'brazier'), 'chandelier': ('吊灯', '吊索', 'chandelier'),
    'oil_barrel': ('油桶', '油渍', 'oil barrel'), 'barricade': ('木掩体', '拒马', '路障', 'barricade'),
    'alarm_bell': ('警钟', '钟舌', 'alarm bell'),
}
PROP_VERBS = ('踢', '打', '攻击', '射', '切', '砍', '解', '点燃', '引爆', '烧', '撞', '敲', '破坏', '禁用',
              '塞', '推倒', 'trigger', 'attack', 'shoot', 'ignite', 'sabotage', 'smash')
DIRECTION_NAMES = dict(zip(('东北', '东南', '西南', '西北', '北', '东', '南', '西'),
                           ('ne', 'se', 'sw', 'nw', 'n', 'e', 's', 'w')))


def _parse_prop(text, game_state, player_pos, move_remaining):
    if not any(word in text for word in PROP_VERBS):
        return None
    kind = next((kind for kind, names in PROP_NAMES.items() if any(name in text for name in names)), None)
    props = game_state.get('interactive_props', [])
    named = [prop for prop in props if prop.get('label') and prop['label'].lower() in text]
    if not kind and not named:
        return None
    choices = named or [prop for prop in props if prop['kind'] == kind]
    prop = min(choices, key=lambda item: dist(player_pos, item), default=None)
    kind = prop['kind'] if prop else kind
    ranged = any(word in text for word in RANGED_WORDS)
    if kind == 'alarm_bell' and any(word in text for word in ('破坏', '禁用', '塞', 'sabotage', 'disable')):
        interaction = 'sabotage'
    elif ranged or any(word in text for word in ('攻击', '打碎', '摧毁', '砍', '切断', '击碎', 'attack', 'smash')):
        interaction = 'attack'
    else:
        interaction = 'trigger'
    action = {'type': 'interact_prop', 'prop_id': prop['id'] if prop else '', 'interaction': interaction,
              'is_ranged': interaction == 'attack' and ranged}
    direction = next((code for name, code in DIRECTION_NAMES.items() if f'向{name}' in text or f'往{name}' in text), None)
    if direction:
        action['direction'] = direction
    steps = []
    if prop and player_pos and not action['is_ranged'] and 1 < dist(player_pos, prop) <= move_remaining + 1:
        steps.append({'type': 'move', 'target_pos': {'x': prop['x'], 'y': prop['y']}, 'approach_prop': True})
    return [*steps, action]


def dist(a: dict, b: dict) -> int:
    return max(abs(a.get("x", 0) - b.get("x", 0)), abs(a.get("y", 0) - b.get("y", 0)))


def can_reach_melee_after_move(distance: int, move_remaining: int) -> bool:
    return max(distance - max(move_remaining, 0), 0) <= 1


def living_enemies(game_state: dict) -> list[dict]:
    return [e for e in game_state.get("enemies", []) if e.get("hp_current", 0) > 0]


def enemy_name_matches(text: str, enemy: dict) -> bool:
    name = str(enemy.get("name") or "")
    return bool(name and name in text)


def nearest_enemy(game_state: dict, positions: dict, player_id: str) -> dict | None:
    player_pos = positions.get(str(player_id), {})
    enemies = living_enemies(game_state)
    if not enemies:
        return None
    return min(
        enemies,
        key=lambda e: dist(player_pos, positions.get(str(e.get("id")), {"x": 999, "y": 999})),
    )


def target_enemy_from_text(text: str, game_state: dict, positions: dict, player_id: str) -> dict | None:
    enemies = living_enemies(game_state)
    for enemy in enemies:
        if enemy_name_matches(text, enemy):
            return enemy
    if re.search(r"(最近|身旁|旁边|面前|nearest|closest)", text, re.IGNORECASE):
        return nearest_enemy(game_state, positions, player_id)
    return nearest_enemy(game_state, positions, player_id) if len(enemies) == 1 else None


def parse_local_combat_action(
    player_input: str,
    game_state: dict,
    player_id: str,
    positions: dict,
    move_remaining: int,
) -> dict | None:
    text = (player_input or "").strip()
    lowered = text.lower()
    player_pos = positions.get(str(player_id), {})
    prop_actions = _parse_prop(lowered, game_state, player_pos, move_remaining)
    if prop_actions:
        return {"actions": prop_actions, "narrative_hint": text, "_fallback": False}
    if any(word in lowered for word in PARLEY_WORDS):
        target = target_enemy_from_text(text, game_state, positions, player_id)
        approach = 'intimidate' if any(word in lowered for word in ('威吓', '恐吓', 'intimidat')) else 'persuade'
        return {"actions": [{"type": "parley", "approach": approach,
            "target_id": str(target["id"]) if target else None, "argument": text[:240]}],
            "narrative_hint": text, "_fallback": False}
    non_lethal = any(word in lowered for word in NON_LETHAL_WORDS)
    wants_attack = non_lethal or any(word in lowered or word in text for word in ATTACK_WORDS)
    if not wants_attack:
        return None

    target = target_enemy_from_text(text, game_state, positions, player_id)
    if not target:
        if not non_lethal:
            return None
        ranged = any(word in lowered for word in RANGED_WORDS)
        return {"actions": [{"type": "attack", "is_ranged": ranged, "non_lethal": True}],
                "narrative_hint": text, "_fallback": False}

    target_id = str(target.get("id"))
    target_pos = positions.get(target_id, {})
    distance = dist(player_pos, target_pos) if player_pos and target_pos else 999
    is_ranged = any(word in lowered or word in text for word in RANGED_WORDS)
    wants_move = any(word in lowered or word in text for word in MOVE_WORDS)

    actions = []
    if not is_ranged and distance > 1 and wants_move and move_remaining > 0:
        actions.append({
            "type": "move",
            "target_id": target_id,
            "target_pos": None,
            "reason": "靠近目标",
        })
        if not can_reach_melee_after_move(distance, move_remaining):
            return {
                "actions": actions,
                "narrative_hint": text,
                "_fallback": False,
            }
    actions.append({
        "type": "attack",
        "target_id": target_id,
        "is_ranged": is_ranged,
        **({"non_lethal": True} if non_lethal else {}),
        "reason": "远程攻击" if is_ranged else "近战攻击",
    })
    return {
        "actions": actions,
        "narrative_hint": text,
        "_fallback": False,
    }
