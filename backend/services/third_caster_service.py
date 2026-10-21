"""2014 Eldritch Knight / Arcane Trickster single-class progression."""

THIRD_CASTER_SUBCLASSES = {'Fighter': 'Eldritch Knight', 'Rogue': 'Arcane Trickster'}
THIRD_CASTER_SLOTS = {
    3: (2,), 4: (3,), 7: (4, 2), 10: (4, 3),
    13: (4, 3, 2), 16: (4, 3, 3), 19: (4, 3, 3, 1),
}
THIRD_CASTER_KNOWN = {3: 3, 4: 4, 7: 5, 8: 6, 10: 7, 11: 8, 13: 9, 14: 10, 16: 11, 19: 12, 20: 13}
THIRD_CASTER_SCHOOLS = {'Fighter': ['防护', '塑能'], 'Rogue': ['惑控', '幻术']}
UNRESTRICTED_LEVELS = (3, 8, 14, 20)


def is_third_caster(cls, subclass, level):
    return level >= 3 and str(subclass or '').casefold() == THIRD_CASTER_SUBCLASSES.get(cls, '').casefold() and cls in THIRD_CASTER_SUBCLASSES


def third_caster_slots(level):
    counts = next((THIRD_CASTER_SLOTS[key] for key in sorted(THIRD_CASTER_SLOTS, reverse=True) if level >= key), ())
    return dict(zip(('1st', '2nd', '3rd', '4th'), counts))


def third_caster_cantrips(cls, level):
    if level < 3:
        return 0
    return (3 if cls == 'Rogue' else 2) + int(level >= 10)


def third_caster_known(level):
    return next((THIRD_CASTER_KNOWN[key] for key in sorted(THIRD_CASTER_KNOWN, reverse=True) if level >= key), 0)


def third_caster_unrestricted_count(level):
    return sum(level >= threshold for threshold in UNRESTRICTED_LEVELS)


def spell_list_class(cls, subclass, level):
    return 'Wizard' if is_third_caster(cls, subclass, level) else cls


def third_caster_catalog():
    return {cls: {'subclass': subclass, 'spell_list_class': 'Wizard', 'ability': 'int',
        'schools': schools, 'unrestricted_levels': list(UNRESTRICTED_LEVELS),
        'known_by_level': dict(THIRD_CASTER_KNOWN),
        'cantrips_by_level': {3: third_caster_cantrips(cls, 3), 10: third_caster_cantrips(cls, 10)},
        'slots_by_level': {level: third_caster_slots(level) for level in THIRD_CASTER_SLOTS},
        'required_cantrip': '法师之手' if cls == 'Rogue' else None}
        for cls, subclass in THIRD_CASTER_SUBCLASSES.items()
        for schools in [THIRD_CASTER_SCHOOLS[cls]]}
