from __future__ import annotations

from copy import deepcopy
from datetime import datetime
from typing import Any

from services.character_visibility import CharacterView, viewer_matches_character
from uuid import uuid4

from fastapi import HTTPException
from sqlalchemy.orm.attributes import flag_modified

from models.character import Character
from models.session import Session
from services.exploration_rules_service import (
    apply_trap_resolution_to_target,
    resolve_trap_trigger,
)
from services.feather_fall_service import (
    build_feather_fall_reaction_options,
    is_fall_damage_event,
)


PENDING_EXPLORATION_REACTION_KEY = "pending_exploration_reaction"


def maybe_create_feather_fall_prompt(
    *,
    session: Session,
    trap: dict[str, Any],
    target: Character,
    characters: list[Character],
    trigger_actor_user_id: str | None = None,
    operator_user_ids: dict[str, str | None] | None = None,
    resolution: dict[str, Any] | None = None,
) -> dict[str, Any] | None:
    """Roll a fall trap once and persist a private Feather Fall prompt when possible."""
    if not is_fall_damage_event(trap):
        return None

    resolution = resolution if resolution is not None else resolve_trap_trigger(trap, target)
    if int(resolution.get("final_damage") or 0) <= 0:
        return None

    fall_event = {
        **dict(trap or {}),
        "damage": resolution.get("final_damage", 0),
        "final_damage": resolution.get("final_damage", 0),
        "rolled_damage": resolution.get("rolled_damage", 0),
        "damage_type": resolution.get("damage_type"),
    }
    for caster in characters:
        reactor_user_id = operator_user_ids.get(str(caster.id)) if operator_user_ids is not None else _reaction_user_id(session, caster)
        if session.is_multiplayer and not reactor_user_id:
            continue
        options = build_feather_fall_reaction_options(
            caster,
            fall_event,
            targets=[target],
            component_others=[*characters, *((session.game_state or {}).get('enemies') or [])],
            session=session,
        )
        if not options:
            continue

        prompt = {
            "id": _pending_reaction_id(session, resolution, caster, target),
            "type": "feather_fall",
            "trigger": "fall_damage",
            "reactor_character_id": str(caster.id),
            "reactor_character_name": caster.name,
            "reactor_user_id": reactor_user_id,
            "target_character_id": str(target.id),
            "target_character_name": target.name,
            "trap_id": resolution.get("trap_id"),
            "trap_name": resolution.get("name") or resolution.get("trap_id") or "Trap",
            "damage_before": resolution.get("final_damage", 0),
            "damage_after": 0,
            "damage_prevented": resolution.get("final_damage", 0),
            "available_reactions": options,
            "options": feather_fall_choice_rows(options),
            "can_decline": True,
            "trap": deepcopy(trap),
            "trap_resolution": deepcopy(resolution),
            "trigger_actor_user_id": trigger_actor_user_id,
            "created_at": datetime.utcnow().isoformat() + "Z",
        }
        persist_pending_exploration_reaction(session, prompt)
        return project_exploration_reaction_prompt(
            prompt,
            viewer_character_id=str(caster.id),
            viewer_user_id=reactor_user_id,
        )

    return None


def persist_pending_exploration_reaction(session: Session, prompt: dict[str, Any]) -> None:
    game_state = dict(session.game_state or {})
    game_state[PENDING_EXPLORATION_REACTION_KEY] = deepcopy(prompt)
    session.game_state = game_state
    flag_modified(session, "game_state")


def clear_pending_exploration_reaction(session: Session) -> None:
    game_state = dict(session.game_state or {})
    if PENDING_EXPLORATION_REACTION_KEY not in game_state:
        return
    game_state.pop(PENDING_EXPLORATION_REACTION_KEY, None)
    session.game_state = game_state
    flag_modified(session, "game_state")


def pending_exploration_reaction(session: Session) -> dict[str, Any] | None:
    pending = (session.game_state or {}).get(PENDING_EXPLORATION_REACTION_KEY)
    return pending if isinstance(pending, dict) else None


def project_saved_exploration_response(session, response, *, viewer_user_id):
    """Keep historical results immutable; expose only their live choice descendant.

    The saved child receipts establish ancestry. A later unrelated prompt must
    never be inserted into an old response, even when it belongs to this user.
    Reading a receipt neither resolves a choice nor advances the world.
    """
    projected = project_exploration_logs(deepcopy(response), viewer_user_id=viewer_user_id)
    if 'exploration_reaction_prompt' not in projected:
        return projected
    expected = projected.get('exploration_reaction_prompt')
    expected_id = expected.get('id') if isinstance(expected, dict) else None
    from services.gameplay_domain import read_gameplay_state
    receipts = read_gameplay_state(session).adjudication.reactions
    current = pending_exploration_reaction(session)
    seen = set()
    live = None
    while expected_id and expected_id not in seen:
        seen.add(expected_id)
        receipt = receipts.get(expected_id)
        if receipt:
            child = (receipt.get('response') or {}).get('exploration_reaction_prompt')
            expected_id = child.get('id') if isinstance(child, dict) else None
        else:
            if current and current.get('id') == expected_id:
                live = current
            break
    projected['exploration_reaction_prompt'] = project_exploration_reaction_prompt(
        live, viewer_user_id=viewer_user_id)
    return projected


