import uuid

from sqlalchemy import Column, DateTime, ForeignKey, Integer, LargeBinary, String, func

from database import Base


class MiniatureAsset(Base):
    __tablename__ = 'miniature_assets'

    id = Column(String(36), primary_key=True, default=lambda: str(uuid.uuid4()))
    user_id = Column(String, ForeignKey('users.id'), nullable=False, index=True)
    label = Column(String(80), nullable=False)
    byte_size = Column(Integer, nullable=False)
    triangle_count = Column(Integer, nullable=False)
    glb_data = Column(LargeBinary, nullable=False)
    created_at = Column(DateTime, nullable=False, server_default=func.now())
