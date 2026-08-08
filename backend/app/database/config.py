from pydantic_settings import BaseSettings, SettingsConfigDict


class DatabaseSettings(BaseSettings):
    """
    Database configuration loaded from environment variables.
    """

    database_url: str = (
        "postgresql+psycopg://postgres:postgres@localhost:5432/cricstatx"
    )

    model_config = SettingsConfigDict(
        env_file=".env",
        extra="ignore",
    )


settings = DatabaseSettings()