"""Learning choices must reach authoritative combat, persist, and reject bypasses."""
from tests.level_up_helpers import level_up_intent
import asyncio
from uuid import uuid4

import pytest
from sqlalchemy import select

from api.auth import create_token
from models import Character, CombatState, SessionMember
from services.spell_service import SPELL_REGISTRY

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


async def test_arcane_trickster_cannot_start_with_two_out_of_school_spells(client, db_session, created_knight):
    knight, headers, knight_payload = created_knight
    payload = {key: value for key, value in knight_payload.items() if key != 'fighting_style'}
    payload.update(name='Arcane Trickster school check', char_class='Rogue', subclass='Arcane Trickster',
                   cantrips=['法师之手', '火焰射线', '光明术'], known_spells=['睡眠', '魔法飞弹', '护盾'],
                   unrestricted_spells=['魔法飞弹'])
    result = await client.post('/characters/create', headers=headers, json=payload)
    assert result.status_code == 400, result.text
    assert '惑控 / 幻术' in result.json()['detail']
    saved = await db_session.scalar(select(Character.id).where(Character.user_id == knight.user_id,
                                                               Character.name == payload['name']))
    assert saved is None


async def test_arcane_trickster_can_learn_disguise_self_as_an_illusion_choice(client, created_knight):
    _, headers, knight_payload = created_knight
    payload = {key:value for key,value in knight_payload.items() if key!='fighting_style'}
    payload.update(name='Arcane Trickster appearance',char_class='Rogue',subclass='Arcane Trickster',
        cantrips=['法师之手','火焰射线','光明术'],known_spells=['睡眠','易容术','魔法飞弹'],
        unrestricted_spells=['魔法飞弹'])
    response = await client.post('/characters/create',headers=headers,json=payload)
    assert response.status_code==200,response.text
    assert '易容术' in response.json()['known_spells']
    assert response.json()['class_resources']['third_caster_unrestricted_spells']==['魔法飞弹']


async def test_knight_http_learning_reaches_twenty_and_replays_unrestricted_replacement(client, db_session,
                                                                                       created_knight):
    hero, headers, _ = created_knight
    names = {spell['name_en']: name for name, spell in SPELL_REGISTRY.items()}
    learned = {
        4: 'Mage Armor', 7: 'Shatter', 8: 'Invisibility', 10: 'Chromatic Orb', 11: 'Scorching Ray',
        13: 'Fireball', 14: 'Fear', 16: 'Lightning Bolt', 19: 'Ice Storm', 20: 'Greater Invisibility',
    }
    slot_checks = {
        7: {'1st': 2, '2nd': 2}, 10: {'1st': 2, '2nd': 3}, 13: {'1st': 2, '2nd': 3, '3rd': 2},
        19: {'1st': 2, '2nd': 3, '3rd': 3, '4th': 1}, 20: {'1st': 2, '2nd': 3, '3rd': 3, '4th': 1},
    }
    hero.spell_slots = {'1st': 0}
    await db_session.commit()
    url = f'/characters/{hero.id}/level-up'
    for target in range(4, 21):
        choices = {'learned_spells': [names[learned[target]]]} if target in learned else {}
        if target == 10:
            choices['learned_cantrips'] = [names['Acid Splash']]
        if target == 20:
            choices['spell_replacements'] = [{'old_spell': names['Shield'], 'new_spell': names['Sleep']}]
        request = level_up_intent(hero, choices)
        result = await client.post(url, headers=headers, json=request)
        assert result.status_code == 200, (target, result.text)
        await db_session.refresh(hero)
        assert hero.level == target
        if target in slot_checks:
            assert hero.spell_slots == slot_checks[target]
    assert len(hero.known_spells) == 13 and len(hero.cantrips) == 3
    assert names['Shield'] not in hero.known_spells
    assert set(hero.class_resources['third_caster_unrestricted_spells']) == {
        names[name] for name in ('Sleep', 'Invisibility', 'Fear', 'Greater Invisibility')
    }
    replay = await client.post(url, headers=headers, json=request)
    assert replay.status_code == 200 and replay.json() == result.json()
    await db_session.refresh(hero)
    assert hero.level == 20 and hero.spell_slots == slot_checks[20] and len(hero.known_spells) == 13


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
    result = await client.post(url, headers=headers, json=level_up_intent(hero, body))
    assert result.status_code == 200, result.text
    await db_session.refresh(hero)
    assert hero.known_spells == ['魔法飞弹', '睡眠', '灼热之手', '魔法护甲']
    assert hero.prepared_spells == hero.known_spells
    assert hero.spell_slots == {'1st': 1}
    assert hero.class_resources['third_caster_unrestricted_spells'] == ['睡眠']
    repeated = await client.post(url, headers=headers, json=level_up_intent(hero, body))
    assert repeated.status_code == 409
    denied = await client.post(url, headers=headers, json=level_up_intent(hero, {'expected_level': 4,
        'spell_replacements': [{'old_spell': '魔法护甲', 'new_spell': '侦测魔法'}]}))
    assert denied.status_code == 400 and '受限学派' in denied.text
    await db_session.refresh(hero)
    assert hero.level == 4 and hero.spell_slots == {'1st': 1}


