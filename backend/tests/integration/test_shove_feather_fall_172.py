"""Native ordinary shove, authored ledge and the original action receipt."""
from collections import deque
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
from services.dnd_rules import calc_derived
from tests.integration.test_authored_module_import import auth, upload, upload_env  # noqa: F401
from tests.integration.test_combat_feather_fall_169 import public_only as common_public_only
from tests.integration.test_pushing_feather_fall_171 import persisted


pytestmark = pytest.mark.integration


def capture(label, response):
    if directory := os.environ.get('C172_EVIDENCE_DIR'):
        folder = Path(directory)
        folder.mkdir(parents=True, exist_ok=True)
        (folder / (label + '.json')).write_bytes(response.content)


def public_only(value):
    common_public_only(value)

    def without_shove_frame(item):
        if isinstance(item, dict):
            assert 'pending_shove_fall' not in item
            for child in item.values():
                without_shove_frame(child)
        elif isinstance(item, list):
            for child in item:
                without_shove_frame(child)
    without_shove_frame(value)


@pytest.fixture
async def authored_shove_drop(request, client, db_session, sample_user, sample_character, upload_env, monkeypatch):
    from services import dnd_dice
    from services.langgraph_client import langgraph_client

    mode = request.param
    hero = sample_character
    hero.char_class, hero.subclass, hero.level = 'Fighter', 'Battle Master', 10
    hero.derived = calc_derived(hero.char_class, hero.level, hero.ability_scores, hero.subclass)
    hero.hp_current = hero.derived['hp_max']
    hero.class_resources = {'superiority_dice_remaining': 3, 'maneuvers_known': ['pushing']}
    guest = User(id=str(uuid4()), username='c172_guest', password_hash='unused')
    scores = dict(str=10, dex=10, con=14, int=16, wis=10, cha=10)
    ward = Character(id=str(uuid4()), user_id=sample_user.id, name='Ledge wizard', race='Human',
        char_class='Wizard', level=3, ability_scores=scores,
        derived={**calc_derived('Wizard', 3, scores), 'hp_max': 30, 'ac': 10}, hp_current=30,
        conditions=[], condition_durations={}, class_resources={},
        known_spells=['Feather Fall'], prepared_spells=['Feather Fall'], spell_slots={'1st': 2},
        equipment={'gear': ['Small Feather']}, is_player=False)
    if mode == 'concentration':
        ward.char_class, ward.subclass, ward.level = 'Fighter', 'Eldritch Knight', 13
        ward.derived = {**calc_derived(ward.char_class, ward.level, scores, ward.subclass), 'hp_max': 30, 'ac': 10}
        ward.proficient_saves = ['str', 'con']
        ward.class_resources = {'indomitable_remaining': 1}
        ward.concentration = 'Protection from Evil and Good'
    helper = None
    if mode in {'counter_counter', 'third_party'}:
        counter = mode == 'counter_counter'
        spells = ['Counterspell' if counter else 'Feather Fall']
        helper = Character(id=str(uuid4()), user_id=sample_user.id, name='Ledge companion wizard', race='Human',
            char_class='Wizard', level=5, ability_scores=scores, derived=calc_derived('Wizard', 5, scores),
            hp_current=30, known_spells=spells, prepared_spells=spells,
            spell_slots={'3rd' if counter else '1st': 1}, equipment={'gear': ['Small Feather']}, is_player=False)
        db_session.add(helper)
    if mode in {'no_caster', 'third_party'}:
        ward.prepared_spells, ward.known_spells = [], []
    db_session.add_all([guest, ward])
    await db_session.commit()

    cells = [{'x': 5, 'y': 8 if mode == 'wall' else 7, 'terrain': 'drop',
              'label': 'Twenty-foot ledge', 'fall_from_z_ft': 20, 'landing_z_ft': 0}]
    if mode == 'wall':
        cells.append({'x': 5, 'y': 7, 'terrain': 'wall', 'label': 'Stone parapet'})
    has_counter = mode in {'countered', 'counter_counter'}
    guard_position = {'x': 15, 'y': 10, 'z': 0}
    if mode == 'occupied':
        guard_position = {'x': 5, 'y': 7, 'z': 20}
    elif has_counter:
        guard_position = {'x': 8, 'y': 6, 'z': 20}
    guard_spells = {'known_spells': ['Counterspell'], 'prepared_spells': ['Counterspell'],
                    'spell_slots': {'3rd': 1}, 'spell_ability': 'int'} if has_counter else {}
    formation = [{'x': 5, 'y': 5, 'z': 20}, {'x': 5, 'y': 6, 'z': 20}]
    if helper:
        formation.append({'x': 8, 'y': 5, 'z': 20})
    package = {'format': 'ai-dnd-5e.module', 'schema_version': 1, 'ruleset_id': 'dnd5e-2014',
        'name': 'C172 Authored Ledge', 'content': {
            'setting': 'A verified twenty-foot ledge.', 'plot_summary': 'An ordinary shove on high ground.',
            'scenes': [{'id': 'c172-ledge', 'name': 'C172 Ledge', 'description': 'A raised path.', 'order': 0,
                        'combat_start': {'party': formation,
                                         'enemies': {'c172-guard': [guard_position]}},
                        'battlefield': {'theme': 'ruins', 'cells': cells}}],
            'monsters': [{'id': 'c172-guard', 'name': 'Ledge guard', 'hp': 100, 'ac': 10,
                'ability_scores': dict(str=10, dex=10, con=10, int=16, wis=10, cha=10), **guard_spells}]}}
    uploaded = await upload(client, sample_user, json.dumps(package).encode())
    capture(f'{mode}-author-upload', uploaded)
    assert uploaded.status_code == 200, uploaded.text
    module = await db_session.get(Module, uploaded.json()['id'])
    assert module.parsed_content['authored_schema_version'] == 1
    host = auth(sample_user)
    created = await client.post('/game/sessions', headers=host, json={
        'module_id': module.id, 'player_character_id': hero.id,
        'companion_ids': [ward.id, *([helper.id] if helper else [])]})
    assert created.status_code == 200, created.text
    session = await db_session.get(Session, created.json()['session_id'])
    contest = [1, 20] if mode == 'failed' else [19, 1]
    initiatives = [18, 1, 2] + ([3] if helper else [])
    queues = {20: deque([*initiatives, *contest]),
              6: deque([3, 4] if mode in {'decline', 'concentration', 'countered', 'no_caster'} else [])}
    if mode == 'concentration':
        queues[20].extend([1, 20])
    rolls = []

    def die(low, high):
        assert low == 1 and queues.get(high), ('unexpected rule die', high, rolls)
        value = queues[high].popleft()
        rolls.append((high, value))
        return value

    monkeypatch.setattr(dnd_dice.random, 'randint', die)
    # Native adjudication and damage are never stubbed. The exploration DM is
    # deterministic, while test conftest provides the local combat narrator.
    dm = AsyncMock(return_value={'success': True, 'result': json.dumps({
        'action_type': 'exploration', 'narrative': 'The ledge guard enters.',
        'needs_check': {'required': False}, 'player_choices': [],
        'state_delta': {'combat_trigger': True, 'initial_enemies': [{'monster_id': 'c172-guard'}],
                        'time_cost_minutes': 0}})})
    monkeypatch.setattr(langgraph_client, 'call_dm_agent', dm)
    entered = await client.post('/game/action', headers=host, json={
        'session_id': session.id, 'character_id': hero.id, 'action_text': 'Face the ledge guard.',
        'idempotency_key': str(uuid4())})
    capture(f'{mode}-actual-combat-entry', entered)
    assert entered.status_code == 200 and entered.json().get('combat_triggered'), entered.text
    await db_session.refresh(session)
    await db_session.refresh(ward)
    combat = await db_session.scalar(select(CombatState).where(CombatState.session_id == session.id))
    assert combat is not None
    assert combat.entity_positions[hero.id] == {'x': 5, 'y': 5, 'z': 20}
    assert combat.entity_positions[ward.id] == {'x': 5, 'y': 6, 'z': 20}
    assert combat.entity_positions[session.game_state['enemies'][0]['id']] == guard_position
    assert combat.turn_order[combat.current_turn_index]['character_id'] == hero.id
    assert rolls == [(20, value) for value in initiatives]
    dm.assert_awaited_once()

    ward.user_id, ward.is_player = guest.id, True
    session.is_multiplayer, session.host_user_id = True, sample_user.id
    set_character_control(session, ward, user_id=guest.id)
    if helper:
        await db_session.refresh(helper)
        assert combat.entity_positions[helper.id] == {'x': 8, 'y': 5, 'z': 20}
        set_character_control(session, helper, user_id=sample_user.id)
    db_session.add_all([SessionMember(session_id=session.id, user_id=sample_user.id, character_id=hero.id, role='host'),
                        SessionMember(session_id=session.id, user_id=guest.id, character_id=ward.id, role='player')])
    combat.turn_order = [{**row, 'is_player': True} if row['character_id'] == ward.id else row
                         for row in combat.turn_order]
    await db_session.commit()
    return mode, session, combat, hero, ward, host, auth(guest), queues, rolls, contest, helper


