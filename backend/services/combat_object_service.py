"""Author-bound battlefield objects, separate from creatures and initiative.

WorldEntity is the sole HP/ignition ledger. All writes join the caller's command
transaction; reads never migrate saves or reconstruct a missing battle binding.
"""
from copy import deepcopy
from hashlib import sha256
import json
from math import isfinite

from fastapi import HTTPException
from pydantic import ValidationError
from sqlalchemy.orm.attributes import flag_modified

from schemas.authored_module import AuthoredCombatStart
from schemas.object_combat import ObjectDamageApplication, ObjectDamageResult
from services.character_visibility import viewer_character_ids
from services.gameplay_domain import read_gameplay_state, write_gameplay_state
from services.module_content import get_module_content
from services.weapon_bond_service import plane_of, read
from services.world_state_service import current_location_id

BINDINGS = '_object_bindings'


def _point(value):
    if (not isinstance(value, dict) or any(type(value.get(axis)) is not int for axis in ('x', 'y'))
            or not 0 <= value['x'] < 20 or not 0 <= value['y'] < 12):
        return None
    height = value.get('z', 0)
    if type(height) not in (int, float) or not isfinite(height) or height < 0:
        return None
    return {key: value[key] for key in ('x', 'y', 'z') if key in value}


def _visible(entity, viewer):
    return entity.visibility.scope == 'party' or (entity.visibility.scope == 'characters'
        and bool(viewer_character_ids(viewer).intersection(entity.visibility.character_ids)))


def _present(entity, session):
    from services.banishment_world_service import AWAY
    return (entity.location_id == current_location_id(session)
        and entity.state.get('present', True) is not False and not entity.state.get('departed')
        and entity.state.get('banishment_status') not in AWAY
        and not (entity.physical_part and (entity.physical_part.item_id or entity.physical_part.joined)))


def _carrier_position(session, combat, state, entity):
    from services.banishment_world_service import present_in_scene
    from services.stoneskin_presence_service import explicit_world_npc_id
    roster = (session.game_state or {}).get('enemies') or []
    world_carrier = state.world.entities.get(entity.object_combat.carrier_entity_id)
    if world_carrier is None or not _present(world_carrier, session):
        return None
    matches = [actor for actor in roster
        if explicit_world_npc_id(state, actor, roster) == entity.object_combat.carrier_entity_id]
    if len(matches) != 1 or not present_in_scene(matches[0], session):
        return None
    carrier = matches[0]
    if plane_of(carrier, session).casefold() != str(entity.state.get('current_plane') or plane_of(None, session)).casefold():
        return None
    return _point((combat.entity_positions or {}).get(str(carrier['id'])))


def _bound_object(session, combat, identity, *, state=None):
    state = state or read_gameplay_state(session)
    bindings = (combat.grid_data or {}).get(BINDINGS) or {}
    entity = state.world.entities.get(identity)
    if (str(combat.session_id) != str(session.id) or bindings.get('version') != 1
            or bindings.get('location_id') != current_location_id(session)
            or bindings.get('plane') != plane_of(None, session)
            or identity not in bindings.get('object_ids', [])
            or entity is None or entity.kind != 'object' or entity.object_combat is None
            or (bindings.get('geometry_revisions') or {}).get(identity) != entity.object_combat.geometry_revision
            or not _present(entity, session)
            or str(entity.state.get('current_plane') or bindings['plane']).casefold() != bindings['plane'].casefold()):
        raise HTTPException(400, '此物体没有当前战场的可信身份、属性或位置。')
    point = (_carrier_position(session, combat, state, entity) if entity.object_combat.carrier_entity_id
        else _point((bindings.get('positions') or {}).get(identity)))
    if point is None:
        raise HTTPException(400, '此物体没有当前战场的可信身份、属性或位置。')
    return entity, point


