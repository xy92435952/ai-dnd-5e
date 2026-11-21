"""Lightning Bolt: trusted ignition only; membership belongs to the area coordinator."""
from services.combat_object_ignition_service import (
    collect_ignitable_objects, prepare_ignition_targets, apply_object_ignition,
)

KIND = 'lightning_bolt_ignition'


def collect_lightning_bolt_objects(session, combat):
    return collect_ignitable_objects(session, combat, kind=KIND)


def prepare_lightning_bolt_object_targets(session, combat, object_ids):
    return prepare_ignition_targets(session, combat, object_ids, kind=KIND)


def apply_lightning_bolt_ignition(session, combat, snapshot, *, application_id):
    return apply_object_ignition(session, combat, snapshot, application_id=application_id, kind=KIND)