async def start_shove(client, fixture):
    mode, session, combat, _, ward, host, _, _, _, _, _ = fixture
    url = f'/game/combat/{session.id}'
    command = {'action_type': 'shove', 'shove_type': 'prone' if mode == 'prone' else 'push',
        'target_id': ward.id, 'request_id': str(uuid4()), 'combat_id': combat.id,
        'expected_turn_token': turn_token(combat)}
    first = await client.post(url + '/grapple-shove', headers=host, json=command)
    capture(f'{mode}-original-shove', first)
    assert first.status_code == 200, first.text
    return command, first.json()


@pytest.mark.parametrize('authored_shove_drop',
    ['feather_fall', 'decline', 'wall', 'occupied', 'failed', 'prone', 'countered'], indirect=True)
async def test_native_shove_uses_authored_fall_and_original_contest(client, db_session, authored_shove_drop):
    mode, session, combat, hero, ward, host, guest, queues, rolls, contest, _ = authored_shove_drop
    url = f'/game/combat/{session.id}'
    command, first = await start_shove(client, authored_shove_drop)
    before = await persisted(db_session, session, combat, hero, ward)
    before_rolls = list(rolls)
    assert first['success'] is (mode != 'failed')
    assert first['action'] == 'shove'
    assert combat.turn_states[hero.id]['attacks_made'] == 1
    assert combat.turn_states[hero.id]['action_used'] is False
    assert hero.class_resources['superiority_dice_remaining'] == 3
    assert combat.turn_states.get(ward.id, {}).get('movement_used', 0) == 0
    assert first.get('reaction_prompt') is None
    assert rolls[3:] == [(20, value) for value in contest]
    assert ward.hp_current == 30 and ward.spell_slots == {'1st': 2}
    host_read = await client.get(url, headers=host)
    guest_read = await client.get(url, headers=guest)
    capture(f'{mode}-host-get', host_read)
    capture(f'{mode}-guest-get', guest_read)
    assert host_read.status_code == guest_read.status_code == 200
    for payload in (host_read.json(), guest_read.json(), first):
        public_only(payload)
    assert 'pending_attack_reaction' not in host_read.json()['turn_states'].get(ward.id, {})
    replay = await client.post(url + '/grapple-shove', headers=host, json=command)
    assert replay.status_code == 200 and replay.json() == first, replay.text
    assert await persisted(db_session, session, combat, hero, ward) == before and rolls == before_rolls
    private_state = guest_read.json()['turn_states'].get(ward.id, {})
    prompt = private_state.get('pending_attack_reaction')
    if mode in {'wall', 'occupied', 'failed', 'prone'}:
        assert combat.entity_positions[ward.id] == {'x': 5, 'y': 6, 'z': 20}, (
            mode, combat.entity_positions[ward.id], 'No creature may move into a blocked step or on an unpushed outcome.')
        assert not prompt and not any(queues.values())
        assert ('prone' in ward.conditions) is (mode == 'prone')
        assert first['condition_result']['applied'] is (mode == 'prone')
        return

    assert prompt and prompt['trigger'] == 'fall_damage', (
        'Paid ordinary shove reached the authored ledge without a fall reaction.', combat.entity_positions[ward.id], private_state)
    assert combat.entity_positions[ward.id] == {'x': 5, 'y': 7, 'z': 20}
    assert any(option['type'] == 'feather_fall' for option in prompt['available_reactions'])
    assert 'prone' not in ward.conditions
    assert first['pending_damage'] or first['pending_movement']
    blocked = await client.post(url + '/grapple-shove', headers=host, json={**command, 'request_id': str(uuid4())})
    capture(f'{mode}-other-shove-while-falling', blocked)
    assert blocked.status_code == 409, blocked.text
    answer = {'character_id': ward.id, 'target_id': ward.id, 'combat_id': combat.id,
              'pending_reaction_id': prompt['pending_reaction_id'],
              'reaction_type': 'decline' if mode == 'decline' else 'feather_fall'}
    denied = await client.post(url + '/reaction', headers=host, json=answer)
    capture(f'{mode}-wrong-controller', denied)
    assert denied.status_code == 403, denied.text
    forged = await client.post(url + '/reaction', headers=guest,
        json={**answer, 'pending_reaction_id': str(uuid4())})
    capture(f'{mode}-wrong-reaction', forged)
    assert forged.status_code == 409, forged.text
    assert await persisted(db_session, session, combat, hero, ward) == before and rolls == before_rolls

    answered = await client.post(url + '/reaction', headers=guest, json=answer)
    capture(f'{mode}-answer', answered)
    assert answered.status_code == 200, answered.text
    result = await client.post(url + '/grapple-shove', headers=host, json=command)
    capture(f'{mode}-final-original-shove', result)
    assert result.status_code == 200 and not result.json().get('reaction_prompt'), result.text
    final = result.json()
    terminal = await persisted(db_session, session, combat, hero, ward)
    protected = mode == 'feather_fall'
    paid = mode != 'decline'
    assert ward.hp_current == (30 if protected else 23)
    assert ward.spell_slots == {'1st': 1 if paid else 2}
    assert combat.turn_states.get(ward.id, {}).get('reaction_used', False) is paid
    assert combat.entity_positions[ward.id] == {'x': 5, 'y': 7, 'z': 20 if protected else 0}
    assert ('prone' in ward.conditions) is (not protected)
    assert final['target_state']['hp_current'] == ward.hp_current
    assert final['attacker_roll'] == first['attacker_roll'] and final['target_roll'] == first['target_roll']
    assert combat.turn_states.get(ward.id, {}).get('movement_used', 0) == 0
    assert hero.class_resources['superiority_dice_remaining'] == 3 and combat.turn_states[hero.id]['attacks_made'] == 1
    assert rolls == before_rolls + ([] if protected else [(6, 3), (6, 4)]) and not any(queues.values())
    if mode == 'countered':
        assert session.game_state['enemies'][0]['spell_slots'].get('3rd', 0) == 0
    for endpoint, headers, body, expected in [('/grapple-shove', host, command, final),
                                             ('/reaction', guest, answer, answered.json())]:
        for _ in range(2):
            replay = await client.post(url + endpoint, headers=headers, json=body)
            assert replay.status_code == 200 and replay.json() == expected, replay.text
            public_only(replay.json())
    assert await persisted(db_session, session, combat, hero, ward) == terminal and not any(queues.values())


