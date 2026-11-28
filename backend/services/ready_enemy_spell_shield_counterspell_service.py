"""Resolve enemy spell defenses during a readied spell's movement parent."""
from contextlib import nullcontext
from copy import deepcopy
from uuid import uuid4

from fastapi import HTTPException

from models import Character
from schemas.instant_counterspell import InstantCounterWindow
from schemas.long_casting_reaction import LongCounterFrame
from schemas.ws_events import CombatUpdate
from services.banishment_world_service import present_in_scene
from services.combat_command_service import combat_receipt
from services.combat_death_save_service import turn_token
from services.combat_movement_frame_service import movement_frame
from services.combat_ready_spell_hit_service import FRAME
from services.combat_ready_trigger_service import (
    held_ordinary_ready_area, held_ordinary_ready_single_attack, ordinary_ready_spell_parent,
)
from services.combat_turn_state_service import get_turn_state, save_turn_state
from services.enemy_shield_counterspell_service import _clear_defense, _effect, _enemy
from services.instant_counterspell_service import advance, matches, prompt, record_resolution, save, windows
from services.ready_enemy_weapon_shield_service import matches_ready_movement, resuming_ready_movement
from services.ready_spell_defense_counterspell_service import movement_identity
from services.ready_weapon_shield_counterspell_service import _require_movement_receipts
from services.state_revision_service import mark_session_revision_changed


KIND = 'ready_enemy_spell_shield'
FLAG = 'ready_enemy_spell_shield_counterspell'
DRAG_FAMILIES = {'maneuver_drag', 'voluntary_drag'}
FORCED_AREA_FAMILIES = {'area', 'pushing', 'shove', 'linked_pushing', *DRAG_FAMILIES}
MULTI_TARGET_ABSORB_KEYS = {'acid_damage', 'area_damage'}


class ReadySpellOriginConflict(HTTPException):
    def __init__(self):
        super().__init__(409, '准备法术的原声明、移动或敌方回执已改变，请刷新。')


def _declaration(session, combat, ready):
    saved = ready['ready_declaration_origin']
    payload = saved.get('payload') or {}
    actor = str(ready['actor_id'])
    key = saved.get('key')
    if (not payload.get('request_id') or key != f"ready:{payload['request_id']}"
            or payload.get('combat_id') != str(combat.id) or payload.get('entity_id') != actor
            or payload.get('action_type') != 'spell' or payload.get('target_id') != str(ready['target_id'])):
        raise ReadySpellOriginConflict()
    origin = {'key': key, 'actor_id': actor, 'payload': deepcopy(payload)}
    row = combat_receipt(session, key)
    declared = ((row.response or {}).get('ready_action') or {}) if row else {}
    if not declared or any(ready.get(name) != value for name, value in declared.items()):
        raise ReadySpellOriginConflict()
    return origin


def _move_origins(combat, frame, owner):
    from api.combat.schemas import MoveRequest
    from services.combat_evasive_service import move_command_payload

    request = MoveRequest.model_validate(frame['request'])
    token = turn_token(combat)
    ai_movement = (get_turn_state(combat, owner).get('ai_attack_continuation') or {}).get('movement') or {}
    if (not request.request_id or request.request_id != ai_movement.get('request_id')
            or request.entity_id != owner or frame.get('turn_token') != token):
        raise ReadySpellOriginConflict()
    return [
        {'key': f'move:{request.request_id}', 'actor_id': owner, 'payload': move_command_payload(request)},
        {'key': f'ai-enemy-ready-spell-origin:{combat.id}:{token}', 'actor_id': owner,
            'payload': {'combat_id': str(combat.id), 'expected_turn_token': token}},
    ]


def _area_ready_parent(combat, ready, owner_id, *, require_scope=True):
    from services.combat_ready_trigger_service import area_ready_spell

    owner = str(owner_id)
    if (ready.get('ready_declaration_origin') and ready.get('_movement_owner_id') == owner
            and (not require_scope or matches_ready_movement(combat, owner, 0))
            and area_ready_spell(combat, ready)):
        return movement_frame(combat, owner, 0)
    return None


def _pushing_ready_parent(combat, ready, owner_id, *, require_scope=True):
    from services.combat_ready_trigger_service import pushing_ready_spell

    owner = str(owner_id)
    if (ready.get('ready_declaration_origin') and ready.get('_movement_owner_id') == owner
            and (not require_scope or matches_ready_movement(combat, owner, 0))
            and pushing_ready_spell(combat, ready)):
        return movement_frame(combat, owner, 0)
    return None


def _maneuver_drag_ready_parent(combat, ready, owner_id, *, require_scope=True):
    from services.combat_ready_trigger_service import maneuver_drag_ready_spell

    owner = str(owner_id)
    if (ready.get('ready_declaration_origin') and ready.get('_movement_owner_id') == owner
            and (not require_scope or matches_ready_movement(combat, owner, 0))
            and maneuver_drag_ready_spell(combat, ready)):
        return movement_frame(combat, owner, 0)
    return None


def _voluntary_drag_ready_parent(combat, ready, owner_id, *, require_scope=True):
    from services.combat_ready_trigger_service import voluntary_drag_ready_spell

    owner = str(owner_id)
    if (ready.get('ready_declaration_origin') and ready.get('_movement_owner_id') == owner
            and (not require_scope or matches_ready_movement(combat, owner, 0, ordinary=True))
            and voluntary_drag_ready_spell(combat, ready)):
        return movement_frame(combat, owner, 0)
    return None


def _shove_ready_parent(combat, ready, owner_id, *, require_scope=True):
    from services.combat_ready_trigger_service import shove_ready_spell

    owner = str(owner_id)
    if (ready.get('ready_declaration_origin') and ready.get('_movement_owner_id') == owner
            and (not require_scope or matches_ready_movement(combat, owner, 0))
            and shove_ready_spell(combat, ready)):
        return movement_frame(combat, owner, 0)
    return None


def _linked_pushing_ready_parent(combat, ready, owner_id, *, require_scope=True):
    from services.combat_linked_pushing_ready_service import linked_pushing_ready_spell

    owner, depth = str(owner_id), ready.get('_movement_depth', 0)
    if (type(depth) is int and depth > 0 and ready.get('ready_declaration_origin')
            and ready.get('_movement_owner_id') == owner
            and (not require_scope or matches_ready_movement(combat, owner, depth))
            and linked_pushing_ready_spell(combat, ready)):
        return movement_frame(combat, owner, depth)
    return None


