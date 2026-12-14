"""The Soul Mirror compiles a concept to an ordinary, editable creation request."""
import random
import re

from fastapi import HTTPException

from api.character_create import build_player_character, creation_context
from schemas.character_requests import CreateCharacterRequest
from schemas.passive_whispers import SKILL_LABELS
from schemas.quick_character import QuickCharacterDraftResponse
from services.battle_master_service import default_maneuvers
from services.character_appearance_service import ASSETS
from services.dnd_items import get_item_zh
from services.dnd_rules import (ALL_LANGUAGES, BACKGROUND_FEATURES, CLASSES, CLASS_SKILL_CHOICES,
                                FIGHTING_STYLE_CLASSES, RACIAL_LANGUAGES, STARTING_EQUIPMENT, _normalize_class)
from services.dnd_subclass_progression import CREATION_SUBCLASS_OPTIONS, subclass_unlock_level
from services.exploration_rules_service import passive_score
from services.metamagic_learning_service import OPTIONS, capacity
from services.module_content import get_module_content
from services.quick_character_spells import starting_spells
from services.skill_names import normalize_skill_name
from services.subclass_choice_service import resolve_choices

STANDARD = (15, 14, 13, 12, 10, 8)
CLASS_NAMES = {_normalize_class(name): name for name in CLASSES}
INSTINCTS = {
    'frontline_shield': ('Fighter', 'Paladin', 'Barbarian'),
    'shadow_precision': ('Rogue', 'Ranger', 'Monk'),
    'arcane_weaver': ('Wizard', 'Sorcerer', 'Artificer', 'Warlock'),
    'divine_or_silver_tongue': ('Cleric', 'Bard', 'Druid'),
}
VOICES = {
    'insight_perception': ('洞悉', '感知'),
    'investigation_arcana': ('调查', '奥秘'),
    'history_religion': ('历史', '宗教'),
    'survival_medicine': ('求生', '医疗'),
}
PAST = {
    'fallen_noble': ('贵族', '失印', '家徽被熔成了铜币，我只赎回一枚。', '讲究礼数，护短', '惯用敬称，偶尔挖苦', '以我的姓氏起誓。'),
    'exiled_scholar': ('学者', '逐卷', '学院焚毁了我的手稿，最后一页还缝在衣领里。', '求知心切，凡事求证', '喜欢追问细节', '让我再看一眼。'),
    'street_survivor': ('流浪儿', '夜巷', '那场大火后，我靠记住每一扇后门活到了今天。', '机警，重情义', '短句里夹着街头俚语', '给自己留条退路。'),
    'veteran_watcher': ('士兵', '守夜', '最后一次换岗时，同袍把一盏没油的灯交给了我。', '沉着，愿为同伴担责', '低声说话，直切要点', '我来守最后一班。'),
}
RACES = {'半精灵': 'half-elf', '半兽人': 'half-orc', '半身人': 'halfling', '精灵': 'elf', '矮人': 'dwarf',
         '侏儒': 'gnome', '龙裔': 'dragonborn', '提夫林': 'tiefling', '人类': 'human'}
CLASS_HINTS = {
    'Ranger': '弓|射手|神射|双刀|archer|bow|sharpshooter|dual[ -]wield|twin blades', 'Rogue': '盗贼|潜行|刺客|诡术师|stealth|thief',
    'Cleric': '医者|神官|治疗|healer|priest', 'Paladin': '圣武|圣骑|巨剑|greatsword',
    'Bard': '诗人|毒舌|口才|说客|silver tongue', 'Fighter': '剑盾|老兵|战斗大师|奥法骑士|sword and shield',
    'Wizard': '学者|幻术|法术书|scholar|illusionist', 'Warlock': '魔契|邪术|书契',
    'Sorcerer': '龙脉|狂野魔法', 'Barbarian': '狂战|巨斧', 'Druid': '变形|自然之力',
    'Monk': '拳|武术|martial artist', 'Artificer': '工匠|机械师|炼金|魔炮|战地铁匠|装甲师|inventor|alchemist|artillerist|armorer|battle smith',
}
SPECIALTIES = {
    'Battle Smith': '战地铁匠|战斗铁匠', 'Artillerist': '魔炮|奥术炮', 'Alchemist': '炼金', 'Armorer': '装甲师|护甲师',
    'Eldritch Knight': '奥法骑士|魔能骑士', 'Battle Master': '战斗大师|战技',
    'Arcane Trickster': '诡术师|奥术诡术', 'Illusion': '幻术|illusionist',
    'Assassin': '刺客', 'Shadow': '暗影', 'Life': '生命领域|医者', 'Moon': '月亮',
}
MAIN_ABILITY = {'Wizard': 'int', 'Artificer': 'int', 'Cleric': 'wis', 'Druid': 'wis',
                'Ranger': 'dex', 'Rogue': 'dex', 'Monk': 'dex', 'Bard': 'cha',
                'Sorcerer': 'cha', 'Warlock': 'cha', 'Fighter': 'str', 'Paladin': 'str', 'Barbarian': 'str'}
