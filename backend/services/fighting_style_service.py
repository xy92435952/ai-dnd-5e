"""Compose distinct fighting styles without losing the first one's effects."""
from services.dnd_data import FIGHTING_STYLES


def style_profile(primary, additional=None):
    styles = list(dict.fromkeys(style for style in (primary, additional) if style in FIGHTING_STYLES))
    effects = {}
    for style in styles:
        effects.update({key: value for key, value in FIGHTING_STYLES[style].items() if key not in {'zh', 'desc'}})
    return {'fighting_styles': styles, 'style_effects': effects,
            'two_weapon_fighting': bool(effects.get('two_weapon_fighting')),
            'melee_damage_bonus': effects.get('melee_damage_bonus', 0)}


def refresh_style_profile(character, derived, additional):
    read = character.get if isinstance(character, dict) else lambda key, default=None: getattr(character, key, default)
    primary = read('fighting_style', derived.get('fighting_style'))
    profile = style_profile(primary, additional)
    old = derived.get('style_effects') or {}
    result = {**derived, **profile}
    # Preserve item/temporary AC and attack bonuses in old saves; only replace
    # the style contribution. Rolled HP and remaining resources never change.
    if 'ranged_attack_bonus' in derived:
        result['ranged_attack_bonus'] += profile['style_effects'].get('ranged_attack_bonus', 0) - old.get('ranged_attack_bonus', 0)
    from services.armor_rules_service import equipped_armor
    if equipped_armor(read('equipment', {})) and 'ac' in derived:
        result['ac'] += profile['style_effects'].get('ac_bonus', 0) - old.get('ac_bonus', 0)
    return result
