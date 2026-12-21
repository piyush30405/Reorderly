"""Helpers for reading Alembic migration state without running migrations."""

from pathlib import Path

from alembic.config import Config
from alembic.script import ScriptDirectory

BACKEND_ROOT = Path(__file__).resolve().parents[2]
ALEMBIC_INI = BACKEND_ROOT / "alembic.ini"


def alembic_config(database_url: str | None = None) -> Config:
    """Build an Alembic config with an absolute script location.

    ``database_url`` overrides the URL taken from settings (used by tests).
    """
    config = Config(str(ALEMBIC_INI))
    config.set_main_option("script_location", str(BACKEND_ROOT / "alembic"))
    if database_url is not None:
        # ConfigParser interpolation treats '%' specially.
        config.set_main_option("sqlalchemy.url", database_url.replace("%", "%%"))
    return config


def expected_head_revisions() -> tuple[str, ...]:
    """Head revision(s) defined in the migration scripts shipped with this build."""
    script = ScriptDirectory.from_config(alembic_config())
    return tuple(sorted(script.get_heads()))
