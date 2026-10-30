"""Build a fresh upgrade intent for fixtures testing progression choices.

Receipt/retry tests supply their own explicit request_id and expected_level;
this helper preserves those values rather than substituting the current level.
"""
from uuid import uuid4


def level_up_intent(character, choices):
    return {'request_id': str(uuid4()), 'expected_level': character.level, **choices}
