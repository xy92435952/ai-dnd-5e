import uuid

from sqlalchemy import Column, String, Integer, LargeBinary, DateTime, ForeignKey
from sqlalchemy.sql import func
from database import Base


class PortraitAsset(Base):
    """Private, normalized images travel with database backups and restores."""
    __tablename__ = 'portrait_assets'
    id = Column(String, primary_key=True, default=lambda: str(uuid.uuid4()))
    user_id = Column(String, ForeignKey('users.id'), nullable=False, index=True)
    width = Column(Integer, nullable=False)
    height = Column(Integer, nullable=False)
    image = Column(LargeBinary, nullable=False)
    created_at = Column(DateTime, server_default=func.now())
