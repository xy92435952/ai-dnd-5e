from dataclasses import dataclass, field
from typing import Any, Callable
from services.cantrip_scaling_service import spell_damage_level

from sqlalchemy.orm.attributes import flag_modified

from services.character_roster import CharacterRoster
from services.combat_action_rules_service import CombatActionRuleError, validate_can_take_action
from services.combat_charmed_service import (
    CHARMED_HARMFUL_SPELL_ERROR,
    charmed_harmful_spell_target_id,
)
from services.combat_concentration_effect_service import set_concentration_with_cleanup
from services.combat_outcome_service import check_and_cleanup_combat_outcome
from services.combat_service import CombatService
from services.combat_spell_application_service import (
    apply_confirmed_spell_effects,
    validate_bardic_spell_save_request,
)
from services.combat_spell_effect_service import get_resurrection_spell_config, spell_applies_condition
from services.combat_spell_resolution_service import (
    CombatSpellResolutionError,
    build_spell_mechanical_narration,
    build_spell_resolution_context,
    consume_spell_slot_for_confirmation,
)
from services.combat_spell_roll_service import (
    CombatSpellRollError,
    spell_action_cost,
    spell_requires_attack_roll,
    validate_spell_turn_state,
)
from services.combat_spell_target_service import (
    collect_spell_target_names,
    validate_ordinary_healing_targets,
    validate_spell_range,
)
from services.combat_temporary_hp_service import is_armor_of_agathys
from services.combat_turn_state_service import DEFAULT_TURN_STATE, get_turn_state, save_turn_state
from services.magic_initiate_spell_service import (
    MagicInitiateSpellError,
    build_magic_initiate_resource_result,
    consume_magic_initiate_spell_use,
    magic_initiate_spell_resource,
)
from services.bardic_inspiration_service import BardicInspirationError
from services.spell_service import spell_service

svc = CombatService()


@dataclass
class CombatDirectSpellError(Exception):
    status_code: int
    detail: str

    def __str__(self) -> str:
        return self.detail


@dataclass
class DirectSpellResult:
    narration: str
    damage: int
    heal: int
    target_id: str | None
    target_new_hp: int | None
    target_state: dict[str, Any] | None
    aoe_results: list[dict[str, Any]]
    resurrection_results: list[dict[str, Any]]
    remaining_slots: dict[str, Any]
    dice_detail: dict[str, Any]
    turn_state: dict[str, Any]
    next_turn_index: int
    round_number: int
    is_concentration: bool
    is_aoe: bool
    combat_over: bool
    outcome: str | None
    concentration_logs: list[Any] = field(default_factory=list)
    caster_state: dict[str, Any] | None = None
    spell_resource: dict[str, Any] | None = None
    target_results: list[dict[str, Any]] = field(default_factory=list)

    @property
    def log_dice_result(self) -> dict[str, Any]:
        return {
            "type": "spell",
            "dice": self.dice_detail,
            "damage": self.damage,
            "heal": self.heal,
            "aoe": self.aoe_results,
            "target_id": self.target_id,
            "target_state": self.target_state,
            "save_result": (self.target_state or {}).get("save"),
            "aoe_results": self.aoe_results,
            "resurrection_results": self.resurrection_results,
        }

    def to_response(self) -> dict[str, Any]:
        spell_result = self.log_dice_result
        return {
            "narration": self.narration,
            "damage": self.damage,
            "heal": self.heal,
            "target_id": self.target_id,
            "target_new_hp": self.target_new_hp,
            "target_state": self.target_state,
            "aoe_results": self.aoe_results,
            "resurrection_results": self.resurrection_results,
            "remaining_slots": self.remaining_slots,
            "dice_detail": self.dice_detail,
            "dice_result": spell_result,
            "spell_result": spell_result,
            "turn_state": self.turn_state,
            "next_turn_index": self.next_turn_index,
            "round_number": self.round_number,
            "is_concentration": self.is_concentration,
            "is_aoe": self.is_aoe,
            "concentration_check": None,
            "concentration_checks": [],
            "combat_over": self.combat_over,
            "outcome": self.outcome,
            "actor_state": self.caster_state,
            "caster_state": self.caster_state,
            "class_resources": (
                self.caster_state.get("class_resources")
                if isinstance(self.caster_state, dict)
                else None
            ),
            "spell_resource": self.spell_resource,
        }


