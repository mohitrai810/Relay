
from pathlib import Path
import os


def get_data_dir() -> Path:
    """Return Relay's persistent user data directory."""
    local_app_data = os.environ.get("LOCALAPPDATA")

    if local_app_data:
        base_dir = Path(local_app_data)
    else:
        base_dir = Path.home() / "AppData" / "Local"

    data_dir = base_dir / "Relay"
    data_dir.mkdir(parents=True, exist_ok=True)

    return data_dir


def get_database_path() -> Path:
    return get_data_dir() / "relay.db"
