import uuid
from datetime import datetime
from sqlalchemy import Column, String, Text, Integer, DateTime, JSON, UniqueConstraint
from sqlalchemy.sql import func
from database import Base


class PortraitGeneration(Base):
    __tablename__ = 'portrait_generations'
    __table_args__ = (UniqueConstraint('user_id', 'request_id', name='uq_portrait_generation_request'),)
    id = Column(String, primary_key=True, default=lambda: str(uuid.uuid4()))
    user_id = Column(String, nullable=False, index=True)
    request_id = Column(String, nullable=False)
    character_id = Column(String, nullable=True)
    brief = Column(JSON, nullable=False)
    prompt = Column(Text, nullable=False)
    status = Column(String(24), nullable=False, default='queued')
    asset_id = Column(String, nullable=True)
    attempts = Column(Integer, nullable=False, default=0)
    error = Column(Text, nullable=True)
    model = Column(String(100), nullable=True)
    elapsed_ms = Column(Integer, nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow, server_default=func.now())
