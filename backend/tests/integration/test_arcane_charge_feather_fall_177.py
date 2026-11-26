"""Native Arcane Charge and Feather Fall against authenticated author data."""
from collections import deque
from copy import deepcopy
from dataclasses import dataclass
import json
import os
from pathlib import Path
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from sqlalchemy import select

from models import Character, CombatState, GameLog, Session, SessionMember, User
from services.character_control_service import set_character_control
from services.combat_death_save_service import turn_token
from services.dnd_rules import calc_derived
from services.gameplay_domain import read_gameplay_state, write_gameplay_state
from tests.integration.test_authored_module_import import auth, upload, upload_env  # noqa: F401
from tests.integration.test_combat_feather_fall_169 import public_only

pytestmark = pytest.mark.integration
FEATURE = '/class-feature'
FALLS = {'decline', 'no-caster', 'concentration', 'countered'}
REJECTED = {'occupied', 'wall', 'height-range', 'spoofed-height'}


@dataclass
class Charge:
    mode: str
    session: Session
    combat: CombatState
    knight: Character
    rescuer: Character
    backup: Character | None
    enemies: dict
    host: dict
    guest: dict
    origin: dict
    arrival: dict
    dice: dict
    rolls: list

    @property
    def url(self):
        return f'/game/combat/{self.session.id}'

    def capture(self, label, response):
        body = response.json()
        if directory := os.environ.get('C177_EVIDENCE_DIR'):
            target = Path(directory)
            target.mkdir(parents=True, exist_ok=True)
            (target / f'{self.mode}-{label}.json').write_text(
                json.dumps({'status': response.status_code, 'body': body}, ensure_ascii=False, indent=2) + '\n',
                encoding='utf-8', newline='\n')
        return body


