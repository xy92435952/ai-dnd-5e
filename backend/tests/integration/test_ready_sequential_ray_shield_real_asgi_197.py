"""Actual host and guest receive their own sequential ray and Shield choices."""
from copy import deepcopy
from datetime import datetime, timezone
import json
from uuid import uuid4

import pytest

from api.auth import create_token
from models import SessionMember, User
from services.character_control_service import set_character_control
from services.combat_death_save_service import turn_token
from services.combat_movement_frame_service import movement_frame
from tests.integration.test_ai_enemy_movement import setup_enemy_move
from tests.integration.test_authoritative_combat_spells import spell_battle  # noqa: F401
from tests.integration.test_c207_control_presence import engine  # noqa: F401
from tests.integration.test_long_casting_counterspell import choice as counter_choice
from tests.integration.test_ray_target_choice import choice as pick_ray
from tests.integration.test_ready_enemy_weapon_shield_counters_189 import capture, request
from tests.integration.test_ready_missiles_mixed_shields_real_asgi_195 import peers
from tests.integration.test_ready_scorching_ray_enemy_shield_counter_receipts_196 import prepare_ray_battle
from tests.integration.test_ready_trigger_choice import choice as ready_choice
from tests.integration.test_spell_hit_shield import shield_battle  # noqa: F401
from tests.integration.test_weapon_shield_counterspell_186 import recorded_dice  # noqa: F401


def owned_prompt(host, guest, offsets, actual_owner, label):
    transcripts = {role: deepcopy(peer.messages[offset:]) for role, peer, offset
        in zip(('host', 'guest'), (host, guest), offsets)}
    capture(label, transcripts)
    updates = {role: [body for item in messages if item['type'] == 'websocket.send'
        and (body := json.loads(item['text'])).get('type') == 'combat_update']
        for role, messages in transcripts.items()}
    assert all(updates.values()), transcripts
    own = updates[actual_owner][-1]
    other = updates['guest' if actual_owner == 'host' else 'host'][-1]
    assert own['event_id'] == other['event_id'] and own['combat_revision'] == other['combat_revision']
    prompt = own['reaction_prompt']
    assert prompt and other['reaction_prompt'] is None, transcripts
    assert prompt['pending_reaction_id'] not in json.dumps(other)
    assert all(f'"{key}"' not in json.dumps(own)
        for key in ('movement_receipts', 'ray_sequence', 'pending_ready_spell_hit'))
    return prompt


