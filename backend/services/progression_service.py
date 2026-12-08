"""Earned advancement comes from authored milestones and persisted game facts."""
from datetime import datetime, timezone

from fastapi import HTTPException
from pydantic import ValidationError

from schemas.gameplay import MilestoneDefinition, MilestoneAward
from services.gameplay_domain import read_gameplay_state, write_gameplay_state


def initialize_module_progression(session, module_content, characters):
    state = read_gameplay_state(session)
    try:
        definitions = [MilestoneDefinition.model_validate(raw) for raw in module_content.get("gameplay_milestones", [])]
    except (ValidationError, TypeError) as exc:
        raise HTTPException(422, "模组的成长里程碑配置无效") from exc
    if len({item.id for item in definitions}) != len(definitions):
        raise HTTPException(422, "模组里程碑编号不能重复")
    state.progression.milestones = {item.id: item for item in definitions}
    for character in characters:
        state.progression.level_caps.setdefault(character.id, character.level)
    write_gameplay_state(session, state)


def _satisfied(requirement, state, campaign):
    if requirement.kind == "fact":
        return requirement.subject_id in state.world.facts
    if requirement.kind == "entity_state":
        entity = state.world.entities.get(requirement.subject_id)
        return entity is not None and requirement.field in entity.state and entity.state[requirement.field] == requirement.value
    if requirement.kind == "world_flag":
        flags = campaign.get("world_flags") or {}
        return requirement.subject_id in flags and flags[requirement.subject_id] == requirement.value
    quests = campaign.get("quest_log") or []
    return any(isinstance(quest, dict) and str(quest.get("id") or quest.get("quest") or quest.get("title")) == requirement.subject_id and quest.get("status") == requirement.value for quest in quests)


def evaluate_milestones(session, characters) -> list[MilestoneAward]:
    state = read_gameplay_state(session)
    unlocked = []
    for milestone in state.progression.milestones.values():
        if milestone.id in state.progression.awards:
            continue
        if not all(_satisfied(requirement, state, session.campaign_state or {}) for requirement in milestone.requirements):
            continue
        award = MilestoneAward(milestone_id=milestone.id, target_level=milestone.target_level,
                               awarded_at_minute=state.world.clock.elapsed_minutes,
                               awarded_at=datetime.now(timezone.utc).replace(tzinfo=None).isoformat(),
                               character_ids=[c.id for c in characters])
        state.progression.awards[milestone.id] = award
        for character in characters:
            state.progression.level_caps[character.id] = max(character.level, state.progression.level_caps.get(character.id, 0), milestone.target_level)
        unlocked.append(award)
    if unlocked:
        write_gameplay_state(session, state)
    return unlocked


def character_advancement(session, character) -> dict:
    if session is None:
        return {"mode": "character_creation", "available": character.level < 20, "level_cap": 20, "milestone_ids": []}
    state = read_gameplay_state(session)
    cap = max(character.level, state.progression.level_caps.get(character.id, character.level))
    return {
        "mode": "milestone", "available": character.level < cap, "level_cap": cap,
        "session_id": session.id,
        "milestone_ids": [award.milestone_id for award in state.progression.awards.values()
                          if character.id in award.character_ids
                          and state.progression.milestones.get(award.milestone_id)
                          and state.progression.milestones[award.milestone_id].visibility.scope == "party"],
        "configured": bool(state.progression.milestones),
    }