def _forced_ready_parent(combat, ready, owner):
    area = _area_ready_parent(combat, ready, owner)
    if area is not None:
        return 'area', area
    pushing = _pushing_ready_parent(combat, ready, owner)
    if pushing is not None:
        return 'pushing', pushing
    drag = _maneuver_drag_ready_parent(combat, ready, owner)
    if drag is not None:
        return 'maneuver_drag', drag
    voluntary = _voluntary_drag_ready_parent(combat, ready, owner)
    if voluntary is not None:
        return 'voluntary_drag', voluntary
    shove = _shove_ready_parent(combat, ready, owner)
    if shove is not None:
        return 'shove', shove
    linked = _linked_pushing_ready_parent(combat, ready, owner)
    return ('linked_pushing', linked) if linked is not None else (None, None)


def _movement_missile_darts(ready, allocation):
    from services.combat_magic_missile_service import normalize_magic_missile_targets

    try:
        return normalize_magic_missile_targets(ready['spell_level'],
            [str(ready['target_id'])] if allocation is None else allocation)
    except HTTPException as exc:
        raise ReadySpellOriginConflict() from exc


def _acid_release_targets(ready, allocation):
    first = str(ready['target_id'])
    targets = [first] if allocation is None else allocation
    if (not isinstance(targets, list) or not 1 <= len(targets) <= 2 or targets[0] != first
            or any(not isinstance(target, str) or not target for target in targets)
            or len(set(targets)) != len(targets)):
        raise ReadySpellOriginConflict()
    return targets


def _ready_release_origin(combat, ready):
    from services.combat_acid_splash_service import held_ready_acid_splash
    from services.combat_ready_spell_targets_service import is_magic_missile_ready

    origin = ready.get('_ready_release_origin')
    acid = held_ready_acid_splash(ready)
    if ready.get('_ready_automatic_release') is True and not origin:
        if (acid or is_magic_missile_ready(ready)) and ready.get('_release_target_ids') is not None:
            raise ReadySpellOriginConflict()
        return None
    payload = (origin or {}).get('payload') or {}
    actor = str(ready['actor_id'])
    event = payload.get('pending_reaction_id')
    if (ready.get('_ready_automatic_release') or not event or origin.get('key') != f'reaction:{event}'
            or origin.get('actor_id') != actor or payload.get('character_id') != actor
            or payload.get('combat_id') != str(combat.id) or payload.get('reaction_type') != 'ready_spell'
            or payload.get('pending_spell_id') or payload.get('target_id') not in {None, str(ready['target_id'])}):
        raise ReadySpellOriginConflict()
    if (is_magic_missile_ready(ready)
            and ready.get('_release_target_ids') != _movement_missile_darts(ready, payload.get('ready_spell_target_ids'))):
        raise ReadySpellOriginConflict()
    if acid and ready.get('_release_target_ids') != _acid_release_targets(ready, payload.get('ready_spell_target_ids')):
        raise ReadySpellOriginConflict()
    from services.combat_ready_spell_targets_service import is_slow_ready
    if is_slow_ready(ready) and ready.get('_release_target_ids') != payload.get('ready_spell_target_ids'):
        raise ReadySpellOriginConflict()
    return deepcopy(origin)


def _require_area_before_roll(session, combat, ready, frame):
    from services.ready_weapon_shield_counterspell_service import require_area_weapon_roll_receipt

    pending = frame['pending']
    parent_id = frame['source']['caster_id']
    roll = require_area_weapon_roll_receipt(session, combat, parent_id, pending)
    confirm = frame['cast_state'].get('origin') or {}
    spell_id = pending['pending_spell_id']
    key = f'spell-confirm:{spell_id}'
    payload = confirm.get('payload') or {}
    if (confirm.get('source') != 'spell_confirm' or confirm.get('receipt_key') != key
            or confirm.get('pending_spell_id') != spell_id or payload.get('pending_spell_id') != spell_id
            or payload != pending.get('confirmation_payload')):
        raise ReadySpellOriginConflict()
    release = _ready_release_origin(combat, ready)
    origins = [_declaration(session, combat, ready), roll]
    # Automatic release can occur inside the first atomic confirmation itself.
    if release is not None or combat_receipt(session, key) is not None:
        origins.append({'key': key, 'actor_id': parent_id, 'payload': payload})
    if release is not None:
        origins.append(release)
    _require_movement_receipts(session, str(combat.id), origins)
    if release is not None:
        _require_ready_release_response(session, ready, release)


def _require_ready_release_response(session, ready, release):
    response = combat_receipt(session, release['key']).response
    effect = response.get('reaction_effect') or {}
    if (response.get('reaction_type') != 'ready_spell' or effect.get('type') != 'ready_trigger'
            or effect.get('accepted') is not True or effect.get('target_id') != str(ready['target_id'])):
        raise ReadySpellOriginConflict()


def _pushing_parent_origins(session, combat, owner, frame, *, allow_unwritten_damage=False):
    from api.combat.schemas import ReactionRequest
    from services.combat_reaction_command_service import reaction_command_payload

    pending, source = frame['pending'], frame['source']
    attack_id, attacker = source['pending_attack_id'], source['owner_id']
    maneuver = pending.get('maneuver') or {}
    origin = pending.get('_pushing_maneuver_origin') or {}
    event_id = f'hit_maneuver_{attack_id}'
    try:
        request = ReactionRequest.model_validate(origin.get('payload'))
    except ValueError as exc:
        raise ReadySpellOriginConflict() from exc
    if (frame.get('turn_token') != turn_token(combat) or pending.get('turn_token') != turn_token(combat)
            or maneuver.get('source_id') != attacker or maneuver.get('name') != 'pushing'
            or (maneuver.get('save_result') or {}).get('success') is not False
            or origin.get('key') != f'reaction:{event_id}' or origin.get('actor_id') != attacker
            or request.pending_reaction_id != event_id or request.reaction_type != 'pushing_attack'
            or request.combat_id != str(combat.id) or request.character_id != attacker
            or request.target_id != owner or request.maneuver_distance_ft != maneuver.get('distance_ft')
            or origin['payload'] != reaction_command_payload(request)):
        raise ReadySpellOriginConflict()
    damage = {'key': f'damage:{attack_id}', 'actor_id': attacker, 'payload': {'pending_attack_id': attack_id}}
    origins = [origin]
    if not allow_unwritten_damage or combat_receipt(session, damage['key']) is not None:
        origins.append(damage)
    _require_movement_receipts(session, str(combat.id), origins)
    accepted = combat_receipt(session, origin['key']).response
    if (accepted.get('reaction_type') != 'pushing_attack' or accepted.get('attack_maneuver_resolved') is not True
            or accepted.get('pending_attack_id') != attack_id or accepted.get('target_id') != owner):
        raise ReadySpellOriginConflict()
    return origins


def _require_pushing_before_roll(session, combat, ready, owner, frame):
    release = _ready_release_origin(combat, ready)
    _pushing_parent_origins(session, combat, owner, frame, allow_unwritten_damage=release is None)
    origins = [_declaration(session, combat, ready)]
    if release is not None:
        origins.append(release)
    _require_movement_receipts(session, str(combat.id), origins)
    if release is not None:
        _require_ready_release_response(session, ready, release)


