"""Native authored monster Recharge movement and Feather Fall continuations."""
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
from services.ai_counterspell_service import identity as ai_receipt_key
from services.character_control_service import set_character_control
from services.combat_death_save_service import turn_token
from services.dnd_rules import calc_derived
from services.gameplay_domain import read_gameplay_state, write_gameplay_state
from tests.integration.test_ai_recharge_absorb_162 import public_only as recharge_public_only
from tests.integration.test_authored_module_import import auth, upload, upload_env  # noqa: F401
from tests.integration.test_combat_feather_fall_169 import public_only as fall_public_only

pytestmark = pytest.mark.integration

SOURCE = {'x': 14, 'y': 5, 'z': 20}
PEER = {'x': 15, 'y': 5, 'z': 20}
PULL_CASES = {'pull-cast', 'pull-decline'}
COUNTER_CASES = {'enemy-counter', 'counter-counter'}
NO_WINDOW = {'no-caster', 'saved', 'wall', 'stable'}
TAKES_FALL = {'push-decline', 'pull-decline', 'no-caster', 'enemy-counter', 'concentration'}
SPELL_CAST = {'push-cast', 'pull-cast', 'enemy-counter', 'counter-counter', 'two-falls', 'absorb-then-fall'}


@dataclass
class Recharge:
    mode: str
    session: Session
    combat: CombatState
    ward: Character
    peer: Character
    rescuer: Character
    backup: Character | None
    host: dict
    guest: dict
    source_id: str
    counter_id: str | None
    before: dict
    drop: dict
    queues: dict
    rolls: list
    decision: AsyncMock

    @property
    def url(self):
        return f'/game/combat/{self.session.id}'

    def capture(self, label, response, request=None):
        body = response.json()
        if directory := os.environ.get('C178_EVIDENCE_DIR'):
            folder = Path(directory)
            folder.mkdir(parents=True, exist_ok=True)
            (folder / f'{self.mode}-{label}.json').write_text(json.dumps({
                'status': response.status_code, 'request': request, 'body': body,
            }, ensure_ascii=False, indent=2) + '\n', encoding='utf-8', newline='\n')
        return body


