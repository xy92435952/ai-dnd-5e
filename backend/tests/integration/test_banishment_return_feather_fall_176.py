"""Exercise native Banishment and Feather Fall against an authored battlefield."""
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
from services.combat_banishment_service import LEDGER_KEY
from services.combat_death_save_service import turn_token
from services.dnd_rules import calc_derived
from tests.integration.test_authored_module_import import auth, upload, upload_env  # noqa: F401
from tests.integration.test_combat_feather_fall_169 import public_only

pytestmark = pytest.mark.integration
END_CONCENTRATION = '/concentration/end'


def capture(mode, label, value):
    if directory := os.environ.get('C176_EVIDENCE_DIR'):
        folder = Path(directory)
        folder.mkdir(parents=True, exist_ok=True)
        (folder / f'{mode}-{label}.json').write_text(
            json.dumps(value, ensure_ascii=False, indent=2) + '\n', encoding='utf-8', newline='\n')


def assert_public(value):
    public_only(value)
    assert_return_private_keys_hidden(value)


def assert_return_private_keys_hidden(value):
    if isinstance(value, dict):
        private = {LEDGER_KEY, '_banishment_return_command', 'return_event', 'return_event_id',
            'return_cast_id', 'return_fall_event_id', 'concentration_instance_id', 'destination_plane', 'fall_wait'}
        assert not private.intersection(value), private.intersection(value)
        for child in value.values():
            assert_return_private_keys_hidden(child)
    elif isinstance(value, list):
        for child in value:
            assert_return_private_keys_hidden(child)


@dataclass
class ReturnBattle:
    mode: str
    session: Session
    combat: CombatState
    caster: Character
    victim: Character
    rescuer: Character
    backup: Character | None
    host: dict
    guest: dict
    enemies: dict
    origin: dict
    rolls: list
    dice: dict

    @property
    def url(self):
        return f'/game/combat/{self.session.id}'

    def record(self, label, response):
        body = response.json()
        capture(self.mode, label, {'status': response.status_code, 'body': body})
        return body


