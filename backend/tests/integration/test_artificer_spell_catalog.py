from collections import Counter

from services.artificer_spell_list_service import ArtificerSpell, _spell_index, artificer_spell_entry
from services.spell_service import SPELL_REGISTRY


def test_tce_base_ranks_and_erratum():
    index = _spell_index()
    assert Counter(spell.rank for spell in index.values()) == {0: 23, 1: 18, 2: 21, 3: 15, 4: 11, 5: 7}
    assert Counter(spell.book for spell in index.values()) == {'PHB2014': 73, 'XGE': 15, 'TCE': 7}
    assert {name for name, spell in index.items() if spell.ritual} == {
        'alarm', 'detect magic', 'identify', 'purify food and drink', 'magic mouth',
        'skywrite', 'water breathing', 'water walk',
    }
    assert index['disguise self'] == ArtificerSpell(1, 'PHB2014', False)
    assert index['summon construct'] == ArtificerSpell(4, 'TCE', False)
    assert not {'shield', 'magic missile', 'minor illusion', 'homunculus servant', 'elementalism'} & index.keys()


def test_catalog_entry_checks_version_and_rank_before_matching():
    assert artificer_spell_entry('易容术', {'name_en': 'Disguise Self', 'level': 1}) == ArtificerSpell(1, 'PHB2014', False)
    for invalid in (
        {'name_en': 'Disguise Self', 'level': 1, 'rules_version': '5e_2024'},
        {'name_en': 'Disguise Self', 'level': 2},
        {'name_en': 'Disguise Self', 'level': True},
        {'name_en': 'Shield', 'level': 1, 'classes': ['Artificer']},
    ):
        assert artificer_spell_entry('易容术', invalid) is None


async def test_native_class_catalog_filters_ranks_and_keeps_runtime_support(client):
    public_response = await client.get('/game/spells')
    rows = {row['name_en']: row for row in public_response.json()}
    response = await client.get('/game/spells/class/Artificer')
    assert response.status_code == 200
    class_rows = {row['name_en']: row for row in response.json()}
    assert class_rows['Disguise Self'] == rows['Disguise Self']
    assert class_rows['Stoneskin']['support']['status'] == 'unsupported'
    assert 'Artificer' not in SPELL_REGISTRY[rows['Disguise Self']['name']]['classes']
    assert {'Shield', 'Magic Missile', 'Minor Illusion', 'Tasha\'s Caustic Brew'}.isdisjoint(class_rows)

    first_rank = await client.get('/game/spells/class/奇械师', params={'max_level': 1})
    assert first_rank.status_code == 200
    assert first_rank.json() == [row for row in response.json() if row['level'] <= 1]
    assert {row['name_en'] for row in first_rank.json()} >= {'Disguise Self', 'Mending', 'Absorb Elements'}

    cantrips = await client.get('/game/spells/class/Artificer', params={'max_level': 0})
    assert cantrips.status_code == 200
    assert cantrips.json() == [row for row in response.json() if row['level'] == 0]
