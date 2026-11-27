"""Native active hits hold their original rolled injury during Absorb."""

import json
from datetime import datetime, timezone
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from sqlalchemy import select

from api.auth import create_token
from models import CombatState, Module, Session, SessionMember, User
from services.character_control_service import set_character_control
from services.combat_death_save_service import turn_token
from services.dnd_rules import calc_derived
from services.instant_counterspell_service import windows
from services.langgraph_client import langgraph_client
from tests.integration.test_authored_module_import import auth, upload, upload_env  # noqa: F401
from tests.integration.test_c207_control_presence import engine  # noqa: F401
from tests.integration.test_long_casting_counterspell import choice
from tests.integration.test_mending_targets import companion
from tests.integration.test_ready_enemy_weapon_shield_counters_189 import capture, request
from tests.integration.test_ready_missiles_mixed_shields_real_asgi_195 import peers
from tests.integration.test_weapon_shield_counterspell_186 import recorded_dice  # noqa: F401


@pytest.fixture
async def authentic_absorber(client, db_session, sample_user, sample_character, upload_env, recorded_dice, monkeypatch):
    caster = sample_character
    caster.char_class, caster.subclass, caster.level = 'Wizard', None, 5
    caster.ability_scores = {**caster.ability_scores, 'int': 16}
    caster.derived = calc_derived('Wizard', 5, caster.ability_scores)
    caster.hp_current, caster.conditions, caster.equipment, caster.class_resources = 30, [], {}, {}
    caster.cantrips = ['Fire Bolt']
    caster.known_spells = caster.prepared_spells = ['Scorching Ray']
    caster.spell_slots = {'2nd': 2}
    await db_session.commit()
    source_id = 'author-absorb-guardian'
    monster = {'id': source_id, 'name': 'Elemental guardian', 'hp': 100, 'ac': 10,
        'char_class': 'Wizard', 'ability_scores': {'int': 16},
        'known_spells': ['Absorb Elements'], 'prepared_spells': ['Absorb Elements'],
        'spell_slots': {'1st': 2}}
    package = {'format': 'ai-dnd-5e.module', 'schema_version': 1, 'ruleset_id': 'dnd5e-2014',
        'name': 'Guarded archive', 'content': {'setting': 'A guarded archive.',
            'plot_summary': 'An elemental guardian blocks access to the archive.',
            'scenes': [{'id': 'archive', 'name': 'Archive', 'description': 'A guardian bars the door.',
                'order': 0, 'combat_start': {'party': [{'x': 2, 'y': 5, 'z': 0}],
                    'enemies': {source_id: [{'x': 8, 'y': 5, 'z': 0}]}}}],
            'monsters': [monster]}}
    imported = await upload(client, sample_user, json.dumps(package).encode())
    assert imported.status_code == 200 and imported.json()['status'] == 'done', imported.text
    module = await db_session.get(Module, imported.json()['id'])
    host = auth(sample_user)
    created = await request(client, 'absorb-authored-session', '/game/sessions', host,
        {'module_id': module.id, 'player_character_id': caster.id, 'companion_ids': []})
    session = await db_session.get(Session, created['session_id'])
    start = AsyncMock(return_value={'success': True, 'result': json.dumps({
        'action_type': 'exploration', 'narrative': 'The guardian blocks the archive.',
        'player_choices': [], 'needs_check': {'required': False}, 'state_delta': {
            'combat_trigger': True, 'time_cost_minutes': 0, 'initial_enemies': [{'monster_id': source_id}]}})})
    monkeypatch.setattr(langgraph_client, 'call_dm_agent', start)
    queue_dice, rolls = recorded_dice
    queue_dice(d20=[18, 1], damage=[])
    entry = await request(client, 'absorb-authored-entry', '/game/action', host,
        {'session_id': session.id, 'character_id': caster.id, 'action_text': 'Approach the guardian.',
            'idempotency_key': str(uuid4())})
    assert entry['combat_triggered'] and rolls == [(20, 18), (20, 1)]
    start.assert_awaited_once()
    await db_session.refresh(session)
    await db_session.refresh(caster)
    combat = await db_session.scalar(select(CombatState).where(CombatState.session_id == session.id))
    enemy, = session.game_state['enemies']
    assert module.parsed_content['authored_schema_version'] == 1 and enemy['source_monster_id'] == source_id
    assert enemy['prepared_spells'] == ['Absorb Elements'] and enemy['spell_slots'] == {'1st': 2}

    guest = User(id=str(uuid4()), username=f'absorb-guest-{uuid4().hex[:8]}', password_hash='unused')
    db_session.add(guest)
    await db_session.flush()
    counter = await companion(db_session, session, caster)
    counter.user_id, counter.is_player, counter.name = guest.id, True, 'Visiting wizard'
    counter.char_class, counter.level = 'Wizard', 5
    counter.derived = calc_derived('Wizard', 5, counter.ability_scores)
    counter.known_spells = counter.prepared_spells = ['Counterspell']
    counter.spell_slots, counter.equipment, counter.conditions, counter.class_resources = {'3rd': 1}, {}, [], {}
    session.is_multiplayer, session.host_user_id = True, sample_user.id
    set_character_control(session, counter, user_id=guest.id)
    last_seen = datetime.now(timezone.utc).replace(tzinfo=None)
    db_session.add_all([
        SessionMember(session_id=session.id, user_id=sample_user.id, character_id=caster.id,
            role='host', last_seen_at=last_seen),
        SessionMember(session_id=session.id, user_id=guest.id, character_id=counter.id,
            role='player', last_seen_at=last_seen),
    ])
    combat.entity_positions = {**combat.entity_positions, counter.id: {'x': 15, 'y': 5}}
    combat.turn_order = [*combat.turn_order, {'character_id': counter.id, 'name': counter.name, 'is_player': True}]
    await db_session.commit()
    token = create_token(guest.id, guest.username)
    visitor = {'Authorization': f'Bearer {token}'}
    return session, combat, caster, counter, enemy['id'], host, visitor, queue_dice, rolls


