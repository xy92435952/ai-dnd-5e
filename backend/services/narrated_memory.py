"""Keep NPC memory excerpts grounded in the narration that was actually shown.

This is an evidence boundary, not a second semantic model: it prevents an extra
claim appearing only in a structured memory field. It cannot prove the narrator
itself is truthful. Existing memories are not rewritten by this filter.
"""
import re


def narrated_excerpts(values, narrative: str) -> list[str]:
    source = re.sub(r"\s+", " ", narrative or "").strip()
    if not isinstance(values, list):
        values = [values] if isinstance(values, str) else []
    return [value for value in values if isinstance(value, str) and value.strip() and len(value.strip()) <= 80
            and re.sub(r"\s+", " ", value).strip() in source]


def ground_npc_updates(data: dict, warnings: list[str]) -> None:
    narrative = str(data.get("narrative") or "")
    campaign = data.get("campaign_delta") or {}
    if not isinstance(campaign, dict):
        return
    for update in campaign.get("npc_updates") or []:
        if not isinstance(update, dict):
            continue
        facts = update.get("key_facts") or []
        kept = narrated_excerpts(facts, narrative)
        if kept != facts:
            warnings.append("omitted NPC facts not present in this turn's narration")
        update["key_facts"] = kept
