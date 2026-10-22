"""2014 Disengage, Sentinel and Mobile agree at offer and acceptance."""
from copy import deepcopy

import pytest

from tests.integration.test_opportunity_precision import prepare, choice
from tests.integration.test_authoritative_combat_spells import spell_battle  # noqa: F401
from tests.integration.test_spell_hit_shield import shield_battle  # noqa: F401
from tests.integration.test_authoritative_combat_attacks import battle  # noqa: F401

pytestmark = pytest.mark.integration


@pytest.mark.parametrize('disengage,sentinel,mobile,flyby,offered', [
    (True, False, False, False, False), (True, True, False, False, True),
    (False, True, True, False, False), (True, True, True, False, True),
    (False, True, False, True, False)])
async def test_opportunity_immunities_and_sentinel_share_live_validation(client, db_session,
        shield_battle, combat_turn_intent, combat_server_dice, monkeypatch,
        disengage, sentinel, mobile, flyby, offered):
    session, actor, combat, headers, url, body, _ = await prepare(client, db_session,
        shield_battle, combat_turn_intent, monkeypatch, action='disengage' if disengage else 'dash')
    actor.feats = ['Sentinel'] if sentinel else []
    if mobile:
        from api.combat import ai_turn
        from services.combat_turn_state_service import get_turn_state, save_turn_state
        reset = ai_turn._reset_ts

        def with_mobile(combat, actor_id, **kwargs):
            reset(combat, actor_id, **kwargs)
            state = get_turn_state(combat, actor_id)
            state['mobile_opportunity_safe_targets'] = [actor.id]
            save_turn_state(combat, actor_id, state)

        monkeypatch.setattr(ai_turn, '_reset_ts', with_mobile)
    if flyby:
        game = deepcopy(session.game_state)
        game['enemies'][0]['traits'] = ['Flyby']
        session.game_state = game
    await db_session.commit()
    combat_server_dice(d20=[17], damage=[3])
    response = await client.post(url + '/ai-turn', headers=headers, json=body)
    assert response.status_code == 200, response.text
    if offered:
        prompt = response.json()['reaction_prompt']
        assert prompt['trigger'] == 'opportunity_attack_offer'
        command = choice(actor, combat, prompt, 'opportunity_attack')
        response = await client.post(url + '/reaction', headers=headers, json=command)
        assert response.status_code == 200 and not response.json()['pending_movement'], response.text
        assert (await client.post(url + '/reaction', headers=headers, json=command)).json() == response.json()
    else:
        assert not response.json().get('pending_movement'), response.text
    await db_session.refresh(combat)
    await db_session.refresh(session)
    assert combat.turn_states.get(actor.id, {}).get('reaction_used', False) == offered
    assert session.game_state['enemies'][0]['hp_current'] == (94 if offered else 100)
    assert combat.entity_positions['target'] == {'x': 7 if offered else 6, 'y': 5}


@pytest.mark.parametrize('disengage,sentinel,mobile,hit', [
    (True, False, False, False), (True, True, False, True),
    (False, True, True, False), (True, True, True, True)])
async def test_player_movement_checks_each_enemy_sentinel_before_suppressing_opportunities(
        client, db_session, battle, sample_character, combat_server_dice,
        disengage, sentinel, mobile, hit):
    from uuid import uuid4
    from services.combat_turn_state_service import DEFAULT_TURN_STATE
    session, combat, headers, _, _ = battle
    hero = sample_character
    hero.hp_current = 50
    hero.derived = {**hero.derived, 'hp_max': 50, 'ac': 10}
    hero.class_resources = {}
    game = deepcopy(session.game_state)
    game['enemies'][0].update(traits=['Sentinel'] if sentinel else [],
        actions=[{'name': 'Claw', 'type': 'melee', 'attack_bonus': 5, 'damage_dice': '1d6+2'}])
    session.game_state = game
    combat.turn_states = {hero.id: {**DEFAULT_TURN_STATE, 'disengaged': disengage,
        'reaction_used': True, 'movement_max': 6,
        'mobile_opportunity_safe_targets': ['target'] if mobile else []}}
    await db_session.commit()
    combat_server_dice(d20=[15], damage=[3])
    body = {'entity_id': hero.id, 'to_x': 3, 'to_y': 5, 'request_id': str(uuid4()),
        'combat_id': combat.id, 'expected_turn_token': f'1:0:{hero.id}'}
    url = f'/game/combat/{session.id}/move'
    result = await client.post(url, headers=headers, json=body)
    assert result.status_code == 200, result.text
    await db_session.refresh(hero)
    await db_session.refresh(combat)
    assert hero.hp_current == (45 if hit else 50)
    assert combat.entity_positions[hero.id] == {'x': 5 if hit else 3, 'y': 5}
    assert combat.turn_states.get('target', {}).get('reaction_used', False) == hit
    assert (await client.post(url, headers=headers, json=body)).json() == result.json()