@pytest.fixture
async def native_recharge(request, client, db_session, sample_user, sample_character, upload_env, monkeypatch):
    from services import ai_combat_agent, dnd_dice
    from services.langgraph_client import langgraph_client

    mode = request.param
    pull = mode in PULL_CASES
    counter = mode in COUNTER_CASES
    scores = dict(str=10, dex=10, con=10, int=16, wis=10, cha=10)
    ward = sample_character
    ward.char_class, ward.subclass, ward.level = 'Fighter', None, 9
    ward.ability_scores = scores
    ward.derived = {**calc_derived('Fighter', 9, scores), 'hp_max': 100}
    ward.hp_current, ward.known_spells, ward.prepared_spells, ward.spell_slots = 100, [], [], {}
    ward.equipment, ward.class_resources = {}, {'indomitable_remaining': 1}
    ward.conditions, ward.condition_durations, ward.concentration = [], {}, None
    if mode == 'absorb-then-fall':
        ward.subclass = 'Eldritch Knight'
        ward.derived = {**calc_derived('Fighter', 9, scores, ward.subclass), 'hp_max': 100}
        ward.known_spells = ward.prepared_spells = ['Absorb Elements']
        ward.spell_slots = {'1st': 2}
    guest = User(id=str(uuid4()), username='c178_rescuer', password_hash='unused')

    def actor(name, cls, level, spells=(), slots=None, gear=()):
        return Character(id=str(uuid4()), user_id=sample_user.id, name=name, race='Human', char_class=cls,
            level=level, ability_scores=scores, derived={**calc_derived(cls, level, scores), 'hp_max': 100},
            hp_current=100, is_player=False, proficient_saves=[], known_spells=list(spells),
            prepared_spells=list(spells), equipment={'gear': list(gear)}, spell_slots=slots or {})

    peer = actor('Second ward', 'Fighter', 1)
    rescuer = actor('Ledge rescuer', 'Wizard', 3, [] if mode == 'no-caster' else ['Feather Fall'],
        {'1st': 2}, ['Small Feather'])
    backup = actor('Counter-counter wizard', 'Wizard', 5, ['Counterspell'], {'3rd': 1}) if mode == 'counter-counter' else None
    companions = [peer, rescuer, *([backup] if backup else [])]
    db_session.add_all([guest, *companions])
    await db_session.commit()

    before = {'x': 14, 'y': 8 if pull else 4, 'z': 20}
    drop = {**before, 'y': 7 if pull else 3}
    authored_cells = []
    if mode != 'stable':
        authored_cells.append({'x': drop['x'], 'y': 2 if mode == 'wall' else drop['y'],
            'terrain': 'drop', 'label': 'Twenty-foot drop', 'fall_from_z_ft': 20, 'landing_z_ft': 0})
    if mode == 'wall':
        authored_cells.append({'x': drop['x'], 'y': drop['y'], 'terrain': 'wall', 'label': 'Stone parapet'})
    if mode == 'two-falls':
        authored_cells.append({'x': 16, 'y': 5, 'terrain': 'drop', 'label': 'Second twenty-foot drop',
            'fall_from_z_ft': 20, 'landing_z_ft': 0})
    if backup:
        # Backup sees the opposing countercaster while this wall screens Feather Fall.
        authored_cells.append({'x': 2, 'y': 7, 'terrain': 'wall', 'label': 'Counterspell sight break'})
    party = [before, PEER, {'x': 12, 'y': 6, 'z': 20}, *([{'x': 0, 'y': 7, 'z': 20}] if backup else [])]
    monster_positions = {'c178-source': [SOURCE]}
    ability = {'id': 'c178-move', 'name': 'Ledge Snare' if pull else 'Ledge Surge',
        'recharge': '5-6', 'available': True, 'damage_dice': '2d6',
        'damage_type': 'fire' if mode == 'absorb-then-fall' else 'force',
        'reach_or_range': '15 ft' if pull else '5 ft'}
    if pull:
        ability['pull_distance_ft'] = 15
    else:
        ability.update(push_distance_ft=15, save='dex', save_dc=12, half_on_save=True, aoe=True, max_targets=2)
    monsters = [{'id': 'c178-source', 'name': 'Upper ledge monster', 'hp': 100, 'ac': 10,
        'ability_scores': scores, 'recharge_abilities': [ability]}]
    if counter:
        monster_positions['c178-counter'] = [{'x': 0, 'y': 6, 'z': 20}]
        monsters.append({'id': 'c178-counter', 'name': 'Enemy wizard', 'hp': 100, 'ac': 10,
            'ability_scores': scores, 'known_spells': ['Counterspell'], 'prepared_spells': ['Counterspell'],
            'spell_slots': {'3rd': 1}, 'spell_ability': 'int'})
    package = {'format': 'ai-dnd-5e.module', 'schema_version': 1, 'ruleset_id': 'dnd5e-2014',
        'name': 'C178 Authored Recharge Ledge', 'content': {
            'setting': 'An upper floor and a courtyard.', 'plot_summary': 'A monster controls the ledge.',
            'scenes': [{'id': 'c178-ledge', 'name': 'Upper ledge', 'description': 'An upper hall.', 'order': 0,
                'combat_start': {'party': party, 'enemies': monster_positions},
                'battlefield': {'theme': 'ruins', 'cells': authored_cells}}],
            'monsters': monsters}}
    imported = await upload(client, sample_user, json.dumps(package).encode())
    assert imported.status_code == 200, imported.text
    host = auth(sample_user)
    created = await client.post('/game/sessions', headers=host, json={'module_id': imported.json()['id'],
        'player_character_id': ward.id, 'companion_ids': [member.id for member in companions]})
    assert created.status_code == 200, created.text
    session = await db_session.get(Session, created.json()['session_id'])
    initiatives = [16, 8, 4, *([3] if backup else []), 19, *([2] if counter else [])]
    saves = [] if pull else [20 if mode == 'saved' else 1, 1 if mode == 'two-falls' else 20]
    fall_dice = [3, 4] if mode in TAKES_FALL or mode == 'two-falls' else []
    queues = {20: deque([*initiatives, *saves, *([20, 1, 20] if mode == 'concentration' else [])]),
        6: deque([6, 6, *fall_dice])}
    rolls = []

    def die(low, high):
        assert low == 1 and queues.get(high), ('Unexpected gameplay dice', high, rolls)
        value = queues[high].popleft()
        rolls.append((high, value))
        return value

    monkeypatch.setattr(dnd_dice.random, 'randint', die)
    decision = AsyncMock(return_value={'action_type': 'special', 'action_name': ability['name'],
        'target_id': ward.id, 'reason': 'Authored ledge trial', '_planned': True})
    monkeypatch.setattr(ai_combat_agent, 'get_ai_decision', decision)
    monkeypatch.setattr(ai_combat_agent, 'calc_difficulty', lambda _: 'normal')
    dm = AsyncMock(return_value={'success': True, 'result': json.dumps({
        'action_type': 'exploration', 'narrative': 'The upper ledge monster approaches.',
        'needs_check': {'required': False}, 'player_choices': [],
        'state_delta': {'combat_trigger': True, 'initial_enemies': [
            {'monster_id': identity} for identity in monster_positions], 'time_cost_minutes': 0}})})
    monkeypatch.setattr(langgraph_client, 'call_dm_agent', dm)
    entered = await client.post('/game/action', headers=host, json={'session_id': session.id,
        'character_id': ward.id, 'action_text': 'Face the monster on the upper ledge.', 'idempotency_key': str(uuid4())})
    assert entered.status_code == 200 and entered.json().get('combat_triggered'), entered.text
    dm.assert_awaited_once()
    for member in (session, ward, *companions):
        await db_session.refresh(member)
    combat = await db_session.scalar(select(CombatState).where(CombatState.session_id == session.id))
    names = {row['name']: row['id'] for row in session.game_state['enemies']}
    source_id, counter_id = names['Upper ledge monster'], names.get('Enemy wizard')
    assert combat.turn_order[combat.current_turn_index]['character_id'] == source_id
    assert rolls == [(20, value) for value in initiatives]
    assert combat.entity_positions[source_id] == SOURCE
    for member, point in zip([ward, *companions], party, strict=True):
        assert combat.entity_positions[member.id] == point
    if authored_cells:
        drop_cell = authored_cells[0]
        key = f'{drop_cell["x"]}_{drop_cell["y"]}'
        assert combat.grid_data['_authored_fall_cells'][key]['fall_from_z_ft'] == 20
    source = next(row for row in session.game_state['enemies'] if row['id'] == source_id)
    assert source['recharge_abilities'][0][('pull' if pull else 'push') + '_distance_ft'] == 15

    rescuer.user_id, rescuer.is_player = guest.id, True
    session.is_multiplayer, session.host_user_id = True, sample_user.id
    set_character_control(session, rescuer, user_id=guest.id)
    set_character_control(session, peer, user_id=sample_user.id)
    if backup:
        set_character_control(session, backup, user_id=sample_user.id)
    db_session.add_all([
        SessionMember(session_id=session.id, user_id=sample_user.id, character_id=ward.id, role='host'),
        SessionMember(session_id=session.id, user_id=guest.id, character_id=rescuer.id, role='player')])
    combat.turn_order = [{**row, 'is_player': True} if row['character_id'] == rescuer.id else row
        for row in combat.turn_order]
    if mode == 'concentration':
        ward.concentration = 'Bless'
    await db_session.commit()
    b = Recharge(mode, session, combat, ward, peer, rescuer, backup, host, auth(guest), source_id, counter_id,
        before, drop, queues, rolls, decision)
    b.capture('author', imported)
    b.capture('combat-entry', entered)
    return b


