"""Native prepared, opportunity and AI weapon pushes into an authored fall."""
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

pytestmark = pytest.mark.integration


def capture(label, payload):
    if directory := os.environ.get('C175_EVIDENCE_DIR'):
        folder = Path(directory)
        folder.mkdir(parents=True, exist_ok=True)
        (folder / (label + '.json')).write_text(json.dumps(payload, ensure_ascii=False, indent=2) + '\n',
            encoding='utf-8', newline='\n')


@dataclass
class Battle:
    mode: str
    session: Session
    combat: CombatState
    hero: Character
    fighter: Character
    ward: Character
    rescuer: Character
    host: dict
    guest: dict
    monster_id: str
    drop: dict
    queues: dict
    rolls: list
    helper: Character | None

    @property
    def url(self):
        return f'/game/combat/{self.session.id}'

    @property
    def source(self):
        return self.mode.split('_', 1)[0]

    @property
    def target_id(self):
        return self.ward.id if self.source == 'ready' else self.monster_id

    def record(self, label, response):
        body = response.json()
        capture(f'{self.mode}-{label}', {'status': response.status_code, 'body': body})
        return body


def fighter_stats(actor, *, ranged, level):
    scores = dict(str=16, dex=16, con=14, int=10, wis=10, cha=10)
    weapon = {'name': 'Longbow', 'equipped': True, 'ammo': 10} if ranged else {'name': 'Longsword', 'equipped': True}
    actor.level, actor.char_class, actor.subclass = level, 'Fighter', 'Battle Master'
    actor.ability_scores = scores
    actor.derived = {**calc_derived('Fighter', level, scores, 'Battle Master'), 'hp_max': 50}
    actor.hp_current, actor.equipment = 50, {'weapons': [weapon]}
    actor.class_resources = {'superiority_dice_remaining': 3, 'maneuvers_known': ['pushing']}
    actor.prepared_spells, actor.known_spells, actor.spell_slots = [], [], {}