def _maneuver_drag_origins(session, combat, owner, frame, *, allow_unwritten_move=False):
    from services.ready_weapon_shield_counterspell_service import _maneuver_parent_receipts

    damage, move = _maneuver_parent_receipts(combat, owner, frame)
    origins = [damage]
    # Delegated Ready can release during the original maneuver move request.
    if not allow_unwritten_move or combat_receipt(session, move['key']) is not None:
        origins.append(move)
    _require_movement_receipts(session, str(combat.id), origins)
    return [damage, move]


def _voluntary_drag_origin(session, combat, owner, frame, *, allow_unwritten_move=False):
    from api.combat.schemas import MoveRequest
    from services.combat_evasive_service import move_command_payload

    try:
        request = MoveRequest.model_validate(frame.get('request'))
    except ValueError as exc:
        raise ReadySpellOriginConflict() from exc
    combat_id, token = str(combat.id), turn_token(combat)
    if (not request.request_id or request.entity_id != owner or frame.get('turn_token') != token
            or request.combat_id not in {None, combat_id} or request.expected_turn_token not in {None, token}):
        raise ReadySpellOriginConflict()
    origin = {'key': f'move:{request.request_id}', 'actor_id': owner, 'payload': move_command_payload(request)}
    record = combat_receipt(session, origin['key'])
    # A delegated release can run before the opening public move writes its receipt.
    if record is not None or not allow_unwritten_move:
        _require_movement_receipts(session, combat_id, [origin])
        if record.response.get('entity_id') != owner:
            raise ReadySpellOriginConflict()
    return origin


def _has_drag_source(enemy, owner):
    from services.combat_grapple_rules_service import grapple_sources

    return bool(enemy and owner in grapple_sources(enemy.get('condition_durations')))


def _require_drag_before_roll(session, combat, ready, owner, frame, family):
    if not _has_drag_source(_enemy(session, str(ready['target_id'])), owner):
        raise ReadySpellOriginConflict()
    release = _ready_release_origin(combat, ready)
    origins = [_declaration(session, combat, ready)]
    if family == 'maneuver_drag':
        _maneuver_drag_origins(session, combat, owner, frame, allow_unwritten_move=release is None)
    else:
        _voluntary_drag_origin(session, combat, owner, frame, allow_unwritten_move=release is None)
    if release is not None:
        origins.append(release)
    _require_movement_receipts(session, str(combat.id), origins)
    if release is not None:
        _require_ready_release_response(session, ready, release)


def _require_shove_before_roll(session, combat, ready, frame):
    from services.combat_shove_ready_service import shove_ready_origin

    release = _ready_release_origin(combat, ready)
    origins = [_declaration(session, combat, ready)]
    shove_ready_origin(session, combat, frame)
    if release is not None:
        origins.append(release)
    _require_movement_receipts(session, str(combat.id), origins)
    if release is not None:
        _require_ready_release_response(session, ready, release)


def _linked_pushing_origins(session, combat, frame):
    from services.combat_linked_pushing_ready_service import linked_pushing_ready_origins

    origins = linked_pushing_ready_origins(session, combat, frame)
    moves = [origin['key'] for origin in origins if origin['key'].startswith('move:')]
    if len(moves) != 1:
        raise ReadySpellOriginConflict()
    return origins, moves[0]


def _require_linked_pushing_before_roll(session, combat, ready, frame):
    release = _ready_release_origin(combat, ready)
    _, move_key = _linked_pushing_origins(session, combat, frame)
    origins = [_declaration(session, combat, ready)]
    if release is not None:
        origins.append(release)
    _require_movement_receipts(session, str(combat.id), origins)
    if release is not None:
        _require_ready_release_response(session, ready, release)
    return move_key


def require_ready_spell_origin(session, combat, ready_action, target_id, *, required=False):
    from services.combat_acid_splash_service import held_ready_acid_splash
    owner = ready_action.get('_movement_owner_id')
    family, forced = _forced_ready_parent(combat, ready_action, owner)
    if (str(ready_action.get('target_id')) != str(target_id)
            or forced is None and not ordinary_ready_spell_parent(combat, ready_action, target_id)):
        if required:
            raise ReadySpellOriginConflict()
        return
    try:
        if family == 'area':
            _require_area_before_roll(session, combat, ready_action, forced)
            return
        if family == 'pushing':
            _require_pushing_before_roll(session, combat, ready_action, owner, forced)
            return
        if family in DRAG_FAMILIES:
            _require_drag_before_roll(session, combat, ready_action, owner, forced, family)
            return
        if family == 'shove':
            _require_shove_before_roll(session, combat, ready_action, forced)
            return
        if family == 'linked_pushing':
            return _require_linked_pushing_before_roll(session, combat, ready_action, forced)
        declaration = _declaration(session, combat, ready_action)
        frame = movement_frame(combat, owner, 0)
        if frame is None and held_ordinary_ready_area(ready_action):
            from services.combat_linked_pushing_ready_service import _borrowed_root

            frame = _borrowed_root(combat, owner)
        origins = [declaration, *(_move_origins(combat, frame, owner) if frame else [])]
        release = None
        if (held_ordinary_ready_area(ready_action) or held_ready_acid_splash(ready_action)
                or ((ready_action.get('spell_identity') or {}).get('spell_id') != '5e_2014:spell:fire-bolt'
                    and held_ordinary_ready_single_attack(ready_action))):
            release = _ready_release_origin(combat, ready_action)
            if release is not None:
                origins.append(release)
        _require_movement_receipts(session, str(combat.id), origins)
        if release is not None:
            _require_ready_release_response(session, ready_action, release)
    except ReadySpellOriginConflict:
        raise
    except HTTPException as exc:
        raise ReadySpellOriginConflict() from exc


def _ray_selection_origin(pending, combat, caster_id, target_id):
    choices = pending['ray_sequence'].get('reactions') or []
    selected = next((origin for origin in reversed(choices)
        if (origin.get('payload') or {}).get('reaction_type') == 'ray_target'), None)
    payload = (selected or {}).get('payload') or {}
    event_id = payload.get('pending_reaction_id')
    if (not event_id or not selected or selected.get('key') != f'reaction:{event_id}'
            or selected.get('actor_id') != caster_id or payload.get('character_id') != caster_id
            or payload.get('combat_id') != str(combat.id) or payload.get('target_id') != target_id):
        raise ReadySpellOriginConflict()
    return deepcopy(selected)


