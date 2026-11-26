"""Verify expiring saved world falls through genuine exploration and combat commands."""
from copy import deepcopy
from dataclasses import dataclass
import json
import os
from pathlib import Path
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from sqlalchemy import delete, select

from api.auth import create_token
from models import CombatState, GameLog, Module, SessionMember, User
from services.character_control_service import is_ai_controlled, set_character_control
from services.combat_death_save_service import turn_token
from services.dnd_rules import calc_derived
from services.feather_fall_motion_service import KEY
from services.location_graph_service import build_location_graph_from_module
from services.long_casting_clock_service import world_tick
from tests.integration.test_feather_fall_expiration_168 import public_only
from tests.integration.test_feather_fall_group_166 import authored_group  # noqa: F401
from tests.integration.test_feather_fall_materials import falling  # noqa: F401
from tests.integration.test_mending_targets import scene

pytestmark = pytest.mark.integration


@dataclass
class ExpiringDescent:
    mode: str
    session: object
    combat: object
    caster: object
    first: object
    second: object
    host: dict
    owner: dict
    cast_id: str
    original: dict
    original_rolls: list
    queues: dict
    rolls: list
    decision: AsyncMock

    @property
    def url(self):
        return f'/game/combat/{self.session.id}'

    @property
    def group(self):
        return (self.first, self.second)

    @property
    def actors(self):
        return (self.first, self.second, self.caster)

    def capture(self, label, body, *, status=None, request=None):
        if directory := os.environ.get('C181_EVIDENCE_DIR'):
            path = Path(directory)
            path.mkdir(parents=True, exist_ok=True)
            (path / f'{self.mode}-{label}.json').write_text(json.dumps({
                'status': status, 'request': request, 'body': body,
            }, ensure_ascii=False, indent=2) + '\n', encoding='utf8', newline='\n')


def check_public(value):
    public_only(value)
    if isinstance(value, dict):
        assert not {'_combat_feather_fall_expiration', 'expiry_event_id',
            'original_trap_resolution', 'combat_binding', 'fall_event_stamp'}.intersection(value), value
        for child in value.values():
            check_public(child)
    elif isinstance(value, list):
        for child in value:
            check_public(child)


async def refresh(db, battle):
    for row in (battle.session, battle.combat, *battle.actors):
        await db.refresh(row)


async def persisted(db, battle):
    await refresh(db, battle)
    logs = list((await db.scalars(select(GameLog.id).where(GameLog.session_id == battle.session.id))).all())
    return deepcopy({
        'gameplay': battle.session.game_state, 'combat_revision': battle.session.combat_revision,
        'positions': battle.combat.entity_positions, 'states': battle.combat.turn_states,
        'turn': turn_token(battle.combat), 'rolls': battle.rolls, 'logs': sorted(logs),
        'party': [(actor.id, actor.hp_current, actor.conditions, actor.spell_slots,
            actor.class_resources, actor.concentration) for actor in battle.actors],
    })


async def request(client, battle, label, path, authorization, payload=None, status=200):
    if payload is None:
        response = await client.get(path, headers=authorization)
    else:
        response = await client.post(path, headers=authorization, json=payload)
    body = response.json()
    battle.capture(label, body, status=response.status_code, request=payload)
    assert response.status_code == status, (label, response.status_code, body)
    if status == 200:
        check_public(body)
    return body