@pytest.fixture
async def pushing_ledge(request, client, db_session, sample_user, sample_character, upload_env, monkeypatch):
    from services import dnd_dice
    from services.langgraph_client import langgraph_client

    mode = request.param
    source = mode.split('_', 1)[0]
    hero = sample_character
    fighter_stats(hero, ranged=source == 'ready', level=10)
    guest = User(id=str(uuid4()), username='c175_rescuer', password_hash='unused')
    plain = dict(str=10, dex=10, con=10, int=16, wis=10, cha=10)
    ward = Character(id=str(uuid4()), user_id=sample_user.id, name='Ledge ward', race='Human',
        char_class='Fighter', level=1, ability_scores=plain, derived={**calc_derived('Fighter', 1, plain), 'hp_max': 50},
        hp_current=50, is_player=False, proficient_saves=[], equipment={}, class_resources={})
    rescuer = Character(id=str(uuid4()), user_id=sample_user.id, name='Ledge wizard', race='Human',
        char_class='Wizard', level=3, ability_scores=plain, derived={**calc_derived('Wizard', 3, plain), 'hp_max': 30},
        hp_current=30, known_spells=['Feather Fall'], prepared_spells=['Feather Fall'], spell_slots={'1st': 2},
        equipment={'gear': ['Small Feather']}, is_player=False)
    helper = None
    if mode == 'ready_counter_counter':
        helper = Character(id=str(uuid4()), user_id=sample_user.id, name='Counter guardian', race='Human',
            char_class='Wizard', level=5, ability_scores=plain,
            derived={**calc_derived('Wizard', 5, plain), 'hp_max': 30}, hp_current=30,
            known_spells=['Counterspell'], prepared_spells=['Counterspell'], spell_slots={'3rd': 1},
            equipment={}, is_player=False)
        db_session.add(helper)
    fighter = hero
    if mode == 'ready_concentration':
        ward.level = 13
        ward.derived = {**calc_derived('Fighter', 13, plain), 'hp_max': 50}
        ward.concentration = 'Bless'
        ward.class_resources = {'indomitable_remaining': 1}
    if source == 'ai':
        fighter_stats(ward, ranged=False, level=3)
        fighter = ward
    db_session.add_all([guest, ward, rescuer])
    await db_session.commit()

    if source == 'ready':
        positions, drop, initiatives = [(5, 5), (5, 7), (3, 8), (12, 2)], (5, 9), [18, 16, 4, 8]
    elif source == 'opportunity':
        positions, drop, initiatives = [(8, 6), (5, 5), (4, 7), (8, 5)], (6, 4), [18, 8, 4, 16]
    else:
        positions, drop, initiatives = [(9, 8), (5, 5), (7, 8), (5, 6)], (5, 7), [18, 16, 4, 8]
    party = [{'x': x, 'y': y, 'z': 20} for x, y in positions[:3]]
    monster_point = {'x': positions[-1][0], 'y': positions[-1][1], 'z': 20}
    drop_point = {'x': drop[0], 'y': drop[1], 'z': 20}
    monsters = {'ability_scores': plain}
    if helper:
        party.append({'x': 12, 'y': 3, 'z': 20})
        initiatives.insert(3, 2)
        monsters.update(known_spells=['Counterspell'], prepared_spells=['Counterspell'],
            spell_slots={'3rd': 1}, spell_ability='int')
    source_monster = 'c175-moving-guard'
    package = {'format': 'ai-dnd-5e.module', 'schema_version': 1, 'ruleset_id': 'dnd5e-2014',
        'name': 'C175 Authored Ledge', 'content': {
            'setting': 'A raised balcony overlooks a lower ledge.', 'plot_summary': 'The ledge guard patrols.',
            'scenes': [{'id': 'c175-ledge', 'name': 'C175 Ledge', 'description': 'An exposed raised balcony.',
                'order': 0, 'combat_start': {'party': party, 'enemies': {source_monster: [monster_point]}},
                'battlefield': {'theme': 'ruins', 'cells': [{'x': drop[0], 'y': drop[1], 'terrain': 'drop',
                    'label': 'Twenty-foot ledge', 'fall_from_z_ft': 20, 'landing_z_ft': 0}]}}],
            'monsters': [{'id': source_monster, 'name': 'Ledge guard', 'hp': 100, 'ac': 10,
                **monsters}]}}
    uploaded = await upload(client, sample_user, json.dumps(package).encode())
    assert uploaded.status_code == 200, uploaded.text
    capture(f'{mode}-author-upload', {'status': uploaded.status_code, 'body': uploaded.json()})
    host = auth(sample_user)
    created = await client.post('/game/sessions', headers=host, json={
        'module_id': uploaded.json()['id'], 'player_character_id': hero.id, 'companion_ids': [ward.id, rescuer.id] + ([helper.id] if helper else [])})
    assert created.status_code == 200, created.text
    session = await db_session.get(Session, created.json()['session_id'])
    rolls = []
    queues = {20: deque(initiatives), 8: deque(), 10: deque(), 6: deque()}

    def die(low, high):
        assert low == 1 and queues.get(high), ('unexpected rule die', high, rolls)
        result = queues[high].popleft()
        rolls.append((high, result))
        return result

    monkeypatch.setattr(dnd_dice.random, 'randint', die)
    dm = AsyncMock(return_value={'success': True, 'result': json.dumps({
        'action_type': 'exploration', 'narrative': 'The guard engages.',
        'needs_check': {'required': False}, 'player_choices': [], 'state_delta': {'combat_trigger': True,
            'initial_enemies': [{'monster_id': source_monster}], 'time_cost_minutes': 0}})})
    monkeypatch.setattr(langgraph_client, 'call_dm_agent', dm)
    entered = await client.post('/game/action', headers=host, json={
        'session_id': session.id, 'character_id': hero.id, 'action_text': 'Face the guard.',
        'idempotency_key': str(uuid4())})
    assert entered.status_code == 200 and entered.json().get('combat_triggered'), entered.text
    capture(f'{mode}-actual-combat-entry', {'status': entered.status_code, 'body': entered.json()})
    dm.assert_awaited_once()
    for item in (session, hero, ward, rescuer):
        await db_session.refresh(item)
    combat = await db_session.scalar(select(CombatState).where(CombatState.session_id == session.id))
    assert combat and rolls == [(20, number) for number in initiatives]
    monster_id = session.game_state['enemies'][0]['id']
    assert combat.turn_order[combat.current_turn_index]['character_id'] == hero.id
    expected_positions = {hero.id: party[0], ward.id: party[1], rescuer.id: party[2],
        monster_id: monster_point}
    if helper:
        await db_session.refresh(helper)
        expected_positions[helper.id] = party[3]
        set_character_control(session, helper, user_id=sample_user.id)
    assert combat.entity_positions == expected_positions
    assert combat.grid_data['_authored_fall_cells'][f'{drop[0]}_{drop[1]}']['fall_from_z_ft'] == 20

    rescuer.user_id, rescuer.is_player = guest.id, True
    session.is_multiplayer, session.host_user_id = True, sample_user.id
    set_character_control(session, ward, user_id=None if source == 'ai' else sample_user.id)
    set_character_control(session, rescuer, user_id=guest.id)
    db_session.add_all([
        SessionMember(session_id=session.id, user_id=sample_user.id, character_id=hero.id, role='host'),
        SessionMember(session_id=session.id, user_id=guest.id, character_id=rescuer.id, role='player'),
    ])
    combat.turn_order = [{**row, 'is_player': True} if row['character_id'] == rescuer.id else row
        for row in combat.turn_order]
    await db_session.commit()
    return Battle(mode, session, combat, hero, fighter, ward, rescuer, host, auth(guest), monster_id,
        drop_point, queues, rolls, helper)


