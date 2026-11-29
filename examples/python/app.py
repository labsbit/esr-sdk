"""Example app: typed settings from env-plane.

    esr login                       # once per day; starts the agent
    python app.py

or, without an agent (tests, CI):

    ESR_OFFLINE=1 DATABASE_URL=sqlite:// SERVICE_TOKEN=x python app.py

Inside this repository run it with PYTHONPATH=../../python/src.
"""
import sys

from esr import BaseSettings, SettingsError, field


class Settings(BaseSettings, project="shop", version="main"):
    database_url: str
    debug: bool = False
    hosts: list[str] = []
    token: str = field(variable="SERVICE_TOKEN")


def main() -> int:
    try:
        settings = Settings()
    except SettingsError as e:
        print(e, file=sys.stderr)  # says what is wrong and what to do; never a value
        return 1
    # Never print secrets; this only shows that they arrived.
    print("shop/main loaded: debug=%s hosts=%s database_url=%s token=%s" % (
        str(settings.debug).lower(), ",".join(settings.hosts),
        "set" if settings.database_url else "empty", "set" if settings.token else "empty"))
    return 0


if __name__ == "__main__":
    sys.exit(main())
