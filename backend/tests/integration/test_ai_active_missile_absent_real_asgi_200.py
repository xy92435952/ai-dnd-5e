"""A guest owns the paid Shield window even when the target departs."""
from datetime import datetime, timezone
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest

from api.auth import create_token
from models import SessionMember, User
from services.character_control_service import set_character_control
from services.combat_banishment_service import begin_banishment, is_banished
from services.combat_death_save_service import turn_token
from services.dnd_rules import calc_derived
from tests.integration.test_authoritative_combat_spells import spell_battle  # noqa: F401
from tests.integration.test_c207_control_presence import engine  # noqa: F401
from tests.integration.test_enemy_spell_shield_counters_188 import enemy_row
from tests.integration.test_long_casting_counterspell import choice as counter_choice
from tests.integration.test_ready_enemy_weapon_shield_counters_189 import capture, request
from tests.integration.test_ready_missiles_mixed_shields_real_asgi_195 import guest_prompt, peers
from tests.integration.test_spell_hit_shield import shield_battle  # noqa: F401
from tests.integration.test_weapon_shield_counterspell_186 import recorded_dice  # noqa: F401


@pytest.mark.integration
@pytest.mark.parametrize('split', [pytest.param(False, id='focus'), pytest.param(True, id='split')])
async def test_absent_defender_cancels_only_its_darts_after_paid_shield(
        client, app, engine, db_session, shield_battle, recorded_dice, monkeypatch, split):
    session, caster, combat, headers, _, observer = shield_battle
    label = f'absent-ai-missile-{split}'
    caster.char_class, caster.subclass, caster.level = 'Wizard', None, 5
    caster.ability_scores = {**caster.ability_scores, 'int': 16}
    caster.derived = calc_derived('Wizard', 5, caster.ability_scores)
    caster.known_spells = caster.prepared_spells = ['Magic Missile']
    caster.spell_slots, caster.equipment = {'1st': 2}, {}
    observer.char_class, observer.level = 'Wizard', 5
    observer.derived = calc_derived('Wizard', 5, observer.ability_scores)
    observer.known_spells = observer.prepared_spells = ['Counterspell']
    observer.spell_slots, observer.equipment = {'3rd': 1}, {}
    host_id = caster.user_id
    guest = User(id=str(uuid4()), username=f'missile-guest-{uuid4().hex[:8]}', password_hash='unused')
    db_session.add(guest)
    await db_session.flush()
    session.host_user_id, session.is_multiplayer = host_id, True
    observer.user_id, observer.is_player = guest.id, True
    set_character_control(session, observer, user_id=guest.id)
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    db_session.add_all([SessionMember(session_id=session.id, user_id=host_id, character_id=caster.id,
        role='host', last_seen_at=now), SessionMember(session_id=session.id, user_id=guest.id, character_id=observer.id,
        role='player', last_seen_at=now)])
    target = enemy_row('target', 'Paid Shield Wizard', shield=True)
    fallback = enemy_row('other', 'Other Missile Target', shield=False)
    session.game_state = {**session.game_state, 'enemies': [target, fallback]}
    combat.entity_positions = {caster.id: {'x': 5, 'y': 5}, observer.id: {'x': 18, 'y': 5},
        'target': {'x': 9, 'y': 8}, 'other': {'x': 8, 'y': 4}}
    combat.turn_order = [*combat.turn_order, {'character_id': 'other', 'name': fallback['name'], 'is_enemy': True}]
    await db_session.commit()

    url = f'/game/combat/{session.id}'
    handoff = await request(client, f'{label}-delegate', f'/game/sessions/{session.id}/characters/{caster.id}/controller',
        headers, {'kind': 'ai', 'policy': 'assist'})
    assert handoff['controller']['kind'] == 'ai'
    allocation = ['target', 'other' if split else 'target', 'target']
    plan = AsyncMock(return_value={'action_type': 'spell', 'action_name': '魔法飞弹', 'spell_level': 1,
        'target_id': 'target', **({'_missile_targets': allocation} if split else {}), '_planned': True})
    monkeypatch.setattr('services.ai_combat_agent.get_ai_decision', plan)
    monkeypatch.setattr('api.combat.ai_turn_attack.narrate_batch', AsyncMock(return_value=['']))
    rng, rolls = recorded_dice
    rng(d20=[], damage=[3] if split else [])
    original = {'combat_id': combat.id, 'expected_turn_token': turn_token(combat)}
    host_token = headers['Authorization'].removeprefix('Bearer ')
    guest_token = create_token(guest.id, guest.username)
    guest_headers = {'Authorization': f'Bearer {guest_token}'}
    async with peers(app, engine, monkeypatch, session.id, [host_token, guest_token]) as (host, viewer):
        counts = [len(host.messages), len(viewer.messages)]
        opening = await request(client, f'{label}-ai', url + '/ai-turn', headers, original)
        assert opening['pending_counterspell'] and opening['pending_defense'] and not rolls
        assert opening['reaction_prompt'] is None
        own = guest_prompt(host, viewer, counts, f'{label}-asgi-window')
        assert own['caster_id'] == 'target' and own['reactor_character_id'] == observer.id
        board = await request(client, f'{label}-guest-reload', url, guest_headers)
        assert 'ai_spell_continuation' not in str(board) and 'missile_sequence' not in str(board)
        restored = board['turn_states'][observer.id]['pending_spell_reaction']
        assert restored['pending_reaction_id'] == own['pending_reaction_id']
        await request(client, f'{label}-guest-cannot-drive-ai', url + '/ai-turn', guest_headers, original, status=403)
        assert await request(client, f'{label}-waiting-replay', url + '/ai-turn', headers, original) == opening
        for entity in (session, combat, caster, observer):
            await db_session.refresh(entity)
        saved = combat.turn_states[caster.id]['ai_spell_continuation']['hit_resolution']
        assert saved['missile_sequence']['darts'] == allocation
        assert 'shared_damage' not in saved['missile_sequence']
        assert session.game_state['enemies'][0]['spell_slots'] == {'1st': 0}

        # Restore an already-paid concentration effect through the existing lifecycle.
        caster.concentration = 'Banishment'
        await begin_banishment(db_session, session=session, combat=combat, caster_id=caster.id,
            target_ids=['target'], spell_level=4, cast_id='saved-away-ai-missile-200')
        await db_session.commit()
        assert is_banished(session.game_state['enemies'][0]) and 'target' not in combat.entity_positions

        reaction = counter_choice(observer, combat, own, 'decline')
        await request(client, f'{label}-host-cannot-decline', url + '/reaction', headers, reaction, status=403)
        child = await request(client, f'{label}-decline', url + '/reaction', guest_headers, reaction)
        capture(f'{label}-asgi-transcripts', {'host': host.messages, 'guest': viewer.messages})
    terminal = await request(client, f'{label}-terminal', url + '/ai-turn', headers, original)
    assert not terminal.get('pending_counterspell') and not terminal.get('pending_defense')
    assert terminal['next_turn_index'] == 1 and not terminal.get('combat_over')
    dice = terminal['dice_result']['dice']
    assert not dice.get('spell_blocked')
    assert [dart['target_id'] for dart in dice['missiles']] == allocation
    assert [dart['damage'] for dart in dice['missiles']] == [0, 4 if split else 0, 0]
    assert [dart.get('cancelled', False) for dart in dice['missiles']] == [True, not split, True]
    cancelled = [dart for dart in dice['missiles'] if dart.get('cancelled')]
    assert all(dart['cancellation_reason'] == 'participant_absent' and not dart.get('blocked_by') for dart in cancelled)
    effect, = dice['enemy_shields']
    assert effect['spell_family'] == 'missile' and effect['caster_id'] == 'target'
    assert effect['cancelled'] and effect['cancelled_action'] == 'magic_missile'
    assert rolls == ([(4, 3)] if split else []) and plan.await_count == 1
    assert await request(client, f'{label}-terminal-replay', url + '/ai-turn', headers, original) == terminal
    assert await request(client, f'{label}-child-replay', url + '/reaction', guest_headers, reaction) == child
    for entity in (session, combat, caster, observer):
        await db_session.refresh(entity)
    assert [enemy['hp_current'] for enemy in session.game_state['enemies']] == [100, 96 if split else 100]
    assert session.game_state['enemies'][0]['spell_slots'] == {'1st': 0}
    assert caster.spell_slots == {'1st': 1} and observer.spell_slots == {'3rd': 1}
