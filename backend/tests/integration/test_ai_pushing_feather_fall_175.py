"""Authored ledge and independently controlled reactions during an AI weapon push."""
from collections import deque
from copy import deepcopy
import json
import os
from pathlib import Path
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from sqlalchemy import select

from models import Character, CombatState, Session, SessionMember, User
from services.character_control_service import set_character_control
from services.combat_command_service import combat_receipt
from services.combat_death_save_service import turn_token
from services.dnd_rules import calc_derived
from tests.integration.test_authored_module_import import auth, upload, upload_env  # noqa: F401
from tests.integration.test_combat_feather_fall_169 import public_only

pytestmark = pytest.mark.integration
LEDGE = {'x': 5, 'y': 7, 'z': 20}
BEFORE = {'x': 5, 'y': 6, 'z': 20}
GROUND = {**LEDGE, 'z': 0}


def capture(label, response):
    directory = os.environ.get('B175_EVIDENCE_DIR')
    if directory:
        folder = Path(directory)
        folder.mkdir(parents=True, exist_ok=True)
        (folder / (label + '.json')).write_bytes(response.content)


@pytest.fixture
async def ai_ledge(request, client, db_session, sample_user, sample_character, upload_env, monkeypatch):
    from services import dnd_dice
    from services.langgraph_client import langgraph_client

    mode = request.param
    guest = User(id=str(uuid4()), username='b175_guest', password_hash='unused')
    scores = dict(str=16, dex=14, con=14, int=16, wis=10, cha=10)
    fighter = Character(id=str(uuid4()), user_id=sample_user.id, name='Ledge fighter', race='Human',
        char_class='Fighter', subclass='Battle Master', level=3, ability_scores=scores,
        derived=calc_derived('Fighter', 3, scores, 'Battle Master'), hp_current=24,
        equipment={'weapons': [{'name': 'Greatsword', 'equipped': True}]}, is_player=False,
        class_resources={'superiority_dice_remaining': 3, 'maneuvers_known': ['pushing']})
    rescuer = Character(id=str(uuid4()), user_id=sample_user.id, name='Ledge rescuer', race='Human',
        char_class='Wizard', level=3, ability_scores=scores,
        derived=calc_derived('Wizard', 3, scores), hp_current=20, is_player=False,
        known_spells=['Feather Fall'], prepared_spells=['Feather Fall'],
        spell_slots={'1st': 0 if mode == 'no_caster' else 2}, equipment={'gear': ['Small Feather']})
    helper = None
    if mode == 'counter_counter':
        helper = Character(id=str(uuid4()), user_id=sample_user.id, name='Ledge counterwizard', race='Human',
            char_class='Wizard', level=5, ability_scores=scores, derived=calc_derived('Wizard', 5, scores),
            hp_current=25, known_spells=['Counterspell'], prepared_spells=['Counterspell'],
            spell_slots={'3rd': 1}, is_player=False)
    companions = [fighter, rescuer, *([helper] if helper else [])]
    db_session.add_all([guest, *companions])
    await db_session.commit()

    has_counter = mode in {'countered', 'counter_counter'}
    formation = [
        {'x': 3, 'y': 5, 'z': 20}, {'x': 5, 'y': 5, 'z': 20}, {'x': 4, 'y': 6, 'z': 20},
        *([{'x': 3, 'y': 6, 'z': 20}] if helper else []),
    ]
    positions = {'b175-guard': [BEFORE]}
    monsters = [{'id': 'b175-guard', 'name': 'Ledge guard', 'hp': 30, 'ac': 10,
        'ability_scores': dict(str=10, dex=10, con=10, int=10, wis=10, cha=10)}]
    if has_counter:
        positions['b175-counter'] = [{'x': 4, 'y': 5, 'z': 20}]
        monsters.append({'id': 'b175-counter', 'name': 'Ledge counter', 'hp': 30, 'ac': 10,
            'ability_scores': dict(str=10, dex=10, con=10, int=16, wis=10, cha=10),
            'known_spells': ['Counterspell'], 'prepared_spells': ['Counterspell'],
            'spell_slots': {'3rd': 1}, 'spell_ability': 'int'})
    drop = {key: LEDGE[key] for key in ('x', 'y')}
    cells = [{**drop, 'terrain': 'drop', 'label': 'Twenty-foot ledge',
        'fall_from_z_ft': 20, 'landing_z_ft': 0}]
    if mode == 'wall':
        cells[0]['y'] = 8
        cells.append({**drop, 'terrain': 'wall', 'label': 'Stone parapet'})
    package = {'format': 'ai-dnd-5e.module', 'schema_version': 1, 'ruleset_id': 'dnd5e-2014',
        'name': 'B175 Authored Ledge', 'content': {
            'setting': 'A verified ledge above the courtyard.', 'plot_summary': 'An ally pushes the guard.',
            'scenes': [{'id': 'b175-ledge', 'name': 'B175 Ledge', 'description': 'The ledge guards.',
                'order': 0, 'combat_start': {'party': formation, 'enemies': positions},
                'battlefield': {'theme': 'ruins', 'cells': cells}}],
            'monsters': monsters}}
    imported = await upload(client, sample_user, json.dumps(package).encode())
    capture(f'{mode}-author', imported)
    assert imported.status_code == 200, imported.text
    host = auth(sample_user)
    created = await client.post('/game/sessions', headers=host, json={
        'module_id': imported.json()['id'], 'player_character_id': sample_character.id,
        'companion_ids': [actor.id for actor in companions]})
    assert created.status_code == 200, created.text
    session = await db_session.get(Session, created.json()['session_id'])

    initiatives = [12, 18, 1, *([2] if helper else []), 3, *([16] if has_counter else [])]
    d20 = [19] if mode == 'wall' else [19, 20 if mode == 'saved' else 1]
    fall_dice = [3, 4] if mode in {'decline', 'no_caster', 'countered'} else []
    queues = {20: deque([*initiatives, *d20]), 8: deque([] if mode == 'wall' else [3]),
        6: deque([3, 3, *fall_dice])}
    rolls = []

    def die(low, high):
        assert low == 1 and queues.get(high), ('unexpected gameplay die', high, rolls)
        value = queues[high].popleft()
        rolls.append((high, value))
        return value

    monkeypatch.setattr(dnd_dice.random, 'randint', die)
    decision = AsyncMock(return_value={})
    monkeypatch.setattr('services.ai_combat_agent.get_ai_decision', decision)
    monkeypatch.setattr('api.combat.ai_turn_attack.narrate_batch', AsyncMock(return_value=['']))
    dm = AsyncMock(return_value={'success': True, 'result': json.dumps({
        'action_type': 'exploration', 'narrative': 'The ledge guards enter.',
        'needs_check': {'required': False}, 'player_choices': [],
        'state_delta': {'combat_trigger': True,
            'initial_enemies': [{'monster_id': item['id']} for item in monsters],
            'time_cost_minutes': 0}})})
    monkeypatch.setattr(langgraph_client, 'call_dm_agent', dm)
    entered = await client.post('/game/action', headers=host, json={
        'session_id': session.id, 'character_id': sample_character.id,
        'action_text': 'Face the ledge guards.', 'idempotency_key': str(uuid4())})
    capture(f'{mode}-combat-entry', entered)
    assert entered.status_code == 200 and entered.json()['combat_triggered'], entered.text
    for actor in (session, *companions):
        await db_session.refresh(actor)
    combat = await db_session.scalar(select(CombatState).where(CombatState.session_id == session.id))
    enemies = {row['name']: row['id'] for row in session.game_state['enemies']}
    target_id = enemies['Ledge guard']
    assert combat.turn_order[combat.current_turn_index]['character_id'] == fighter.id
    assert combat.entity_positions[target_id] == BEFORE
    assert rolls == [(20, number) for number in initiatives]
    assert combat.grid_data['_authored_fall_cells'][f"5_{8 if mode == 'wall' else 7}"]['fall_from_z_ft'] == 20

    rescuer.user_id, rescuer.is_player = guest.id, True
    session.is_multiplayer, session.host_user_id = True, sample_user.id
    set_character_control(session, fighter, user_id=None)
    set_character_control(session, rescuer, user_id=guest.id)
    if helper:
        set_character_control(session, helper, user_id=sample_user.id)
    db_session.add_all([
        SessionMember(session_id=session.id, user_id=sample_user.id, character_id=sample_character.id, role='host'),
        SessionMember(session_id=session.id, user_id=guest.id, character_id=rescuer.id, role='player')])
    combat.turn_order = [{**row, 'is_player': True} if row['character_id'] == rescuer.id else row
        for row in combat.turn_order]
    await db_session.commit()
    decision.return_value = {'action_type': 'attack', 'target_id': target_id,
        'attack_maneuver': 'pushing', 'maneuver_distance_ft': 15, 'reason': 'Fixed legal weapon plan', '_planned': True}
    return mode, session, combat, fighter, rescuer, helper, host, auth(guest), target_id, decision, queues, rolls