@pytest.mark.integration
async def test_sequential_ready_shield_restores_guest_third_choice_over_asgi(
        client, app, engine, db_session, shield_battle, combat_turn_intent, recorded_dice, monkeypatch):
    session, caster, combat, headers, _, observer = shield_battle
    url, _, planner = await setup_enemy_move(client, db_session, shield_battle, combat_turn_intent,
                                             monkeypatch, 'dash', ready=False)
    await prepare_ray_battle(db_session, shield_battle, adjacent=False, can_counter=True, shield_slots=1)
    host_id = caster.user_id
    guest = User(id=str(uuid4()), username=f'guest-ray-197-{uuid4().hex[:8]}', password_hash='unused')
    db_session.add(guest)
    await db_session.flush()
    session.host_user_id, session.is_multiplayer = host_id, True
    caster.user_id, caster.is_player = guest.id, True
    set_character_control(session, caster, user_id=guest.id)
    set_character_control(session, observer, user_id=host_id)
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    db_session.add_all([SessionMember(session_id=session.id, user_id=host_id,
        character_id=observer.id, role='host', last_seen_at=now),
        SessionMember(session_id=session.id, user_id=guest.id, character_id=caster.id, role='player', last_seen_at=now)])
    enemies = deepcopy(session.game_state['enemies'])
    enemy = enemies[1]
    enemy.update(name='Second Shield wizard', char_class='Wizard', level=5, equipment={}, class_resources={},
        conditions=[], ability_scores=deepcopy(enemies[0]['ability_scores']), known_spells=['Shield'],
        prepared_spells=['Shield'], spell_slots={'1st': 1}, derived={'ac': 15, 'hp_max': 100})
    session.game_state = {**session.game_state, 'enemies': enemies}
    combat.turn_order = [*combat.turn_order, {'character_id': 'backup', 'name': enemy['name'], 'is_enemy': True}]
    combat.entity_positions = {**combat.entity_positions, 'backup': {'x': 9, 'y': 8}}
    await db_session.commit()
    host_token, guest_token = headers['Authorization'].removeprefix('Bearer '), create_token(guest.id, guest.username)
    guest_headers = {'Authorization': f'Bearer {guest_token}'}
    async with peers(app, engine, monkeypatch, session.id, [host_token, guest_token]) as (host, viewer):
        rng, rolls = recorded_dice
        rng(d20=[14, 10], damage=[2, 3])
        ready = await combat_turn_intent(session.id, {'entity_id': caster.id, 'action_type': 'spell',
            'target_id': 'target', 'trigger': 'target_moves', 'spell_name': 'Scorching Ray', 'spell_level': 2,
            'ray_targeting': 'sequential'})
        await request(client, 'guest-ray-declare', url + '/ready-action', guest_headers, ready)
        for turn, acting in [(1, guest_headers), (2, headers)]:
            ended = await request(client, f'guest-ray-end-{turn}', url + '/end-turn', acting,
                                  await combat_turn_intent(session.id))
            assert ended['next_turn_index'] == turn
        await db_session.refresh(combat)
        ai = {'combat_id': combat.id, 'expected_turn_token': turn_token(combat)}
        opening = await request(client, 'guest-ray-original-ai', url + '/ai-turn', headers, ai)
        assert opening['pending_movement'] and opening['reaction_prompt'] is None
        board = await request(client, 'guest-ray-first-board', url, guest_headers)
        trigger = board['turn_states'][caster.id]['pending_ready_trigger']
        release = ready_choice(caster, combat, trigger, 'ready_spell')
        first = await request(client, 'guest-ray-release', url + '/reaction', guest_headers, release)
        assert first['reaction_prompt']['trigger'] == 'ray_target_choice'
        choose = pick_ray(caster, combat, first['reaction_prompt'], 'ray_target', 'backup')
        offsets = [len(host.messages), len(viewer.messages)]
        shield = await request(client, 'guest-ray-pick-backup', url + '/reaction', guest_headers, choose)
        assert shield['pending_counterspell'] and shield['pending_movement'] and shield['reaction_prompt'] is None
        host_prompt = owned_prompt(host, viewer, offsets, 'host', 'guest-ray-host-shield-asgi')
        assert host_prompt['caster_id'] == 'backup' and host_prompt['reactor_character_id'] == observer.id
        decline = counter_choice(observer, combat, host_prompt, 'decline')
        await request(client, 'guest-ray-cannot-counter', url + '/reaction', guest_headers, decline, status=403)
        offsets = [len(host.messages), len(viewer.messages)]
        waiting = await request(client, 'guest-ray-host-decline', url + '/reaction', headers, decline)
        assert waiting['pending_movement'] and not waiting['pending_counterspell'] and waiting['reaction_prompt'] is None
        third = owned_prompt(host, viewer, offsets, 'guest', 'guest-ray-third-choice-asgi')
        assert third['reactor_character_id'] == caster.id and third['ray_progress'] == {'current': 3, 'total': 3}
        assert third['trigger'] == 'ray_target_choice'
        assert [(ray['target_id'], ray['damage']) for ray in third['ray_results']] == [('target', 5), ('backup', 0)]
        assert rolls == [(20, 14), (6, 2), (6, 3), (20, 10)]
        stop = pick_ray(caster, combat, third, 'decline')
        await request(client, 'guest-ray-host-cannot-stop', url + '/reaction', headers, stop, status=403)
        end = await request(client, 'guest-ray-stop-third', url + '/reaction', guest_headers, stop)
        assert not end['pending_movement']
        final = await request(client, 'guest-ray-final-ai', url + '/ai-turn', headers, ai)
        assert await request(client, 'guest-ray-exact-final-ai', url + '/ai-turn', headers, ai) == final
        result, = final['ready_action_results']
        effect, = result['dice_detail']['enemy_shields']
        assert effect['caster_id'] == 'backup' and effect['ray_index'] == 2 and effect['hit_blocked']
        assert final['entity_positions']['target'] == {'x': 6, 'y': 5}
        await db_session.refresh(session)
        await db_session.refresh(combat)
        assert not movement_frame(combat, 'target', 0)
        assert {row['id']: row['hp_current'] for row in session.game_state['enemies']} == {'target': 95, 'backup': 100}
        assert rolls == [(20, 14), (6, 2), (6, 3), (20, 10)] and planner.await_count == 1
        capture('guest-ray-all-actual-asgi', {'host': host.messages, 'guest': viewer.messages})
