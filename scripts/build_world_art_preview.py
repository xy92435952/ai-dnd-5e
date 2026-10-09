"""Render the portable monster/NPC library using its asset catalog."""
from pathlib import Path
import html
import json

ROOT = Path(__file__).resolve().parents[1]
LIBRARY = ROOT / 'frontend/public/assets/world-library-v1'
FAMILIES = {'goblinoid': '地精类', 'humanoid': '人形生物', 'undead': '不死生物', 'beast': '野兽', 'giant': '巨人类', 'ooze': '软泥怪', 'monstrosity': '奇异怪物', 'civilian': '城镇与旅途人物'}


def build_preview():
    catalog = json.loads((LIBRARY / 'catalog.json').read_text(encoding='utf-8'))
    assets = catalog['assets']
    cards = []
    for asset in assets:
        crop = asset['crop']
        style = f"--x:{crop['x'] * 100}%;--y:{crop['y'] * 100}%;--zoom:{crop['zoom']}"
        label, aid = html.escape(asset['label']), html.escape(asset['id'], quote=True)
        family = FAMILIES[asset['family']]
        cards.append(f'<article data-id="{aid}" data-kind="{asset["kind"]}" data-family="{asset["family"]}" data-search="{html.escape(asset["label"] + " " + asset["key"] + " " + family, quote=True)}" style="{style}"><button class="art-open" type="button" aria-label="查看{label}立绘"><img class="full" src="{aid}.webp" alt="{label}基础立绘" loading="lazy"></button><div class="caption"><div><h2>{label}</h2><small>{family}</small></div><span class="token"><img src="{aid}.webp" alt="{label}头像裁切"></span></div></article>')
    data = json.dumps(assets, ensure_ascii=False).replace('<', '\\u003c')
    template = (ROOT / 'scripts/templates/world-art-preview.html').read_text(encoding='utf-8')
    return template.replace('<!-- ART_CARDS -->', '\n'.join(cards)).replace('/* ART_DATA */ []', data)


if __name__ == '__main__':
    path = LIBRARY / 'preview.html'
    path.write_text(build_preview(), encoding='utf-8')
    print(path)
