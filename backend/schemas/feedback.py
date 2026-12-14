from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

FeedbackCategory = Literal['dm_ruling', 'rules_bug', 'ui_ux', 'pacing', 'praise']


class FeedbackClientContext(BaseModel):
    model_config = ConfigDict(extra='forbid')

    route: str | None = Field(default=None, max_length=200, pattern=r'^/[^?#\s]*$')
    surface: Literal['adventure', 'combat', 'create'] | None = None
    viewport_width: int | None = Field(default=None, ge=1, le=65535)
    viewport_height: int | None = Field(default=None, ge=1, le=65535)
    renderer_mode: Literal['2d', '2.5d'] | None = None
    active_actor_id: str | None = Field(default=None, max_length=100)


class FeedbackReportRequest(BaseModel):
    model_config = ConfigDict(extra='forbid', str_strip_whitespace=True)

    session_id: str | None = Field(default=None, min_length=1, max_length=36)
    category: FeedbackCategory
    comment: str = Field(min_length=1, max_length=2000)
    target_log_id: str | None = Field(default=None, min_length=1, max_length=36)
    client_context: FeedbackClientContext = Field(default_factory=FeedbackClientContext)

    @model_validator(mode='after')
    def require_session_for_log(self):
        if self.target_log_id and not self.session_id:
            raise ValueError('反馈具体日志时需要提供存档。')
        return self


class FeedbackReportReceipt(BaseModel):
    id: str
    session_id: str | None
    category: FeedbackCategory
    comment: str
    target_log_id: str | None
    session_revision: int | None
    combat_revision: int | None
    captured_log_count: int
    created_at: datetime
