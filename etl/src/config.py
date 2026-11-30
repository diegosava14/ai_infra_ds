"""Settings for the ETL, read from environment variables (see .env.example)."""

import os
from dataclasses import dataclass
from pathlib import Path


def parse_dex_range(text: str) -> list[int]:
    """Parse "387-493" (or a single number like "445") into a list of Pokédex numbers."""
    start, _, end = text.strip().partition("-")
    start, end = int(start), int(end or start)
    if not 1 <= start <= end:
        raise ValueError(f"Invalid DEX_RANGE {text!r}, expected e.g. '387-493'")
    return list(range(start, end + 1))


@dataclass(frozen=True)
class Settings:
    dex_range: str
    dex_ids: list[int]
    exclude_pocket: bool
    workers: int
    request_delay: float
    page_size: int
    bronze_dir: Path

    @classmethod
    def from_env(cls) -> "Settings":
        dex_range = os.getenv("DEX_RANGE", "387-493")  # Gen 4 by default
        return cls(
            dex_range=dex_range,
            dex_ids=parse_dex_range(dex_range),
            exclude_pocket=os.getenv("EXCLUDE_POCKET", "true").lower() == "true",
            workers=int(os.getenv("WORKERS", "4")),
            request_delay=float(os.getenv("REQUEST_DELAY", "0.1")),
            page_size=int(os.getenv("PAGE_SIZE", "50")),
            bronze_dir=Path(os.getenv("BRONZE_DIR", "/data/bronze")),
        )
