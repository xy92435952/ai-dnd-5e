from typing import Literal

from pydantic import BaseModel, Field, ValidationError

from schemas.character_appearance import CharacterPortrait

LEGACY_LIMIT = 20


class CharacterLegacyEntry(BaseModel):
    id: str
    session_id: str
    module_name: str
    title: str
    scar: str
    summary: str
    awarded_at: str


def legacy_entries(character) -> list[dict]:
    rows = getattr(character, 'chronicle_legacy', None)
    entries = []
    for row in rows[-LEGACY_LIMIT:] if isinstance(rows, list) else ():
        try:
            entries.append(CharacterLegacyEntry.model_validate(row).model_dump())
        except ValidationError:
            continue
    return entries


class VeteranSummary(BaseModel):
    id: str
    name: str
    race: str
    char_class: str
    level: int
    background: str | None = None
    chronicle_legacy: list[CharacterLegacyEntry] = Field(default_factory=list)


class ChronicleHeader(BaseModel):
    session_id: str
    module_name: str
    campaign_status: str
    elapsed_minutes: int
    total_logs: int
    combat_victories: int


class ChronicleStats(BaseModel):
    nat20_count: int = 0
    nat1_count: int = 0
    whispers_revealed: int = 0
    props_triggered: int = 0
    enemies_subdued: int = 0


class ChronicleHighlight(BaseModel):
    id: str
    kind: Literal['nat20', 'nat1', 'whisper', 'prop', 'parley', 'capture', 'milestone']
    text: str
    private: bool = False
    created_at: str | None = None


class ChronicleHonor(BaseModel):
    character_id: str
    name: str
    race: str
    char_class: str
    level: int
    life_state: str
    portrait: CharacterPortrait
    suggested_title: str
    suggested_scar: str
    already_commemorated: bool
    can_commemorate: bool


class SessionChronicle(BaseModel):
    header: ChronicleHeader
    stats: ChronicleStats
    highlights: list[ChronicleHighlight]
    party_honors: list[ChronicleHonor]


class ChronicleCommemorateRequest(BaseModel):
    character_id: str | None = Field(default=None, min_length=1, max_length=100)