@pytest.fixture
async def native_charge(request, client, db_session, sample_user, sample_character, upload_env, monkeypatch):
    from services import dnd_dice
    from services.langgraph_client import langgraph_client

    mode = request.param
    counter = mode in {'countered', 'counter-counter'}
    knight = sample_character
    scores = dict(str=10, dex=10, con=10, int=18, wis=10, cha=10)
    knight.char_class, knight.subclass, knight.level = 'Fighter', 'Eldritch Knight', 15
    knight.ability_scores, knight.derived = scores, calc_derived('Fighter', 15, scores, knight.subclass)
    knight.hp_current, knight.spell_slots = 60, {'1st': 2}
    knight.known_spells, knight.prepared_spells = [], []
    knight.class_resources = {'action_surge_remaining': 1, 'indomitable_remaining': 2}
    knight.conditions, knight.condition_durations = [], {}
    knight.concentration = None
    guest = User(id=str(uuid4()), username='c177_rescuer', password_hash='unused')

    def wizard(name, level, spells, slots, gear):
        return Character(id=str(uuid4()), user_id=sample_user.id, name=name, race='Human', char_class='Wizard',
            level=level, ability_scores=scores, derived=calc_derived('Wizard', level, scores),
            hp_current=15, is_player=False, proficient_saves=[], known_spells=spells,
            prepared_spells=spells, equipment={'gear': gear}, spell_slots=slots)

    rescuer = wizard('Ledge rescuer', 3, [] if mode == 'no-caster' else ['Feather Fall'],
        {'1st': 2}, ['Small Feather'])
    backup = (wizard('Counter-counter wizard', 5, ['Counterspell'], {'3rd': 1}, [])
        if mode == 'counter-counter' else None)
    companions = [rescuer, *([backup] if backup else [])]
    db_session.add_all([guest, *companions])
    await db_session.commit()

    origin = {'x': 5 if not counter else 12, 'y': 5, 'z': 20}
    arrival = {**origin, 'x': origin['x'] + 3}
    rescue_pos = {'x': 3 if not counter else 12, 'y': 5 if not counter else 6, 'z': 20}
    if mode == 'occupied':
        rescue_pos = {**arrival, 'z': 0}
    party = [origin, rescue_pos, *([{'x': 0, 'y': 7, 'z': 20}] if backup else [])]
    enemy_pos = {'Distant guard': {'x': 19, 'y': 10, 'z': 0}}
    if counter:
        enemy_pos['Enemy wizard'] = {'x': 0, 'y': 6, 'z': 20}
    ids = {label: f'c177-monster-{i}' for i, label in enumerate(enemy_pos)}
    cells = [] if mode == 'stable' else [{
        'x': arrival['x'], 'y': arrival['y'], 'terrain': 'drop', 'label': 'Twenty-foot drop',
        'fall_from_z_ft': 55 if mode == 'height-range' else 20, 'landing_z_ft': 0,
    }]
    if mode == 'wall':
        cells.append({'x': origin['x'] + 1, 'y': origin['y'], 'terrain': 'wall', 'label': 'Opaque wall'})
    if backup:
        # Backup can see the enemy but cannot counter the party's Feather Fall.
        cells.append({'x': 2, 'y': 7, 'terrain': 'wall', 'label': 'Side wall'})
    package = {'format': 'ai-dnd-5e.module', 'schema_version': 1, 'ruleset_id': 'dnd5e-2014',
        'name': 'C177 Arcane Charge Ledge', 'content': {
            'setting': 'An upper floor and an empty ledge.', 'plot_summary': 'A knight crosses an upper hall.',
            'scenes': [{'id': 'c177-ledge', 'name': 'Charge ledge', 'description': 'An upper hall.', 'order': 0,
                'combat_start': {'party': party, 'enemies': {ids[label]: [point] for label, point in enemy_pos.items()}},
                'battlefield': {'theme': 'ruins', 'cells': cells}}],
            'monsters': [{'id': ids[label], 'name': label, 'hp': 100, 'ac': 10, 'ability_scores': scores,
                **({'known_spells': ['Counterspell'], 'prepared_spells': ['Counterspell'],
                    'spell_slots': {'3rd': 1}, 'spell_ability': 'int'} if label == 'Enemy wizard' else {})}
                for label in enemy_pos]}}
    imported = await upload(client, sample_user, json.dumps(package).encode())
    assert imported.status_code == 200, imported.text
    host = auth(sample_user)
    create = await client.post('/game/sessions', headers=host, json={'module_id': imported.json()['id'],
        'player_character_id': knight.id, 'companion_ids': [actor.id for actor in companions]})
    assert create.status_code == 200, create.text
    session = await db_session.get(Session, create.json()['session_id'])
    initiative = [18, 16, *([10] if backup else []), 3, *([8] if counter else [])]
    dice = {20: deque([*initiative, *([1, 20] if mode == 'concentration' else [])]),
        6: deque([3, 4] if mode in FALLS else [])}
    rolls = []

    def die(low, high):
        assert low == 1 and dice.get(high), ('Unexpected dice', high, rolls)
        value = dice[high].popleft()
        rolls.append((high, value))
        return value

    monkeypatch.setattr(dnd_dice.random, 'randint', die)
    monkeypatch.setattr('api.combat.class_features.narrate_action', AsyncMock(return_value=None))
    dm = AsyncMock(return_value={'success': True, 'result': json.dumps({
        'action_type': 'exploration', 'narrative': 'The hall guard draws its weapon.',
        'needs_check': {'required': False}, 'player_choices': [],
        'state_delta': {'combat_trigger': True, 'initial_enemies': [{'monster_id': identity} for identity in ids.values()],
            'time_cost_minutes': 0}})})
    monkeypatch.setattr(langgraph_client, 'call_dm_agent', dm)
    entered = await client.post('/game/action', headers=host, json={'session_id': session.id,
        'character_id': knight.id, 'action_text': 'Face the guards in the upper hall.', 'idempotency_key': str(uuid4())})
    assert entered.status_code == 200 and entered.json().get('combat_triggered'), entered.text
    dm.assert_awaited_once()
    for actor in (session, knight, *companions):
        await db_session.refresh(actor)
    combat = await db_session.scalar(select(CombatState).where(CombatState.session_id == session.id))
    assert combat is not None and combat.turn_order[combat.current_turn_index]['character_id'] == knight.id
    assert rolls == [(20, value) for value in initiative]
    for actor, point in zip([knight, *companions], party, strict=True):
        assert combat.entity_positions[actor.id] == point
    if cells:
        key = f'{arrival["x"]}_{arrival["y"]}'
        assert combat.grid_data['_authored_fall_cells'][key]['fall_from_z_ft'] == cells[0]['fall_from_z_ft']

    # The guest operates the actual rescue character, so viewer and authority
    # checks cross two identities while the knight owns the parent command.
    rescuer.user_id, rescuer.is_player = guest.id, True
    session.is_multiplayer, session.host_user_id = True, sample_user.id
    set_character_control(session, rescuer, user_id=guest.id)
    if backup:
        set_character_control(session, backup, user_id=sample_user.id)
    db_session.add_all([
        SessionMember(session_id=session.id, user_id=sample_user.id, character_id=knight.id, role='host'),
        SessionMember(session_id=session.id, user_id=guest.id, character_id=rescuer.id, role='player')])
    combat.turn_order = [{**row, 'is_player': True} if row['character_id'] == rescuer.id else row
        for row in combat.turn_order]
    if mode == 'concentration':
        knight.concentration = 'Bless'
    await db_session.commit()
    enemies = {row['name']: row['id'] for row in session.game_state['enemies']}
    for label, point in enemy_pos.items():
        assert combat.entity_positions[enemies[label]] == point
    b = Charge(mode, session, combat, knight, rescuer, backup, enemies, host, auth(guest), origin,
        arrival, dice, rolls)
    b.capture('author', imported)
    b.capture('combat-entry', entered)
    return b


