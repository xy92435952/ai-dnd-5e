"""Two clients keep their actual opportunity, Shield, and follow-up choices."""
from copy import deepcopy
from datetime import datetime, timezone
from uuid import uuid4

import pytest

from api.auth import create_token
from models import SessionMember, User
from services.character_control_service import set_character_control
from services.combat_banishment_service import begin_banishment, is_banished
from services.dnd_rules import calc_derived
from tests.integration.test_authoritative_combat_spells import spell_battle  # noqa: F401
from tests.integration.test_c207_control_presence import engine  # noqa: F401
from tests.integration.test_long_casting_counterspell import choice as counter_choice
from tests.integration.test_opportunity_precision import choice, prepare
from tests.integration.test_ready_enemy_weapon_shield_counters_189 import capture, request
from tests.integration.test_ready_missiles_mixed_shields_real_asgi_195 import peers
from tests.integration.test_ready_sequential_ray_shield_real_asgi_197 import owned_prompt
from tests.integration.test_spell_hit_shield import shield_battle  # noqa: F401
from tests.integration.test_weapon_shield_counterspell_186 import recorded_dice  # noqa: F401


@pytest.mark.integration
@pytest.mark.parametrize('attacker_absent', [True, False], ids=['attacker-banished', 'guest-counterspell-host-trip'])
async def test_opportunity_shield_retains_the_original_reaction_owners(
        client, app, engine, db_session, shield_battle, combat_turn_intent, recorded_dice, monkeypatch, attacker_absent):
    session, actor, combat, headers, url, original, decision = await prepare(
        client, db_session, shield_battle, combat_turn_intent, monkeypatch, primary=True, level=5)
    observer = shield_battle[-1]
    observer.char_class, observer.level = 'Wizard', 5
    observer.derived = calc_derived('Wizard', 5, observer.ability_scores)
    observer.known_spells = observer.prepared_spells = ['Counterspell']
    observer.spell_slots, observer.equipment = {'3rd': 1}, {}
    actor.class_resources = {**actor.class_resources, 'maneuvers_known': ['trip']}
    guest = User(id=str(uuid4()), username=f'oa-guest-{uuid4().hex[:8]}', password_hash='unused')
    db_session.add(guest)
    await db_session.flush()
    session.host_user_id, session.is_multiplayer = actor.user_id, True
    observer.user_id, observer.is_player = guest.id, True
    set_character_control(session, observer, user_id=guest.id)
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    db_session.add_all([SessionMember(session_id=session.id, user_id=actor.user_id, character_id=actor.id,
        role='host', last_seen_at=now), SessionMember(session_id=session.id, user_id=guest.id,
        character_id=observer.id, role='player', last_seen_at=now)])
    enemies = deepcopy(session.game_state['enemies'])
    wizard = enemies[0]
    wizard.update(char_class='Wizard', level=5, equipment={}, class_resources={},
        known_spells=['Shield'], prepared_spells=['Shield'], spell_slots={'1st': 1})
    wizard['derived']['ac'] = 15
    session.game_state = {**session.game_state, 'enemies': enemies}
    await db_session.commit()

    label = 'ai-oa-absent' if attacker_absent else 'ai-oa-trip'
    original = {**original, 'combat_id': combat.id}
    dice, rolls = recorded_dice
    dice(d20=[10] if attacker_absent else [10, 2], damage=[3] if attacker_absent else [3, 3])
    host_token = headers['Authorization'].removeprefix('Bearer ')
    guest_token = create_token(guest.id, guest.username)
    guest_headers = {'Authorization': f'Bearer {guest_token}'}
    async with peers(app, engine, monkeypatch, session.id, [host_token, guest_token]) as (host, viewer):
        offsets = [len(host.messages), len(viewer.messages)]
        opened = await request(client, f'{label}-original-turn', url + '/ai-turn', headers, original)
        offer = owned_prompt(host, viewer, offsets, 'host', f'{label}-actual-original-asgi')
        assert offer['pending_reaction_id'] == opened['reaction_prompt']['pending_reaction_id']
        assert offer['trigger'] == 'opportunity_attack_offer' and not rolls

        accept = choice(actor, combat, offer, 'opportunity_attack')
        offsets = [len(host.messages), len(viewer.messages)]
        waiting = await request(client, f'{label}-accept', url + '/reaction', headers, accept)
        assert waiting['pending_counterspell'] and waiting['reaction_prompt'] is None
        shield = owned_prompt(host, viewer, offsets, 'guest', f'{label}-actual-shield-asgi')
        assert shield['caster_id'] == 'target' and shield['reactor_character_id'] == observer.id
        assert rolls == [(20, 10), (8, 3)]
        if attacker_absent:
            for entity in (session, combat, actor, observer):
                await db_session.refresh(entity)
            # Restore an already-paid concentration effect through the existing lifecycle.
            observer.concentration = 'Banishment'
            await begin_banishment(db_session, session=session, combat=combat, caster_id=observer.id,
                target_ids=[actor.id], spell_level=4, cast_id='saved-away-opportunity-201')
            await db_session.commit()
            assert is_banished(actor) and actor.id not in combat.entity_positions

        answer = counter_choice(observer, combat, shield, 'decline' if attacker_absent else 'counterspell',
            **({} if attacker_absent else {'spell_slot_level': 3}))
        await request(client, f'{label}-host-cannot-answer', url + '/reaction', headers, answer, status=403)
        offsets = [len(host.messages), len(viewer.messages)]
        defended = await request(client, f'{label}-guest-answer', url + '/reaction', guest_headers, answer)
        assert defended['pending_movement'] is not attacker_absent and not defended.get('pending_counterspell')
        assert defended['reaction_prompt'] is None and rolls == [(20, 10), (8, 3)]
        if attacker_absent:
            assert defended['reaction_effect']['cancelled']
            assert defended['reaction_effect']['cancellation_reason'] == 'participant_absent'
        else:
            trip = owned_prompt(host, viewer, offsets, 'host', f'{label}-actual-hit-asgi')
            assert trip['maneuver_stage'] == 'hit' and trip['attack_source'] == 'opportunity'
            assert [option['type'] for option in trip['options']] == ['trip_attack']
            await db_session.refresh(session)
            await db_session.refresh(combat)
            assert session.game_state['enemies'][0]['hp_current'] == 100
            assert combat.entity_positions['target'] == {'x': 7, 'y': 5}

            chosen = choice(actor, combat, trip, 'trip_attack')
            await request(client, f'{label}-guest-cannot-apply', url + '/reaction', guest_headers, chosen, status=403)
            settled = await request(client, f'{label}-apply', url + '/reaction', headers, chosen)
            assert not settled['pending_movement'] and not settled.get('pending_counterspell')
            assert await request(client, f'{label}-choice-replay', url + '/reaction', headers, chosen) == settled
        counter_replay = await request(client, f'{label}-guest-replay', url + '/reaction', guest_headers, answer)
        assert not counter_replay['pending_movement'] and counter_replay['reaction_prompt'] is None
        if attacker_absent:
            assert counter_replay == defended
        capture(f'{label}-full-asgi', {'host': host.messages, 'guest': viewer.messages})

    terminal = await request(client, f'{label}-terminal', url + '/ai-turn', headers, original)
    attack, = terminal['opportunity_attacks']
    assert attack['attack_result']['d20'] == 10 and attack['damage'] == (0 if attacker_absent else 9)
    assert attack['reaction_effect']['original_damage_roll']['rolls'] == [3]
    if attacker_absent:
        assert attack['cancelled'] and not attack.get('movement_stop')
        assert rolls == [(20, 10), (8, 3)]
    else:
        assert attack['maneuver_effect']['condition'] == 'prone' and attack['reaction_effect']['counterspelled']
        assert rolls == [(20, 10), (8, 3), (20, 2), (8, 3)]
    assert decision.await_count == 1
    assert await request(client, f'{label}-original-turn-replay', url + '/ai-turn', headers, original) == terminal
    for entity in (session, combat, actor, observer):
        await db_session.refresh(entity)
    assert observer.spell_slots == {'3rd': int(attacker_absent)}
    assert actor.class_resources['superiority_dice_remaining'] == (3 if attacker_absent else 2)
    assert session.game_state['enemies'][0]['hp_current'] == (100 if attacker_absent else 91)
    assert session.game_state['enemies'][0]['spell_slots'] == {'1st': 0}
    assert combat.entity_positions['target'] == {'x': 6 if attacker_absent else 7, 'y': 5}
