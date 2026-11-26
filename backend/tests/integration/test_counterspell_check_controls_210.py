"""Native condition and Magical Secrets comparisons for 2014 Counterspell."""
from uuid import uuid4

import pytest
from sqlalchemy import select

from models import GameLog
from services.dnd_rules import calc_derived
from services.magical_secrets_learning_service import sources
from services.spell_reference_service import SpellReferenceIndex
from tests.integration.test_authoritative_combat_spells import spell_battle  # noqa: F401
from tests.integration.test_counterspell_check_210 import play_counter
from tests.integration.test_instant_counterspell import counter_battle  # noqa: F401
from tests.integration.test_long_casting_counterspell import choice, setup as long_cast_battle
from tests.integration.test_long_casting_player import body as long_cast_body, view
from tests.integration.test_fighter_advanced_endpoints import fighter_battle  # noqa: F401
from tests.integration.test_magical_secrets_players import bard
from tests.integration.test_ready_enemy_weapon_shield_counters_189 import capture, request
from tests.integration.test_third_caster_endpoints import _prepare_battle, created_knight  # noqa: F401
from tests.integration.test_weapon_shield_counterspell_186 import recorded_dice  # noqa: F401


pytestmark = pytest.mark.integration


@pytest.mark.parametrize('poisoned', [False, True], ids=['healthy', 'poisoned'])
async def test_native_counterspell_respects_poisoned_ability_check(
        client, db_session, counter_battle, recorded_dice, poisoned):
    _, caster, _, _, _ = counter_battle
    caster.char_class, caster.subclass, caster.level = 'Wizard', 'Evocation', 7
    caster.ability_scores = {**caster.ability_scores, 'int': 16}
    caster.derived = calc_derived('Wizard', 7, caster.ability_scores, 'Evocation')
    caster.conditions = ['poisoned'] if poisoned else []
    caster.condition_durations = {'poisoned': 2} if poisoned else {}
    label = 'poisoned-lower-slot' if poisoned else 'healthy-lower-slot'
    check, rolls, hp, damage = await play_counter(
        client, db_session, counter_battle, recorded_dice, label, 3, [12, 6] if poisoned else [12])
    assert (check['d20'], check['total'], check['success'], hp, damage) == (
        (6, 9, False, 100, 0) if poisoned else (12, 15, True, 88, 12))
    assert rolls == ([(20, 12), (20, 6)] if poisoned else [(20, 12), (4, 3)])


async def test_native_magical_secrets_counterspell_uses_jack_of_all_trades(
        client, db_session, created_knight, sample_session, sample_user, recorded_dice):
    caster, headers, _ = await bard(client, db_session, created_knight, choices={
        'lore_6': ['Counterspell', 'Magic Missile']})
    counter_id = SpellReferenceIndex().canonical('Counterspell')
    assert any(item['name'] == counter_id and item['ability'] == 'cha' for item in sources(caster))
    combat = await _prepare_battle(db_session, caster, sample_session, sample_user, False)
    caster.derived = calc_derived('Bard', 6, caster.ability_scores, 'Lore')
    assert caster.derived['proficiency_bonus'] == 3
    body = {'caster_id': caster.id, 'target_ids': ['target'], 'spell_name': 'Magic Missile', 'spell_level': 1,
            'combat_id': combat.id, 'expected_turn_token': f'1:0:{caster.id}', 'request_id': str(uuid4())}
    check, rolls, hp, damage = await play_counter(client, db_session,
        (sample_session, caster, combat, headers, body), recorded_dice, 'lore-bard-six-secret-counter', 3, [10])
    assert (check['d20'], check['total'], check['dc'], check['success'], hp, damage) == (10, 14, 14, True, 88, 12)
    assert rolls == [(20, 10), (4, 3)]


@pytest.mark.parametrize('poisoned', [False, True], ids=['healthy', 'poisoned'])
async def test_native_long_cast_counterspell_uses_the_same_ability_check(
        client, db_session, fighter_battle, recorded_dice, poisoned):
    session, caster, combat, headers = await long_cast_battle(
        db_session, fighter_battle, enemy_slots={'4th': 1})
    caster.subclass, caster.level = 'Abjuration', 10
    caster.ability_scores = {**caster.ability_scores, 'int': 16}
    caster.derived = calc_derived('Wizard', 10, caster.ability_scores, 'Abjuration')
    caster.conditions = ['poisoned'] if poisoned else []
    caster.condition_durations = {'poisoned': 2} if poisoned else {}
    await db_session.commit()
    label = 'long-cast-poisoned' if poisoned else 'long-cast-healthy'
    start_url = f'/game/sessions/{session.id}/casting/start'
    combat_url = f'/game/combat/{session.id}'
    start = long_cast_body(caster, await view(client, session, caster, headers),
        spell_name='5e_2014:spell:mending', target={'item_id': 'key-1', 'break_id': 'split'})
    rng, rolls = recorded_dice
    rng(d20=[7, 3] if poisoned else [7])
    entered = await request(client, f'{label}-start', start_url, headers, start)
    assert entered['awaiting_reaction'] and not rolls
    assert await request(client, f'{label}-start-waiting-replay', start_url, headers, start) == entered
    board = await request(client, f'{label}-board', combat_url, headers)
    ward = board['turn_states'][caster.id]['pending_spell_reaction']
    assert ward['caster_id'] == 'target' and ward['spell_level'] == 4
    answer = choice(caster, combat, ward, spell_slot_level=3)
    child = await request(client, f'{label}-counter', combat_url+'/reaction', headers, answer)
    assert not child['awaiting_reaction']
    replay = await request(client, f'{label}-root-terminal', start_url, headers, start)
    assert not replay['awaiting_reaction'] and replay['casting_id'] == entered['casting_id']
    assert await request(client, f'{label}-root-terminal-replay', start_url, headers, start) == replay
    assert await request(client, f'{label}-counter-replay', combat_url+'/reaction', headers, answer) == child
    await db_session.refresh(caster)
    await db_session.refresh(session)
    assert caster.spell_slots == {'3rd': 1, '4th': 1} and session.game_state['enemies'][0]['spell_slots'] == {'4th': 0}
    logs = (await db_session.scalars(select(GameLog).where(GameLog.session_id == session.id))).all()
    events, = [row.dice_result['events'] for row in logs
               if (row.dice_result or {}).get('type') == 'long_casting_counterspell']
    event, = [row for row in events if row['kind'] == 'resolved' and row['caster_id'] == caster.id]
    capture(f'{label}-facts', {'phase': child['phase'], 'check': event, 'dice': list(rolls)})
    phase, picked, total, expected_dice = (
        ('interrupted', 3, 10, [(20, 7), (20, 3)]) if poisoned else ('casting', 7, 14, [(20, 7)]))
    assert child['phase'] == replay['phase'] == phase
    assert (event['d20'], event['total'], event['dc'], event['feature_bonus']) == (picked, total, 14, 4)
    assert event['disadvantage_reasons'] == (['poisoned'] if poisoned else [])
    assert rolls == expected_dice