@pytest.fixture
async def carried_fall(request, client, db_session, authored_group, monkeypatch):
    from services import ai_combat_agent
    from services.langgraph_client import langgraph_client

    mode = request.param
    session, caster, first, second, host, session_url, origin, queues, rolls, fall_dm = authored_group
    await db_session.execute(delete(CombatState).where(CombatState.session_id == session.id))
    module = await db_session.get(Module, session.module_id)
    module.parsed_content = {'setting': 'C181 Court',
        'scenes': [{'id': 'c181-court', 'title': 'C181 Court', 'description': 'Same verified physical scene.'}],
        'monsters': [{'id': 'c181-guard', 'name': 'C181 Guard', 'hp': 100, 'ac': 10,
            'ability_scores': dict(str=10, dex=10, con=10, int=10, wis=10, cha=10)}]}
    session.current_scene = 'C181 Court'
    session.game_state = {**session.game_state,
        'location_graph': build_location_graph_from_module(module.parsed_content), 'current_plane': 'material'}
    caster.known_spells = caster.prepared_spells = ['Feather Fall']
    caster.equipment = {'gear': ['Small Feather']}
    for actor in (caster, first, second):
        actor.ability_scores = {**actor.ability_scores, 'dex': 10}
        actor.derived = {**calc_derived(actor.char_class, actor.level, actor.ability_scores, actor.subclass), 'hp_max': 30}
        actor.concentration = None
        actor.hp_current = 30
        set_character_control(session, actor, user_id=session.user_id)

    heights = (540, 600) if mode == 'safe-landings' else (660, 660)
    caster_height = 570 if mode == 'safe-landings' else 660
    scene(session, caster, {caster.id: {'x': 5, 'y': 5, 'z': caster_height},
        first.id: {'x': 6, 'y': 5, 'z': heights[0]}, second.id: {'x': 7, 'y': 5, 'z': heights[1]}})
    authored = json.loads(fall_dm.return_value['result'])
    trap = authored['state_delta']['trap_triggers'][0]['trap']
    trap.update(fall_distance_ft=660, name='Fixed consequence from a collapsed high platform')
    fall_dm.return_value = {**fall_dm.return_value, 'result': json.dumps(authored)}
    await db_session.commit()

    triggered = await client.post('/game/action', headers=host, json=origin)
    assert triggered.status_code == 200, triggered.text
    trigger_response = triggered.json()
    prompt = trigger_response['exploration_reaction_prompt']
    assert prompt['type'] == 'feather_fall'
    assert {target['id'] for target in prompt['falling_targets']} == {first.id, second.id}
    spell_choice = {'prompt_id': prompt['id'], 'character_id': caster.id, 'reaction_type': 'feather_fall',
        'target_ids': [first.id, second.id]}
    paid = await client.post(session_url + '/exploration-reaction', headers=host, json=spell_choice)
    assert paid.status_code == 200, paid.text
    fall_dm.assert_awaited_once()
    for item in (session, caster, first, second):
        await db_session.refresh(item)
    assert caster.spell_slots == {'1st': 1}
    assert first.hp_current == second.hp_current == 30 and world_tick(session) == 0
    assert len(rolls) == 6 and not any(queues.values())
    cast_id, = session.game_state[KEY]['casts']
    original = deepcopy(session.game_state[KEY]['casts'][cast_id])
    assert [row['target_id'] for row in original['targets']] == [first.id, second.id]
    assert [row['original_trap_resolution']['final_damage'] for row in original['targets']] == [6, 8]

    # A starting concentration is trusted status, separate from the real Feather
    # Fall payment. The original fall promises no concentration save before harm.
    owner = host
    if mode == 'human-choice':
        first.char_class, first.subclass, first.level = 'Fighter', 'Eldritch Knight', 9
        first.derived = {**calc_derived(first.char_class, first.level, first.ability_scores, first.subclass), 'hp_max': 30}
        first.class_resources = {'indomitable_remaining': 1}
        first.concentration = 'Protection from Evil and Good'

    # Entry initiative is rolled by combat init in party-then-monster order.
    queues[20].extend([20, 16, 8, 12 if mode == 'human-choice' else 1])
    encounter_dm = AsyncMock(return_value={'success': True, 'result': json.dumps({
        'action_type': 'exploration', 'narrative': 'A guard enters this same court.',
        'player_choices': [], 'needs_check': {'required': False}, 'state_delta': {
            'combat_trigger': True, 'initial_enemies': [{'monster_id': 'c181-guard'}], 'time_cost_minutes': 0}})})
    monkeypatch.setattr(langgraph_client, 'call_dm_agent', encounter_dm)
    entry_command = {'session_id': session.id, 'character_id': first.id,
        'action_text': 'Observe the arriving guard.', 'idempotency_key': str(uuid4())}
    entered = await client.post('/game/action', headers=host, json=entry_command)
    assert entered.status_code == 200 and entered.json().get('combat_triggered'), entered.text
    encounter_dm.assert_awaited_once()
    await db_session.refresh(session)
    combat = await db_session.scalar(select(CombatState).where(CombatState.session_id == session.id))
    assert combat.round_number == 1 and world_tick(session) == 0
    assert {actor.id: combat.entity_positions[actor.id]['z'] for actor in (first, second)} == {
        first.id: heights[0], second.id: heights[1]}
    assert len(rolls) == 10 and not any(queues.values())

    if mode == 'human-choice':
        guest = User(id=str(uuid4()), username=f'c181_{uuid4().hex[:12]}', password_hash='unused')
        db_session.add(guest)
        await db_session.flush()
        first.user_id, first.is_player = guest.id, True
        session.is_multiplayer, session.host_user_id = True, session.user_id
        db_session.add_all([
            SessionMember(session_id=session.id, user_id=session.user_id, character_id=caster.id, role='host'),
            SessionMember(session_id=session.id, user_id=guest.id, character_id=first.id, role='player'),
        ])
        set_character_control(session, first, user_id=guest.id)
        owner = {'Authorization': f'Bearer {create_token(guest.id, guest.username)}'}
        queues[20].extend([1, 20])
        await db_session.commit()

    decision = AsyncMock(return_value={'action_type': 'dodge', 'action_name': 'Dodge',
        'reason': 'Recorded offline turn advance', '_planned': True})
    monkeypatch.setattr(ai_combat_agent, 'get_ai_decision', decision)
    monkeypatch.setattr(ai_combat_agent, 'calc_difficulty', lambda _: 'normal')
    battle = ExpiringDescent(mode, session, combat, caster, first, second, host, owner, cast_id, original,
        list(rolls), queues, rolls, decision)
    for label, response, payload in (
        ('exploration-fall', triggered, origin), ('original-feather-fall', paid, spell_choice),
        ('combat-enter', entered, entry_command),
    ):
        body = response.json()
        check_public(body)
        battle.capture(label, body, status=response.status_code, request=payload)
    return battle