def assert_public(value):
    recharge_public_only(value)
    fall_public_only(value)
    private = {'recharge_fall_owner_id', 'recharge_fall_event_id', 'recharge_feather_fall_counterspell',
        '_recharge_fall', '_recharge_fall_event', 'recharge_fall_context', 'recharge_fall', 'recharge_displacement'}
    stack = [value]
    while stack:
        item = stack.pop()
        if isinstance(item, dict):
            assert not private.intersection(item), private.intersection(item)
            stack.extend(item.values())
        elif isinstance(item, list):
            stack.extend(item)


async def state(db, b):
    actors = [b.ward, b.peer, b.rescuer, *([b.backup] if b.backup else [])]
    for row in (b.session, b.combat, *actors):
        await db.refresh(row)
    logs = list((await db.scalars(select(GameLog.id).where(GameLog.session_id == b.session.id))).all())
    return deepcopy((b.session.game_state, b.session.combat_revision, b.combat.turn_states,
        b.combat.entity_positions, turn_token(b.combat), b.rolls, sorted(logs),
        [(actor.hp_current, actor.conditions, actor.spell_slots, actor.class_resources, actor.concentration) for actor in actors]))


async def post(client, b, label, endpoint, headers, command, status=200):
    response = await client.post(b.url + endpoint, headers=headers, json=command)
    result = b.capture(label, response, command)
    assert response.status_code == status, (label, response.status_code, result.get('detail'))
    if status == 200:
        assert_public(result)
    return result


async def get(client, b, label, headers):
    response = await client.get(b.url, headers=headers)
    body = b.capture(label, response)
    assert response.status_code == 200, response.text
    assert_public(body)
    return body


async def replay(client, b, label, endpoint, headers, command):
    first = await post(client, b, label, endpoint, headers, command)
    assert await post(client, b, label + '-repeat', endpoint, headers, command) == first
    return first


