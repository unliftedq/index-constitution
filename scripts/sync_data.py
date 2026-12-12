#!/usr/bin/env python3
"""Synchronize derived latest/*.csv snapshots from history/*.csv and security/*.csv.

Run after editing history/*.csv or security/*.csv so latest/*.csv always stays
strictly aligned with the single source of truth.
"""

from __future__ import annotations

import argparse
from pathlib import Path

import pandas as pd

ROOT = Path(__file__).resolve().parent.parent

INDEX_REGION: dict[str, str] = {
    "csi300": "cn",
    "csi500": "cn",
    "sp500": "us",
    "nasdaq100": "us",
    "dow30": "us",
}


def _read_csv(path: Path) -> pd.DataFrame:
    return pd.read_csv(
        path,
        dtype=str,
        na_values=[""],
        keep_default_na=False,
        encoding="utf-8",
    )


def sync_latest(root: Path = ROOT, check_only: bool = False) -> bool:
    """Derive latest/<index>.csv from history/<index>.csv + security/<region>.csv.

    Returns True when all files are already up to date (or written cleanly).
    """
    securities = {
        region: _read_csv(root / "security" / f"{region}.csv")
        for region in sorted(set(INDEX_REGION.values()))
    }
    all_match = True

    for index, region in INDEX_REGION.items():
        hist_path = root / "history" / f"{index}.csv"
        latest_path = root / "latest" / f"{index}.csv"

        hist = _read_csv(hist_path)
        sec = securities[region]

        active = hist.loc[hist["opt_out"].isna(), ["entity_id", "symbol", "opt_in"]]
        merged = active.merge(
            sec[["entity_id", "symbol", "name"]],
            on=["entity_id", "symbol"],
            how="left",
            validate="one_to_one",
        )
        missing = merged.loc[merged["name"].isna(), ["entity_id", "symbol"]]
        if not missing.empty:
            raise ValueError(
                f"{index}: missing security master rows for {missing.to_dict('records')}"
            )

        derived = (
            merged[["entity_id", "symbol", "name", "opt_in"]]
            .sort_values("symbol", kind="stable")
            .reset_index(drop=True)
        )
        expected_text = derived.to_csv(index=False, lineterminator="\n")

        if check_only:
            current_text = (
                latest_path.read_text(encoding="utf-8")
                if latest_path.exists()
                else ""
            )
            if current_text != expected_text:
                print(f"OUT OF SYNC: {latest_path.relative_to(root)}")
                all_match = False
        else:
            latest_path.write_text(expected_text, encoding="utf-8")
            print(f"Synced {latest_path.relative_to(root)} ({len(derived)} rows)")

    return all_match


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--check",
        action="store_true",
        help="Verify latest/*.csv matches derived output without modifying files.",
    )
    args = parser.parse_args()
    ok = sync_latest(check_only=args.check)
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