def choice(b, reactor, prompt, kind, **options):
    return {'character_id': reactor.id, 'combat_id': b.combat.id,
        'pending_reaction_id': prompt['pending_reaction_id'], 'reaction_type': kind,
        'target_id': prompt['target_id'], **options}


async def persisted(db, b):
    for value in (b.session, b.combat, b.hero, b.ward, b.rescuer):
        await db.refresh(value)
    logs = (await db.scalars(select(GameLog.id).where(GameLog.session_id == b.session.id).order_by(GameLog.id))).all()
    return deepcopy((b.session.game_state, b.session.session_revision, b.session.combat_revision,
        b.combat.current_turn_index, b.combat.entity_positions, b.combat.turn_states, b.fighter.class_resources,
        b.fighter.equipment, b.ward.hp_current, b.ward.conditions, b.rescuer.spell_slots, logs))


def target(b):
    if b.source == 'ready':
        return b.ward.hp_current, b.ward.conditions
    enemy = next(enemy for enemy in b.session.game_state['enemies'] if enemy['id'] == b.target_id)
    return enemy['hp_current'], enemy.get('conditions', [])


async def post(client, b, label, path, body, headers=None, *, verify_public=True):
    response = await client.post(b.url + path, headers=headers or b.host, json=body)
    result = b.record(label, response)
    assert response.status_code == 200, response.text
    if verify_public:
        public_only(result)
    return result


async def read_prompt(client, b, key, actor, headers, label, *, verify_public=True):
    response = await client.get(b.url, headers=headers)
    result = b.record(label, response)
    assert response.status_code == 200, response.text
    if verify_public:
        public_only(result)
    return result['turn_states'].get(actor.id, {}).get(key)


async def exact(client, b, db, label, endpoint, command, headers=None):
    before, dice = await persisted(db, b), list(b.rolls)
    first = await post(client, b, label + '-replay', endpoint, command, headers=headers)
    second = await post(client, b, label + '-replayed-again', endpoint, command, headers=headers)
    assert first == second
    assert await persisted(db, b) == before and b.rolls == dice
    return first