@pytest.mark.parametrize('multiplayer', [False, True])
@pytest.mark.parametrize('spell_name,slot_level', [('火焰射线', 0), ('魔法飞弹', 1)])
async def test_created_knight_casts_with_intelligence_and_replays_once(client, db_session,
        created_knight, sample_session, sample_user, combat_server_dice, multiplayer, spell_name, slot_level):
    hero, headers, _ = created_knight
    session = sample_session
    combat = await _prepare_battle(db_session, hero, session, sample_user, multiplayer)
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
        assert first.json()['attack_roll'] is None  # Roll only after paid casting/counters.
    assert (await client.get(url, headers=headers)).status_code == 200
    confirm = {'pending_spell_id': first.json()['pending_spell_id']}
    a, b = await asyncio.gather(*(client.post(url + '/spell-confirm', headers=headers, json=confirm) for _ in range(2)))
    assert a.status_code == b.status_code == 200, (a.text, b.text)
    assert a.json() == b.json()
    if slot_level == 0:
        assert a.json()['dice_detail']['attack_roll']['attack_total'] == 17
    await db_session.refresh(hero)
    await db_session.refresh(combat)
    assert hero.spell_slots == {'1st': 2 - slot_level}
    assert combat.turn_states[hero.id]['action_used']


async def _prepare_battle(db_session, hero, session, sample_user, multiplayer):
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
    return combat


@pytest.mark.parametrize('multiplayer', [False, True])
@pytest.mark.parametrize('level,spell,slot,eligible', [
    (6, '火焰射线', 0, False), (7, '火焰射线', 0, True),
    (17, '魔法飞弹', 1, False), (18, '魔法飞弹', 1, True)])
