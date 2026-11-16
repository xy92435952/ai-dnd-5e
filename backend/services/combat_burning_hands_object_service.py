"""Original Burning Hands ignition events, without object HP damage.

The authoritative area coordinator supplies in-area identities. This service
does not roll damage, saves or attacks and never commits the caller's command.
"""
from copy import deepcopy
from hashlib import sha256
import json

from fastapi import HTTPException
from pydantic import ValidationError

from schemas.gameplay import FactVisibility
from schemas.object_combat import ObjectCombatProfile, ObjectDamageApplication, ObjectDamageResult
from services.combat_object_service import BINDINGS, _bound_object, _present
from services.gameplay_domain import read_gameplay_state, write_gameplay_state
from services.weapon_bond_service import plane_of
from services.world_state_service import current_location_id

KIND = 'burning_hands_ignition'


def _eligible(profile):
    return profile.hp_current > 0 and profile.flammable and not profile.worn_or_carried


def _snapshot(session, combat, entity, position):
    return {'version': 1, 'kind': KIND, 'id': entity.id, 'name': entity.name,
        'combat_id': str(combat.id), 'session_id': str(session.id),
        'location_id': entity.location_id, 'plane': plane_of(None, session),
        'geometry_revision': entity.object_combat.geometry_revision,
        'position': deepcopy(position), 'visibility': entity.visibility.model_dump(mode='json'),
        'public_visible': entity.visibility.scope == 'party',
        'profile': entity.object_combat.model_dump(mode='json', exclude={'applications'})}


def collect_burning_hands_objects(session, combat):
    """Private current candidates; magical/unknown-magic objects may burn too."""
    state = read_gameplay_state(session)
    rows = []
    for identity in dict.fromkeys(((combat.grid_data or {}).get(BINDINGS) or {}).get('object_ids') or []):
        entity = state.world.entities.get(identity)
        if (entity is None or not _present(entity, session)
                or str(entity.state.get('current_plane') or plane_of(None, session)).casefold()
                != plane_of(None, session).casefold()):
            continue
        if entity.object_combat and not _eligible(entity.object_combat):
            continue
        try:
            entity, position = _bound_object(session, combat, identity, state=state)
        except HTTPException:
            raise HTTPException(400, '当前区域的场景位置资料不完整，无法确认可燃物体。') from None
        rows.append(_snapshot(session, combat, entity, position))
    return rows


def prepare_burning_hands_object_targets(session, combat, object_ids):
    """Freeze only explicitly combustible, unworn and uncarried original objects."""
    state = read_gameplay_state(session)
    snapshots = []
    for identity in dict.fromkeys(object_ids):
        entity, position = _bound_object(session, combat, identity, state=state)
        if _eligible(entity.object_combat):
            snapshots.append(_snapshot(session, combat, entity, position))
    return snapshots


def _effect(result, snapshot):
    # The existing private world application schema records a zero-HP event;
    # its public semantics are ignition, not a fabricated zero-damage attack.
    return {'id': result.id, 'name': result.name, 'target_kind': 'object', 'effect': 'ignition',
        'burning': result.burning, 'ignited': result.ignited,
        'hp_before': result.hp_before, 'hp_current': result.hp_current, 'hp_max': result.hp_max,
        '_object_visibility': deepcopy(snapshot['visibility']), 'public_visible': snapshot['public_visible']}


def apply_burning_hands_ignition(session, combat, snapshot, *, application_id):
    """Apply/replay one saved ignition, preserving HP and every unrelated fact."""
    if (not isinstance(snapshot, dict) or snapshot.get('version') != 1 or snapshot.get('kind') != KIND
            or snapshot.get('session_id') != str(session.id) or snapshot.get('combat_id') != str(combat.id)
            or str(combat.session_id) != str(session.id) or not isinstance(application_id, str) or not application_id):
        raise HTTPException(409, '物体点燃缺少有效的原始结算记录。')
    try:
        original = ObjectCombatProfile.model_validate(snapshot.get('profile'), strict=True)
        visibility = FactVisibility.model_validate(snapshot.get('visibility'), strict=True)
    except (ValidationError, TypeError):
        raise HTTPException(409, '物体点燃缺少有效的原始属性记录。') from None
    if (not _eligible(original) or type(snapshot.get('geometry_revision')) is not int
            or snapshot['geometry_revision'] != original.geometry_revision
            or type(snapshot.get('public_visible')) is not bool
            or snapshot['public_visible'] != (visibility.scope == 'party')):
        raise HTTPException(409, '物体点燃缺少有效的原始属性记录。')
    fingerprint = sha256(json.dumps(snapshot, ensure_ascii=False, sort_keys=True,
        separators=(',', ':')).encode('utf-8')).hexdigest()
    state = read_gameplay_state(session)
    entity = state.world.entities.get(snapshot.get('id'))
    if entity is None or entity.kind != 'object' or entity.object_combat is None:
        raise HTTPException(409, '原点燃物体已不存在，不能改为其他目标。')
    profile = entity.object_combat
    previous = profile.applications.get(application_id)
    if previous is not None:
        if (previous.combat_id, previous.requested_damage, previous.damage_type, previous.hit,
                previous.snapshot_fingerprint) != (str(combat.id), 0, 'fire', None, fingerprint):
            raise HTTPException(409, '原物体点燃不能更换来源或原始目标事实。')
        return _effect(previous.result, snapshot)
    if (snapshot.get('location_id') != current_location_id(session)
            or snapshot.get('plane') != plane_of(None, session)):
        raise HTTPException(409, '原点燃物体的场景已失效。')
    # Membership/eligibility already formed before creature saves or defenses.
    # Later movement or ownership must not retarget or discard this same event.
    result = ObjectDamageResult(id=entity.id, name=snapshot.get('name', entity.name),
        hp_before=profile.hp_current, hp_current=profile.hp_current, hp_max=profile.hp_max,
        damage=0, damage_type='fire', burning=True, ignited=not profile.burning,
        destroyed=profile.hp_current == 0)
    profile.burning = True
    profile.applications[application_id] = ObjectDamageApplication(combat_id=str(combat.id),
        requested_damage=0, hit=None, damage_type='fire', snapshot_fingerprint=fingerprint, result=result)
    write_gameplay_state(session, state)
    return _effect(result, snapshot)