def project_exploration_logs(response, *, viewer_user_id):
    from api.deps import can_user_see_log_visibility

    if not isinstance(response, dict):
        return response
    projected = dict(response)
    for field in ('logs', 'skill_whispers'):
        if isinstance(projected.get(field), list):
            projected[field] = [entry for entry in projected[field]
                if isinstance(entry, dict) and can_user_see_log_visibility(entry.get('visibility'), viewer_user_id)]
    return projected


def feather_fall_expiration_pending(session):
    pending = pending_exploration_reaction(session)
    return pending if pending and pending.get('_feather_fall_expiration') else None


def project_exploration_reaction_prompt(
    prompt: dict[str, Any] | None,
    *,
    viewer_character_id: CharacterView = None,
    viewer_user_id: str | None = None,
) -> dict[str, Any] | None:
    if not isinstance(prompt, dict):
        return None
    if not _viewer_can_see_prompt(
        prompt,
        viewer_character_id=viewer_character_id,
        viewer_user_id=viewer_user_id,
    ):
        return None
    private = {'_concentration_check', '_world_banishment_return', '_world_absorb_counterspell', '_exploration_trap_absorb',
               '_exploration_feather_fall_counterspell', '_exploration_mage_armor_counterspell',
               '_feather_fall_group', '_feather_fall_expiration', '_exploration_trap_absorb_counterspell',
               '_world_return_feather_fall', '_exploration_sleep_counterspell', '_exploration_color_spray_counterspell',
               '_exploration_narrative_cantrip_counterspell',
               '_exploration_trap_shield', '_exploration_trap_shield_counterspell'}
    if prompt.get('_exploration_trap_absorb') or prompt.get('_exploration_trap_shield'):
        private.add('trap')
    if any(prompt.get(key) for key in ('_world_absorb_counterspell', '_exploration_trap_absorb_counterspell',
            '_exploration_trap_shield_counterspell', '_exploration_mage_armor_counterspell',
            '_exploration_sleep_counterspell', '_exploration_color_spray_counterspell',
            '_exploration_narrative_cantrip_counterspell')):
        private.add('instant_spell_id')
    return deepcopy({key: value for key, value in prompt.items() if key not in private})


def project_game_state_exploration_reaction(
    game_state: dict[str, Any],
    *,
    viewer_character_id: CharacterView = None,
    viewer_user_id: str | None = None,
) -> None:
    prompt = game_state.get(PENDING_EXPLORATION_REACTION_KEY)
    projected = project_exploration_reaction_prompt(
        prompt,
        viewer_character_id=viewer_character_id,
        viewer_user_id=viewer_user_id,
    )
    if projected:
        game_state[PENDING_EXPLORATION_REACTION_KEY] = projected
    else:
        game_state.pop(PENDING_EXPLORATION_REACTION_KEY, None)


