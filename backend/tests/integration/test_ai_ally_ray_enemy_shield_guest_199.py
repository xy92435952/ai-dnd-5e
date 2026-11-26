"""A guest's real Shield Counterspell can resume an allied AI cast."""
from copy import deepcopy
from datetime import datetime, timezone
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest

from api.auth import create_token
from models import SessionMember, User
from services.character_control_service import is_ai_controlled, set_character_control
from services.combat_banishment_service import begin_banishment, is_banished
from services.combat_death_save_service import turn_token
from services.dnd_rules import calc_derived
from tests.integration.test_authoritative_combat_spells import spell_battle  # noqa: F401
from tests.integration.test_c207_control_presence import engine  # noqa: F401
from tests.integration.test_enemy_spell_shield_counters_188 import enemy_row
from tests.integration.test_long_casting_counterspell import choice as counter_choice
from tests.integration.test_ready_enemy_weapon_shield_counters_189 import capture, request
from tests.integration.test_ready_missiles_mixed_shields_real_asgi_195 import peers
from tests.integration.test_ready_sequential_ray_shield_real_asgi_197 import owned_prompt
from tests.integration.test_spell_hit_shield import shield_battle  # noqa: F401
from tests.integration.test_weapon_shield_counterspell_186 import recorded_dice  # noqa: F401


@pytest.mark.integration
@pytest.mark.parametrize('defender_state', ['present', 'banished', 'defeated'],
                         ids=['guest-counterspell', 'secondary-defender-banished', 'secondary-defender-defeated'])
