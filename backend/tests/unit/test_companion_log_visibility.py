from unittest.mock import Mock

import pytest

from api.deps import can_user_see_log
from models.session import Session
from services.state_apply_result import ApplyResult
from services.state_log_service import write_game_logs


@pytest.mark.asyncio
async def test_companion_log_inherits_the_same_audience_as_the_narrative():
    db = Mock()
    scope = {'scope': 'private', 'visible_to_user_ids': ['present-user']}
    await write_game_logs(db, session=Session(id='session'),
                          ar=ApplyResult(narrative='Quiet discussion.', companion_reactions='[A]: Keep it quiet.'),
                          full_data={'visibility': scope})
    logs = [call.args[0] for call in db.add.call_args_list]
    assert [log.role for log in logs] == ['dm', 'companion']
    assert all(log.visibility == scope for log in logs)
    assert all(can_user_see_log(log, 'present-user') for log in logs)
    assert not any(can_user_see_log(log, 'absent-user') for log in logs)
