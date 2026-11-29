"""env-plane settings for Python: typed settings from the local esr agent.

    from esr import BaseSettings, field

    class Settings(BaseSettings, project="shop", version="main"):
        database_url: str
        debug: bool = False
        token: str = field(variable="SERVICE_TOKEN")

    settings = Settings()

Standard library only. See README.md and docs/contracts.md §8.
"""
from ._settings import BaseSettings, Json, SettingsError, field

__all__ = ["BaseSettings", "Json", "SettingsError", "field"]
__version__ = "1.0.0"
