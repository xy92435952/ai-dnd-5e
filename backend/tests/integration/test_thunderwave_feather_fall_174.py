"""Verify paid Thunderwave pushes against real authored falls and original receipts."""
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
from tests.integration.test_authored_module_import import auth, upload, upload_env  # noqa: F401
from tests.integration.test_combat_feather_fall_169 import public_only
from tests.integration.test_thunderwave_148_acceptance import assert_public, dictionaries

pytestmark = pytest.mark.integration


def evidence(label, value):
    if directory := os.environ.get('C174_EVIDENCE_DIR'):
        folder = Path(directory)
        folder.mkdir(parents=True, exist_ok=True)
        (folder / (label + '.json')).write_text(
            json.dumps(value, ensure_ascii=False, indent=2) + '\n', encoding='utf-8', newline='\n')


@dataclass
class Battle:
    mode: str
    session: Session
    combat: CombatState
    hero: Character
    victim: Character
    rescuer: Character
    counterwizard: Character | None
    host: dict
    guest: dict
    enemies: dict
    rolls: list
    queues: dict

    @property
    def url(self):
        return f'/game/combat/{self.session.id}'

    def record(self, label, response):
        answer = response.json()
        evidence(f'{self.mode}-{label}', {'status': response.status_code, 'body': answer})
        return answer


