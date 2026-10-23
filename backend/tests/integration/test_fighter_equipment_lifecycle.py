"""Equipment commands preserve fighter growth, resources and the campaign rules."""
from copy import deepcopy
from uuid import uuid4

import pytest

from api.auth import create_token
from services.dnd_rules import calc_derived

pytestmark = pytest.mark.integration


@pytest.mark.parametrize('primary,secondary', [('Defense', 'Archery'), ('Archery', 'Defense')])
async def test_champion_equipment_and_legacy_reads_preserve_growth(client, db_session, sample_session,
        sample_character, sample_user, primary, secondary):
    hero, session = sample_character, sample_session
    hero.char_class, hero.subclass, hero.level = 'Fighter', 'Champion', 10
    hero.fighting_style = primary
    hero.ability_scores = dict(str=16, dex=14, con=14, int=10, wis=12, cha=8)
    hero.class_resources = {'feature_choices': {'additional_fighting_style': secondary},
        'second_wind_remaining': 0, 'action_surge_remaining': 0, 'indomitable_remaining': 0}
    hero.equipment = {'armor': [{'name': 'Chain Mail', 'equipped': True}],
        'shield': {'name': 'Shield', 'equipped': False}}
    hero.derived = {**calc_derived('Fighter', 10, hero.ability_scores, hero.subclass,
        fighting_style=primary, equipment=hero.equipment, feature_choices=hero.class_resources['feature_choices']), 'hp_max': 73}
    hero.hp_current = 11
    await db_session.commit()
    resources = deepcopy(hero.class_resources)
    headers = {'Authorization': f'Bearer {create_token(sample_user.id, sample_user.username)}'}
    url = f'/characters/{hero.id}'
    for category, name, equipped, expected_ac in [('armor', 'Chain Mail', False, 12),
            ('shield', 'Shield', True, 14), ('armor', 'Chain Mail', True, 19), ('shield', 'Shield', False, 17)]:
        snapshot = (await client.get(url, headers=headers)).json()
        body = {**snapshot['command_context'], 'request_id': str(uuid4()),
            'item_category': category, 'item_name': name, 'equip': equipped}
        result = await client.patch(url + '/equipment', headers=headers, json=body)
        assert result.status_code == 200, result.text
        assert result.json()['ac'] == expected_ac
        assert result.json()['derived']['hp_max'] == 73
        assert result.json()['derived']['ranged_attack_bonus'] == 8
        assert (await client.patch(url + '/equipment', headers=headers, json=body)).json() == result.json()
        for _ in range(2):
            restored = await client.get(url, headers=headers)
            assert restored.status_code == 200
            assert restored.json()['derived']['ac'] == expected_ac
        await db_session.refresh(hero)
        assert hero.hp_current == 11 and hero.class_resources == resources
        assert hero.derived['hp_max'] == 73
    before = deepcopy(hero.derived)
    await db_session.refresh(session)
    rules = deepcopy(session.game_state)
    response = await client.get(f'/game/sessions/{session.id}', headers=headers)
    assert response.status_code == 200
    assert response.json()['game_state']['gameplay']['rules']['ruleset_id'] == 'dnd5e-2014'
    await db_session.refresh(session)
    await db_session.refresh(hero)
    assert session.game_state == rules
    assert hero.derived == before
