"""Character-scoped knowledge follows the viewer's current controlled sheets."""

CharacterView = str | set[str] | frozenset[str] | None


def viewer_character_ids(viewer: CharacterView) -> set[str]:
    if viewer is None:
        return set()
    if isinstance(viewer, str):
        return {viewer}
    return {str(character_id) for character_id in viewer}


def viewer_matches_character(viewer: CharacterView, character_id) -> bool:
    return character_id is not None and str(character_id) in viewer_character_ids(viewer)