@pytest.fixture
async def return_battle(request, client, db_session, sample_user, sample_character, upload_env, monkeypatch):
    from services import dnd_dice
    from services.langgraph_client import langgraph_client

    mode = request.param
    counter_case = mode in {'countered', 'counter-counter'}
    scores = dict(str=10, dex=10, con=10, int=18, wis=10, cha=10)
    caster = sample_character
    caster.char_class, caster.subclass, caster.level = 'Wizard', None, 9
    caster.ability_scores, caster.derived = scores, calc_derived('Wizard', 9, scores)
    caster.hp_current = caster.derived['hp_max']
    caster.known_spells = caster.prepared_spells = ['驱逐术']
    caster.equipment, caster.spell_slots = {'gear': ['Component Pouch']}, {'4th': 2}
    caster.proficient_saves, caster.class_resources = ['int', 'wis'], {}
    guest = User(id=str(uuid4()), username='c176_rescuer', password_hash='unused')

    def character(name, kind, level, *, spells=None, slots=None, gear=None):
        return Character(id=str(uuid4()), user_id=sample_user.id, name=name, race='Human', char_class=kind,
            level=level, ability_scores=scores, derived={**calc_derived(kind, level, scores), 'hp_max': 30},
            hp_current=30, is_player=False, proficient_saves=[], known_spells=spells or [],
            prepared_spells=spells or [], equipment={'gear': gear or []}, spell_slots=slots or {})

    victim = character('Returned ward', 'Fighter', 13 if mode == 'concentration' else 1)
    rescuer = character('Ledge rescuer', 'Wizard', 3, spells=[] if mode == 'no-caster' else ['Feather Fall'],
        slots={'1st': 2}, gear=['Small Feather'])
    if mode == 'concentration':
        victim.concentration = 'Bless'
        victim.class_resources = {'native_plane': 'astral', 'indomitable_remaining': 1}
    backup = character('Counter wizard', 'Wizard', 5, spells=['Counterspell'],
        slots={'3rd': 1}) if mode == 'counter-counter' else None
    companions = [victim, rescuer, *([backup] if backup else [])]
    db_session.add_all([guest, *companions])
    await db_session.commit()

    offset = 10 if counter_case else 0
    origin = {'x': 4 + offset, 'y': 5, 'z': 0 if mode == 'ground' else 20}
    party = [{'x': 5 + offset, 'y': 5, 'z': 20}, origin, {'x': 2 + offset, 'y': 5, 'z': 20}]
    if backup:
        party.append({'x': 0, 'y': 6, 'z': 20})
    enemies = {
        'Distant guard': {'x': 19, 'y': 10, 'z': 0},
        **({'Enemy counter wizard': {'x': 0, 'y': 5, 'z': 20}} if counter_case else {}),
    }
    enemy_ids = {label: f'c176-enemy-{index}' for index, label in enumerate(enemies)}
    drop = {'x': origin['x'], 'y': origin['y'], 'terrain': 'drop', 'label': 'Twenty-foot drop',
        'fall_from_z_ft': 20, 'landing_z_ft': 0}
    if mode.startswith('occupied'):
        drop = {**drop, 'x': 3, 'y': 4}
    cells = [] if mode in {'raised', 'occupied-stable'} else [drop]
    if backup:
        # The backup can see the enemy, but cannot interrupt the allied Feather Fall.
        cells.append({'x': 2, 'y': 6, 'terrain': 'wall', 'label': 'Opaque wall'})
    package = {'format': 'ai-dnd-5e.module', 'schema_version': 1, 'ruleset_id': 'dnd5e-2014',
        'name': 'C176 Authored Return Ledge', 'content': {
            'setting': 'A high masonry ledge above the floor.', 'plot_summary': 'A banished ward can return.',
            'scenes': [{'id': 'c176-ledge', 'name': 'Return ledge', 'description': 'A mapped upper floor.',
                'order': 0, 'combat_start': {'party': party,
                    'enemies': {enemy_ids[label]: [position] for label, position in enemies.items()}},
                'battlefield': {'theme': 'ruins', 'cells': cells}}],
            'monsters': [{'id': enemy_ids[label], 'name': label, 'hp': 100, 'ac': 10, 'ability_scores': scores,
                **({'known_spells': ['Counterspell'], 'prepared_spells': ['Counterspell'],
                    'spell_slots': {'3rd': 1}, 'spell_ability': 'int'} if label == 'Enemy counter wizard' else {})}
                for label in enemies]}}
    imported = await upload(client, sample_user, json.dumps(package).encode())
    capture(mode, 'author', {'status': imported.status_code, 'body': imported.json()})
    assert imported.status_code == 200, imported.text
    host = auth(sample_user)
    created = await client.post('/game/sessions', headers=host, json={'module_id': imported.json()['id'],
        'player_character_id': caster.id, 'companion_ids': [member.id for member in companions]})
    assert created.status_code == 200, created.text
    session = await db_session.get(Session, created.json()['session_id'])
    initiative = [18, 12, 16, *([9] if backup else []), 2, *([8] if counter_case else [])]
    takes_fall = mode in {'decline', 'concentration', 'no-caster', 'countered', 'turn-start'}
    saves = [1, *([1, 20] if mode == 'concentration' else [])]
    dice = {20: deque(initiative + saves), 6: deque([3, 4] if takes_fall else [])}
    rolls = []

    def die(low, high):
        assert low == 1 and dice.get(high), ('unexpected gameplay die', high, rolls)
        result = dice[high].popleft()
        rolls.append((high, result))
        return result

    monkeypatch.setattr(dnd_dice.random, 'randint', die)
    dm = AsyncMock(return_value={'success': True, 'result': json.dumps({
        'action_type': 'exploration', 'narrative': 'The ledge guards prepare to fight.',
        'needs_check': {'required': False}, 'player_choices': [],
        'state_delta': {'combat_trigger': True,
            'initial_enemies': [{'monster_id': identity} for identity in enemy_ids.values()],
            'time_cost_minutes': 0}})})
    monkeypatch.setattr(langgraph_client, 'call_dm_agent', dm)
    entered = await client.post('/game/action', headers=host, json={'session_id': session.id,
        'character_id': caster.id, 'action_text': 'Face the guards from the ledge.', 'idempotency_key': str(uuid4())})
    capture(mode, 'combat-entry', {'status': entered.status_code, 'body': entered.json()})
    assert entered.status_code == 200 and entered.json().get('combat_triggered'), entered.text
    dm.assert_awaited_once()
    for entity in (session, caster, *companions):
        await db_session.refresh(entity)
    combat = await db_session.scalar(select(CombatState).where(CombatState.session_id == session.id))
    assert combat is not None and combat.turn_order[combat.current_turn_index]['character_id'] == caster.id
    for actor, position in zip([caster, *companions], party, strict=True):
        assert combat.entity_positions[actor.id] == position
    enemy_rows = {row['name']: row['id'] for row in session.game_state['enemies']}
    for label, position in enemies.items():
        assert combat.entity_positions[enemy_rows[label]] == position
    if cells:
        assert combat.grid_data['_authored_fall_cells'][f'{drop["x"]}_{drop["y"]}']['fall_from_z_ft'] == 20
    assert rolls == [(20, value) for value in initiative]

    # Combat entry created the actual positions. Give the rescue wizard a
    # different operator so both recovery and permission cross real controllers.
    rescuer.user_id, rescuer.is_player = guest.id, True
    session.is_multiplayer, session.host_user_id = True, sample_user.id
    set_character_control(session, victim, user_id=sample_user.id)
    set_character_control(session, rescuer, user_id=guest.id)
    if backup:
        set_character_control(session, backup, user_id=sample_user.id)
    db_session.add_all([
        SessionMember(session_id=session.id, user_id=sample_user.id, character_id=caster.id, role='host'),
        SessionMember(session_id=session.id, user_id=guest.id, character_id=rescuer.id, role='player')])
    combat.turn_order = [{**row, 'is_player': True} if row['character_id'] == rescuer.id else row
        for row in combat.turn_order]
    await db_session.commit()
    return ReturnBattle(mode, session, combat, caster, victim, rescuer, backup, host, auth(guest),
        enemy_rows, origin, rolls, dice)


