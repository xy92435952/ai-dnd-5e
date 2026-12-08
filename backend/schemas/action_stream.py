from typing import Annotated, Literal

from pydantic import BaseModel, Field

from schemas.game_responses import PlayerActionResponse


class StageCue(BaseModel):
    type: Literal['stage_cue'] = 'stage_cue'
    phase: Literal['explore', 'resolve_check']
    actor_character_id: str
    actor_name: str
    scene_name: str
    focus_speaker_name: str
    cue_text: str


class StreamNarrativeBeat(BaseModel):
    type: Literal['narrative_beat'] = 'narrative_beat'
    beat_index: int
    delta_text: str
    narrative_so_far: str


class StreamFinal(BaseModel):
    type: Literal['final'] = 'final'
    response: PlayerActionResponse


ActionStreamFrame = Annotated[StageCue | StreamNarrativeBeat | StreamFinal, Field(discriminator='type')]
