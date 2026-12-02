"""Native Thunderwave receipts across a separate landing-triggered Laughter save."""
from unittest.mock import AsyncMock

import pytest

from services.ws_manager import ws_manager

from tests.integration.test_laughter_damage_save_choices import BARDIC
from tests.integration.test_laughter_fall_damage_choices import check_landing, choice, inspire, laughed
from tests.integration.test_laughter_single_spell_damage_choices import view
from tests.integration.test_thunderwave_feather_fall_174 import (
    assert_area_results, cast, persisted, thunder_ledge, upload_env,  # noqa: F401
)
from tests.integration.test_thunderwave_sequential_falls_245 import command, delegated_cast, fall_choice, fall_prompt, ready_cast


@pytest.mark.integration
@pytest.mark.parametrize('source,thunder_ledge', [
    ('direct', 'feather_fall'), ('confirmed', 'decline'), ('delegated', 'feather_fall'),
    ('protect', 'feather_fall'), ('ready', 'ready'),
], indirect=['thunder_ledge'])
async def test_thunderwave_keeps_paid_damage_and_later_targets(
        client, db_session, thunder_ledge, monkeypatch, combat_turn_intent, source):
    b = thunder_ledge
    caster = await laughed(client, db_session, b.session, b.combat, b.hero, b.victim, b.host, b.queues,
        monkeypatch, {'x': 1, 'y': 6, 'z': 20})
    b.queues[20].extend([6, 4])  # The thunder injury has its own Wisdom dice.
    if source != 'protect':
        b.queues[20].extend([12, 8])
        b.queues[6].clear()
        b.queues[6].extend([3, 4, 4])
    before = list(b.rolls)
    plan = ready_records = None
    if source == 'ready':
        path, request, opening, ready_records = await ready_cast(client, db_session, b, combat_turn_intent, movement_cost=2)
    elif source == 'delegated':
        path, request, opening, plan = await delegated_cast(client, db_session, b, monkeypatch)
    else:
        path, request, opening = await cast(client, b)
    assert opening['pending_movement'] and not opening.get('pending_after_damage')
    await persisted(db_session, b)
    assert b.victim.hp_current == 18 and 'incapacitated' in b.victim.conditions
    assert b.combat.entity_positions[b.victim.id] == {'x': 5, 'y': 5, 'z': 20}
    assert b.combat.entity_positions[b.enemies['later-guard']] == {'x': 5, 'y': 4, 'z': 20}
    assert b.rolls == before + [(20, 2), (20, 19), (20, 3), (8, 5), (8, 7), (20, 6), (20, 4)]
    paid_rolls = list(b.rolls)
    inspire(b.victim, caster)
    await db_session.commit()

    if source == 'direct':
        sent = AsyncMock()
        monkeypatch.setattr(ws_manager, 'send_to_user', sent)
        monkeypatch.setattr(ws_manager, 'online_users', AsyncMock(return_value=[b.hero.user_id, b.rescuer.user_id]))
    offer = await fall_prompt(client, b, b.victim.id)
    feather = fall_choice(b, offer, 'feather_fall' if source == 'protect' else 'decline')
    waiting = await command(client, b, '/reaction', b.guest, feather)
    if source == 'protect':
        assert not waiting.get('pending_after_damage') and not waiting.get('pending_movement')
        assert BARDIC not in (await view(client, b.session, b.host))['turn_states'][b.victim.id]
        assert b.rolls == paid_rolls
    else:
        flags = {key: waiting.get(key) for key in ('pending_after_damage', 'pending_movement', 'pending_save')}
        assert all(flags.values()), flags
        assert waiting.get('reaction_prompt') is None
        if source == 'direct':
            by_viewer = {user_id: payload for _, user_id, payload in (call.args for call in sent.await_args_list)
                if payload.get('pending_after_damage')}
            assert set(by_viewer) == {b.hero.user_id, b.rescuer.user_id}
            for user_id, payload in by_viewer.items():
                states = payload['combat']['turn_states']
                assert (BARDIC in states.get(b.victim.id, {})) == (user_id == b.hero.user_id)
                assert 'hazard_parent' not in str(payload)
        assert BARDIC not in (await view(client, b.session, b.guest))['turn_states'].get(b.victim.id, {})
        await check_landing(db_session, b.combat, b.victim, {'x': 5, 'y': 5, 'z': 0}, 11)
        assert b.combat.entity_positions[b.enemies['later-guard']] == {'x': 5, 'y': 4, 'z': 20}
        replay = await command(client, b, path, b.host, request)
        assert replay['pending_movement'] and replay['pending_after_damage']
        if ready_records:
            assert replay['movement_used'] == 2
            release = await command(client, b, '/reaction', b.host, ready_records[0])
            assert release['pending_movement'] and release['pending_after_damage']
        save, prompt = await choice(client, b.session, b.combat, b.host, b.victim, 'bardic_spell_save', BARDIC)
        assert prompt['applied_damage'] == 7
        not_owner = await client.post(b.url + '/reaction', headers=b.guest, json=save)
        assert not_owner.status_code == 403
        result = await command(client, b, '/reaction', b.host, save)
        assert not result.get('pending_movement') and not result.get('pending_after_damage')
        assert result['reaction_effect']['hazard']['condition_damage_save']['ended']
        assert result == await command(client, b, '/reaction', b.host, save)
        assert b.rolls == paid_rolls + [(6, 3), (6, 4), (20, 12), (20, 8), (6, 4)]
    state = await persisted(db_session, b)
    final = await command(client, b, path, b.host, request)
    assert final == await command(client, b, path, b.host, request)
    if ready_records:
        assert final['movement_used'] == 2 and not final['pending_movement']
        release, declaration, declared = ready_records
        released = await command(client, b, '/reaction', b.host, release)
        assert not released['pending_movement'] and not released.get('pending_after_damage')
        assert await command(client, b, '/ready-action', b.host, declaration) == declared
        area, = final['ready_action_results']
    else:
        area = final
    results = assert_area_results(b, area)
    push = results[b.victim.id]['forced_movement']
    if source == 'protect':
        assert 'incapacitated' in b.victim.conditions and b.victim.hp_current == 18
    else:
        hazard, = push['hazards']
        assert hazard['final_damage'] == 7 and hazard['condition_damage_save']['ended']
        assert 'incapacitated' not in b.victim.conditions and 'prone' in b.victim.conditions
    prior = await command(client, b, '/reaction', b.guest, feather)
    assert not prior.get('pending_movement') and not prior.get('pending_after_damage')
    assert b.combat.entity_positions[b.enemies['later-guard']] == {'x': 7, 'y': 3, 'z': 20}
    assert b.hero.spell_slots == {'1st': 2} and b.rescuer.spell_slots == {'1st': 1 if source == 'protect' else 2}
    assert await persisted(db_session, b) == state and not any(b.queues.values())
    if plan:
        plan.assert_awaited_once()
