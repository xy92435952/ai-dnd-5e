"""Monster Ready control sources retain their exact authored costs across release."""
from copy import deepcopy
import json
from uuid import uuid4

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from schemas.gameplay import WorldEntity
from services.combat_ready_spell_concentration_service import READY_CONTROL_CAST
from services.combat_turn_state_service import get_turn_state, save_turn_state
from services.gameplay_domain import read_gameplay_state, write_gameplay_state
from services.monster_spellcasting_service import SPENT_FIELD
from tests.integration.test_ai_ready_laughter import LAUGHTER, scene, select_ready
from tests.integration.test_burning_hands_147_acceptance import dice_spy
from tests.integration.test_exploration_illusion_interaction import two_observers  # noqa: F401
from tests.integration.test_exploration_narrative_cantrips import cantrip_scene  # noqa: F401
from tests.integration.test_hideous_laughter_414 import post
from tests.integration.test_long_casting_counterspell import choice, prompt
from tests.integration.test_slow_ai_spell_delay import turn

pytestmark = pytest.mark.integration
NPC = 'laughter-ready-mage'
GRANT_ID = 'field-laughter'
USAGE = f'Hideous Laughter:{GRANT_ID}'
GRANT = '_monster_spell_grant'
AT_WILL, INNATE = '随意施放', '天生施法次数'


async def grant_scene(client, db, observers, case):
    session, _, _, _, _ = observers
    combat, enemy_id = await scene(client, db, observers, 'counter')
    enemy, = session.game_state['enemies']
    at_will = case == 'at_will'
    audible = case in {'countered', 'decline'}
    grant = {'id': GRANT_ID, 'source': 'spellcasting' if at_will else 'innate', 'spell': LAUGHTER,
        'save_dc': 21, 'waived_components': ['M'] if audible else ['V', 'S', 'M']}
    if not at_will:
        grant['uses_per_day'] = 1
    if case == 'decline':
        grant['level'] = 3
    if case == 'missing_material':
        grant['waived_components'] = ['V', 'S']
    if case != 'ordinary_also_available':
        enemy = {**enemy, 'known_spells': [], 'prepared_spells': [], 'equipment': {}, 'spell_slots': {}}
    if not audible and case not in {'ordinary_also_available', 'missing_material'}:
        enemy = {**enemy, 'conditions': ['silenced']}
    enemy = {**enemy, 'spellcasting_grants': [grant]}
    session.game_state = {**session.game_state, 'enemies': [enemy]}
    world = read_gameplay_state(session)
    world.world.entities[NPC] = WorldEntity(id=NPC, kind='npc', name='准备法师')
    if case == 'exhausted':
        world.adjudication.npc_spell_grant_spent[NPC] = {USAGE: 1}
    write_gameplay_state(session, world)
    await db.commit()
    return combat, enemy_id


def assert_costs(session, case, *, spent=True):
    enemy, = session.game_state['enemies']
    expected = {USAGE: 1} if spent and case != 'at_will' else {}
    assert (enemy.get(SPENT_FIELD) or {}) == expected
    assert read_gameplay_state(session).adjudication.npc_spell_grant_spent.get(NPC, {}) == expected
    assert enemy['spell_slots'] == ({'2nd': 1} if case == 'ordinary_also_available' else {})


@pytest.mark.parametrize('case', ['at_will', 'countered', 'decline', 'ordinary_also_available', 'expired',
    'mutated_grant', 'lost_declaration', 'forged_hold', 'failed_commit'])