async def test_war_magic_after_confirmed_spell_costs_only_bonus_and_survives_reload(client, db_session,
        created_knight, sample_session, sample_user, combat_server_dice, level, spell, slot, eligible, multiplayer):
    from services.dnd_rules import calc_derived
    hero, headers, _ = created_knight
    hero.level = level
    hero.derived = calc_derived('Fighter', level, hero.ability_scores, 'Eldritch Knight')
    hero.equipment = {'weapons': [{'name': 'Longbow', 'equipped': True, 'damage': '1d8', 'type': 'ranged', 'ammo': 20, 'properties': ['ammunition']}]}
    session = sample_session
    combat = await _prepare_battle(db_session, hero, session, sample_user, multiplayer)
    combat_server_dice(d20=[12] * 12, damage=[4] * 12)
    url = f'/game/combat/{session.id}'
    base = {'combat_id': combat.id, 'expected_turn_token': f'1:0:{hero.id}'}
    attack_body = {**base, 'entity_id': hero.id, 'target_id': 'target', 'action_type': 'ranged',
        'weapon_name': 'Longbow', 'use_war_magic': True, 'request_id': str(uuid4())}
    denied = await client.post(url + '/attack-roll', headers=headers, json=attack_body)
    assert denied.status_code == 400
    prepared = await client.post(url + '/spell-roll', headers=headers, json={**base, 'caster_id': hero.id,
        'target_id': 'target', 'spell_name': spell, 'spell_level': slot, 'request_id': str(uuid4())})
    assert prepared.status_code == 200, prepared.text
    confirmed = await client.post(url + '/spell-confirm', headers=headers,
        json={'pending_spell_id': prepared.json()['pending_spell_id']})
    assert confirmed.status_code == 200, confirmed.text
    snapshot = (await client.get(url, headers=headers)).json()
    assert bool(snapshot['turn_states'][hero.id].get('war_magic_ready')) == eligible
    attack_body['request_id'] = str(uuid4())
    a = await client.post(url + '/attack-roll', headers=headers, json=attack_body)
    if not eligible:
        assert a.status_code == 400, a.text
        return
    b = await client.post(url + '/attack-roll', headers=headers, json=attack_body)
    assert a.status_code == b.status_code == 200, (a.text, b.text)
    assert a.json() == b.json()
    damage = await client.post(url + '/damage-roll', headers=headers, json={'pending_attack_id': a.json()['pending_attack_id']})
    assert damage.status_code == 200, damage.text
    extra = await client.post(url + '/attack-roll', headers=headers, json={**attack_body, 'request_id': str(uuid4())})
    assert extra.status_code == 400
    await db_session.refresh(combat)
    turn = combat.turn_states[hero.id]
    assert turn['action_used'] and turn['bonus_action_used'] and turn['attacks_made'] == 0
    await db_session.refresh(hero)
    assert hero.equipment['weapons'][0]['ammo'] == 19
    combat.turn_order = [combat.turn_order[0]]
    await db_session.commit()
    ended = await client.post(url + '/end-turn', headers=headers,
        json={**base, 'request_id': str(uuid4())})
    assert ended.status_code == 200, ended.text
    await db_session.refresh(combat)
    assert not combat.turn_states[hero.id].get('war_magic_ready')


@pytest.mark.parametrize('multiplayer', [False, True])
@pytest.mark.parametrize('elapsed_turns', [1, 2])
async def test_weapon_hit_marks_only_next_spell_save_until_next_turn_end(client, db_session,
        created_knight, sample_session, sample_user, combat_server_dice, elapsed_turns, multiplayer):
    from services.dnd_rules import calc_derived
    from services.eldritch_knight_service import STRIKE_KEY
    hero, headers, _ = created_knight
    hero.level = 10
    hero.derived = calc_derived('Fighter', 10, hero.ability_scores, 'Eldritch Knight')
    hero.cantrips = ['酸液飞溅', '法师之手', '光亮术']
    hero.equipment = {'weapons': [{'name': 'Longbow', 'equipped': True, 'damage': '1d8', 'type': 'ranged'}]}
    session = sample_session
    combat = await _prepare_battle(db_session, hero, session, sample_user, multiplayer)
    combat.turn_order = [combat.turn_order[0]]
    await db_session.commit()
    combat_server_dice(d20=[12] * 12, damage=[4] * 12)
    url = f'/game/combat/{session.id}'
    base = {'combat_id': combat.id, 'expected_turn_token': f'1:0:{hero.id}'}
    attack = await client.post(url + '/attack-roll', headers=headers, json={**base, 'request_id': str(uuid4()),
        'entity_id': hero.id, 'target_id': 'target', 'action_type': 'ranged', 'weapon_name': 'Longbow'})
    assert attack.status_code == 200 and attack.json()['hit'], attack.text
    damage = await client.post(url + '/damage-roll', headers=headers, json={'pending_attack_id': attack.json()['pending_attack_id']})
    assert damage.status_code == 200, damage.text
    for turn in range(1, elapsed_turns + 1):
        ended = await client.post(url + '/end-turn', headers=headers, json={**base,
            'expected_turn_token': f'{turn}:0:{hero.id}', 'request_id': str(uuid4())})
        assert ended.status_code == 200, ended.text
    assert (await client.get(url, headers=headers)).status_code == 200
    await db_session.refresh(hero)
    assert bool(hero.condition_durations.get(STRIKE_KEY)) == (elapsed_turns == 1)
    prepared = await client.post(url + '/spell-roll', headers=headers, json={**base,
        'expected_turn_token': f'{elapsed_turns + 1}:0:{hero.id}', 'request_id': str(uuid4()),
        'caster_id': hero.id, 'spell_name': '酸液飞溅', 'spell_level': 0, 'target_id': 'target'})
    assert prepared.status_code == 200, prepared.text
    body = {'pending_spell_id': prepared.json()['pending_spell_id']}
    result = await client.post(url + '/spell-confirm', headers=headers, json=body)
    assert result.status_code == 200, result.text
    save = result.json()['target_state']['save']
    assert bool(save.get('eldritch_strike')) == (elapsed_turns == 1)
    assert save['disadvantage'] == (elapsed_turns == 1)
    assert (await client.post(url + '/spell-confirm', headers=headers, json=body)).json() == result.json()
    await db_session.refresh(hero)
    assert not hero.condition_durations.get(STRIKE_KEY)