@pytest.fixture
async def thunder_ledge(request, client, db_session, sample_user, sample_character, upload_env, monkeypatch):
    from services import dnd_dice
    from services.langgraph_client import langgraph_client

    mode = request.param
    counter_test = mode in {'countered', 'counter_counter'}
    hero = sample_character
    hero.char_class, hero.subclass, hero.level = 'Wizard', None, 5
    scores = dict(str=10, dex=10, con=10, int=18, wis=10, cha=10)
    hero.ability_scores, hero.derived = scores, calc_derived('Wizard', 5, scores)
    hero.hp_current = hero.derived['hp_max']
    hero.known_spells = hero.prepared_spells = ['雷鸣波']
    hero.proficient_saves, hero.equipment, hero.class_resources = ['int', 'wis'], {}, {}
    hero.spell_slots = {'1st': 3}
    victim = Character(id=str(uuid4()), user_id=sample_user.id, name='Bridge ward', race='Human',
        char_class='Fighter', level=13 if mode == 'concentration' else 1, ability_scores=scores,
        derived={**calc_derived('Fighter', 13 if mode == 'concentration' else 1, scores), 'hp_max': 30},
        hp_current=30, is_player=False, proficient_saves=[])
    guest = User(id=str(uuid4()), username='c174_rescuer', password_hash='unused')
    spells = [] if mode == 'no_caster' else ['Feather Fall']
    rescuer = Character(id=str(uuid4()), user_id=sample_user.id, name='Bridge wizard', race='Human',
        char_class='Wizard', level=3, ability_scores=scores,
        derived={**calc_derived('Wizard', 3, scores), 'hp_max': 30}, hp_current=30,
        known_spells=spells, prepared_spells=spells, spell_slots={'1st': 2},
        equipment={'gear': ['Small Feather']}, is_player=False)
    if mode == 'concentration':
        victim.concentration = 'Bless'
        victim.class_resources = {'indomitable_remaining': 1}
    counterwizard = None
    if mode == 'counter_counter':
        counterwizard = Character(id=str(uuid4()), user_id=sample_user.id, name='Bridge counterwizard',
            race='Human', char_class='Wizard', level=5, ability_scores=scores,
            derived={**calc_derived('Wizard', 5, scores), 'hp_max': 30}, hp_current=30, is_player=False,
            known_spells=['Counterspell'], prepared_spells=['Counterspell'], spell_slots={'3rd': 1})
        db_session.add(counterwizard)
    companions = [victim, rescuer]
    if counterwizard:
        companions.append(counterwizard)
    db_session.add_all([guest, victim, rescuer])
    await db_session.commit()

    formation = [{'x': 3, 'y': 5, 'z': 20}, {'x': 4, 'y': 5, 'z': 20}, {'x': 2, 'y': 5, 'z': 20}]
    if mode == 'ready':
        formation[1] = {'x': 3, 'y': 6, 'z': 20}
    monsters = {
        'sentry': {'x': 4, 'y': 6, 'z': 20},
        'later-guard': {'x': 5, 'y': 4, 'z': 20},
        'below-guard': {'x': 4, 'y': 4, 'z': 0},
    }
    offset = 10 if counter_test else 0
    for point in [*formation, *monsters.values()]:
        point['x'] += offset
    if counter_test:
        # The enemy is within 60 ft of the rescuer but 65 ft from the original
        # Thunderwave caster. The extra wizard can counter the enemy only.
        monsters['counter-mage'] = {'x': 0, 'y': 5, 'z': 20}
    if counterwizard:
        formation.append({'x': 0, 'y': 6, 'z': 20})
    ids = {key: f'c174-{key}' for key in monsters}
    ledge = {'x': 5 + offset, 'y': 5, 'terrain': 'drop', 'label': 'Twenty-foot ledge',
        'fall_from_z_ft': 20, 'landing_z_ft': 0}
    package = {'format': 'ai-dnd-5e.module', 'schema_version': 1, 'ruleset_id': 'dnd5e-2014',
        'name': 'C174 Authored Bridge', 'content': {
            'setting': 'A bridge twenty feet above a courtyard.', 'plot_summary': 'A guard approaches a mapped drop.',
            'scenes': [{'id': 'c174-bridge', 'name': 'C174 Bridge', 'description': 'A raised bridge.', 'order': 0,
                'combat_start': {'party': formation,
                    'enemies': {ids[key]: [point] for key, point in monsters.items()}},
                'battlefield': {'theme': 'ruins', 'cells': [ledge]}}],
            'monsters': [{'id': identity, 'name': key, 'hp': 100, 'ac': 10, 'ability_scores': scores,
                **({'known_spells': ['Counterspell'], 'prepared_spells': ['Counterspell'],
                    'spell_slots': {'3rd': 1}, 'spell_ability': 'int'} if key == 'counter-mage' else {})}
                for key, identity in ids.items()]}}
    imported = await upload(client, sample_user, json.dumps(package).encode())
    evidence(f'{mode}-author-upload', {'status': imported.status_code, 'body': imported.json()})
    assert imported.status_code == 200, imported.text
    host = auth(sample_user)
    created = await client.post('/game/sessions', headers=host, json={
        'module_id': imported.json()['id'], 'player_character_id': hero.id,
        'companion_ids': [member.id for member in companions]})
    assert created.status_code == 200, created.text
    session = await db_session.get(Session, created.json()['session_id'])
    initiatives = [18, 16, 9, *([8] if counterwizard else []), 13, 12, 1, *([14] if counter_test else [])]
    area_saves = [20 if mode == 'successful_save' else 2, 19, 3]
    extra_saves = [20, 1, 20] if mode == 'concentration' else []
    takes_fall = mode in {'decline', 'no_caster', 'concentration', 'countered'}
    queues = {20: deque(initiatives + area_saves + extra_saves), 8: deque([5, 7]),
        6: deque([3, 4] if takes_fall else [])}
    rolls = []

    def die(low, high):
        assert low == 1 and queues.get(high), ('unexpected gameplay die', high, rolls)
        value = queues[high].popleft()
        rolls.append((high, value))
        return value

    monkeypatch.setattr(dnd_dice.random, 'randint', die)
    dm = AsyncMock(return_value={'success': True, 'result': json.dumps({
        'action_type': 'exploration', 'narrative': 'The bridge guards react.',
        'needs_check': {'required': False}, 'player_choices': [],
        'state_delta': {'combat_trigger': True,
            'initial_enemies': [{'monster_id': identity} for identity in ids.values()],
            'time_cost_minutes': 0}})})
    monkeypatch.setattr(langgraph_client, 'call_dm_agent', dm)
    entered = await client.post('/game/action', headers=host, json={
        'session_id': session.id, 'character_id': hero.id, 'action_text': 'Face the bridge guards.',
        'idempotency_key': str(uuid4())})
    evidence(f'{mode}-actual-combat-entry', {'status': entered.status_code, 'body': entered.json()})
    assert entered.status_code == 200 and entered.json().get('combat_triggered'), entered.text
    dm.assert_awaited_once()
    for entity in (session, hero, *companions):
        await db_session.refresh(entity)
    combat = await db_session.scalar(select(CombatState).where(CombatState.session_id == session.id))
    assert combat is not None and combat.turn_order[combat.current_turn_index]['character_id'] == hero.id
    for actor, point in zip([hero, *companions], formation, strict=True):
        assert combat.entity_positions[actor.id] == point
    enemies = {row['name']: row['id'] for row in session.game_state['enemies']}
    for name, point in monsters.items():
        assert combat.entity_positions[enemies[name]] == point
    assert rolls == [(20, value) for value in initiatives]
    assert combat.grid_data['_authored_fall_cells'][f'{5 + offset}_5']['fall_from_z_ft'] == 20

    # The party was placed by the real author combat entry. Assign a distinct
    # operator so the rescue tests go through actual multiplayer authorization.
    rescuer.user_id, rescuer.is_player = guest.id, True
    session.is_multiplayer, session.host_user_id = True, sample_user.id
    set_character_control(session, victim, user_id=sample_user.id)
    set_character_control(session, rescuer, user_id=guest.id)
    if counterwizard:
        set_character_control(session, counterwizard, user_id=sample_user.id)
    db_session.add_all([
        SessionMember(session_id=session.id, user_id=sample_user.id, character_id=hero.id, role='host'),
        SessionMember(session_id=session.id, user_id=guest.id, character_id=rescuer.id, role='player')])
    combat.turn_order = [{**row, 'is_player': True} if row['character_id'] == rescuer.id else row
        for row in combat.turn_order]
    states = combat.turn_states or {}
    if mode != 'ready':
        combat.turn_states = {**states, victim.id: {**states.get(victim.id, {}), 'movement_used': 3}}
    await db_session.commit()
    return Battle(mode, session, combat, hero, victim, rescuer, counterwizard, host, auth(guest), enemies, rolls, queues)


