"""Only the two reviewed pages can use the explicit user-source exception."""
from copy import deepcopy
import json
from pathlib import Path

import pytest

from services.spell_component_service import build_component_index
from services.spell_casting_time_service import build_casting_index


@pytest.mark.parametrize('kind,builder', [('component', build_component_index), ('casting', build_casting_index)])
@pytest.mark.parametrize('tamper', [None, 'official_label', 'page', 'sha256', 'provenance'])
def test_translation_source_cannot_be_promoted_or_substituted(kind, builder, tamper):
    file = 'spell_components_2014.json' if kind == 'component' else 'spell_casting_2014.json'
    document = json.loads((Path(__file__).resolve().parents[2] / 'data' / file).read_text('utf-8'))
    row = next(r for r in document['entries'] if r['spell_id'] == '5e_2014:spell:chromatic-orb')
    source = (document['sources'] if kind == 'component' else document['additional_sources'])[row['source_key']]
    if tamper == 'official_label':
        row['verification'] = f'official_{kind}_header_only'
    elif tamper == 'page':
        row['source_url'] = row['source_url'].replace('175', '218')
    elif tamper == 'sha256':
        source['sha256'] = 'unreviewed-document'
    elif tamper == 'provenance':
        source['provenance'] = 'official'
    before = deepcopy(document)
    if tamper:
        with pytest.raises(ValueError):
            builder(document)
    else:
        result = builder(document)
        assert result[row['spell_id']]['verification'] == f'user_provided_translation_{kind}_header'
    assert document == before
