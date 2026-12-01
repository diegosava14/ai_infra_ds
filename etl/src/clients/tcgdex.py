"""HTTP client for the TCGdex API (https://tcgdex.dev).

Handles retries (429 / 5xx, honouring Retry-After), a polite delay after each
request, pagination of card lists and a thread-safe request counter.
"""

import threading
import time
from urllib.parse import quote

import requests
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

API_BASE = "https://api.tcgdex.net/v2/en"
MAX_PAGES = 100  # safety net so a misbehaving API can't make us loop forever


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