STYLES = (
    ('弓|神射|射手|archer|bow|sharpshooter', 'Archery', 'Longbow', '在掩体后寻找射击时机'),
    ('双刀|双持|dual[ -]wield|twin blades', 'Two-Weapon Fighting', 'Shortsword', '双刃贴身，牵制对手'),
    ('巨剑|大剑|greatsword', 'Great Weapon Fighting', 'Greatsword', '双手执剑，集中突破'),
    ('剑盾|盾牌|shield', 'Protection', 'Shield', '持盾掩护同伴'),
)


def _hero_class(prompt, answers, restrictions, rng):
    allowed = {_normalize_class(str(name).strip()).casefold() for name in restrictions}
    candidates = [cls for cls in CLASS_NAMES if not allowed or cls.casefold() in allowed]
    if not candidates:
        raise HTTPException(400, '模组限制中没有可用于建角的职业。')
    preferred = INSTINCTS[answers.instinct]
    past_class = {'fallen_noble': 'Paladin', 'exiled_scholar': 'Wizard',
                  'street_survivor': 'Rogue', 'veteran_watcher': 'Fighter'}[answers.past_mark]
    voice = VOICES[answers.inner_voice]

    def weight(cls):
        score = (12 if cls in preferred else 0) + (5 if cls == past_class else 0)
        score += 4 * len(set(voice) & set(CLASS_SKILL_CHOICES[cls]['options']))
        if CLASS_NAMES[cls] in prompt or re.search(rf'(?<![a-z]){cls.lower()}(?![a-z])', prompt):
            score += 100
        if re.search(CLASS_HINTS[cls], prompt):
            score += 25
        return score

    return max(candidates, key=lambda cls: (weight(cls), rng.random()))


def _identity(req, prompt, rng):
    race = next((name for name, key in RACES.items() if name in prompt
                 or re.search(rf"(?<![a-z]){key.replace('-', '[ -]')}(?![a-z])", prompt)), '人类')
    gender = req.gender
    if not gender:
        if re.search(r'女|她|\b(female|woman|she)\b', prompt):
            gender = 'female'
        elif re.search(r'男|他|\b(male|man|he)\b', prompt):
            gender = 'male'
        else:
            gender = rng.choice(['female', 'male'])
    match = re.search(r'(?:名叫|名为|叫做|我叫|名字是|叫|named\s+|called\s+)[「“"]?([\w·-]{1,40})',
                      req.concept_prompt, re.I)
    name = req.preferred_name or (match[1].split('的')[0] if match else None)
    return name or rng.choice(['艾岚', '索恩', '弥夜', '柯林', '伊洛', '薇尔']), race, gender


def _portrait(cls, race, gender):
    # The current library has no separate Artificer illustrations.
    family = 'wizard' if cls == 'Artificer' else cls.lower()
    asset = next(item for item in ASSETS.values() if item.get('class') == family
                 and item.get('race') == RACES[race] and item['gender'] == ('male' if gender == 'male' else 'female'))
    return {'source': 'builtin', 'asset_id': asset['id']}


def _training(cls, level, prompt):
    style = next((row for row in STYLES if re.search(row[0], prompt)), None)
    if not style and cls in ('Fighter', 'Paladin', 'Ranger'):
        style = STYLES[0] if cls == 'Ranger' else STYLES[3]
    config = FIGHTING_STYLE_CLASSES.get(cls)
    fighting_style = None
    if config and level >= config['level']:
        fighting_style = style[1] if style[1] in config['styles'] else 'Defense'
    preference = '寻找侧翼，优先支援受困的同伴'
    choice = 0
    if style:
        preference = style[3]
        choices = STARTING_EQUIPMENT[cls]
        preferred_items = {style[2]}
        if style[1] == 'Two-Weapon Fighting':
            preferred_items.add('Two Handaxes')
        elif style[1] == 'Archery':
            preferred_items.add('Shortbow')
        choice = max(range(len(choices)), key=lambda i: sum(
            item['name'] in preferred_items for item in choices[i]['items']))
    elif re.search('潜行|stealth', prompt) or cls == 'Rogue':
        preference = '借阴影潜行，寻找突袭的机会'
    elif cls in ('Cleric', 'Druid'):
        preference = '优先治疗伤员，守住队伍的退路'
    elif cls in ('Wizard', 'Sorcerer', 'Warlock', 'Artificer', 'Bard'):
        preference = '保持距离，循着法术的节拍支援队友'
    return fighting_style, choice, preference


def _past(prompt, answers):
    for pattern, key in [('贵族|noble', 'fallen_noble'), ('学者|scholar', 'exiled_scholar'),
                         ('老兵|veteran', 'veteran_watcher'), ('街头|street', 'street_survivor')]:
        if re.search(pattern, prompt):
            return PAST[key]
    return PAST[answers.past_mark]