async def start_ready(client, db, b, turn_intent, *, movement_cost=1, attack_dice=(17,)):
    ready = {'entity_id': b.fighter.id, 'combat_id': b.combat.id, 'action_type': 'attack',
        'target_id': b.target_id, 'trigger': 'target_moves', 'trigger_match': 'any_movement', 'is_ranged': True,
        'expected_turn_token': turn_token(b.combat), 'request_id': str(uuid4())}
    declared = await post(client, b, 'declare-ready', '/ready-action', ready)
    await post(client, b, 'advance-to-ward', '/end-turn', await turn_intent(b.session.id))
    await db.refresh(b.combat)
    assert b.combat.turn_order[b.combat.current_turn_index]['character_id'] == b.ward.id
    move = {'entity_id': b.target_id, 'combat_id': b.combat.id, 'to_x': 5, 'to_y': 10,
        'expected_turn_token': turn_token(b.combat), 'request_id': str(uuid4())}
    initial = await post(client, b, 'original-move', '/move', move)
    assert initial['pending_movement'] and initial['movement_used'] == movement_cost
    b.queues[20].extend(attack_dice)
    b.queues[8].append(3)
    release = choice(b, b.fighter, initial['reaction_prompt'], 'ready_attack')
    launched = await post(client, b, 'release-ready-attack', '/reaction', release)
    assert launched['pending_movement']
    return move, release, launched['reaction_prompt'], ready, declared


async def start_opportunity(client, db, b, turn_intent, monkeypatch):
    from api.combat import ai_turn_attack
    from services import ai_combat_agent

    await post(client, b, 'advance-to-monster', '/end-turn', await turn_intent(b.session.id))
    await db.refresh(b.combat)
    assert b.combat.turn_order[b.combat.current_turn_index]['character_id'] == b.target_id
    decision = AsyncMock(return_value={'action_type': 'dash', 'target_id': b.ward.id,
        '_destination': {'x': 6, 'y': 5}, 'reason': 'Continue the patrol', '_planned': True})
    monkeypatch.setattr(ai_combat_agent, 'get_ai_decision', decision)
    monkeypatch.setattr(ai_turn_attack, 'narrate_batch', AsyncMock(return_value=['']))
    command = await turn_intent(b.session.id)
    initial = await post(client, b, 'original-monster-movement', '/ai-turn', command)
    assert initial['pending_movement'] and initial['reaction_prompt']['reactor_character_id'] == b.fighter.id
    b.queues[20].append(17)
    b.queues[8].append(3)
    release = choice(b, b.fighter, initial['reaction_prompt'], 'opportunity_attack')
    launched = await post(client, b, 'release-opportunity', '/reaction', release)
    assert launched['pending_movement']
    return command, release, launched['reaction_prompt'], decision


async def complete_fall(client, db, b, expected_hp):
    await persisted(db, b)
    actual = b.combat.entity_positions[b.target_id]
    prompt = await read_prompt(client, b, 'pending_attack_reaction', b.rescuer, b.guest,
        'refreshed-rescuer-choice')
    assert prompt and prompt['trigger'] == 'fall_damage', (
        'A paid Pushing Attack entered the authored ledge without a Feather Fall choice', actual)
    assert actual == b.drop and target(b)[0] == expected_hp
    assert prompt['target_id'] == b.target_id and any(opt['type'] == 'feather_fall'
        for opt in prompt['available_reactions'])
    assert await read_prompt(client, b, 'pending_attack_reaction', b.rescuer, b.host, 'other-controller') is None
    protected = not b.mode.endswith('_decline')
    command = choice(b, b.rescuer, prompt, 'feather_fall' if protected else 'decline')
    before = await persisted(db, b)
    before_dice = list(b.rolls)
    denied = await client.post(b.url + '/reaction', headers=b.host, json=command)
    b.record('wrong-controller', denied)
    assert denied.status_code == 403
    assert await persisted(db, b) == before and b.rolls == before_dice
    if not protected:
        b.queues[6].extend([3, 4])
    done = await post(client, b, 'fall-response', '/reaction', command, headers=b.guest)
    assert not done.get('pending_movement') and not done.get('pending_pushing'), done
    await persisted(db, b)
    assert b.rescuer.spell_slots == {'1st': 1 if protected else 2}
    assert bool(b.combat.turn_states.get(b.rescuer.id, {}).get('reaction_used')) is protected
    assert b.combat.entity_positions[b.target_id] == {**b.drop, 'z': 20 if protected else 0}
    hp, conditions = target(b)
    assert hp == expected_hp - (0 if protected else 7)
    assert ('prone' in conditions) is not protected
    assert b.rolls == before_dice + ([] if protected else [(6, 3), (6, 4)])
    assert not any(b.queues.values())
    await exact(client, b, db, 'rescue', '/reaction', command, headers=b.guest)
    capture(f'{b.mode}-calculation', {'rolls': b.rolls, 'position': b.combat.entity_positions[b.target_id],
        'hp': hp, 'conditions': conditions, 'fighter_resources': b.fighter.class_resources,
        'rescuer_slots': b.rescuer.spell_slots})
    return done


