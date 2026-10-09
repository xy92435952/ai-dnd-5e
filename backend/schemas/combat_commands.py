"""An explicit intent identifies one submission in one actor turn."""
from pydantic import BaseModel, ConfigDict, Field


class CombatTurnCommand(BaseModel):
    model_config = ConfigDict(extra="forbid")
    request_id: str = Field(min_length=1, max_length=128)
    combat_id: str = Field(min_length=1, max_length=128)
    expected_turn_token: str = Field(min_length=1, max_length=256)
