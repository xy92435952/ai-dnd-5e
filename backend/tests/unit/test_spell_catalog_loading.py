"""Source metadata must not silently replace the catalog with legacy fallback."""
from io import StringIO
from unittest.mock import mock_open

from services.spell_service import _load_spell_registry


def test_source_url_and_literal_slashes_survive_comment_removal(monkeypatch):
    document = '''[
      // Source notes are whole-line comments.
      {"name":"审计法术", "name_en":"Audit Spell", "level":1,
       "source_url":"https://www.dndbeyond.com/sources/dnd/basic-rules-2014/spells",
       "desc":"Keep // inside a string, including escaped \\"text\\"."}
    ]'''
    monkeypatch.setattr('builtins.open', lambda *args, **kwargs: StringIO(document))
    result = _load_spell_registry()
    assert set(result) == {'审计法术'}
    assert result['审计法术']['source_url'].startswith('https://')
    assert 'Keep // inside' in result['审计法术']['desc']


def test_existing_catalog_comment_format_remains_supported(monkeypatch):
    monkeypatch.setattr('builtins.open', mock_open(read_data='[\n  // heading\n  {"name":"Example", "level":0}\n]'))
    assert _load_spell_registry() == {'Example': {'level': 0}}