@pytest.mark.parametrize('authored_shove_drop', ['concentration'], indirect=True)
async def test_shove_damage_then_indomitable_resume_original_shove(client, db_session, authored_shove_drop):
    mode, session, combat, hero, ward, host, guest, queues, rolls, _, _ = authored_shove_drop
    url = f'/game/combat/{session.id}'
    command, first = await start_shove(client, authored_shove_drop)
    root_read = await client.get(url, headers=guest)
    capture(f'{mode}-fall-window', root_read)
    fall = root_read.json()['turn_states'][ward.id]['pending_attack_reaction']
    assert fall['trigger'] == 'fall_damage'
    await db_session.refresh(ward)
    assert ward.hp_current == 30 and ward.class_resources['indomitable_remaining'] == 1
    assert ward.concentration == 'Protection from Evil and Good'
    before_rolls = list(rolls)
    decline = {'character_id': ward.id, 'target_id': ward.id, 'combat_id': combat.id,
               'pending_reaction_id': fall['pending_reaction_id'], 'reaction_type': 'decline'}
    injured = await client.post(url + '/reaction', headers=guest, json=decline)
    capture(f'{mode}-fall-damage', injured)
    assert injured.status_code == 200 and injured.json()['pending_concentration'], injured.text
    before_con = await persisted(db_session, session, combat, hero, ward)
    assert ward.hp_current == 23 and 'prone' in ward.conditions and ward.spell_slots == {'1st': 2}
    assert ward.concentration == 'Protection from Evil and Good'
    assert combat.entity_positions[ward.id] == {'x': 5, 'y': 7, 'z': 0}
    assert rolls == before_rolls + [(6, 3), (6, 4), (20, 1)]
    read = await client.get(url, headers=guest)
    capture(f'{mode}-concentration-window', read)
    prompt = read.json()['turn_states'][ward.id]['pending_indomitable']
    assert prompt['trigger'] == 'failed_saving_throw' and prompt['save_result']['dc'] == 10
    assert prompt['save_result']['ability'] == 'con'
    assert await persisted(db_session, session, combat, hero, ward) == before_con
    reroll = {**decline, 'pending_reaction_id': prompt['pending_reaction_id'], 'reaction_type': 'indomitable'}
    done = await client.post(url + '/reaction', headers=guest, json=reroll)
    capture(f'{mode}-indomitable-done', done)
    assert done.status_code == 200 and not done.json()['pending_concentration'], done.text
    terminal = await persisted(db_session, session, combat, hero, ward)
    assert ward.concentration == 'Protection from Evil and Good' and ward.class_resources['indomitable_remaining'] == 0
    assert combat.entity_positions[ward.id] == {'x': 5, 'y': 7, 'z': 0} and ward.hp_current == 23
    assert hero.class_resources['superiority_dice_remaining'] == 3 and combat.turn_states[hero.id]['attacks_made'] == 1
    for endpoint, headers, body in [('/grapple-shove', host, command), ('/reaction', guest, decline),
                                    ('/reaction', guest, reroll)]:
        initial = await client.post(url + endpoint, headers=headers, json=body)
        repeated = await client.post(url + endpoint, headers=headers, json=body)
        assert initial.status_code == repeated.status_code == 200 and initial.json() == repeated.json()
        assert not initial.json()['pending_concentration']
        public_only(initial.json())
        if body == command:
            final = initial.json()
            assert final['attacker_roll'] == first['attacker_roll'] and final['target_roll'] == first['target_roll']
            assert final['target_state']['hp_current'] == 23
    assert await persisted(db_session, session, combat, hero, ward) == terminal
    assert rolls == before_rolls + [(6, 3), (6, 4), (20, 1), (20, 20)] and not any(queues.values())