async def persisted(db, b):
    actors = [b.knight, b.rescuer, *([b.backup] if b.backup else [])]
    for row in (b.session, b.combat, *actors):
        await db.refresh(row)
    logs = (await db.scalars(select(GameLog.id).where(GameLog.session_id == b.session.id)
        .order_by(GameLog.id))).all()
    return deepcopy((b.session.game_state, b.session.session_revision, b.session.combat_revision, b.combat.grid_data,
        b.combat.entity_positions, b.combat.turn_states, turn_token(b.combat), b.rolls, logs,
        [(actor.spell_slots, actor.hp_current, actor.conditions, actor.class_resources, actor.concentration)
            for actor in actors]))


def assert_charge_public(value):
    public_only(value)
    private = {'_arcane_charge_fall', 'arcane_charge_fall_id',
        'arcane_charge_fall_owner_id', 'arcane_charge_feather_fall_counterspell'}
    todo = [value]
    while todo:
        current = todo.pop()
        if isinstance(current, dict):
            assert not private.intersection(current), private.intersection(current)
            todo.extend(current.values())
        elif isinstance(current, list):
            todo.extend(current)


async def issue(client, b, label, path, headers, body, status=200):
    response = await client.post(b.url + path, headers=headers, json=body)
    result = b.capture(label, response)
    assert response.status_code == status, (label, response.status_code, result.get('detail'))
    if status == 200:
        assert_charge_public(result)
    return result


async def replay(client, b, label, path, headers, body):
    first = await issue(client, b, label, path, headers, body)
    assert await issue(client, b, label + '-repeat', path, headers, body) == first
    return first


async def snapshot(client, b, label, headers):
    response = await client.get(b.url, headers=headers)
    result = b.capture(label, response)
    assert response.status_code == 200, response.text
    assert_charge_public(result)
    return result


async def surge_then_charge_command(client, db, b):
    scope = {'combat_id': b.combat.id, 'entity_id': b.knight.id, 'expected_turn_token': turn_token(b.combat)}
    surge = {**scope, 'feature_name': 'action_surge', 'request_id': str(uuid4())}
    used = await issue(client, b, 'action-surge', FEATURE, b.host, surge)
    assert used['class_resources']['action_surge_remaining'] == 0
    assert await replay(client, b, 'action-surge-exact', FEATURE, b.host, surge) == used
    await persisted(db, b)
    cmd = {**scope, 'feature_name': 'arcane_charge', 'destination': f'{b.arrival["x"]}_{b.arrival["y"]}'}
    if b.mode != 'legacy':
        cmd['request_id'] = str(uuid4())
    return cmd


