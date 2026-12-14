from datetime import datetime, timezone
from uuid import uuid4

from sqlalchemy import JSON, Column, DateTime, String, Text

from database import Base


class PlaytestFeedback(Base):
    __tablename__ = 'playtest_feedbacks'

    id = Column(String(36), primary_key=True, default=lambda: str(uuid4()))
    user_id = Column(String(36), nullable=False, index=True)
    session_id = Column(String(36), index=True)
    category = Column(String(40), nullable=False)
    comment = Column(Text, nullable=False)
    target_log_id = Column(String(36))
    client_context = Column(JSON, nullable=False, default=dict)
    server_snapshot = Column(JSON, nullable=False, default=dict)
    created_at = Column(DateTime(timezone=True), nullable=False, default=lambda: datetime.now(timezone.utc))