async def persisted(db, battle):
    s, combat = battle.session, battle.combat
    participants = [battle.hero, battle.victim, battle.rescuer]
    if battle.counterwizard:
        participants.append(battle.counterwizard)
    for value in (s, combat, *participants):
        await db.refresh(value)
    logs = (await db.scalars(select(GameLog.id).where(GameLog.session_id == s.id).order_by(GameLog.id))).all()
    return deepcopy((s.game_state, s.session_revision, s.combat_revision, combat.entity_positions,
        combat.turn_states, battle.hero.spell_slots, battle.rescuer.spell_slots,
        battle.victim.hp_current, battle.victim.conditions, battle.victim.class_resources,
        battle.victim.concentration, list(battle.rolls), logs,
        battle.counterwizard.spell_slots if battle.counterwizard else None))


async def cast(client, battle):
    current = battle.combat.entity_positions[battle.hero.id]
    aim = f"{current['x'] + 1}_{current['y']}"
    body = {'request_id': str(uuid4()), 'combat_id': battle.combat.id, 'caster_id': battle.hero.id,
        'spell_name': '雷鸣波', 'spell_level': 1, 'target_ids': [], 'aoe_center': aim,
        'area_include_origin': False, 'area_face_offset_ft': 0, 'expected_turn_token': turn_token(battle.combat)}
    # The direct menu cast also owns its original receipt after a third party
    # resolves the fall. The split entry exercises the later UI confirmation.
    if battle.mode in {'no_caster', 'successful_save', 'feather_fall'}:
        path = '/spell'
    else:
        preparation = await client.post(battle.url + '/spell-roll', headers=battle.host, json=body)
        data = battle.record('prepare-thunderwave', preparation)
        assert preparation.status_code == 200, preparation.text
        path, body = '/spell-confirm', {'pending_spell_id': data['pending_spell_id']}
    response = await client.post(battle.url + path, headers=battle.host, json=body)
    body_result = battle.record('paid-thunderwave', response)
    assert response.status_code == 200, response.text
    assert_public(body_result)
    return path, body, body_result


def rows_by_id(value):
    return {row['target_id']: row for row in value['target_results']}


