"""Use the same disguise record for ordinary battle and exploration casts."""
from fastapi import HTTPException
from pydantic import ValidationError

from schemas.narrative_cantrip import BattleDisguiseAppearance, BattleDisguiseCast
from services.banishment_world_service import present_in_scene
from services.combat_spell_application_service import SpellApplicationResult
from services.eldritch_invocation_service import MASK_OF_MANY_FACES, require_mask_of_many_faces
from services.exploration_disguise_service import (
    DISGUISE_DURATION_ROUNDS, SPELL_NAME, disguise_save_dc, record_disguise,
)
from services.exploration_sleep_service import slot_access
from services.spell_component_service import field
from services.state_revision_service import mark_session_revision_changed


def is_disguise_self(spell):
    return (spell.get('name_en') == 'Disguise Self' and spell.get('level') == 1
        and spell.get('rules_version', '5e_2014') == '5e_2014')


def is_subtle_disguise(spell, cast):
    return cast.get('metamagic') == 'subtle' and is_disguise_self(spell)


SUBTLE_READY_OWNER = '_subtle_disguise_ready_owner'


def subtle_disguise_ready_visibility(ready, actor_id):
    if ready.get('metamagic') == 'subtle' and ready.get('disguise_cast'):
        return {SUBTLE_READY_OWNER: str(actor_id)}
    return {}


def public_disguise_concentration(value):
    from services.combat_ready_spell_concentration_service import (
        is_ready_spell_concentration, ready_spell_name_from_concentration,
    )
    if is_ready_spell_concentration(value) and ready_spell_name_from_concentration(value) in {SPELL_NAME, 'Disguise Self'}:
        return '准备法术'
    return value


def require_disguise_cast(pending):
    try:
        return BattleDisguiseCast.model_validate(pending.get('disguise_cast'))
    except ValidationError as exc:
        raise HTTPException(409, '原易容术缺少有效的外观与施法资源。') from exc


def validate_disguise_battle(session, combat, caster, *, target_ids=(), destination=None, aoe_center=None):
    actor_id = str(field(caster, 'id'))
    if (any(str(identity) != actor_id for identity in target_ids)
            or destination is not None or aoe_center is not None):
        raise HTTPException(400, '易容术只改变施法者自己的外观。')
    if (not session or not session.combat_active or not combat or str(combat.session_id) != str(session.id)
            or not any(str(row.get('character_id')) == actor_id for row in combat.turn_order or ())
            or not present_in_scene(caster, session)):
        raise HTTPException(409, '施法者已不在当前战斗。')


def validate_disguise_resource(caster, spell_level, resource):
    from services.artificer_initiate_service import FEAT_SOURCES, SOURCE_ID, knows, remaining
    if resource in FEAT_SOURCES:
        if not knows(caster, SPELL_NAME):
            raise HTTPException(400, '尚未通过奇械师入门学习易容术。')
        if resource == SOURCE_ID and (spell_level != 1 or not remaining(caster)):
            raise HTTPException(400, '没有可用的奇械师入门一环免费次数。')
        return
    if resource == MASK_OF_MANY_FACES:
        require_mask_of_many_faces(caster, spell_level)
        return
    learned, free = slot_access(caster, spell_level, SPELL_NAME)
    if resource == 'magic_initiate' and not free:
        raise HTTPException(400, '没有可用的魔法学徒易容术次数。')
    if resource == 'slot' and not learned:
        raise HTTPException(400, '尚未学习或准备可使用法术位的易容术。')


def paid_disguise_dc(caster, spell, pending, choice):
    if pending.get('cast_costs_paid') or pending.get('slot_already_consumed'):
        dc = pending.get('disguise_save_dc')
        if type(dc) is not int or dc < 0:
            raise HTTPException(409, '已支付的易容术缺少原施法难度。')
        return dc
    validate_disguise_resource(caster, pending['spell_level'], choice.resource)
    return disguise_save_dc(caster, spell, choice.resource)


def apply_battle_disguise(session, caster_id, pending, choice):
    held = pending.get('ready_illusion_cast') or {}
    held_appearance = held.get('appearance')
    appearance = BattleDisguiseAppearance.model_validate(held_appearance) if held_appearance else choice.appearance
    duration = held.get('duration_rounds') or DISGUISE_DURATION_ROUNDS * (2 if pending.get('metamagic') == 'extended' else 1)
    record_disguise(session, caster_id, pending['spell_level'], pending['disguise_save_dc'], appearance,
        duration_rounds=duration)
    mark_session_revision_changed(session)
    return SpellApplicationResult()