async def participants(db, session, window):
    context = window.cast_state
    caster = await db.get(Character, context['parent_id'])
    enemy = _enemy(session, window.caster_id)
    present = (caster is not None and str(caster.session_id) == str(session.id)
        and present_in_scene(caster, session) and enemy is not None
        and int(enemy.get('hp_current') or 0) > 0 and present_in_scene(enemy, session))
    if present and context.get('movement_family') in DRAG_FAMILIES:
        carrier = await db.get(Character, context['movement_owner_id'])
        dragged = _enemy(session, context['ready_target_id'])
        present = (carrier is not None and str(carrier.session_id) == str(session.id)
            and present_in_scene(carrier, session) and dragged is not None
            and present_in_scene(dragged, session))
    ready_target_id = context.get('ready_target_id', context['movement_owner_id'])
    if present and context.get('damage_key') in MULTI_TARGET_ABSORB_KEYS and ready_target_id != window.caster_id:
        mover = _enemy(session, ready_target_id)
        present = bool(mover and int(mover.get('hp_current') or 0) > 0 and present_in_scene(mover, session))
    return caster, enemy, present


def _detached_damage_defender(session, window, enemy):
    cast = window.cast_state
    ready_target_id = cast.get('ready_target_id', cast['movement_owner_id'])
    if cast.get('damage_key') not in MULTI_TARGET_ABSORB_KEYS or window.caster_id == ready_target_id:
        return False
    if enemy is not None:
        return not present_in_scene(enemy, session)
    return not any(str(row.get('id')) == window.caster_id for row in (session.game_state or {}).get('enemies', []))


def _matches_linked_movement(combat, owner, depth, saved, absent):
    from services.movement_rebuke_parent_service import snapshot

    top = movement_frame(combat, owner)
    if not top or top.get('depth', 0) != depth:
        return False
    try:
        current = snapshot(combat, owner, depth)
    except (HTTPException, KeyError):
        return False
    prior_positions = {(row['owner_id'], row['depth']): row['position'] for row in saved['frames']}
    for row in current['frames']:
        if row['owner_id'] in absent and row['position'] is None:
            row['position'] = prior_positions.get((row['owner_id'], row['depth']))
    return current == saved


def parent_matches(combat, window, *, absent=()):
    context = window.cast_state
    caster_id, owner = context['parent_id'], context['movement_owner_id']
    if get_turn_state(combat, caster_id).get(FRAME) != context['parent_frame']:
        return False
    positions = combat.entity_positions or {}
    saved_positions = {caster_id: context['caster_position'], window.caster_id: context['target_position'],
        owner: context.get('movement_position', context['target_position'])}
    if context.get('movement_family') in DRAG_FAMILIES:
        saved_positions[context['ready_target_id']] = context['ready_target_position']
    if any(positions.get(identity) != saved
            and not (identity in absent and positions.get(identity) is None)
            for identity, saved in saved_positions.items()):
        return False
    family, depth = context.get('movement_family'), context['movement_depth']
    frame = movement_frame(combat, owner, depth)
    if 'movement_parent' in context:
        if family == 'linked_pushing':
            return _matches_linked_movement(combat, owner, depth, context['movement_parent'], absent)
        return movement_identity(frame) == context['movement_parent']
    if family == 'area':
        return bool(_area_ready_parent(combat, context['parent_frame']['ready_action'], owner, require_scope=False))
    if family == 'pushing':
        return bool(_pushing_ready_parent(combat, context['parent_frame']['ready_action'], owner, require_scope=False))
    if family == 'maneuver_drag':
        return bool(_maneuver_drag_ready_parent(combat, context['parent_frame']['ready_action'], owner, require_scope=False))
    if family == 'voluntary_drag':
        return bool(_voluntary_drag_ready_parent(combat, context['parent_frame']['ready_action'], owner, require_scope=False))
    if family == 'shove':
        return bool(_shove_ready_parent(combat, context['parent_frame']['ready_action'], owner, require_scope=False))
    if family == 'linked_pushing':
        return bool(_linked_pushing_ready_parent(combat, context['parent_frame']['ready_action'], owner, require_scope=False))
    return bool(frame and frame.get('kind') is None and frame.get('phase') == 'ready'
        or matches_ready_movement(combat, owner, 0, ordinary=True))


def owns_request(session, state, req):
    pending = state.get('pending_spell_reaction') or {}
    if pending.get('pending_reaction_id') != req.pending_reaction_id:
        return False
    window = windows(session).get(pending.get('instant_spell_id'))
    return bool(window and window.cast_state.get('parent_kind') == KIND)


def bind_movement(session, combat, reaction_prompt):
    if not (reaction_prompt or {}).get(FLAG):
        return
    window = windows(session).get(reaction_prompt.get('instant_spell_id'))
    if (not window or window.cast_state.get('parent_kind') != KIND
            or window.reaction_id != reaction_prompt.get('pending_reaction_id')):
        raise ReadySpellOriginConflict()
    context = window.cast_state
    owner, caster_id = context['movement_owner_id'], context['parent_id']
    depth = context['movement_depth']
    frame = movement_frame(combat, owner, depth) or {}
    entries = frame.get('ready_actions') or []
    family = context.get('movement_family')
    expected_kind = {'area': 'area_push', 'pushing': 'pushing', 'linked_pushing': 'pushing',
        'maneuver_drag': 'reaction', 'shove': 'shove'}.get(family)
    ready_target = context.get('ready_target_id', owner)
    if (not parent_matches(combat, window) or frame.get('kind') != expected_kind
            or frame.get('phase') != 'ready'
            or not entries or not entries[-1].get('awaiting_damage')
            or entries[-1].get('actor_id') != caster_id or entries[-1].get('target_id') != ready_target):
        raise ReadySpellOriginConflict()
    children = [*frame.get('child_receipts', []), *frame.get('protection_receipts', [])]
    bound = frame.get('bound_parent_receipts', []) if family else []
    if family == 'linked_pushing':
        from services.movement_rebuke_parent_service import chain, snapshot

        for _, parent in chain(combat, owner, depth)[1:]:
            children.extend([*parent.get('child_receipts', []), *parent.get('protection_receipts', [])])
            bound = [*bound, *parent.get('bound_parent_receipts', [])]
    if family == 'pushing':
        from services.combat_active_aftermath_service import FRAME as AFTERMATH

        attack_owner = frame['source']['owner_id']
        aftermath = get_turn_state(combat, attack_owner).get(AFTERMATH) or {}
        if ((aftermath.get('pending') or {}).get('pending_attack_id') != frame['source']['pending_attack_id']
                or aftermath.get('combat_id') != str(combat.id) or aftermath.get('turn_token') != turn_token(combat)):
            raise ReadySpellOriginConflict()
        children.extend(aftermath.get('receipts', []))
        children = [{field: origin[field] for field in ('key', 'actor_id', 'payload')} for origin in children]
    if context.get('ray_selection') and context['ray_selection'] not in [*children, *bound]:
        raise ReadySpellOriginConflict()
    if family or context.get('ordinary_single_attack') or context.get('damage_key') in MULTI_TARGET_ABSORB_KEYS:
        release = _ready_release_origin(combat, context['parent_frame']['ready_action'])
        if release is not None and release not in children:
            raise ReadySpellOriginConflict()
    if family:
        if family == 'area':
            from services.ready_weapon_shield_counterspell_service import (
                _area_weapon_parent_receipts, require_area_weapon_parent_receipts,
            )

            require_area_weapon_parent_receipts(session, combat, owner, frame)
            parents = _area_weapon_parent_receipts(combat, owner, frame)
        elif family == 'pushing':
            parents = _pushing_parent_origins(session, combat, owner, frame)
        elif family == 'maneuver_drag':
            parents = _maneuver_drag_origins(session, combat, owner, frame)
        elif family == 'voluntary_drag':
            parents = [_voluntary_drag_origin(session, combat, owner, frame)]
        elif family == 'shove':
            from services.combat_shove_ready_service import shove_ready_origin

            parents = [shove_ready_origin(session, combat, frame)]
        else:
            parents, move_key = _linked_pushing_origins(session, combat, frame)
            if move_key != context.get('linked_pushing_move_receipt'):
                raise ReadySpellOriginConflict()
        origins = [context['declaration'], *parents, *bound, *children]
        origins = list({origin['key']: deepcopy(origin) for origin in origins}.values())
        _require_movement_receipts(session, str(combat.id), origins)
        parent_state = snapshot(combat, owner, depth) if family == 'linked_pushing' else movement_identity(frame)
        context.update(movement_parent=parent_state, movement_receipts=origins)
        context[f'{family}_origin_bound'] = True
        save(session, window)
        return
    move, ai = _move_origins(combat, frame, owner)
    origins = [context['declaration'], move]
    if combat_receipt(session, ai['key']):
        ai_state = get_turn_state(combat, owner).get('ai_attack_continuation') or {}
        if (ai_state.get('movement') or {}).get('request_id') != frame['request']['request_id']:
            raise ReadySpellOriginConflict()
        origins.append(ai)
    origins.extend(deepcopy(children))
    _require_movement_receipts(session, str(combat.id), origins)
    context.update(movement_parent=movement_identity(frame), movement_receipts=origins,
        ai_origin_bound=any(origin['key'] == ai['key'] for origin in origins))
    save(session, window)