async def refresh_exploration_spell_prompt(db, session, projected):
    """Refresh choices after the normal viewer filter, without changing the saved trigger."""
    from services.counterspell_cutting_words_service import CHECK_CHOICES
    if not projected or projected.get('type') not in {'shield', 'absorb_elements', 'feather_fall', 'counterspell', *CHECK_CHOICES}:
        return projected
    pending = pending_exploration_reaction(session) or {}
    if pending.get('id') != projected.get('id'):
        return projected
    if pending.get('_exploration_trap_shield'):
        from services.exploration_trap_shield_service import project_trap_shield_options
        from services.spell_component_service import session_component_others
        actor = await db.get(Character, pending['reactor_character_id'])
        options = project_trap_shield_options(session, actor, pending,
            component_others=await session_component_others(db, session)) if actor is not None else []
        return {**projected, 'options': options, 'available_reactions': deepcopy(options)}
    if pending.get('type') == 'absorb_elements':
        actor = await db.get(Character, pending['reactor_character_id'])
        options = await _exploration_absorb_options(db, session, actor, pending) if actor is not None else []
        return {**projected, 'options': options, 'available_reactions': deepcopy(options)}
    if pending.get('type') == 'feather_fall':
        actor = await db.get(Character, pending['reactor_character_id'])
        if actor is None:
            return {**projected, 'options': [], 'available_reactions': []}
        if pending.get('_world_return_feather_fall'):
            from services.world_banishment_return_fall import project_world_return_fall

            return {**projected, **await project_world_return_fall(db, session, actor, pending)}
        return await _refresh_feather_fall_choices(db, session, actor, pending, projected)
    if not any(pending.get(marker) for marker in ('_world_absorb_counterspell',
            '_exploration_trap_absorb_counterspell', '_exploration_trap_shield_counterspell',
            '_exploration_feather_fall_counterspell', '_exploration_mage_armor_counterspell',
            '_exploration_sleep_counterspell', '_exploration_color_spray_counterspell',
            '_exploration_narrative_cantrip_counterspell')):
        return projected
    actor = await db.get(Character, pending['reactor_character_id'])
    refreshed = {}
    if actor is not None and pending.get('_exploration_trap_absorb_counterspell'):
        from services.exploration_trap_absorb_counterspell import project_trap_absorb_counterspell
        refreshed = await project_trap_absorb_counterspell(db, session, actor, pending)
    elif actor is not None and pending.get('_exploration_trap_shield_counterspell'):
        from services.exploration_trap_shield_counterspell import project_trap_shield_counterspell
        refreshed = await project_trap_shield_counterspell(db, session, actor, pending)
    elif actor is not None and pending.get('_exploration_feather_fall_counterspell'):
        from services.exploration_feather_fall_counterspell import project_feather_counterspell
        refreshed = await project_feather_counterspell(db, session, actor, pending)
    elif actor is not None and any(pending.get(marker) for marker in ('_exploration_sleep_counterspell',
            '_exploration_color_spray_counterspell', '_exploration_narrative_cantrip_counterspell')):
        from services.exploration_sleep_counterspell import project_area_counterspell
        refreshed = await project_area_counterspell(db, session, actor, pending)
    elif actor is not None and pending.get('_exploration_mage_armor_counterspell'):
        from services.exploration_mage_armor_counterspell import project_armor_counterspell
        refreshed = await project_armor_counterspell(db, session, actor, pending)
    elif actor is not None:
        from services.world_banishment_absorb_counterspell import project_world_absorb_counterspell
        refreshed = await project_world_absorb_counterspell(db, session, actor, pending)
    options = refreshed.get('options', [])
    return {**projected, 'options': options,
            **({'available_reactions': deepcopy(options)} if 'available_reactions' in projected else {}),
            'context': refreshed.get('context', projected.get('context'))}


def feather_fall_choice_rows(options, *, group=False):
    ordinary_label = '施放羽落术' if group else 'Cast Feather Fall'
    choices = []
    multiple_rings = len({row['spell_slot_level'] for row in options if 'spell_slot_level' in row}) > 1
    for row in options:
        label = '施放精妙羽落术' if row.get('metamagic') else ordinary_label
        choice = {'type': 'feather_fall', 'label': label, 'cost': row['cost'], 'slot_level': row['slot_level']}
        if 'spell_slot_level' in row:
            choice['spell_slot_level'] = row['spell_slot_level']
            if multiple_rings:
                choice['label'] = f"{label} · {row['spell_slot_level']}环"
        if not group:
            choice['damage_prevented'] = row['damage_prevented']
        if row.get('metamagic'):
            choice.update(metamagic=row['metamagic'], effect=row['effect'])
        if row.get('feather_fall_source'):
            source = row['feather_fall_source']
            choice.update(label=f'{label} · 魔法学徒' if source == 'magic_initiate' else row['name'], feather_fall_source=source,
                resource_source=row['resource_source'], slot_level_number=row['slot_level_number'])
            if 'uses_remaining' in row:
                choice['uses_remaining'] = row['uses_remaining']
        choices.append(choice)
    return choices


def has_saved_feather_fall_injury(pending):
    """An explicit cast choice requires the original, unapplied trap resolution."""
    facts = pending.get('trap_resolution')
    return (isinstance(facts, dict) and facts.get('trap_id') == pending.get('trap_id')
        and str(facts.get('target_id') or '') == str(pending.get('target_character_id') or '')
        and facts.get('mutates_hp') is False and isinstance(facts.get('save'), dict)
        and isinstance(facts.get('damage_roll'), dict) and type(facts.get('final_damage')) is int
        and facts['final_damage'] > 0)


