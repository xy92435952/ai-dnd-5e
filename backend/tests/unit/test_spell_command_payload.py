"""Independent examples of the original spell receipt payload format."""
from api.combat.schemas import SpellConfirmRequest, SpellRollRequest
from services.combat_command_service import combat_command_fingerprint


def test_spell_roll_payload_keeps_legacy_values_and_original_spell_reference():
    body = {'request_id': 'roll', 'combat_id': 'battle', 'caster_id': 'caster', 'spell_name': 'Thunderwave',
        'expected_turn_token': '1:0:caster'}
    legacy = {**body, 'spell_level': 1, 'target_id': None, 'target_ids': None, 'aoe_center': None,
        'destination': None, 'metamagic': None}
    assert SpellRollRequest(**body).command_payload() == legacy
    assert SpellRollRequest(**body, area_include_origin=None, ray_targeting=None).command_payload() == legacy

    signed = SpellRollRequest(**body, area_include_origin=False, area_face_offset_ft=0).command_payload()
    assert signed == {**legacy, 'area_include_origin': False, 'area_face_offset_ft': 0.0}
    alias = SpellRollRequest(**{**body, 'spell_name': '5e_2014:spell:thunderwave'}).command_payload()
    assert alias['spell_name'] == '5e_2014:spell:thunderwave'
    assert combat_command_fingerprint(alias) != combat_command_fingerprint(legacy)


def test_spell_confirmation_payload_preserves_optional_aim_values():
    body = {'pending_spell_id': 'confirmation'}
    legacy = {**body, 'use_bardic_inspiration': False, 'bardic_target_id': None}
    assert SpellConfirmRequest(**body).command_payload() == legacy
    assert SpellConfirmRequest(**body, completion_target_ids=None, completion_area_include_origin=None
        ).command_payload() == legacy

    selected = {'completion_target_ids': ['enemy'], 'completion_aoe_center': '5_7',
        'completion_destination': '6_7', 'completion_aoe_direction': '1_0',
        'completion_area_include_origin': False, 'completion_area_face_offset_ft': 0.0}
    request = SpellConfirmRequest(**body, **selected)
    assert request.command_payload() == {**legacy, **selected}
    assert request.completion_aim() == {'targets': ['enemy'], 'center': '5_7', 'destination': '6_7',
        'direction': '1_0', 'include_origin': False, 'face_offset_ft': 0.0}
    for choice in ('completion_area_include_origin', 'completion_area_face_offset_ft'):
        signed = SpellConfirmRequest(**body, **{choice: selected[choice]}).command_payload()
        assert combat_command_fingerprint(signed) != combat_command_fingerprint(legacy)
