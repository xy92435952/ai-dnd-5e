"""A controller handoff and its interrupted world action commit together."""
import pytest
from fastapi import HTTPException

from api.game_routes import controllers
from services.character_control_service import set_character_control
from services.exploration_reaction_service import pending_exploration_reaction
from services.gameplay_domain import controller_for
from services.instant_counterspell_service import windows
from tests.integration.test_exploration_subtle_feather_fall_289 import subtle_sorcerer
from tests.integration.test_feather_fall_group_166 import authored_group, snapshot  # noqa: F401
from tests.integration.test_feather_fall_materials import falling  # noqa: F401

pytestmark = pytest.mark.integration


async def test_controller_commit_failure_rolls_back_the_original_cast_and_retry(
        client, db_session, authored_group, monkeypatch):
    session, caster, observer, ally, headers, url, root, queues, rolls, dm = authored_group
    subtle_sorcerer(session, caster)
    observer.char_class, observer.level = 'Wizard', 5
    observer.known_spells = observer.prepared_spells = ['Counterspell']
    observer.spell_slots = {'3rd': 1}
    observer.conditions, observer.class_resources, observer.equipment = [], {}, {}
    set_character_control(session, observer, user_id=session.user_id)
    await db_session.commit()

    started = await client.post('/game/action', headers=headers, json=root)
    assert started.status_code == 200, started.text
    first = started.json()['exploration_reaction_prompt']
    reaction_path = url + '/exploration-reaction'
    paid = {'character_id': caster.id, 'prompt_id': first['id'], 'reaction_type': 'feather_fall',
        'metamagic': 'subtle', 'target_ids': [ally.id]}
    waiting = await client.post(reaction_path, headers=headers, json=paid)
    assert waiting.status_code == 200, waiting.text
    prompt = waiting.json()['exploration_reaction_prompt']
    assert prompt['type'] == 'counterspell' and prompt['reactor_character_id'] == observer.id
    control_path = url + f'/characters/{observer.id}/controller'
    peers = [caster, observer, ally]
    before = await snapshot(db_session, session, peers)
    revision = session.session_revision
    original_dice = list(rolls)

    async def fail_after_settlement(db, current_session, **kwargs):
        assert pending_exploration_reaction(current_session) is None and not windows(current_session)
        raise HTTPException(503, 'test controller commit interruption')

    control_body = {'kind': 'ai', 'policy': 'assist'}
    with monkeypatch.context() as fault:
        fault.setattr(controllers, 'commit_revisioned', fail_after_settlement)
        failed = await client.post(control_path, headers=headers, json=control_body)
        assert failed.status_code == 503, failed.text
    await db_session.rollback()
    assert await snapshot(db_session, session, peers) == before
    assert controller_for(session, observer).kind == 'human'
    assert pending_exploration_reaction(session)['id'] == prompt['id']
    assert (await client.post(reaction_path, headers=headers, json=paid)).json() == waiting.json()

    response = await client.post(control_path, headers=headers, json=control_body)
    assert response.status_code == 200, response.text
    assert response.json()['session_revision'] == revision + 1
    terminal = await snapshot(db_session, session, peers)
    assert controller_for(session, observer).kind == 'ai'
    assert (observer.hp_current, ally.hp_current) == (24, 30)
    assert observer.spell_slots == {'3rd': 1} and caster.spell_slots == {'1st': 1}
    assert caster.class_resources['sorcery_points'] == 4
    assert rolls == original_dice and not any(queues.values())
    assert (await client.post(control_path, headers=headers, json=control_body)).json() == response.json()
    assert await snapshot(db_session, session, peers) == terminal
    dm.assert_awaited_once()
