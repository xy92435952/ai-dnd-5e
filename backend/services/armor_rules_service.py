"""Equipment state shared by AC calculation and spells requiring no armor."""


def equipped_armor(equipment):
    armor = (equipment or {}).get('armor') or []
    entries = armor if isinstance(armor, list) else [armor]
    # Historical starter equipment did not include an equipped flag.
    return next((item for item in entries if item and
                 (not isinstance(item, dict) or item.get('equipped', True))), None)


def equipped_shield(equipment):
    shield = (equipment or {}).get('shield')
    return bool(shield and (not isinstance(shield, dict) or shield.get('equipped')))
