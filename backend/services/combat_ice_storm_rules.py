"""Project choices for enabling the structured Ice Storm executor."""

# User decisions 17/18: reduce bludgeoning first, then cold; preserve remaining
# hail after combat until the existing six-second world clock advances.
ICE_STORM_CUTTING_WORDS_ORDER = 'bludgeoning'
ICE_STORM_POST_COMBAT_POLICY = 'world_clock'


def ice_storm_area_enabled():
    return (ICE_STORM_CUTTING_WORDS_ORDER in {'bludgeoning', 'cold'}
        and ICE_STORM_POST_COMBAT_POLICY in {'world_clock', 'combat_end'})
