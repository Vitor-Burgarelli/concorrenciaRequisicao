from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    database_url: str = "postgresql+psycopg://inventory:inventory@localhost:5432/inventory_db"

    model_config = SettingsConfigDict(env_file=".env", extra="ignore")


settings = Settings()
