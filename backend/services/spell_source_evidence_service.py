"""Explicit source exceptions for headers checked in the user's PHB translation.

This records provenance honestly. It does not turn arbitrary community pages or
unreviewed translated entries into verified execution or official sources.
"""
PHB_TRANSLATION_URL = 'user-provided:phb2014-zh-v1.6'
PHB_TRANSLATION_SHA256 = '049eb209b7b72d2a74e93ca39623e8f815a3b13753fa64eb44561146365a722f'
PHB_TRANSLATION_PAGES = {
    '5e_2014:spell:chromatic-orb': 175,
    '5e_2014:spell:ray-of-sickness': 218,
}


def reviewed_translation_header(row, source, *, kind):
    page = PHB_TRANSLATION_PAGES.get(row.get('spell_id'))
    return bool(page and row.get('verification') == f'user_provided_translation_{kind}_header'
        and row.get('source_url') == f'{PHB_TRANSLATION_URL}#page={page}'
        and source.get('url') == PHB_TRANSLATION_URL
        and source.get('sha256') == PHB_TRANSLATION_SHA256
        and source.get('provenance') == 'user_provided_community_translation'
        and source.get('review_batch') == 144)


# The original English book is readable through these third-party hosts, not
# an official download and not the separately authorized PHB translation.
# No hash of an incomplete PDF download is presented as a complete book hash.
XGE_ORIGINAL_BOOK_153 = {
    'url': 'https://fliphtml5.com/fqnlh/lnee/D%26amp%3BD_5E_-_Xanathar%26%2339%3Bs_Guide_to_Everything/170/',
    'corroborating_url': 'https://www.scribd.com/document/509289488/Core-Book-4-Xanathar-s-Guide-to-Everything',
    'provenance': 'third_party_hosted_original_book',
    'book': "Xanathar's Guide to Everything",
    'printing': 'First Printing, November 2017',
    'printed_page': 169,
    'online_page': 170,
    'errata_url': 'https://media.wizards.com/2020/dnd/downloads/XGtE-Errata.pdf',
    'errata_review': 'no_toll_the_dead_entry',
    'review_batch': 153,
    'verification_report': 'chat:outputs/ai-dnd-e01-toll-153/c-rules-audit.json',
    'verification_report_sha256': 'f470ea22f6210840a803aa7e09a46b3adfe844048a41897c0ae3f35e039f7dc9',
}


def reviewed_original_book_header(row, source, *, kind):
    if kind not in {'component', 'casting'}:
        return False
    facts = {'components': ['V', 'S'], 'material_text': None} if kind == 'component' else {
        'casting_time': '1 action', 'ritual': False, 'kind': 'action', 'rounds': None}
    return bool(row.get('spell_id') == '5e_2014:spell:toll-the-dead'
        and row.get('rules_version') == '5e_2014' and type(row.get('level')) is int and row['level'] == 0
        and row.get('source_key') == 'xge_original_book_153'
        and row.get('verification') == f'third_party_hosted_original_book_{kind}_header'
        and row.get('source_url') == XGE_ORIGINAL_BOOK_153['url']
        and all(source.get(key) == value for key, value in XGE_ORIGINAL_BOOK_153.items())
        and all(key in row and row[key] == value for key, value in facts.items()))
