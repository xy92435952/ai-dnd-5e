"""2014 Sneak Attack: a qualifying weapon hit once per battlefield turn."""
from sqlalchemy.orm.attributes import flag_modified

from services.character_roster import CharacterRoster
from services.combat_death_save_service import turn_token
from services.combat_grid_service import chebyshev_distance
from services.combat_weapon_profile_service import weapon_data
from services.dnd_rules import _normalize_class, get_effective_derived, get_incapacitating_reasons, get_life_state
from services.weapon_bond_service import plane_of, read

USAGE = 'sneak_attack_turn'


def weapon_qualifies(profile):
    if not profile or profile.get('unarmed'):
        return False
    if 'sneak_attack_eligible' in profile:
        return bool(profile['sneak_attack_eligible'])
    # Old pending attacks retain the selected name, even after a thrown weapon
    # left the inventory. Never substitute whatever is equipped now.
    data = weapon_data({'name': profile.get('name')})
    properties = data.get('properties') or []
    if isinstance(properties, str):
        properties = [properties]
    return (any('finesse' in str(prop).lower() or '灵巧' in str(prop) for prop in properties)
        or 'ranged' in str(data.get('type', '')).lower() or '远程' in str(data.get('type', '')))


def eligible(*, actor, target, target_is_enemy, party, enemies, positions, profile,
             attack_roll, session=None, swashbuckler=False):
    if not weapon_qualifies(profile):
        return False
    selection = attack_roll.get('d20_selection')
    advantage, disadvantage = (selection == 'advantage', selection == 'disadvantage') if selection else (
        bool(attack_roll.get('advantage')), bool(attack_roll.get('disadvantage')))
    if disadvantage and not advantage:
        return False
    if advantage and not disadvantage:
        return True

    def nearby(first, second):
        first_pos, second_pos = positions.get(str(read(first, 'id'))), positions.get(str(read(second, 'id')))
        return (first_pos is not None and second_pos is not None
            and plane_of(first, session) == plane_of(second, session)
            and chebyshev_distance(first_pos, second_pos) <= 1)

    actor_id, target_id = str(read(actor, 'id')), str(read(target, 'id'))
    # The current game has party/enemy factions. An enemy of a party target
    # also qualifies; the rule does not require an ally of the attacker.
    opponents = party if target_is_enemy else enemies
    if any(str(read(other, 'id')) not in {actor_id, target_id}
           and not get_incapacitating_reasons(other) and nearby(other, target) for other in opponents):
        return True
    if not swashbuckler or not nearby(actor, target):
        return False
    others = [*party, *enemies]
    return not any(str(read(other, 'id')) not in {actor_id, target_id}
        and get_life_state(other) != 'dead'
        and (other not in enemies or int(read(other, 'hp_current', 0)) > 0)
        and nearby(actor, other) for other in others)


async def capture_sneak_context(db, *, session, combat, actor, target_id, target_is_enemy,
                                enemies, profile, attack_roll, positions=None):
    if _normalize_class(read(actor, 'char_class', '')) != 'Rogue':
        return None
    party = await CharacterRoster(db, session).party() if session else [actor]
    target = next((item for item in (enemies if target_is_enemy else party)
        if str(read(item, 'id')) == str(target_id)), None)
    return {'combat_id': str(combat.id), 'turn_token': turn_token(combat),
        'eligible': bool(target is not None and eligible(actor=actor, target=target,
            target_is_enemy=target_is_enemy, party=party, enemies=enemies,
            positions=positions if positions is not None else (combat.entity_positions or {}),
            profile=profile, attack_roll=attack_roll, session=session,
            swashbuckler=get_effective_derived(actor).get('subclass_effects', {}).get('swashbuckler', False)))}


def available(actor, context):
    return bool(context and context.get('eligible') and context.get('combat_id') and context.get('turn_token')
        and (read(actor, 'class_resources', {}) or {}).get(USAGE) != usage_stamp(context))


def usage_stamp(context):
    return {key: context[key] for key in ('combat_id', 'turn_token')}


def record_sneak_attack(actor, context):
    actor.class_resources = {**(actor.class_resources or {}), USAGE: usage_stamp(context)}
    if hasattr(actor, '_sa_instance_state'):
        flag_modified(actor, 'class_resources')


def roll_sneak_attack(actor, context, *, is_crit=False, consume=True):
    if not available(actor, context):
        return None
    from services.combat_damage_bonus_service import roll_extra_damage_dice
    count = (int(actor.level) + 1) // 2
    damage = roll_extra_damage_dice(f'{count}d6', is_crit=is_crit).total
    if consume:
        record_sneak_attack(actor, context)
    return {'damage': damage, 'dice': f'{count}d6', 'note': f'偷袭{count}d6={damage}'}
