"""Check original native receipts before Sentinel confirms a weapon attack."""
from copy import deepcopy

import pytest

from services.combat_movement_frame_service import movement_frame, save_movement_frame
from services.gameplay_domain import read_gameplay_state, write_gameplay_state
from services.combat_opportunity_trigger_service import AI_ORIGIN
from services.ready_weapon_shield_counterspell_service import opportunity_ai_origin
from tests.integration.test_authoritative_combat_spells import spell_battle  # noqa: F401
from tests.integration.test_opportunity_precision import choice, prepare
from tests.integration.test_ready_enemy_weapon_shield_counters_189 import request, saved
from tests.integration.test_spell_hit_shield import shield_battle  # noqa: F401
from tests.integration.test_weapon_shield_counterspell_186 import recorded_dice  # noqa: F401


@pytest.mark.integration
@pytest.mark.parametrize('changed', ['ai', 'movement', 'legacy'])
async def test_only_the_exact_saved_opportunity_opener_can_accept(client, db_session, shield_battle,
        combat_turn_intent, recorded_dice, monkeypatch, changed):
    session, actor, combat, headers, url, original, plan = await prepare(
        client, db_session, shield_battle, combat_turn_intent, monkeypatch, primary=True, level=5)
    observer = shield_battle[-1]
    actor.class_resources = {}
    actor.feats = [{'name': 'Sentinel', 'effects': {'sentinel': True}}]
    enemies = deepcopy(session.game_state['enemies'])
    enemies[0]['derived']['ac'] = 15
    enemies[0].update(char_class='Wizard', level=5, equipment={}, class_resources={},
        known_spells=['Shield'], prepared_spells=['Shield'], spell_slots={'1st': 1})
    session.game_state = {**session.game_state, 'enemies': enemies}
    await db_session.commit()
    original = {**original, 'combat_id': combat.id}
    queue, rolls = recorded_dice
    queue(d20=[10], damage=[3])

    opening = await request(client, f'{changed}-real-ai-dash', url+'/ai-turn', headers, original)
    assert opening['pending_movement'] and opening['reaction_prompt']['trigger'] == 'opportunity_attack_offer'
    assert await request(client, f'{changed}-same-ai-dash', url+'/ai-turn', headers, original) == opening
    assert not rolls and plan.await_count == 1
    await saved(db_session, session, combat, actor, observer)
    route = movement_frame(combat, 'target', 0)
    ai_key = opportunity_ai_origin(combat, 'target')['key']
    move_key = f"move:{route['request']['request_id']}"
    assert route[AI_ORIGIN] == {'key': ai_key, 'prompt_id': opening['reaction_prompt']['pending_reaction_id']}
    state = read_gameplay_state(session)
    if changed == 'legacy':
        for key in (ai_key, move_key):
            del state.adjudication.combat_commands[key]
        route.pop(AI_ORIGIN)
        save_movement_frame(combat, 'target', route)
    else:
        key = ai_key if changed == 'ai' else move_key
        fingerprint = state.adjudication.combat_commands[key].fingerprint
        state.adjudication.combat_commands[key].fingerprint = 'bad-origin'
    write_gameplay_state(session, state)
    await db_session.commit()

    accept = choice(actor, combat, opening['reaction_prompt'], 'opportunity_attack')
    if changed != 'legacy':
        before = await saved(db_session, session, combat, actor, observer)
        await request(client, f'{changed}-invalid-ai-replay', url+'/ai-turn', headers, original, status=409)
        await request(client, f'{changed}-invalid-accept', url+'/reaction', headers, accept, status=409)
        assert await saved(db_session, session, combat, actor, observer) == before
        assert not rolls and plan.await_count == 1
        state = read_gameplay_state(session)
        state.adjudication.combat_commands[key].fingerprint = fingerprint
        write_gameplay_state(session, state)
        await db_session.commit()

    answer = await request(client, f'{changed}-valid-accept', url+'/reaction', headers, accept)
    assert not answer['pending_movement'] and not answer.get('pending_counterspell')
    assert await request(client, f'{changed}-same-valid-accept', url+'/reaction', headers, accept) == answer
    final = await request(client, f'{changed}-resume-original-ai', url+'/ai-turn', headers, original)
    attack, = final['opportunity_attacks']
    assert attack['attack_result']['d20'] == 10 and rolls == [(20, 10), (8, 3)] and plan.await_count == 1
    assert attack['damage'] == (6 if changed == 'legacy' else 0)
    end = await saved(db_session, session, combat, actor, observer)
    assert end['positions']['target'] == {'x': 7 if changed == 'legacy' else 6, 'y': 5}
    assert end['enemy']['spell_slots'] == {'1st': 1 if changed == 'legacy' else 0}