def reaction(b, actor, prompt, choice, **fields):
    return {'character_id': actor.id, 'combat_id': b.combat.id, 'reaction_type': choice,
        'pending_reaction_id': prompt['pending_reaction_id'], **fields}


def enemy(b, identity):
    return next(row for row in b.session.game_state['enemies'] if row['id'] == identity)


@pytest.mark.parametrize('native_recharge', ['push-cast', 'push-decline', 'no-caster', 'saved', 'wall', 'stable',
    'pull-cast', 'pull-decline', 'enemy-counter', 'counter-counter', 'concentration', 'two-falls', 'absorb-then-fall'], indirect=True)
async def test_native_recharge_authored_displacement_and_feather_fall(client, db_session, native_recharge):
    b = native_recharge
    root = {'combat_id': b.combat.id, 'expected_turn_token': turn_token(b.combat)}
    dice_after_entry = list(b.rolls)
    first = await post(client, b, 'original-ai-turn', '/ai-turn', b.host, root)
    await state(db_session, b)
    pull = b.mode in PULL_CASES
    injury = 6 if b.mode in {'saved', 'absorb-then-fall'} else 12
    peer_injury = 0 if pull else 12 if b.mode == 'two-falls' else 6
    charge_dice = [(6, 6), (6, 6)]
    if not pull:
        charge_dice.extend([(20, 20 if b.mode == 'saved' else 1), (20, 1 if b.mode == 'two-falls' else 20)])
    if b.mode == 'concentration':
        charge_dice.append((20, 20))
    assert first['damage_roll']['rolls'] == [6, 6] and first['damage_roll']['total'] == 12
    assert not enemy(b, b.source_id)['recharge_abilities'][0]['available']
    replies = []
    if b.mode == 'absorb-then-fall':
        view = await get(client, b, 'absorb-get', b.host)
        waiting_absorb = view['turn_states'][b.ward.id]['pending_attack_reaction']
        assert any(option['type'] == 'absorb_elements' for option in waiting_absorb['options'])
        assert b.ward.hp_current == b.peer.hp_current == 100 and b.combat.entity_positions[b.ward.id] == b.before
        absorb = reaction(b, b.ward, waiting_absorb, 'absorb_elements', target_id=b.source_id, spell_slot_level=1)
        await post(client, b, 'absorb-choice', '/reaction', b.host, absorb)
        replies.append((b.host, absorb))
        await state(db_session, b)
        assert b.ward.spell_slots == {'1st': 1}
        first = await post(client, b, 'original-after-absorb', '/ai-turn', b.host, root)
    if b.mode not in NO_WINDOW:
        owner = await get(client, b, 'rescuer-get', b.guest)
        observer = await get(client, b, 'host-get', b.host)
        prompt = (owner['turn_states'].get(b.rescuer.id) or {}).get('pending_attack_reaction')
        assert prompt and prompt['trigger'] == 'fall_damage' and prompt['target_id'] == b.ward.id
        assert not (observer['turn_states'].get(b.rescuer.id) or {}).get('pending_attack_reaction')
        assert first.get('pending_damage') and first.get('pending_defense') and first.get('reaction_prompt') is None
        assert b.ward.hp_current == 100 - injury and b.peer.hp_current == 100 - peer_injury
        peer_waiting = {**PEER, 'x': 16} if b.mode == 'two-falls' else PEER
        assert b.combat.entity_positions[b.ward.id] == b.drop and b.combat.entity_positions[b.peer.id] == peer_waiting
        assert b.rolls == dice_after_entry + charge_dice
        assert turn_token(b.combat) == root['expected_turn_token']
        assert b.combat.turn_states[b.source_id]['action_used']
        before = await state(db_session, b)
        assert await replay(client, b, 'original-exact-waiting', '/ai-turn', b.host, root) == first
        cast = b.mode in SPELL_CAST
        command = reaction(b, b.rescuer, prompt, 'feather_fall' if cast else 'decline', target_id=b.ward.id)
        await post(client, b, 'wrong-controller', '/reaction', b.host, command, 403)
        await post(client, b, 'forged-fall-target', '/reaction', b.guest, {**command, 'target_id': b.peer.id}, 409)
        assert await state(db_session, b) == before
        if b.mode == 'push-cast':
            key = ai_receipt_key(b.combat.id, root['expected_turn_token'])
            adjudication = read_gameplay_state(b.session)
            missing = adjudication.adjudication.combat_commands.pop(key)
            write_gameplay_state(b.session, adjudication)
            await db_session.commit()
            without_origin = await state(db_session, b)
            await post(client, b, 'missing-original-ai-receipt', '/reaction', b.guest, command, 409)
            assert await state(db_session, b) == without_origin
            adjudication = read_gameplay_state(b.session)
            adjudication.adjudication.combat_commands[key] = missing
            write_gameplay_state(b.session, adjudication)
            await db_session.commit()
        response = await post(client, b, 'fall-choice', '/reaction', b.guest, command)
        replies.append((b.guest, command))
        await state(db_session, b)
        assert b.rescuer.spell_slots == {'1st': 1 if cast else 2}
        if b.mode in COUNTER_CASES:
            assert enemy(b, b.counter_id)['spell_slots'].get('3rd', 0) == 0
        if b.mode == 'counter-counter':
            assert response['pending_counterspell'] and b.ward.hp_current == 100 - injury
            assert b.rolls == dice_after_entry + charge_dice
            view = await get(client, b, 'backup-get', b.host)
            selected = view['turn_states'][b.backup.id]['pending_spell_reaction']
            assert selected['caster_id'] == b.counter_id
            counter = reaction(b, b.backup, selected, 'counterspell', target_id=b.counter_id, spell_slot_level=3)
            await post(client, b, 'counter-choice', '/reaction', b.host, counter)
            replies.append((b.host, counter))
            await state(db_session, b)
            assert b.backup.spell_slots.get('3rd', 0) == 0
        if b.mode == 'concentration':
            view = await get(client, b, 'concentration-get', b.host)
            selected = view['turn_states'][b.ward.id]['pending_indomitable']
            assert selected['save_result']['ability'] == 'con' and selected['save_result']['dc'] == 10
            assert b.ward.hp_current == 81 and b.ward.concentration == 'Bless'
            reroll = reaction(b, b.ward, selected, 'indomitable')
            await post(client, b, 'fall-concentration-choice', '/reaction', b.host, reroll)
            replies.append((b.host, reroll))
            await state(db_session, b)
            assert b.ward.concentration == 'Bless' and b.ward.class_resources['indomitable_remaining'] == 0

    terminal = await state(db_session, b)
    fell = b.mode in TAKES_FALL
    assert b.ward.hp_current == 100 - injury - (7 if fell else 0)
    assert ('prone' in b.ward.conditions) is fell
    expected = (b.before if b.mode in {'saved', 'wall'} else
        {**b.before, 'y': 1} if b.mode == 'stable' else {**b.drop, 'z': 0 if fell else 20})
    assert b.combat.entity_positions[b.ward.id] == expected
    if b.mode == 'two-falls':
        assert b.peer.hp_current == 81 and 'prone' in b.peer.conditions
        assert b.combat.entity_positions[b.peer.id] == {'x': 16, 'y': 5, 'z': 0}
    else:
        assert b.peer.hp_current == 100 - peer_injury and b.combat.entity_positions[b.peer.id] == PEER
    assert b.combat.turn_order[b.combat.current_turn_index]['character_id'] == b.ward.id
    original = await replay(client, b, 'original-exact-terminal', '/ai-turn', b.host, root)
    assert not original.get('pending_defense') and not original.get('pending_save') and not original.get('reaction_prompt')
    assert original['damage'] == injury + peer_injury
    assert original['damage_roll']['rolls'] == [6, 6]
    targets = {row['target_id']: row for row in original['target_results']}
    assert targets[b.ward.id]['target_state']['hp_current'] == b.ward.hp_current
    assert targets[b.ward.id]['forced_movement']['type'] == ('pull' if pull else 'push')
    if b.mode not in {'saved', 'wall', 'stable'}:
        movement = targets[b.ward.id]['forced_movement']
        assert movement['distance_ft'] == 5 and movement['requested_distance_ft'] == 15
        assert movement['to'] == expected
        if fell:
            assert movement['fall']['trigger'] == 'fall_damage' and movement['fall']['final_damage'] == 7
        else:
            assert movement['fall']['protected']
    if not pull:
        assert targets[b.peer.id]['save']['success'] is (b.mode != 'two-falls')
    for index, (headers, command) in enumerate(replies, 1):
        child = await replay(client, b, f'child-{index}-exact-terminal', '/reaction', headers, command)
        assert not child.get('pending_counterspell') and not child.get('reaction_prompt')
    assert await state(db_session, b) == terminal
    expected_dice = [*dice_after_entry, *charge_dice]
    if fell or b.mode == 'two-falls':
        expected_dice.extend([(6, 3), (6, 4)])
    if b.mode == 'concentration':
        expected_dice.extend([(20, 1), (20, 20)])
    assert b.rolls == expected_dice and not any(b.queues.values())
    assert b.decision.await_count == 1
