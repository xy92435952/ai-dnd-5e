"""Authored Counterspell uses the declared NPC spellcasting source."""
import json
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from sqlalchemy import select

from models import CombatState, GameLog, Session
from services.combat_death_save_service import turn_token
from services.combat_turn_state_service import get_turn_state
from services.dnd_rules import calc_derived
from services.langgraph_client import langgraph_client
from tests.integration.test_authored_module_import import auth, upload, upload_env  # noqa: F401
from tests.integration.test_ready_enemy_weapon_shield_counters_189 import request
from tests.integration.test_weapon_shield_counterspell_186 import recorded_dice  # noqa: F401


MONSTER_ID = 'observatory-counter'
pytestmark = pytest.mark.integration


@pytest.mark.parametrize('case,spell_class,preparation,can_counter', [
    ('wizard-unprepared', 'Wizard', [], False),
    ('wizard-prepared', 'Wizard', ['反制法术'], True),
    ('wizard-prepared-legacy-label', 'Wizard', ['Counter Spell'], True),
    ('known-only-stat-block', None, [], True),
    ('sorcerer-known', 'Sorcerer', [], True),
])
async def test_authored_npc_counterspell_honors_its_source(
        client, db_session, sample_character, sample_user, upload_env, recorded_dice,
        monkeypatch, case, spell_class, preparation, can_counter):
    caster = sample_character
    caster.char_class, caster.subclass, caster.level = 'Wizard', None, 5
    scores = dict(str=10, dex=10, con=14, int=16, wis=10, cha=10)
    caster.ability_scores, caster.derived = scores, calc_derived('Wizard', 5, scores)
    caster.known_spells = caster.prepared_spells = ['Magic Missile']
    caster.spell_slots = {'1st': 2}
    caster.equipment, caster.class_resources, caster.conditions = {}, {}, []
    await db_session.commit()
    monster = {'id': MONSTER_ID, 'name': 'Observatory caster', 'hp': 100, 'ac': 10,
        'ability_scores': scores, 'known_spells': ['Counterspell'], 'prepared_spells': preparation,
        'spell_slots': {'3rd': 1}}
    if spell_class is not None:
        monster['char_class'] = spell_class
    package = {'format': 'ai-dnd-5e.module', 'schema_version': 1, 'ruleset_id': 'dnd5e-2014',
        'name': 'The Observatory', 'content': {
            'setting': 'An observatory with a guarded entrance.',
            'plot_summary': 'The party comes to the observatory.',
            'scenes': [{'id': 'observatory', 'name': 'Observatory', 'description': 'An open doorway.',
                'order': 0, 'combat_start': {'party': [{'x': 5, 'y': 5, 'z': 0}],
                    'enemies': {MONSTER_ID: [{'x': 6, 'y': 5, 'z': 0}]}}}],
            'monsters': [monster]}}
    imported = await upload(client, sample_user, json.dumps(package).encode())
    assert imported.status_code == 200 and imported.json()['status'] == 'done', imported.text
    upload_env[1].assert_not_called()
    headers = auth(sample_user)
    created = await request(client, case, '/game/sessions', headers,
        {'module_id': imported.json()['id'], 'player_character_id': caster.id, 'companion_ids': []})
    session = await db_session.get(Session, created['session_id'])
    fake_dm = AsyncMock(return_value={'success': True, 'result': json.dumps({
        'action_type': 'exploration', 'narrative': 'The observatory caster bars the door.',
        'needs_check': {'required': False}, 'state_delta': {'combat_trigger': True,
            'initial_enemies': [{'monster_id': MONSTER_ID}], 'time_cost_minutes': 0}})})
    monkeypatch.setattr(langgraph_client, 'call_dm_agent', fake_dm)
    choose, rolls = recorded_dice
    choose(d20=[18, 1], damage=[3])
    started = await request(client, case, '/game/action', headers, {'session_id': session.id,
        'character_id': caster.id, 'action_text': 'Approach the observatory.', 'idempotency_key': str(uuid4())})
    assert started['combat_triggered']
    fake_dm.assert_awaited_once()
    await db_session.refresh(session)
    combat = await db_session.scalar(select(CombatState).where(CombatState.session_id == session.id))
    enemy, = session.game_state['enemies']
    enemy_id = enemy['id']
    assert (enemy['source_monster_id'], enemy.get('char_class'), enemy['prepared_spells']) == (
        MONSTER_ID, spell_class, preparation)
    assert enemy['known_spells'] == ['Counterspell'] and enemy['spell_slots'] == {'3rd': 1}
    assert combat.turn_order[combat.current_turn_index]['character_id'] == caster.id
    base = f'/game/combat/{session.id}'
    proposed = {'caster_id': caster.id, 'target_ids': [enemy_id], 'spell_name': 'Magic Missile',
        'spell_level': 1, 'combat_id': combat.id, 'expected_turn_token': turn_token(combat),
        'request_id': str(uuid4())}
    opening = await request(client, case, base + '/spell-roll', headers, proposed)
    confirm = {'pending_spell_id': opening['pending_spell_id']}
    settled = await request(client, case, base + '/spell-confirm', headers, confirm)
    assert await request(client, case, base + '/spell-confirm', headers, confirm) == settled
    assert await request(client, case, base + '/spell-roll', headers, proposed) == opening
    for row in (session, caster, combat):
        await db_session.refresh(row)
    enemy, = session.game_state['enemies']
    logs = (await db_session.scalars(select(GameLog).where(GameLog.session_id == session.id))).all()
    event_logs = [row.dice_result for row in logs
        if (row.dice_result or {}).get('type') == 'instant_counterspell']
    events = [event for log in event_logs for event in log['events']]
    payments = [(event['caster_id'], event['slot_level']) for event in events if event['kind'] == 'paid']
    observed = (settled['damage'], enemy['hp_current'], enemy['spell_slots']['3rd'],
        bool(get_turn_state(combat, enemy_id).get('reaction_used')), payments, rolls)
    expected = (0, 100, 0, True, [(enemy_id, 3)], [(20, 18), (20, 1)]) if can_counter else (
        12, 88, 1, False, [], [(20, 18), (20, 1), (4, 3)])
    assert not settled['pending_save']
    assert caster.spell_slots == {'1st': 1} and get_turn_state(combat, caster.id)['action_used']
    assert observed == expected, {'authored_class': spell_class, 'prepared': preparation,
        'actual': observed, 'expected': expected}