def bind_authored_combat_objects(session, combat, module, *, authored_positions):
    """Bind only the same exact author combat map used for the full roster.

    No exploration-map translation or inferred formation is accepted. Reentry
    only reads the saved world profile, so destroyed/damaged/ignited objects do
    not respawn with their original author HP.
    """
    from services.physical_space_service import is_authored_module
    if not authored_positions or not is_authored_module(module):
        return False
    location = current_location_id(session)
    scenes = get_module_content(module).get('scenes') or []
    scene = next((row for i, row in enumerate(scenes)
        if isinstance(row, dict) and (row.get('id') or f'scene_{i}') == location), None)
    if not scene or not scene.get('combat_start'):
        return False
    try:
        layout = AuthoredCombatStart.model_validate(scene['combat_start'])
    except (ValidationError, TypeError):
        return False
    state = read_gameplay_state(session)
    positions = {}
    revisions = {}
    ids = []
    plane = plane_of(None, session)
    layout_fingerprint = sha256(json.dumps({'location_id': location, 'plane': plane,
        'combat_start': layout.model_dump(mode='json'), 'battlefield': scene.get('battlefield')},
        ensure_ascii=False, sort_keys=True, separators=(',', ':')).encode('utf-8')).hexdigest()
    for identity, cell in layout.objects.items():
        entity = state.world.entities.get(identity)
        if (entity is None or entity.kind != 'object' or entity.object_combat is None
                or not _present(entity, session) or identity in (combat.entity_positions or {})
                or str(entity.state.get('current_plane') or plane).casefold() != plane.casefold()):
            continue
        profile = entity.object_combat
        saved = profile.battle_position
        if saved is not None:
            if (saved.location_id, saved.plane, saved.layout_fingerprint, saved.geometry_revision) != (
                    location, plane, layout_fingerprint, profile.geometry_revision):
                continue
            point = _point(saved.position)
        elif profile.geometry_revision != 0:
            continue
        else:
            point = (_carrier_position(session, combat, state, entity) if profile.carrier_entity_id
                else cell.model_dump())
        if point is not None:
            ids.append(identity)
            positions[identity] = point
            revisions[identity] = entity.object_combat.geometry_revision
    if not ids:
        return False
    combat.grid_data = {**(combat.grid_data or {}), BINDINGS: {
        'version': 1, 'location_id': location, 'plane': plane, 'object_ids': ids,
        'positions': positions, 'geometry_revisions': revisions,
        'layout_fingerprint': layout_fingerprint}}
    flag_modified(combat, 'grid_data')
    return True


def object_target(session, combat, caster, object_id, *, validate_range=True):
    """Private attack input for a newly selected target; no vision requirement."""
    from services.combat_core_spell_service import sight_blocked
    from services.combat_banishment_service import is_banished
    from services.combat_spell_target_service import validate_spell_range
    identity = str(object_id)
    from services.combat_prop_service import prop_by_id
    prop = prop_by_id(getattr(combat, 'grid_data', None), identity)
    if prop and prop['kind'] == 'oil_barrel':
        point = {'x': prop['x'], 'y': prop['y'], 'z': prop['z_ft']}
        caster_id = str(read(caster, 'id'))
        origin = _point((combat.entity_positions or {}).get(caster_id))
        from services.combat_grid_service import chebyshev_distance, distance_with_elevation
        if not origin or is_banished(caster) or sight_blocked(combat.grid_data or {}, origin, point):
            raise HTTPException(400, '这个物件不在施法者可触及的战场上。')
        if prop['state'] not in {'intact', 'spilled'}:
            raise HTTPException(400, '这个油桶已经引爆。')
        if validate_range and distance_with_elevation(chebyshev_distance(origin, point), origin, point) * 5 > 120:
            raise HTTPException(400, '物件超出火焰箭的 120 尺射程。')
        return {'target_kind': 'object', 'id': identity, 'name': prop['label'], 'ac': prop['ac'],
            'hp_current': prop['hp_current'], 'hp_max': prop['hp_max'], 'position': point, 'interactive_prop': True}
    entity, point = _bound_object(session, combat, identity)
    caster_id = str(read(caster, 'id'))
    origin = _point((combat.entity_positions or {}).get(caster_id))
    if not _visible(entity, caster_id):
        raise HTTPException(400, '此物体没有当前战场的可信身份、属性或位置。')
    if origin is None or is_banished(caster):
        raise HTTPException(400, '施法者必须在当前战场且有有效位置。')
    if plane_of(caster, session).casefold() != str(entity.state.get('current_plane') or plane_of(None, session)).casefold():
        raise HTTPException(400, '物体必须与施法者位于同一位面。')
    if sight_blocked(combat.grid_data or {}, origin, point):
        raise HTTPException(400, '物体不能隔着实体障碍。')
    profile = entity.object_combat
    if profile.hp_current <= 0:
        raise HTTPException(400, '这个物体已经被摧毁。')
    if validate_range:
        validate_spell_range(target_ids=[identity], positions={caster_id: origin, identity: point},
            caster_id=caster_id, spell_range_ft='120 ft')
        distance = max(abs(origin['x']-point['x'])*5, abs(origin['y']-point['y'])*5,
            abs(origin.get('z', 0)-point.get('z', 0)))
        if distance > 120:
            raise HTTPException(400, '物体超出火焰箭的 120 尺射程。')
    return {'target_kind': 'object', 'id': identity, 'name': entity.name, 'ac': profile.ac,
        'hp_current': profile.hp_current, 'hp_max': profile.hp_max, 'position': point,
        'material': profile.material, 'flammable': profile.flammable,
        'worn_or_carried': profile.worn_or_carried, 'damage_threshold': profile.damage_threshold,
        'fire_response': profile.fire_response, 'burning': profile.burning}


