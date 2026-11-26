"""Native author import, new combat drop, Feather Fall and original receipts."""
from collections import deque
from copy import deepcopy
import json
import os
from pathlib import Path
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from sqlalchemy import select

from models import CombatState, GameLog, Module, Session
from services.combat_death_save_service import turn_token
from services.dnd_rules import calc_derived
from tests.integration.test_authored_module_import import auth, upload, upload_env  # noqa: F401

pytestmark = pytest.mark.integration


def capture(label, response):
    directory = os.environ.get('C169_EVIDENCE_DIR')
    if directory:
        folder = Path(directory)
        folder.mkdir(parents=True, exist_ok=True)
        (folder / (label + '.json')).write_bytes(response.content)


def public_only(value):
    if isinstance(value, dict):
        private = {'_feather_fall_motion', '_feather_fall_groups', '_feather_fall_sources',
            '_combat_fall_event', '_feather_fall_expiration', '_feather_fall_expirations',
            '_authored_fall_cells', 'fall_from_z_ft', 'fall_resolution', 'trap_resolution',
            'continuation', 'original_trap_resolution'}
        assert not private.intersection(value), private.intersection(value)
        for child in value.values():
            public_only(child)
    elif isinstance(value, list):
        for child in value:
            public_only(child)


async def persisted(db, session, actor, combat):
    for obj in (session, actor, combat):
        await db.refresh(obj)
    logs = list((await db.scalars(select(GameLog.id).where(GameLog.session_id == session.id)
                                 .order_by(GameLog.id))).all())
    return deepcopy((session.game_state, session.session_revision, session.combat_revision,
        actor.hp_current, actor.spell_slots, actor.class_resources, actor.conditions,
        actor.condition_durations, combat.entity_positions, combat.turn_states,
        combat.round_number, combat.current_turn_index, logs))


@pytest.fixture
async def authored_combat_drop(client, db_session, sample_user, sample_character, upload_env, monkeypatch):
    from services import dnd_dice
    from services.langgraph_client import langgraph_client

    actor = sample_character
    actor.char_class, actor.subclass, actor.level = 'Wizard', None, 3
    actor.ability_scores = {'str': 10, 'dex': 10, 'con': 14, 'int': 16, 'wis': 10, 'cha': 10}
    actor.derived = {**calc_derived('Wizard', 3, actor.ability_scores), 'hp_max': 30}
    actor.hp_current, actor.spell_slots = 30, {'1st': 2}
    actor.known_spells = actor.prepared_spells = ['Feather Fall']
    actor.equipment = {'gear': ['Small Feather']}
    actor.class_resources, actor.conditions, actor.condition_durations = {}, [], {}
    actor.concentration = None
    await db_session.commit()
    package = {'format': 'ai-dnd-5e.module', 'schema_version': 1,
        'ruleset_id': 'dnd5e-2014', 'name': 'C169 Author Drop', 'content': {
            'setting': 'A ledge above a verified landing.', 'plot_summary': 'Native drop verification.',
            'scenes': [{'id': 'c169-ledge', 'name': 'C169 Ledge', 'description': 'A twenty-foot ledge.',
                'order': 0, 'combat_start': {'party': [{'x': 1, 'y': 1, 'z': 20}],
                    'enemies': {'c169-guard': [{'x': 15, 'y': 10, 'z': 0}]}},
                'battlefield': {'theme': 'ruins', 'cells': [{'x': 2, 'y': 1, 'terrain': 'drop',
                    'label': 'Twenty-foot drop', 'fall_from_z_ft': 20, 'landing_z_ft': 0}]}}],
            'monsters': [{'id': 'c169-guard', 'name': 'Distant C169 Guard', 'hp': 100, 'ac': 10,
                'ability_scores': {'str': 10, 'dex': 10, 'con': 10, 'int': 10, 'wis': 10, 'cha': 10}}]}}
    uploaded = await upload(client, sample_user, json.dumps(package).encode())
    capture('author-upload', uploaded)
    assert uploaded.status_code == 200, (
        'The formal author schema must accept explicit drop heights and combat start z; '
        'a baseline rejection here is an author-input limitation, not an executed fall.', uploaded.text)
    module = await db_session.get(Module, uploaded.json()['id'])
    assert module.file_type == 'json' and module.parsed_content['authored_schema_version'] == 1
    headers = auth(sample_user)
    created = await client.post('/game/sessions', headers=headers, json={
        'module_id': module.id, 'player_character_id': actor.id, 'companion_ids': []})
    assert created.status_code == 200, created.text
    session = await db_session.get(Session, created.json()['session_id'])
    queues, rolls = {20: deque([18, 1]), 6: deque([3, 4])}, []

    def die(low, high):
        assert low == 1 and queues.get(high), ('Unexpected die; falling has no new DEX save', high, rolls)
        value = queues[high].popleft()
        rolls.append((high, value))
        return value

    monkeypatch.setattr(dnd_dice.random, 'randint', die)
    dm = AsyncMock(return_value={'success': True, 'result': json.dumps({
        'action_type': 'exploration', 'narrative': 'A guard enters the authored ledge.',
        'needs_check': {'required': False}, 'player_choices': [],
        'state_delta': {'combat_trigger': True, 'initial_enemies': [{'monster_id': 'c169-guard'}],
                        'time_cost_minutes': 0}})})
    monkeypatch.setattr(langgraph_client, 'call_dm_agent', dm)
    entered = await client.post('/game/action', headers=headers, json={
        'session_id': session.id, 'character_id': actor.id, 'action_text': 'Watch the distant guard.',
        'idempotency_key': str(uuid4())})
    assert entered.status_code == 200 and entered.json().get('combat_triggered'), entered.text
    combat = await db_session.scalar(select(CombatState).where(CombatState.session_id == session.id))
    assert combat is not None and combat.entity_positions[actor.id] == {'x': 1, 'y': 1, 'z': 20}
    assert combat.turn_order[combat.current_turn_index]['character_id'] == actor.id
    assert rolls == [(20, 18), (20, 1)]
    dm.assert_awaited_once()
    return session, actor, combat, headers, queues, rolls


