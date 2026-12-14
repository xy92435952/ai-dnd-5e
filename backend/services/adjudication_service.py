"""Authoritative exploration check lifecycle, independent of the LLM and UI."""
from uuid import uuid4

from fastapi import HTTPException
from pydantic import ValidationError
from sqlalchemy.orm.attributes import flag_modified

from schemas.gameplay import CheckResolution
from services.dnd_data import SKILL_ABILITY_MAP
from services.gameplay_domain import read_gameplay_state, write_gameplay_state
from services.skill_names import normalize_skill_name
from services.player_action_text import public_check_context

ABILITIES = {"str", "dex", "con", "int", "wis", "cha"}
CHOICE_SKILLS = {
    "insight":"洞察", "perception":"察觉", "persuade":"劝说", "intim":"威吓",
    "deception":"欺瞒", "performance":"表演", "athletic":"运动", "acrobat":"特技",
    "stealth":"隐匿", "sleight":"巧手", "arcana":"奥秘", "investigate":"调查",
    "history":"历史", "nature":"自然", "religion":"宗教",
    "strength":"str", "dex":"dex", "wisdom":"wis", "charisma":"cha",
}


def check_prompt(record: CheckResolution) -> dict:
    return {
        "required":True, "check_id":record.id, "check_type":record.check_type,
        "ability":record.ability, "dc":record.dc, "character_id":record.actor_character_id,
        "advantage":record.advantage, "disadvantage":record.disadvantage,
        **({"help_assist": record.help_assist.model_dump()} if record.help_assist else {}),
        "context":public_check_context(record.context), "phase":record.phase,
        "result":record.result if record.phase == "resolved" else None,
    }


def register_pending_check(session, proposal: dict, *, character_id: str, user_id: str, action_text: str, visibility: dict | None = None, actor_name: str = "") -> CheckResolution:
    state = read_gameplay_state(session)
    active = state.adjudication.checks.get(state.adjudication.active_check_id or "")
    if active and active.phase != "completed":
        raise HTTPException(409, "请先完成当前检定")
    kind = str(proposal.get("check_type") or proposal.get("ability") or "").strip()
    kind = normalize_skill_name(CHOICE_SKILLS.get(kind.lower(), kind))
    ability = proposal.get("ability") or SKILL_ABILITY_MAP.get(kind)
    if ability not in ABILITIES:
        ability = kind if kind in ABILITIES else None
    if ability is None or (kind not in SKILL_ABILITY_MAP and kind not in ABILITIES):
        raise HTTPException(502, "DM 未提供有效的检定类型，请重新裁决")
    requested_actor = proposal.get("character_id")
    if requested_actor and str(requested_actor) != str(character_id):
        raise HTTPException(502, "DM 检定行动者与当前角色不一致，请重新裁决")
    try:
        record = CheckResolution(
            id=str(uuid4()),actor_character_id=str(character_id),actor_user_id=str(user_id),
            check_type=kind,ability=ability,dc=proposal.get("dc",10),
            advantage=bool(proposal.get("advantage")),disadvantage=bool(proposal.get("disadvantage")),
            context=str(action_text or proposal.get("context") or "进行检定")[:2000],
            visibility=visibility or {}, actor_name=actor_name,
        )
    except ValidationError as exc:
        raise HTTPException(502, "DM 检定格式无效，请重新裁决") from exc
    if record.advantage and record.disadvantage:
        record.advantage = record.disadvantage = False
    # Retain recent completed records for retry responses. Forgotten IDs fail closed.
    completed = [key for key, value in state.adjudication.checks.items() if value.phase == "completed"]
    for key in completed[:-31]:
        del state.adjudication.checks[key]
    state.adjudication.checks[record.id] = record
    state.adjudication.active_check_id = record.id
    write_gameplay_state(session,state)
    return record


def require_check(session, check_id: str, *, user_id: str, character_id: str | None = None) -> CheckResolution:
    state = read_gameplay_state(session)
    record = state.adjudication.checks.get(check_id)
    if record is None:
        raise HTTPException(409, "检定不存在或已过期，请刷新存档")
    if record.actor_user_id != str(user_id) or (character_id and record.actor_character_id != str(character_id)):
        raise HTTPException(403, "只能结算自己角色的检定")
    return record