@pytest.mark.parametrize('pushing_ledge', ['ready_cast', 'ready_decline', 'opportunity_cast',
    'opportunity_decline'], indirect=True)
async def test_native_reactive_push_pauses_then_resumes_original_parent(
        client, db_session, pushing_ledge, combat_turn_intent, monkeypatch):
    b = pushing_ledge
    if b.source == 'ready':
        parent, release, hit, ready, declared = await start_ready(client, db_session, b, combat_turn_intent)
    else:
        parent, release, hit, decision = await start_opportunity(client, db_session, b, combat_turn_intent, monkeypatch)
    assert hit['maneuver_stage'] == 'hit' and hit['attack_source'] == b.source
    assert hit['attack_result']['d20'] == 17 and hit['attack_result']['hit']
    b.queues[20].append(2)
    b.queues[10].append(5)
    push = choice(b, b.fighter, hit, 'pushing_attack', maneuver_distance_ft=15)
    await post(client, b, 'paid-push', '/reaction', push)
    before_fall = list(b.rolls)
    done = await complete_fall(client, db_session, b, 39 if b.source == 'ready' else 89)
    assert sorted(before_fall[-4:]) == sorted([(20, 17), (20, 2), (8, 3), (10, 5)])
    assert b.fighter.class_resources['superiority_dice_remaining'] == 2
    assert b.combat.turn_states[b.fighter.id]['reaction_used']
    if b.source == 'ready':
        finished = await exact(client, b, db_session, 'root-move', '/move', parent)
        archived = await exact(client, b, db_session, 'declared-ready', '/ready-action', ready)
        assert archived == declared
        assert b.fighter.equipment['weapons'][0]['ammo'] == 9
        attack, = finished['ready_action_results']
        assert b.combat.turn_states[b.target_id]['movement_used'] == 1
    else:
        finished = await post(client, b, 'resume-original-ai-turn', '/ai-turn', parent)
        assert not finished['pending_movement'] and decision.await_count == 1
        attack, = done['movement_result']['opportunity_attacks']
        assert b.combat.turn_states[b.target_id]['movement_used'] == 1
    assert attack['damage'] == 11 and attack['attack_result'] == hit['attack_result']
    assert attack['maneuver_damage']['total'] == 5
    effect = attack['maneuver_effect']
    assert effect['distance_ft'] == 5 and effect['path'] == [b.drop]
    assert effect['save']['ability'] == 'str' and effect['save']['d20'] == 2 and not effect['save']['success']
    for previous in (release, push):
        result = await exact(client, b, db_session, previous['reaction_type'], '/reaction', previous)
        assert not result['pending_movement']