async def saved(db, battle):
    b = battle
    actors = [b.caster, b.victim, b.rescuer, *([b.backup] if b.backup else [])]
    for obj in (b.session, b.combat, *actors):
        await db.refresh(obj)
    logs = (await db.scalars(select(GameLog.id).where(GameLog.session_id == b.session.id)
        .order_by(GameLog.id))).all()
    return deepcopy((b.session.game_state, b.session.session_revision, b.session.combat_revision, b.combat.grid_data,
        b.combat.entity_positions, b.combat.turn_states, turn_token(b.combat), b.rolls, logs,
        [(actor.spell_slots, actor.hp_current, actor.conditions, actor.class_resources, actor.concentration)
            for actor in actors]))


def target_record(battle):
    active_casts = battle.combat.grid_data[LEDGER_KEY]['casts']
    assert len(active_casts) == 1, active_casts
    return next(iter(active_casts.values()))['targets'][battle.victim.id]


async def spell_and_end_instructions(client, db, b):
    command = {'request_id': str(uuid4()), 'combat_id': b.combat.id, 'caster_id': b.caster.id,
        'entity_id': b.caster.id, 'expected_turn_token': turn_token(b.combat),
        'spell_name': '驱逐术', 'spell_level': 4, 'target_id': b.victim.id}
    declaration = await client.post(b.url + '/spell-roll', headers=b.host, json=command)
    declared = b.record('spell-declaration', declaration)
    assert declaration.status_code == 200, declaration.text
    confirm = {'pending_spell_id': declared['pending_spell_id']}
    cast = await client.post(b.url + '/spell-confirm', headers=b.host, json=confirm)
    result = b.record('spell-confirm', cast)
    assert cast.status_code == 200, cast.text
    assert 'banishment_results' in cast.text or (b.mode == 'concentration' and result['pending_save']), cast.text
    assert_public(result)
    if b.mode == 'concentration':
        view = await client.get(b.url, headers=b.host)
        assert view.status_code == 200, view.text
        prompt = view.json()['turn_states'][b.victim.id]['pending_indomitable']
        assert prompt['save_result']['ability'] == 'cha'
        decline = {'character_id': b.victim.id, 'combat_id': b.combat.id,
            'pending_reaction_id': prompt['pending_reaction_id'], 'reaction_type': 'decline'}
        chosen = await client.post(b.url + '/reaction', headers=b.host, json=decline)
        b.record('banishment-cha-declined', chosen)
        assert chosen.status_code == 200, chosen.text
    replay = await client.post(b.url + '/spell-confirm', headers=b.host, json=confirm)
    assert replay.status_code == 200, replay.text
    if b.mode != 'concentration':
        assert replay.json() == result, replay.text
    await saved(db, b)
    assert b.caster.spell_slots == {'4th': 1} and b.caster.concentration == '驱逐术'
    assert b.victim.id not in b.combat.entity_positions
    assert b.combat.turn_states[b.caster.id]['action_used']
    assert b.rolls[-1] == (20, 1)
    capture(b.mode, 'private-origin', target_record(b)['origin'])
    return {'request_id': str(uuid4()), 'combat_id': b.combat.id, 'character_id': b.caster.id}


