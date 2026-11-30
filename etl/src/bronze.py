"""Bronze stage: extract raw Pokémon card data from the TCGdex API.

For every Pokédex number in DEX_RANGE:
  1. page through   GET /cards?dexId=eq:<n>   to discover the card ids
  2. drop TCG Pocket cards (digital game, no market prices)
  3. GET /cards/<id> for each card (full card data + current prices)
  4. write the cards, unmodified, to  <BRONZE_DIR>/<run_date>/pokemon/<dex>.json

Bronze is append-only: every run date gets its own folder and older folders are
never touched (that is how the price history builds up). Rerunning on the same
day resumes: Pokémon whose file already exists are skipped, unless force=True.
"""

import json
import logging
import os
import tempfile
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import quote

import requests
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

from config import Settings

log = logging.getLogger("bronze")

API_BASE = "https://api.tcgdex.net/v2/en"
MAX_PAGES = 100  # safety net so a misbehaving API can't make us loop forever


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


# --------------------------------------------------------------------------- #
# API client
# --------------------------------------------------------------------------- #
class TCGdexClient:
    """Thin wrapper around requests with retries, a polite delay and a request counter."""

    def __init__(self, delay: float, workers: int):
        self.delay = delay
        self._lock = threading.Lock()
        self.requests_made = 0

        # Retry on rate limiting (429) and server errors (5xx). urllib3 waits
        # according to the Retry-After header if present, otherwise it backs
        # off exponentially: 1s, 2s, 4s, 8s, 16s.
        retry = Retry(
            total=5,
            backoff_factor=1,
            status_forcelist=(429, 500, 502, 503, 504),
            allowed_methods=("GET",),
            respect_retry_after_header=True,
        )
        self.session = requests.Session()
        self.session.mount("https://", HTTPAdapter(max_retries=retry, pool_maxsize=max(workers, 10)))
        self.session.headers.update(
            {"User-Agent": "tcgdex-etl-student-project/0.1", "Accept": "application/json"}
        )

    def get(self, path: str, params: dict | None = None):
        """GET a path and return the parsed JSON response."""
        response = self.session.get(f"{API_BASE}{path}", params=params, timeout=30)
        with self._lock:
            self.requests_made += 1
        time.sleep(self.delay)  # be polite to a free, community-run API
        response.raise_for_status()
        return response.json()

    def pocket_set_ids(self) -> set[str]:
        """Ids of all TCG Pocket sets (series 'tcgp')."""
        return {s["id"] for s in self.get("/series/tcgp").get("sets", [])}

    def list_card_ids(self, dex_id: int, page_size: int) -> tuple[list[str], int]:
        """All card ids for one Pokédex number, plus the number of pages it took.

        TCGdex returns no total count, so we stop when a page comes back with
        fewer items than the page size (or empty).
        """
        ids = []
        for page in range(1, MAX_PAGES + 1):
            items = self.get(
                "/cards",
                params={
                    "dexId": f"eq:{dex_id}",  # exact match ('dexId=25' alone is a loose match)
                    "pagination:page": page,
                    "pagination:itemsPerPage": page_size,
                },
            )
            ids.extend(item["id"] for item in items)
            if len(items) < page_size:
                # dict.fromkeys de-duplicates while keeping the API order
                return list(dict.fromkeys(ids)), page
        raise RuntimeError(f"dex {dex_id}: more than {MAX_PAGES} pages, aborting")

    def card(self, card_id: str) -> dict:
        return self.get(f"/cards/{quote(card_id, safe='')}")


# --------------------------------------------------------------------------- #
# Helpers
# --------------------------------------------------------------------------- #
def set_prefix(card_id: str) -> str:
    """'A1-001' -> 'A1', 'P-A-001' -> 'P-A', 'sv03.5-006' -> 'sv03.5'."""
    return card_id.rsplit("-", 1)[0]