@pytest.mark.parametrize('authored_shove_drop', ['counter_counter'], indirect=True)
async def test_nested_counterspell_resumes_paid_shove_and_protects_original_target(client, db_session, authored_shove_drop):
    mode, session, combat, hero, ward, host, guest, queues, rolls, _, helper = authored_shove_drop
    url = f'/game/combat/{session.id}'
    command, first = await start_shove(client, authored_shove_drop)
    read = await client.get(url, headers=guest)
    fall = read.json()['turn_states'][ward.id]['pending_attack_reaction']
    assert fall['trigger'] == 'fall_damage'
    cast = {'character_id': ward.id, 'target_id': ward.id, 'combat_id': combat.id,
            'pending_reaction_id': fall['pending_reaction_id'], 'reaction_type': 'feather_fall'}
    waiting = await client.post(url + '/reaction', headers=guest, json=cast)
    capture(f'{mode}-paid-feather-fall', waiting)
    assert waiting.status_code == 200 and waiting.json()['pending_counterspell'], waiting.text
    assert waiting.json()['reaction_prompt'] is None
    before_rolls = list(rolls)
    before = await persisted(db_session, session, combat, hero, ward)
    assert ward.hp_current == 30 and ward.spell_slots == {'1st': 1}
    assert session.game_state['enemies'][0]['spell_slots'].get('3rd', 0) == 0
    assert combat.entity_positions[ward.id] == {'x': 5, 'y': 7, 'z': 20}
    refreshed = await client.get(url, headers=host)
    capture(f'{mode}-host-counter-window', refreshed)
    prompt = refreshed.json()['turn_states'][helper.id]['pending_spell_reaction']
    assert prompt['spell_name'] == '反制法术' and prompt['caster_id'] == session.game_state['enemies'][0]['id']
    assert (await client.post(url + '/reaction', headers=guest, json=cast)).json() == waiting.json()
    parent = await client.post(url + '/grapple-shove', headers=host, json=command)
    capture(f'{mode}-parent-while-counter-pending', parent)
    assert parent.status_code == 200 and parent.json()['pending_counterspell'], parent.text
    assert await persisted(db_session, session, combat, hero, ward) == before and rolls == before_rolls
    counter = {'character_id': helper.id, 'target_id': prompt['caster_id'], 'combat_id': combat.id,
               'pending_reaction_id': prompt['pending_reaction_id'], 'reaction_type': 'counterspell', 'spell_slot_level': 3}
    denied = await client.post(url + '/reaction', headers=guest, json=counter)
    assert denied.status_code == 403, denied.text
    done = await client.post(url + '/reaction', headers=host, json=counter)
    capture(f'{mode}-nested-counterspell-result', done)
    assert done.status_code == 200 and not done.json()['pending_counterspell'], done.text
    terminal = await persisted(db_session, session, combat, hero, ward)
    await db_session.refresh(helper)
    assert helper.spell_slots.get('3rd', 0) == 0
    assert ward.hp_current == 30 and 'prone' not in ward.conditions and ward.spell_slots == {'1st': 1}
    assert combat.entity_positions[ward.id] == {'x': 5, 'y': 7, 'z': 20}
    assert combat.turn_states[hero.id]['attacks_made'] == 1
    for endpoint, headers, body in [('/grapple-shove', host, command), ('/reaction', guest, cast),
                                    ('/reaction', host, counter)]:
        initial = await client.post(url + endpoint, headers=headers, json=body)
        repeated = await client.post(url + endpoint, headers=headers, json=body)
        assert initial.status_code == repeated.status_code == 200 and initial.json() == repeated.json()
        assert not initial.json().get('pending_counterspell') and not initial.json()['pending_damage']
        public_only(initial.json())
        if body == command:
            final = initial.json()
            assert final['attacker_roll'] == first['attacker_roll'] and final['target_roll'] == first['target_roll']
            assert final['target_state']['hp_current'] == 30
    assert await persisted(db_session, session, combat, hero, ward) == terminal
    assert rolls == before_rolls and not any(queues.values())


