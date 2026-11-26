"""Native authored ledge, weapon push, and independently owned Feather Fall."""
from collections import deque
from copy import deepcopy
import json
import os
from pathlib import Path
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from sqlalchemy import select

from models import Character, CombatState, GameLog, Module, Session, SessionMember, User
from services.character_control_service import set_character_control
from services.combat_death_save_service import turn_token
from services.dnd_rules import calc_derived
from tests.integration.test_authored_module_import import auth, upload, upload_env  # noqa: F401
from tests.integration.test_combat_feather_fall_169 import public_only

pytestmark = pytest.mark.integration


def capture(label, response):
    directory = os.environ.get('C171_EVIDENCE_DIR')
    if directory:
        folder = Path(directory)
        folder.mkdir(parents=True, exist_ok=True)
        (folder / (label + '.json')).write_bytes(response.content)


@pytest.fixture
async def authored_push_drop(request, client, db_session, sample_user, sample_character, upload_env, monkeypatch):
    from api.combat import attack_rolls
    from services import dnd_dice
    from services.langgraph_client import langgraph_client

    mode = request.param
    hero = sample_character
    hero.char_class, hero.subclass, hero.level = 'Fighter', 'Battle Master', 10
    hero.derived = calc_derived(hero.char_class, hero.level, hero.ability_scores, hero.subclass)
    hero.hp_current = hero.derived['hp_max']
    hero.equipment = {'weapons': [{'name': 'Greatsword', 'equipped': True, 'damage': '2d6',
                                  'damage_type': 'slashing', 'type': 'martial_melee'}]}
    hero.class_resources = {'superiority_dice_remaining': 3, 'maneuvers_known': ['pushing']}
    guest = User(id=str(uuid4()), username='c171_guest', password_hash='unused')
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
    if mode == 'counter_counter':
        helper = Character(id=str(uuid4()), user_id=sample_user.id, name='Ledge counterwizard', race='Human',
            char_class='Wizard', level=5, ability_scores=scores, derived=calc_derived('Wizard', 5, scores),
            hp_current=30, known_spells=['Counterspell'], prepared_spells=['Counterspell'],
            spell_slots={'3rd': 1}, is_player=False)
        db_session.add(helper)
    db_session.add_all([guest, ward])
    await db_session.commit()

    cells = [{'x': 5, 'y': 8 if mode == 'wall' else 7, 'terrain': 'drop',
              'label': 'Twenty-foot ledge', 'fall_from_z_ft': 20, 'landing_z_ft': 0}]
    if mode == 'wall':
        cells.append({'x': 5, 'y': 7, 'terrain': 'wall', 'label': 'Stone parapet'})
    has_counter = mode in {'countered', 'counter_counter'}
    formation = [{'x': 5, 'y': 5, 'z': 20}, {'x': 5, 'y': 6, 'z': 20}]
    if helper:
        formation.append({'x': 8, 'y': 5, 'z': 20})
    enemy_position = {'x': 8, 'y': 6, 'z': 20} if has_counter else {'x': 15, 'y': 10, 'z': 0}
    enemy_spells = {'known_spells': ['Counterspell'], 'prepared_spells': ['Counterspell'],
                    'spell_slots': {'3rd': 1}, 'spell_ability': 'int'} if has_counter else {}
    package = {'format': 'ai-dnd-5e.module', 'schema_version': 1, 'ruleset_id': 'dnd5e-2014',
        'name': 'C171 Authored Ledge', 'content': {
            'setting': 'A verified twenty-foot ledge.', 'plot_summary': 'A weapon maneuver on high ground.',
            'scenes': [{'id': 'c171-ledge', 'name': 'C171 Ledge', 'description': 'A raised path.', 'order': 0,
                        'combat_start': {'party': formation,
                                         'enemies': {'c171-guard': [enemy_position]}},
                        'battlefield': {'theme': 'ruins', 'cells': cells}}],
            'monsters': [{'id': 'c171-guard', 'name': 'Ledge guard', 'hp': 100, 'ac': 10,
                'ability_scores': dict(str=10, dex=10, con=10, int=16, wis=10, cha=10), **enemy_spells}]}}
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
    initiatives = [18, 1, 2] + ([3] if helper else [])
    queues, rolls = {20: deque([*initiatives, 19, 20 if mode == 'saved' else 1]),
                     10: deque([3]), 6: deque([2, 3])}, []
    if mode in {'decline', 'long_decline', 'countered', 'concentration'}:
        queues[6].extend([3, 4])
    if mode == 'concentration':
        queues[20].extend([20, 1, 20])  # weapon CON passes, fall CON fails, Indomitable succeeds

    def die(low, high):
        assert low == 1 and queues.get(high), ('unexpected rule die', high, rolls)
        value = queues[high].popleft()
        rolls.append((high, value))
        return value

    monkeypatch.setattr(dnd_dice.random, 'randint', die)
    monkeypatch.setattr(attack_rolls, 'narrate_action', AsyncMock(return_value='Recorded weapon hit.'))
    dm = AsyncMock(return_value={'success': True, 'result': json.dumps({
        'action_type': 'exploration', 'narrative': 'The ledge guard enters.',
        'needs_check': {'required': False}, 'player_choices': [],
        'state_delta': {'combat_trigger': True, 'initial_enemies': [{'monster_id': 'c171-guard'}],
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
    assert combat.turn_order[combat.current_turn_index]['character_id'] == hero.id
    assert rolls == [(20, value) for value in initiatives]
    dm.assert_awaited_once()

    # Assign independently authenticated operators before the attack. Formation,
    # heights, and the drop are untouched from the real authored combat start.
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
    return mode, session, combat, hero, ward, host, auth(guest), queues, rolls, helper


async def persisted(db, session, combat, hero, ward):
    for value in (session, combat, hero, ward):
        await db.refresh(value)
    logs = (await db.scalars(select(GameLog.id).where(GameLog.session_id == session.id).order_by(GameLog.id))).all()
    return deepcopy((session.game_state, session.session_revision, session.combat_revision,
        combat.entity_positions, combat.turn_states, hero.class_resources, ward.hp_current,
        ward.spell_slots, ward.conditions, ward.concentration, logs))


async def begin_weapon_push(client, fixture):
    mode, session, combat, hero, ward, host, guest, _, _, _ = fixture
    url = f'/game/combat/{session.id}'
    attack = await client.post(url + '/attack-roll', headers=host, json={'entity_id': hero.id,
        'target_id': ward.id, 'combat_id': combat.id, 'expected_turn_token': turn_token(combat),
        'request_id': str(uuid4())})
    capture(f'{mode}-attack', attack)
    assert attack.status_code == 200 and attack.json()['pending_maneuver'], attack.text
    maneuver = {'character_id': hero.id, 'combat_id': combat.id, 'reaction_type': 'pushing_attack',
                'target_id': ward.id, 'maneuver_distance_ft': 15 if mode == 'long_decline' else 5,
                'pending_reaction_id': attack.json()['reaction_prompt']['pending_reaction_id']}
    selected = await client.post(url + '/reaction', headers=host, json=maneuver)
    capture(f'{mode}-selected-maneuver', selected)
    assert selected.status_code == 200, selected.text
    if mode == 'concentration':
        assert selected.json()['pending_save']
        raw = await client.get(url, headers=guest)
        capture(f'{mode}-original-strength-save', raw)
        strength = raw.json()['turn_states'][ward.id]['pending_indomitable']
        paid = await client.post(url + '/reaction', headers=guest, json={'character_id': ward.id,
            'combat_id': combat.id, 'pending_reaction_id': strength['pending_reaction_id'],
            'target_id': ward.id, 'reaction_type': 'decline'})
        assert paid.status_code == 200 and not paid.json().get('pending_save'), paid.text
    else:
        assert not selected.json().get('pending_save'), selected.text
    damage = {'pending_attack_id': attack.json()['pending_attack_id']}
    waiting = await client.post(url + '/damage-roll', headers=host, json=damage)
    capture(f'{mode}-attack-damage', waiting)
    assert waiting.status_code == 200, waiting.text
    return damage, waiting.json()


@pytest.mark.parametrize('authored_push_drop',
    ['feather_fall', 'decline', 'wall', 'saved', 'countered', 'long_decline'], indirect=True)
async def test_native_weapon_push_uses_original_fall_and_attack_receipt(client, db_session, authored_push_drop):
    mode, session, combat, hero, ward, host, guest, queues, rolls, _ = authored_push_drop
    url = f'/game/combat/{session.id}'
    damage, first = await begin_weapon_push(client, authored_push_drop)
    before = await persisted(db_session, session, combat, hero, ward)
    after_weapon = 30 - first['total_damage']
    assert first['total_damage'] == 11 and ward.hp_current == after_weapon
    assert hero.class_resources['superiority_dice_remaining'] == 2
    assert combat.turn_states[hero.id]['attacks_made'] == 1
    assert combat.turn_states.get(ward.id, {}).get('movement_used', 0) == 0
    assert first.get('reaction_prompt') is None
    before_rolls = list(rolls)
    assert sorted(rolls[3:]) == sorted([(20, 19), (20, 20 if mode == 'saved' else 1), (10, 3), (6, 2), (6, 3)])
    host_read = await client.get(url, headers=host)
    guest_read = await client.get(url, headers=guest)
    capture(f'{mode}-host-get', host_read)
    capture(f'{mode}-guest-get', guest_read)
    assert host_read.status_code == guest_read.status_code == 200
    for payload in (host_read.json(), guest_read.json(), first):
        public_only(payload)
    assert 'pending_attack_reaction' not in host_read.json()['turn_states'].get(ward.id, {})
    assert (await client.post(url + '/damage-roll', headers=host, json=damage)).json() == first
    assert await persisted(db_session, session, combat, hero, ward) == before and rolls == before_rolls
    if mode in {'wall', 'saved'}:
        assert combat.entity_positions[ward.id] == {'x': 5, 'y': 6, 'z': 20}
        assert not first.get('pending_pushing')
        assert 'pending_attack_reaction' not in guest_read.json()['turn_states'].get(ward.id, {})
        assert ward.spell_slots == {'1st': 2} and not any(queues.values())
        return

    private_state = guest_read.json()['turn_states'].get(ward.id, {})
    prompt = private_state.get('pending_attack_reaction')
    assert first.get('pending_pushing') and prompt and prompt['trigger'] == 'fall_damage', (
        'Paid real weapon push entered the formal ledge but did not offer its falling player a choice.',
        combat.entity_positions[ward.id], first, private_state)
    assert any(option['type'] == 'feather_fall' for option in prompt['available_reactions'])
    assert combat.entity_positions[ward.id] == {'x': 5, 'y': 7, 'z': 20}
    assert ward.spell_slots == {'1st': 2} and 'prone' not in ward.conditions
    declined = mode in {'decline', 'long_decline'}
    answer = {'character_id': ward.id, 'target_id': ward.id, 'combat_id': combat.id,
              'pending_reaction_id': prompt['pending_reaction_id'],
              'reaction_type': 'decline' if declined else 'feather_fall'}
    denied = await client.post(url + '/reaction', headers=host, json=answer)
    capture(f'{mode}-wrong-controller', denied)
    assert denied.status_code == 403, denied.text
    assert await persisted(db_session, session, combat, hero, ward) == before and rolls == before_rolls

    answered = await client.post(url + '/reaction', headers=guest, json=answer)
    capture(f'{mode}-answer', answered)
    assert answered.status_code == 200 and not answered.json().get('pending_pushing'), answered.text
    result = await client.post(url + '/damage-roll', headers=host, json=damage)
    capture(f'{mode}-final-original-attack', result)
    assert result.status_code == 200 and not result.json().get('pending_pushing'), result.text
    final = result.json()
    terminal = await persisted(db_session, session, combat, hero, ward)
    protected = mode == 'feather_fall'
    paid = not declined
    assert ward.hp_current == (after_weapon if protected else after_weapon - 7)
    assert ward.spell_slots == {'1st': 1 if paid else 2}
    assert combat.turn_states.get(ward.id, {}).get('reaction_used', False) is paid
    assert combat.entity_positions[ward.id] == {'x': 5, 'y': 7, 'z': 20 if protected else 0}
    assert ('prone' in ward.conditions) is (not protected)
    assert final['target_state']['position'] == combat.entity_positions[ward.id]
    assert final['target_new_hp'] == ward.hp_current
    assert final['damage_roll'] == first['damage_roll'] and final['total_damage'] == first['total_damage']
    assert final['maneuver_effect']['distance_ft'] == 5
    assert final['maneuver_effect']['path'] == [{'x': 5, 'y': 7, 'z': 20}]
    assert combat.turn_states.get(ward.id, {}).get('movement_used', 0) == 0
    assert hero.class_resources['superiority_dice_remaining'] == 2 and combat.turn_states[hero.id]['attacks_made'] == 1
    assert rolls == before_rolls + ([] if protected else [(6, 3), (6, 4)]) and not any(queues.values())
    if mode == 'countered':
        assert session.game_state['enemies'][0]['spell_slots'].get('3rd', 0) == 0
        assert answered.json()['reaction_effect']['counterspelled'] is True
    for endpoint, headers, body, expected in [('/damage-roll', host, damage, final),
                                             ('/reaction', guest, answer, answered.json())]:
        for _ in range(2):
            replay = await client.post(url + endpoint, headers=headers, json=body)
            assert replay.status_code == 200 and replay.json() == expected, replay.text
            public_only(replay.json())
    assert await persisted(db_session, session, combat, hero, ward) == terminal and not any(queues.values())


@pytest.mark.parametrize('authored_push_drop', ['concentration'], indirect=True)
async def test_push_fall_damage_precedes_indomitable_and_keeps_original_damage_receipt(client, db_session, authored_push_drop):
    mode, session, combat, hero, ward, host, guest, queues, rolls, _ = authored_push_drop
    url = f'/game/combat/{session.id}'
    damage, first = await begin_weapon_push(client, authored_push_drop)
    assert first['total_damage'] == 11 and first['pending_pushing'] and not first['pending_concentration']
    root_poll = await client.get(url, headers=guest)
    fall = root_poll.json()['turn_states'][ward.id]['pending_attack_reaction']
    assert fall['trigger'] == 'fall_damage'
    await db_session.refresh(ward)
    assert ward.hp_current == 19 and ward.class_resources['indomitable_remaining'] == 1
    assert ward.concentration == 'Protection from Evil and Good'
    before_rolls = list(rolls)
    assert [roll for roll in rolls if roll[0] == 20][-1] == (20, 20)
    decline = {'character_id': ward.id, 'target_id': ward.id, 'combat_id': combat.id,
               'pending_reaction_id': fall['pending_reaction_id'], 'reaction_type': 'decline'}
    injured = await client.post(url + '/reaction', headers=guest, json=decline)
    capture(f'{mode}-fall-damage', injured)
    assert injured.status_code == 200 and injured.json()['pending_pushing'], injured.text
    before_con = await persisted(db_session, session, combat, hero, ward)
    assert ward.hp_current == 12 and 'prone' in ward.conditions and ward.spell_slots == {'1st': 2}
    assert ward.concentration == 'Protection from Evil and Good'
    assert combat.entity_positions[ward.id] == {'x': 5, 'y': 7, 'z': 0}
    assert rolls == before_rolls + [(6, 3), (6, 4), (20, 1)]
    read = await client.get(url, headers=guest)
    capture(f'{mode}-actual-concentration-choice', read)
    prompt = read.json()['turn_states'][ward.id]['pending_indomitable']
    assert prompt['trigger'] == 'failed_saving_throw' and prompt['save_result']['dc'] == 10
    assert prompt['save_result']['ability'] == 'con'
    assert await persisted(db_session, session, combat, hero, ward) == before_con
    reroll = {**decline, 'pending_reaction_id': prompt['pending_reaction_id'], 'reaction_type': 'indomitable'}
    done = await client.post(url + '/reaction', headers=guest, json=reroll)
    capture(f'{mode}-indomitable-done', done)
    assert done.status_code == 200 and not done.json()['pending_pushing'], done.text
    terminal = await persisted(db_session, session, combat, hero, ward)
    assert ward.concentration == 'Protection from Evil and Good' and ward.class_resources['indomitable_remaining'] == 0
    assert combat.entity_positions[ward.id] == {'x': 5, 'y': 7, 'z': 0} and ward.hp_current == 12
    assert hero.class_resources['superiority_dice_remaining'] == 2
    final = await client.post(url + '/damage-roll', headers=host, json=damage)
    capture(f'{mode}-final-original-attack', final)
    assert final.status_code == 200 and final.json()['target_new_hp'] == 12
    assert final.json()['maneuver_effect']['hazards'][0]['final_damage'] == 7
    assert final.json()['damage_roll'] == first['damage_roll']
    for endpoint, headers, command in [('/damage-roll', host, damage), ('/reaction', guest, decline),
                                       ('/reaction', guest, reroll)]:
        first_read = await client.post(url + endpoint, headers=headers, json=command)
        repeated = await client.post(url + endpoint, headers=headers, json=command)
        assert first_read.status_code == repeated.status_code == 200 and first_read.json() == repeated.json()
        assert not first_read.json().get('pending_pushing')
        public_only(first_read.json())
    assert await persisted(db_session, session, combat, hero, ward) == terminal
    assert rolls == before_rolls + [(6, 3), (6, 4), (20, 1), (20, 20)] and not any(queues.values())


@pytest.mark.parametrize('authored_push_drop', ['counter_counter'], indirect=True)
async def test_push_fall_counter_counter_restores_original_weapon_receipt(client, db_session, authored_push_drop):
    mode, session, combat, hero, ward, host, guest, queues, rolls, helper = authored_push_drop
    url = f'/game/combat/{session.id}'
    damage, first = await begin_weapon_push(client, authored_push_drop)
    assert first['pending_pushing'] and first['total_damage'] == 11
    read = await client.get(url, headers=guest)
    fall = read.json()['turn_states'][ward.id]['pending_attack_reaction']
    cast = {'character_id': ward.id, 'target_id': ward.id, 'combat_id': combat.id,
            'pending_reaction_id': fall['pending_reaction_id'], 'reaction_type': 'feather_fall'}
    waiting = await client.post(url + '/reaction', headers=guest, json=cast)
    capture(f'{mode}-paid-feather-fall', waiting)
    assert waiting.status_code == 200 and waiting.json()['pending_counterspell'] and waiting.json()['pending_pushing'], waiting.text
    assert waiting.json()['reaction_prompt'] is None
    before_rolls = list(rolls)
    before = await persisted(db_session, session, combat, hero, ward)
    assert ward.hp_current == 19 and ward.spell_slots == {'1st': 1}
    assert session.game_state['enemies'][0]['spell_slots'].get('3rd', 0) == 0
    assert combat.entity_positions[ward.id] == {'x': 5, 'y': 7, 'z': 20}
    refreshed = await client.get(url, headers=host)
    capture(f'{mode}-host-counterspell', refreshed)
    prompt = refreshed.json()['turn_states'][helper.id]['pending_spell_reaction']
    assert prompt['spell_name'] == '反制法术' and prompt['caster_id'] == session.game_state['enemies'][0]['id']
    assert (await client.post(url + '/reaction', headers=guest, json=cast)).json() == waiting.json()
    assert (await client.post(url + '/damage-roll', headers=host, json=damage)).json()['pending_pushing']
    assert await persisted(db_session, session, combat, hero, ward) == before and rolls == before_rolls
    counter = {'character_id': helper.id, 'target_id': prompt['caster_id'], 'combat_id': combat.id,
               'pending_reaction_id': prompt['pending_reaction_id'], 'reaction_type': 'counterspell', 'spell_slot_level': 3}
    denied = await client.post(url + '/reaction', headers=guest, json=counter)
    assert denied.status_code == 403, denied.text
    final = await client.post(url + '/reaction', headers=host, json=counter)
    capture(f'{mode}-nested-counterspell-result', final)
    assert final.status_code == 200 and not final.json()['pending_counterspell'] and not final.json()['pending_pushing'], final.text
    terminal = await persisted(db_session, session, combat, hero, ward)
    await db_session.refresh(helper)
    assert helper.spell_slots.get('3rd', 0) == 0
    assert ward.hp_current == 19 and 'prone' not in ward.conditions and ward.spell_slots == {'1st': 1}
    assert combat.entity_positions[ward.id] == {'x': 5, 'y': 7, 'z': 20}
    for endpoint, headers, command in [('/damage-roll', host, damage), ('/reaction', guest, cast),
                                       ('/reaction', host, counter)]:
        initial = await client.post(url + endpoint, headers=headers, json=command)
        repeated = await client.post(url + endpoint, headers=headers, json=command)
        assert initial.status_code == repeated.status_code == 200 and initial.json() == repeated.json()
        assert not initial.json().get('pending_pushing') and not initial.json().get('pending_counterspell')
        public_only(initial.json())
        if command == damage:
            assert initial.json()['damage_roll'] == first['damage_roll'] and initial.json()['target_new_hp'] == 19
    assert await persisted(db_session, session, combat, hero, ward) == terminal
    assert rolls == before_rolls and not any(queues.values())
