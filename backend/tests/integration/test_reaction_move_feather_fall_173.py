"""Native Maneuvering Attack reaction routes across an authored ledge."""
from collections import deque
from copy import deepcopy
import json
import os
from pathlib import Path
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from sqlalchemy import select

from models import Character, CombatState, Module, Session, SessionMember, User
from services.character_control_service import set_character_control
from services.combat_death_save_service import turn_token
from services.combat_move_continuation_service import PENDING_MOVE
from services.dnd_rules import calc_derived
from tests.integration.test_authored_module_import import auth, upload, upload_env  # noqa: F401
from tests.integration.test_combat_feather_fall_169 import public_only as common_public_only
from tests.integration.test_pushing_feather_fall_171 import persisted

pytestmark = pytest.mark.integration


def capture(label, response):
    if directory := os.environ.get('C173_EVIDENCE_DIR'):
        folder = Path(directory)
        folder.mkdir(parents=True, exist_ok=True)
        (folder / (label + '.json')).write_bytes(response.content)


def public_only(value):
    common_public_only(value)

    def assert_no_frame(item):
        if isinstance(item, dict):
            forbidden = {'reaction_move_fall', 'reaction_move_feather_fall_counterspell', 'movement_owner_id',
                'movement_depth', '_movement_owner_id', '_movement_depth', 'fall_event', 'fall_wait',
                'payment_id', 'pending_snapshot', PENDING_MOVE}
            assert not forbidden.intersection(item), forbidden.intersection(item)
            for child in item.values():
                assert_no_frame(child)
        elif isinstance(item, list):
            for child in item:
                assert_no_frame(child)

    assert_no_frame(value)


