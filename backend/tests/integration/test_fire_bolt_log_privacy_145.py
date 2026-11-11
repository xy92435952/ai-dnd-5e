"""Session history projects original Ready facts without exposing private frames."""
from copy import deepcopy

import pytest
from sqlalchemy import select

from models import GameLog
from services.combat_death_save_service import turn_token
from tests.integration.test_authoritative_combat_spells import spell_battle  # noqa: F401
from tests.integration.test_fire_bolt_145 import NAME, configure, refresh, spy_dice

pytestmark = pytest.mark.integration


async def test_ready_session_history_hides_frames_without_mutating_saved_log(
        client, db_session, spell_battle, monkeypatch):
    session, caster, combat, headers, _ = spell_battle
    await configure(db_session, spell_battle)
    rolls = spy_dice(monkeypatch)
    declared = await client.post(f'/game/combat/{session.id}/ready-action', headers=headers, json={
        'entity_id': caster.id, 'action_type': 'spell', 'target_id': 'target',
        'trigger': 'target_moves', 'spell_name': NAME, 'spell_level': 0,
        'expected_turn_token': turn_token(combat)})
    assert declared.status_code == 200, declared.text
    await refresh(db_session, session, caster, combat)
    logs = list((await db_session.execute(select(GameLog).where(GameLog.session_id == session.id))).scalars())
    log = next(row for row in logs if (row.dice_result or {}).get('type') == 'ready_action_declared')
    saved = deepcopy(log.dice_result)
    ready = saved['ready_action']
    assert ready['single_spell_policy'] == 1
    assert ready['single_cast_snapshot']['spell']['fire_bolt_damage_snapshot']['damage_dice'] == '2d10'
    assert combat.turn_states[caster.id]['ready_action']['single_cast_snapshot'] == ready['single_cast_snapshot']
    before = deepcopy((combat.turn_states, session.game_state, session.combat_revision, caster.spell_slots))
    previous = None
    for _ in range(2):
        response = await client.get(f'/game/sessions/{session.id}', headers=headers)
        assert response.status_code == 200, response.text
        public = next(entry for entry in response.json()['logs'] if entry['id'] == log.id)
        public_ready = public['dice_result']['ready_action']
        assert 'single_cast_snapshot' not in public_ready, public_ready
        assert 'single_spell_policy' not in public_ready, public_ready
        assert 'fire_bolt_damage_snapshot' not in response.text
        assert public_ready['spell_name'] == NAME and public_ready['target_id'] == 'target'
        assert public_ready['actor_id'] == caster.id and public_ready['condition_text'] == ready['condition_text']
        assert public['content'] == log.content and public['role'] == log.role
        if previous is not None:
            assert public == previous
        previous = public
    await refresh(db_session, session, caster, combat, log)
    assert log.dice_result == saved
    assert before == (combat.turn_states, session.game_state, session.combat_revision, caster.spell_slots)
    assert rolls.call_count == 0
