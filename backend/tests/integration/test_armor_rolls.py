"""Actual commands retain armor-sensitive results through faults and handoff."""
from copy import deepcopy
from unittest.mock import Mock
from uuid import uuid4

import pytest
from sqlalchemy import select

from api.auth import create_token
from models import GameLog, User, SessionMember
from services.adjudication_service import register_pending_check, check_prompt
from services.armor_proficiency_service import ARMOR_ROLL_REASON
from services.character_control_service import set_character_control
from services.dnd_rules import calc_derived
from services.gameplay_domain import read_gameplay_state
from tests.integration.test_fighter_advanced_endpoints import fighter_battle  # noqa: F401
from tests.integration.test_ready_precision import incoming_battle, setup_ready, declare  # noqa: F401

pytestmark = pytest.mark.integration


def arm(c):
    c.char_class, c.subclass, c.level = 'Wizard', None, 3
    c.derived = calc_derived(c.char_class, c.level, c.ability_scores)
    c.equipment = {'weapons': [{'name': 'Dagger', 'type': 'melee', 'damage': '1d4', 'equipped': True}],
        'armor': [{'name': 'Plate', 'equipped': True, 'private_note': 'SECRET_ARMOR_RECORD'}]}


@pytest.fixture
async def check(db_session, sample_session, sample_character, sample_user):
    s, c = sample_session, sample_character
    arm(c)
    record = register_pending_check(s, {'check_type': '运动', 'dc': 12},
        character_id=c.id, user_id=sample_user.id, action_text='推开训练门')
    s.game_state = {**s.game_state, 'last_turn': {'needs_check': check_prompt(record),
        'last_actor_user_id': sample_user.id}}
    await db_session.commit()
    return s, c, {'Authorization': f'Bearer {create_token(sample_user.id, sample_user.username)}'}, record


@pytest.mark.parametrize('fault', [None, 'before', 'after'])
async def test_check_atomic_result_and_replay_after_equipment_change(client, db_session, check, monkeypatch, fault):
    from api.game_routes import checks
    s, c, h, record = check
    dice = Mock(side_effect=[18, 3, 17, 2])
    monkeypatch.setattr('services.dnd_dice.random.randint', dice)
    body = {'session_id': s.id, 'character_id': c.id, 'check_id': record.id}
    commit = checks.commit_revisioned
    if fault:
        async def fail(db, session, **kw):
            if fault == 'after': await commit(db, session, **kw)
            raise RuntimeError('armor check commit fault')
        monkeypatch.setattr(checks, 'commit_revisioned', fail)
        with pytest.raises(RuntimeError, match='armor check commit fault'):
            await client.post('/game/skill-check', headers=h, json=body)
        monkeypatch.setattr(checks, 'commit_revisioned', commit)
        await db_session.refresh(s)
        assert read_gameplay_state(s).adjudication.checks[record.id].phase == ('resolved' if fault == 'after' else 'pending')
    first = await client.post('/game/skill-check', headers=h, json=body)
    assert first.status_code == 200, first.text
    result = first.json()
    assert result['d20'] == (2 if fault == 'before' else 3)
    assert result['disadvantage'] and result['other_roll'] in (17, 18)
    assert ARMOR_ROLL_REASON in result['condition_disadvantage_reasons']
    count = dice.call_count
    await db_session.refresh(c)
    c.equipment = {'armor': [{'name': 'Plate', 'equipped': False}]}
    await db_session.commit()
    restored = await client.get(f'/game/sessions/{s.id}', headers=h)
    assert restored.json()['game_state']['last_turn']['needs_check']['result']['d20'] == result['d20']
    replay = (await client.post('/game/skill-check', headers=h, json=body)).json()
    assert replay['d20'] == result['d20'] and replay['other_roll'] == result['other_roll']
    assert replay['replayed'] and dice.call_count == count
    logs = (await db_session.scalars(select(GameLog).where(GameLog.session_id == s.id, GameLog.log_type == 'dice'))).all()
    assert len(logs) == 1 and 'SECRET_ARMOR_RECORD' not in str(logs[0].dice_result)
    assert '_armor_character_context' not in str(result)


async def test_saved_check_follows_current_controller(client, db_session, check, sample_user, monkeypatch):
    s, c, h, record = check
    guest = User(id='armor-guest', username='armor-guest', password_hash='unused')
    db_session.add(guest)
    s.is_multiplayer, s.host_user_id = True, sample_user.id
    db_session.add_all([SessionMember(session_id=s.id, user_id=sample_user.id, role='host', character_id=c.id),
        SessionMember(session_id=s.id, user_id=guest.id, role='player')])
    await db_session.commit()
    dice = Mock(side_effect=[18, 3]); monkeypatch.setattr('services.dnd_dice.random.randint', dice)
    body = {'session_id': s.id, 'character_id': c.id, 'check_id': record.id}
    first = await client.post('/game/skill-check', headers=h, json=body)
    assert first.status_code == 200, first.text
    await db_session.refresh(s)
    set_character_control(s, c, user_id=guest.id)
    await db_session.commit()
    assert (await client.post('/game/skill-check', headers=h, json=body)).status_code == 403
    gh = {'Authorization': f'Bearer {create_token(guest.id, guest.username)}'}
    replay = await client.post('/game/skill-check', headers=gh, json=body)
    assert replay.status_code == 200, replay.text
    assert replay.json()['d20'] == 3 and replay.json()['other_roll'] == 18 and dice.call_count == 2