@pytest.mark.parametrize('reaction', ['feather_fall', 'decline'])
async def test_authored_combat_drop_choice_receipts_and_actual_round(
        client, db_session, authored_combat_drop, monkeypatch, reaction):
    from services import ai_combat_agent

    session, actor, combat, headers, queues, rolls = authored_combat_drop
    url = f'/game/combat/{session.id}'
    command = {'entity_id': actor.id, 'to_x': 2, 'to_y': 1, 'request_id': str(uuid4()),
               'combat_id': combat.id, 'expected_turn_token': turn_token(combat)}
    waiting = await client.post(url + '/move', headers=headers, json=command)
    capture(reaction + '-move-waiting', waiting)
    assert waiting.status_code == 200 and waiting.json().get('pending_movement'), waiting.text
    prompt = waiting.json().get('reaction_prompt')
    assert prompt and prompt['trigger'] == 'fall_damage', waiting.text
    assert any(row['type'] == 'feather_fall' for row in prompt['available_reactions'])
    before = await persisted(db_session, session, actor, combat)
    assert actor.hp_current == 30 and actor.spell_slots == {'1st': 2}
    assert combat.entity_positions[actor.id] == {'x': 2, 'y': 1, 'z': 20}
    assert combat.turn_states[actor.id]['movement_used'] == 1
    original_rolls = list(rolls)
    assert [sides for sides, _ in rolls].count(20) == 2  # initiatives only
    fresh = await client.get(url, headers=headers)
    assert fresh.status_code == 200, fresh.text
    restored = fresh.json()['turn_states'][actor.id]['pending_attack_reaction']
    assert restored['trigger'] == 'fall_damage'
    assert restored['pending_reaction_id'] == prompt['pending_reaction_id']
    replay_wait = await client.post(url + '/move', headers=headers, json=command)
    assert replay_wait.status_code == 200 and replay_wait.json() == waiting.json()
    assert await persisted(db_session, session, actor, combat) == before and rolls == original_rolls
    request = {'character_id': actor.id, 'combat_id': combat.id,
               'pending_reaction_id': prompt['pending_reaction_id'], 'reaction_type': reaction}
    done = await client.post(url + '/reaction', headers=headers, json=request)
    capture(reaction + '-completed', done)
    assert done.status_code == 200 and not done.json().get('pending_movement'), done.text
    terminal = await persisted(db_session, session, actor, combat)
    protected = reaction == 'feather_fall'
    assert actor.hp_current == (30 if protected else 23)
    assert actor.spell_slots == {'1st': 1 if protected else 2}
    assert combat.turn_states[actor.id]['reaction_used'] is protected
    assert combat.entity_positions[actor.id]['z'] == (20 if protected else 0)
    assert ('prone' in actor.conditions) is (not protected)
    for endpoint, body in [('/move', command), ('/reaction', request)]:
        first = await client.post(url + endpoint, headers=headers, json=body)
        second = await client.post(url + endpoint, headers=headers, json=body)
        assert first.status_code == second.status_code == 200 and first.json() == second.json()
        if endpoint == '/reaction':
            assert first.json() == done.json()
        public_only(first.json())
    assert await persisted(db_session, session, actor, combat) == terminal
    assert rolls == original_rolls or (not protected and rolls == [(20, 18), (20, 1), (6, 3), (6, 4)])
    for response in (waiting, fresh, replay_wait, done):
        public_only(response.json())
    if not protected:
        assert not any(queues.values())
        return
    # One actual round, not a direct clock/helper invocation, completes the
    # twenty-foot protected descent without further dice or spell payment.
    monkeypatch.setattr(ai_combat_agent, 'get_ai_decision', AsyncMock(return_value={
        'action_type': 'dodge', 'action_name': 'Dodge', '_planned': True, 'reason': 'offline clock'}))
    monkeypatch.setattr(ai_combat_agent, 'calc_difficulty', lambda _: 'normal')
    for _ in range(len(combat.turn_order)):
        await db_session.refresh(combat)
        current = combat.turn_order[combat.current_turn_index]
        intent = {'combat_id': combat.id, 'expected_turn_token': turn_token(combat)}
        endpoint = '/end-turn' if current.get('is_player') is True else '/ai-turn'
        if endpoint == '/end-turn':
            intent['request_id'] = str(uuid4())
        advanced = await client.post(url + endpoint, headers=headers, json=intent)
        assert advanced.status_code == 200, advanced.text
    await db_session.refresh(actor)
    await db_session.refresh(combat)
    assert combat.round_number == 2 and combat.entity_positions[actor.id]['z'] == 0
    assert actor.hp_current == 30 and actor.spell_slots == {'1st': 1} and 'prone' not in actor.conditions
    landed = await client.get(url, headers=headers)
    capture('feather_fall-round2', landed)
    assert landed.status_code == 200 and landed.json()['entity_positions'][actor.id]['z'] == 0
    public_only(landed.json())
    assert rolls == original_rolls


