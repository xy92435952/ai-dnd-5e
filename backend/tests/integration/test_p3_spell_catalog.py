"""The actual catalog response must preserve the two reviewed source exceptions."""
import pytest


@pytest.mark.parametrize('url', ['/game/spells', '/game/spells/class/Wizard'])
async def test_catalog_exposes_reviewed_translation_without_claiming_official(client, url):
    response = await client.get(url)
    assert response.status_code == 200, response.text
    spells = {row['name_en']: row for row in response.json()}
    for name in ('Chromatic Orb', 'Ray of Sickness'):
        metadata = spells[name]['component_definition']
        assert metadata['verification'] == 'user_provided_translation_component_header'
        assert metadata['source_url'].startswith('user-provided:phb2014-zh-v1.6#page=')
    assert spells['Shield']['component_definition']['verification'] == 'official_component_header_only'
