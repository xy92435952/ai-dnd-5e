"""Build a deterministic author package from headings and compact outline directives."""
import json
import re
from dataclasses import dataclass, field

from schemas.module_studio import ModuleStudioCompileRequest, ModuleStudioCompileResponse
from schemas.passive_whispers import SKILL_LABELS
from schemas.scene_visual import SCENE_ART_CATALOG
from services.authored_module_service import parse_authored_module
from services.location_graph_service import build_location_graph_from_module

HEADING = re.compile(r'^\s*(?:(#{1,2})\s+(.+?)\s*#*\s*|((?:场景\s*[0-9一二三四五六七八九十]+|scene\s*\d+)\s*[:：.、].+))$', re.I)
DIRECTIVE = re.compile(r'^\s*(?:[-*+]\s+)?(?:\*\*)?(NPC|人物|公开线索|线索|DM\s*暗线|暗线|幕后真相|被动低语|危机时钟|时钟|战斗|物件|奖励)(?:\*\*)?\s*[:：]\s*(?:\*\*)?(.+)$', re.I)
CONFLICT = re.compile(r'战斗|交战|伏击|遭遇|守卫|巢穴|决战|冲突|袭击|ambush|battle|combat|boss|fight', re.I)
THEMES = {
    'dungeon': ('stone', 'brazier', 'chandelier', 'npc-guard-v1', '调查', '石缝与灰尘'),
    'mine': ('underground', 'oil_barrel', 'barricade', 'npc-blacksmith-v1', '察觉', '支架与矿尘'),
    'forest': ('woodland', 'barricade', 'brazier', 'npc-hunter-v1', '求生', '枝叶与足迹'),
    'ruins': ('stone', 'chandelier', 'alarm_bell', 'npc-scholar-v1', '历史', '残碑与印记'),
}
ENVIRONMENTS = [
    (r'酒馆|客栈|tavern|inn\b', 'tavern'), (r'码头|港口|harbor|harbour', 'harbor'),
    (r'村庄|街市|聚落|town|village', 'settlement'), (r'森林|林地|forest|woods', 'woodland'),
    (r'矿井|地底|矿道|mine|tunnel', 'underground'), (r'洞窟|洞穴|cave', 'cave'),
    (r'营地|camp', 'camp'),
]
PROP_ALIASES = {
    'brazier': ('火盆', 'brazier'), 'chandelier': ('吊灯', 'chandelier'), 'oil_barrel': ('油桶', 'oil_barrel'),
    'barricade': ('木掩体', '路障', 'barricade'), 'alarm_bell': ('警钟', 'alarm_bell'),
}
SKILLS = {**{key: key for key in SKILL_LABELS}, **{label: key for key, label in SKILL_LABELS.items()}}
# Compact 2014 stat blocks using only abilities already supported by the encounter engine.
MONSTERS = {
    'goblin': ('哥布林', 'humanoid', 7, 15, '1/4', (8, 14, 10, 10, 8, 8), '弯刀', 4, '1d6+2', 'slashing'),
    'skeleton': ('骷髅', 'undead', 13, 13, '1/4', (10, 14, 15, 6, 8, 5), '短剑', 4, '1d6+2', 'piercing'),
    'bandit': ('盗匪', 'humanoid', 11, 12, '1/8', (11, 12, 12, 10, 10, 10), '弯刀', 3, '1d6+1', 'slashing'),
    'ogre': ('食人魔', 'giant', 59, 11, '2', (19, 8, 16, 5, 7, 7), '巨棒', 6, '2d8+4', 'bludgeoning'),
}


@dataclass
class SceneDraft:
    name: str
    prose: list[str] = field(default_factory=list)
    directives: dict[str, list[str]] = field(default_factory=dict)

    @property
    def text(self):
        return '\n'.join(self.prose).strip()[:14000]

    def add(self, line):
        match = DIRECTIVE.match(line)
        if match:
            key, value = match.groups()
            self.directives.setdefault(re.sub(r'\s+', '', key).lower(), []).append(value.strip())
        elif line.strip():
            self.prose.append(line.strip())

    def values(self, *keys):
        return [value for key in keys for value in self.directives.get(key, [])]


