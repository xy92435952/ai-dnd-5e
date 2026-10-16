"""Project explicitly linked quest rewards from the authoritative loot ledger.

Only a marked claim step is replaced; unrelated follow-up objectives survive.
Unknown/hidden reward IDs are never exposed or guessed from prose.
"""
from copy import deepcopy

from sqlalchemy.orm.attributes import flag_modified


def expire_completed_quest_hints(session, refreshed_quests=()):
    """Completed-quest suggestions are turn-local, not outstanding objectives.

    Keep active objectives and explicit reward-ledger steps. An omitted update
    must not keep asking for an escort/claim already performed by this action.
    Durable commitments remain in the NPC ledger; outcomes remain historical.
    """
    campaign = deepcopy(session.campaign_state or {})
    for quest in campaign.get("quest_log") or []:
        if not isinstance(quest, dict) or quest.get("status") != "completed" or quest.get("quest") in refreshed_quests:
            continue
        if quest.get("next_step_kind") == "claim_reward" and quest.get("reward_ids"):
            continue
        quest.pop("next_step", None)
        quest.pop("next_step_kind", None)
    if campaign != (session.campaign_state or {}):
        session.campaign_state = campaign
        flag_modified(session, "campaign_state")


def sync_quest_reward_status(session):
    campaign = deepcopy(session.campaign_state or {})
    pool = (session.game_state or {}).get("loot_pool") or {}
    items = {item["id"]: item for item in pool.get("items", [])
             if isinstance(item, dict) and item.get("id") and item.get("status") in {"available", "claimed"}}
    for quest in campaign.get("quest_log") or []:
        if not isinstance(quest, dict):
            continue
        ids = quest.get("reward_ids")
        if not isinstance(ids, list):
            continue
        ids = list(dict.fromkeys(key for key in ids if isinstance(key, str) and key in items))
        quest["reward_ids"] = ids
        if not ids:
            quest.pop("reward_status", None)
            continue
        pending = [items[key] for key in ids if items[key]["status"] == "available"]
        quest["reward_status"] = "available" if pending else "claimed"
        if quest.get("status") == "completed" and quest.get("next_step_kind") == "claim_reward":
            quest["next_step"] = ("领取任务报酬：" + "、".join(item.get("name") or item["id"] for item in pending)
                                  if pending else "任务报酬已领取，可继续冒险或休整。")
    if campaign != (session.campaign_state or {}):
        session.campaign_state = campaign
        flag_modified(session, "campaign_state")
