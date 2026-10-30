"""Follow real fighter creation/level-up/rest routes with spent resources."""
from copy import deepcopy

import pytest

from api.auth import create_token
from models import Character
from services.gameplay_domain import initialize_gameplay

pytestmark = pytest.mark.integration

MANEUVERS = {
    3: ['precision', 'trip', 'disarm'],
    7: ['parry', 'riposte'],
    10: ['rally', 'evasive'],
    15: ['commanders', 'maneuvering'],
}
ASI = {4, 6, 8, 12, 14, 16, 19}


@pytest.mark.parametrize('subclass', ['Champion', 'Battle Master'])
async def test_fighter_creation_to_twenty_preserves_choices_and_spending_through_rests(
        client, db_session, sample_user, sample_module, sample_session, subclass):
    headers = {'Authorization': f'Bearer {create_token(sample_user.id, sample_user.username)}'}
    created = await client.post('/characters/create', headers=headers, json={
        'module_id': sample_module.id, 'name': f'Lifecycle {subclass}', 'race': 'Human',
        'char_class': 'Fighter', 'level': 1, 'fighting_style': 'Defense',
        'ability_scores': dict(str=14, dex=14, con=14, int=12, wis=10, cha=10),
        'proficient_skills': ['运动', '感知'],
    })
    assert created.status_code == 200, created.text
    hero = await db_session.get(Character, created.json()['id'])
    assert hero.session_id is None  # Authored sheet; earned advancement is covered separately.
    url = f'/characters/{hero.id}'
    expected_maneuvers = []
    for level in range(2, 21):
        # Every upgrade starts with an expended pool, so an implicit rest is visible.
        resources = deepcopy(hero.class_resources or {})
        resources['second_wind_used'] = True
        if hero.level >= 2:
            resources.update(action_surge_remaining=0, action_surge_used=True)
        if hero.level >= 9:
            resources['indomitable_remaining'] = 0
        if subclass == 'Battle Master' and hero.level >= 3:
            resources['superiority_dice_remaining'] = 0
        hero.class_resources = resources
        await db_session.commit()
        request = {'expected_level': level - 1, 'request_id': f'fighter-{level}', 'use_average_hp': True}
        if level == 3:
            request['subclass_choice'] = subclass
            if subclass == 'Battle Master':
                request['feature_choices'] = {'student_of_war_tool': 'weaver'}
        if level in ASI:
            scores = hero.ability_scores
            ability = next(name for name in ['str', 'con', 'dex', 'int', 'wis', 'cha'] if scores[name] <= 18)
            request['ability_score_increases'] = {ability: 2}
        if subclass == 'Champion' and level == 10:
            request['feature_choices'] = {'additional_fighting_style': 'Dueling'}
        if subclass == 'Battle Master' and level in MANEUVERS:
            request['maneuver_choices'] = MANEUVERS[level]
            expected_maneuvers.extend(MANEUVERS[level])
        advanced = await client.post(url + '/level-up', headers=headers, json=request)
        assert advanced.status_code == 200, (level, advanced.text)
        await db_session.refresh(hero)
        assert hero.level == level
        assert hero.class_resources['second_wind_used'] is True
        assert hero.class_resources['action_surge_remaining'] == int(level in {2, 17})
        if level >= 9:
            assert hero.class_resources['indomitable_remaining'] == int(level in {9, 13, 17})
        if subclass == 'Battle Master' and level >= 3:
            assert hero.class_resources['maneuvers_known'] == expected_maneuvers
            assert hero.class_resources['superiority_dice_remaining'] == (4 if level == 3 else int(level in {7, 15}))
            assert hero.class_resources['feature_choices']['student_of_war_tool'] == 'weaver'
            assert hero.tool_proficiencies.count('织布工具') == 1
            assert advanced.json()['character']['derived']['subclass_effects']['superiority_die'] == (
                'd8' if level < 10 else 'd10' if level < 18 else 'd12')
        if subclass == 'Champion' and level >= 10:
            assert hero.class_resources['feature_choices']['additional_fighting_style'] == 'Dueling'
        reloaded = await client.get(url, headers=headers)
        assert reloaded.status_code == 200
        assert reloaded.json()['class_resources'] == hero.class_resources
        assert reloaded.json()['level'] == level
        duplicate = await client.post(url + '/level-up', headers=headers, json=request)
        assert duplicate.status_code == 200 and duplicate.json() == advanced.json()
        await db_session.refresh(hero)
        assert hero.level == level

    # Put this exact authored hero in a real local campaign and use rest endpoints.
    hero.session_id = sample_session.id
    sample_session.player_character_id = hero.id
    sample_session.game_state = {**sample_session.game_state, 'companion_ids': []}
    initialize_gameplay(sample_session, [hero])
    await db_session.commit()
    saved_choices = deepcopy(hero.class_resources['feature_choices'])
    rest_url = f'/game/sessions/{sample_session.id}/rest'
    for rest_type in ['short', 'long']:
        request = {'request_id': f'lifecycle-{rest_type}'}
        rested = await client.post(rest_url + f'?rest_type={rest_type}', headers=headers, json=request)
        assert rested.status_code == 200, rested.text
        await db_session.refresh(hero)
        assert hero.class_resources['action_surge_remaining'] == 2
        assert hero.class_resources['second_wind_used'] is False
        assert hero.class_resources['indomitable_remaining'] == (0 if rest_type == 'short' else 3)
        assert hero.class_resources['feature_choices'] == saved_choices
        if subclass == 'Battle Master':
            assert hero.class_resources['superiority_dice_remaining'] == 6
            assert hero.class_resources['maneuvers_known'] == expected_maneuvers
            assert hero.tool_proficiencies.count('织布工具') == 1
        replay = await client.post(rest_url + f'?rest_type={rest_type}', headers=headers, json=request)
        assert replay.status_code == 200 and replay.json() == rested.json()