def reaction(b, actor_id, prompt, choice, *, target=None, **extra):
    body = {'combat_id': b.combat.id, 'character_id': actor_id, 'reaction_type': choice,
        'pending_reaction_id': prompt['pending_reaction_id'], **extra}
    if target is not None:
        body['target_id'] = target
    return body


@pytest.mark.parametrize('native_charge', ['cast', 'decline', 'no-caster', 'concentration', 'countered',
    'counter-counter', 'legacy'], indirect=True)
async def test_native_action_surge_charge_fall_and_exact_receipts(client, db_session, native_charge):
    b = native_charge
    command = await surge_then_charge_command(client, db_session, b)
    before = deepcopy(b.combat.turn_states[b.knight.id])
    impulses = list(b.rolls)
    first = await issue(client, b, 'arcane-charge', FEATURE, b.host, command)
    await persisted(db_session, b)
    did_cast = b.mode not in {'decline', 'concentration', 'no-caster'}
    replies = []
    if b.mode != 'no-caster':
        owner = await snapshot(client, b, 'rescuer-get', b.guest)
        other = await snapshot(client, b, 'host-get', b.host)
        prompt = (owner['turn_states'].get(b.rescuer.id) or {}).get('pending_attack_reaction')
        assert prompt and prompt['trigger'] == 'fall_damage' and prompt['target_id'] == b.knight.id
        assert not (other['turn_states'].get(b.rescuer.id) or {}).get('pending_attack_reaction')
        assert first['reaction_prompt'] is None and first['pending_damage'] and first['pending_defense']
        assert b.knight.hp_current == 60 and b.combat.entity_positions[b.knight.id] == b.arrival and b.rolls == impulses
        assert b.rescuer.spell_slots == {'1st': 2}
        waiting = await persisted(db_session, b)
        assert await replay(client, b, 'feature-identical-waiting', FEATURE, b.host, command) == first
        answer = reaction(b, b.rescuer.id, prompt, 'feather_fall' if did_cast else 'decline', target=b.knight.id)
        await issue(client, b, 'wrong-operator', '/reaction', b.host, answer, 403)
        await issue(client, b, 'forged-falling-target', '/reaction', b.guest, {**answer, 'target_id': b.rescuer.id}, 409)
        await issue(client, b, 'different-feature-command', FEATURE, b.host, {**command, 'request_id': str(uuid4())}, 409)
        assert await persisted(db_session, b) == waiting
        if b.mode == 'cast':
            key = f"feature:{command['request_id']}"
            adjudication = read_gameplay_state(b.session)
            original = adjudication.adjudication.combat_commands.pop(key)
            write_gameplay_state(b.session, adjudication)
            await db_session.commit()
            tampered = await persisted(db_session, b)
            await issue(client, b, 'missing-original-feature', '/reaction', b.guest, answer, 409)
            assert await persisted(db_session, b) == tampered
            adjudication = read_gameplay_state(b.session)
            adjudication.adjudication.combat_commands[key] = original
            write_gameplay_state(b.session, adjudication)
            await db_session.commit()
        result = await issue(client, b, 'rescue-choice', '/reaction', b.guest, answer)
        replies.append((b.guest, answer))
        await persisted(db_session, b)
        assert b.rescuer.spell_slots == {'1st': 1 if did_cast else 2}
        assert bool(b.combat.turn_states[b.rescuer.id].get('reaction_used')) is did_cast
        if b.mode.startswith('counter'):
            enemy_id = b.enemies['Enemy wizard']
            enemy = next(row for row in b.session.game_state['enemies'] if row['id'] == enemy_id)
            assert enemy['spell_slots'].get('3rd', 0) == 0 and b.combat.turn_states[enemy_id]['reaction_used']
        if b.mode == 'counter-counter':
            assert result['pending_counterspell'] and b.knight.hp_current == 60 and b.rolls == impulses
            counter = await snapshot(client, b, 'counter-counter-get', b.host)
            selected = counter['turn_states'][b.backup.id]['pending_spell_reaction']
            assert selected['caster_id'] == enemy_id
            request = reaction(b, b.backup.id, selected, 'counterspell', target=enemy_id, spell_slot_level=3)
            await issue(client, b, 'counter-counter-choice', '/reaction', b.host, request)
            await db_session.refresh(b.backup)
            assert b.backup.spell_slots.get('3rd', 0) == 0
            replies.append((b.host, request))
        if b.mode == 'concentration':
            view = await snapshot(client, b, 'concentration-get', b.host)
            failed = view['turn_states'][b.knight.id]['pending_indomitable']
            assert failed['save_result']['ability'] == 'con' and failed['save_result']['dc'] == 10
            assert b.knight.hp_current == 53 and b.knight.concentration == 'Bless'
            request = reaction(b, b.knight.id, failed, 'indomitable')
            await issue(client, b, 'concentration-choice', '/reaction', b.host, request)
            replies.append((b.host, request))

    terminal = await persisted(db_session, b)
    fell = b.mode in FALLS
    assert b.knight.hp_current == (53 if fell else 60)
    assert b.combat.entity_positions[b.knight.id] == {**b.arrival, 'z': 0 if fell else 20}
    assert ('prone' in b.knight.conditions) is fell
    assert b.knight.spell_slots == {'1st': 2} and b.knight.class_resources['action_surge_remaining'] == 0
    assert turn_token(b.combat) == command['expected_turn_token']
    state = b.combat.turn_states[b.knight.id]
    assert state['arcane_charge_used']
    unchanged = ('movement_used', 'bonus_action_used', 'reaction_used', 'additional_actions_remaining', 'attacks_made')
    assert {key: state.get(key) for key in unchanged} == {key: before.get(key) for key in unchanged}
    if b.mode == 'concentration':
        assert b.knight.concentration == 'Bless' and b.knight.class_resources['indomitable_remaining'] == 1
    if b.mode != 'legacy':
        parent = await replay(client, b, 'feature-identical-terminal', FEATURE, b.host, command)
        assert parent['actor_state']['hp_current'] == b.knight.hp_current
        assert parent['actor_state']['position'] == b.combat.entity_positions[b.knight.id]
        assert parent['reaction_prompt'] is None and not parent.get('pending_counterspell')
        if fell:
            assert parent['special_action']['hazard_result']['final_damage'] == 7
    for i, (headers, answer) in enumerate(replies):
        result = await replay(client, b, f'child-{i}-identical-terminal', '/reaction', headers, answer)
        assert result['reaction_prompt'] is None and not result.get('pending_counterspell')
    assert await persisted(db_session, b) == terminal
    expected = [(6, 3), (6, 4)] if fell else []
    if b.mode == 'concentration':
        expected += [(20, 1), (20, 20)]
    assert b.rolls == impulses + expected and not any(b.dice.values())


@pytest.mark.parametrize('native_charge', ['stable', 'occupied', 'wall', 'height-range', 'spoofed-height'], indirect=True)
async def test_native_charge_respects_author_height_los_range_and_occupancy(client, db_session, native_charge):
    b = native_charge
    command = await surge_then_charge_command(client, db_session, b)
    before = await persisted(db_session, b)
    if b.mode == 'spoofed-height':
        command['destination'] += '_100'
    result = await issue(client, b, 'charge-admission', FEATURE, b.host, command, 400 if b.mode in REJECTED else 200)
    after = await persisted(db_session, b)
    if b.mode in REJECTED:
        assert after == before and not b.combat.turn_states[b.knight.id].get('arcane_charge_used')
    else:
        assert b.combat.entity_positions[b.knight.id] == b.arrival
        assert result['actor_state']['position'] == b.arrival and not result.get('reaction_prompt')
        assert b.knight.hp_current == 60 and b.rescuer.spell_slots == {'1st': 2}
    assert not any(b.dice.values())
