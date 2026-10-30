"""AI companion listing and fill logic for multiplayer rooms."""

from typing import List

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from models import Character, Module, Session
from services.dnd_rules import get_effective_hp_base, get_effective_hp_max
from services.module_content import get_module_content
from services.room_lifecycle_service import is_game_started
from services.room_member_service import list_members_raw
from services.state_revision_service import commit_revisioned
from services.gameplay_domain import initialize_gameplay
from services.gameplay_lock import serialized_gameplay_mutation
from services.character_control_service import is_ai_controlled
from services.character_appearance_service import appearance_fields


async def list_ai_companions(
    db: AsyncSession,
    session_id: str,
) -> List[dict]:
    """List current AI-controlled party members, including delegated player sheets."""
    session = await db.get(Session, session_id)
    result = await db.execute(
        select(Character)
        .where(Character.session_id == session_id)
        .order_by(Character.id.asc())
    )
    out = []
    for c in result.scalars().all():
        if not session or not is_ai_controlled(session, c):
            continue
        out.append({
            **appearance_fields(c),
            "id": c.id,
            "name": c.name,
            "race": c.race,
            "char_class": c.char_class,
            "level": c.level,
            "hp_max": get_effective_hp_max(c),
            "base_hp_max": get_effective_hp_base(c),
        })
    return out


@serialized_gameplay_mutation
async def fill_with_ai_companions(
    db: AsyncSession,
    actor_user_id: str,
    session_id: str,
) -> dict:
    """房主触发：根据 max_players 与已认领人数差额，生成 AI 队友补位。"""
    from services.dnd_rules import (
        ALL_SKILLS,
        CLASS_SAVE_PROFICIENCIES,
        CLASS_SKILL_CHOICES,
        _normalize_class,
        apply_racial_bonuses,
        calc_derived,
    )
    from services.langgraph_client import langgraph_client

    session = await db.get(Session, session_id)
    if not session or not session.is_multiplayer:
        raise HTTPException(404, "房间不存在")
    if session.host_user_id != actor_user_id:
        raise HTTPException(403, "只有房主可以补 AI 队友")
    if is_game_started(session):
        raise HTTPException(409, "游戏已经开始，无法补位")

    members = await list_members_raw(db, session_id)
    claimed = [m for m in members if m.character_id]
    if not claimed:
        raise HTTPException(400, "至少需要一位玩家创建并认领角色作为参考")

    existing_ai = await list_ai_companions(db, session_id)
    target_total = session.max_players or 4
    # A delegated player's sheet still occupies their member's seat.
    claimed_ids = {m.character_id for m in members if m.character_id}
    need = target_total - len(members) - sum(c["id"] not in claimed_ids for c in existing_ai)
    if need <= 0:
        return {"generated": 0, "companions": existing_ai, "already_full": True}

    ref_char = await db.get(Character, claimed[0].character_id)
    if not ref_char:
        raise HTTPException(500, "参考角色加载失败")

    module = await db.get(Module, session.module_id)
    if not module:
        raise HTTPException(404, "模组不存在")

    companions_data = await langgraph_client.generate_party(
        player_class=ref_char.char_class,
        player_race=ref_char.race,
        player_level=ref_char.level,
        party_size=need,
        module_data=get_module_content(module),
    )
    from services.spell_source_policy_service import effective_spell_sources, validate_generated_party_sources, POLICY_KEY
    policy = effective_spell_sources(session)
    validate_generated_party_sources(companions_data, policy)

    new_ids = []
    for c in companions_data[:need]:
        from services.spell_reference_service import SpellReferenceIndex, with_spell_identity_record
        references = SpellReferenceIndex()
        known, cantrips = references.choices(c.get('known_spells')), references.choices(c.get('cantrips'))
        base_scores = c.get("ability_scores", {
            "str": 10, "dex": 10, "con": 10, "int": 10, "wis": 10, "cha": 10,
        })
        companion_race = c.get("race", "人类")
        companion_class = c.get("class", "Fighter")
        companion_level = c.get("level", ref_char.level)

        final_scores = apply_racial_bonuses(base_scores, companion_race)
        cls_key = _normalize_class(companion_class)
        save_profs = CLASS_SAVE_PROFICIENCIES.get(cls_key, [])
        ai_skills = c.get("proficient_skills", [])
        skill_config = CLASS_SKILL_CHOICES.get(cls_key, {"count": 2, "options": ALL_SKILLS})
        if not ai_skills:
            ai_skills = (skill_config["options"] or [])[:skill_config["count"]]

        derived = calc_derived(
            companion_class, companion_level, final_scores, c.get("subclass"),
            race=companion_race, proficient_skills=ai_skills,
        )
        spell_slots = dict(derived.get("spell_slots_max", {}))

        companion = Character(
            gender=c.get('gender') if c.get('gender') in ('male', 'female', 'custom') else 'unspecified',
            gender_label=str(c.get('gender_label') or '')[:40] if c.get('gender') == 'custom' else '',
            session_id=session_id,
            is_player=False,
            user_id=None,
            name=c.get("name", "未知冒险者"),
            race=companion_race,
            char_class=companion_class,
            subclass=c.get("subclass"),
            level=companion_level,
            background=c.get("background"),
            alignment=c.get("alignment", "中立善良"),
            ability_scores=final_scores,
            derived=derived,
            hp_current=derived["hp_max"],
            spell_slots=spell_slots,
            known_spells=known,
            cantrips=cantrips,
            class_resources=with_spell_identity_record({POLICY_KEY: policy.model_dump()}, known, cantrips),
            proficient_skills=ai_skills,
            proficient_saves=save_profs,
            personality=c.get("personality_traits", ""),
            speech_style=c.get("speech_style", ""),
            combat_preference=c.get("combat_preference", ""),
            backstory=c.get("backstory", ""),
            catchphrase=c.get("catchphrase", ""),
        )
        db.add(companion)
        await db.flush()
        new_ids.append(companion.id)
        initialize_gameplay(session, [companion])

    if new_ids:
        await commit_revisioned(
            db,
            session,
            session_changed=True,
            combat_changed=False,
        )
    companions = await list_ai_companions(db, session_id)
    return {"generated": len(new_ids), "companions": companions, "already_full": False}
