from services.character_mutation_service import commit_character_changes
from fastapi import HTTPException
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm.attributes import flag_modified

from api.deps import assert_character_write_access
from models import Character, Session, GameLog
from services.gameplay_lock import gameplay_session_lock
from services.gameplay_domain import read_gameplay_state, write_gameplay_state
from services.adjudication_service import assert_no_pending_adjudication
from services.progression_service import character_advancement
from services.rest_service import close_hit_dice_window
from services.state_revision_service import commit_revisioned
from schemas.character_requests import ExhaustionRequest, LevelUpRequest, PreparedSpellsRequest
from services.character_feat_service import magic_initiate_spell_options
from services.character_leveling_service import CharacterLevelingError, build_level_up_update
from services.character_serializer import serialize_character
from services.character_spell_service import CharacterSpellError, build_prepared_spells_update
from services.third_caster_service import spell_list_class
from services.spell_source_policy_service import effective_spell_sources
from services.dnd_rules import (
    _normalize_class,
    clamp_current_hp_to_effective_max,
    get_effective_hp_base,
    get_effective_hp_max,
    get_exhaustion_effects,
)
from services.spell_service import spell_service
from services.subclass_spell_service import available_spells_with_subclass_bonus, prepared_spell_fields


async def update_character_prepared_spells(
    *,
    db: AsyncSession,
    character_id: str,
    req: PreparedSpellsRequest,
    user_id: str | None = None,
) -> dict:
    char = await db.get(Character, character_id)
    if not char:
        raise HTTPException(404, "角色不存在")

    if user_id is not None:
        await assert_character_write_access(char, user_id, db)

    cls_key = _normalize_class(char.char_class)
    session = await db.get(Session, char.session_id) if char.session_id else None
    if cls_key == 'Artificer':
        from services.artificer_spell_list_service import preparable_artificer_spells
        available = preparable_artificer_spells(spell_service, char.level, effective_spell_sources(session, char))
    else:
        available = [spell['name'] for spell in available_spells_with_subclass_bonus(
            spell_service, cls_key, char.subclass, level=char.level) if spell.get('level', 0) > 0]
    try:
        result = build_prepared_spells_update(
            known_spells=char.known_spells,
            requested_spells=req.prepared_spells,
            level=char.level,
            derived=char.derived,
            char_class=cls_key,
            subclass=char.subclass,
            identity_record=(char.class_resources or {}).get('spell_identity_record'),
            available_class_spells=available,
        )
    except CharacterSpellError as exc:
        from services.exploration_activity_service import activity_for, interrupt_activity, activity_timing
        activity = activity_for(session, char.id, req.request_id, 'preparation')
        if activity and activity.phase in {'running', 'waiting'}:
            interrupt_activity(session, reason='spell_selection_invalid')
            activity = activity_for(session, char.id, req.request_id, 'preparation')
            return {**activity.context['result'], **prepared_spell_fields(char),
                    'status': 'interrupted', **activity_timing(session, activity),
                    'narration': '备法资格已变化，原列表保留；已停止本次备法。'}
        raise HTTPException(exc.status_code, exc.detail) from exc

    from services.character_preparation_service import apply_preparation
    result = await apply_preparation(db, session, char, result, request_id=req.request_id)
    await commit_character_changes(db)
    return result


async def level_up_character(
    *,
    db: AsyncSession,
    character_id: str,
    req: LevelUpRequest,
    user_id: str | None = None,
) -> dict:
    character = await db.get(Character, character_id)
    if not character:
        raise HTTPException(404, "角色不存在")
    bound_session_id = character.session_id
    async with gameplay_session_lock(bound_session_id or f"character:{character_id}"):
        await db.refresh(character)
        if character.session_id != bound_session_id:
            raise HTTPException(409, "角色所在战役已改变，请刷新")
        return await _level_up_character_locked(db=db, character_id=character_id, req=req, user_id=user_id)