def prepare_fire_bolt_object(session, combat, caster, object_id):
    target = object_target(session, combat, caster, object_id)
    return {'version': 1, 'target_id': target['id'], 'combat_id': str(combat.id),
        'location_id': current_location_id(session), 'plane': plane_of(None, session),
        'target_snapshot': deepcopy(target)}


def apply_fire_bolt_object_damage(session, combat, plan, *, damage, hit, hit_id):
    """Apply an already rolled fire attack once, including zero-damage ignition."""
    if (not isinstance(plan, dict) or plan.get('version') != 1 or plan.get('combat_id') != str(combat.id)
            or str(combat.session_id) != str(session.id) or type(damage) is not int or damage < 0
            or type(hit) is not bool or not isinstance(hit_id, str) or not hit_id):
        raise HTTPException(409, '物体攻击缺少有效的原始结算记录。')
    state = read_gameplay_state(session)
    entity = state.world.entities.get(plan.get('target_id'))
    snapshot = plan.get('target_snapshot') or {}
    if (entity is None or entity.kind != 'object' or entity.object_combat is None
            or snapshot.get('id') != entity.id or snapshot.get('target_kind') != 'object'
            or type(snapshot.get('flammable')) is not bool or type(snapshot.get('worn_or_carried')) is not bool
            or type(snapshot.get('damage_threshold')) is not int or snapshot['damage_threshold'] < 0
            or snapshot.get('fire_response') not in {'normal', 'resistant', 'immune', 'vulnerable'}):
        raise HTTPException(409, '物体攻击缺少有效的原始属性记录。')
    profile = entity.object_combat
    previous = profile.applications.get(hit_id)
    if previous is not None:
        if (previous.combat_id, previous.requested_damage, previous.hit) != (str(combat.id), damage, hit):
            raise HTTPException(409, '原物体攻击不能更换命中或伤害结果。')
        return previous.result.model_dump()
    response = snapshot['fire_response']
    adjusted = (0 if response == 'immune' else damage // 2 if response == 'resistant'
        else damage * 2 if response == 'vulnerable' else damage)
    amount = adjusted if hit and adjusted >= snapshot['damage_threshold'] else 0
    ignite = hit and snapshot['flammable'] and not snapshot['worn_or_carried']
    result = ObjectDamageResult(id=entity.id, name=snapshot.get('name', entity.name),
        hp_before=profile.hp_current, hp_current=max(0, profile.hp_current-amount), hp_max=profile.hp_max,
        damage=amount, burning=profile.burning or ignite, ignited=ignite and not profile.burning,
        destroyed=profile.hp_current <= amount)
    profile.hp_current = result.hp_current
    profile.burning = result.burning
    profile.applications[hit_id] = ObjectDamageApplication(combat_id=str(combat.id),
        requested_damage=damage, hit=hit, result=result)
    write_gameplay_state(session, state)
    return result.model_dump()


def combat_object_positions(session, combat):
    """Current private geometry; caller filters hidden identities before publishing."""
    result = {}
    state = read_gameplay_state(session)
    for identity in ((combat.grid_data or {}).get(BINDINGS) or {}).get('object_ids', []):
        try:
            _, result[identity] = _bound_object(session, combat, identity, state=state)
        except HTTPException:
            continue
    return result


def public_combat_objects(session, combat, viewer_character_id=None):
    rows = []
    state = read_gameplay_state(session)
    for identity in ((combat.grid_data or {}).get(BINDINGS) or {}).get('object_ids', []):
        try:
            entity, point = _bound_object(session, combat, identity, state=state)
        except HTTPException:
            continue
        if not _visible(entity, viewer_character_id):
            continue
        profile = entity.object_combat
        rows.append({'id': identity, 'name': entity.name, 'target_kind': 'object',
            'hp_current': profile.hp_current, 'hp_max': profile.hp_max, 'burning': profile.burning,
            'destroyed': profile.hp_current == 0, 'position': point})
    return rows