async def cast_direct_spell(
    db,
    *,
    session_id: str,
    session,
    combat_obj,
    caster,
    caster_id: str,
    spell_name: str,
    spell_level: int,
    target_id: str | None,
    target_ids: list[str] | None,
    aoe_center=None,
    destination=None,
    spell_service_obj=spell_service,
    flag_modified_func: Callable[[Any, str], None] = flag_modified,
    save_turn_state_func: Callable[[Any, str, dict[str, Any]], None] = save_turn_state,
    check_combat_outcome_func: Callable[..., Any] | None = check_and_cleanup_combat_outcome,
    skip_turn_state_validation: bool = False,
    skip_turn_state_consumption: bool = False,
    skip_slot_consumption: bool = False,
    character_level: int | None = None,
    use_bardic_inspiration: bool = False,
    bardic_inspiration_roll: int | None = None,
    bardic_target_id: str | None = None,
    ready_cast: dict | None = None,
) -> DirectSpellResult:
    from services.spell_reference_service import canonical_spell_name
    from services.combat_spell_reference_service import saved_spell_name
    try:
        spell_name = saved_spell_name(ready_cast) if ready_cast else canonical_spell_name(spell_name, caster)
    except ValueError as exc:
        raise CombatDirectSpellError(409, str(exc)) from exc
    spell = spell_service_obj.get(spell_name)
    if not spell:
        raise CombatDirectSpellError(400, f"未知法术：{spell_name}")

    from services.combat_ray_spell_service import is_ray_spell
    from services.combat_area_cast_service import is_supported_area_spell
    if is_supported_area_spell(spell):
        raise CombatDirectSpellError(400, '碎裂术需要范围结算，请使用正式施法命令。')
    if is_ray_spell(spell):
        raise CombatDirectSpellError(400, '灼热射线需要逐束结算，请使用两段施法入口。')
    from services.rule_support_service import spell_admission_error
    from services.third_caster_learning_service import third_caster_spell_access_error
    support_error = spell_admission_error(spell_name, spell) or (
        third_caster_spell_access_error(caster, spell_name, spell, spell_level) if not ready_cast else None)
    if support_error:
        raise CombatDirectSpellError(400, support_error)

    try:
        validate_can_take_action(caster)
    except CombatActionRuleError as exc:
        raise CombatDirectSpellError(exc.status_code, exc.detail) from exc

    slot_error = spell_service_obj.validate_slot_level(spell_name, spell_level)
    if slot_error:
        raise CombatDirectSpellError(400, slot_error)

    spell_turn_state = get_turn_state(combat_obj, caster_id) if combat_obj else dict(DEFAULT_TURN_STATE)
    from services.metamagic_service import distant_touch_spell, tune_spell, twinned_cure_wounds
    from services.combat_ready_spell_targets_service import READY_TWINNED_CAST, is_twinned_ready
    twinned = is_twinned_ready(ready_cast or {})
    if twinned:
        spell = twinned_cure_wounds(spell)
    elif (ready_cast or {}).get('metamagic') == 'distant':
        spell = distant_touch_spell(spell)
    else:
        spell = tune_spell(caster, spell)
    is_cantrip = spell["level"] == 0
    action_cost = spell_action_cost(spell)
    if not skip_turn_state_validation:
        try:
            validate_spell_turn_state(
                spell_turn_state,
                is_cantrip=is_cantrip,
                action_cost=action_cost,
            )
        except CombatSpellRollError as exc:
            raise CombatDirectSpellError(exc.status_code, exc.detail) from exc

    from services.dnd_rules import get_effective_derived
    from services.cantrip_source_service import bind_spell, spell_derived, CAST_KEY
    spell = bind_spell(caster, spell, spell_name=spell_name, saved=(ready_cast or {}).get(CAST_KEY), paid=bool(ready_cast))
    spell_context = (ready_cast[READY_TWINNED_CAST]['spell_context'] if twinned
        else build_spell_resolution_context(spell_derived(caster, spell)))
    state = session.game_state or {}
    enemies = list(state.get("enemies", []))
    is_aoe = spell.get("aoe", False)
    spell_type = spell.get("type")
    if is_armor_of_agathys(spell_name, spell) and not target_id and not target_ids:
        target_id = caster_id
    resolved_target_ids = _resolve_direct_spell_targets(
        db=db,
        session=session,
        enemies=enemies,
        is_aoe=is_aoe,
        spell_type=spell_type,
        target_id=target_id,
        target_ids=target_ids,
    )
    from services.combat_core_spell_service import validate_core_spell, core_spell_kind
    from services.combat_control_rules_service import spell_control_rule, validate_control_targets
    if spell_control_rule(spell):
        resolved_target_ids = await validate_control_targets(db, spell=spell, spell_level=spell_level, caster=caster, caster_id=caster_id,
            session=session, combat=combat_obj, targets=target_ids or ([target_id] if target_id else []),
            enemies=enemies)
    if twinned or core_spell_kind(spell_name, spell) in {'mage_armor', 'stoneskin'} and target_ids:
        resolved_target_ids = list(target_ids or [])
    resolved_target_ids = await validate_core_spell(db, session=session, name=spell_name, spell=spell, caster=caster,
        caster_id=caster_id, positions=dict(getattr(combat_obj, 'entity_positions', None) or {}),
        grid=dict(getattr(combat_obj, 'grid_data', None) or {}), enemies=enemies,
        target_ids=resolved_target_ids, aoe_center=aoe_center, destination=destination, spell_level=spell_level,
        check_casting=not bool(ready_cast))
    if spell_type == "damage" and not is_aoe and not resolved_target_ids:
        raise CombatDirectSpellError(400, "请选择一个法术目标")
    from services.combat_spell_target_service import single_target_damage_error
    if target_error := single_target_damage_error(spell, resolved_target_ids):
        raise CombatDirectSpellError(400, target_error)
    blocked_charmer_id = charmed_harmful_spell_target_id(
        getattr(caster, "conditions", None) or [],
        getattr(caster, "condition_durations", None) or {},
        spell_name=spell_name,
        spell=spell,
        target_ids=resolved_target_ids,
    )
    if blocked_charmer_id:
        raise CombatDirectSpellError(400, CHARMED_HARMFUL_SPELL_ERROR)
    await collect_spell_target_names(db, resolved_target_ids, enemies, session=session)
    positions = dict(combat_obj.entity_positions or {}) if combat_obj else {}
    validate_spell_range(
        target_ids=[] if core_spell_kind(spell_name, spell) == 'sleep' else resolved_target_ids,
        positions=positions,
        caster_id=caster_id,
        spell_range_ft=spell.get("range", 0),
    )
    if spell_type == "damage" and not is_aoe and spell_requires_attack_roll(spell_name, spell):
        raise CombatDirectSpellError(400, "该法术需要先进行法术攻击检定，请使用 spell-roll 流程")
    if spell_type == "heal":
        await validate_ordinary_healing_targets(db, resolved_target_ids, enemies, session=session)

    try:
        resolved_bardic_target_id = await validate_bardic_spell_save_request(
            db,
            target_ids=resolved_target_ids,
            spell=spell,
            use_bardic_inspiration=use_bardic_inspiration,
            bardic_inspiration_roll=bardic_inspiration_roll,
            bardic_target_id=bardic_target_id,
        )
    except BardicInspirationError as exc:
        raise CombatDirectSpellError(exc.status_code, exc.detail) from exc

    from services.spell_material_service import plan_session_spell_material, pay_spell_material
    magic_initiate_resource = (None if skip_slot_consumption else magic_initiate_spell_resource(
        caster, spell_name=spell_name, spell=spell, spell_level=spell_level))
    uses_feat = bool(magic_initiate_resource and magic_initiate_resource.get("uses_remaining", 0) > 0)
    material_plan = None if ready_cast else await plan_session_spell_material(db, session, caster, spell, enemies=enemies,
        target_ids=resolved_target_ids, spell_resource='magic_initiate' if uses_feat else None)
    spell_resource = None
    if skip_slot_consumption:
        new_slots = dict(caster.spell_slots or {})
    else:
        if uses_feat:
            try:
                consume_magic_initiate_spell_use(caster, flag_modified_func=flag_modified_func)
            except MagicInitiateSpellError as exc:
                raise CombatDirectSpellError(exc.status_code, exc.detail) from exc
            new_slots = dict(caster.spell_slots or {})
            spell_resource = build_magic_initiate_resource_result(caster)
        else:
            try:
                new_slots = consume_spell_slot_for_confirmation(
                    current_slots=caster.spell_slots,
                    spell_level=spell_level,
                    is_cantrip=is_cantrip,
                    consume_slot=spell_service_obj.consume_slot,
                )
            except CombatSpellResolutionError as exc:
                raise CombatDirectSpellError(exc.status_code, exc.detail) from exc
            caster.spell_slots = new_slots

    pay_spell_material(caster, material_plan, session=session)
    if ready_cast:
        spell_name = ready_cast['spell_name']
    if spell.get("concentration"):
        await set_concentration_with_cleanup(
            db,
            session,
            caster,
            spell_name,
            caster_id=caster_id,
            spell=spell,
        )

    result_damage = 0
    result_heal = 0
    dice_detail: dict[str, Any] = {}
    target_new_hp = None
    target_state = None
    aoe_results: list[dict[str, Any]] = []
    target_results: list[dict[str, Any]] = []
    resurrection_results: list[dict[str, Any]] = []
    concentration_logs: list[Any] = []

    should_apply_spell = (
        core_spell_kind(spell_name, spell)
        or
        spell_type in ("damage", "heal")
        or (spell_type == "utility" and get_resurrection_spell_config(spell_name, spell))
        or (spell_type == "utility" and is_armor_of_agathys(spell_name, spell))
        or spell_applies_condition(spell_type, spell_name, spell)
    )
    if should_apply_spell and (resolved_target_ids or is_aoe):
        try:
            spell_application = await apply_confirmed_spell_effects(
                db,
                session=session, combat=combat_obj, destination=destination,
                session_id=session_id,
                caster_id=caster_id,
                enemies=enemies,
                target_ids=resolved_target_ids,
                is_aoe=is_aoe,
                spell_type=spell_type,
                spell_name=spell_name,
                spell_level=spell_level,
                spell_mod=spell_context["spell_mod"],
                bonus_healing=spell_context["bonus_healing"],
                spell=spell,
                damage_values=None,
                spell_save_dc=spell_context["spell_save_dc"],
                use_bardic_inspiration=use_bardic_inspiration,
                bardic_inspiration_roll=bardic_inspiration_roll,
                bardic_target_id=resolved_bardic_target_id,
                resolve_damage=lambda name, level, modifier: spell_service_obj.resolve_damage(
                    name, level, modifier, character_level=character_level or spell_damage_level(caster)),
                resolve_heal=spell_service_obj.resolve_heal,
            )
        except BardicInspirationError as exc:
            raise CombatDirectSpellError(exc.status_code, exc.detail) from exc
        result_damage = spell_application.result_damage
        result_heal = spell_application.result_heal
        dice_detail = spell_application.dice_detail
        target_new_hp = spell_application.target_new_hp
        target_state = spell_application.target_state
        aoe_results = spell_application.aoe_results
        target_results = spell_application.target_results
        resurrection_results = spell_application.resurrection_results
        concentration_logs = spell_application.concentration_logs
        if spell_application.enemies_changed:
            state["enemies"] = enemies
            session.game_state = {**(session.game_state or state), 'enemies': enemies}
            flag_modified_func(session, "game_state")

    narration = build_spell_mechanical_narration(
        caster_name=caster.name,
        spell_name=spell_name,
        spell_level=spell_level,
        is_cantrip=is_cantrip,
        is_aoe=is_aoe,
        aoe_results=aoe_results,
        resurrection_results=resurrection_results,
        result_damage=result_damage,
        result_heal=result_heal,
        spell_type=spell_type,
        save_detail=None,
        condition_name=None,
    )

    if dice_detail.get('mechanical_summary'):
        narration = f"{caster.name}施放{spell_name}。{dice_detail['mechanical_summary']}"
    if combat_obj and not skip_turn_state_consumption:
        if action_cost == "bonus":
            spell_turn_state["bonus_action_used"] = True
            spell_turn_state['bonus_spell_cast'] = True
        elif action_cost == "action":
            spell_turn_state["action_used"] = True
            if not is_cantrip:
                spell_turn_state['leveled_action_spell_cast'] = True
        from services.eldritch_knight_service import record_war_magic
        record_war_magic(caster, spell_turn_state, is_cantrip=is_cantrip, action_cost=action_cost)
        save_turn_state_func(combat_obj, caster_id, spell_turn_state)

    combat_over, outcome = await _maybe_check_combat_outcome(
        db,
        session=session,
        session_id=session_id,
        enemies=enemies,
        check_combat_outcome_func=check_combat_outcome_func,
    )

    return DirectSpellResult(
        narration=narration,
        damage=result_damage,
        heal=result_heal,
        target_id=target_id,
        target_new_hp=target_new_hp,
        target_state=target_state,
        aoe_results=aoe_results,
        resurrection_results=resurrection_results,
        remaining_slots=new_slots,
        dice_detail=dice_detail,
        turn_state=spell_turn_state,
        next_turn_index=combat_obj.current_turn_index if combat_obj else 0,
        round_number=combat_obj.round_number if combat_obj else 1,
        is_concentration=spell.get("concentration", False),
        is_aoe=is_aoe,
        combat_over=combat_over,
        outcome=outcome,
        concentration_logs=concentration_logs,
        caster_state=_build_caster_state(
            caster,
            caster_id=caster_id,
            spell_slots=new_slots,
        ),
        spell_resource=spell_resource,
        target_results=target_results,
    )