def _attributes(cls, voice, style):
    primary = 'dex' if style in ('Archery', 'Two-Weapon Fighting') else MAIN_ABILITY[cls]
    intuitive = 'int' if voice in ('history_religion', 'investigation_arcana') else 'wis'
    priority = list(dict.fromkeys([primary, 'con', intuitive, 'dex', 'wis', 'cha', 'str', 'int']))
    return dict(zip(priority, STANDARD))


def compile_request(req, module, policy):
    rng = random.Random(req.seed if req.seed is not None else 0)
    prompt = req.concept_prompt.casefold()
    answers = req.soul_answers
    level = max(1, min(20, module.level_min or 1))
    cls = _hero_class(prompt, answers, get_module_content(module).get('class_restrictions') or [], rng)
    name, race, gender = _identity(req, prompt, rng)
    background, epithet, memory, personality, speech, catchphrase = _past(prompt, answers)
    if re.search('毒舌|满嘴跑火车|sarcastic', prompt):
        speech = '爱夸海口，话锋里藏着几分揶揄'
    if '怕黑' in prompt:
        personality += '，怕黑，总会多带一根蜡烛'
    if '手极稳' in prompt:
        personality += '，越是紧张双手越稳'
    style, equipment, preference = _training(cls, level, prompt)
    scores = _attributes(cls, answers.inner_voice, style)
    subclass = None
    if level >= subclass_unlock_level(cls):
        choices = CREATION_SUBCLASS_OPTIONS[cls]
        subclass = next((sub for sub in choices if sub.lower() in prompt
                         or (sub in SPECIALTIES and re.search(SPECIALTIES[sub], prompt))), choices[0])
    config = CLASS_SKILL_CHOICES[cls]
    bg = BACKGROUND_FEATURES[background]
    background_skills = {normalize_skill_name(s) for s in bg['skills']}
    preferred = VOICES[answers.inner_voice]
    skills = sorted(config['options'], key=lambda s: (s in background_skills, s not in preferred,
                    s not in ('隐匿', '运动', '感知', '洞悉', '奥秘', '医疗')))
    languages = RACIAL_LANGUAGES[race]
    bonus_count = languages['bonus'] + bg.get('languages', 0)
    extra_languages = [lang for lang in ALL_LANGUAGES if lang not in languages['fixed']][:bonus_count]
    hero = CreateCharacterRequest(
        module_id=req.module_id, room_session_id=req.room_session_id, spell_sources=policy,
        inherit_from_character_id=req.inherit_from_character_id,
        name=name, race=race, gender=gender, portrait=_portrait(cls, race, gender),
        char_class=CLASS_NAMES[cls], level=level, subclass=subclass, background=background, alignment='中立善良',
        ability_scores=scores, proficient_skills=skills[:config['count']], bonus_languages=extra_languages,
        fighting_style=style, equipment_choice=equipment,
        feature_choices=resolve_choices(cls, subclass, level, fighting_style=style),
        maneuver_choices=default_maneuvers(level) if subclass == 'Battle Master' else None,
        metamagic_choices=list(OPTIONS)[:capacity(cls, level)] or None,
        personality=personality, backstory=memory, speech_style=speech, combat_preference=preference,
        catchphrase=catchphrase, **starting_spells(cls, subclass, level, race, scores, policy),
    )
    return hero, f'{epithet}的{hero.char_class}'


async def quick_draft(db, req, user_id):
    module, policy = await creation_context(db, user_id, req.module_id, req.room_session_id)
    hero, title = compile_request(req, module, policy)
    character = await build_player_character(db=db, req=hero, user_id=user_id, spell_sources=policy)
    highlights = [{'skill': key, 'skill_label': label, 'passive_score': passive_score(character, key)}
                  for key, label in SKILL_LABELS.items()]
    highlights.sort(key=lambda row: (-row['passive_score'],
                                     normalize_skill_name(row['skill']) not in VOICES[req.soul_answers.inner_voice]))
    loadout = STARTING_EQUIPMENT[_normalize_class(hero.char_class)][hero.equipment_choice]
    spells = [*hero.cantrips, *(hero.prepared_spells or hero.known_spells),
              *([hero.racial_cantrip] if hero.racial_cantrip else []), *(hero.tome_cantrips or [])]
    spells.extend(name for pair in (hero.magical_secrets or {}).values() for name in pair)
    gear = '、'.join(get_item_zh(item['name']) for item in loadout['items'] if item['slot'] != 'gear')
    return QuickCharacterDraftResponse(character_request=hero, preview={
        'archetype_title': title, 'summary': f'{hero.backstory} {hero.personality}。',
        'final_scores': character.ability_scores, 'hp_max': character.hp_current, 'ac': character.derived['ac'],
        'proficient_skills': character.proficient_skills, 'passive_highlights': highlights[:3],
        'starting_loadout_summary': ' · '.join(filter(None, (loadout.get('label'), gear))),
        'spell_summary': '、'.join(spells[:5]) + (f' 等 {len(spells)} 项' if len(spells) > 5 else ''),
        'standard_assignment': {key: STANDARD.index(value)
                                for key, value in hero.ability_scores.model_dump(by_alias=True).items()},
    })