async def require_origin_receipt(db, session, combat, window):
    from services.combat_banishment_service import is_banished
    caster, enemy, _ = await participants(db, session, window)
    context = window.cast_state
    owner = context['movement_owner_id']
    family = context.get('movement_family')
    participants_by_id = {context['parent_id']: caster, window.caster_id: enemy}
    if family in DRAG_FAMILIES:
        participants_by_id[owner] = await db.get(Character, owner)
        participants_by_id[context['ready_target_id']] = _enemy(session, context['ready_target_id'])
    elif owner != window.caster_id:
        participants_by_id[owner] = _enemy(session, owner)
    absent = {identity for identity, entity in participants_by_id.items() if is_banished(entity)}
    if _detached_damage_defender(session, window, enemy):
        absent.add(window.caster_id)
    if not context.get(f'{family or "ai"}_origin_bound') or not parent_matches(combat, window, absent=absent):
        raise ReadySpellOriginConflict()
    if context.get('defense') == 'absorb_elements':
        ready_frame = context['parent_frame']
        parent = ready_frame['context']
        pending = parent['pending']
        if _ready_absorb_checkpoint(ready_frame['ready_action'], ready_frame['spell'],
                window.caster_id, pending.get('attack_roll'), parent,
                pending.get(context['damage_key'])) != context['damage_key']:
            raise ReadySpellOriginConflict()
    if family == 'area':
        from services.ready_weapon_shield_counterspell_service import require_area_weapon_parent_receipts

        require_area_weapon_parent_receipts(session, combat, owner, movement_frame(combat, owner, 0))
    elif family == 'pushing':
        _pushing_parent_origins(session, combat, owner, movement_frame(combat, owner, 0))
    elif family == 'maneuver_drag':
        _maneuver_drag_origins(session, combat, owner, movement_frame(combat, owner, 0))
    elif family == 'voluntary_drag':
        _voluntary_drag_origin(session, combat, owner, movement_frame(combat, owner, 0))
        dragged_id = context['ready_target_id']
        if (not absent.intersection({owner, dragged_id})
                and not _has_drag_source(participants_by_id[dragged_id], owner)):
            raise ReadySpellOriginConflict()
    elif family == 'shove':
        from services.combat_shove_ready_service import shove_ready_origin

        shove_ready_origin(session, combat, movement_frame(combat, owner, 0))
    elif family == 'linked_pushing':
        frame = movement_frame(combat, owner, context['movement_depth'])
        _, move_key = _linked_pushing_origins(session, combat, frame)
        if move_key != context.get('linked_pushing_move_receipt'):
            raise ReadySpellOriginConflict()
    _require_movement_receipts(session, window.combat_id, context['movement_receipts'])


def _settle(db, session, combat, window, enemy, outcome):
    save(session, window, remove=True)
    _clear_defense(combat, window)
    window.outcome = outcome
    record_resolution(db, session, window)
    effect = _ready_defense_effect(window, outcome=outcome)
    if outcome == 'resolved':
        if window.cast_state.get('defense') == 'absorb_elements':
            from services.enemy_absorb_elements_service import apply_enemy_absorb

            effect.update(apply_enemy_absorb(session, combat, enemy, window.cast_state['payment']))
        else:
            from services.enemy_shield_service import apply_enemy_shield

            apply_enemy_shield(session, combat, enemy, window.cast_state['payment']['slot_level'])
    mark_session_revision_changed(session)
    return effect


def _ready_defense_effect(window, *, outcome):
    if window.cast_state.get('defense') != 'absorb_elements':
        return {**_effect(window, outcome=outcome), 'source': 'enemy_ready_spell'}
    cast, payment = window.cast_state, window.cast_state['payment']
    effect = {'type': 'absorb_elements', 'source': 'enemy_ready_spell', 'reactor_id': window.caster_id,
        'reactor_name': cast['actor_name'], 'spell_slot_level': payment['slot_level'],
        'slot_used': payment['slot_used'], 'damage_type': payment['damage_type'],
        'counterspelled': outcome == 'countered', 'cancelled': outcome == 'cancelled'}
    if cast.get('ray_index'):
        effect['ray_index'] = cast['ray_index']
    if cast.get('damage_key') == 'acid_damage':
        effect['acid_target_id'] = window.caster_id
    if 'original_damage' in payment:
        effect['original_damage'] = payment['original_damage']
        if outcome in {'resolved', 'countered'}:
            reduced = payment['reduced_damage'] if outcome == 'resolved' else effect['original_damage']
            effect.update(reduced_damage=reduced, damage_prevented=effect['original_damage'] - reduced)
    return effect


