"""An authored zero-height point must not consume the remaining native Ready movement."""
import json
import os
from pathlib import Path

import pytest
from sqlalchemy import select

from models import CombatState, Module, Session
from services.combat_movement_frame_service import movement_frame
from tests.integration import test_ready_enemy_absorb_220 as ready_absorb
from tests.integration.test_authored_module_import import upload_env  # noqa: F401
from tests.integration.test_enemy_absorb_native_218 import MONSTER_ID
from tests.integration.test_weapon_shield_counterspell_186 import recorded_dice  # noqa: F401


pytestmark = pytest.mark.integration


@pytest.mark.parametrize('layout,mode', [
    ('implicit-xy', 'exhausted'),
    ('mover-zero', 'exhausted'),
    ('mover-zero', 'decline'),
    ('all-zero', 'counterspell'),
])
async def test_authored_zero_height_keeps_original_ready_route(
        client, db_session, sample_user, sample_character, upload_env, combat_turn_intent,
        recorded_dice, monkeypatch, layout, mode):
    """Reuse identical Ready and receipt assertions after only changing the author input."""
    if directory := os.environ.get('C221_EVIDENCE_DIR'):
        output = Path(directory) / f'{layout}-{mode}'
        monkeypatch.setenv('C220_EVIDENCE_DIR', str(output))
    upload = ready_absorb.upload
    native = ready_absorb.request

    async def upload_with_authored_height(http, user, raw):
        submitted = json.loads(raw)
        authored = submitted['content']['scenes'][0]['combat_start']
        if layout != 'implicit-xy':
            authored['enemies'][MONSTER_ID][0]['z'] = 0
        if layout == 'all-zero':
            for cell in authored['party']:
                cell['z'] = 0
        result = await upload(http, user, json.dumps(submitted).encode())
        assert result.status_code == 200 and result.json()['status'] == 'done', result.text
        module = await db_session.get(Module, result.json()['id'])
        saved = module.parsed_content['scenes'][0]['combat_start']
        assert saved['party'] == authored['party'] and saved['enemies'] == authored['enemies']
        ready_absorb.capture('height-authored-upload', saved, status=result.status_code, request=submitted)
        return result

    async def request_with_initial_height_check(http, label, endpoint, headers, payload=None, *, status=200):
        result = await native(http, label, endpoint, headers, payload, status=status)
        if endpoint == '/game/action':
            assert result['combat_triggered']
            session = await db_session.get(Session, payload['session_id'])
            await db_session.refresh(session)
            enemy, = session.game_state['enemies']
            assert enemy['source_monster_id'] == MONSTER_ID
            combat = await db_session.scalar(select(CombatState).where(CombatState.session_id == session.id))
            foe = combat.entity_positions[enemy['id']]
            party = [point for actor_id, point in combat.entity_positions.items() if actor_id != enemy['id']]
            assert (foe['x'], foe['y']) == (8, 5)
            assert ('z' in foe) is (layout != 'implicit-xy')
            assert foe.get('z', 0) == 0
            assert all(('z' in point) is (layout == 'all-zero') and point.get('z', 0) == 0 for point in party)
            ready_absorb.capture('height-actual-start', {'mover': foe, 'party': party})
        if label.endswith('-original-ai-move'):
            combat = await db_session.get(CombatState, payload['combat_id'])
            await db_session.refresh(combat)
            mover = result['reaction_prompt']['movement_owner_id']
            frame = movement_frame(combat, mover, 0)
            assert (frame['request']['to_x'], frame['request']['to_y']) == (6, 5)
            ready_absorb.capture('height-actual-plan', {'destination': [6, 5], 'mover': mover})
        return result

    monkeypatch.setattr(ready_absorb, 'upload', upload_with_authored_height)
    monkeypatch.setattr(ready_absorb, 'request', request_with_initial_height_check)
    await ready_absorb.test_ready_fire_bolt_enemy_absorption_pauses_the_original_dash(
        client, db_session, sample_user, sample_character, upload_env, combat_turn_intent,
        recorded_dice, monkeypatch, mode,
    )