async def test_granted_enemy_ready_pays_only_the_saved_source(
        client, db_session, two_observers, combat_server_dice, monkeypatch, case):
    session, _, target, host, owner = two_observers
    combat, enemy_id = await grant_scene(client, db_session, two_observers, case)
    model, options = select_ready(monkeypatch, payment=AT_WILL if case == 'at_will' else INNATE)
    combat_server_dice(d20=[3])
    dice = dice_spy(monkeypatch)
    command = turn(combat)
    if case in {'lost_declaration', 'failed_commit'}:
        commit = AsyncSession.commit

        async def lose_response(db):
            if case == 'lost_declaration':
                await commit(db)
            raise RuntimeError('grant declaration interrupted')

        with monkeypatch.context() as fault:
            fault.setattr(AsyncSession, 'commit', lose_response)
            with pytest.raises(RuntimeError, match='grant declaration interrupted'):
                await post(client, session, host, 'ai-turn', command)
        await db_session.refresh(combat)
        await db_session.refresh(session)
        assert_costs(session, case, spent=case == 'lost_declaration')
        assert not dice.call_count
        assert combat.current_turn_index == int(case == 'lost_declaration')

    declared = await post(client, session, host, 'ai-turn', command)
    assert declared['action'] == 'ready_action' and not dice.call_count
    assert await post(client, session, host, 'ai-turn', command) == declared
    assert (await client.post(f'/game/combat/{session.id}/ai-turn', headers=owner, json=command)).status_code == 403
    assert model.ainvoke.await_count == (2 if case == 'failed_commit' else 1)
    assert all(GRANT not in option and '_monster_spell_grant_id' not in option for option in options)
    assert not any(key in json.dumps(declared) for key in (GRANT, GRANT_ID, SPENT_FIELD, READY_CONTROL_CAST))
    if case == 'ordinary_also_available':
        assert {option['payment'] for option in options if option.get('action_type') == 'ready_spell'
            and option.get('action_name') == LAUGHTER} == {INNATE, '2环法术位'}

    await db_session.refresh(session)
    await db_session.refresh(combat)
    assert_costs(session, case)
    rank = 3 if case == 'decline' else 1
    if case in {'countered', 'decline'}:
        assert declared['pending_counterspell'] and combat.current_turn_index == 0
        pending = await prompt(client, session, target, owner)
        assert pending['spell_level'] == rank
        answer = choice(target, combat, pending, 'counterspell' if case == 'countered' else 'decline')
        await post(client, session, host, 'reaction', answer, status=403)
        resolved = await post(client, session, owner, 'reaction', answer)
        assert await post(client, session, owner, 'reaction', answer) == resolved
        await db_session.refresh(session)
        await db_session.refresh(combat)
        assert_costs(session, case)
        if case == 'countered':
            assert not get_turn_state(combat, enemy_id).get('ready_action')
            assert session.game_state['enemies'][0]['concentration'] is None
            await db_session.refresh(target)
            assert target.spell_slots == {'3rd': 0} and target.conditions == ['poisoned'] and not dice.call_count
            return
    else:
        assert not declared['pending_counterspell']
    assert combat.current_turn_index == 1 and not dice.call_count
    state = get_turn_state(combat, enemy_id)
    saved = state['ready_action']
    assert saved[GRANT]['id'] == GRANT_ID and saved[READY_CONTROL_CAST]['dc'] == 21
    assert saved['spell_level'] == rank and not saved.get('slot_already_consumed')

    if case == 'expired':
        await post(client, session, owner, 'end-turn', {**turn(combat), 'request_id': str(uuid4())})
        await db_session.refresh(combat)
        await post(client, session, host, 'end-turn', {**turn(combat), 'request_id': str(uuid4())})
        await db_session.refresh(combat)
        await db_session.refresh(session)
        assert not get_turn_state(combat, enemy_id).get('ready_action')
        assert session.game_state['enemies'][0]['concentration'] is None
        assert_costs(session, case)
        return

    if case == 'mutated_grant':
        enemy, = session.game_state['enemies']
        session.game_state = {**session.game_state, 'enemies': [{**enemy, 'spellcasting_grants': [],
            'derived': {**enemy['derived'], 'spell_save_dc': 7}}]}
        await db_session.commit()
    if case == 'forged_hold':
        forged = deepcopy(saved)
        forged[GRANT]['id'] = 'different-grant'
        save_turn_state(combat, enemy_id, {**state, 'ready_action': forged})
        await db_session.commit()

    move = {**turn(combat), 'request_id': str(uuid4()), 'entity_id': target.id, 'to_x': 6, 'to_y': 5}
    released = await post(client, session, owner, 'move', move)
    assert await post(client, session, owner, 'move', move) == released
    assert not released.get('pending_counterspell') and not released.get('reaction_prompt')
    assert not any(key in json.dumps(released) for key in (GRANT, GRANT_ID, SPENT_FIELD, READY_CONTROL_CAST))
    await db_session.refresh(combat)
    await db_session.refresh(session)
    await db_session.refresh(target)
    assert_costs(session, case)
    assert target.spell_slots == {'3rd': 1}
    state = get_turn_state(combat, enemy_id)
    assert not state.get('ready_action')
    result, = released['ready_action_results']
    if case == 'forged_hold':
        assert not result['applied'] and not state.get('reaction_used') and not dice.call_count
        assert target.conditions == ['poisoned'] and session.game_state['enemies'][0]['concentration'] is None
    else:
        assert result['applied'] and state.get('reaction_used')
        assert result['save_result']['dc'] == 21 and [call.args for call in dice.call_args_list] == [(1, 20)]
        assert set(target.conditions) == {'prone', 'incapacitated', 'poisoned'}


@pytest.mark.parametrize('case', ['exhausted', 'missing_material'])
async def test_enemy_ready_menu_omits_unpayable_grants(client, db_session, two_observers, monkeypatch, case):
    session, _, _, host, _ = two_observers
    combat, enemy_id = await grant_scene(client, db_session, two_observers, case)
    _, seen = select_ready(monkeypatch, payment=INNATE, expected=False)
    response = await post(client, session, host, 'ai-turn', turn(combat))
    assert not response.get('ready_action')
    assert any(option['action_type'] == 'dodge' for option in seen)
    await db_session.refresh(session)
    await db_session.refresh(combat)
    assert not get_turn_state(combat, enemy_id).get('ready_action')
    assert not session.game_state['enemies'][0].get(SPENT_FIELD)
    assert read_gameplay_state(session).adjudication.npc_spell_grant_spent.get(NPC, {}) == (
        {USAGE: 1} if case == 'exhausted' else {})