def write_json_atomic(data: dict, path: Path) -> None:
    """Write to a temp file and rename, so a half-written file never exists."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


# --------------------------------------------------------------------------- #
# Per-Pokémon extraction
# --------------------------------------------------------------------------- #
def extract_pokemon(
    client: TCGdexClient,
    pool: ThreadPoolExecutor,
    dex_id: int,
    out_path: Path,
    run_date: str,
    page_size: int,
    pocket_sets: set[str],
) -> dict:
    """Extract one Pokémon. Writes its file only if every card was fetched."""
    started = time.monotonic()

    all_ids, page_count = client.list_card_ids(dex_id, page_size)
    pocket_ids = [cid for cid in all_ids if set_prefix(cid) in pocket_sets]
    card_ids = [cid for cid in all_ids if set_prefix(cid) not in pocket_sets]

    def fetch(card_id: str):
        try:
            return card_id, {"fetched_at": utc_now(), "payload": client.card(card_id)}, None
        except Exception as exc:  # recorded below, the run carries on
            return card_id, None, f"{type(exc).__name__}: {exc}"

    cards, failed = [], {}
    for card_id, record, error in pool.map(fetch, card_ids):
        if error:
            failed[card_id] = error
        else:
            cards.append(record)

    result = {
        "dex_id": dex_id,
        "list_page_count": page_count,
        "pocket_excluded": len(pocket_ids),
        "cards_fetched": len(cards),
        "seconds": round(time.monotonic() - started, 2),
    }

    if failed:
        for card_id, error in failed.items():
            log.warning("dex %d: card %s failed: %s", dex_id, card_id, error)
        return {**result, "status": "failed", "failed_cards": failed}

    document = {
        "_meta": {
            "dex_id": dex_id,
            "run_date": run_date,
            "written_at": utc_now(),
            "list_page_count": page_count,
            "card_count": len(cards),
            "pocket_excluded_ids": pocket_ids,
        },
        "cards": cards,
    }
    write_json_atomic(document, out_path)
    return {**result, "status": "written"}


# --------------------------------------------------------------------------- #
# Stage entry point
# --------------------------------------------------------------------------- #
def run(settings: Settings, run_date: str, force: bool = False) -> dict:
    run_dir = settings.bronze_dir / run_date
    pokemon_dir = run_dir / "pokemon"
    pokemon_dir.mkdir(parents=True, exist_ok=True)

    # Leftovers from a crashed run are never valid data
    for leftover in pokemon_dir.glob(".*.tmp"):
        leftover.unlink()

    client = TCGdexClient(settings.request_delay, settings.workers)
    started_at, t0 = utc_now(), time.monotonic()

    pocket_sets = client.pocket_set_ids() if settings.exclude_pocket else set()
    log.info(
        "Bronze run %s: %d Pokémon (%s), %d Pocket sets excluded, output %s",
        run_date, len(settings.dex_ids), settings.dex_range, len(pocket_sets), run_dir,
    )

    written = skipped = cards_fetched = pocket_excluded = 0
    failed = []
    with ThreadPoolExecutor(max_workers=settings.workers) as pool:
        for i, dex_id in enumerate(settings.dex_ids, 1):
            out_path = pokemon_dir / f"{dex_id:04d}.json"
            prefix = f"[{i}/{len(settings.dex_ids)}] dex {dex_id}"

            if out_path.exists() and not force:
                log.info("%s: already extracted today, skipping", prefix)
                skipped += 1
                continue

            try:
                result = extract_pokemon(
                    client, pool, dex_id, out_path, run_date, settings.page_size, pocket_sets
                )
            except Exception as exc:  # e.g. a list page failed after all retries
                log.error("%s: failed: %s", prefix, exc)
                failed.append({"dex_id": dex_id, "error": f"{type(exc).__name__}: {exc}"})
                continue

            log.info(
                "%s: %s, %d cards (%d Pocket excluded, %d pages) in %.1fs",
                prefix, result["status"], result["cards_fetched"], result["pocket_excluded"],
                result["list_page_count"], result["seconds"],
            )
            if result["status"] == "written":
                written += 1
                cards_fetched += result["cards_fetched"]
                pocket_excluded += result["pocket_excluded"]
            else:
                failed.append({"dex_id": dex_id, "failed_cards": result["failed_cards"]})

    summary = {
        "stage": "bronze",
        "run_date": run_date,
        "dex_range": settings.dex_range,
        "started_at": started_at,
        "finished_at": utc_now(),
        "duration_seconds": round(time.monotonic() - t0, 1),
        "pokemon_written": written,
        "pokemon_skipped": skipped,
        "pokemon_failed": len(failed),
        "cards_fetched": cards_fetched,
        "pocket_cards_excluded": pocket_excluded,
        "http_requests": client.requests_made,
        "failed": failed,
    }
    write_json_atomic(summary, run_dir / "_manifest.json")
    return summary