async def test_guest_owns_ally_ai_ray_shield_and_resumes_original_turn(
        client, app, engine, db_session, shield_battle, recorded_dice, monkeypatch, defender_state):
    session, caster, combat, headers, _, observer = shield_battle
    absent = defender_state != 'present'
    label = f'ai-ray-{defender_state}'
    caster.char_class, caster.subclass, caster.level = 'Wizard', None, 5
    caster.ability_scores = {**caster.ability_scores, 'int': 16}
    caster.derived = calc_derived('Wizard', 5, caster.ability_scores)
    caster.known_spells = caster.prepared_spells = ['Scorching Ray']
    caster.spell_slots, caster.equipment = {'2nd': 2}, {}
    observer.char_class, observer.level = 'Wizard', 5
    observer.derived = calc_derived('Wizard', 5, observer.ability_scores)
    observer.known_spells = observer.prepared_spells = ['Counterspell']
    observer.spell_slots, observer.equipment = {'3rd': 1}, {}
    host_id = caster.user_id
    guest = User(id=str(uuid4()), username=f'ai-ray-guest-{uuid4().hex[:8]}', password_hash='unused')
    db_session.add(guest)
    await db_session.flush()
    session.host_user_id, session.is_multiplayer = host_id, True
    observer.user_id, observer.is_player = guest.id, True
    set_character_control(session, observer, user_id=guest.id)
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    db_session.add_all([SessionMember(session_id=session.id, user_id=host_id,
        character_id=caster.id, role='host', last_seen_at=now),
        SessionMember(session_id=session.id, user_id=guest.id, character_id=observer.id,
            role='player', last_seen_at=now)])
    first = enemy_row('target', 'First Ray Target', shield=True)
    second = enemy_row('second-shield', 'Second Ray Shield Wizard', shield=True)
    session.game_state = {**session.game_state, 'enemies': [first, second]}
    combat.entity_positions = {caster.id: {'x': 5, 'y': 5}, observer.id: {'x': 18, 'y': 5},
        'target': {'x': 7, 'y': 5}, 'second-shield': {'x': 9, 'y': 8}}
    combat.turn_order = [*combat.turn_order,
        {'character_id': 'second-shield', 'name': second['name'], 'is_enemy': True}]
    await db_session.commit()
    assert not is_ai_controlled(session, caster)
    host_token, guest_token = headers['Authorization'].removeprefix('Bearer '), create_token(guest.id, guest.username)
    guest_headers = {'Authorization': f'Bearer {guest_token}'}
    url = f'/game/combat/{session.id}'
    split = ['target', 'second-shield', 'target']
    plan = AsyncMock(return_value={'action_type': 'spell', 'action_name': '灼热射线', 'spell_level': 2,
        'target_id': 'target', '_ray_targets': split, '_planned': True})
    monkeypatch.setattr('services.ai_combat_agent.get_ai_decision', plan)
    monkeypatch.setattr('api.combat.ai_turn_attack.narrate_batch', AsyncMock(return_value=['']))

    async with peers(app, engine, monkeypatch, session.id, [host_token, guest_token]) as (host, viewer):
        changed = await request(client, f'{label}-controller', f'/game/sessions/{session.id}/characters/{caster.id}/controller',
                                headers, {'kind': 'ai', 'policy': 'assist'})
        assert changed['controller']['kind'] == 'ai'
        rng, rolls = recorded_dice
        rng(d20=[14, 10, 14], damage=[2, 3, 1, 6] if absent else [2, 3, 4, 5, 1, 6])
        ai = {'combat_id': combat.id, 'expected_turn_token': turn_token(combat)}
        offsets = [len(host.messages), len(viewer.messages)]
        opened = await request(client, f'{label}-original-turn', url + '/ai-turn', headers, ai)
        assert opened['pending_counterspell'] and opened['pending_defense'] and opened['reaction_prompt'] is None
        own = owned_prompt(host, viewer, offsets, 'guest', f'{label}-actual-shield-asgi')
        assert own['caster_id'] == 'second-shield' and own['reactor_character_id'] == observer.id
        assert {item['type'] for item in own['options']} == {'counterspell'}
        board = await request(client, f'{label}-guest-reload', url, guest_headers)
        assert 'ai_spell_continuation' not in str(board)
        assert board['turn_states'][observer.id]['pending_spell_reaction']['pending_reaction_id'] == own['pending_reaction_id']
        assert await request(client, f'{label}-paused-exact-ai', url + '/ai-turn', headers, ai) == opened
        await request(client, f'{label}-guest-cannot-drive-ai', url + '/ai-turn', guest_headers, ai, status=403)
        for entity in (session, combat, caster):
            await db_session.refresh(entity)
        assert caster.spell_slots == {'2nd': 1} and combat.current_turn_index == 0
        assert {row['id']: row['hp_current'] for row in session.game_state['enemies']} == {'target': 95, 'second-shield': 100}
        assert rolls == [(20, 14), (6, 2), (6, 3), (20, 10)]
        if defender_state == 'banished':
            # Restore an already-paid concentration effect through the real lifecycle.
            caster.concentration = 'Banishment'
            await begin_banishment(db_session, session=session, combat=combat, caster_id=caster.id,
                target_ids=['second-shield'], spell_level=4, cast_id='saved-away-ai-ray-199')
            await db_session.commit()
            assert 'second-shield' not in combat.entity_positions and is_banished(session.game_state['enemies'][1])
        elif defender_state == 'defeated':
            roster = deepcopy(session.game_state['enemies'])
            roster[1].update(hp_current=0, conditions=['dead'])
            session.game_state = {**session.game_state, 'enemies': roster}
            await db_session.commit()
        response = counter_choice(observer, combat, own, 'decline' if absent else 'counterspell',
            **({} if absent else {'spell_slot_level': 3}))
        await request(client, f'{label}-host-forbidden', url + '/reaction', headers, response, status=403)
        child = await request(client, f'{label}-owned-choice', url + '/reaction', guest_headers, response)
        assert not child.get('pending_counterspell') and not child.get('pending_defense')
        final = await request(client, f'{label}-canonical-terminal-ai', url + '/ai-turn', headers, ai)
        assert not final.get('pending_counterspell') and final['next_turn_index'] == 1
        dice = final['dice_result']['dice']
        assert [ray['target_id'] for ray in dice['rays']] == split
        assert [ray['attack_roll']['d20'] for ray in dice['rays']] == [14, 10, 14]
        assert [ray['damage'] for ray in dice['rays']] == [5, 0 if absent else 9, 7]
        effect, = dice['enemy_shields']
        assert effect['caster_id'] == 'second-shield' and effect['ray_index'] == 2
        assert effect['counterspelled'] is not absent and effect['cancelled'] is absent
        if absent:
            assert dice['rays'][1]['dice_detail']['cancelled']
        assert await request(client, f'{label}-exact-terminal-ai', url + '/ai-turn', headers, ai) == final
        assert await request(client, f'{label}-exact-child', url + '/reaction', guest_headers, response) == child
        for entity in (session, combat, caster, observer):
            await db_session.refresh(entity)
        final_defender_hp = {'present': 91, 'banished': 100, 'defeated': 0}[defender_state]
        assert {row['id']: row['hp_current'] for row in session.game_state['enemies']} == {
            'target': 88, 'second-shield': final_defender_hp}
        assert caster.spell_slots == {'2nd': 1} and observer.spell_slots == {'3rd': int(absent)}
        assert session.game_state['enemies'][1]['spell_slots'] == {'1st': 0}
        extra = [] if absent else [(6, 4), (6, 5)]
        assert rolls == [(20, 14), (6, 2), (6, 3), (20, 10), *extra, (20, 14), (6, 1), (6, 6)]
        assert plan.await_count == 1
        capture(f'{label}-full-actual-asgi', {'host': host.messages, 'guest': viewer.messages})
