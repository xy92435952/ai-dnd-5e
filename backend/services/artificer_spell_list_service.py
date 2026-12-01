"""TCE spell list membership, independent of the spell's execution status."""
import json
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

from services.spell_identity_service import identity_for_catalog_spell


@dataclass(frozen=True)
class ArtificerSpell:
    rank: int
    book: str
    ritual: bool


def _title(value):
    return ' '.join(value.replace('’', "'").split()).casefold()


@lru_cache(maxsize=1)
def _spell_index():
    path = Path(__file__).resolve().parents[1] / 'data/artificer_spell_list_2014.json'
    document = json.loads(path.read_text(encoding='utf-8'))
    if document['manifest_version'] != 1 or document['rules_version'] != '5e_2014':
        raise ValueError('Unsupported Artificer spell list')
    if set(document['levels']) != {str(level) for level in range(6)}:
        raise ValueError('Artificer spell list must cover cantrips through fifth level')
    if set(document['spell_books']) != {'XGE', 'TCE'}:
        raise ValueError('Unexpected Artificer spell source book')
    book_by_name = {}
    for book, names in document['spell_books'].items():
        for name in names:
            if name in book_by_name:
                raise ValueError(f'Duplicate Artificer spell source: {name}')
            book_by_name[name] = book
    rituals = set(document['rituals'])
    index = {}
    published_names = set()
    for level, names in document['levels'].items():
        for name in names:
            key = _title(name)
            if key in index:
                raise ValueError(f'Duplicate Artificer spell: {name}')
            published_names.add(name)
            index[key] = ArtificerSpell(int(level), book_by_name.get(name, 'PHB2014'), name in rituals)
    if (set(book_by_name) | rituals) - published_names:
        raise ValueError('Artificer source or ritual refers to a spell outside the class list')
    return index


def artificer_spell_entry(name: str, spell: dict) -> ArtificerSpell | None:
    """Return the book rank, publication, and ritual tag for this runtime entry."""
    if spell.get('rules_version', '5e_2014') != '5e_2014':
        return None
    index = _spell_index()
    entry = index.get(_title(spell.get('name_en') or name))
    if entry is None and (identity := identity_for_catalog_spell(name, spell)):
        entry = index.get(_title(identity['canonical_name']))
    if entry and type(spell.get('level')) is int and spell['level'] == entry.rank:
        return entry
    return None


def artificer_spell_rank_limit(class_level):
    from services.dnd_rules import get_spell_slots

    # All ranks up to the highest unlocked Artificer slot have positive capacity.
    return len(get_spell_slots('Artificer', class_level))


def preparable_artificer_spells(spell_service, class_level, policy):
    """Use the character's Artificer table, never spell slots from another class."""
    from services.spell_source_policy_service import source_policy

    rank = artificer_spell_rank_limit(class_level)
    allowed_books = source_policy(policy).allowed_books
    return [spell['name'] for spell in spell_service.get_for_class('Artificer', rank)
            if spell['level'] > 0 and artificer_spell_entry(spell['name'], spell).book in allowed_books]
