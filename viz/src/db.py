"""Read-only access to the pipeline's Postgres database.

viz never writes: it only reads the tables the other containers produce
(bronze/silver/gold from the ETL, predictions from ML). Those table names and
columns are the contract between the containers.
"""

import os

import pandas as pd
import psycopg
import streamlit as st


def conninfo() -> dict:
    """Connection settings from environment variables (same names as the etl container)."""
    return {
        "host": os.getenv("POSTGRES_HOST", "localhost"),  # "db" inside Compose
        "port": int(os.getenv("POSTGRES_PORT", "5432")),
        "user": os.getenv("POSTGRES_USER", "tcg"),
        "password": os.getenv("POSTGRES_PASSWORD", "tcg"),
        "dbname": os.getenv("POSTGRES_DB", "tcg"),
    }


@st.cache_data(ttl=300, show_spinner=False)  # re-query at most every 5 minutes
def query(sql: str, params: tuple = ()) -> pd.DataFrame:
    """Run a SELECT and return the result as a DataFrame."""
    with psycopg.connect(**conninfo(), connect_timeout=5) as conn, conn.cursor() as cur:
        cur.execute(sql, params)
        columns = [c.name for c in cur.description]
        return pd.DataFrame(cur.fetchall(), columns=columns)


@st.cache_data(ttl=300, show_spinner=False)
def table_exists(qualified_name: str) -> bool:
    """True if e.g. 'gold.price_evolution' exists, so pages can wait for other stages."""
    df = query("SELECT to_regclass(%s) IS NOT NULL AS ok", (qualified_name,))
    return bool(df.loc[0, "ok"])