async def close_concentration(client, b, command):
    ended = await client.post(b.url + END_CONCENTRATION, headers=b.host, json=command)
    result = b.record('concentration-end', ended)
    assert ended.status_code == 200 and result['concentration_ended'], ended.text
    assert_public(result)
    return result


async def replay(client, b, label, path, headers, command):
    first = await client.post(b.url + path, headers=headers, json=command)
    second = await client.post(b.url + path, headers=headers, json=command)
    body = b.record(label, first)
    assert first.status_code == second.status_code == 200 and second.json() == body, (first.text, second.text)
    assert_public(body)
    return body


@pytest.mark.parametrize('return_battle', ['ground', 'raised', 'occupied-stable'], indirect=True)
async def test_native_return_preserves_height_and_respects_occupied_space(client, db_session, return_battle,
        combat_turn_intent):
    b = return_battle
    command = await spell_and_end_instructions(client, db_session, b)
    if b.mode == 'occupied-stable':
        await occupy_origin(client, db_session, b, combat_turn_intent)
    result = await close_concentration(client, b, command)
    assert result.get('reaction_prompt') is None
    await saved(db_session, b)
    point = {'x': 3, 'y': 4, 'z': 20} if b.mode == 'occupied-stable' else deepcopy(b.origin)
    if point['z'] == 0:
        point.pop('z')
    capture(b.mode, 'terminal-position', b.combat.entity_positions[b.victim.id])
    assert b.combat.entity_positions[b.victim.id] == point
    assert target_record(b)['returned_position'] == point
    assert b.victim.hp_current == 30 and not b.victim.conditions
    if b.origin['z']:
        assert target_record(b)['origin'] == b.origin
    state = await saved(db_session, b)
    terminal = await replay(client, b, 'parent-exact-terminal', END_CONCENTRATION, b.host, command)
    assert terminal == result
    assert await saved(db_session, b) == state
    assert not any(b.dice.values()), b.dice


