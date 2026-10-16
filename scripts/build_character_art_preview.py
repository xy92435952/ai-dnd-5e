"""Build the portable portrait contact sheet from the shared catalog (stdlib only)."""
from pathlib import Path
import html
import json

ROOT = Path(__file__).resolve().parents[1]


def build_preview():
    catalog = json.loads((ROOT / 'backend/data/character_art_catalog.json').read_text(encoding='utf-8'))
    assets = catalog['assets']
    cards = []
    for asset in assets:
        path = html.escape(Path(asset['path']).name, quote=True)
        label = html.escape(asset['label'])
        race = {"human": "人类", "elf": "精灵"}.get(asset["race"], asset["race"])
        cards.append(f'<article data-class="{asset["class"]}" data-gender="{asset["gender"]}"><a href="{path}" target="_blank" rel="noopener"><img class="full" src="{path}" alt="{race} · {label}" loading="lazy"></a><div class="caption"><div><h2>{label}</h2><small>{race} · 基础形象</small></div><span class="token"><img src="{path}" alt="{label}头像裁切"></span></div></article>')
    classes = dict((a['class'], a['label'].split(' · ')[0]) for a in assets)
    options = ''.join(f'<option value="{key}">{html.escape(label)}</option>' for key, label in classes.items())
    page = '''<!doctype html><html lang="zh-CN"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>冒险者基础立绘</title>
<style>*{box-sizing:border-box}body{margin:0;background:#101c20;color:#ece1cd;font:15px/1.65 system-ui,sans-serif}main{max-width:1440px;margin:auto;padding:40px 32px}header{border-bottom:1px solid #766642;padding-bottom:22px;margin-bottom:24px}header>span{font-size:12px;letter-spacing:3px;color:#c9b58e}h1{font:normal 36px/1.3 Georgia,serif;margin:12px 0}p{color:#b6bbb2;max-width:880px}a{color:#dfc78f;text-decoration:none}nav{display:flex;gap:18px;flex-wrap:wrap}.filters{display:flex;gap:16px;align-items:center;flex-wrap:wrap;margin:24px 0}label{display:flex;align-items:center;gap:8px}select{padding:9px 12px;border:1px solid #8d8059;background:#1d2b2e;color:#ece1cd;border-radius:6px;min-height:42px}#count{color:#b5b8ab}.gallery{display:grid;grid-template-columns:repeat(6,minmax(0,1fr));gap:16px}article{border:1px solid #85744869;border-radius:10px;overflow:hidden;background:#1b292b}article[hidden]{display:none}.full{display:block;aspect-ratio:2/3;width:100%;object-fit:cover}.caption{display:flex;align-items:center;justify-content:space-between;padding:12px 9px;gap:5px}h2{font-size:13px;margin:0}small{font-size:11px;color:#9ca99e}.token{width:42px;height:42px;flex:0 0 42px;border:2px solid #baa373;border-radius:50%;overflow:hidden;display:block}.token img{width:100%;height:100%;object-fit:cover;object-position:50% 0;transform:scale(1.8);transform-origin:50% 0}footer{margin-top:32px;border-top:1px solid #766642;padding-top:16px;color:#abb5ae;font-size:13px}a:focus-visible,select:focus-visible{outline:2px solid #f3d594;outline-offset:3px}@media(max-width:1000px){.gallery{grid-template-columns:repeat(4,minmax(0,1fr))}}@media(max-width:620px){main{padding:24px 16px}h1{font-size:28px}.gallery{grid-template-columns:repeat(2,minmax(0,1fr));gap:10px}.caption{padding:9px 7px}.token{width:34px;height:34px;flex-basis:34px}.filters{align-items:stretch;gap:10px}.filters label{flex:1;flex-direction:column;align-items:stretch}}</style>
<main><header><span>CHARACTER LIBRARY</span><h1>十二种道路，多种面孔</h1><p>十二职业各一男一女的角色基础立绘。点击图片查看完整尺寸；右下角为默认头像与棋子裁切。创建角色或编辑角色卡时即可使用，也支持导入自己的角色形象。</p><nav><a href="/token-art">职业纹章与棋子</a><a href="/scene-art">场景插画</a><a href="prompts.json" download>生成提示词</a></nav></header>
<div class="filters"><label>职业<select id="class"><option value="all">全部职业</option>OPTIONS</select></label><label>形象<select id="gender"><option value="all">男女全部</option><option value="male">男性</option><option value="female">女性</option></select></label><span id="count" aria-live="polite">26 / 26 张</span></div>
<section class="gallery" aria-label="角色基础立绘">CARDS</section><footer>内置 image_gen 逐图生成 · 800 × 1200 WebP · PNG 原稿位于 originals/ · 2026-10-16<br>全种族计划：9 个基础种族 × 12 职业 × 男女各一张，共 216 张；已有人类 24 张与精灵 2 张，其余 190 张列入待办。图片中的装备与特效仅用于人物表现，不授予游戏物品、法术或属性。</footer></main>
<script>const cls=document.getElementById('class'),gender=document.getElementById('gender'),cards=[...document.querySelectorAll('article')];function filter(){let shown=0;for(const card of cards){card.hidden=!((cls.value==='all'||card.dataset.class===cls.value)&&(gender.value==='all'||card.dataset.gender===gender.value));if(!card.hidden)shown++}document.getElementById('count').textContent=shown+' / '+cards.length+' 张'}cls.addEventListener('change',filter);gender.addEventListener('change',filter);</script></html>'''
    return page.replace('OPTIONS', options).replace('CARDS', '\n'.join(cards))


if __name__ == '__main__':
    path = ROOT / 'frontend/public/assets/character-library-v1/preview.html'
    path.write_text(build_preview(), encoding='utf-8')
    print(path)
