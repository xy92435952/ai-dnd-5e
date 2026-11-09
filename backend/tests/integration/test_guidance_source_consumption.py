"""Dispel consumes one saved Guidance instance through real paid commands."""
from copy import deepcopy
from unittest.mock import Mock

import pytest

from services.combat_concentration_effect_service import _source_map
from services.combat_spell_effect_service import _apply_condition_to_character, _apply_condition_to_enemy
from tests.integration.test_dispel_magic import setup
from tests.integration.test_fighter_advanced_endpoints import fighter_battle  # noqa: F401

pytestmark = pytest.mark.integration


@pytest.mark.parametrize('mode', ['ordinary', 'confirm', 'before_commit', 'after_commit'])
async def test_dispel_consumes_only_effective_guidance_and_replays_original_checks(
        client, db_session, fighter_battle, monkeypatch, mode):
    from api.combat import spell_rolls
    session, hero, combat, headers = fighter_battle
    url, body, _ = await setup(db_session, fighter_battle, monkeypatch)
    # Saved source fixtures, not a claim that three actors cast within one turn.
    _apply_condition_to_character(hero, 'guided', 8, caster_id='older-guide', spell_name='Guidance',
        spell_level=0, is_concentration=True)
    _apply_condition_to_character(hero, 'guided', 6, caster_id='current-guide', spell_name='Guidance',
        spell_level=0, is_concentration=True)
    state = deepcopy(session.game_state)
    _apply_condition_to_enemy(state['enemies'][0], 'frightened', 10,
        caster_id='fear-caster', spell_name='Fear', spell_level=5, is_concentration=True)
    session.game_state = state
    await db_session.commit()
    original_sources = deepcopy(_source_map(hero))
    older_id = original_sources['guided'][0]['condition_instance_id']
    roller = Mock(side_effect=lambda notation: {'rolls': [20 if notation == '1d20' else 4],
        'total': 20 if notation == '1d20' else 4, 'notation': notation})
    monkeypatch.setattr('services.dnd_rules.roll_dice', roller)
    endpoint = '/spell'
    if mode != 'ordinary':
        proposal = await client.post(url+'/spell-roll', headers=headers, json=body)
        assert proposal.status_code == 200, proposal.text
        body, endpoint = {'pending_spell_id': proposal.json()['pending_spell_id']}, '/spell-confirm'
    if mode.endswith('_commit'):
        original_commit = spell_rolls.commit_revisioned

        async def fault(db, active_session, **kwargs):
            if mode == 'after_commit':
                await original_commit(db, active_session, **kwargs)
            raise RuntimeError('guidance response lost')

        monkeypatch.setattr(spell_rolls, 'commit_revisioned', fault)
        with pytest.raises(RuntimeError, match='guidance response lost'):
            await client.post(url+endpoint, headers=headers, json=body)
        monkeypatch.setattr(spell_rolls, 'commit_revisioned', original_commit)
        await db_session.refresh(hero)
        if mode == 'before_commit':
            assert _source_map(hero) == original_sources
            assert hero.spell_slots['3rd'] == 3
        else:
            assert [row['condition_instance_id'] for row in _source_map(hero)['guided']] == [older_id]
            assert hero.spell_slots['3rd'] == 2

    response = await client.post(url+endpoint, headers=headers, json=body)
    assert response.status_code == 200, response.text
    await db_session.refresh(hero)
    await db_session.refresh(session)
    await db_session.refresh(combat)
    assert [row['condition_instance_id'] for row in _source_map(hero)['guided']] == [older_id]
    assert hero.condition_durations['guided']['duration_rounds'] == 8
    assert hero.condition_durations['guided']['source_id'] == 'older-guide'
    assert 'guided' in hero.conditions and hero.spell_slots['3rd'] == 2
    multiplier = 2 if mode == 'before_commit' else 1
    assert [call.args[0] for call in roller.call_args_list].count('1d4') == multiplier
    assert [call.args[0] for call in roller.call_args_list].count('1d20') == 2 * multiplier
    assert 'blessed' not in session.game_state['enemies'][0]['conditions']
    assert 'frightened' not in session.game_state['enemies'][0]['conditions']
    saved = deepcopy((hero.class_resources, hero.conditions, hero.condition_durations,
        hero.spell_slots, session.game_state, combat.turn_states, session.combat_revision))
    calls = roller.call_count
    repeated = await client.post(url+endpoint, headers=headers, json=body)
    snapshot = await client.get(url, headers=headers)
    assert repeated.status_code == snapshot.status_code == 200
    assert repeated.json() == response.json()
    for public in (response, repeated, snapshot):
        assert 'condition_instance_id' not in public.text
        assert 'condition_sources' not in public.text
    await db_session.refresh(hero)
    await db_session.refresh(session)
    await db_session.refresh(combat)
    assert saved == (hero.class_resources, hero.conditions, hero.condition_durations,
        hero.spell_slots, session.game_state, combat.turn_states, session.combat_revision)
    assert roller.call_count == calls