@pytest.mark.parametrize('ai_ledge', ['feather_fall', 'decline', 'no_caster', 'saved', 'wall',
    'countered', 'counter_counter'], indirect=True)
async def test_native_ai_push_fall_reuses_paid_turn(client, db_session, ai_ledge):
    mode, session, combat, fighter, rescuer, helper, host, guest, target_id, decision, queues, rolls = ai_ledge
    url = f'/game/combat/{session.id}'
    body = {'expected_turn_token': turn_token(combat)}
    waiting = mode in {'feather_fall', 'decline', 'countered', 'counter_counter'}
    started = await client.post(url + '/ai-turn', headers=host, json=body)
    capture(f'{mode}-ai-turn', started)
    assert started.status_code == 200, started.text
    started_result = started.json()
    assert bool(started_result.get('pending_pushing')) is waiting
    if waiting:
        assert started_result['pending_damage'] and not started_result['ai_turn_resumable']
    await db_session.refresh(combat)
    await db_session.refresh(fighter)
    await db_session.refresh(session)
    expected_damage = 9 if mode == 'wall' else 12
    assert started.json()['damage'] == expected_damage
    assert fighter.class_resources['superiority_dice_remaining'] == (3 if mode == 'wall' else 2)
    if waiting:
        waiting_rolls = list(rolls)
        actor_state = combat.turn_states[fighter.id]
        push = actor_state['pending_active_aftermath']['pushing']
        attack_id = actor_state['ai_attack_continuation']['ai_aftermath_id']
        assert push['position'] == LEDGE and push['result']['distance_ft'] == 5
        assert combat.entity_positions[target_id] == LEDGE
        assert next(row for row in session.game_state['enemies'] if row['id'] == target_id)['hp_current'] == 18
        assert actor_state['action_used'] and actor_state['attacks_made'] == 1
        original = combat_receipt(session, f'damage:{attack_id}')
        assert original.response['pending_pushing'] and original.response['attack_result']['d20'] == 19
        assert original.response['maneuver_effect']['save']['d20'] == 1
        waiting_replay = await client.post(url + '/ai-turn', headers=host, json=body)
        assert waiting_replay.status_code == 200 and waiting_replay.json() == started_result
        host_state = (await client.get(url, headers=host)).json()
        assert not host_state['turn_states'][rescuer.id].get('pending_attack_reaction')
        guest_state = await client.get(url, headers=guest)
        capture(f'{mode}-rescuer-window', guest_state)
        prompt = guest_state.json()['turn_states'][rescuer.id]['pending_attack_reaction']
        public_only(guest_state.json())
        assert prompt['trigger'] == 'fall_damage' and prompt['target_id'] == target_id
        command = {'character_id': rescuer.id, 'combat_id': combat.id,
            'reaction_type': 'decline' if mode == 'decline' else 'feather_fall',
            'pending_reaction_id': prompt['pending_reaction_id'], 'target_id': target_id}
        assert (await client.post(url + '/reaction', headers=host, json=command)).status_code == 403
        wrong = {**command, 'target_id': fighter.id}
        assert (await client.post(url + '/reaction', headers=guest, json=wrong)).status_code == 409
        if mode == 'feather_fall':
            original_states = deepcopy(combat.turn_states)
            forged_states = deepcopy(original_states)
            forged_states[fighter.id]['ai_attack_continuation']['ai_aftermath_id'] = str(uuid4())
            combat.turn_states = forged_states
            await db_session.commit()
            stale = await client.post(url + '/reaction', headers=guest, json=command)
            capture('feather_fall-stale-ai-origin', stale)
            assert stale.status_code == 409
            await db_session.refresh(rescuer)
            assert rescuer.spell_slots['1st'] == 2
            assert not combat.turn_states[rescuer.id].get('reaction_used')
            combat.turn_states = original_states
            await db_session.commit()
        assert rolls == waiting_rolls
        settled = await client.post(url + '/reaction', headers=guest, json=command)
        capture(f'{mode}-fall-choice', settled)
        assert settled.status_code == 200, settled.text
        public_only(settled.json())
        if helper:
            assert settled.json()['pending_counterspell'] and not settled.json()['ai_turn_resumable']
            helper_state = await client.get(url, headers=host)
            counter = helper_state.json()['turn_states'][helper.id]['pending_spell_reaction']
            counter_request = {'character_id': helper.id, 'combat_id': combat.id, 'reaction_type': 'counterspell',
                'pending_reaction_id': counter['pending_reaction_id'], 'target_id': counter['caster_id']}
            answered = await client.post(url + '/reaction', headers=host, json=counter_request)
            capture(f'{mode}-counter-choice', answered)
            assert answered.status_code == 200, answered.text
            assert answered.json()['ai_turn_resumable']
            await db_session.refresh(helper)
            assert helper.spell_slots.get('3rd', 0) == 0
        else:
            assert settled.json()['ai_turn_resumable'] and not settled.json()['pending_pushing']
        replay = await client.post(url + '/reaction', headers=guest, json=command)
        assert replay.status_code == 200 and replay.json()['ai_turn_resumable']
        assert (await client.post(url + '/reaction', headers=guest, json=command)).json() == replay.json()
        assert (await client.post(url + '/reaction', headers=guest,
            json={**command, 'reaction_type': 'decline' if command['reaction_type'] != 'decline' else 'feather_fall'})).status_code == 409
        assert rolls == waiting_rolls + ([(6, 3), (6, 4)] if mode in {'decline', 'countered'} else [])
        await db_session.refresh(rescuer)
        assert rescuer.spell_slots.get('1st', 0) == (2 if mode == 'decline' else 1)
        await db_session.refresh(session)
        original = combat_receipt(session, f'damage:{attack_id}')
        assert original.response['ai_turn_resumable'] and not original.response['pending_pushing']
        assert not original.response['pending_damage']
        assert original.response['attack_result']['maneuver']['effect'] == original.response['maneuver_effect']
        assert original.response['maneuver_results'][0]['effect'] == original.response['maneuver_effect']
        previous = deepcopy(rolls)
        final = await client.post(url + '/ai-turn', headers=host, json=body)
        capture(f'{mode}-ai-resume', final)
        assert final.status_code == 200 and final.json()['damage'] == expected_damage, final.text
        assert rolls == previous
        final_replay = await client.post(url + '/ai-turn', headers=host, json=body)
        assert final_replay.status_code == 200 and final_replay.json() == final.json()
        assert rolls == previous
    else:
        final = started

    await db_session.refresh(combat)
    await db_session.refresh(session)
    actual = next(row for row in session.game_state['enemies'] if row['id'] == target_id)
    injury = 7 if mode in {'decline', 'no_caster', 'countered'} else 0
    assert actual['hp_current'] == 30 - expected_damage - injury
    assert combat.entity_positions[target_id] == (BEFORE if mode in {'wall', 'saved'}
        else GROUND if injury else LEDGE)
    assert ('prone' in (actual.get('conditions') or [])) is bool(injury)
    if mode in {'countered', 'counter_counter'}:
        counter_enemy = next(row for row in session.game_state['enemies'] if row['name'] == 'Ledge counter')
        assert counter_enemy['spell_slots'].get('3rd', 0) == 0
    if mode not in {'wall', 'saved'}:
        effect = final.json()['maneuver_effect']
        assert effect['distance_ft'] == 5 and len(effect['path']) == 1
        assert not effect['pending_movement']
        assert final.json()['attack_result']['maneuver']['effect'] == effect
        if injury:
            hazard, = effect['hazards']
            assert hazard['trigger'] == 'fall_damage' and hazard['final_damage'] == injury
    assert decision.await_count == 1
    assert not any(queues.values())