def assert_area_results(battle, response):
    rows = rows_by_id(response)
    assert set(rows) == {battle.victim.id, battle.enemies['sentry'], battle.enemies['later-guard']}
    assert [row['target_id'] for row in response['target_results']] == [
        battle.victim.id, battle.enemies['sentry'], battle.enemies['later-guard']]
    assert rows[battle.victim.id]['damage'] == (6 if battle.mode == 'successful_save' else 12)
    assert rows[battle.enemies['sentry']]['damage'] == 6
    assert rows[battle.enemies['later-guard']]['damage'] == 12
    expected = (20 if battle.mode == 'successful_save' else 2, 19, 3)
    actual = [row['save']['d20'] for row in response['target_results']]
    assert tuple(actual) == expected
    assert all(row['save']['ability'] == 'con' for row in response['target_results'])
    return rows


def assert_public_response(value):
    assert_public(value)
    public_only(value)
    private = {'area_push_fall', 'area_push_feather_fall_counterspell', '_area_push_fall_concentration',
        'fall_event', 'fall_wait', 'payment_id', 'pending_snapshot', 'pending_movement_continuation'}
    for row in dictionaries(value):
        assert not private.intersection(row), private.intersection(row)


async def replay_exact(client, battle, label, path, headers, payload):
    first = await client.post(battle.url + path, headers=headers, json=payload)
    result = battle.record(label, first)
    second = await client.post(battle.url + path, headers=headers, json=payload)
    assert first.status_code == second.status_code == 200 and second.json() == result, second.text
    assert_public_response(result)
    return result


@pytest.mark.parametrize('thunder_ledge', ['feather_fall', 'decline', 'no_caster',
    'successful_save', 'concentration'], indirect=True)