@pytest.mark.integration
async def test_countering_npc_absorb_stays_private_to_actual_guest(
        client, app, engine, monkeypatch, db_session, authentic_absorber):
    session, combat, caster, counter, enemy_id, host, visitor, queue_dice, rolls = authentic_absorber
    queue_dice(d20=[10], damage=[3, 5])
    rolls.clear()
    url = f'/game/combat/{session.id}'
    proposal = {'caster_id': caster.id, 'target_ids': [enemy_id], 'spell_name': 'Fire Bolt', 'spell_level': 0,
              'combat_id': combat.id, 'expected_turn_token': turn_token(combat), 'request_id': str(uuid4())}
    await request(client, 'direct-attack-requires-spell-roll', url+'/spell', host, proposal, status=400)
    assert not rolls
    opening = await request(client, 'fire-bolt-authored-roll', url+'/spell-roll', host, proposal)
    confirm = {'pending_spell_id': opening['pending_spell_id']}
    tokens = [headers['Authorization'].removeprefix('Bearer ') for headers in (host, visitor)]
    async with peers(app, engine, monkeypatch, session.id, tokens) as sockets:
        offsets = [len(peer.messages) for peer in sockets]
        waiting = await request(client, 'authored-fire-bolt-confirm', url+'/spell-confirm', host, confirm)
        assert waiting['pending_counterspell'] and waiting['reaction_prompt'] is None
        assert rolls == [(20, 10), (10, 3), (10, 5)]
        for peer in sockets:
            await peer.ping()
        raw = [peer.messages[offset:] for peer, offset in zip(sockets, offsets)]
        capture('fire-bolt-actual-asgi-host-guest', raw)
        public, private = [
            [event for frame in stream if frame['type'] == 'websocket.send'
                and (event := json.loads(frame['text'])).get('type') == 'combat_update'][-1]
            for stream in raw]
        assert public['event_id'] == private['event_id'] and public['combat_revision'] == private['combat_revision']
        counter_prompt = private['reaction_prompt']
        assert counter_prompt['caster_id'] == enemy_id and counter_prompt['spell_level'] == 1
        assert counter_prompt['reactor_character_id'] == counter.id and counter_prompt['options'][0]['spell_slot_level'] == 3
        assert public['reaction_prompt'] is None and counter_prompt['pending_reaction_id'] not in json.dumps(public)
        assert 'enemy_absorb_effect' not in json.dumps(raw) and 'pending_snapshot' not in json.dumps(raw)
        await db_session.refresh(session)
        window, = windows(session).values()
        assert window.pending_snapshot['single_damage']['raw_damage'] == 8
        assert window.pending_snapshot['attack_roll']['d20'] == 10
        assert session.game_state['enemies'][0]['hp_current'] == 100
        assert session.game_state['enemies'][0]['spell_slots'] == {'1st': 1}
        assert await request(client, 'authored-fire-bolt-wait-replay', url+'/spell-confirm', host, confirm) == waiting
        decision = choice(counter, combat, counter_prompt, 'counterspell', spell_slot_level=3)
        await request(client, 'fire-bolt-unowned-counterspell', url+'/reaction', host, decision, status=403)
        final = await request(client, 'fire-bolt-use-guest-counterspell', url+'/reaction', visitor, decision)
        assert not final.get('pending_counterspell') and final['damage'] == 8
        assert final['reaction_effect']['counterspelled'] and final['reaction_effect']['damage_prevented'] == 0
        assert await request(client, 'fire-bolt-use-guest-counterspell-replay', url+'/reaction', visitor, decision) == final
    replay = await request(client, 'authored-fire-bolt-terminal-replay', url+'/spell-confirm', host, confirm)
    assert replay['damage'] == 8 and not replay.get('pending_counterspell')
    assert await request(client, 'authored-fire-bolt-terminal-exact', url+'/spell-confirm', host, confirm) == replay
    await db_session.refresh(session)
    await db_session.refresh(counter)
    assert not windows(session) and counter.spell_slots == {'3rd': 0}
    enemy, = session.game_state['enemies']
    assert enemy['hp_current'] == 92 and enemy['spell_slots'] == {'1st': 1}
    assert 'fire_resistance' not in enemy['conditions'] and rolls == [(20, 10), (10, 3), (10, 5)]