@pytest.mark.parametrize('pushing_ledge', ['ai_cast', 'ai_decline'], indirect=True)
async def test_native_ai_push_receives_one_plan_and_finishes_saved_hit(
        client, db_session, pushing_ledge, combat_turn_intent, monkeypatch):
    from api.combat import ai_turn_attack
    from services import ai_combat_agent

    b = pushing_ledge
    await post(client, b, 'advance-to-fighter', '/end-turn', await combat_turn_intent(b.session.id))
    await db_session.refresh(b.combat)
    assert b.combat.turn_order[b.combat.current_turn_index]['character_id'] == b.fighter.id
    decision = AsyncMock(return_value={'action_type': 'attack', 'target_id': b.target_id,
        'attack_maneuver': 'pushing', 'maneuver_distance_ft': 15, 'reason': 'Use weapon push', '_planned': True})
    monkeypatch.setattr(ai_combat_agent, 'get_ai_decision', decision)
    monkeypatch.setattr(ai_turn_attack, 'narrate_batch', AsyncMock(return_value=['']))
    intent = await combat_turn_intent(b.session.id)
    b.queues[20].extend([17, 2])
    b.queues[8].extend([3, 5])
    await post(client, b, 'ai-pay-weapon-push', '/ai-turn', intent)
    before_fall = list(b.rolls)
    done = await complete_fall(client, db_session, b, 89)
    assert sorted(before_fall[-4:]) == sorted([(20, 17), (20, 2), (8, 3), (8, 5)])
    assert done.get('ai_turn_resumable') and decision.await_count == 1
    final = await post(client, b, 'ai-resume-paid-attack', '/ai-turn', intent)
    assert final['damage'] == 11 and final['attack_result']['d20'] == 17
    assert final['maneuver_results'][0]['damage_roll']['rolls'] == [5]
    assert final['maneuver_results'][0]['save_result']['d20'] == 2
    assert final['maneuver_effect']['distance_ft'] == 5 and final['maneuver_effect']['path'] == [b.drop]
    assert b.fighter.class_resources['superiority_dice_remaining'] == 2
    assert decision.await_count == 1 and not any(b.queues.values())




@pytest.mark.parametrize('pushing_ledge', ['ready_concentration'], indirect=True)
async def test_declined_fall_has_its_own_concentration_save_after_original_weapon(
        client, db_session, pushing_ledge, combat_turn_intent):
    b = pushing_ledge
    parent, release, hit, _, _ = await start_ready(client, db_session, b, combat_turn_intent)
    b.queues[20].extend([2, 20])
    b.queues[10].append(5)
    push = choice(b, b.fighter, hit, 'pushing_attack', maneuver_distance_ft=15)
    # The preceding weapon STR prompt uses the pre-existing maneuver contract.
    # Keep strict public fall checks once the original STR decision is closed.
    await post(client, b, 'paid-push', '/reaction', push, verify_public=False)
    str_prompt = await read_prompt(client, b, 'pending_indomitable', b.ward, b.host,
        'old-strength-indomitable', verify_public=False)
    assert str_prompt and str_prompt['save_result']['ability'] == 'str'
    decline_str = choice(b, b.ward, str_prompt, 'decline')
    await post(client, b, 'decline-original-strength', '/reaction', decline_str)
    await persisted(db_session, b)
    fall = await read_prompt(client, b, 'pending_attack_reaction', b.rescuer, b.guest, 'rescuer-before-land')
    assert fall and fall['trigger'] == 'fall_damage' and b.ward.hp_current == 39
    assert b.combat.entity_positions[b.ward.id] == b.drop and b.ward.concentration == 'Bless'
    assert b.rolls[-1] == (20, 20)
    fall_command = choice(b, b.rescuer, fall, 'decline')
    before_fall = list(b.rolls)
    b.queues[6].extend([3, 4])
    b.queues[20].append(1)
    await post(client, b, 'real-fall-before-save', '/reaction', fall_command, headers=b.guest)
    await persisted(db_session, b)
    assert b.ward.hp_current == 32 and b.ward.concentration == 'Bless'
    assert b.ward.class_resources['indomitable_remaining'] == 1
    assert b.combat.entity_positions[b.ward.id] == {**b.drop, 'z': 0}
    con = await read_prompt(client, b, 'pending_indomitable', b.ward, b.host, 'new-fall-concentration')
    assert con and con['save_result']['ability'] == 'con' and con['save_result']['dc'] == 10
    con_command = choice(b, b.ward, con, 'indomitable')
    b.queues[20].append(20)
    final = await post(client, b, 'indomitable-after-fall', '/reaction', con_command)
    assert not final['pending_movement']
    await persisted(db_session, b)
    assert b.ward.concentration == 'Bless' and b.ward.class_resources['indomitable_remaining'] == 0
    assert b.ward.hp_current == 32 and 'prone' in b.ward.conditions
    assert b.rolls == before_fall + [(6, 3), (6, 4), (20, 1), (20, 20)]
    for label, endpoint, command, headers in [
            ('root-move', '/move', parent, b.host), ('ready-release', '/reaction', release, b.host),
            ('pushing-attack', '/reaction', push, b.host), ('strength-decline', '/reaction', decline_str, b.host),
            ('feather-decline', '/reaction', fall_command, b.guest), ('fall-indomitable', '/reaction', con_command, b.host)]:
        await exact(client, b, db_session, label, endpoint, command, headers=headers)
    assert not any(b.queues.values())


