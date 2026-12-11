"""HTTP client for PokéAPI (https://pokeapi.co), used to name Pokédex numbers.

Same rules as the TCGdex client: retries on 429 / 5xx and a polite delay.
"""

import time

import requests
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

API_BASE = "https://pokeapi.co/api/v2"


class PokeAPIClient:
    def __init__(self, delay: float):
        self.delay = delay
        self.requests_made = 0
        retry = Retry(
            total=5,
            backoff_factor=1,
            status_forcelist=(429, 500, 502, 503, 504),
            allowed_methods=("GET",),
            respect_retry_after_header=True,
        )
        self.session = requests.Session()
        self.session.mount("https://", HTTPAdapter(max_retries=retry))
        self.session.headers.update(
            {"User-Agent": "tcgdex-etl-student-project/0.1", "Accept": "application/json"}
        )

    def species(self, dex_id: int) -> dict:
        """GET /pokemon-species/<dex_id>: names in every language, among other things."""
        response = self.session.get(f"{API_BASE}/pokemon-species/{dex_id}", timeout=30)
        self.requests_made += 1
        time.sleep(self.delay)
        response.raise_for_status()
        return response.json()
