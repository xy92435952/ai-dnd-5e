"""Author-facing checks, without guessing missing rules or gating play on art."""
from services.module_content import get_module_content


def module_preflight(module, assets):
    parsed = get_module_content(module)
    issues = []
    if module.parse_status != 'done':
        issues.append({'level': 'error', 'text': '模组解析尚未完成。'})
    if not isinstance(parsed.get('scenes'), list) or not parsed['scenes']:
        issues.append({'level': 'error', 'text': '缺少开场场景，请补充后重新导入。'})
    elif not isinstance(parsed['scenes'][0], dict) or not any(
        isinstance(parsed['scenes'][0].get(key), str) and parsed['scenes'][0][key].strip()
        for key in ('description', 'summary', 'text', 'name', 'title')
    ):
        issues.append({'level': 'error', 'text': '开场场景为空或格式异常，请补充后重新导入。'})
    for section, label in [('scenes', '场景'), ('npcs', '人物'), ('monsters', '怪物')]:
        collection = parsed.get(section)
        for index, item in enumerate(collection if isinstance(collection, list) else []):
            if not isinstance(item, dict):
                issues.append({'level': 'warning', 'text': f'{label}第 {index + 1} 项格式异常，请检查原文。'})
                continue
            if section == 'scenes' and not item.get('art_description'):
                issues.append({'level': 'warning', 'text': f'{item.get("name") or label}：尚未单独填写公开外观描述，配图前请检查是否包含剧透。'})
            if section == 'monsters' and not (item.get('actions') and (item.get('hp') or item.get('hp_max'))):
                issues.append({'level': 'warning', 'text': f'{item.get("name") or label}：缺少明确的生命值或动作，请核对战斗数据。'})
    ready = sum(a.status in ('ready', 'reused') for a in assets)
    return {'playable': not any(i['level'] == 'error' for i in issues),
            'art_ready': ready, 'art_total': len(assets), 'issues': issues[:100],
            'scope': '结构检查不能替代规则审校；配图未完成不阻止开局。'}