async def current_turn(db, battle):
    await refresh(db, battle)
    active = battle.combat.turn_order[battle.combat.current_turn_index]['character_id']
    character = next((actor for actor in battle.actors if actor.id == active), None)
    ai = character is None or is_ai_controlled(battle.session, character)
    endpoint = '/ai-turn' if ai else '/end-turn'
    payload = {'combat_id': battle.combat.id, 'expected_turn_token': turn_token(battle.combat)}
    if not ai:
        payload['request_id'] = str(uuid4())
    headers = battle.owner if active == battle.first.id else battle.host
    return endpoint, payload, headers


def public_expiry_rows(body):
    hazard = body.get('turn_start_hazard') or {}
    return hazard.get('feather_fall_expiration_results') or []


@pytest.mark.parametrize('carried_fall', ['human-choice', 'ai-expiry', 'safe-landings'], indirect=True)
async def test_authoritative_battle_round_resolves_saved_fall_after_expiry(client, db_session, carried_fall):
    b = carried_fall
    count = len(b.combat.turn_order)
    assert count == 4
    deadline = None
    for index in range(10 * count):
        endpoint, payload, headers = await current_turn(db_session, b)
        response = await request(client, b, f'turn-{index + 1:02d}', b.url + endpoint, headers, payload)
        await refresh(db_session, b)
        if index == 10 * count - 1:
            deadline = (endpoint, payload, headers, response)
            break
        assert not response.get('reaction_prompt') and not public_expiry_rows(response)
        assert turn_token(b.combat) != payload['expected_turn_token']
        assert b.combat.round_number == 1 + (index + 1) // count
        assert world_tick(b.session) == (index + 1) // count
        assert b.first.hp_current == b.second.hp_current == 30
        assert b.caster.spell_slots == {'1st': 1} and b.rolls == b.original_rolls
        if (index + 1) % count == 0:
            for row in b.original['targets']:
                assert b.combat.entity_positions[row['target_id']]['z'] == max(0, row['origin']['z'] - 60 * world_tick(b.session))

    assert deadline is not None
    endpoint, payload, headers, response = deadline
    assert endpoint == ('/end-turn' if b.mode == 'human-choice' else '/ai-turn')
    assert b.combat.round_number == 11 and world_tick(b.session) == 10
    waiting_owner = None
    child = None
    deadline_state = await persisted(db_session, b)
    deadline_view = await request(client, b, 'owner-deadline-get', b.url, b.owner)
    b.capture('deadline-summary', {
        'round': b.combat.round_number, 'tick': world_tick(b.session), 'terminal_turn': turn_token(b.combat),
        'active_actor_id': b.combat.turn_order[b.combat.current_turn_index]['character_id'],
        'positions': b.combat.entity_positions, 'party_hp': [actor.hp_current for actor in b.group],
        'caster_slots': b.caster.spell_slots, 'dice': b.rolls,
        'party_conditions': [actor.conditions for actor in b.group],
    })
    if b.mode == 'human-choice':
        assert (b.first.hp_current, b.second.hp_current) == (24, 30), (
            'The first authored injury must apply before its CON choice and pause the second target', response)
        assert 'prone' in b.first.conditions and 'prone' not in b.second.conditions
        assert b.first.concentration == 'Protection from Evil and Good'
        assert b.first.class_resources['indomitable_remaining'] == 1
        assert b.combat.entity_positions[b.first.id]['z'] == 0
        assert b.combat.entity_positions[b.second.id]['z'] == 60
        assert b.combat.turn_order[b.combat.current_turn_index]['character_id'] == b.first.id
        waiting_owner = deadline_view['turn_states'][b.first.id]['pending_indomitable']
        assert waiting_owner['trigger'] == 'failed_saving_throw'
        assert waiting_owner['save_result']['ability'] == 'con' and waiting_owner['save_result']['dc'] == 10
        assert waiting_owner['save_result']['success'] is False
        assert b.rolls == b.original_rolls + [(20, 1)]
        observer = await request(client, b, 'observer-deadline-get', b.url, b.host)
        assert not observer['turn_states'][b.first.id].get('pending_indomitable')
        if b.host != b.owner and headers != b.owner:
            assert response.get('reaction_prompt') is None
        child = {'character_id': b.first.id, 'combat_id': b.combat.id,
            'pending_reaction_id': waiting_owner['pending_reaction_id'], 'reaction_type': 'indomitable'}
        denied = await client.post(b.url + '/reaction', headers=b.host, json=child)
        b.capture('wrong-operator', denied.json(), status=denied.status_code, request=child)
        assert denied.status_code == 403, denied.text
        await request(client, b, 'new-turn-blocked-by-saved-choice', b.url + '/end-turn', b.owner, {
            'combat_id': b.combat.id, 'expected_turn_token': turn_token(b.combat),
            'request_id': str(uuid4()),
        }, status=409)
        assert await request(client, b, 'exact-waiting-turn', b.url + endpoint, headers, payload) == response
        assert await persisted(db_session, b) == deadline_state
        child_result = await request(client, b, 'original-concentration-choice', b.url + '/reaction', b.owner, child)
        assert not child_result.get('reaction_prompt') and not child_result.get('pending_save')
        await refresh(db_session, b)
        assert b.first.concentration == 'Protection from Evil and Good'
        assert b.first.class_resources['indomitable_remaining'] == 0
        assert b.rolls == b.original_rolls + [(20, 1), (20, 20)]
    else:
        assert b.rolls == b.original_rolls and not response.get('reaction_prompt')

    terminal = await persisted(db_session, b)
    assert (b.first.hp_current, b.second.hp_current) == ((30, 30) if b.mode == 'safe-landings' else (24, 22))
    assert b.caster.spell_slots == {'1st': 1}
    assert b.combat.round_number == 11 and world_tick(b.session) == 10
    assert all(b.combat.entity_positions[actor.id]['z'] == 0 for actor in b.group)
    assert [('prone' in actor.conditions) for actor in b.group] == [b.mode != 'safe-landings'] * 2
    assert not any(b.queues.values())
    cast = b.session.game_state[KEY]['casts'][b.cast_id]
    assert cast['stamp'] == b.original['stamp']
    for original, final in zip(b.original['targets'], cast['targets'], strict=True):
        for key in ('target_id', 'origin', 'original_trap_resolution', 'cast_tick', 'deadline_tick'):
            assert final[key] == original[key]
        assert final['landed'] and not final['protected']

    previous_decisions = b.decision.await_count
    if b.mode == 'safe-landings':
        # Ordinary AI Dodge has no durable command receipt without an expiry
        # result. Its stale turn token may not make a second clock transition.
        assert not public_expiry_rows(response)
        await request(client, b, 'unchanged-ai-replay', b.url + endpoint, headers, payload, status=409)
    else:
        final_turn = await request(client, b, 'exact-terminal-turn', b.url + endpoint, headers, payload)
        assert await request(client, b, 'repeat-terminal-turn', b.url + endpoint, headers, payload) == final_turn
        assert not final_turn.get('reaction_prompt') and not final_turn.get('pending_save')
        expired = public_expiry_rows(final_turn)
        assert [row['target_id'] for row in expired] == [actor.id for actor in b.group]
        assert [row['final_damage'] for row in expired] == [6, 8]
        for original, actual in zip(b.original['targets'], expired, strict=True):
            resolution = original['original_trap_resolution']
            assert actual['damage_roll'] == resolution['damage_roll']
            assert (actual.get('save') or actual.get('saving_throw')) == resolution['save']
    if child:
        recovered = await request(client, b, 'exact-child', b.url + '/reaction', b.owner, child)
        assert await request(client, b, 'repeat-child', b.url + '/reaction', b.owner, child) == recovered
    final_view = await request(client, b, 'final-get', b.url, b.owner)
    assert not any((state or {}).get('pending_indomitable') for state in final_view['turn_states'].values())
    assert await persisted(db_session, b) == terminal
    assert b.decision.await_count == previous_decisions
