"""Two websocket peers see the native readied Frost and Shield interruption."""
from copy import deepcopy
from datetime import datetime, timezone
from uuid import uuid4

import pytest

from api.auth import create_token
from models import SessionMember, User
from services.character_control_service import set_character_control
from services.combat_death_save_service import turn_token
from services.combat_ready_spell_hit_service import FRAME
from services.dnd_rules import calc_derived
from services.ray_of_frost_service import sources
from tests.integration.test_ai_enemy_movement import setup_enemy_move
from tests.integration.test_authoritative_combat_spells import spell_battle  # noqa: F401
from tests.integration.test_c207_control_presence import engine  # noqa: F401
from tests.integration.test_long_casting_counterspell import choice as counter_choice
from tests.integration.test_ready_enemy_weapon_shield_counters_189 import capture, request
from tests.integration.test_ready_missiles_mixed_shields_real_asgi_195 import peers
from tests.integration.test_ready_sequential_ray_shield_real_asgi_197 import owned_prompt
from tests.integration.test_ready_trigger_choice import choice as ready_choice
from tests.integration.test_spell_hit_shield import shield_battle  # noqa: F401
from tests.integration.test_weapon_shield_counterspell_186 import recorded_dice  # noqa: F401


@pytest.mark.integration
async def test_guest_counterspell_reopens_readied_frost_attack_damage_and_rider(
        client, app, engine, db_session, shield_battle, combat_turn_intent, recorded_dice, monkeypatch):
    session, caster, combat, host_headers, _, watcher = shield_battle
    url, _, planner = await setup_enemy_move(client, db_session, shield_battle, combat_turn_intent,
        monkeypatch, 'dash', ready=False)
    combat.current_turn_index = 0
    scores = {'str': 10, 'dex': 10, 'con': 12, 'int': 16, 'wis': 10, 'cha': 10}
    for wizard in (caster, watcher):
        wizard.char_class, wizard.subclass, wizard.level = 'Wizard', None, 5
        wizard.ability_scores, wizard.derived = deepcopy(scores), calc_derived('Wizard', 5, scores)
        wizard.class_resources, wizard.equipment = {}, {}
    caster.cantrips, caster.known_spells, caster.prepared_spells, caster.spell_slots = ['Ray of Frost'], [], [], {}
    watcher.cantrips, watcher.known_spells, watcher.prepared_spells = [], ['Counterspell'], ['Counterspell']
    watcher.spell_slots = {'3rd': 1}
    guest = User(id=str(uuid4()), username=f'frost-shield-{uuid4().hex[:8]}', password_hash='unused')
    db_session.add(guest)
    await db_session.flush()
    session.host_user_id, session.is_multiplayer = caster.user_id, True
    watcher.user_id, watcher.is_player = guest.id, True
    set_character_control(session, watcher, user_id=guest.id)
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    db_session.add_all([
        SessionMember(session_id=session.id, user_id=caster.user_id, character_id=caster.id, role='host',
                      last_seen_at=now),
        SessionMember(session_id=session.id, user_id=guest.id, character_id=watcher.id, role='player',
                      last_seen_at=now),
    ])
    enemies = deepcopy(session.game_state['enemies'])
    enemy = enemies[0]
    enemy_id = enemy['id']
    enemy.update(name='Moving Shield Wizard', char_class='Wizard', level=5, size='Medium',
        ability_scores=scores, equipment={}, class_resources={}, conditions=[], condition_durations={},
        known_spells=['Shield'], prepared_spells=['Shield'], spell_slots={'1st': 1}, concentration=None)
    enemy['derived']['ac'] = 15
    session.game_state = {**session.game_state, 'enemies': enemies}
    combat.entity_positions = {**combat.entity_positions, watcher.id: {'x': 18, 'y': 5}}
    combat.grid_data = {}
    await db_session.commit()

    config, dice = recorded_dice
    config(d20=[10], damage=[3, 4])
    declaration = await combat_turn_intent(session.id, {'entity_id': caster.id, 'action_type': 'spell',
        'target_id': enemy_id, 'trigger': 'target_moves', 'spell_name': 'Ray of Frost', 'spell_level': 0})
    declared = await request(client, 'frost-real-declaration', url+'/ready-action', host_headers, declaration)
    turned = await request(client, 'frost-host-end', url+'/end-turn', host_headers, await combat_turn_intent(session.id))
    assert turned['next_turn_index'] == 1
    host_token = host_headers['Authorization'].removeprefix('Bearer ')
    guest_token = create_token(guest.id, guest.username)
    guest_headers = {'Authorization': f'Bearer {guest_token}'}
    turned = await request(client, 'frost-guest-end', url+'/end-turn', guest_headers, await combat_turn_intent(session.id))
    assert turned['next_turn_index'] == 2
    await db_session.refresh(combat)
    ai = {'combat_id': combat.id, 'expected_turn_token': turn_token(combat)}
    async with peers(app, engine, monkeypatch, session.id, [host_token, guest_token]) as (host, viewer):
        offsets = [len(host.messages), len(viewer.messages)]
        moved = await request(client, 'frost-native-dash', url+'/ai-turn', host_headers, ai)
        assert moved['pending_movement']
        readied = owned_prompt(host, viewer, offsets, 'host', 'frost-ready-host-asgi')
        assert readied['trigger'] == 'readied_spell' and readied['reactor_character_id'] == caster.id
        assert not dice
        ready = ready_choice(caster, combat, readied, 'ready_spell')
        offsets = [len(host.messages), len(viewer.messages)]
        awaiting = await request(client, 'frost-real-release', url+'/reaction', host_headers, ready)
        assert awaiting.get('pending_counterspell') and awaiting.get('pending_movement'), awaiting
        assert awaiting['reaction_prompt'] is None
        shield = owned_prompt(host, viewer, offsets, 'guest', 'frost-shield-guest-asgi')
        assert shield['trigger'] == 'spell_cast'
        assert shield['caster_id'] == enemy_id and shield['reactor_character_id'] == watcher.id
        await db_session.refresh(combat)
        await db_session.refresh(session)
        enemy = session.game_state['enemies'][0]
        assert combat.entity_positions[enemy_id] == {'x': 7, 'y': 5}
        pending = combat.turn_states[caster.id][FRAME]['context']['pending']
        assert pending['attack_roll']['d20'] == 10 and pending['attack_roll']['attack_total'] == 16
        assert pending['target_ids'] == [enemy_id] and pending['attack_roll']['hit']
        assert enemy['hp_current'] == 100 and enemy['spell_slots'] == {'1st': 0} and not sources(enemy)
        assert dice == [(20, 10)]

        response = counter_choice(watcher, combat, shield, 'counterspell')
        await request(client, 'frost-host-forbidden', url+'/reaction', host_headers, response, status=403)
        resolved = await request(client, 'frost-counterspell', url+'/reaction', guest_headers, response)
        assert resolved['reaction_effect']['counterspelled'] and not resolved.get('pending_movement')
        repeated = await request(client, 'frost-counterspell-exact-replay', url+'/reaction', guest_headers, response)
        assert repeated == resolved
        await request(client, 'frost-ready-final-replay', url+'/reaction', host_headers, ready)
        await db_session.refresh(session)
        await db_session.refresh(combat)
        slow, = sources(session.game_state['enemies'][0])
        assert slow['caster_id'] == caster.id
        assert resolved['target_state']['condition_durations']['ray_of_frost']['speed_reduction_ft'] == 10
        assert combat.current_turn_index == 2 and combat.entity_positions[enemy_id] == {'x': 6, 'y': 5}
        capture('frost-before-next-caster-turn', {'slow_source': slow, 'turn': turn_token(combat)})

        recovered = await request(client, 'frost-ai-final-replay', url+'/ai-turn', host_headers, ai)
        assert not recovered.get('pending_movement') and recovered['next_turn_index'] == 0
        assert recovered == await request(client, 'frost-ai-final-replay-again', url+'/ai-turn', host_headers, ai)
        assert await request(client, 'frost-declaration-replay', url+'/ready-action', host_headers, declaration) == declared

    for row in (session, caster, watcher, combat):
        await db_session.refresh(row)
    enemy = session.game_state['enemies'][0]
    assert enemy['hp_current'] == 93 and enemy['spell_slots'] == {'1st': 0}
    assert not sources(enemy) and 'ray_of_frost' not in enemy['conditions']
    assert turn_token(combat) == f'2:0:{caster.id}'
    assert combat.entity_positions[enemy_id] == {'x': 6, 'y': 5}
    assert watcher.spell_slots == {'3rd': 0} and caster.concentration is None
    assert dice == [(20, 10), (8, 3), (8, 4)] and planner.await_count == 1
    capture('frost-final-state', {'hp': enemy['hp_current'], 'slow_expired': True,
        'dice': dice, 'enemy_slots': enemy['spell_slots'], 'guest_slots': watcher.spell_slots})
