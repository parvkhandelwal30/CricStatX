from sqlalchemy import create_engine

from app.database.config import settings


engine = create_engine(
    settings.database_url,
    echo=False,
    future=True,
    pool_pre_ping=True,
)