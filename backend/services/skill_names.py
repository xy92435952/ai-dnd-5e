"""One proficiency identity for alternate UI/localized/English skill names."""
_ALIASES = {
    "医药": "医疗", "欺骗": "欺瞒",
    "察觉":"感知", "洞察":"洞悉", "劝说":"说服", "威吓":"恐吓", "特技":"杂技",
    "athletics":"运动", "acrobatics":"杂技", "sleight of hand":"巧手", "stealth":"隐匿",
    "arcana":"奥秘", "history":"历史", "investigation":"调查", "nature":"自然", "religion":"宗教",
    "animal handling":"驯兽", "insight":"洞悉", "medicine":"医疗", "perception":"感知", "survival":"求生",
    "deception":"欺瞒", "intimidation":"恐吓", "performance":"表演", "persuasion":"说服",
}


def normalize_skill_name(value: str) -> str:
    name = str(value or "").strip()
    return _ALIASES.get(name.lower(), name)
