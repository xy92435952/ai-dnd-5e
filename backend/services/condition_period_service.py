"""Private period markers for ordinary condition timers, never wall-clock time."""
from copy import deepcopy

KEY = '_condition_time_bookmarks'


def combat_period(combat, round_number=None):
    return f'combat:{combat.id}:{round_number if round_number is not None else combat.round_number}'


def _bookmarks(target):
    resources = target.get('class_resources', {}) if isinstance(target, dict) else target.class_resources
    return dict((resources or {}).get(KEY) or {})


def remember_period(target, condition, duration, period):
    bookmarks = _bookmarks(target)
    if period and duration is not None:
        bookmarks[condition] = {'duration': deepcopy(duration), 'period': period}
    else:
        bookmarks.pop(condition, None)
    resources = dict((target.get('class_resources') if isinstance(target, dict) else target.class_resources) or {})
    if bookmarks: resources[KEY] = bookmarks
    else: resources.pop(KEY, None)
    if isinstance(target, dict): target['class_resources'] = resources
    else:
        target.class_resources = resources
        if hasattr(target, '_sa_instance_state'):
            from sqlalchemy.orm.attributes import flag_modified
            flag_modified(target, 'class_resources')


def previous_period(target, condition, duration, records):
    from services.combat_concentration_effect_service import _duration_from_sources
    owner = next((row for row in reversed(records) if _duration_from_sources(duration, [row])), None)
    if owner:
        return (owner.get('condition_clock') or {}).get('last_period')
    saved = _bookmarks(target).get(condition) or {}
    return saved.get('period') if saved.get('duration') == duration else None