@pytest.mark.parametrize('authored_shove_drop', ['no_caster'], indirect=True)
async def test_no_eligible_reaction_lands_during_the_original_shove(client, db_session, authored_shove_drop):
    _, session, combat, hero, ward, host, guest, queues, rolls, contest, _ = authored_shove_drop
    url = f'/game/combat/{session.id}'
    command, first = await start_shove(client, authored_shove_drop)
    terminal = await persisted(db_session, session, combat, hero, ward)
    assert not first['reaction_prompt'] and not first['pending_damage']
    assert ward.hp_current == 23 and ward.spell_slots == {'1st': 2} and 'prone' in ward.conditions
    assert combat.entity_positions[ward.id] == {'x': 5, 'y': 7, 'z': 0}
    assert combat.turn_states[hero.id]['attacks_made'] == 1
    assert rolls[3:] == [(20, value) for value in contest] + [(6, 3), (6, 4)] and not any(queues.values())
    snapshot = await client.get(url, headers=guest)
    assert 'pending_attack_reaction' not in snapshot.json()['turn_states'].get(ward.id, {})
    replay = await client.post(url + '/grapple-shove', headers=host, json=command)
    capture('no_caster-root-replay', replay)
    assert replay.status_code == 200 and replay.json() == first
    assert await persisted(db_session, session, combat, hero, ward) == terminal