async def _level_up_character_locked(*, db, character_id, req, user_id):
    char = await db.get(Character, character_id)
    if not char:
        raise HTTPException(404, "角色不存在")

    if user_id is not None:
        await assert_character_write_access(char, user_id, db)

    session = await db.get(Session, char.session_id) if char.session_id else None
    payload = req.model_dump()
    if req.maneuver_replacement is None:
        payload.pop('maneuver_replacement', None)
    if req.metamagic_choices is None:
        payload.pop('metamagic_choices', None)
    if req.tome_cantrips is None:
        payload.pop('tome_cantrips', None)
    if req.magical_secrets is None:
        payload.pop('magical_secrets', None)
    if req.illusion_cantrip is None:
        payload.pop('illusion_cantrip', None)
    from services.character_level_up_receipt_service import replay_level_up, remember_level_up
    cached = replay_level_up(char, req.request_id, payload)
    if cached is not None:
        return cached
    if session:
        state = read_gameplay_state(session)
        cached = state.progression.level_up_results.get(req.request_id or "")
        if cached:
            if cached["character_id"] != char.id or cached["payload"] != payload:
                raise HTTPException(409, "升级请求编号已用于其他选择")
            return cached["response"]
        if session.combat_active:
            raise HTTPException(409, "请先结束战斗再升级")
        assert_no_pending_adjudication(session)
        if not character_advancement(session, char)["available"]:
            raise HTTPException(409, "尚未获得下一等级的成长里程碑")
    if not req.request_id or req.expected_level is None:
        raise HTTPException(400, "升级需要请求编号和当前等级，请更新客户端")
    if req.expected_level is not None and req.expected_level != char.level:
        raise HTTPException(409, "角色等级已变化，请刷新后重新选择")
    old_level = char.level
    old_hp = char.hp_current
    old_hit_dice = old_level if char.hit_dice_remaining is None else char.hit_dice_remaining

    try:
        update = build_level_up_update(
            char_class=char.char_class,
            level=char.level,
            ability_scores=char.ability_scores,
            derived=char.derived,
            hp_current=char.hp_current,
            spell_slots=char.spell_slots,
            use_average_hp=req.use_average_hp,
            subclass=char.subclass,
            fighting_style=char.fighting_style,
            feats=char.feats,
            equipment=char.equipment,
            class_resources=char.class_resources,
            known_spells=char.known_spells,
            cantrips=char.cantrips,
            race=char.race,
            proficient_skills=char.proficient_skills,
            proficient_saves=char.proficient_saves,
            ability_score_increases=req.ability_score_increases,
            feat_choice=req.feat_choice,
            magic_initiate_spell_options=magic_initiate_spell_options(spell_service),
            subclass_choice=req.subclass_choice,
            fighting_style_choice=req.fighting_style_choice,
            maneuver_choices=req.maneuver_choices,
            metamagic_choices=req.metamagic_choices,
            magical_secrets=req.magical_secrets,
            illusion_cantrip=req.illusion_cantrip,
            multiclass_info=char.multiclass_info,
            maneuver_replacement=req.maneuver_replacement.model_dump() if req.maneuver_replacement else None,
            learned_spells=req.learned_spells,
            learned_cantrips=req.learned_cantrips,
            unrestricted_spells=req.unrestricted_spells,
            spell_replacements=[
                replacement.model_dump()
                for replacement in req.spell_replacements
            ],
            available_class_spells=available_spells_with_subclass_bonus(
                spell_service,
                _normalize_class(char.char_class),
                req.subclass_choice or char.subclass,
                level=char.level + 1,
            ),
            available_class_cantrips=[
                spell["name"]
                for spell in spell_service.get_cantrips_for_class(spell_list_class(_normalize_class(char.char_class), req.subclass_choice or char.subclass, char.level + 1))
            ],
            condition_durations=char.condition_durations,
            feature_choices=req.feature_choices,
            spell_sources=effective_spell_sources(session, char),
        )
    except CharacterLevelingError as exc:
        raise HTTPException(exc.status_code, exc.detail) from exc

    char.level = update["new_level"]
    char.hit_dice_remaining = min(char.level, old_hit_dice + 1)
    char.ability_scores = update["ability_scores"]
    char.proficient_saves = update["proficient_saves"]
    char.subclass = update["subclass"]
    char.fighting_style = update["fighting_style"]
    char.feats = update["feats"]
    char.derived = update["derived"]
    char.hp_current = update["hp_current"] if old_hp > 0 else 0
    char.spell_slots = update["spell_slots"]
    char.class_resources = update["class_resources"]
    if req.tome_cantrips is not None:
        from services.pact_tome_service import grant
        grant(char, req.tome_cantrips, policy=effective_spell_sources(session, char))
    from services.battle_master_service import effective_tool_proficiencies
    char.tool_proficiencies = effective_tool_proficiencies(char)
    flag_modified(char, 'class_resources')
    flag_modified(char, 'tool_proficiencies')
    char.known_spells = update["known_spells"]
    char.cantrips = update["cantrips"]
    if update["preparation_type"] == "known":
        char.prepared_spells = update["known_spells"]
    clamp_current_hp_to_effective_max(char)

    public_character = serialize_character(char)
    response = {
        "character": {**public_character, "advancement": character_advancement(session, char),
                      "spell_source_policy": effective_spell_sources(session, char).model_dump()},
        "level_up_details": {
            "old_level": update["old_level"],
            "new_level": update["new_level"],
            "hp_gain": update["hp_gain"],
            "is_asi_level": update["is_asi_level"],
            "subclass": update["subclass"],
            "fighting_style": update["fighting_style"],
            "new_spell_slots": update["new_spell_slots"],
            "class_resources": public_character["class_resources"],
            "known_spells": public_character["known_spells"],
            **({'bonus_known_spells': public_character['bonus_known_spells']} if 'bonus_known_spells' in public_character else {}),
            "cantrips": update["cantrips"],
            "learned_spells": update["learned_spells"],
            "learned_cantrips": update["learned_cantrips"],
            "spell_replacements": update["spell_replacements"],
            "maneuver_choices": update["maneuver_choices"],
            "preparation_type": update["preparation_type"],
        },
    }
    if session:
        close_hit_dice_window(session)
        state = read_gameplay_state(session)
        state.progression.level_up_results[req.request_id] = {"character_id": char.id, "payload": payload, "response": response}
        for key in list(state.progression.level_up_results)[:-40]:
            del state.progression.level_up_results[key]
        write_gameplay_state(session, state)
        db.add(GameLog(session_id=session.id, role="system", log_type="system", content=f"{char.name} 通过成长里程碑从 {old_level} 级升至 {char.level} 级。"))
        await commit_revisioned(db, session, session_changed=True, combat_changed=False)
        if session.is_multiplayer:
            from schemas.ws_events import GameplayUpdated
            from services.ws_manager import ws_manager
            await ws_manager.broadcast(session.id, GameplayUpdated(reason="advancement").with_revisions(session_revision=session.session_revision))
    else:
        from schemas.game_responses import LevelUpResult
        response = LevelUpResult.model_validate(response).model_dump(mode='json')
        remember_level_up(char, req.request_id, payload, response)
        await commit_character_changes(db)
    return response