def _build_caster_state(caster, *, caster_id: str, spell_slots: dict[str, Any]) -> dict[str, Any]:
    from services.concentration_identity_service import public_class_resources
    return {
        "target_id": str(caster_id),
        "entity_id": str(caster_id),
        "target_name": getattr(caster, "name", ""),
        "spell_slots": spell_slots,
        "class_resources": public_class_resources(caster),
        "concentration": getattr(caster, "concentration", None),
    }


def _resolve_direct_spell_targets(
    *,
    db,
    session,
    enemies: list[dict[str, Any]],
    is_aoe: bool,
    spell_type: str | None,
    target_id: str | None,
    target_ids: list[str] | None,
) -> list[str]:
    if is_aoe and spell_type == "damage":
        raw_ids = target_ids if target_ids is not None else ([target_id] if target_id else [])
        return list(raw_ids) if raw_ids else [
            enemy["id"] for enemy in enemies if enemy.get("hp_current", 0) > 0
        ]

    if is_aoe and spell_type in ("damage", "utility", "control"):
        raw_ids = target_ids if target_ids is not None else ([target_id] if target_id else [])
        return list(raw_ids) if raw_ids else [
            enemy["id"] for enemy in enemies if enemy.get("hp_current", 0) > 0
        ]

    if is_aoe and spell_type == "heal":
        if target_ids:
            return list(target_ids)
        roster = CharacterRoster(db, session)
        return [session.player_character_id] + roster.companion_ids()

    if (
        spell_type in ("damage", "heal")
        or (spell_type == "utility" and target_id)
    ) and (target_id or target_ids):
        resolved = target_id or (target_ids[0] if target_ids else None)
        return [resolved] if resolved else []

    return []


async def _maybe_check_combat_outcome(
    db,
    *,
    session,
    session_id: str,
    enemies: list[dict[str, Any]],
    check_combat_outcome_func: Callable[..., Any] | None,
) -> tuple[bool, str | None]:
    if check_combat_outcome_func is None:
        return False, None

    result = check_combat_outcome_func(
        db,
        session=session,
        session_id=session_id,
        enemies=enemies,
        check_combat_over=svc.check_combat_over,
    )
    return await result if hasattr(result, "__await__") else result