async def _refresh_feather_fall_choices(db, session, actor, pending, projected):
    from services.spell_component_service import session_component_others

    group = bool(pending.get('_feather_fall_group'))
    if group:
        from services.exploration_fall_group_service import _require
        try:
            frame = _require(session, pending)
        except HTTPException:
            return {**projected, 'options': [], 'available_reactions': []}
        event = frame['trap']
        targets = pending.get('falling_targets', [])[:5]
    else:
        event = {**(pending.get('trap') or {}), **(pending.get('trap_resolution') or {})}
        targets = [{'id': pending['target_character_id']}]
    options = build_feather_fall_reaction_options(actor, event, targets=targets,
        component_others=await session_component_others(db, session), session=session)
    if not group and not has_saved_feather_fall_injury(pending):
        ordinary = next((row for row in options if not row.get('feather_fall_source') and not row.get('metamagic')), None)
        options = [{key: value for key, value in ordinary.items() if key != 'spell_slot_level'}] if ordinary else []
    return {**projected, 'options': feather_fall_choice_rows(options, group=group), 'available_reactions': options}


async def _exploration_absorb_options(db, session, actor, pending):
    if pending.get('_exploration_trap_absorb'):
        from services.exploration_trap_absorb_service import _options, require_trap_absorb_origin
        from services.spell_component_service import session_component_others
        try:
            origin = require_trap_absorb_origin(session, actor, pending)
        except HTTPException:
            return []
        return _options(session, actor, origin['resolution'],
            await session_component_others(db, session), origin=origin)
    if identity := pending.get('_world_banishment_return'):
        from services.world_banishment_return_absorb import _options
        from services.world_banishment_return_service import journal
        event = journal(session)['events'].get(identity)
        if event and event.get('target_id') == str(actor.id) and event.get('waiting_prompt_id') == pending['id']:
            options, _ = await _options(db, session, event, actor, offer=event.get('absorb_offer') or {})
            return options
        return []
    return pending.get('options') or []


def resolve_pending_exploration_reaction(
    *,
    session: Session,
    reactor: Character,
    target: Character,
    accept: bool,
    component_others=(),
) -> dict[str, Any]:
    pending = pending_exploration_reaction(session)
    if not pending:
        raise ValueError("No pending exploration reaction.")
    if str(pending.get("reactor_character_id") or "") != str(reactor.id):
        raise ValueError("This character is not the pending reactor.")
    if str(pending.get("target_character_id") or "") != str(target.id):
        raise ValueError("Pending reaction target mismatch.")

    trap = pending.get("trap") if isinstance(pending.get("trap"), dict) else {}
    resolution = (
        pending.get("trap_resolution")
        if isinstance(pending.get("trap_resolution"), dict)
        else None
    )
    if resolution is None:
        resolution = resolve_trap_trigger(trap, target)

    if accept:
        result = apply_trap_resolution_to_target(
            resolution,
            target,
            trap=trap,
            feather_fall_caster=reactor,
            feather_fall_reaction_state={},
            component_others=component_others,
        )
    else:
        result = apply_trap_resolution_to_target(
            resolution,
            target,
            trap=trap,
        )
        result["reaction_declined"] = {
            "type": "feather_fall",
            "reactor_character_id": str(reactor.id),
            "reactor_character_name": reactor.name,
        }

    clear_pending_exploration_reaction(session)
    return result


def user_can_answer_exploration_reaction(
    prompt: dict[str, Any] | None,
    *,
    user_id: str,
    character_id: str | None,
    session: Session,
) -> bool:
    if not isinstance(prompt, dict):
        return False
    reactor_user_id = prompt.get("reactor_user_id")
    if reactor_user_id:
        return str(reactor_user_id) == str(user_id)
    if session.is_multiplayer:
        return False
    return (
        str(session.user_id or "") == str(user_id)
        or str(prompt.get("reactor_character_id") or "") == str(character_id or "")
    )


def _viewer_can_see_prompt(
    prompt: dict[str, Any],
    *,
    viewer_character_id: CharacterView,
    viewer_user_id: str | None,
) -> bool:
    reactor_character_id = prompt.get("reactor_character_id")
    reactor_user_id = prompt.get("reactor_user_id")
    return (
        viewer_matches_character(viewer_character_id, reactor_character_id)
    ) or (
        reactor_user_id is not None
        and viewer_user_id is not None
        and str(reactor_user_id) == str(viewer_user_id)
    )


def _reaction_user_id(session: Session, caster: Character) -> str | None:
    from services.gameplay_domain import controller_for
    control = controller_for(session, caster)
    if control.kind == "human":
        return control.user_id
    if not session.is_multiplayer and session.user_id:
        return str(session.user_id)
    return None


def _pending_reaction_id(
    session: Session,
    resolution: dict[str, Any],
    caster: Character,
    target: Character,
) -> str:
    pieces = [
        "explore",
        "feather_fall",
        str(session.id),
        str(resolution.get("trap_id") or "trap"),
        str(target.id),
        str(caster.id),
        str(uuid4()),
    ]
    return ":".join(pieces)