@pytest.fixture
async def authored_reaction_drop(request, client, db_session, sample_user, sample_character, upload_env, monkeypatch):
    from services import dnd_dice
    from services.langgraph_client import langgraph_client

    mode = request.param
    hero = sample_character
    hero.char_class, hero.subclass, hero.level = 'Fighter', 'Battle Master', 10
    hero.derived = calc_derived(hero.char_class, hero.level, hero.ability_scores, hero.subclass)
    hero.hp_current = hero.derived['hp_max']
    hero.equipment = {'weapons': [{'name': 'Greatsword', 'equipped': True,
        'damage': '2d6', 'damage_type': 'slashing'}]}
    hero.class_resources = {'superiority_dice_remaining': 3, 'maneuvers_known': ['maneuvering']}
    guest = User(id=str(uuid4()), username='c173_guest', password_hash='unused')
    scores = dict(str=10, dex=10, con=14, int=16, wis=10, cha=10)
    carrier = Character(id=str(uuid4()), user_id=sample_user.id, name='Ledge runner', race='Human',
        char_class='Fighter', level=1, ability_scores=scores,
        derived={**calc_derived('Fighter', 1, scores), 'hp_max': 30, 'base_speed': 60},
        hp_current=30, is_player=False)
    caster = Character(id=str(uuid4()), user_id=sample_user.id, name='Ledge wizard', race='Human',
        char_class='Wizard', level=3, ability_scores=scores,
        derived={**calc_derived('Wizard', 3, scores), 'hp_max': 30}, hp_current=30,
        known_spells=['Feather Fall'], prepared_spells=['Feather Fall'], spell_slots={'1st': 2},
        equipment={'gear': ['Small Feather']}, is_player=False)
    passenger = None
    if mode == 'counter_counter':
        passenger = Character(id=str(uuid4()), user_id=sample_user.id, name='Ledge counterwizard', race='Human',
            char_class='Wizard', level=5, ability_scores=scores,
            derived={**calc_derived('Wizard', 5, scores), 'hp_max': 30}, hp_current=30, is_player=False,
            known_spells=['Counterspell'], prepared_spells=['Counterspell'], spell_slots={'3rd': 1})
        db_session.add(passenger)
    if mode.startswith('passenger'):
        passenger = Character(id=str(uuid4()), user_id=sample_user.id, name='Dragged guest', race='Human',
            char_class='Fighter', level=1, ability_scores=scores,
            derived={**calc_derived('Fighter', 1, scores), 'hp_max': 30}, hp_current=30, is_player=False,
            conditions=['grappled'], condition_durations={'grappled': {'source_id': carrier.id}})
        db_session.add(passenger)
    if mode == 'concentration':
        carrier.char_class, carrier.subclass, carrier.level = 'Fighter', 'Eldritch Knight', 13
        carrier.derived = {**calc_derived('Fighter', 13, scores, 'Eldritch Knight'), 'hp_max': 30}
        carrier.proficient_saves = ['str', 'con']
        carrier.class_resources = {'indomitable_remaining': 1}
        carrier.concentration = 'Protection from Evil and Good'
    if mode == 'no_caster':
        caster.known_spells, caster.prepared_spells = [], []
    db_session.add_all([guest, carrier, caster])
    await db_session.commit()

    cells = [{'x': 4, 'y': 7 if mode.startswith('passenger') or mode == 'beside_ledge' else 6, 'terrain': 'drop',
              'label': 'Twenty-foot ledge', 'fall_from_z_ft': 20, 'landing_z_ft': 0}]
    formation = [{'x': 5, 'y': 5, 'z': 20}, {'x': 5, 'y': 6, 'z': 20}, {'x': 7, 'y': 5, 'z': 20}]
    if passenger:
        formation.append({'x': 5, 'y': 7, 'z': 20})
    guard_position = {'x': 6, 'y': 5, 'z': 20}
    guard_spells = {'known_spells': ['Counterspell'], 'prepared_spells': ['Counterspell'],
                    'spell_slots': {'3rd': 1}, 'spell_ability': 'int'} if mode in {'countered', 'counter_counter'} else {}
    package = {'format': 'ai-dnd-5e.module', 'schema_version': 1, 'ruleset_id': 'dnd5e-2014',
        'name': 'C173 Authored Ledge', 'content': {
            'setting': 'A verified twenty-foot ledge.', 'plot_summary': 'A reaction route atop a raised path.',
            'scenes': [{'id': 'c173-ledge', 'name': 'C173 Ledge', 'description': 'A raised path.', 'order': 0,
                        'combat_start': {'party': formation, 'enemies': {'c173-guard': [guard_position]}},
                        'battlefield': {'theme': 'ruins', 'cells': cells}}],
            'monsters': [{'id': 'c173-guard', 'name': 'Ledge guard', 'hp': 100, 'ac': 10,
                'ability_scores': scores, **guard_spells}]}}
    uploaded = await upload(client, sample_user, json.dumps(package).encode())
    capture(f'{mode}-author-upload', uploaded)
    assert uploaded.status_code == 200, uploaded.text
    module = await db_session.get(Module, uploaded.json()['id'])
    assert module.parsed_content['authored_schema_version'] == 1
    host = auth(sample_user)
    companions = [carrier, caster, *([passenger] if passenger else [])]
    created = await client.post('/game/sessions', headers=host, json={
        'module_id': module.id, 'player_character_id': hero.id,
        'companion_ids': [member.id for member in companions]})
    assert created.status_code == 200, created.text
    session = await db_session.get(Session, created.json()['session_id'])
    initiatives = [18, 1, 2, 3] + ([4] if passenger else [])
    landing = mode in {'decline', 'passenger_decline', 'countered', 'concentration', 'no_caster'}
    queues = {20: deque([*initiatives, 16]), 6: deque([3, 4, *([3, 4] if landing else [])]),
              10: deque([5])}
    if mode == 'concentration':
        queues[20].extend([1, 20])
    rolls = []

    def die(low, high):
        assert low == 1 and queues.get(high), ('unexpected rule die', high, rolls)
        value = queues[high].popleft()
        rolls.append((high, value))
        return value

    monkeypatch.setattr(dnd_dice.random, 'randint', die)
    dm = AsyncMock(return_value={'success': True, 'result': json.dumps({
        'action_type': 'exploration', 'narrative': 'The ledge guard enters.',
        'needs_check': {'required': False}, 'player_choices': [],
        'state_delta': {'combat_trigger': True, 'initial_enemies': [{'monster_id': 'c173-guard'}],
                        'time_cost_minutes': 0}})})
    monkeypatch.setattr(langgraph_client, 'call_dm_agent', dm)
    entered = await client.post('/game/action', headers=host, json={
        'session_id': session.id, 'character_id': hero.id, 'action_text': 'Face the ledge guard.',
        'idempotency_key': str(uuid4())})
    capture(f'{mode}-actual-combat-entry', entered)
    assert entered.status_code == 200 and entered.json().get('combat_triggered'), entered.text
    await db_session.refresh(session)
    for actor in [hero, *companions]:
        await db_session.refresh(actor)
    combat = await db_session.scalar(select(CombatState).where(CombatState.session_id == session.id))
    assert combat is not None
    for actor, point in zip([hero, *companions], formation, strict=True):
        assert combat.entity_positions[actor.id] == point
    assert combat.entity_positions[session.game_state['enemies'][0]['id']] == guard_position
    assert combat.turn_order[combat.current_turn_index]['character_id'] == hero.id
    assert rolls == [(20, value) for value in initiatives]
    dm.assert_awaited_once()

    carrier.user_id, carrier.is_player = guest.id, True
    session.is_multiplayer, session.host_user_id = True, sample_user.id
    set_character_control(session, carrier, user_id=guest.id)
    set_character_control(session, caster, user_id=sample_user.id)
    if passenger:
        set_character_control(session, passenger, user_id=sample_user.id)
        if mode.startswith('passenger'):
            assert passenger.condition_durations['grappled']['source_id'] == carrier.id
    db_session.add_all([SessionMember(session_id=session.id, user_id=sample_user.id, character_id=hero.id, role='host'),
                        SessionMember(session_id=session.id, user_id=guest.id, character_id=carrier.id, role='player')])
    combat.turn_order = [{**row, 'is_player': True} if row['character_id'] == carrier.id else row
                         for row in combat.turn_order]
    combat.turn_states = {**combat.turn_states, carrier.id: {**combat.turn_states.get(carrier.id, {}),
        'movement_used': 25, 'movement_max': 30, 'action_used': True, 'bonus_action_used': True}}
    await db_session.commit()
    return mode, session, combat, hero, carrier, caster, passenger, host, auth(guest), queues, rolls