async def test_drop_stops_long_route_and_concentration_resumes_once(client, db_session, authored_combat_drop):
    session, actor, combat, headers, queues, rolls = authored_combat_drop
    actor.char_class, actor.subclass, actor.level = 'Fighter', 'Eldritch Knight', 9
    actor.derived = {**calc_derived(actor.char_class, actor.level, actor.ability_scores), 'hp_max': 30}
    actor.proficient_saves = ['str', 'con']
    actor.class_resources = {'indomitable_remaining': 1}
    # This fixture represents a concentration effect already present on entry.
    actor.concentration = 'Protection from Evil and Good'
    await db_session.commit()
    queues[20].extend([1, 20])
    url = f'/game/combat/{session.id}'
    command = {'entity_id': actor.id, 'to_x': 3, 'to_y': 1, 'request_id': str(uuid4()),
        'combat_id': combat.id, 'expected_turn_token': turn_token(combat)}
    waiting = await client.post(url + '/move', headers=headers, json=command)
    assert waiting.status_code == 200, waiting.text
    fall = waiting.json()['reaction_prompt']
    assert fall['trigger'] == 'fall_damage'
    decline = {'character_id': actor.id, 'combat_id': combat.id,
        'pending_reaction_id': fall['pending_reaction_id'], 'reaction_type': 'decline'}
    injured = await client.post(url + '/reaction', headers=headers, json=decline)
    capture('long-route-decline', injured)
    assert injured.status_code == 200, injured.text
    prompt = injured.json()['reaction_prompt']
    assert prompt['trigger'] == 'failed_saving_throw' and prompt['save_result']['dc'] == 10
    await db_session.refresh(actor)
    await db_session.refresh(combat)
    assert actor.hp_current == 23 and 'prone' in actor.conditions and actor.concentration
    assert combat.entity_positions[actor.id] == {'x': 2, 'y': 1, 'z': 0}
    assert combat.turn_states[actor.id]['movement_used'] == 1
    reroll = {**decline, 'pending_reaction_id': prompt['pending_reaction_id'], 'reaction_type': 'indomitable'}
    done = await client.post(url + '/reaction', headers=headers, json=reroll)
    capture('long-route-indomitable', done)
    assert done.status_code == 200 and not done.json().get('pending_movement'), done.text
    terminal = await persisted(db_session, session, actor, combat)
    assert actor.concentration == 'Protection from Evil and Good' and actor.class_resources['indomitable_remaining'] == 0
    assert actor.hp_current == 23 and actor.spell_slots == {'1st': 2}
    assert combat.entity_positions[actor.id] == {'x': 2, 'y': 1, 'z': 0}
    assert combat.turn_states[actor.id]['movement_used'] == 1
    for endpoint, payload in (('/move', command), ('/reaction', decline), ('/reaction', reroll)):
        first = await client.post(url + endpoint, headers=headers, json=payload)
        repeated = await client.post(url + endpoint, headers=headers, json=payload)
        assert first.status_code == repeated.status_code == 200 and first.json() == repeated.json()
        public_only(first.json())
    assert await persisted(db_session, session, actor, combat) == terminal
    assert rolls == [(20, 18), (20, 1), (6, 3), (6, 4), (20, 1), (20, 20)]