def _scene_drafts(outline):
    lines = outline.splitlines()
    headings = [(index, HEADING.match(line)) for index, line in enumerate(lines) if HEADING.match(line)]
    if headings and headings[0][1][1] == '#' and any(match[1] == '##' for _, match in headings[1:]):
        headings = headings[1:]
    if len(headings) >= 2:
        prefix = SceneDraft('')
        for line in lines[:headings[0][0]]:
            if not HEADING.match(line):
                prefix.add(line)
        scenes = []
        for number, (start, match) in enumerate(headings[:8]):
            title = (match[2] or match[3]).strip()[:100]
            end = headings[number + 1][0] if number + 1 < min(8, len(headings)) else len(lines)
            draft = SceneDraft(title or f'场景 {number + 1}')
            for line in lines[start + 1:end]:
                draft.add(line)
            scenes.append(draft)
        for key, values in prefix.directives.items():
            scenes[0].directives.setdefault(key, []).extend(values)
        if prefix.text:
            scenes[0].prose.insert(0, prefix.text)
        return scenes

    merged = SceneDraft('')
    for line in lines:
        match = HEADING.match(line)
        merged.add((match[2] or match[3]) if match else line)
    segments = [part.strip() for part in re.split(r'(?<=[。！？!?])\s*|\n+', merged.text) if part.strip()]
    scenes = [SceneDraft(name) for name in ('序幕调查', '危机升级', '终局决战')]
    for index, part in enumerate(segments):
        scenes[min(2, index * 3 // len(segments))].add(part)
    for key, values in merged.directives.items():
        target = scenes[-1] if key in {'战斗', '物件', '奖励'} else scenes[1] if key in {'时钟', '危机时钟'} else scenes[0]
        target.directives[key] = values
    return scenes


def _scene_visual(text, theme):
    environment = next((env for pattern, env in ENVIRONMENTS if re.search(pattern, text, re.I)), THEMES[theme][0])
    asset = next(item for item in SCENE_ART_CATALOG['assets'] if item['environment'] == environment)
    return {'environment': environment, 'asset_id': asset['id']}


def _fixture_npcs(draft, scene_id, theme, number):
    names = []
    for value in draft.values('npc', '人物')[:2]:
        name = re.split(r'[:：，,。；;（(]', value, maxsplit=1)[0].strip()
        if name:
            names.append((name[:40], value[:360]))
    if not names:
        names = [(['守夜人伊芙', '向导洛恩', '档案员米拉'][number % 3],
                  '本地知情人，愿意说明刚刚发生的异状。')]
    return [
        {'entity_id': f'{scene_id}-npc-{index}', 'name': name, 'description': hint,
         'visual': {'asset_id': THEMES[theme][3]}}
        for index, (name, hint) in enumerate(names, 1)
    ]


def _authored_whispers(draft, scene_id, theme):
    learned = []
    for line in draft.values('被动低语'):
        match = re.match(r'^([A-Za-z_]+?|[\u4e00-\u9fff]+)\s*(?:DC\s*)?(\d+)?\s*[:：，,\-]\s*(.+)', line, re.I)
        if match:
            key, dc, content = match.groups()
            skill = SKILLS.get(key.lower())
            if skill and content.strip():
                learned.append({'skill': skill, 'dc': max(8, min(25, int(dc or 12))), 'content': content[:440]})
        if len(learned) == 2:
            break
    if not learned:
        text = f'{draft.name}的{THEMES[theme][5]}有被刻意整理过的痕迹。最近经过此地的人试图掩盖来路。'
        learned.append({'skill': SKILLS[THEMES[theme][4]], 'dc': 12, 'content': text})
    return [dict(whisper, id=f'{scene_id}-whisper-{index}') for index, whisper in enumerate(learned, 1)]


def _monster(draft, scene_id, theme, final, level):
    text = ' '.join([draft.name, draft.text, *draft.values('战斗')])
    names = {'哥布林': 'goblin', '骷髅': 'skeleton', '盗匪': 'bandit', '食人魔': 'ogre'}
    kind = next((key for name, key in names.items() if name in text or key in text.lower()), None)
    if kind is None:
        kind = 'ogre' if final and level >= 4 else ('skeleton' if theme in {'dungeon', 'ruins'} else 'bandit')
    name, creature_type, hp, ac, cr, scores, attack, bonus, dice, damage_type = MONSTERS[kind]
    return {
        'id': f'{scene_id}-foe', 'name': name, 'type': creature_type, 'hp': hp, 'ac': ac, 'cr': cr,
        'ability_scores': dict(zip(('str', 'dex', 'con', 'int', 'wis', 'cha'), scores, strict=True)),
        'actions': [{'name': attack, 'type': 'melee_attack', 'attack_bonus': bonus, 'damage_dice': dice, 'damage_type': damage_type}],
        'ai_behavior': {'archetype': 'mindless' if kind == 'skeleton' else 'guard'},
        'visual': {'asset_id': f'monster-{kind}-v1'},
        **({'languages': ['Common'], 'speed': 40} if kind == 'ogre' else {}),
        **({'vulnerabilities': ['bludgeoning'], 'immunities': ['poison'],
            'condition_immunities': ['poisoned', 'exhaustion']} if kind == 'skeleton' else {}),
    }


def _battlefield(draft, theme):
    declared = ' '.join(draft.values('物件')).lower()
    kinds = [key for key, aliases in PROP_ALIASES.items() if any(alias in declared for alias in aliases)]
    if not kinds:
        kinds = list(THEMES[theme][1:3])
    return {
        'theme': theme,
        'cells': [{'x': 9, 'y': 4, 'terrain': 'half_cover', 'label': '可用掩体'},
                  {'x': 10, 'y': 2, 'terrain': 'drop', 'label': '断落边缘',
                   'fall_from_z_ft': 10.0, 'landing_z_ft': 0.0},
                  {'x': 11, 'y': 6, 'terrain': 'difficult', 'label': '散落残片'}],
        'props': [{'x': x, 'y': 5, 'kind': kind} for kind, x in zip(kinds, (6, 12))],
    }


def _crises(drafts, locations):
    events = {}
    for draft, location in zip(drafts, locations, strict=True):
        for line in draft.values('危机时钟', '时钟')[:2]:
            match = re.match(r'^\s*(\d{1,7})\s*(?:分钟|分|min(?:utes?)?)?\s*[:：，,\-]?\s*(.*)', line, re.I)
            minute = max(1, int(match[1])) if match else 20
            description = ((match[2] if match else line).strip() or f'{draft.name}的局势再度升温。')[:300]
            identity = f'crisis-{len(events) + 1}'
            events[identity] = {'id': identity, 'due_minute': minute, 'description': description, 'fired': False,
                'effects': {'facts': [{'id': f'{identity}-report', 'subject_id': location, 'text': description}]}}
    if not events:
        description = f'{drafts[-1].name}传来警讯。守卫开始封锁通往终点的道路。'
        events['crisis-1'] = {'id': 'crisis-1', 'due_minute': 20, 'description': description, 'fired': False,
            'effects': {'facts': [{'id': 'crisis-1-report', 'subject_id': locations[-1], 'text': description}]}}
    return dict(sorted(events.items(), key=lambda item: item[1]['due_minute']))


def _compile_content(request):
    theme = request.battlefield_theme
    drafts = _scene_drafts(request.outline_text)
    scenes, npcs, monsters = [], [], []
    entities, facts = {}, {}
    ids = [f'scene-{index + 1:02}' for index in range(len(drafts))]
    beats = ('观察现场，找出在危机发生前留下的线索。', '追踪线索，查明谁在阻挠通往终点的道路。', '到达封印台，解决眼前的威胁。')
    for index, (draft, location) in enumerate(zip(drafts, ids, strict=True)):
        final = index == len(drafts) - 1
        prose = draft.text or beats[2 if final else min(index, 1)]
        scene_npcs = _fixture_npcs(draft, location, theme, index)
        npcs.extend(scene_npcs)
        for npc in scene_npcs:
            entities[npc['entity_id']] = {'id': npc['entity_id'], 'kind': 'npc', 'name': npc['name'], 'location_id': location}
        entities[location] = {'id': location, 'kind': 'location', 'name': draft.name}
        descriptions = [prose, f"在场人物：{'、'.join(npc['name'] for npc in scene_npcs)}。"]
        scene = {'id': location, 'order': index, 'name': draft.name,
                 'visual': _scene_visual(draft.name + ' ' + prose, theme), 'passive_whispers': _authored_whispers(draft, location, theme)}
        if final or draft.values('战斗', '物件') or CONFLICT.search(draft.name + ' ' + prose):
            monster = _monster(draft, location, theme, final, request.level_min)
            monsters.append(monster)
            count = 1 if monster['cr'] == '2' else max(1, (request.recommended_party_size + 1) // 2)
            scene['battlefield'] = _battlefield(draft, theme)
            scene['combat_start'] = {'party': [{'x': 2 + idx // 3, 'y': 4 + idx % 3} for idx in range(6)],
                'enemies': {monster['id']: [{'x': 15, 'y': 4 + idx} for idx in range(count)]}}
            descriptions.append(f"在此地会遭遇{monster['name']}。")
        if final:
            scene['objective'] = {'id': 'seal-chamber', 'title': '抵达封印台', 'kind': 'reach_zone',
                'resolution': 'automatic', 'cells': [{'x': 17, 'y': y} for y in range(3, 9)],
                'reward_ids': ['loot_gold_0'], 'success_text': '队伍抵达封印台，遏止了蔓延的危机。'}
            descriptions.append('与同伴一同抵达东侧封印台，便可遏止危机。')
        scene['description'] = '\n'.join(descriptions)
        scenes.append(scene)
        for scope, values in [
            ('party', draft.values('公开线索', '线索') or [f'{scene_npcs[0]["name"]}看见有人匆忙离开{draft.name}。']),
            ('dm', draft.values('dm暗线', 'dm 暗线', '暗线', '幕后真相') or [f'{draft.name}的异状始于有人私下转移守备。等玩家调查后再揭露。']),
        ]:
            for number, value in enumerate(values[:4], 1):
                identity = f'{location}-{scope}-{number}'
                facts[identity] = {'id': identity, 'subject_id': location, 'text': value[:700], 'visibility': {'scope': scope}}
    events = _crises(drafts, ids)
    milestones = []
    if request.level_max >= 2:
        first_event = next(iter(events))
        milestones.append({'id': 'trace-the-crisis', 'title': '查明危机', 'target_level': min(request.level_max, request.level_min + 1),
            'requirements': [{'kind': 'fact', 'subject_id': f'{first_event}-report'}]})
    authored_rewards = [name[:90] for draft in drafts for name in draft.values('奖励')[:2] if name.strip()]
    return {
        'setting': drafts[0].text or f'冒险从{scenes[0]["name"]}开始。',
        'plot_summary': '队伍沿着' + '、'.join(draft.name for draft in drafts) + '调查危机，在封印台阻止危机蔓延。',
        'tone': request.tone.strip() or '暗黑悬疑奇幻',
        'level_min': request.level_min, 'level_max': request.level_max, 'recommended_party_size': request.recommended_party_size,
        'scenes': scenes, 'npcs': npcs, 'monsters': monsters,
        'key_rewards': ['25 gp', *authored_rewards[:8]],
        'gameplay_world': {'entities': entities, 'facts': facts, 'events': events},
        'gameplay_milestones': milestones,
    }


def compile_outline_to_authored_module(request: ModuleStudioCompileRequest) -> ModuleStudioCompileResponse:
    raw = {'format': 'ai-dnd-5e.module', 'schema_version': 1, 'ruleset_id': 'dnd5e-2014',
           'name': request.name, 'content': _compile_content(request)}
    module = parse_authored_module(json.dumps(raw, ensure_ascii=False).encode('utf-8'))
    content = module.content
    world = content.gameplay_world
    graph = build_location_graph_from_module(content.model_dump(mode='json'))
    return ModuleStudioCompileResponse(module_package=module, topology={
        'scenes': [
            {'id': scene.id, 'name': scene.name, 'order': scene.order, 'has_combat': scene.combat_start is not None,
             'prop_kinds': [prop.kind for prop in scene.battlefield.props] if scene.battlefield else [],
             'whisper_skills': [whisper.skill for whisper in scene.passive_whispers],
             'npc_names': [npc.name for npc in world.entities.values() if npc.kind == 'npc' and npc.location_id == scene.id]}
            for scene in content.scenes],
        'edges': [{'source': edge['from'], 'target': edge['to']} for edge in graph['edges']],
        'crisis_events': [event.model_dump(include={'id', 'due_minute', 'description'}) for event in world.events.values()],
        'clue_layers': {f'{scope}_count': sum(fact.visibility.scope == scope for fact in world.facts.values())
                        for scope in ('party', 'dm')},
        'monster_count': len(content.monsters), 'reward_count': len(content.key_rewards),
    })
