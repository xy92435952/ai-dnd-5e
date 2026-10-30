"""Collect public official index metadata, never gated spell descriptions.

Run explicitly with --output and --cache. Audit generation is offline and does
not run this network collector. Filters are the observed public form values:
legacy Wizard=8, PHB2014=2, Xanathar=27, Tasha=67, levels=0..4.
"""
import argparse
from collections import Counter
import hashlib
import html
import json
from pathlib import Path
import re
from urllib.parse import parse_qs, urlencode, urljoin, urlsplit
from urllib.request import Request, urlopen

BOOKS = {'PHB2014': '2', 'XGE': '27', 'TCE': '67'}
SCHOOLS = {'abjuration', 'conjuration', 'divination', 'enchantment',
           'evocation', 'illusion', 'necromancy', 'transmutation'}


def clean(value):
    return ' '.join(html.unescape(re.sub(r'<[^>]+>', ' ', value)).split())


def parse_page(document):
    rows = []
    for block in re.split(r'<div class="info"(?=\s)', document)[1:]:
        if 'data-type="spells"' not in block.split('>', 1)[0]:
            continue
        block = block.split('<div class="row fav-indicator">', 1)[0]
        link = re.search(r'<a href="(/spells/[^"?]+)" class="link">([^<]+)</a>', block)
        school = re.search(r'<div class="school ([a-z]+)">', block)
        level = re.search(r'<div class="row spell-level">\s*<span>([^<]+)</span>', block)
        assert link and school and level, 'Public index layout changed'
        assert school[1] in SCHOOLS
        label = clean(level[1])
        num = 0 if label == 'Cantrip' else int(re.match(r'\d+', label)[0])
        assert 0 <= num <= 4, 'Level filter not honored'
        row = {'name_en': html.unescape(link[2]), 'level': num,
               'school_en': school[1], 'url': urljoin('https://www.dndbeyond.com', link[1]),
               'legacy_badge': 'id="legacy-badge"' in block}
        for key in ('cast-time', 'duration', 'range', 'attack-save'):
            match = re.search(r'<div class="row spell-' + key + r'">(.*?)</div>', block, re.S)
            assert match, f'Missing public metadata: {key}'
            row[key.replace('-', '_')] = clean(match[1])
        rows.append(row)
    assert rows, 'Empty page or access challenge; no silent acceptance'
    links = re.findall(r'<a href="([^"]+)" rel="next" data-next-page>', document)
    next_url = urljoin('https://www.dndbeyond.com', html.unescape(links[0])) if links else None
    return rows, next_url


def verify_url(url, source):
    parsed = urlsplit(url)
    query = parse_qs(parsed.query)
    assert parsed.netloc == 'www.dndbeyond.com' and parsed.path == '/spells'
    assert query.get('filter-class') == ['8']
    assert query.get('filter-source') == [source]
    assert sorted(query.get('filter-level', [])) == ['0', '1', '2', '3', '4']


def verify_document_filters(document, source):
    # A correct requested URL alone cannot prove a cache/server honored it.
    for key, expected in {'filter-class': ['8'], 'filter-source': [source],
                          'filter-level': ['0', '1', '2', '3', '4']}.items():
        select = re.search(r'<select[^>]*id="' + key + r'"[^>]*>(.*?)</select>', document, re.S)
        assert select, f'Missing filter form: {key}'
        selected = []
        for attrs in re.findall(r'<option([^>]*)>', select[1], re.S):
            if re.search(r'\bselected(?:\s|=|$)', attrs):
                selected.append(re.search(r'value="([^"]*)"', attrs)[1])
        assert sorted(selected) == sorted(expected), f'Filter not honored: {key}'


def collect(cache):
    books = {}
    cache.mkdir(parents=True, exist_ok=True)
    for book, source in BOOKS.items():
        url = 'https://www.dndbeyond.com/spells?' + urlencode([
            ('filter-class', '8'), ('filter-source', source),
            *(('filter-level', str(level)) for level in range(5))])
        pages, rows, visited = [], [], set()
        while url:
            verify_url(url, source)
            assert url not in visited and len(visited) < 30, 'Pagination cycle/unbounded collection'
            visited.add(url)
            path = cache / f'{book}-page-{len(pages) + 1}.html'
            if path.exists():
                raw = path.read_bytes()
            else:
                request = Request(url, headers={'User-Agent': 'Mozilla/5.0'})
                with urlopen(request, timeout=30) as response:
                    verify_url(response.url, source)
                    raw = response.read()
                path.write_bytes(raw)
            document = raw.decode('utf-8')
            verify_document_filters(document, source)
            page_rows, next_url = parse_page(document)
            for row in page_rows:
                row['index_page'] = len(pages) + 1
            rows.extend(page_rows)
            pages.append({'url': url, 'sha256': hashlib.sha256(raw).hexdigest(),
                          'count': len(page_rows), 'next_url': next_url})
            url = next_url
        assert len({row['url'] for row in rows}) == len(rows), 'Duplicate result across pages'
        books[book] = {'source_filter': source, 'class_filter': '8', 'pages': pages,
                       'level_counts': dict(sorted(Counter(row['level'] for row in rows).items())),
                       'rows': sorted(rows, key=lambda row: (row['level'], row['name_en']))}
    return {'rules_target': '5e_2014', 'observed_on': '2026-10-30',
            'scope': 'Public official Wizard 0-4 index metadata; source-filter membership, not full rule text.',
            'limits': ['Named/SRD aliases may occur twice; audit must normalize identities.',
                       'Tasha optional class-list additions require separate class-feature verification.',
                       'No 2024 descriptions, account data or gated content collected.'],
            'books': books}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--cache', type=Path, required=True)
    args = parser.parse_args()
    report = collect(args.cache)
    args.output.write_text(json.dumps(report, ensure_ascii=False, indent=2) + '\n', encoding='utf-8', newline='\n')
    print(json.dumps({book: {'count': len(data['rows']), 'levels': data['level_counts']}
                      for book, data in report['books'].items()}, ensure_ascii=False))


if __name__ == '__main__':
    main()
