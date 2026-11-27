"""Native trap Absorb retries preserve an already concentrated Web across real commit faults."""
from copy import deepcopy
import json
import os
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest

from api.game_routes import exploration_reactions
from models import Character
from services.concentration_identity_service import INSTANCE_KEY
from services.dnd_rules import calc_derived
from services.exploration_counter_context import budget
from services.exploration_reaction_service import pending_exploration_reaction
from services.gameplay_domain import read_gameplay_state
from services.langgraph_client import langgraph_client
from tests.integration.test_exploration_concentration_exit import web
from tests.integration.test_know_your_enemy import observer  # noqa: F401
from tests.integration.test_mending_targets import scene
from tests.integration.test_ready_enemy_weapon_shield_counters_189 import capture, request
from tests.integration.test_weapon_shield_counterspell_186 import recorded_dice  # noqa: F401
from tests.integration.test_world_banishment_absorb_164 import saved_state


@pytest.mark.integration
@pytest.mark.parametrize('after_commit', [False, True], ids=['rollback-after-flush', 'lost-ack-after-commit'])
async def test_absorbed_native_trap_preserves_web_and_exact_receipts_after_commit_fault(
        client, db_session, observer, monkeypatch, recorded_dice, after_commit):
    wizard, session, headers = observer
    mode = 'after-commit' if after_commit else 'after-flush'
    if directory := os.environ.get('C212_EVIDENCE_DIR'):
        monkeypatch.setenv('C189_EVIDENCE_DIR', directory)
    wizard.char_class, wizard.subclass, wizard.level = 'Wizard', None, 5
    wizard.ability_scores = {'str': 10, 'dex': 10, 'con': 14, 'int': 16, 'wis': 10, 'cha': 10}
    wizard.derived = {**calc_derived('Wizard', 5, wizard.ability_scores), 'hp_max': 30}
    wizard.hp_current, wizard.equipment, wizard.class_resources = 30, {}, {}
    wizard.known_spells = wizard.prepared_spells = ['Absorb Elements', 'Web']
    peer, concentration_id = await web(db_session, observer)
    wizard.spell_slots = {'1st': 2, '2nd': 1, '3rd': 1}
    scene(session, wizard, {wizard.id: {'x': 5, 'y': 5}, peer.id: {'x': 6, 'y': 5}})
    await db_session.commit()
    trap_id = str(uuid4())
    dm = AsyncMock(return_value={'success': True, 'result': json.dumps({
        'action_type': 'exploration', 'narrative': 'A flame jets from the stuck valve.',
        'needs_check': {'required': False}, 'state_delta': {'trap_triggers': [{'target_id': wizard.id,
            'trap': {'id': trap_id, 'name': 'Witnessed flame trap', 'save_ability': 'dex', 'save_dc': 15,
                     'half_on_save': False, 'damage_dice': '1d6', 'damage_type': 'fire'}}]},
        'player_choices': [{'text': 'Inspect the valve', 'kind': 'explore'}],
    })})
    monkeypatch.setattr(langgraph_client, 'call_dm_agent', dm)
    dice, rolls = recorded_dice
    dice(d20=[1, 16, 20] if after_commit else [1, 16, 20, 20], damage=[6])
    action = {'session_id': session.id, 'character_id': wizard.id, 'action_text': 'Inspect the valve.',
              'idempotency_key': str(uuid4())}
    url = f'/game/sessions/{session.id}/exploration-reaction'

    async def native(step, path, payload):
        return await request(client, f'{mode}-{step}', path, headers, payload)

    first = await native('actual-action', '/game/action', action)
    prompt = first['exploration_reaction_prompt']
    assert prompt['type'] == 'absorb_elements'
    pending_state = await saved_state(db_session, session, wizard)
    assert wizard.hp_current == 30 and wizard.concentration == 'Web'
    assert wizard.class_resources[INSTANCE_KEY]['id'] == concentration_id
    original_rolls = [(20, 1), (20, 16), (6, 6)]  # Restrained gives disadvantage on Dexterity saves.
    assert rolls == original_rolls
    choice = {'character_id': wizard.id, 'prompt_id': prompt['id'],
              'reaction_type': 'absorb_elements', 'spell_slot_level': 3}
    real_commit = exploration_reactions.commit_revisioned
    actor_id = wizard.id

    async def lose_ack_or_rollback(db, session_row, **kwargs):
        await db.flush()
        updated = await db.get(Character, actor_id)
        assert updated.hp_current == 27 and updated.spell_slots == {'1st': 2, '2nd': 1, '3rd': 0}
        assert updated.class_resources[INSTANCE_KEY]['id'] == concentration_id
        assert updated.class_resources['absorb_elements']['damage_dice'] == '3d6'
        assert actor_id in budget(session_row).used
        if after_commit:
            await real_commit(db, session_row, **kwargs)
        raise RuntimeError('injected trap response commit fault')

    with monkeypatch.context() as patch:
        patch.setattr(exploration_reactions, 'commit_revisioned', lose_ack_or_rollback)
        with pytest.raises(RuntimeError, match='injected trap response commit fault'):
            await client.post(url, headers=headers, json=choice)
    after_fault = await saved_state(db_session, session, wizard)
    if after_commit:
        assert wizard.hp_current == 27 and wizard.spell_slots['3rd'] == 0
        assert not pending_exploration_reaction(session)
    else:
        assert after_fault == pending_state
        assert (await native('parent-waits-after-rollback', '/game/action', action)) == first
        assert await saved_state(db_session, session, wizard) == pending_state
    capture(f'{mode}-persisted-after-fault', {'hp': wizard.hp_current, 'slots': wizard.spell_slots,
        'prompt_id': (pending_exploration_reaction(session) or {}).get('id'), 'dice': list(rolls)})

    done = await native('retry-same-original-choice', url, choice)
    assert done['target_state']['hp_current'] == 27 and not done['exploration_reaction_prompt']
    check, = [row for row in done['dice_display'] if row.get('type') == 'concentration']
    assert check['damage_applied'] == 3 and check['dc'] == 10 and check['d20'] == 20 and not check['broke']
    terminal = await saved_state(db_session, session, wizard)
    await db_session.refresh(peer)
    assert wizard.concentration == 'Web' and wizard.class_resources[INSTANCE_KEY]['id'] == concentration_id
    assert 'restrained' in peer.conditions
    assert wizard.spell_slots == {'1st': 2, '2nd': 1, '3rd': 0}
    assert wizard.class_resources['absorb_elements']['damage_dice'] == '3d6'
    assert not read_gameplay_state(session).adjudication.exploration_consequences
    assert session.game_state['trap_states'][trap_id]['last_trigger']['damage'] == 3
    trap_save, = [row for row in done['dice_display'] if row.get('kind') == 'saving_throw']
    assert trap_save['raw'] == 1 and trap_save['other_roll'] == 16 and trap_save['disadvantage']
    expected_total_rolls = [*original_rolls, (20, 20)] + ([] if after_commit else [(20, 20)])
    assert rolls == expected_total_rolls
    for number in (1, 2):
        assert await native(f'replay-original-choice-{number}', url, choice) == done
    parents = [await native(f'replay-original-action-{number}', '/game/action', action) for number in (1, 2)]
    assert parents[0] == parents[1] and not parents[0]['exploration_reaction_prompt']
    assert await saved_state(db_session, session, wizard) == terminal and rolls == expected_total_rolls
    dm.assert_awaited_once()
    capture(f'{mode}-terminal', {'hp': 27, 'damage': 3, 'slot': wizard.spell_slots, 'rider': '3d6',
        'kept_concentration_id': concentration_id, 'check': check, 'dice': deepcopy(rolls),
        'committed_concentration_checks': 1, 'rolled_back_concentration_checks': int(not after_commit)})