async def start_reaction_move(client, fixture):
    mode, session, combat, hero, carrier, _, _, host, guest, _, _ = fixture
    enemy = session.game_state['enemies'][0]['id']
    url = f'/game/combat/{session.id}'
    attack = {'entity_id': hero.id, 'target_id': enemy, 'combat_id': combat.id,
        'action_type': 'melee', 'request_id': str(uuid4()), 'expected_turn_token': turn_token(combat)}
    hit = await client.post(url + '/attack-roll', headers=host, json=attack)
    capture(f'{mode}-original-attack', hit)
    assert hit.status_code == 200 and hit.json()['hit'] and hit.json()['pending_maneuver'], hit.text
    choose = {'character_id': hero.id, 'target_id': carrier.id, 'combat_id': combat.id,
        'pending_reaction_id': hit.json()['reaction_prompt']['pending_reaction_id'],
        'reaction_type': 'maneuvering_attack'}
    chosen = await client.post(url + '/reaction', headers=host, json=choose)
    capture(f'{mode}-choose-maneuver', chosen)
    assert chosen.status_code == 200, chosen.text
    damage = {'pending_attack_id': hit.json()['pending_attack_id']}
    damaged = await client.post(url + '/damage-roll', headers=host, json=damage)
    capture(f'{mode}-original-damage', damaged)
    assert damaged.status_code == 200 and damaged.json()['pending_movement'], damaged.text
    move = {'character_id': carrier.id, 'target_id': enemy, 'combat_id': combat.id,
        'pending_reaction_id': f"maneuver_move_{damage['pending_attack_id']}",
        'reaction_type': 'maneuver_move',
        'maneuver_move_path': [{'x': 4, 'y': 6}, {'x': 3, 'y': 6}]}
    preview = await client.post(url + '/reaction-move-preview', headers=guest, json=move)
    capture(f'{mode}-move-preview', preview)
    assert preview.status_code == 200 and preview.json()['cost_ft'] == 10, preview.text
    moved = await client.post(url + '/reaction', headers=guest, json=move)
    capture(f'{mode}-paid-reaction-move', moved)
    assert moved.status_code == 200, moved.text
    return url, attack, damage, damaged.json(), move, moved.json()


