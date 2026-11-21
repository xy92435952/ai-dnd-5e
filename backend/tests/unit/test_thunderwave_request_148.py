"""A cube-face coordinate is typed input, never an implicit legacy default."""
import pytest
from pydantic import ValidationError

from api.combat.schemas import ReadyActionRequest, SpellRollRequest, SpellRequest


@pytest.mark.parametrize('request_type', [SpellRequest, SpellRollRequest])
def test_face_offset_rejects_invalid_coordinates(request_type):
    body = dict(request_id='request', combat_id='combat', caster_id='caster',
        spell_name='雷鸣波', spell_level=1, expected_turn_token='turn')
    for value in (True, '2.5', float('inf'), float('nan'), -7.501, 7.501):
        with pytest.raises(ValidationError):
            request_type(**body, area_face_offset_ft=value)
    assert request_type(**body).area_face_offset_ft is None
    for value in (-7.5, 0, 2.125, 7.5):
        assert request_type(**body, area_face_offset_ft=value).area_face_offset_ft == value


def test_face_offset_cannot_be_attached_to_a_ready_weapon():
    with pytest.raises(ValidationError, match='法术中心'):
        ReadyActionRequest(entity_id='caster', action_type='attack', area_face_offset_ft=0)
    saved = ReadyActionRequest(entity_id='caster', action_type='spell', area_face_offset_ft=-7.5)
    assert saved.area_face_offset_ft == -7.5
