"""Durable artwork queue. Images never change a module's rules or source text."""
import uuid

from sqlalchemy import Column, String, Integer, Text, DateTime, LargeBinary, ForeignKey, UniqueConstraint
from sqlalchemy.orm import deferred
from sqlalchemy.sql import func

from database import Base


class ModuleArtJob(Base):
    __tablename__ = 'module_art_jobs'
    module_id = Column(String, ForeignKey('modules.id'), primary_key=True)
    user_id = Column(String, nullable=False, index=True)
    status = Column(String(24), nullable=False, default='waiting')
    max_images = Column(Integer, nullable=False, default=6)
    error = Column(Text, nullable=True)
    created_at = Column(DateTime, server_default=func.now())


class ModuleArtAsset(Base):
    __tablename__ = 'module_art_assets'
    __table_args__ = (UniqueConstraint('module_id', 'kind', 'target_key', name='uq_module_art_target'),)
    id = Column(String, primary_key=True, default=lambda: str(uuid.uuid4()))
    module_id = Column(String, ForeignKey('modules.id'), nullable=False, index=True)
    user_id = Column(String, nullable=False, index=True)
    kind = Column(String(16), nullable=False)
    target_key = Column(String(160), nullable=False)
    name = Column(String(255), nullable=False)
    source_hash = Column(String(64), nullable=False)
    status = Column(String(24), nullable=False, default='queued')
    builtin_id = Column(String(100), nullable=True)
    prompt = Column(Text, nullable=False, default='')
    error = Column(Text, nullable=True)
    attempts = Column(Integer, nullable=False, default=0)
    attempted_at = Column(DateTime, nullable=True)
    model = Column(String(100), nullable=True)
    elapsed_ms = Column(Integer, nullable=True)
    width = Column(Integer, nullable=True)
    height = Column(Integer, nullable=True)
    image = deferred(Column(LargeBinary, nullable=True))
    created_at = Column(DateTime, server_default=func.now())


class ModuleArtAttempt(Base):
    """Quota ledger survives module deletion; it contains no prompt or image."""
    __tablename__ = 'module_art_attempts'
    id = Column(String, primary_key=True, default=lambda: str(uuid.uuid4()))
    user_id = Column(String, nullable=False, index=True)
    attempted_at = Column(DateTime, nullable=False)