@pytest.mark.parametrize('pushing_ledge', ['ready_counter_counter'], indirect=True)
async def test_reactive_push_keeps_original_hit_through_feather_fall_counter_counter(
        client, db_session, pushing_ledge, combat_turn_intent):
    b = pushing_ledge
    parent, release, hit, _, _ = await start_ready(client, db_session, b, combat_turn_intent)
    b.queues[20].append(2)
    b.queues[10].append(5)
    push = choice(b, b.fighter, hit, 'pushing_attack', maneuver_distance_ft=15)
    await post(client, b, 'paid-push', '/reaction', push)
    fall = await read_prompt(client, b, 'pending_attack_reaction', b.rescuer, b.guest, 'rescuer-before-counter')
    assert fall and fall['trigger'] == 'fall_damage'
    cast = choice(b, b.rescuer, fall, 'feather_fall')
    waiting = await post(client, b, 'counter-feather-fall-paid', '/reaction', cast, headers=b.guest)
    assert waiting['pending_counterspell'] and waiting['pending_movement']
    before = await persisted(db_session, b)
    assert b.ward.hp_current == 39 and b.combat.entity_positions[b.ward.id] == b.drop
    assert b.rescuer.spell_slots == {'1st': 1}
    monster = next(row for row in b.session.game_state['enemies'] if row['id'] == b.monster_id)
    assert monster['spell_slots'].get('3rd', 0) == 0
    assert await exact(client, b, db_session, 'paid-cast', '/reaction', cast, headers=b.guest) == waiting
    assert await persisted(db_session, b) == before
    spell = await read_prompt(client, b, 'pending_spell_reaction', b.helper, b.host, 'helper-counter-window')
    assert spell and spell['caster_id'] == b.monster_id
    answer = {'character_id': b.helper.id, 'combat_id': b.combat.id,
        'pending_reaction_id': spell['pending_reaction_id'], 'reaction_type': 'counterspell',
        'target_id': b.monster_id, 'spell_slot_level': 3}
    terminal = await post(client, b, 'resolve-counter-counter', '/reaction', answer)
    assert not terminal['pending_counterspell'] and not terminal['pending_movement']
    await db_session.refresh(b.helper)
    await persisted(db_session, b)
    assert b.helper.spell_slots.get('3rd', 0) == 0
    assert b.ward.hp_current == 39 and 'prone' not in b.ward.conditions
    assert b.combat.entity_positions[b.ward.id] == b.drop and b.rescuer.spell_slots == {'1st': 1}
    root = await exact(client, b, db_session, 'root-move', '/move', parent)
    attack, = root['ready_action_results']
    assert attack['damage'] == 11 and attack['attack_result'] == hit['attack_result']
    assert attack['maneuver_effect']['distance_ft'] == 5
    assert root['movement_used'] == 1 and b.fighter.class_resources['superiority_dice_remaining'] == 2
    assert not any(b.queues.values())
    for command, headers in [(release, b.host), (push, b.host), (cast, b.guest), (answer, b.host)]:
        replay = await exact(client, b, db_session, command['reaction_type'], '/reaction', command, headers=headers)
        assert not replay.get('pending_counterspell') and not replay['pending_movement']