def adopt_legacy_check(session, *, user_id: str, character_id: str) -> CheckResolution:
    """Only a saved DM proposal may enter the new protocol without an ID."""
    state = read_gameplay_state(session)
    active = state.adjudication.active_check_id
    if active:
        return require_check(session,active,user_id=user_id,character_id=character_id)
    turn = (session.game_state or {}).get("last_turn") or {}
    proposal = turn.get("needs_check") or {}
    if not proposal.get("required"):
        raise HTTPException(409, "没有待处理的 DM 检定，请先声明行动")
    owner = turn.get("last_actor_user_id")
    if (owner and str(owner) != str(user_id)) or (session.is_multiplayer and not owner):
        raise HTTPException(403, "旧检定的行动者无法确认，请由原行动者恢复")
    visibility = turn.get("visibility") or ({"knowledge_scope": "actor", "visible_to_user_ids": [user_id]} if session.is_multiplayer else {})
    return register_pending_check(session,proposal,character_id=character_id,user_id=user_id,action_text=proposal.get("context", ""),visibility=visibility)


def store_check_result(session, record: CheckResolution, result: dict) -> None:
    state = read_gameplay_state(session)
    current = state.adjudication.checks[record.id]
    current.phase = "resolved"
    current.actor_name = result.get("actor_name") or current.actor_name
    current.result = dict(result)
    write_gameplay_state(session,state)
    turn = dict((session.game_state or {}).get("last_turn") or {})
    turn.update(needs_check=check_prompt(current),player_choices=[],last_actor_user_id=current.actor_user_id)
    session.game_state = {**(session.game_state or {}),"last_turn":turn}
    flag_modified(session,"game_state")


def continuation_text(record: CheckResolution) -> str:
    result = record.result
    outcome = "成功" if result.get("success") else "失败"
    assist = record.help_assist
    help_text = f"队友{assist.helper_character_name}已协助：「{assist.reason}」。" if assist else ""
    return f"[服务端已结算检定 {record.id}：{record.check_type} {outcome}，d20={result['d20']}，总值 {result['total']} vs DC {record.dc}] 原行动：{record.context}。{help_text}请叙述该结果及后果，不得重新掷骰或改判。"


def finish_check(session, check_id: str, response: dict) -> None:
    state = read_gameplay_state(session)
    record = state.adjudication.checks[check_id]
    if record.phase != "resolved":
        raise HTTPException(409,"检定尚未结算")
    record.phase = "completed"
    record.response = dict(response)
    if state.adjudication.active_check_id == check_id:
        state.adjudication.active_check_id = None
    write_gameplay_state(session,state)


def assert_no_pending_adjudication(session, *, allow_rest: bool = False, allow_activity_id=None, allow_resolved_check_id=None) -> None:
    from services.exploration_counterspell_service import assert_no_exploration_counterspell
    assert_no_exploration_counterspell(session)
    from services.exploration_activity_service import assert_activity_available
    assert_activity_available(session, activity_id=allow_activity_id)
    state = read_gameplay_state(session)
    active = state.adjudication.checks.get(state.adjudication.active_check_id or "")
    legacy = ((session.game_state or {}).get("last_turn") or {}).get("needs_check") or {}
    resolved_continuation = bool(active and active.id == allow_resolved_check_id and active.phase == 'resolved')
    blocked_check = active and active.phase != "completed" and not resolved_continuation
    blocked_legacy = legacy.get("required") and not (
        resolved_continuation and legacy.get('check_id') == allow_resolved_check_id)
    if blocked_check or blocked_legacy:
        raise HTTPException(409,"请先完成当前检定及其结果叙述")
    if (session.game_state or {}).get("pending_exploration_reaction"):
        raise HTTPException(409,"请先完成当前反应")
    if state.adjudication.exploration_consequences:
        raise HTTPException(409, "请先恢复当前探索后果")
    if state.rests.pending and not allow_rest:
        raise HTTPException(409,"请先确认或取消队伍休息")


def choice_check_proposal(session, action_text: str) -> dict | None:
    """Reuse a stored DM choice; callers must already authenticate its source."""
    choices = ((session.game_state or {}).get("last_turn") or {}).get("player_choices") or []
    for choice in choices:
        if not isinstance(choice,dict) or choice.get("text","").strip() != action_text.strip() or not choice.get("skill_check"):
            continue
        tag = next((t for t in choice.get("tags",[]) if isinstance(t,dict) and t.get("dc") is not None),{})
        kind = str(tag.get("kind") or choice.get("kind") or choice.get("check_type") or "check").lower()
        skill = normalize_skill_name(CHOICE_SKILLS.get(kind) or tag.get("label") or choice.get("label") or kind)
        return {"required":True,"check_type":skill,"dc":tag.get("dc",choice.get("dc")),"ability":SKILL_ABILITY_MAP.get(skill),"advantage":bool(choice.get("advantage")),"disadvantage":bool(choice.get("disadvantage"))}
    return None
