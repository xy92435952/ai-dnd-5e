"""Learning choices must reach authoritative combat, persist, and reject bypasses."""
import asyncio
from uuid import uuid4

import pytest

from api.auth import create_token
from models import Character, CombatState, SessionMember

pytestmark = pytest.mark.integration
SCORES = dict(str=14, dex=14, con=14, int=16, wis=10, cha=10)


@pytest.fixture
async def created_knight(client, db_session, sample_user, sample_module):
    sample_module.user_id = sample_user.id
    await db_session.commit()
    headers = {'Authorization': f'Bearer {create_token(sample_user.id, sample_user.username)}'}
    payload = {'module_id': sample_module.id, 'name': 'Learning knight', 'race': 'Human',
        'char_class': 'Fighter', 'subclass': 'Eldritch Knight', 'level': 3,
        'ability_scores': SCORES, 'fighting_style': 'Defense',
        'known_spells': ['魔法飞弹', '护盾', '灼热之手'], 'cantrips': ['火焰射线', '法师之手'],
        'unrestricted_spells': ['护盾']}
    result = await client.post('/characters/create', headers=headers, json=payload)
    assert result.status_code == 200, result.text
    character = await db_session.get(Character, result.json()['id'])
    assert result.json()['class_resources']['third_caster_unrestricted_spells'] == ['护盾']
    assert character.derived['spell_save_dc'] == 13
    return character, headers, payload


async def test_creation_learning_replacement_and_no_free_rest(client, db_session, created_knight):
    hero, headers, payload = created_knight
    invalid = await client.post('/characters/create', headers=headers,
        json={**payload, 'known_spells': ['魔法飞弹', '睡眠', '侦测魔法'], 'unrestricted_spells': []})
    assert invalid.status_code == 400 and '最多有 1' in invalid.text
    hero.spell_slots = {'1st': 0}
    await db_session.commit()
    url = f'/characters/{hero.id}/level-up'
    body = {'expected_level': 3, 'learned_spells': ['魔法护甲'],
        'spell_replacements': [{'old_spell': '护盾', 'new_spell': '睡眠'}]}
    result = await client.post(url, headers=headers, json=body)
    assert result.status_code == 200, result.text
    await db_session.refresh(hero)
    assert hero.known_spells == ['魔法飞弹', '睡眠', '灼热之手', '魔法护甲']
    assert hero.prepared_spells == hero.known_spells
    assert hero.spell_slots == {'1st': 1}
    assert hero.class_resources['third_caster_unrestricted_spells'] == ['睡眠']
    repeated = await client.post(url, headers=headers, json=body)
    assert repeated.status_code == 409
    denied = await client.post(url, headers=headers, json={'expected_level': 4,
        'spell_replacements': [{'old_spell': '魔法护甲', 'new_spell': '侦测魔法'}]})
    assert denied.status_code == 400 and '受限学派' in denied.text
    await db_session.refresh(hero)
    assert hero.level == 4 and hero.spell_slots == {'1st': 1}


@pytest.mark.parametrize('multiplayer', [False, True])
@pytest.mark.parametrize('spell_name,slot_level', [('火焰射线', 0), ('魔法飞弹', 1)])
async def test_created_knight_casts_with_intelligence_and_replays_once(client, db_session,
        created_knight, sample_session, sample_user, combat_server_dice, multiplayer, spell_name, slot_level):
    hero, headers, _ = created_knight
    session = sample_session
    hero.session_id = session.id
    session.player_character_id = hero.id
    session.combat_active = True
    session.game_state = {'enemies': [{'id': 'target', 'name': 'Target', 'hp_current': 200,
        'derived': {'hp_max': 200, 'ac': 10}}]}
    # Recovered older cached casting values must not replace INT-based rules.
    hero.derived = {**hero.derived, 'spell_ability': None, 'spell_attack_bonus': 0, 'spell_save_dc': 0}
    if multiplayer:
        session.is_multiplayer = True
        session.host_user_id = sample_user.id
        db_session.add(SessionMember(session_id=session.id, user_id=sample_user.id, character_id=hero.id, role='host'))
    combat = CombatState(session_id=session.id, round_number=1, current_turn_index=0,
        turn_order=[{'character_id': hero.id, 'name': hero.name, 'is_player': True},
            {'character_id': 'target', 'is_enemy': True}], turn_states={}, grid_data={},
        entity_positions={hero.id: {'x': 5, 'y': 5}, 'target': {'x': 8, 'y': 5}})
    db_session.add(combat)
    await db_session.commit()
    combat_server_dice(d20=[12] * 8, damage=[4] * 8)
    url = f'/game/combat/{session.id}'
    body = {'request_id': str(uuid4()), 'combat_id': combat.id, 'caster_id': hero.id,
        'expected_turn_token': f'1:0:{hero.id}', 'spell_name': spell_name, 'spell_level': slot_level, 'target_id': 'target'}
    denied = await client.post(url + '/spell-roll', headers=headers,
        json={**body, 'spell_name': '霜能射线', 'spell_level': 0})
    assert denied.status_code == 400 and '尚未学习' in denied.text
    first = await client.post(url + '/spell-roll', headers=headers, json=body)
    assert first.status_code == 200, first.text
    if slot_level == 0:
        assert first.json()['attack_roll']['attack_total'] == 17
    assert (await client.get(url, headers=headers)).status_code == 200
    confirm = {'pending_spell_id': first.json()['pending_spell_id']}
    a, b = await asyncio.gather(*(client.post(url + '/spell-confirm', headers=headers, json=confirm) for _ in range(2)))
    assert a.status_code == b.status_code == 200, (a.text, b.text)
    assert a.json() == b.json()
    await db_session.refresh(hero)
    await db_session.refresh(combat)
    assert hero.spell_slots == {'1st': 2 - slot_level}
    assert combat.turn_states[hero.id]['action_used']