@pytest.mark.parametrize('advantage', [False, True])
async def test_prediction_two_step_attack_and_replay_keep_original_dice(client, db_session, fighter_battle, combat_server_dice, advantage):
    s, c, combat, h = fighter_battle
    arm(c)
    state = deepcopy(s.game_state)
    state['enemies'][0]['derived']['ac'] = 1
    if advantage: state['enemies'][0]['conditions'] = ['prone']
    s.game_state = state
    await db_session.commit()
    combat_server_dice(d20=[18, 13], damage=[2])
    url = f'/game/combat/{s.id}'
    prediction = await client.post(url + '/predict', headers=h, json={
        'attacker_id': c.id, 'target_id': 'target', 'action_key': 'atk', 'weapon_name': 'Dagger'})
    assert prediction.status_code == 200, prediction.text
    assert prediction.json()['disadvantage'] is (not advantage)
    assert ARMOR_ROLL_REASON in prediction.json()['disadvantage_sources']
    req = {'combat_id': combat.id, 'expected_turn_token': f'1:0:{c.id}', 'entity_id': c.id,
        'target_id': 'target', 'action_type': 'melee', 'request_id': str(uuid4())}
    first = await client.post(url + '/attack-roll', headers=h, json=req)
    assert first.status_code == 200, first.text
    outcome = first.json()
    assert outcome['d20'] == (18 if advantage else 13)
    assert outcome['disadvantage'] is (not advantage)
    assert 'SECRET_ARMOR_RECORD' not in str(outcome)
    await db_session.refresh(c)
    equipment = deepcopy(c.equipment); equipment['armor'][0]['equipped'] = False
    c.equipment = equipment; await db_session.commit()
    assert (await client.post(url + '/attack-roll', headers=h, json=req)).json() == outcome
    snapshot = (await client.get(url, headers=h)).json()
    assert 'SECRET_ARMOR_RECORD' not in str(snapshot)
    damage_body = {'pending_attack_id': outcome['pending_attack_id']}
    damage = await client.post(url + '/damage-roll', headers=h, json=damage_body)
    assert damage.status_code == 200, damage.text
    assert (await client.post(url + '/damage-roll', headers=h, json=damage_body)).json() == damage.json()
    await db_session.refresh(s)
    assert s.game_state['enemies'][0]['hp_current'] < 1000


@pytest.mark.parametrize('ai', [False, True])
@pytest.mark.parametrize('kind', ['spell', 'hazard', 'ai_spell'])
async def test_real_target_save_adapters_include_armor(db_session, sample_character, combat_server_dice, kind, ai):
    from services.combat_spell_effect_service import roll_spell_save
    from services.combat_hazard_service import resolve_hazard_entity_save
    from services.combat_ai_spell_damage_service import resolve_ai_save_damage
    from services.dnd_rules import roll_dice
    c = sample_character; arm(c); c.is_player = not ai
    await db_session.commit()
    combat_server_dice(d20=[18, 3])
    if kind == 'spell':
        detail = await roll_spell_save(db_session, [], c.id, save_ability='dex', spell_save_dc=12)
        c.equipment = {}; await db_session.commit()
        saved = await roll_spell_save(db_session, [], c.id, save_ability='dex', spell_save_dc=12,
            resolved_saves={c.id: detail})
        assert saved == detail
    elif kind == 'hazard':
        detail = resolve_hazard_entity_save(c, {'save_ability': 'dex', 'save_dc': 12})
    else:
        result = resolve_ai_save_damage({'id': c.id, 'derived': c.derived}, base_damage=10,
            spell_data={'save': 'dex'}, spell_save_dc=12, roll_dice_func=roll_dice,
            target_for_evasion=c, half_on_save_default=True)
        detail = result['save_result']
    assert detail['d20'] == 3 and detail['other_roll'] == 18 and detail['disadvantage']
    assert ARMOR_ROLL_REASON in detail['condition_disadvantage_reasons']
    assert 'SECRET_ARMOR_RECORD' not in str(detail)


async def test_ready_ai_companion_rolls_against_current_armor_once(client, db_session, incoming_battle, combat_server_dice):
    s, hero, combat, h, _ = incoming_battle
    actor, body, move = await setup_ready(db_session, incoming_battle)
    arm(actor)
    actor.class_resources = {}
    body.pop('attack_maneuver')
    await db_session.commit()
    first = await declare(client, incoming_battle, body)
    await db_session.refresh(combat)
    combat.current_turn_index = 1
    await db_session.commit()
    combat_server_dice(d20=[18, 3], damage=[2])
    response = await client.post(f'/game/combat/{s.id}/move', headers=h, json=move)
    assert response.status_code == 200, response.text
    ready = response.json()['ready_action_results'][0]
    assert ready['attack_result']['d20'] == 3 and ready['attack_result']['disadvantage']
    assert ARMOR_ROLL_REASON in ready['attack_result']['disadvantage_sources']
    assert (await client.post(f'/game/combat/{s.id}/move', headers=h, json=move)).json() == response.json()
    assert await declare(client, incoming_battle, body) == first
    await db_session.refresh(combat)
    assert combat.turn_states[actor.id]['reaction_used']