def _save_ready_absorb_effect(pending, damage_key, effect):
    from services.enemy_spell_shield_counterspell_service import ABSORB_EFFECTS

    checkpoint = pending[damage_key]
    checkpoint['enemy_absorb_effect'] = deepcopy(effect)
    if (damage_key, effect.get('cancelled_action')) in {
            ('area_damage', 'area_spell_target'), ('acid_damage', 'acid_spell_target')}:
        checkpoint['enemy_absorb_target_absent'] = True
    pending.setdefault(ABSORB_EFFECTS, []).append(deepcopy(effect))


def _ready_absorb_checkpoint(ready_action, spell, enemy_id, attack_roll, context, checkpoint):
    from services.combat_acid_splash_service import active_acid_damage_checkpoint, held_ready_acid_splash, is_acid_splash
    from services.combat_ray_spell_service import active_ray_absorb_index, is_ray_spell
    from services.enemy_spell_shield_counterspell_service import active_area_damage_checkpoint

    pending = context.get('pending') or {}
    origin = (context.get('cast_state') or {}).get('origin') or {}
    area = bool(pending.get('area_sequence'))
    acid = bool(pending.get('acid_sequence'))
    ray = bool(pending.get('ray_sequence'))
    key = 'area_damage' if area else 'acid_damage' if acid else 'ray_damage' if ray else 'single_damage'
    if (not isinstance(checkpoint, dict) or checkpoint is not pending.get(key)
            or origin.get('source') != 'ready_spell' or origin.get('caster_id') != str(ready_action.get('actor_id'))
            or origin.get('ready_action') != ready_action or not pending.get('slot_already_consumed')
            or not checkpoint.get('rolled') or checkpoint.get('resolved') or checkpoint.get('application')
            or checkpoint.get('enemy_absorb_effect')
            or not isinstance(checkpoint.get('components'), list) or not checkpoint['components']):
        return None
    if area:
        saved = ready_action.get('area_cast_snapshot') or {}
        return key if (held_ordinary_ready_area(ready_action)
            and pending.get('cast_costs_paid') and pending.get('area_spell_policy') == ready_action['area_spell_policy']
            and pending.get('area_cast_snapshot') == saved
            and pending.get('spell_level') == saved.get('spell_level')
            and (saved.get('spell') or {}).get('name_en') == spell.get('name_en')
            and not checkpoint.get('enemy_absorb_target_absent')
            and active_area_damage_checkpoint(pending, checkpoint, enemy_id)) else None
    if acid:
        return key if (held_ready_acid_splash(ready_action) and is_acid_splash(spell)
            and pending.get('cast_costs_paid') and pending.get('spell_level') == 0
            and pending.get('target_ids') == _acid_release_targets(ready_action, ready_action.get('_release_target_ids'))
            and active_acid_damage_checkpoint(pending, checkpoint, enemy_id)) else None
    if (pending.get('target_ids') != [enemy_id] or pending.get('attack_roll') != attack_roll
            or (attack_roll or {}).get('hit') is not True):
        return None
    if ray:
        return key if is_ray_spell(spell) and active_ray_absorb_index(pending, enemy_id, checkpoint) is not None else None
    if spell.get('name_en') == 'Ray of Frost':
        saved = ready_action.get('single_cast_snapshot')
        if not saved or pending.get('single_cast_snapshot') != saved or saved.get('spell') != spell:
            return None
    single = pending.get('single_attack') or {}
    return key if single.get('target_id') == enemy_id and single.get('hit_id') else None


async def stage_enemy_ready_spell_shield(db, *, session, combat, caster_id, caster_name, ready_action,
        spell, spell_name, enemy_id, attack_roll, context, magic_missile=False):
    return await _stage_enemy_ready_spell_defense(db, session=session, combat=combat,
        caster_id=caster_id, caster_name=caster_name, ready_action=ready_action, spell=spell,
        spell_name=spell_name, enemy_id=enemy_id, attack_roll=attack_roll, context=context,
        magic_missile=magic_missile)


async def stage_enemy_ready_spell_absorb(db, *, session, combat, caster_id, caster_name, ready_action,
        spell, spell_name, enemy_id, attack_roll, context, damage_checkpoint):
    key = _ready_absorb_checkpoint(ready_action, spell, enemy_id, attack_roll, context, damage_checkpoint)
    if key is not None:
        return await _stage_enemy_ready_spell_defense(db, session=session, combat=combat,
            caster_id=caster_id, caster_name=caster_name, ready_action=ready_action, spell=spell,
            spell_name=spell_name, enemy_id=enemy_id, attack_roll=attack_roll, context=context,
            absorb_damage_key=key)