async def update_character_exhaustion(
    *,
    db: AsyncSession,
    character_id: str,
    req: ExhaustionRequest,
    user_id: str | None = None,
) -> dict:
    char = await db.get(Character, character_id)
    if not char:
        raise HTTPException(404, "角色不存在")

    if user_id is not None:
        await assert_character_write_access(char, user_id, db)

    conditions = list(char.conditions or [])
    durations = dict(char.condition_durations or {})
    current_level = durations.get("exhaustion_level", 0)
    new_level = max(0, min(6, current_level + req.change))
    durations["exhaustion_level"] = new_level

    if new_level > 0 and "exhaustion" not in conditions:
        conditions.append("exhaustion")
    elif new_level == 0 and "exhaustion" in conditions:
        conditions = [c for c in conditions if c != "exhaustion"]

    char.conditions = conditions
    char.condition_durations = durations
    base_hp_max = get_effective_hp_base(char)
    effective_hp_max = get_effective_hp_max(char, base_hp_max)
    if new_level >= 6:
        char.hp_current = 0
        char.death_saves = {"successes": 0, "failures": 3, "stable": False}
    else:
        effective_hp_max = clamp_current_hp_to_effective_max(char)

    await commit_character_changes(db)

    effects = get_exhaustion_effects(new_level)
    return {
        "exhaustion_level": new_level,
        "effects": effects,
        "is_dead": new_level >= 6,
        "hp_current": char.hp_current,
        "hp_max": effective_hp_max,
        "base_hp_max": base_hp_max,
        "death_saves": char.death_saves,
    }
