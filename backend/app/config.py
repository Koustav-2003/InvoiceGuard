"""Local configuration shared by all three processes."""
import os
from pathlib import Path
from dataclasses import dataclass, field

from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parents[2]
load_dotenv(ROOT / ".env")
MAX_FILE_BYTES = 10 * 1024 * 1024
MAX_PAGES = 20
ALLOWED = {".pdf", ".txt", ".json"}


@dataclass(frozen=True)
class Settings:
    data_dir: Path = field(default_factory=lambda: Path(os.getenv("INVOICEGUARD_DATA_DIR", str(ROOT / "data"))).resolve())
    gemini_key: str = field(default_factory=lambda: os.getenv("GEMINI_API_KEY", "").strip())
    gemini_model: str = field(default_factory=lambda: os.getenv("GEMINI_MODEL", "gemini-3.5-flash-lite").strip())
    interval: int = field(default_factory=lambda: int(os.getenv("SCAN_INTERVAL_SECONDS", "60")))
    max_attempts: int = field(default_factory=lambda: int(os.getenv("MAX_ATTEMPTS", "3")))
    retry_base: int = field(default_factory=lambda: int(os.getenv("RETRY_BASE_SECONDS", "60")))
    lease: int = field(default_factory=lambda: int(os.getenv("LEASE_SECONDS", "180")))

    def __post_init__(self):
        if not (1 <= self.interval <= 3600 and 1 <= self.max_attempts <= 5
                and 1 <= self.retry_base <= 3600 and 60 <= self.lease <= 3600):
            raise ValueError("Check worker interval, max attempts, retry delay and lease settings.")

    @property
    def db(self):
        return self.data_dir / "invoiceguard.sqlite3"

    @property
    def inbox(self):
        return self.data_dir / "inbox"

    @property
    def archive(self):
        return self.data_dir / "archive"