@pytest.mark.parametrize('authored_reaction_drop', ['feather_fall', 'decline', 'beside_ledge',
    'passenger_feather_fall', 'passenger_decline'], indirect=True)
async def test_native_reaction_move_uses_authored_fall(client, db_session, authored_reaction_drop):
    fixture = authored_reaction_drop
    mode, session, combat, hero, carrier, caster, passenger, host, guest, queues, rolls = fixture
    falling = passenger or carrier
    url, _, damage, damage_result, move, first = await start_reaction_move(client, fixture)
    before = await persisted(db_session, session, combat, hero, falling)
    before_rolls = list(rolls)
    assert hero.class_resources['superiority_dice_remaining'] == 2
    assert combat.turn_states[hero.id]['attacks_made'] == 1
    assert combat.turn_states[carrier.id]['movement_used'] == 25
    assert combat.turn_states[carrier.id]['reaction_used']
    assert damage_result['maneuver_damage']['rolls'] == [5]
    assert session.game_state['enemies'][0]['hp_current'] == 100 - damage_result['total_damage']
    assert rolls[-4:] == [(20, 16), (6, 3), (6, 4), (10, 5)]
    if mode == 'beside_ledge':
        assert not first['pending_movement'] and first['reaction_effect']['cost_ft'] == 10, first
        assert combat.entity_positions[carrier.id] == {'x': 3, 'y': 6, 'z': 20}
        assert not any(queues.values())
        return

    host_read = await client.get(url, headers=host)
    guest_read = await client.get(url, headers=guest)
    capture(f'{mode}-caster-get', host_read)
    capture(f'{mode}-mover-get', guest_read)
    assert host_read.status_code == guest_read.status_code == 200
    for payload in (host_read.json(), guest_read.json(), first):
        public_only(payload)
    prompt = host_read.json()['turn_states'].get(caster.id, {}).get('pending_attack_reaction')
    assert prompt and prompt['trigger'] == 'fall_damage', (
        'Paid reaction movement reached the authored ledge without the independent caster reaction.',
        combat.entity_positions[falling.id], host_read.json()['turn_states'].get(caster.id))
    assert 'pending_attack_reaction' not in guest_read.json()['turn_states'].get(caster.id, {})
    assert any(option['type'] == 'feather_fall' for option in prompt['available_reactions'])
    assert first['pending_movement'] and combat.turn_states[carrier.id][PENDING_MOVE]['result']['cost_ft'] == 5
    assert combat.entity_positions[carrier.id] == {'x': 4, 'y': 6, 'z': 20}
    assert combat.entity_positions[falling.id] == {'x': 4, 'y': 7 if passenger else 6, 'z': 20}
    assert falling.hp_current == 30 and 'prone' not in falling.conditions

    replay = await client.post(url + '/reaction', headers=guest, json=move)
    assert replay.status_code == 200 and replay.json() == first, replay.text
    altered = deepcopy(move)
    altered['maneuver_move_path'].pop()
    conflict = await client.post(url + '/reaction', headers=guest, json=altered)
    capture(f'{mode}-move-fingerprint-conflict', conflict)
    assert conflict.status_code == 409, conflict.text
    protected = mode.endswith('feather_fall')
    answer = {'character_id': caster.id, 'target_id': falling.id, 'combat_id': combat.id,
        'pending_reaction_id': prompt['pending_reaction_id'],
        'reaction_type': 'feather_fall' if protected else 'decline'}
    denied = await client.post(url + '/reaction', headers=guest, json=answer)
    capture(f'{mode}-wrong-controller', denied)
    assert denied.status_code == 403, denied.text
    novel = await client.post(url + '/reaction', headers=host, json={**answer, 'pending_reaction_id': str(uuid4())})
    assert novel.status_code == 409, novel.text
    assert await persisted(db_session, session, combat, hero, falling) == before and rolls == before_rolls

    answered = await client.post(url + '/reaction', headers=host, json=answer)
    capture(f'{mode}-casting-choice', answered)
    assert answered.status_code == 200 and not answered.json()['pending_movement'], answered.text
    final_move = await client.post(url + '/reaction', headers=guest, json=move)
    final_damage = await client.post(url + '/damage-roll', headers=host, json=damage)
    capture(f'{mode}-final-original-reaction-move', final_move)
    capture(f'{mode}-final-original-damage', final_damage)
    assert final_move.status_code == final_damage.status_code == 200
    assert not final_move.json()['pending_movement'] and not final_damage.json()['pending_movement']
    move_result = final_move.json()['reaction_effect']
    assert move_result['path'] == [{'x': 4, 'y': 6}] and move_result['cost_ft'] == 5
    assert move_result['stop_reason'] == 'fall'
    assert final_damage.json()['total_damage'] == damage_result['total_damage']
    assert final_damage.json()['maneuver_damage'] == damage_result['maneuver_damage']
    terminal = await persisted(db_session, session, combat, hero, falling)
    await db_session.refresh(caster)
    assert falling.hp_current == (30 if protected else 23)
    assert ('prone' in falling.conditions) is (not protected)
    assert combat.entity_positions[falling.id] == {'x': 4, 'y': 7 if passenger else 6,
        'z': 20 if protected else 0}
    assert caster.spell_slots == {'1st': 1 if protected else 2}
    assert bool(combat.turn_states.get(caster.id, {}).get('reaction_used')) is protected
    assert combat.turn_states[carrier.id]['movement_used'] == 25 and combat.turn_states[carrier.id]['reaction_used']
    assert PENDING_MOVE not in combat.turn_states[carrier.id]
    if passenger:
        assert ('grappled' in passenger.conditions) is protected
        assert ('grappled' in (passenger.condition_durations or {})) is protected
        if not protected:
            hazard, = move_result['hazards']
            assert hazard['target_id'] == passenger.id
            assert 'grappled' not in hazard['target_state']['conditions']
        assert not combat.turn_states.get(passenger.id, {}).get('reaction_used')
        await db_session.refresh(carrier)
        assert carrier.hp_current == 30 and combat.entity_positions[carrier.id] == {'x': 4, 'y': 6, 'z': 20}
    assert rolls == before_rolls + ([] if protected else [(6, 3), (6, 4)]) and not any(queues.values())
    for endpoint, headers, body, expected in [('/reaction', guest, move, final_move.json()),
            ('/damage-roll', host, damage, final_damage.json()), ('/reaction', host, answer, answered.json())]:
        replay = await client.post(url + endpoint, headers=headers, json=body)
        assert replay.status_code == 200 and replay.json() == expected, replay.text
        public_only(replay.json())
    assert await persisted(db_session, session, combat, hero, falling) == terminal
    assert not any(queues.values())



