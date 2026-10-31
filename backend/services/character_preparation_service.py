"""2014 daily spell preparation, using the same persistent campaign clock.

SRD 5.1: change the list when finishing a long rest; preparing the new list
takes at least one minute per spell level for each spell. Initial campaign
preparation is a setup opportunity. Legacy saves retain their prepared list and
receive a new opportunity after their next eligible long rest.
"""
from fastapi import HTTPException

from models import GameLog
from services.character_rest_service import advance_character_time_in_session
from services.character_roster import CharacterRoster
from services.dnd_rules import SPELL_PREPARATION_TYPE, _normalize_class
from services.gameplay_domain import read_gameplay_state, write_gameplay_state
from services.spell_service import spell_service
from services.world_state_service import advance_world_time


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


async def apply_preparation(db, session, character, result):
    """Stage changes only; the character-command transaction commits the receipt."""
    selected = result["prepared_spells"]
    from services.spell_reference_service import character_spell_index
    try:
        index = character_spell_index(character)
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc
    if set(index.choices(selected)) == set(index.choices(character.prepared_spells)):
        return {**result, 'prepared_spells': list(character.prepared_spells or []),
                "status": "unchanged", "preparation_minutes": 0}
    if not session or not daily_preparation(character):
        character.prepared_spells = selected
        return {**result, "status": "completed", "preparation_minutes": 0}
    status = preparation_status(session, character)
    if not status["available"]:
        raise HTTPException(409, status["reason"])
    minutes = 0
    for name in selected:
        spell = spell_service.get(index.canonical(name)) or next((entry for entry in spell_service.get_all()
                                                if str(entry.get("name_en", "")).casefold() == name.casefold()), None)
        if not spell or int(spell.get("level", 0)) < 1:
            raise HTTPException(400, f"法术资料无法确定备法时间：{name}")
        minutes += int(spell["level"])
    from services.long_casting_action_service import stop_casting_for_activity
    await stop_casting_for_activity(db, session, character, activity='prepare_spells')
    timing = advance_world_time(session, minutes, source_action_id=f"prepare:{character.id}",
                                resting=True, preparing_spells=True)
    party = await CharacterRoster(db, session).party()
    from services.stoneskin_service import advance_encounter_stoneskin_time
    await advance_encounter_stoneskin_time(db, session, elapsed_rounds=timing['elapsed_minutes'] * 10)
    for member in party:
        await advance_character_time_in_session(db, session, member, timing["elapsed_minutes"])
    state = read_gameplay_state(session)
    state.rests.preparation_windows.pop(str(character.id), None)
    if timing["interrupted"]:
        state.rests.preparation_windows.clear()
    else:
        character.prepared_spells = selected
    write_gameplay_state(session, state)
    from services.progression_service import evaluate_milestones
    evaluate_milestones(session, party)
    db.add(GameLog(session_id=session.id, role="system", log_type="system",
                   content=f"{character.name} 备法{'被世界事件打断，保留原列表' if timing['interrupted'] else '完成'}，经过 {timing['elapsed_minutes']} 分钟。"))
    return {**result, "prepared_spells": list(character.prepared_spells or []),
            "status": "interrupted" if timing["interrupted"] else "completed",
            "preparation_minutes": minutes,
            **{key: value for key, value in timing.items() if key != "event_ids"}}
