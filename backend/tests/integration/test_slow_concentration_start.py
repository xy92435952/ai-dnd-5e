"""A Slow-delayed concentration spell ends the caster's previous effect at declaration."""
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from services.combat_concentration_effect_service import track_concentration_condition
from services.combat_slow_spell_delay_service import DELAYED_SPELL
from services.dnd_rules import calc_derived
from services.long_casting_clock_service import world_tick
from services.concentration_identity_service import concentration_expiration_tick
from tests.integration.test_authoritative_combat_spells import spell_battle  # noqa: F401
from tests.integration.test_slow_ai_spell_delay import post, turn
from tests.integration.test_slow_turn_budget_380 import slowed_fighter  # noqa: F401

pytestmark = pytest.mark.integration


@pytest.mark.parametrize('slowed_fighter', ['knight'], indirect=True)
@pytest.mark.parametrize('mode', ['confirm', 'direct', 'countered', 'nonconcentration', 'retry'])
async def test_concentration_switches_on_declaring_a_slow_delayed_spell(
        client, db_session, slowed_fighter, combat_server_dice, monkeypatch, mode):
    session, caster, combat, headers, url, _ = slowed_fighter
    caster.char_class, caster.subclass = 'Wizard', None
    caster.derived = calc_derived('Wizard', caster.level, caster.ability_scores)
    caster.concentration = 'Bless'
    caster.equipment = {'gear': ['Component Pouch']}
    spell, level, slot = ('Magic Missile', 1, '1st') if mode == 'nonconcentration' else ('Slow', 3, '3rd')
    caster.prepared_spells = caster.known_spells = [spell]
    caster.spell_slots = {slot: 2}
    enemy = {**session.game_state['enemies'][0], 'conditions': ['blessed']}
    track_concentration_condition(enemy, 'blessed', caster_id=caster.id, spell_name='Bless',
        condition_preexisting=False)
    if mode == 'countered':
        enemy.update(known_spells=['Counterspell'], prepared_spells=['Counterspell'], spell_slots={'3rd': 1})
    session.game_state = {**session.game_state, 'enemies': [enemy]}
    await db_session.commit()
    monkeypatch.setattr('api.combat.spell_rolls.narrate_action', AsyncMock(return_value=None))
    monkeypatch.setattr('services.ai_combat_agent.get_ai_decision',
        AsyncMock(return_value={'action_type': 'end_turn', '_planned': True}))
    combat_server_dice(d20=[11, 20, 1], damage=[3])
    payload = {**turn(combat), 'caster_id': caster.id, 'request_id': str(uuid4()),
        'spell_name': spell, 'spell_level': level, 'target_id': enemy['id']}
    if spell == 'Slow':
        payload['aoe_center'] = '5_5'
    route = 'spell' if mode == 'direct' else 'spell-confirm'
    if route == 'spell-confirm':
        staged = await post(client, url, headers, 'spell-roll', payload)
        await db_session.refresh(caster)
        await db_session.refresh(session)
        assert caster.concentration == 'Bless' and 'blessed' in session.game_state['enemies'][0]['conditions']
        payload = {'pending_spell_id': staged['pending_spell_id']}
    if mode == 'retry':
        async def fail_commit(_db):
            raise RuntimeError('delayed spell commit fault')

        with monkeypatch.context() as scoped:
            scoped.setattr(AsyncSession, 'commit', fail_commit)
            with pytest.raises(RuntimeError, match='delayed spell commit fault'):
                await client.post(f'{url}/{route}', headers=headers, json=payload)
        await db_session.refresh(session)
        await db_session.refresh(caster)
        await db_session.refresh(combat)
        assert caster.concentration == 'Bless' and caster.spell_slots == {slot: 2}
        assert 'blessed' in session.game_state['enemies'][0]['conditions']
        assert not combat.turn_states[caster.id].get(DELAYED_SPELL)
        combat_server_dice(d20=[11, 20, 1], damage=[3])
    declaration = await post(client, url, headers, route, payload)
    await db_session.refresh(caster)
    await db_session.refresh(session)
    await db_session.refresh(combat)
    expected_old = mode == 'nonconcentration'
    assert caster.concentration == ('Bless' if expected_old else None)
    assert ('blessed' in session.game_state['enemies'][0]['conditions']) is expected_old
    assert 'slowed' not in session.game_state['enemies'][0]['conditions']
    assert caster.spell_slots == {slot: 1} and concentration_expiration_tick(caster) is None
    assert await post(client, url, headers, route, payload) == declaration
    if mode == 'countered':
        assert declaration['dice_detail']['counterspelled'] and not combat.turn_states[caster.id].get(DELAYED_SPELL)
        assert session.game_state['enemies'][0]['spell_slots'] == {'3rd': 0}
        return
    assert declaration['dice_detail']['slow_spell_delayed']
    assert declaration['caster_state']['concentration'] == ('Bless' if expected_old else None)
    if expected_old:
        return
    [changed] = declaration['concentration_effect_updates']
    assert changed['target_id'] == enemy['id'] and 'blessed' not in changed['conditions']

    await post(client, url, headers, 'end-turn', {**turn(combat), 'request_id': str(uuid4())})
    await db_session.refresh(combat)
    await post(client, url, headers, 'ai-turn', turn(combat))
    await db_session.refresh(combat)
    await db_session.refresh(session)
    snapshot = (await client.get(url, headers=headers)).json()
    [choice] = snapshot['turn_states'][caster.id]['slow_spell_completions']
    assert choice['available']
    final = {'pending_spell_id': choice['pending_spell_id']}
    completion_tick = world_tick(session)
    result = await post(client, url, headers, 'spell-confirm', final)
    await db_session.refresh(caster)
    await db_session.refresh(session)
    assert result['target_results'][0]['save']['success'] is False
    assert caster.concentration in {'Slow', '缓慢术'} and concentration_expiration_tick(caster) == completion_tick + 10
    assert caster.spell_slots == {slot: 1} and 'slowed' in session.game_state['enemies'][0]['conditions']
    assert await post(client, url, headers, 'spell-confirm', final) == result
    assert await post(client, url, headers, route, payload) == declaration