async def read_fall_choice(client, fixture, url):
    mode, _, combat, _, carrier, caster, _, host, _, _, _ = fixture
    read = await client.get(url, headers=host)
    capture(f'{mode}-fall-window', read)
    assert read.status_code == 200, read.text
    public_only(read.json())
    prompt = read.json()['turn_states'][caster.id]['pending_attack_reaction']
    assert prompt['trigger'] == 'fall_damage' and prompt['target_id'] == carrier.id
    return {'character_id': caster.id, 'target_id': carrier.id, 'combat_id': combat.id,
        'pending_reaction_id': prompt['pending_reaction_id'], 'reaction_type': 'feather_fall'}


@pytest.mark.parametrize('authored_reaction_drop', ['countered', 'counter_counter'], indirect=True)
async def test_native_counterspell_chain_preserves_reaction_move(client, db_session, authored_reaction_drop):
    fixture = authored_reaction_drop
    mode, session, combat, hero, carrier, caster, helper, host, guest, queues, rolls = fixture
    url, _, damage, _, move, first = await start_reaction_move(client, fixture)
    assert first['pending_movement']
    before_rolls = list(rolls)
    cast = await read_fall_choice(client, fixture, url)
    answered = await client.post(url + '/reaction', headers=host, json=cast)
    capture(f'{mode}-paid-feather-fall', answered)
    assert answered.status_code == 200, answered.text
    await db_session.refresh(caster)
    assert caster.spell_slots == {'1st': 1}
    terminal = [(host, cast)]
    if helper:
        assert answered.json()['pending_counterspell'] and answered.json()['pending_movement'], answered.text
        before = await persisted(db_session, session, combat, hero, carrier)
        assert carrier.hp_current == 30 and combat.entity_positions[carrier.id] == {'x': 4, 'y': 6, 'z': 20}
        assert session.game_state['enemies'][0]['spell_slots'].get('3rd', 0) == 0
        root = await client.post(url + '/reaction', headers=guest, json=move)
        waiting_damage = await client.post(url + '/damage-roll', headers=host, json=damage)
        capture(f'{mode}-movement-receipt-while-countering', root)
        capture(f'{mode}-damage-receipt-while-countering', waiting_damage)
        assert root.status_code == waiting_damage.status_code == 200
        assert root.json()['pending_movement'] and waiting_damage.json()['pending_movement']
        assert root.json()['pending_counterspell']
        read = await client.get(url, headers=host)
        capture(f'{mode}-instant-counter-window', read)
        counter_prompt = read.json()['turn_states'][helper.id]['pending_spell_reaction']
        for response in (answered, root, waiting_damage, read):
            public_only(response.json())
        cast_prompt = answered.json()['reaction_prompt']
        assert cast_prompt['instant_spell_id'] == counter_prompt['instant_spell_id']
        assert cast_prompt['pending_reaction_id'] == counter_prompt['pending_reaction_id']
        assert counter_prompt['spell_name'] == '反制法术'
        assert counter_prompt['caster_id'] == session.game_state['enemies'][0]['id']
        counter = {'character_id': helper.id, 'target_id': counter_prompt['caster_id'], 'combat_id': combat.id,
            'pending_reaction_id': counter_prompt['pending_reaction_id'], 'reaction_type': 'counterspell',
            'spell_slot_level': 3}
        assert (await client.post(url + '/reaction', headers=guest, json=counter)).status_code == 403
        assert (await client.post(url + '/reaction', headers=host, json=cast)).json() == answered.json()
        assert await persisted(db_session, session, combat, hero, carrier) == before and rolls == before_rolls
        countered = await client.post(url + '/reaction', headers=host, json=counter)
        capture(f'{mode}-counter-counter-result', countered)
        assert countered.status_code == 200 and not countered.json()['pending_counterspell'], countered.text
        terminal.append((host, counter))
        await db_session.refresh(helper)
        assert helper.spell_slots.get('3rd', 0) == 0
        assert carrier.concentration is None
    visible = await persisted(db_session, session, combat, hero, carrier)
    assert session.game_state['enemies'][0]['spell_slots'].get('3rd', 0) == 0
    assert carrier.hp_current == (30 if helper else 23)
    assert ('prone' in carrier.conditions) is (not helper)
    assert combat.entity_positions[carrier.id] == {'x': 4, 'y': 6, 'z': 20 if helper else 0}
    assert combat.turn_states[carrier.id]['movement_used'] == 25 and combat.turn_states[carrier.id]['reaction_used']
    assert rolls == before_rolls + ([] if helper else [(6, 3), (6, 4)]) and not any(queues.values())
    for route, headers, body in [('/reaction', guest, move), ('/damage-roll', host, damage),
            *(('/reaction', headers, body) for headers, body in terminal)]:
        read = await client.post(url + route, headers=headers, json=body)
        capture(f'{mode}-final-replay-{body.get("reaction_type", "damage")}', read)
        again = await client.post(url + route, headers=headers, json=body)
        assert read.status_code == again.status_code == 200 and read.json() == again.json(), read.text
        assert not read.json()['pending_movement'] and not read.json().get('pending_counterspell')
        public_only(read.json())
    assert await persisted(db_session, session, combat, hero, carrier) == visible
    assert not any(queues.values())


