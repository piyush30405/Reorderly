"""Helpers for reading Alembic migration state without running migrations."""

from pathlib import Path

from alembic.config import Config
from alembic.script import ScriptDirectory
from sqlalchemy.engine import URL

BACKEND_ROOT = Path(__file__).resolve().parents[2]
ALEMBIC_INI = BACKEND_ROOT / "alembic.ini"

# Key under which a SQLAlchemy URL object is handed to alembic/env.py.
DATABASE_URL_ATTRIBUTE = "database_url"


def alembic_config(database_url: URL | None = None) -> Config:
    """Build an Alembic config with an absolute script location.

    ``database_url`` overrides the URL taken from settings (used by tests). It is passed
    as a ``URL`` object through ``Config.attributes`` rather than as an ini string, so
    passwords with special characters never go through string formatting or
    ConfigParser interpolation.
    """
    config = Config(str(ALEMBIC_INI))
    config.set_main_option("script_location", str(BACKEND_ROOT / "alembic"))
    if database_url is not None:
        config.attributes[DATABASE_URL_ATTRIBUTE] = database_url
    return config


def expected_head_revisions() -> tuple[str, ...]:
    """Head revision(s) defined in the migration scripts shipped with this build."""
    script = ScriptDirectory.from_config(alembic_config())
    return tuple(sorted(script.get_heads()))