async def test_native_high_thunderwave_preserves_its_paid_fall_continuation(client, db_session, thunder_ledge):
    b = thunder_ledge
    falling = b.mode != 'successful_save'
    protected = b.mode == 'feather_fall'
    waits = b.mode in {'feather_fall', 'decline', 'concentration'}
    awaiting_concentration = b.mode == 'concentration'
    parent_path, parent_body, first = await cast(client, b)
    await persisted(db_session, b)
    child_commands = []
    if awaiting_concentration:
        # Keep Indomitable for a separate DC 10 check after landing. The
        # original failed CON save is saved and explicitly accepted first.
        assert first['pending_save'] and not first['pending_movement']
        read = await client.get(b.url, headers=b.host)
        assert read.status_code == 200
        view = b.record('original-thunderwave-save-window', read)
        original = view['turn_states'][b.victim.id]['pending_indomitable']
        assert original['save_result']['ability'] == 'con' and original['save_result']['dc'] == 15
        keep = {'character_id': b.victim.id, 'target_id': b.victim.id, 'combat_id': b.combat.id,
            'pending_reaction_id': original['pending_reaction_id'], 'reaction_type': 'decline'}
        if original.get('pending_spell_id'):
            keep['pending_spell_id'] = original['pending_spell_id']
        accepted = await client.post(b.url + '/reaction', headers=b.host, json=keep)
        first = b.record('accepted-original-thunderwave-save', accepted)
        assert accepted.status_code == 200, accepted.text
        child_commands.append(('original-con', b.host, keep))
        await persisted(db_session, b)
    assert b.hero.spell_slots == {'1st': 2} and b.combat.turn_states[b.hero.id]['action_used']
    later = b.enemies['later-guard']
    sentry = b.enemies['sentry']
    below = b.enemies['below-guard']
    assert {row['id']: row['hp_current'] for row in b.session.game_state['enemies']} == {
        later: 88, sentry: 94, below: 100}
    assert b.combat.entity_positions[sentry] == {'x': 4, 'y': 6, 'z': 20}
    assert b.combat.entity_positions[below] == {'x': 4, 'y': 4, 'z': 0}
    assert ([(8, value) for value in (5, 7)] == [item for item in b.rolls if item[0] == 8])

    if waits:
        assert first['pending_movement'], first
        assert b.victim.hp_current == 18 and b.combat.entity_positions[b.victim.id] == {'x': 5, 'y': 5, 'z': 20}
        assert b.combat.entity_positions[later] == {'x': 5, 'y': 4, 'z': 20}
        assert len(b.rolls) == (12 if awaiting_concentration else 11)
        before = await persisted(db_session, b)
        guest_read = await client.get(b.url, headers=b.guest)
        host_read = await client.get(b.url, headers=b.host)
        assert guest_read.status_code == host_read.status_code == 200
        guest_view = b.record('rescuer-window', guest_read)
        host_view = b.record('caster-observer', host_read)
        assert_public_response(guest_view)
        assert_public_response(host_view)
        prompt = guest_view['turn_states'][b.rescuer.id].get('pending_attack_reaction')
        assert prompt and prompt['trigger'] == 'fall_damage' and prompt['target_id'] == b.victim.id
        assert 'pending_attack_reaction' not in host_view['turn_states'].get(b.rescuer.id, {})
        assert any(item['type'] == 'feather_fall' for item in prompt['available_reactions'])
        waiting = await replay_exact(client, b, 'original-exact-waiting', parent_path, b.host, parent_body)
        assert waiting['pending_movement']
        choice = {'character_id': b.rescuer.id, 'target_id': b.victim.id, 'combat_id': b.combat.id,
            'pending_reaction_id': prompt['pending_reaction_id'],
            'reaction_type': 'feather_fall' if protected else 'decline'}
        denied = await client.post(b.url + '/reaction', headers=b.host, json=choice)
        b.record('wrong-controller', denied)
        assert denied.status_code == 403, denied.text
        wrong_target = await client.post(b.url + '/reaction', headers=b.guest,
            json={**choice, 'target_id': sentry})
        b.record('wrong-fall-target', wrong_target)
        assert wrong_target.status_code == 409, wrong_target.text
        assert await persisted(db_session, b) == before

        answer = await client.post(b.url + '/reaction', headers=b.guest, json=choice)
        answer_data = b.record('actual-rescue-response', answer)
        assert answer.status_code == 200, answer.text
        child_commands.append(('fall-choice', b.guest, choice))
        if awaiting_concentration:
            assert answer_data['pending_movement'] and answer_data['pending_save']
            await persisted(db_session, b)
            assert b.victim.hp_current == 11 and b.victim.concentration == 'Bless'
            assert b.combat.entity_positions[b.victim.id] == {'x': 5, 'y': 5, 'z': 0}
            assert b.combat.entity_positions[later] == {'x': 5, 'y': 4, 'z': 20}
            check = await client.get(b.url, headers=b.host)
            check_view = b.record('after-landing-concentration-window', check)
            assert check.status_code == 200
            saved_prompt = check_view['turn_states'][b.victim.id]['pending_indomitable']
            assert saved_prompt['save_result']['ability'] == 'con' and saved_prompt['save_result']['dc'] == 10
            reroll = {'character_id': b.victim.id, 'target_id': b.victim.id, 'combat_id': b.combat.id,
                'pending_reaction_id': saved_prompt['pending_reaction_id'], 'reaction_type': 'indomitable'}
            decision = await client.post(b.url + '/reaction', headers=b.host, json=reroll)
            assert decision.status_code == 200, decision.text
            final = b.record('after-landing-indomitable', decision)
            child_commands.append(('landing-con', b.host, reroll))
        else:
            final = answer_data
        assert not final['pending_movement'] and not final.get('pending_save')

    terminal = await persisted(db_session, b)
    final_parent = await replay_exact(client, b, 'original-thunderwave-terminal', parent_path, b.host, parent_body)
    assert not final_parent['pending_movement']
    area = assert_area_results(b, final_parent)
    assert b.combat.entity_positions[later] == {'x': 7, 'y': 3, 'z': 20}
    assert area[later]['forced_movement']['distance_ft'] == 10
    assert b.combat.turn_states[b.victim.id]['movement_used'] == 3
    assert not b.combat.turn_states[b.victim.id].get('reaction_used')
    assert 'pending_movement_continuation' not in b.combat.turn_states[b.victim.id]
    assert b.rescuer.spell_slots == {'1st': (1 if protected else 2)}
    assert bool(b.combat.turn_states.get(b.rescuer.id, {}).get('reaction_used')) is protected
    if falling:
        effect = area[b.victim.id]['forced_movement']
        assert effect['distance_ft'] == 5 and effect['path'] == [{'x': 5, 'y': 5, 'z': 20}]
        assert b.combat.entity_positions[b.victim.id] == {'x': 5, 'y': 5, 'z': 20 if protected else 0}
        assert b.victim.hp_current == (18 if protected else 11)
        assert ('prone' in b.victim.conditions) is not protected
        if not protected:
            hazard, = effect['hazards']
            assert hazard['trigger'] == 'fall_damage' and hazard['rolled_damage'] == 7
    else:
        assert b.victim.hp_current == 24
        assert b.combat.entity_positions[b.victim.id] == {'x': 4, 'y': 5, 'z': 20}
    if awaiting_concentration:
        assert b.victim.class_resources['indomitable_remaining'] == 0 and b.victim.concentration == 'Bless'
    for label, actor_headers, body in child_commands:
        replay = await replay_exact(client, b, f'{label}-terminal', '/reaction', actor_headers, body)
        assert not replay['pending_movement'] and not replay.get('pending_save')
    assert await persisted(db_session, b) == terminal
    assert not any(b.queues.values()), b.queues
    evidence(f'{b.mode}-terminal-dice', {
        'rolls': b.rolls, 'positions': b.combat.entity_positions, 'hero_slots': b.hero.spell_slots,
        'rescuer_slots': b.rescuer.spell_slots, 'victim_hp': b.victim.hp_current,
        'fall_prone': 'prone' in b.victim.conditions, 'combat_revision': b.session.combat_revision})