@pytest.mark.parametrize('authored_reaction_drop', ['concentration'], indirect=True)
async def test_native_landing_concentration_indomitable_preserves_attack(client, db_session, authored_reaction_drop):
    fixture = authored_reaction_drop
    mode, session, combat, hero, carrier, caster, _, host, guest, queues, rolls = fixture
    url, _, damage, _, move, first = await start_reaction_move(client, fixture)
    assert first['pending_movement']
    before_rolls = list(rolls)
    decline = {**await read_fall_choice(client, fixture, url), 'reaction_type': 'decline'}
    applied = await client.post(url + '/reaction', headers=host, json=decline)
    capture(f'{mode}-damage-then-save', applied)
    assert applied.status_code == 200 and applied.json()['pending_movement'] and applied.json()['pending_save'], applied.text
    await persisted(db_session, session, combat, hero, carrier)
    assert carrier.hp_current == 23 and carrier.concentration == 'Protection from Evil and Good'
    assert combat.entity_positions[carrier.id] == {'x': 4, 'y': 6, 'z': 0}
    assert rolls == before_rolls + [(6, 3), (6, 4), (20, 1)]
    read = await client.get(url, headers=guest)
    capture(f'{mode}-indomitable-window', read)
    prompt = read.json()['turn_states'][carrier.id]['pending_indomitable']
    assert prompt['save_result']['ability'] == 'con' and prompt['save_result']['dc'] == 10
    reroll = {'character_id': carrier.id, 'target_id': carrier.id, 'combat_id': combat.id,
        'pending_reaction_id': prompt['pending_reaction_id'], 'reaction_type': 'indomitable'}
    assert (await client.post(url + '/reaction', headers=host, json=reroll)).status_code == 403
    solved = await client.post(url + '/reaction', headers=guest, json=reroll)
    capture(f'{mode}-indomitable-response', solved)
    assert solved.status_code == 200 and not solved.json()['pending_save'] and not solved.json()['pending_movement'], solved.text
    terminal = await persisted(db_session, session, combat, hero, carrier)
    await db_session.refresh(caster)
    assert caster.spell_slots == {'1st': 2} and carrier.class_resources['indomitable_remaining'] == 0
    assert carrier.hp_current == 23 and 'prone' in carrier.conditions and carrier.concentration == 'Protection from Evil and Good'
    assert combat.entity_positions[carrier.id] == {'x': 4, 'y': 6, 'z': 0}
    assert combat.turn_states[carrier.id]['movement_used'] == 25
    assert rolls == before_rolls + [(6, 3), (6, 4), (20, 1), (20, 20)] and not any(queues.values())
    for route, headers, body in [('/reaction', guest, move), ('/damage-roll', host, damage),
            ('/reaction', host, decline), ('/reaction', guest, reroll)]:
        read = await client.post(url + route, headers=headers, json=body)
        capture(f'{mode}-final-replay-{body.get("reaction_type", "damage")}', read)
        again = await client.post(url + route, headers=headers, json=body)
        assert read.status_code == again.status_code == 200 and read.json() == again.json(), read.text
        assert not read.json()['pending_movement'] and not read.json().get('pending_save')
        public_only(read.json())
    assert await persisted(db_session, session, combat, hero, carrier) == terminal and not any(queues.values())


