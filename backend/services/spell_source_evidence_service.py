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