@pytest.mark.integration
async def test_active_ray_first_paid_fire_defense_persists_to_later_rays(
        client, db_session, authentic_absorber):
    session, combat, caster, counter, enemy_id, host, visitor, queue_dice, rolls = authentic_absorber
    queue_dice(d20=[10, 11, 12], damage=[2, 3, 3, 4, 4, 5])
    rolls.clear()
    url = f'/game/combat/{session.id}'
    req = {'caster_id': caster.id, 'target_ids': [enemy_id] * 3, 'spell_name': 'Scorching Ray',
        'spell_level': 2, 'ray_targeting': 'planned', 'combat_id': combat.id,
        'expected_turn_token': turn_token(combat), 'request_id': str(uuid4())}
    prepare = await request(client, 'ray-authored-prepare', url+'/spell-roll', host, req)
    confirm = {'pending_spell_id': prepare['pending_spell_id']}
    waiting = await request(client, 'ray-authored-confirm', url+'/spell-confirm', host, confirm)
    assert waiting['pending_counterspell'] and waiting['reaction_prompt'] is None
    assert rolls == [(20, 10), (6, 2), (6, 3)]
    await db_session.refresh(session)
    window, = windows(session).values()
    assert window.cast_state['ray_index'] == 1
    assert window.pending_snapshot['ray_damage']['raw_damage'] == 5 and window.pending_snapshot['ray_sequence']['results'] == []
    assert session.game_state['enemies'][0]['hp_current'] == 100
    board = await request(client, 'ray-guest-board', url, visitor)
    prompt = board['turn_states'][counter.id]['pending_spell_reaction']
    assert prompt['caster_id'] == enemy_id
    decline = choice(counter, combat, prompt, 'decline')
    final = await request(client, 'ray-guest-decline-counter', url+'/reaction', visitor, decline)
    dice = final['dice_result']['dice']
    assert [ray['attack_roll']['d20'] for ray in dice['rays']] == [10, 11, 12]
    assert [ray['damage'] for ray in dice['rays']] == [2, 3, 4]
    effect, = final['dice_result']['enemy_absorptions']
    assert effect['ray_index'] == 1 and effect['damage_prevented'] == 3 and not effect['counterspelled']
    await db_session.refresh(session)
    await db_session.refresh(caster)
    enemy, = session.game_state['enemies']
    assert enemy['hp_current'] == 91 and enemy['spell_slots'] == {'1st': 1}
    assert caster.spell_slots == {'2nd': 1} and 'fire_resistance' in enemy['conditions']
    assert rolls == [(20, 10), (6, 2), (6, 3), (20, 11), (6, 3), (6, 4), (20, 12), (6, 4), (6, 5)]
    assert await request(client, 'ray-guest-decline-replay', url+'/reaction', visitor, decline) == final
    first = await request(client, 'ray-authored-confirm-terminal', url+'/spell-confirm', host, confirm)
    assert first == await request(client, 'ray-authored-confirm-exact', url+'/spell-confirm', host, confirm)
    assert [ray['damage'] for ray in first['dice_result']['dice']['rays']] == [2, 3, 4]