async def occupy_origin(client, db, b, combat_turn_intent):
    ended = await client.post(b.url + '/end-turn', headers=b.host, json=await combat_turn_intent(b.session.id))
    b.record('initiative-advance', ended)
    assert ended.status_code == 200, ended.text
    await db.refresh(b.combat)
    assert b.combat.turn_order[b.combat.current_turn_index]['character_id'] == b.rescuer.id
    move = {'entity_id': b.rescuer.id, 'combat_id': b.combat.id, 'to_x': b.origin['x'], 'to_y': b.origin['y'],
        'expected_turn_token': turn_token(b.combat), 'request_id': str(uuid4())}
    moved = await client.post(b.url + '/move', headers=b.guest, json=move)
    b.record('occupy-original-volume', moved)
    assert moved.status_code == 200 and not moved.json()['pending_movement'], moved.text
    await db.refresh(b.combat)
    assert b.combat.entity_positions[b.rescuer.id] == b.origin


@pytest.mark.parametrize('return_battle', ['cast', 'decline', 'occupied-fall', 'no-caster', 'concentration',
    'countered', 'counter-counter'], indirect=True)
async def test_native_banishment_return_fall_retains_original_command(client, db_session, return_battle,
        combat_turn_intent):
    b = return_battle
    command = await spell_and_end_instructions(client, db_session, b)
    if b.mode == 'occupied-fall':
        await occupy_origin(client, db_session, b, combat_turn_intent)
    token = turn_token(b.combat)
    original_dice = list(b.rolls)
    first = await close_concentration(client, b, command)
    result = first
    await saved(db_session, b)
    arrival = {'x': 3, 'y': 4, 'z': 20} if b.mode == 'occupied-fall' else b.origin
    replies = []
    if b.mode != 'no-caster':
        view = await client.get(b.url, headers=b.guest)
        host_view = await client.get(b.url, headers=b.host)
        assert view.status_code == host_view.status_code == 200
        observer = b.record('observer', host_view)
        owner = b.record('reaction-owner', view)
        assert_public(owner)
        assert_public(observer)
        prompt = owner['turn_states'].get(b.rescuer.id, {}).get('pending_attack_reaction')
        assert prompt and prompt['trigger'] == 'fall_damage' and prompt['target_id'] == b.victim.id
        assert any(option['type'] == 'feather_fall' for option in prompt['available_reactions'])
        assert 'pending_attack_reaction' not in observer['turn_states'].get(b.rescuer.id, {})
        assert b.combat.entity_positions[b.victim.id] == arrival and b.victim.hp_current == 30
        assert b.rescuer.spell_slots == {'1st': 2} and b.rolls == original_dice
        assert target_record(b)['origin'] == b.origin
        event = deepcopy(target_record(b)['return_event'])
        assert event['position'] == arrival and event['status'] != 'complete'
        assert event['id'] not in view.text and event['id'] not in host_view.text
        retained = await saved(db_session, b)
        assert await replay(client, b, 'parent-exact-waiting', END_CONCENTRATION, b.host, command) == first
        changed = await client.post(b.url + END_CONCENTRATION, headers=b.host,
            json={**command, 'request_id': str(uuid4())})
        assert changed.status_code == 409, changed.text
        decline = b.mode in {'decline', 'concentration'}
        answer = {'character_id': b.rescuer.id, 'target_id': b.victim.id, 'combat_id': b.combat.id,
            'pending_reaction_id': prompt['pending_reaction_id'],
            'reaction_type': 'decline' if decline else 'feather_fall'}
        forbidden = await client.post(b.url + '/reaction', headers=b.host, json=answer)
        forged = await client.post(b.url + '/reaction', headers=b.guest,
            json={**answer, 'target_id': b.caster.id})
        b.record('wrong-operator', forbidden)
        b.record('forged-target', forged)
        assert forbidden.status_code == 403 and forged.status_code == 409, (forbidden.text, forged.text)
        assert await saved(db_session, b) == retained
        chosen = await client.post(b.url + '/reaction', headers=b.guest, json=answer)
        result = b.record('rescue-choice', chosen)
        assert chosen.status_code == 200, chosen.text
        assert_public(result)
        replies.append((b.guest, answer))
        await saved(db_session, b)
        assert b.rescuer.spell_slots == {'1st': 2 if decline else 1}
        assert bool(b.combat.turn_states[b.rescuer.id].get('reaction_used')) is not decline
        if b.mode in {'countered', 'counter-counter'}:
            enemy = next(row for row in b.session.game_state['enemies'] if row['id'] == b.enemies['Enemy counter wizard'])
            assert enemy['spell_slots'].get('3rd', 0) == 0
            assert b.combat.turn_states[enemy['id']]['reaction_used']
        if b.mode == 'counter-counter':
            assert result.get('pending_counterspell') and b.victim.hp_current == 30
            assert b.combat.entity_positions[b.victim.id] == arrival and b.rolls == original_dice
            counter_view = await client.get(b.url, headers=b.host)
            assert counter_view.status_code == 200, counter_view.text
            updated = b.record('counter-counter-owner', counter_view)
            assert_public(updated)
            counter = updated['turn_states'][b.backup.id]['pending_spell_reaction']
            assert counter['caster_id'] == b.enemies['Enemy counter wizard']
            counter_req = {'character_id': b.backup.id, 'target_id': counter['caster_id'], 'combat_id': b.combat.id,
                'pending_reaction_id': counter['pending_reaction_id'],
                'reaction_type': 'counterspell', 'spell_slot_level': 3}
            paid = await client.post(b.url + '/reaction', headers=b.host, json=counter_req)
            result = b.record('counter-counter-choice', paid)
            assert paid.status_code == 200, paid.text
            assert_public(result)
            replies.append((b.host, counter_req))
            await db_session.refresh(b.backup)
            assert b.backup.spell_slots.get('3rd', 0) == 0
        if b.mode == 'concentration':
            await finish_concentration_save(client, db_session, b, replies)
        assert target_record(b)['return_event']['id'] == event['id']
    await saved(db_session, b)
    protected = b.mode in {'cast', 'occupied-fall', 'counter-counter'}
    assert b.victim.hp_current == (30 if protected else 23)
    assert b.combat.entity_positions[b.victim.id] == {**arrival, 'z': 20 if protected else 0}
    assert ('prone' in b.victim.conditions) is not protected
    assert b.caster.concentration is None and b.caster.spell_slots == {'4th': 1}
    assert turn_token(b.combat) == token
    event = target_record(b)['return_event']
    assert event['status'] == 'complete'
    capture(b.mode, 'terminal-event', {'point': b.combat.entity_positions[b.victim.id], 'event': event,
        'hp': b.victim.hp_current, 'dice': b.rolls, 'rescuer_slots': b.rescuer.spell_slots})
    state = await saved(db_session, b)
    terminal = await replay(client, b, 'parent-exact-terminal', END_CONCENTRATION, b.host, command)
    assert terminal['reaction_prompt'] is None and not terminal.get('pending_counterspell'), terminal
    assert event['id'] not in json.dumps(terminal, ensure_ascii=False)
    for index, (headers, answer) in enumerate(replies):
        terminal_reply = await replay(client, b, f'child-{index}-exact-terminal', '/reaction', headers, answer)
        assert terminal_reply.get('reaction_prompt') is None and not terminal_reply.get('pending_counterspell')
    assert await saved(db_session, b) == state
    remaining_dice = [] if protected else [(6, 3), (6, 4)]
    if b.mode == 'concentration':
        remaining_dice += [(20, 1), (20, 20)]
    assert b.rolls == original_dice + remaining_dice
    assert not any(b.dice.values()), b.dice