@pytest.mark.parametrize('thunder_ledge', ['countered', 'counter_counter'], indirect=True)
async def test_native_counterspell_releases_only_the_original_thunderwave_push(client, db_session, thunder_ledge):
    b = thunder_ledge
    succeeds = b.mode == 'counter_counter'
    parent_path, parent_body, first = await cast(client, b)
    await persisted(db_session, b)
    assert first['pending_movement']
    assert b.victim.hp_current == 18 and b.combat.entity_positions[b.victim.id] == {'x': 15, 'y': 5, 'z': 20}
    later_id = b.enemies['later-guard']
    counter_id = b.enemies['counter-mage']
    assert b.combat.entity_positions[later_id] == {'x': 15, 'y': 4, 'z': 20}
    assert next(row for row in b.session.game_state['enemies'] if row['id'] == counter_id)['spell_slots'] == {'3rd': 1}
    original_rolls = list(b.rolls)
    read = await client.get(b.url, headers=b.guest)
    assert read.status_code == 200
    prompt = b.record('rescuer-window-before-counterspell', read)['turn_states'][b.rescuer.id]['pending_attack_reaction']
    feather_fall = {'character_id': b.rescuer.id, 'target_id': b.victim.id, 'combat_id': b.combat.id,
        'pending_reaction_id': prompt['pending_reaction_id'], 'reaction_type': 'feather_fall'}
    response = await client.post(b.url + '/reaction', headers=b.guest, json=feather_fall)
    result = b.record('feather-fall-counter-response', response)
    assert response.status_code == 200, response.text
    await persisted(db_session, b)
    assert b.hero.spell_slots == {'1st': 2} and b.rescuer.spell_slots == {'1st': 1}
    enemy = next(row for row in b.session.game_state['enemies'] if row['id'] == counter_id)
    evidence(f'{b.mode}-paid-counter-enemy-state', {
        'slot': enemy['spell_slots'], 'reaction_used': b.combat.turn_states.get(counter_id, {}).get('reaction_used')})
    if not succeeds:
        assert enemy['spell_slots'].get('3rd', 0) == 0
    choices = [(b.guest, feather_fall)]
    if succeeds:
        assert result['pending_movement'] and result['pending_counterspell'], result
        assert b.victim.hp_current == 18 and b.combat.entity_positions[b.victim.id] == {'x': 15, 'y': 5, 'z': 20}
        assert b.combat.entity_positions[later_id] == {'x': 15, 'y': 4, 'z': 20}
        assert b.rolls == original_rolls
        before = await persisted(db_session, b)
        assert b.counterwizard.spell_slots == {'3rd': 1}
        read = await client.get(b.url, headers=b.host)
        assert read.status_code == 200
        choices_view = b.record('counter-counterspell-window', read)
        assert_public_response(choices_view)
        counter = choices_view['turn_states'][b.counterwizard.id]['pending_spell_reaction']
        assert counter['caster_id'] == counter_id and counter['spell_name'] == '反制法术'
        assert enemy['spell_slots'].get('3rd', 0) == 0
        assert b.combat.turn_states[counter_id]['reaction_used']
        counter_choice = {'character_id': b.counterwizard.id, 'target_id': counter_id, 'combat_id': b.combat.id,
            'pending_reaction_id': counter['pending_reaction_id'], 'reaction_type': 'counterspell', 'spell_slot_level': 3}
        deny = await client.post(b.url + '/reaction', headers=b.guest, json=counter_choice)
        b.record('counterspell-wrong-controller', deny)
        assert deny.status_code == 403, deny.text
        waiting = await replay_exact(client, b, 'paid-area-during-counter', parent_path, b.host, parent_body)
        assert waiting['pending_movement']
        assert waiting['reaction_prompt']['instant_spell_id'] == counter['instant_spell_id']
        assert await persisted(db_session, b) == before
        terminal = await client.post(b.url + '/reaction', headers=b.host, json=counter_choice)
        result = b.record('counter-counter-response', terminal)
        assert terminal.status_code == 200, terminal.text
        await db_session.refresh(b.counterwizard)
        assert b.counterwizard.spell_slots.get('3rd', 0) == 0
        choices.append((b.host, counter_choice))
    assert not result['pending_movement'], result
    assert not result.get('pending_counterspell')
    saved = await persisted(db_session, b)
    assert b.victim.hp_current == (18 if succeeds else 11)
    assert b.combat.entity_positions[b.victim.id] == {'x': 15, 'y': 5, 'z': 20 if succeeds else 0}
    assert b.combat.entity_positions[later_id] == {'x': 17, 'y': 3, 'z': 20}
    assert b.rolls == original_rolls + ([] if succeeds else [(6, 3), (6, 4)])
    parent = await replay_exact(client, b, 'original-thunderwave-after-counter', parent_path, b.host, parent_body)
    rows = assert_area_results(b, parent)
    assert rows[b.victim.id]['forced_movement']['distance_ft'] == 5
    for headers, choice in choices:
        read = await replay_exact(client, b, f'{choice["reaction_type"]}-exact-after-counter', '/reaction', headers, choice)
        assert not read.get('pending_counterspell') and not read['pending_movement']
    assert await persisted(db_session, b) == saved
    assert not any(b.queues.values()), b.queues
    evidence(f'{b.mode}-terminal-dice', {'rolls': b.rolls, 'positions': b.combat.entity_positions,
        'hero_slots': b.hero.spell_slots, 'rescuer_slots': b.rescuer.spell_slots,
        'enemy_counter_slots': next(row['spell_slots'] for row in b.session.game_state['enemies'] if row['id'] == counter_id),
        'victim_hp': b.victim.hp_current})