async def _stage_enemy_ready_spell_defense(db, *, session, combat, caster_id, caster_name, ready_action,
        spell, spell_name, enemy_id, attack_roll, context, magic_missile=False, absorb_damage_key=None):
    from services.combat_magic_missile_service import is_magic_missile, missile_shield_offered, missile_target
    from services.combat_ray_spell_service import is_focused_ray_target, is_ray_spell, is_selected_ready_ray
    from services.combat_reaction_service import character_knows_shield
    from services.combat_ready_spell_hit_service import (
        ReadySpellHitPending, save_ready_spell_hit_frame, wait_enemy_ready_spell_hit,
    )
    from services.combat_ready_trigger_service import is_ordinary_ready_single_attack
    from services.combat_spell_reference_service import execution_identity_fields
    from services.enemy_shield_service import enemy_shield_payment_choice, pay_enemy_shield
    from services.spell_component_service import session_component_others

    owner = ready_action.get('_movement_owner_id')
    fire_bolt = spell.get('name_en') == 'Fire Bolt'
    ray_spell = is_ray_spell(spell)
    family, forced = _forced_ready_parent(combat, ready_action, owner)
    area_absorb = absorb_damage_key == 'area_damage'
    acid_absorb = absorb_damage_key == 'acid_damage'
    save_absorb = area_absorb or acid_absorb
    if spell.get('rules_version', '5e_2014') != '5e_2014':
        return None
    if forced is None and not ordinary_ready_spell_parent(combat, ready_action, owner):
        return None
    if area_absorb and forced is not None and family not in FORCED_AREA_FAMILIES:
        return None
    if acid_absorb and forced is not None:
        return None
    pending = context.get('pending') or context
    single_attack = fire_bolt
    if not (fire_bolt or magic_missile or ray_spell or save_absorb):
        if (forced is not None or not held_ordinary_ready_single_attack(ready_action)
                or not is_ordinary_ready_single_attack(spell_name, spell)):
            return None
        identity = execution_identity_fields(spell_name, spell)['spell_identity']
        single_attack = (ready_action.get('spell_identity') == identity
            and pending.get('target_ids') == [enemy_id] and pending.get('attack_roll') == attack_roll
            and not any(pending.get(key) for key in (
                'area_plan', 'ray_sequence', 'magic_missile_plan', 'missile_sequence',
                'acid_sequence', 'fire_bolt_object_plan')))
        if not single_attack:
            return None
    ready_target_id = str(ready_action['target_id']) if family in DRAG_FAMILIES else owner
    ray_selection = None
    if magic_missile:
        if not is_magic_missile(spell_name, spell) or not missile_shield_offered(pending, enemy_id):
            return None
        if forced is not None:
            darts = _movement_missile_darts(ready_action, ready_action.get('_release_target_ids'))
            sequence, plan = pending['missile_sequence'], pending.get('magic_missile_plan') or {}
            targets = list(dict.fromkeys(darts))
            if (darts[0] != ready_target_id or plan.get('version') != 2 or plan.get('spell_level') != ready_action['spell_level']
                    or plan.get('dart_target_ids') != darts or plan.get('target_ids') != targets
                    or sequence.get('darts') != darts or sequence.get('targets') != targets
                    or 'shared_damage' in sequence or missile_target(pending) != enemy_id):
                raise ReadySpellOriginConflict()
    elif not save_absorb:
        if not (attack_roll or {}).get('hit'):
            return None
        if ray_spell and is_selected_ready_ray(pending, enemy_id) and ready_action.get('ray_targeting') == 'sequential':
            if pending['ray_sequence']['index']:
                ray_selection = _ray_selection_origin(pending, combat, caster_id, enemy_id)
            elif ready_target_id != enemy_id:
                return None
        elif ready_target_id != enemy_id or not (single_attack or ray_spell and is_focused_ray_target(pending, enemy_id)):
            return None
    linked_move_receipt = require_ready_spell_origin(session, combat, ready_action, ready_target_id,
        required=save_absorb)
    enemy = _enemy(session, enemy_id)
    ready_target = enemy if ready_target_id == enemy_id else _enemy(session, ready_target_id)
    caster = await db.get(Character, caster_id)
    positions = combat.entity_positions or {}
    if (not enemy or not ready_target or not caster
            or not present_in_scene(caster, session)
            or not all(identity in positions for identity in (caster_id, enemy_id, owner, ready_target_id))):
        return None
    others = await session_component_others(db, session)
    title = '护盾术'
    if absorb_damage_key:
        from services.enemy_absorb_elements_service import enemy_absorb_payment_choice, pay_enemy_absorb

        choice = enemy_absorb_payment_choice(session, combat, enemy, pending[absorb_damage_key]['components'],
            component_others=others)
        if choice is None:
            return None
        if family is None and single_attack and fire_bolt and not ray_spell:
            release = _ready_release_origin(combat, ready_action)
            if release is not None:
                _require_movement_receipts(session, str(combat.id), [release])
                _require_ready_release_response(session, ready_action, release)
        payment = pay_enemy_absorb(session, combat, enemy, choice, component_others=others)
        title = '吸收元素'
    else:
        if not character_knows_shield(enemy):
            return None
        choice = enemy_shield_payment_choice(session, combat, enemy, attack_roll,
            component_others=others, magic_missile=magic_missile)
        if choice is None:
            return None
        payment = pay_enemy_shield(session, combat, enemy, choice, component_others=others)
    mark_session_revision_changed(session)
    identity = str(uuid4())
    previous = get_turn_state(combat, caster_id).get(FRAME)
    ray_sequence = pending.get('ray_sequence')
    damage = sum(ray['damage'] for ray in (ray_sequence or {}).get('results', []))
    actor = save_ready_spell_hit_frame(combat, caster_id=caster_id, target_id=ready_target_id, ready_action=ready_action,
        spell=spell, context=context, pending_reaction_id=identity, damage=damage)
    enemy_state = get_turn_state(combat, enemy_id)
    enemy_state['pending_defense_cast'] = {'counterspell_id': identity}
    save_turn_state(combat, enemy_id, enemy_state)
    window = InstantCounterWindow(engine='defense', combat_id=str(combat.id), turn_token=turn_token(combat),
        caster_id=enemy_id, pending_spell_id=identity,
        pending_snapshot={'ready_spell_hit_owner_id': caster_id, 'movement_owner_id': owner},
        cast_state={'parent_kind': KIND, 'parent_id': caster_id, 'parent_frame': deepcopy(actor[FRAME]),
            'movement_owner_id': owner, 'movement_depth': ready_action.get('_movement_depth', 0),
            'actor_name': enemy['name'], 'payment': payment,
            **({'movement_family': family} if family else {}),
            **({'ordinary_single_attack': True} if single_attack and (not fire_bolt or absorb_damage_key) else {}),
            **({'defense': 'absorb_elements', 'damage_key': absorb_damage_key}
                if absorb_damage_key else {}),
            **({'ray_index': ray_sequence['index'] + 1} if absorb_damage_key and ray_sequence else {}),
            **({'area_spell_receipt': forced['cast_state']['origin']['receipt_key']}
                if family == 'area' and (magic_missile or ray_spell or absorb_damage_key) else {}),
            **({'pushing_damage_receipt': f"damage:{forced['source']['pending_attack_id']}"}
                if family == 'pushing' else {}),
            **({'maneuver_move_receipt': f"reaction:{forced['source']['prompt']['pending_reaction_id']}"}
                if family == 'maneuver_drag' else {}),
            **({'voluntary_move_receipt': f"move:{forced['request']['request_id']}"}
                if family == 'voluntary_drag' else {}),
            **({'shove_move_receipt': forced['source']['receipt_key']} if family == 'shove' else {}),
            **({'linked_pushing_move_receipt': linked_move_receipt} if family == 'linked_pushing' else {}),
            **({'ready_target_id': ready_target_id, 'ready_target_position': deepcopy(positions[ready_target_id])}
                if family in DRAG_FAMILIES else {}),
            'declaration': _declaration(session, combat, ready_action),
            'caster_position': deepcopy(positions[caster_id]), 'target_position': deepcopy(positions[enemy_id]),
            'movement_position': deepcopy(positions[owner]),
            **({'ray_selection': ray_selection} if ray_selection else {})},
        stack=[LongCounterFrame(id=str(uuid4()), caster_id=enemy_id, side='enemy',
            spell_name=title, spell_level=payment['slot_level'])])
    save(session, window)
    await advance(db, session, combat, window)
    if window.reactor_id:
        reactor = await db.get(Character, window.reactor_id)
        result = await wait_enemy_ready_spell_hit(db, combat=combat, caster_id=caster_id, caster_name=caster_name,
            ready_action=ready_action, spell_name=spell_name, enemy=ready_target, attack_roll=attack_roll,
            reaction_prompt=prompt(window, reactor), shield_enemy_name=enemy['name'], ray_sequence=ray_sequence,
            **({'defense_spell_name': title} if absorb_damage_key else {}))
        raise ReadySpellHitPending(result)
    state = get_turn_state(combat, caster_id)
    if previous is None:
        state.pop(FRAME, None)
    else:
        state[FRAME] = previous
    save_turn_state(combat, caster_id, state)
    effect = _settle(db, session, combat, window, _enemy(session, enemy_id), window.outcome)
    if absorb_damage_key:
        _save_ready_absorb_effect(pending, absorb_damage_key, effect)
    return effect


