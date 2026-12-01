"""2014 daily spell preparation, using the same persistent campaign clock.

SRD 5.1: change the list when finishing a long rest; preparing the new list
takes at least one minute per spell level for each spell. Initial campaign
preparation is a setup opportunity. Legacy saves retain their prepared list and
receive a new opportunity after their next eligible long rest.
"""
from fastapi import HTTPException

from models import GameLog
from services.character_roster import CharacterRoster
from services.dnd_rules import SPELL_PREPARATION_TYPE, _normalize_class
from services.gameplay_domain import read_gameplay_state, write_gameplay_state
from services.spell_reference_service import PREPARED_SPELLS_CONFIRMED
from services.spell_service import spell_service
from services.subclass_spell_service import cleric_domain_choices, prepared_spell_fields
from services.exploration_interval_service import advance_exploration_minutes


def daily_preparation(character):
    return SPELL_PREPARATION_TYPE.get(_normalize_class(getattr(character, "char_class", ""))) in {"prepared", "spellbook"}


def grant_preparation(state, character, source):
    if daily_preparation(character):
        state.rests.preparation_windows[str(character.id)] = source


def preparation_status(session, character):
    daily = daily_preparation(character)
    source = read_gameplay_state(session).rests.preparation_windows.get(str(character.id)) if session else "authoring"
    available = daily and bool(source) and not bool(session and session.combat_active)
    return {"available": available, "source": source if available else None,
            "reason": ("已知法术施法者无需每日备法" if not daily else
                       "战斗中不能更换准备法术" if session and session.combat_active else
                       None if available else "完成一次有效长休后，可在继续冒险前更换准备法术"),
            "minutes_per_spell_level": 1}


def _save_prepared_spells(character, selected):
    character.prepared_spells = selected
    if daily_preparation(character):
        character.class_resources = {
            **(character.class_resources or {}), PREPARED_SPELLS_CONFIRMED: True,
        }


async def apply_preparation(db, session, character, result, *, request_id=None):
    """Stage changes only; the character-command transaction commits the receipt."""
    selected = result["prepared_spells"]
    from services.exploration_activity_service import (activity_for, needs_activity_clock, begin_activity,
        advance_activity, activity_timing, finish_activity)
    activity = activity_for(session, character.id, request_id, 'preparation')
    def invalid_continuation(reason):
        finish_activity(session, activity, reason=reason)
        return {**activity.context['result'], **prepared_spell_fields(character),
                'status': 'interrupted', **activity_timing(session, activity),
                'narration': '备法条件已变化，当前列表保留；已停止本次备法。'}
    from services.spell_reference_service import character_spell_index
    try:
        index = character_spell_index(character)
    except ValueError as exc:
        if activity:
            return invalid_continuation('spell_identity_invalid')
        raise HTTPException(409, str(exc)) from exc
    domain_names = cleric_domain_choices(character.char_class, character.subclass, character.level, index)
    if set(index.choices(selected)) == set(index.choices(character.prepared_spells)) - domain_names:
        if activity:
            return invalid_continuation('prepared_list_changed')
        # A legacy empty list becomes explicit only inside an allowed preparation window.
        if (not selected and preparation_status(session, character)["available"]
                and (character.class_resources or {}).get(PREPARED_SPELLS_CONFIRMED) is not True):
            _save_prepared_spells(character, selected)
        return {**result, **prepared_spell_fields(character),
                "status": "unchanged", "preparation_minutes": 0}
    if not session or not daily_preparation(character):
        if activity:
            return invalid_continuation('preparation_eligibility_changed')
        _save_prepared_spells(character, selected)
        return {**result, **prepared_spell_fields(character), "status": "completed", "preparation_minutes": 0}
    status = preparation_status(session, character)
    if not status["available"] and activity is None:
        raise HTTPException(409, status["reason"])
    timed_selection = selected
    if activity:
        previous = activity.context['result']['prepared_spells']
        previous_choices = index.choices(previous)
        # Keep the fingerprint and time already recorded by a legacy continuation.
        if domain_names.intersection(previous_choices) and (
            [name for name in previous_choices if name not in domain_names] == index.choices(selected)
        ):
            timed_selection = previous
    minutes = 0
    for name in timed_selection:
        spell = spell_service.get(index.canonical(name)) or next((entry for entry in spell_service.get_all()
                                                if str(entry.get("name_en", "")).casefold() == name.casefold()), None)
        if not spell or int(spell.get("level", 0)) < 1:
            raise HTTPException(400, f"法术资料无法确定备法时间：{name}")
        minutes += int(spell["level"])
    from services.long_casting_action_service import stop_casting_for_activity
    await stop_casting_for_activity(db, session, character, activity='prepare_spells')
    party = await CharacterRoster(db, session).party()
    if activity is not None or needs_activity_clock(session, character.id, request_id, 'preparation'):
        activity = begin_activity(session, character, request_id=request_id, kind='preparation',
            rounds=minutes * 10, payload={'selected': timed_selection}, context={'result': result})
        async def valid():
            from services.dnd_rules import get_incapacitating_reasons
            from services.banishment_world_service import present_in_scene
            from services.world_state_service import effective_rest_conditions
            return (not get_incapacitating_reasons(character) and present_in_scene(character, session)
                    and effective_rest_conditions(session).rest_allowed)
        activity = await advance_activity(db, session, activity, valid=valid, resting=True, preparing_spells=True)
        timing = activity_timing(session, activity)
        if activity.phase == 'waiting':
            return {**result, **prepared_spell_fields(character),
                    'status': 'awaiting_spell_completion', 'preparation_minutes': minutes, **timing,
                    'narration': '同伴的施法已到结算时点，备法进度已保存；结算后可继续备法。'}
        if activity.phase != 'interrupted':
            finish_activity(session, activity)
    else:
        timing, _ = await advance_exploration_minutes(db, session, minutes, source_action_id=f'prepare:{character.id}',
            resting=True, preparing_spells=True)
    state = read_gameplay_state(session)
    state.rests.preparation_windows.pop(str(character.id), None)
    if timing["interrupted"]:
        state.rests.preparation_windows.clear()
    else:
        _save_prepared_spells(character, selected)
    write_gameplay_state(session, state)
    from services.progression_service import evaluate_milestones
    evaluate_milestones(session, party)
    db.add(GameLog(session_id=session.id, role="system", log_type="system",
                   content=f"{character.name} 备法{'中断，保留原列表' if timing['interrupted'] else '完成'}，经过 {timing.get('elapsed_seconds', timing['elapsed_minutes'] * 60)} 秒游戏时间。"))
    return {**result, **prepared_spell_fields(character),
            "status": "interrupted" if timing["interrupted"] else "completed",
            "preparation_minutes": minutes,
            **{key: value for key, value in timing.items() if key != "event_ids"}}