@pytest.mark.parametrize('thunder_ledge', ['ready'], indirect=True)
async def test_native_ready_thunderwave_restores_the_triggering_move(client, db_session, thunder_ledge, combat_turn_intent):
    b = thunder_ledge
    ready = {'entity_id': b.hero.id, 'combat_id': b.combat.id, 'action_type': 'spell', 'target_id': b.victim.id,
        'trigger': 'target_moves', 'trigger_match': 'any_movement', 'spell_name': '雷鸣波', 'spell_level': 1,
        'aoe_direction': '1_0', 'area_include_origin': False, 'area_face_offset_ft': 0,
        'expected_turn_token': turn_token(b.combat), 'request_id': str(uuid4())}
    declaration = await client.post(b.url + '/ready-action', headers=b.host, json=ready)
    declared = b.record('thunderwave-ready-declaration', declaration)
    assert declaration.status_code == 200, declaration.text
    await db_session.refresh(b.hero)
    assert b.hero.spell_slots == {'1st': 2}
    ended = await client.post(b.url + '/end-turn', headers=b.host, json=await combat_turn_intent(b.session.id))
    b.record('ready-turn-advance', ended)
    assert ended.status_code == 200, ended.text
    await db_session.refresh(b.combat)
    assert b.combat.turn_order[b.combat.current_turn_index]['character_id'] == b.victim.id
    move = {'entity_id': b.victim.id, 'combat_id': b.combat.id, 'to_x': 6, 'to_y': 4,
        'expected_turn_token': turn_token(b.combat), 'request_id': str(uuid4())}
    interrupted = await client.post(b.url + '/move', headers=b.host, json=move)
    root = b.record('ready-original-move', interrupted)
    assert interrupted.status_code == 200 and root['pending_movement'], interrupted.text
    await db_session.refresh(b.combat)
    assert b.combat.entity_positions[b.victim.id] == {'x': 4, 'y': 5, 'z': 20}
    assert root['movement_used'] == 1
    waiting = await client.get(b.url, headers=b.host)
    assert waiting.status_code == 200
    trigger = b.record('before-ready-release', waiting)['turn_states'][b.hero.id]['pending_ready_trigger']
    release = {'character_id': b.hero.id, 'target_id': b.victim.id, 'combat_id': b.combat.id,
        'pending_reaction_id': trigger['pending_reaction_id'], 'reaction_type': 'ready_spell'}
    released = await client.post(b.url + '/reaction', headers=b.host, json=release)
    partial = b.record('thunderwave-ready-release', released)
    assert released.status_code == 200 and partial['pending_movement'], released.text
    await persisted(db_session, b)
    assert b.victim.hp_current == 18 and b.combat.entity_positions[b.victim.id] == {'x': 5, 'y': 5, 'z': 20}
    assert b.combat.turn_states[b.hero.id]['reaction_used'] and b.hero.concentration is None
    read = await client.get(b.url, headers=b.guest)
    assert read.status_code == 200
    prompt = b.record('nested-ready-rescuer-window', read)['turn_states'][b.rescuer.id]['pending_attack_reaction']
    assert prompt['trigger'] == 'fall_damage' and prompt['target_id'] == b.victim.id
    feather = {'character_id': b.rescuer.id, 'target_id': b.victim.id, 'combat_id': b.combat.id,
        'pending_reaction_id': prompt['pending_reaction_id'], 'reaction_type': 'feather_fall'}
    result = await client.post(b.url + '/reaction', headers=b.guest, json=feather)
    done = b.record('nested-ready-fall-completed', result)
    assert result.status_code == 200 and not done['pending_movement'], result.text
    saved = await persisted(db_session, b)
    completed_move = await replay_exact(client, b, 'nested-ready-original-move-terminal', '/move', b.host, move)
    assert not completed_move['pending_movement'] and completed_move['movement_used'] == 1
    assert completed_move['entity_positions'][b.victim.id] == {'x': 5, 'y': 5, 'z': 20}
    effect, = completed_move['ready_action_results']
    area = assert_area_results(b, effect)
    assert area[b.victim.id]['forced_movement']['distance_ft'] == 5
    assert area[b.enemies['later-guard']]['forced_movement']['distance_ft'] == 10
    for headers, choice in [(b.host, release), (b.guest, feather)]:
        replay = await replay_exact(client, b, f'nested-{choice["reaction_type"]}-terminal', '/reaction', headers, choice)
        assert not replay['pending_movement']
    ready_replay = await replay_exact(client, b, 'nested-ready-declaration-replayed', '/ready-action', b.host, ready)
    assert ready_replay == declared
    assert b.hero.spell_slots == {'1st': 2} and b.rescuer.spell_slots == {'1st': 1}
    assert await persisted(db_session, b) == saved and not any(b.queues.values())
    evidence('ready-terminal-dice', {'rolls': b.rolls, 'positions': b.combat.entity_positions,
        'hero_slots': b.hero.spell_slots, 'rescuer_slots': b.rescuer.spell_slots, 'victim_hp': b.victim.hp_current})