async def continue_cast(db, session, combat, window):
    from api.combat.schemas import ReactionRequest
    from services.combat_banishment_service import is_banished
    from services.combat_move_continuation_service import (
        finish_movement_reaction, movement_waiting_prompt, ready_enemy_spell_movement_child,
    )
    from services.combat_reaction_command_service import project_pending_reactions
    from services.combat_ready_spell_hit_service import continue_ready_spell_choice

    cast = window.cast_state
    absorb = cast.get('defense') == 'absorb_elements'
    family = cast.get('movement_family')
    caster, enemy, present = await participants(db, session, window)
    closing = bool(cast.get('closing_combat') or not session.combat_active)
    valid = present and matches(session, combat, window) and not closing
    if window.reactor_id:
        reactor = await db.get(Character, window.reactor_id)
        waiting = prompt(window, reactor)
        effect = _ready_defense_effect(window, outcome=None)
    else:
        waiting = None
        outcome = window.outcome if valid else 'cancelled'
        effect = _settle(db, session, combat, window, enemy, outcome)
        if outcome == 'cancelled':
            owner = cast['movement_owner_id']
            ready_target_id = cast.get('ready_target_id', owner)
            mover = _enemy(session, ready_target_id) if ready_target_id != window.caster_id else None
            carrier = await db.get(Character, owner) if family in DRAG_FAMILIES else None
            lost_ray_target = (cast.get('ray_selection') and is_banished(enemy) and caster is not None
                and present_in_scene(caster, session) and mover is not None and present_in_scene(mover, session)
                and (family not in DRAG_FAMILIES
                    or carrier is not None and present_in_scene(carrier, session)))
            lost_damage_target = (_detached_damage_defender(session, window, enemy)
                and caster is not None and str(caster.session_id) == str(session.id)
                and present_in_scene(caster, session) and mover is not None
                and int(mover.get('hp_current') or 0) > 0 and present_in_scene(mover, session)
                and (family not in DRAG_FAMILIES
                    or carrier is not None and present_in_scene(carrier, session)))
            if lost_damage_target:
                effect['cancelled_action'] = ('acid_spell_target' if cast['damage_key'] == 'acid_damage' else 'area_spell_target')
            else:
                effect['cancelled_action'] = 'ray_spell' if lost_ray_target else 'spell_hit'
    if waiting and family == 'area':
        from services.combat_area_push_continuation_service import refresh_area_ready_spell_shield_wait

        return await refresh_area_ready_spell_shield_wait(db, session, combat, window, waiting, effect)
    if closing or caster is None or not window.choices:
        state = get_turn_state(combat, cast['parent_id'])
        if state.get(FRAME) == cast['parent_frame']:
            state.pop(FRAME)
            save_turn_state(combat, cast['parent_id'], state)
        ended = {'action': 'reaction', 'reaction_effect': effect, 'damage': 0,
            'pending_counterspell': False, 'pending_defense': False, 'pending_movement': False,
            'combat_over': closing, 'narration': '原准备法术的等待已结束。'}
        return ended, CombatUpdate(**ended)

    request = ReactionRequest(**window.choices[-1]['payload'])
    character = await db.get(Character, request.character_id)

    async def resume(_session_id, _request, _db, _user):
        if waiting:
            return {'action': 'reaction', 'reaction_type': request.reaction_type, 'reaction_resolved': True,
                'pending_reaction_id': request.pending_reaction_id, 'pending_counterspell': True,
                'pending_defense': True, 'pending_save': True, 'reaction_prompt': waiting,
                'reaction_effect': effect, 'narration': (
                    '敌方吸收元素等待反制，原准备法术保持暂停。' if absorb
                    else '敌方护盾术等待反制，原准备法术保持暂停。')}
        parent = deepcopy(cast['parent_frame'])
        if absorb:
            _save_ready_absorb_effect(parent['context']['pending'], cast['damage_key'], effect)
        state = get_turn_state(combat, cast['parent_id'])
        state.pop(FRAME, None)
        save_turn_state(combat, cast['parent_id'], state)
        scope = (resuming_ready_movement(session, combat, cast['movement_owner_id'], cast['movement_depth'],
                ordinary=family == 'voluntary_drag')
            if cast.get('area_spell_receipt') or family in {'pushing', 'shove', 'linked_pushing', *DRAG_FAMILIES}
            else nullcontext())
        with scope:
            return await continue_ready_spell_choice(db, session=session, combat=combat, character=character,
                req=request, effect=effect, frame=parent, context=parent['context'], caster_id=cast['parent_id'])

    response = await finish_movement_reaction(db, session_id=str(session.id), req=request,
        user_id=session.host_user_id or session.user_id, resolve_reaction=resume,
        saved_defense_owner=cast['movement_owner_id'])
    if waiting:
        response.update(reaction_prompt=waiting, pending_counterspell=True)
    elif response.get('pending_movement'):
        owner = cast['movement_owner_id']
        frame = movement_frame(combat, owner, cast['movement_depth']) or {}
        pending = movement_waiting_prompt(await project_pending_reactions(db, combat), owner, combat=combat)
        if pending:
            ready_frame = get_turn_state(combat, cast['parent_id']).get(FRAME) or {}
            ready = ready_frame.get('ready_action') or {}
            forced_ray_target = (family in {'area', 'pushing', 'shove', 'linked_pushing', *DRAG_FAMILIES}
                and pending.get('trigger') == 'ray_target_choice'
                and pending.get('reactor_character_id') == cast['parent_id']
                and pending.get('pending_reaction_id') == ready_frame.get('pending_reaction_id')
                and ready.get('_movement_owner_id') == owner
                and ready.get('_movement_depth', 0) == cast['movement_depth'])
            if pending.get(FLAG) or forced_ray_target or ready_enemy_spell_movement_child(combat, owner, frame, pending):
                response['reaction_prompt'] = pending
    response['reaction_effect'] = effect
    event = CombatUpdate(**response)
    if cast.get('damage_key') == 'area_damage' and family in FORCED_AREA_FAMILIES - {'area'}:
        # The forced-move reply carries the reacting character's turn state.
        event.actor_id = request.character_id
    return response, event