@pytest.mark.parametrize('authored_reaction_drop', ['no_caster'], indirect=True)
async def test_native_reaction_move_lands_when_no_legal_caster(client, db_session, authored_reaction_drop):
    fixture = authored_reaction_drop
    _, session, combat, hero, carrier, caster, _, host, guest, queues, rolls = fixture
    url, _, damage, _, move, first = await start_reaction_move(client, fixture)
    terminal = await persisted(db_session, session, combat, hero, carrier)
    result = first['reaction_effect']
    assert not first['pending_movement'] and not first['reaction_prompt']
    assert result['path'] == [{'x': 4, 'y': 6}] and result['cost_ft'] == 5 and result['stop_reason'] == 'fall'
    assert combat.entity_positions[carrier.id] == {'x': 4, 'y': 6, 'z': 0}
    assert carrier.hp_current == 23 and 'prone' in carrier.conditions
    assert combat.turn_states[carrier.id]['movement_used'] == 25
    assert caster.spell_slots == {'1st': 2} and rolls[-2:] == [(6, 3), (6, 4)] and not any(queues.values())
    assert (await client.post(url + '/reaction', headers=guest, json=move)).json() == first
    final_damage = await client.post(url + '/damage-roll', headers=host, json=damage)
    assert final_damage.status_code == 200 and not final_damage.json()['pending_movement']
    assert await persisted(db_session, session, combat, hero, carrier) == terminal and not any(queues.values())