@pytest.mark.parametrize('level', [7, 10])
async def test_ai_knight_casts_then_takes_one_bonus_weapon_attack(client, db_session, created_knight,
        sample_session, sample_character, sample_user, combat_server_dice, monkeypatch, level):
    import services.ai_combat_agent as ai_agent
    from services.dnd_rules import calc_derived
    hero, headers, _ = created_knight
    hero.level = level
    hero.derived = calc_derived('Fighter', level, hero.ability_scores, 'Eldritch Knight')
    hero.is_player = False
    hero.user_id = None
    hero.equipment = {'weapons': [{'name': 'Longbow', 'equipped': True, 'damage': '1d8', 'type': 'ranged', 'ammo': 20, 'properties': ['ammunition']}]}
    session = sample_session
    combat = await _prepare_battle(db_session, hero, session, sample_user, False)
    session.player_character_id = sample_character.id
    session.game_state = {**session.game_state, 'companion_ids': [hero.id]}
    combat.turn_order = [{'character_id': hero.id, 'name': hero.name, 'is_player': False, 'is_enemy': False},
        {'character_id': sample_character.id, 'name': sample_character.name, 'is_player': True, 'is_enemy': False},
        {'character_id': 'target', 'name': 'Target', 'is_enemy': True}]
    await db_session.commit()
    async def decision(**_kwargs):
        return {'action_type': 'spell', 'action_name': '火焰射线', 'spell_level': 0, 'target_id': 'target', 'reason': 'war magic'}
    monkeypatch.setattr(ai_agent, 'get_ai_decision', decision)
    monkeypatch.setattr(ai_agent, 'calc_difficulty', lambda _parsed: 'normal')
    combat_server_dice(d20=[12] * 12, damage=[4] * 12)
    body = {'expected_turn_token': f'1:0:{hero.id}'}
    url = f'/game/combat/{session.id}/ai-turn'
    response = await client.post(url, headers=headers, json=body)
    assert response.status_code == 200, response.text
    bonus = response.json()['war_magic_attack']
    assert bonus['damage'] > 0 and bonus['attack']['hit']
    assert response.json()['target_new_hp'] == bonus['target_new_hp']
    replay = await client.post(url, headers=headers, json=body)
    assert replay.status_code == 409 and 'stale' in replay.text
    assert (await client.get(f'/game/combat/{session.id}', headers=headers)).status_code == 200
    await db_session.refresh(hero)
    assert hero.equipment['weapons'][0]['ammo'] == 19
    assert hero.spell_slots == {'1st': 2}
    assert bool((hero.condition_durations or {}).get('eldritch_strike_targets')) == (level >= 10)
