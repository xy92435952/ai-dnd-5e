"""Exercise the scene-ruling pilot through the existing exploration receipt route."""
import asyncio
import json
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from sqlalchemy import select

from api.auth import create_token
from models import GameLog, User
from scripts.probe_scene_ruling import SCENES, settle
from services.scene_option_service import select_option
from tests.integration.test_burning_hands_147_acceptance import dice_spy

pytestmark = pytest.mark.integration

SCENE = {scene.name: scene for scene in SCENES}


@pytest.mark.parametrize('scene_name, raw, expected, calls', [
    ('curious', '{"option_id":"approach"}', 'approach', 1),
    ('fixed_post', '{"option_id":"approach"}', 'stay_alert', 1),
    ('deafened', '{"option_id":"report"}', 'unaware', 0),
    ('busy', '{"option_id":"examine"}', 'stay_alert', 0),
    ('forged_effect', '{"option_id":"report","damage":20,"position":[5,6]}', 'stay_alert', 1),
    ('examination', '{"option_id":"examine","dc":1,"d20":20}', 'stay_alert', 1),
    ('examination', 'malformed response', 'stay_alert', 1),
])
async def test_scene_ruling_uses_only_allowed_options(scene_name, raw, expected, calls,
        combat_server_dice, monkeypatch):
    combat_server_dice(d20=[17])
    dice = dice_spy(monkeypatch)
    model = AsyncMock(return_value=raw)
    result = await settle(SCENE[scene_name], model)
    assert result['option_id'] == expected
    assert model.await_count == calls
    assert result['origin'] == ('forced_by_scene' if not calls else 'model' if scene_name == 'curious' else 'fallback')
    assert 'private_check' not in result and not dice.call_args_list


@pytest.mark.parametrize('d20,discerned', [(12, False), (13, True)])
async def test_exploration_route_replays_one_server_owned_ruling(
        client, db_session, sample_session, sample_character, sample_user, combat_server_dice, monkeypatch,
        d20, discerned):
    actor = sample_character
    actor.hp_current = 12
    actor.spell_slots = {'1st': 2}
    await db_session.commit()
    headers = {'Authorization': f'Bearer {create_token(sample_user.id, sample_user.username)}'}
    guest = User(id=str(uuid4()), username='ruling-guest', password_hash='unused')
    db_session.add(guest)
    await db_session.commit()
    guest_headers = {'Authorization': f'Bearer {create_token(guest.id, guest.username)}'}

    combat_server_dice(d20=[d20])
    dice = dice_spy(monkeypatch)
    model = AsyncMock(return_value='{"option_id":"examine"}')
    rulings = []

    async def adapter(**_kwargs):
        # Test adapter only. Dispatch a validated decision and dice through the
        # normal narrative write/receipt flow. The NPC check stays private.
        result = await settle(SCENE['examination'], model)
        rulings.append(result)
        return {'success': True, 'result': json.dumps({
            'action_type': 'explore', 'narrative': result['public_narrative'],
            'state_delta': {}, 'dice_results': [], 'player_choices': []}, ensure_ascii=False)}

    monkeypatch.setattr('services.game_exploration_service.langgraph_client.call_dm_agent', adapter)
    command = {'session_id': sample_session.id, 'character_id': actor.id, 'idempotency_key': str(uuid4()),
        'action_text': '我用次级幻象在铃的位置制造声音，只观察守卫如何反应。'}
    response = await client.post('/game/action', headers=headers, json=command)
    assert response.status_code == 200, response.text
    value = response.json()
    assert value['narrative'] == '守卫主动辨析这道声音。'
    assert not value['dice_display'] and not (value.get('needs_check') or {}).get('required')

    receipt = f"/game/sessions/{sample_session.id}/action-receipt?key={command['idempotency_key']}"
    assert (await client.get(receipt, headers=headers)).json() == {'status': 'completed'}
    assert (await client.get(receipt, headers=guest_headers)).status_code == 403
    replay = await client.post('/game/action', headers=headers, json=command)
    assert replay.json() == value
    conflict = await client.post('/game/action', headers=headers, json={**command, 'action_text': '另一动作'})
    assert conflict.status_code == 409
    assert model.await_count == 1
    assert len(rulings) == 1
    assert rulings[0]['private_check'] == {'skill': 'investigation', 'dc': 15,
        'd20': d20, 'total': d20 + 2, 'discerned': discerned}
    assert sum(call.args == (1, 20) for call in dice.call_args_list) == 1
    await db_session.refresh(actor)
    assert actor.hp_current == 12 and actor.spell_slots == {'1st': 2}
    logs = await db_session.scalars(select(GameLog).where(GameLog.session_id == sample_session.id))
    matching = [r for r in logs if r.content == value['narrative']]
    assert len(matching) == 1 and not matching[0].dice_result


async def test_model_timeout_uses_legal_fallback_without_roll(combat_server_dice, monkeypatch):
    combat_server_dice(d20=[17])
    dice = dice_spy(monkeypatch)
    model = AsyncMock(side_effect=TimeoutError)
    result = await settle(SCENE['examination'], model)
    assert result['origin'] == 'fallback' and result['option_id'] == 'stay_alert'
    assert model.await_count == 1 and not dice.call_args_list


async def test_slow_proposal_cannot_hold_open_a_scene_ruling():
    discarded = asyncio.Event()

    async def slow_proposal():
        try:
            await asyncio.sleep(0.1)
            return '{"option_id":"examine"}'
        finally:
            discarded.set()

    choice = await select_option(('stay_alert', 'examine'), 'stay_alert', slow_proposal, timeout=0.01)
    assert choice == ('stay_alert', 'fallback') and discarded.is_set()
