"""Formal author import leads to a native NPC Counterspell ability check."""
import json
import os
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from sqlalchemy import select

from api.combat.schemas import SpellConfirmRequest
from models import CombatState, GameLog, Module, Session
from services.combat_death_save_service import turn_token
from services.combat_turn_state_service import get_turn_state
from services.dnd_rules import calc_derived
from services.langgraph_client import langgraph_client
from tests.integration.test_authored_module_import import auth, upload, upload_env  # noqa: F401
from tests.integration.test_counterspell_check_210 import origin
from tests.integration.test_ready_enemy_weapon_shield_counters_189 import capture, request
from tests.integration.test_weapon_shield_counterspell_186 import recorded_dice  # noqa: F401
from tests.integration.test_world_banishment_absorb_164 import saved_state


pytestmark = pytest.mark.integration
MONSTER_ID = 'counterspell-observatory-mage'


@pytest.mark.parametrize('case,ability,modifier,total,damage', [
    ('wizard-missing-optional-ability', 'int', 3, 14, 0),
    ('restored-wizard', 'int', 3, 14, 0),
    ('restored-source-mismatch', None, 0, 11, 24),
    ('sorcerer-localized-null-ability', 'cha', 3, 14, 0),
    ('wizard-explicit-wisdom', 'wis', -1, 10, 24),
    ('classless-legacy-fallback', None, 0, 11, 24),
    ('wizard-same-ring', None, 0, None, 0),
])
async def test_authored_counterspell_uses_recorded_npc_casting_ability(
        client, db_session, sample_user, sample_character, upload_env, recorded_dice,
        monkeypatch, case, ability, modifier, total, damage):
    if directory := os.environ.get('C216_EVIDENCE_DIR'):
        monkeypatch.setenv('C189_EVIDENCE_DIR', directory)
    caster = sample_character
    caster.char_class, caster.subclass, caster.level = 'Wizard', None, 7
    scores = dict(str=10, dex=10, con=14, int=16, wis=10, cha=10)
    caster.ability_scores, caster.derived = scores, calc_derived('Wizard', 7, scores)
    caster.hp_current = 30
    caster.known_spells = caster.prepared_spells = ['Magic Missile']
    caster.spell_slots = {'1st': 3, '4th': 1}
    caster.equipment, caster.class_resources, caster.conditions = {}, {}, []
    await db_session.commit()
    automatic = case == 'wizard-same-ring'
    key = '4th' if automatic else '3rd'
    monster = {'id': MONSTER_ID, 'name': 'Observatory mage', 'hp': 100, 'ac': 10,
        'ability_scores': dict(str=10, dex=10, con=10, int=16, wis=8, cha=10),
        'known_spells': ['Counterspell'], 'prepared_spells': ['Counterspell'], 'spell_slots': {key: 1}}
    if case != 'classless-legacy-fallback':
        monster['char_class'] = 'Wizard'
    if case == 'sorcerer-localized-null-ability':
        monster['char_class'] = '术士'
        monster['ability_scores']['cha'] = 16
        monster['spell_ability'] = None
    if case == 'wizard-explicit-wisdom':
        monster['spell_ability'] = 'wis'
    package = {'format': 'ai-dnd-5e.module', 'schema_version': 1, 'ruleset_id': 'dnd5e-2014',
        'name': 'Counterspell at the observatory', 'content': {
            'setting': 'An observatory guarded by an authored spellcaster.',
            'plot_summary': 'A spellcaster guards the open doorway.',
            'scenes': [{'id': 'counterspell-observatory', 'name': 'Open observatory',
                'description': 'The approach between the two positions is clear.', 'order': 0,
                'combat_start': {'party': [{'x': 5, 'y': 5, 'z': 0}],
                                 'enemies': {MONSTER_ID: [{'x': 6, 'y': 5, 'z': 0}]}}}],
            'monsters': [monster]}}
    imported = await upload(client, sample_user, json.dumps(package).encode())
    assert imported.status_code == 200 and imported.json()['status'] == 'done', imported.text
    upload_env[1].assert_not_called()
    module = await db_session.get(Module, imported.json()['id'])
    assert module.parsed_content['authored_schema_version'] == 1
    stored_author, = module.parsed_content['monsters']
    assert stored_author.get('spell_ability') == monster.get('spell_ability')
    assert stored_author.get('char_class') == monster.get('char_class')
    assert stored_author['ability_scores']['int'] == 16
    capture(f'{case}-actual-author-upload', {'module_id': module.id, 'source': stored_author},
            status=imported.status_code, request=package)
    headers = auth(sample_user)
    session_body = {'module_id': module.id, 'player_character_id': caster.id, 'companion_ids': []}
    created = await request(client, f'{case}-actual-session', '/game/sessions', headers, session_body)
    session = await db_session.get(Session, created['session_id'])
    dm = AsyncMock(return_value={'success': True, 'result': json.dumps({
        'action_type': 'exploration', 'narrative': 'The authored observatory mage blocks the doorway.',
        'needs_check': {'required': False}, 'player_choices': [], 'state_delta': {
            'combat_trigger': True, 'initial_enemies': [{'monster_id': MONSTER_ID}], 'time_cost_minutes': 0},
    })})
    monkeypatch.setattr(langgraph_client, 'call_dm_agent', dm)
    choose, rolls = recorded_dice
    choose(d20=[18, 1] + ([] if automatic else [11]), damage=[3])
    entry = {'session_id': session.id, 'character_id': caster.id, 'action_text': 'Approach the observatory.',
             'idempotency_key': str(uuid4())}
    started = await request(client, f'{case}-actual-entry-action', '/game/action', headers, entry)
    assert started['combat_triggered']
    await db_session.refresh(session)
    await db_session.refresh(caster)
    combat = await db_session.scalar(select(CombatState).where(CombatState.session_id == session.id))
    assert combat.turn_order[combat.current_turn_index]['character_id'] == caster.id
    enemy, = session.game_state['enemies']
    identity = enemy['id']
    assert enemy['source_monster_id'] == MONSTER_ID and enemy['ability_scores']['int'] == 16
    assert enemy.get('char_class') == monster.get('char_class')
    assert enemy['spell_slots'] == {key: 1} and enemy['hp_current'] == 100
    assert combat.entity_positions[caster.id]['x'] == 5 and combat.entity_positions[identity]['x'] == 6
    assert caster.spell_slots['4th'] == 1 and rolls == [(20, 18), (20, 1)]
    initial_ability = enemy.get('spell_ability'), enemy['derived'].get('spell_ability')
    restored = case in {'restored-wizard', 'restored-source-mismatch'}
    if restored:
        # Reproduce the serialized shape of existing encounters before the deployment.
        enemy = {**enemy, 'spell_ability': None, 'derived': {**enemy['derived'], 'spell_ability': None}}
        if case == 'restored-source-mismatch':
            enemy['source_monster_id'] = 'different-source'
        session.game_state = {**session.game_state, 'enemies': [enemy]}
        await db_session.commit()
    url = f'/game/combat/{session.id}'
    proposed = {'caster_id': caster.id, 'target_ids': [identity], 'spell_name': 'Magic Missile', 'spell_level': 4,
                'combat_id': combat.id, 'expected_turn_token': turn_token(combat), 'request_id': str(uuid4())}
    opening = await request(client, f'{case}-actual-fourth-level-proposal', url + '/spell-roll', headers, proposed)
    assert rolls == [(20, 18), (20, 1)]
    confirm = {'pending_spell_id': opening['pending_spell_id']}
    result = await request(client, f'{case}-actual-fourth-level-confirm', url + '/spell-confirm', headers, confirm)
    stored = await saved_state(db_session, session, caster)
    await db_session.refresh(combat)
    actual_enemy, = session.game_state['enemies']
    logs = (await db_session.scalars(select(GameLog).where(GameLog.session_id == session.id))).all()
    resolution_log, = [log.dice_result for log in logs
        if (log.dice_result or {}).get('type') == 'instant_counterspell']
    events = resolution_log['events']
    resolved, = [event for event in events if event['kind'] == 'resolved' and event['caster_id'] == identity]
    paid, = [event for event in events if event['kind'] == 'paid']
    observed = {'author_spell_ability': monster.get('spell_ability'), 'authored_class': monster.get('char_class'),
        'npc_id': identity, 'slots': actual_enemy['spell_slots'], 'hp': actual_enemy['hp_current'],
        'player_slots': caster.spell_slots, 'result': resolved, 'damage': result['damage'], 'dice': list(rolls)}
    capture(f'{case}-observed-native-check', observed)
    assert not result['pending_save']
    assert (paid['caster_id'], paid['slot_level']) == (identity, 4 if automatic else 3)
    assert actual_enemy['spell_slots'] == {key: 0} and caster.spell_slots['4th'] == 0
    assert get_turn_state(combat, caster.id)['action_used'] and get_turn_state(combat, identity)['reaction_used']
    assert resolved['automatic'] is automatic
    assert (resolved.get('ability'), resolved['modifier'], resolved['total'], resolved['d20'], resolved['dc']) == (
        ability, modifier, total, None if automatic else 11, None if automatic else 14), observed
    if ability is not None and not restored:
        assert initial_ability == (ability, ability)
    if restored:
        assert actual_enemy['spell_ability'] is None and actual_enemy['derived']['spell_ability'] is None
    assert resolved['success'] is (damage == 0) and result['damage'] == damage
    assert actual_enemy['hp_current'] == 100 - damage
    expected_rolls = [(20, 18), (20, 1)] + ([] if automatic else [(20, 11)]) + ([(4, 3)] if damage else [])
    assert rolls == expected_rolls
    origin(session, combat, f"spell-confirm:{confirm['pending_spell_id']}", caster.id,
           SpellConfirmRequest(**confirm).model_dump(exclude={'damage_values', 'bardic_inspiration_roll'}))
    for index in (1, 2):
        assert await request(client, f'{case}-same-native-confirm-{index}', url + '/spell-confirm', headers,
                             confirm) == result
    assert await request(client, f'{case}-same-native-proposal', url + '/spell-roll', headers, proposed) == opening
    assert await saved_state(db_session, session, caster) == stored and rolls == expected_rolls
    dm.assert_awaited_once()