@pytest.mark.parametrize('authored_shove_drop', ['third_party'], indirect=True)
async def test_independent_caster_can_protect_a_shoved_guest(client, db_session, authored_shove_drop):
    mode, session, combat, hero, ward, host, guest, queues, rolls, contest, helper = authored_shove_drop
    url = f'/game/combat/{session.id}'
    command, first = await start_shove(client, authored_shove_drop)
    guest_read = await client.get(url, headers=guest)
    host_read = await client.get(url, headers=host)
    capture(f'{mode}-guest-get', guest_read)
    capture(f'{mode}-host-get', host_read)
    assert guest_read.status_code == host_read.status_code == 200
    assert 'pending_attack_reaction' not in guest_read.json()['turn_states'].get(helper.id, {})
    prompt = host_read.json()['turn_states'][helper.id]['pending_attack_reaction']
    assert prompt['trigger'] == 'fall_damage' and prompt['target_id'] == ward.id
    for value in (first, guest_read.json(), host_read.json()):
        public_only(value)
    before = await persisted(db_session, session, combat, hero, ward)
    answer = {'character_id': helper.id, 'target_id': ward.id, 'combat_id': combat.id,
            'pending_reaction_id': prompt['pending_reaction_id'], 'reaction_type': 'feather_fall'}
    forbidden = await client.post(url + '/reaction', headers=guest, json=answer)
    capture(f'{mode}-wrong-controller', forbidden)
    assert forbidden.status_code == 403, forbidden.text
    assert await persisted(db_session, session, combat, hero, ward) == before
    done = await client.post(url + '/reaction', headers=host, json=answer)
    capture(f'{mode}-original-choice', done)
    assert done.status_code == 200, done.text
    final = await client.post(url + '/grapple-shove', headers=host, json=command)
    capture(f'{mode}-final-original-shove', final)
    assert final.status_code == 200 and not final.json()['pending_damage'], final.text
    assert final.json()['attacker_roll'] == first['attacker_roll']
    assert final.json()['target_roll'] == first['target_roll']
    after = await persisted(db_session, session, combat, hero, ward)
    await db_session.refresh(helper)
    assert ward.hp_current == 30 and ward.spell_slots == {'1st': 2} and 'prone' not in ward.conditions
    assert helper.spell_slots.get('1st', 0) == 0
    assert combat.turn_states[helper.id]['reaction_used'] is True
    assert not combat.turn_states.get(ward.id, {}).get('reaction_used')
    assert not combat.turn_states[hero.id].get('reaction_used')
    assert combat.turn_states[hero.id]['attacks_made'] == 1
    assert combat.entity_positions[ward.id] == {'x': 5, 'y': 7, 'z': 20}
    for endpoint, body, expected in [('/grapple-shove', command, final.json()), ('/reaction', answer, done.json())]:
        replay = await client.post(url + endpoint, headers=host, json=body)
        assert replay.status_code == 200 and replay.json() == expected
        public_only(replay.json())
    assert await persisted(db_session, session, combat, hero, ward) == after
    assert rolls[4:] == [(20, value) for value in contest] and not any(queues.values())