async def finish_concentration_save(client, db, b, replies):
    view = await client.get(b.url, headers=b.host)
    assert view.status_code == 200, view.text
    body = b.record('fall-concentration-owner', view)
    assert_public(body)
    prompt = body['turn_states'][b.victim.id]['pending_indomitable']
    assert prompt['save_result']['ability'] == 'con' and prompt['save_result']['dc'] == 10
    assert b.victim.hp_current == 23 and b.victim.concentration == 'Bless'
    answer = {'character_id': b.victim.id, 'combat_id': b.combat.id,
        'pending_reaction_id': prompt['pending_reaction_id'], 'reaction_type': 'indomitable'}
    chosen = await client.post(b.url + '/reaction', headers=b.host, json=answer)
    result = b.record('fall-concentration-reroll', chosen)
    assert chosen.status_code == 200 and not result.get('pending_save'), chosen.text
    assert_public(result)
    replies.append((b.host, answer))
    await saved(db, b)
    assert b.victim.concentration == 'Bless' and b.victim.class_resources['indomitable_remaining'] == 0


@pytest.mark.parametrize('return_battle', ['turn-start'], indirect=True)
async def test_native_turn_start_drains_the_return_for_a_non_current_actor(client, db_session,
        return_battle, combat_turn_intent):
    b = return_battle
    await spell_and_end_instructions(client, db_session, b)

    # Stage a saved concentration loss for the next turn hook to consume.
    # The author map, original spell, resulting arrival and all choices run through HTTP.
    b.caster.concentration = None
    await db_session.commit()
    command = await combat_turn_intent(b.session.id)
    first = await client.post(b.url + '/end-turn', headers=b.host, json=command)
    waiting = b.record('original-advance', first)
    assert first.status_code == 200, first.text
    assert_public(waiting)
    await saved(db_session, b)
    token = turn_token(b.combat)
    assert token == f'1:1:{b.rescuer.id}' and b.victim.id != b.rescuer.id
    assert b.combat.entity_positions[b.victim.id] == b.origin and b.victim.hp_current == 30
    before = await saved(db_session, b)
    assert await replay(client, b, 'original-advance-exact-waiting', '/end-turn', b.host, command) == waiting
    view = await client.get(b.url, headers=b.guest)
    owner = b.record('turn-start-rescue-owner', view)
    assert view.status_code == 200, view.text
    assert_public(owner)
    prompt = owner['turn_states'].get(b.rescuer.id, {}).get('pending_attack_reaction')
    assert prompt and prompt['trigger'] == 'fall_damage' and prompt['target_id'] == b.victim.id
    assert await saved(db_session, b) == before
    decline = {'character_id': b.rescuer.id, 'target_id': b.victim.id, 'combat_id': b.combat.id,
        'pending_reaction_id': prompt['pending_reaction_id'], 'reaction_type': 'decline'}
    response = await client.post(b.url + '/reaction', headers=b.guest, json=decline)
    done = b.record('turn-start-decline', response)
    assert response.status_code == 200 and not done.get('reaction_prompt'), response.text
    assert_public(done)
    terminal = await saved(db_session, b)
    assert b.victim.hp_current == 23 and 'prone' in b.victim.conditions
    assert b.combat.entity_positions[b.victim.id] == {**b.origin, 'z': 0}
    assert b.caster.spell_slots == {'4th': 1} and b.rescuer.spell_slots == {'1st': 2}
    assert turn_token(b.combat) == token
    assert target_record(b)['return_event']['status'] == 'complete'
    recalled = await replay(client, b, 'original-advance-exact-terminal', '/end-turn', b.host, command)
    assert (recalled['next_turn_index'], recalled['round_number']) == (1, 1)
    assert not recalled.get('reaction_prompt') and not recalled.get('pending_damage')
    await replay(client, b, 'turn-start-decline-exact-terminal', '/reaction', b.guest, decline)
    assert await saved(db_session, b) == terminal
    assert b.rolls[-3:] == [(20, 1), (6, 3), (6, 4)] and not any(b.dice.values())
