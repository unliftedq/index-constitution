"""Index Constitution: point-in-time constituents for major stock indices.

Embedded datasets:

- ``csi300``     — CSI 300 (Shanghai/Shenzhen)
- ``csi500``     — CSI 500 (Shanghai/Shenzhen)
- ``sp500``      — S&P 500
- ``nasdaq100``  — NASDAQ-100
- ``dow30``      — Dow Jones Industrial Average

Normalized v2.0 schema (all ``snake_case``):

- ``security/{us,cn}.csv`` — canonical security master (``entity_id``,
  ``symbol``, ``name``, ``share_class``, ``security_type``, ``exchange``,
  ``currency``)
- ``metadata/indices.csv`` — index metadata including ``inception_date``,
  ``history_start_date``, ``reliable_from``, and expected count bounds
- ``history/{index}.csv``  — normalized intervals (``entity_id``, ``symbol``,
  ``opt_in``, ``opt_out``); automatically joined with the security master
  when loaded via ``history()`` / ``constituents_at()``
- ``latest/{index}.csv``   — derived active snapshot (``entity_id``,
  ``symbol``, ``name``, ``opt_in``)
- ``event/{us,cn}.csv``    — corporate action audit trail
"""

from __future__ import annotations

import re
from datetime import date, datetime
from functools import lru_cache
from importlib.metadata import PackageNotFoundError
from importlib.metadata import version as _pkg_version
from importlib.resources import files
from pathlib import Path
from typing import Literal, TypedDict, Union

import pandas as pd

__all__ = [
    "INDICES",
    "REGIONS",
    "SymbolStatus",
    "IndexInfo",
    "list_indices",
    "index_info",
    "securities",
    "load",
    "latest",
    "history",
    "constituents_at",
    "is_member",
    "changes",
    "membership_history",
    "events",
    "resolve_symbol",
    "symbol_status",
    "format_symbol",
    "__version__",
]


def _resolve_version() -> str:
    try:
        return _pkg_version("index-constitution")
    except PackageNotFoundError:  # pragma: no cover - uninstalled source checkout
        pyproject = Path(__file__).resolve().parents[2] / "pyproject.toml"
        if pyproject.is_file():
            match = re.search(
                r'(?m)^version\s*=\s*"([^"]+)"',
                pyproject.read_text(encoding="utf-8"),
            )
            if match:
                return match.group(1)
        return "0.0.0+unknown"


__version__ = _resolve_version()

INDICES: tuple[str, ...] = ("csi300", "csi500", "sp500", "nasdaq100", "dow30")
REGIONS: tuple[str, ...] = ("us", "cn")
_INDEX_REGION: dict[str, Region] = {
    "csi300": "cn",
    "csi500": "cn",
    "sp500": "us",
    "nasdaq100": "us",
    "dow30": "us",
}
_TRANSITION_EVENT_TYPES = frozenset({"ticker_change", "merger", "index_deletion"})
_ENRICH_COLS = ("share_class", "security_type", "exchange", "currency")

Flavor = Literal["latest", "history"]
Region = Literal["us", "cn"]
DateLike = Union[str, date, datetime, pd.Timestamp]
StatusReason = Literal["active", "replaced", "deleted", "historical_only", "unknown"]
SymbolStyle = Literal["canonical", "yahoo", "tushare", "jqdata"]


class SymbolStatus(TypedDict):
    """Structured usability status of a symbol within an index."""

    symbol: str
    found: bool
    is_current: bool
    resolved_symbol: str | None
    resolved_name: str | None
    resolved_is_current: bool
    event_type: str | None
    event_date: pd.Timestamp | None
    reason: StatusReason


class IndexInfo(TypedDict):
    """Summary metadata and coverage bounds for an embedded index dataset."""

    index: str
    region: Region
    currency: str
    current_count: int
    unique_entities: int
    history_rows: int
    unique_symbols: int
    inception_date: pd.Timestamp
    history_start_date: pd.Timestamp
    reliable_from: pd.Timestamp
    latest_change_date: pd.Timestamp
    expected_count_min: int
    expected_count_max: int
    notes: str


def _validate_index(index: str) -> str:
    if index not in INDICES:
        raise ValueError(
            f"Unknown index {index!r}. Available: {', '.join(INDICES)}"
        )
    return index


def _validate_region(region: str) -> Region:
    if region not in REGIONS:
        raise ValueError(
            f"Unknown region {region!r}. Available: {', '.join(REGIONS)}"
        )
    return region  # type: ignore[return-value]


def _resolve_region(
    index: str | None,
    region: Region | None,
) -> Region | None:
    if region is not None:
        _validate_region(region)
    if index is not None:
        _validate_index(index)
        expected = _INDEX_REGION[index]
        if region is not None and region != expected:
            raise ValueError(
                f"Index {index!r} belongs to region {expected!r}, not {region!r}"
            )
        return expected
    return region


def _normalize_date(when: DateLike) -> pd.Timestamp:
    """Convert ``when`` to a timezone-naive midnight ``pd.Timestamp``.

    For timezone-aware inputs, the timezone is stripped while preserving the
    caller's calendar date rather than shifting across midnight to UTC.
    """
    ts = pd.Timestamp(when)
    if pd.isna(ts):
        raise ValueError(f"Invalid date: {when!r}")
    if ts.tzinfo is not None:
        ts = ts.tz_localize(None)
    return ts.normalize()


def _data_csv_resource(category: str, name: str):
    pkg_resource = files(__package__).joinpath("_data", category, f"{name}.csv")
    if pkg_resource.is_file():
        return pkg_resource
    repo_path = Path(__file__).resolve().parents[2] / category / f"{name}.csv"
    if repo_path.is_file():
        return repo_path
    raise FileNotFoundError(
        f"Embedded dataset not found for {category}/{name}.csv"
    )


def _read_csv_resource(category: str, name: str) -> pd.DataFrame:
    resource = _data_csv_resource(category, name)
    with resource.open("r", encoding="utf-8-sig") as fh:
        return pd.read_csv(
            fh,
            dtype=str,
            na_values=[""],
            keep_default_na=False,
        )


@lru_cache(maxsize=None)
def _load_metadata_cached() -> pd.DataFrame:
    df = _read_csv_resource("metadata", "indices")
    for col in ("inception_date", "history_start_date", "reliable_from"):
        df[col] = pd.to_datetime(df[col], format="%Y-%m-%d", errors="raise")
    for col in ("expected_count_min", "expected_count_max"):
        df[col] = df[col].astype(int)
    return df.set_index("index", drop=False)


@lru_cache(maxsize=None)
def _load_securities_cached(region: Region) -> pd.DataFrame:
    df = _read_csv_resource("security", region)
    df["region"] = region
    return df


@lru_cache(maxsize=None)
def _load_index_cached(
    flavor: Flavor,
    index: str,
    enrich: bool = False,
) -> pd.DataFrame:
    df = _read_csv_resource(flavor, index)
    for col in ("opt_in", "opt_out"):
        if col in df.columns:
            df[col] = pd.to_datetime(df[col], format="%Y-%m-%d", errors="raise")

    sec = _load_securities_cached(_INDEX_REGION[index])
    if flavor == "history":
        join_cols = ["entity_id", "symbol", "name"] + (
            list(_ENRICH_COLS) if enrich else []
        )
        merged = df.merge(
            sec[join_cols],
            on=["entity_id", "symbol"],
            how="left",
            validate="many_to_one",
        )
        ordered_cols = (
            ["entity_id", "symbol", "name", *_ENRICH_COLS, "opt_in", "opt_out"]
            if enrich
            else ["entity_id", "symbol", "name", "opt_in", "opt_out"]
        )
        return merged[ordered_cols]

    if enrich:
        merged = df.merge(
            sec[["entity_id", "symbol", *_ENRICH_COLS]],
            on=["entity_id", "symbol"],
            how="left",
            validate="one_to_one",
        )
        return merged[["entity_id", "symbol", "name", *_ENRICH_COLS, "opt_in"]]
    return df[["entity_id", "symbol", "name", "opt_in"]]


@lru_cache(maxsize=None)
def _load_events_cached(region: Region) -> pd.DataFrame:
    df = _read_csv_resource("event", region)
    df["event_date"] = pd.to_datetime(
        df["event_date"], format="%Y-%m-%d", errors="raise"
    )
    return df.sort_values("event_date", kind="stable").reset_index(drop=True)


def list_indices() -> list[str]:
    """Return the names of all embedded indices."""
    return list(INDICES)


def securities(region: Region | None = None) -> pd.DataFrame:
    """Return the canonical security master table.

    Columns: ``entity_id``, ``symbol``, ``name``, ``share_class``,
    ``security_type``, ``exchange``, ``currency``, and ``region``.
    """
    if region is not None:
        return _load_securities_cached(_validate_region(region)).copy()
    frames = [_load_securities_cached(r) for r in REGIONS]
    return (
        pd.concat(frames, ignore_index=True)
        .sort_values(["region", "symbol", "entity_id"], kind="stable")
        .reset_index(drop=True)
    )


def index_info(index: str) -> IndexInfo:
    """Return summary metadata and coverage bounds for ``index``."""
    _validate_index(index)
    meta = _load_metadata_cached().loc[index]
    hist = _load_index_cached("history", index)
    lat = _load_index_cached("latest", index)
    max_in = hist["opt_in"].max()
    max_out = hist["opt_out"].dropna().max()
    latest_change = max(d for d in (max_in, max_out) if pd.notna(d))
    return {
        "index": index,
        "region": _INDEX_REGION[index],
        "currency": str(meta["currency"]),
        "current_count": len(lat),
        "unique_entities": int(lat["entity_id"].nunique()),
        "history_rows": len(hist),
        "unique_symbols": int(hist["symbol"].nunique()),
        "inception_date": meta["inception_date"],
        "history_start_date": meta["history_start_date"],
        "reliable_from": meta["reliable_from"],
        "latest_change_date": latest_change,
        "expected_count_min": int(meta["expected_count_min"]),
        "expected_count_max": int(meta["expected_count_max"]),
        "notes": str(meta["notes"]),
    }


def load(
    index: str,
    flavor: Flavor = "latest",
    *,
    enrich: bool = False,
) -> pd.DataFrame:
    """Load an embedded dataset as a pandas DataFrame.

    Embedded CSVs are parsed once and cached in memory; each call returns a
    defensive copy with date columns parsed to ``datetime64[ns]``. Pass
    ``enrich=True`` to also include ``share_class``, ``security_type``,
    ``exchange``, and ``currency`` from the security master.
    """
    _validate_index(index)
    if flavor not in ("latest", "history"):
        raise ValueError(f"flavor must be 'latest' or 'history', got {flavor!r}")
    return _load_index_cached(flavor, index, enrich).copy()


def latest(index: str, *, enrich: bool = False) -> pd.DataFrame:
    """Shortcut for ``load(index, 'latest', enrich=enrich)``."""
    return load(index, "latest", enrich=enrich)


def history(index: str, *, enrich: bool = False) -> pd.DataFrame:
    """Shortcut for ``load(index, 'history', enrich=enrich)``."""
    return load(index, "history", enrich=enrich)


def constituents_at(
    index: str,
    when: DateLike,
    *,
    enrich: bool = False,
    deduplicate_entities: bool = False,
) -> pd.DataFrame:
    """Return constituents that were members of ``index`` on date ``when``.

    A row qualifies if ``opt_in <= when`` and (``opt_out`` is missing
    or ``opt_out > when``). Timezone-aware timestamps have their timezone
    stripped while keeping the caller's calendar date.

    Pass ``deduplicate_entities=True`` to keep at most one row per issuer
    (collapsing dual-class shares such as ``GOOG``/``GOOGL`` by ``entity_id``).
    """
    _validate_index(index)
    ts = _normalize_date(when)
    df = _load_index_cached("history", index, enrich)
    opt_in = df["opt_in"]
    opt_out = df["opt_out"]
    mask = (opt_in <= ts) & (opt_out.isna() | (opt_out > ts))
    out = df.loc[mask]
    if deduplicate_entities:
        out = out.drop_duplicates(subset=["entity_id"], keep="first")
    return out.reset_index(drop=True)


def is_member(index: str, symbol: str, when: DateLike) -> bool:
    """Return True if ``symbol`` was a constituent of ``index`` on ``when``."""
    _validate_index(index)
    ts = _normalize_date(when)
    df = _load_index_cached("history", index)
    mask = (
        (df["symbol"] == symbol)
        & (df["opt_in"] <= ts)
        & (df["opt_out"].isna() | (df["opt_out"] > ts))
    )
    return bool(mask.any())


def changes(
    index: str,
    start: DateLike | None = None,
    end: DateLike | None = None,
) -> pd.DataFrame:
    """Return constituent additions and removals for ``index``.

    Optionally filters events to the inclusive date window ``[start, end]``.
    The returned DataFrame has columns ``date``, ``action`` (``"add"`` or
    ``"remove"``), ``entity_id``, ``symbol``, and ``name``, sorted by
    ``date``, ``action``, ``symbol``, and ``entity_id``.
    """
    _validate_index(index)
    start_ts = _normalize_date(start) if start is not None else None
    end_ts = _normalize_date(end) if end is not None else None
    if start_ts is not None and end_ts is not None and start_ts > end_ts:
        raise ValueError(
            f"start ({start_ts.date()}) must be <= end ({end_ts.date()})"
        )

    df = _load_index_cached("history", index)

    add_mask = pd.Series(True, index=df.index)
    if start_ts is not None:
        add_mask &= df["opt_in"] >= start_ts
    if end_ts is not None:
        add_mask &= df["opt_in"] <= end_ts
    adds = df.loc[add_mask, ["opt_in", "entity_id", "symbol", "name"]].rename(
        columns={"opt_in": "date"}
    )
    adds["action"] = "add"

    rem_mask = df["opt_out"].notna()
    if start_ts is not None:
        rem_mask &= df["opt_out"] >= start_ts
    if end_ts is not None:
        rem_mask &= df["opt_out"] <= end_ts
    removes = df.loc[rem_mask, ["opt_out", "entity_id", "symbol", "name"]].rename(
        columns={"opt_out": "date"}
    )
    removes["action"] = "remove"

    out = pd.concat([adds, removes], ignore_index=True)
    out = out[["date", "action", "entity_id", "symbol", "name"]]
    if out.empty:
        out["date"] = pd.to_datetime(out["date"])
        return out
    return out.sort_values(
        ["date", "action", "symbol", "entity_id"], kind="stable"
    ).reset_index(drop=True)


def _trace_symbol_chain(
    symbol: str,
    region_events: pd.DataFrame,
) -> tuple[
    str | None,
    str | None,
    pd.Series | None,
    list[tuple[str, pd.Timestamp | None]],
    bool,
]:
    """Trace chronological ticker_change/merger/index_deletion transitions from ``symbol``.

    ``name_change`` rows are intentionally ignored because they do not change
    or retire the ticker symbol.
    """
    transitions = region_events.loc[
        region_events["event_type"].isin(_TRANSITION_EVENT_TYPES)
    ]

    current: str = symbol
    min_date: pd.Timestamp | None = None
    last_event: pd.Series | None = None
    last_name: str | None = None
    hops: list[tuple[str, pd.Timestamp | None]] = [(symbol, None)]
    visited: set[str] = {symbol}

    while True:
        matches = transitions.loc[transitions["old_symbol"] == current]
        if min_date is not None:
            matches = matches.loc[matches["event_date"] >= min_date]
        if matches.empty:
            return current, last_name, last_event, hops, False

        event = matches.iloc[-1] if min_date is None else matches.iloc[0]
        last_event = event

        new_sym = event["new_symbol"]
        if (
            event["event_type"] == "index_deletion"
            or pd.isna(new_sym)
            or new_sym == ""
        ):
            return None, None, last_event, hops, True

        new_sym_str = str(new_sym)
        last_name = None if pd.isna(event["new_name"]) else str(event["new_name"])
        if new_sym_str in visited:
            return new_sym_str, last_name, last_event, hops, False

        visited.add(new_sym_str)
        hops.append((new_sym_str, event["event_date"]))
        current = new_sym_str
        min_date = event["event_date"]


def resolve_symbol(
    symbol: str,
    *,
    index: str | None = None,
    region: Region | None = None,
) -> str | None:
    """Resolve ``symbol`` through chronological ticker-change and merger events.

    - Follows multi-hop rename/merger chains in chronological order.
    - Ignores ``name_change`` events (the ticker remains valid).
    - Returns ``None`` if ``symbol`` or a chronological successor has an
      ``index_deletion`` event (symbol no longer queryable with no successor).
    - When ``index`` is provided, returns ``symbol`` immediately if active in
      ``latest(index)``, and returns ``None`` if neither ``symbol`` nor any
      symbol in its chain ever appeared in ``history(index)``.
    - When only ``region`` (or neither ``index`` nor ``region``) is provided,
      an unchanged symbol with no events is returned as-is.
    """
    resolved_region = _resolve_region(index, region)
    if index is not None:
        latest_symbols = set(_load_index_cached("latest", index)["symbol"])
        if symbol in latest_symbols:
            return symbol

    region_events = _concat_region_events(resolved_region)
    terminal_symbol, _, _, hops, is_delisted = _trace_symbol_chain(
        symbol, region_events
    )

    if index is not None:
        hist_symbols = set(_load_index_cached("history", index)["symbol"])
        chain_symbols = {sym for sym, _ in hops}
        if not (chain_symbols & hist_symbols):
            return None

    return None if is_delisted else terminal_symbol


def membership_history(
    index: str,
    symbol: str,
    *,
    resolve: bool = False,
    enrich: bool = False,
) -> pd.DataFrame:
    """Return all membership intervals for ``symbol`` in ``index``.

    By default matches ``symbol`` strictly. Pass ``resolve=True`` to follow
    chronological ``ticker_change``/``merger`` events from ``symbol`` and
    collect the company's intervals across renamed tickers without pulling in
    earlier unrelated companies that previously used the same ticker.
    """
    _validate_index(index)
    df = _load_index_cached("history", index, enrich)

    if not resolve:
        return (
            df.loc[df["symbol"] == symbol]
            .sort_values("opt_in", kind="stable")
            .reset_index(drop=True)
        )

    region_events = _load_events_cached(_INDEX_REGION[index])
    _, _, _, hops, _ = _trace_symbol_chain(symbol, region_events)

    frames: list[pd.DataFrame] = []
    for hop_sym, introduced_at in hops:
        rows = df.loc[df["symbol"] == hop_sym]
        if rows.empty:
            continue
        if introduced_at is not None:
            active_on_or_after = rows.loc[
                rows["opt_out"].isna() | (rows["opt_out"] > introduced_at)
            ]
            if not active_on_or_after.empty:
                rows = active_on_or_after
        frames.append(rows)

    if not frames:
        return df.iloc[0:0].reset_index(drop=True)
    return (
        pd.concat(frames, ignore_index=True)
        .drop_duplicates()
        .sort_values("opt_in", kind="stable")
        .reset_index(drop=True)
    )


def symbol_status(index: str, symbol: str) -> SymbolStatus:
    """Return whether ``symbol`` is directly usable in ``index`` today."""
    _validate_index(index)
    hist = _load_index_cached("history", index)
    latest_df = _load_index_cached("latest", index)

    latest_match = latest_df.loc[latest_df["symbol"] == symbol]
    if not latest_match.empty:
        row = latest_match.iloc[0]
        return {
            "symbol": symbol,
            "found": True,
            "is_current": True,
            "resolved_symbol": symbol,
            "resolved_name": row["name"],
            "resolved_is_current": True,
            "event_type": None,
            "event_date": None,
            "reason": "active",
        }

    region_events = _load_events_cached(_INDEX_REGION[index])
    terminal_symbol, terminal_name, last_event, hops, is_delisted = (
        _trace_symbol_chain(symbol, region_events)
    )
    hist_symbols = set(hist["symbol"])
    chain_symbols = {sym for sym, _ in hops}

    if last_event is not None and (chain_symbols & hist_symbols):
        if is_delisted or terminal_symbol is None:
            return {
                "symbol": symbol,
                "found": True,
                "is_current": False,
                "resolved_symbol": None,
                "resolved_name": None,
                "resolved_is_current": False,
                "event_type": last_event["event_type"],
                "event_date": last_event["event_date"],
                "reason": "deleted",
            }

        successor = latest_df.loc[latest_df["symbol"] == terminal_symbol]
        resolved_is_current = not successor.empty
        if resolved_is_current:
            resolved_name: str | None = successor.iloc[0]["name"]
        else:
            hist_succ = hist.loc[hist["symbol"] == terminal_symbol]
            if not hist_succ.empty:
                resolved_name = hist_succ.iloc[-1]["name"]
            else:
                resolved_name = terminal_name

        return {
            "symbol": symbol,
            "found": True,
            "is_current": False,
            "resolved_symbol": terminal_symbol,
            "resolved_name": resolved_name,
            "resolved_is_current": resolved_is_current,
            "event_type": last_event["event_type"],
            "event_date": last_event["event_date"],
            "reason": "replaced",
        }

    hist_match = hist.loc[hist["symbol"] == symbol]
    if not hist_match.empty:
        row = hist_match.sort_values(
            "opt_out", kind="stable", na_position="last"
        ).iloc[-1]
        return {
            "symbol": symbol,
            "found": True,
            "is_current": False,
            "resolved_symbol": None,
            "resolved_name": None,
            "resolved_is_current": False,
            "event_type": None,
            "event_date": row["opt_out"],
            "reason": "historical_only",
        }

    return {
        "symbol": symbol,
        "found": False,
        "is_current": False,
        "resolved_symbol": None,
        "resolved_name": None,
        "resolved_is_current": False,
        "event_type": None,
        "event_date": None,
        "reason": "unknown",
    }


def _concat_region_events(region: Region | None) -> pd.DataFrame:
    if region is not None:
        return _load_events_cached(region)
    frames = [_load_events_cached(r) for r in REGIONS]
    return (
        pd.concat(frames, ignore_index=True)
        .sort_values("event_date", kind="stable")
        .reset_index(drop=True)
    )


def events(
    index: str | None = None,
    region: Region | None = None,
) -> pd.DataFrame:
    """Return ticker/name change, merger, and index_deletion events."""
    resolved_region = _resolve_region(index, region)
    df = _concat_region_events(resolved_region)

    if index is None:
        return df.copy()

    relevant = set(_load_index_cached("history", index)["symbol"])
    tc = df.loc[df["event_type"] == "ticker_change", ["old_symbol", "new_symbol"]]
    changed = True
    while changed:
        changed = False
        for old_sym, new_sym in tc.itertuples(index=False, name=None):
            if pd.isna(old_sym) or pd.isna(new_sym):
                continue
            if new_sym in relevant and old_sym not in relevant:
                relevant.add(old_sym)
                changed = True
            elif old_sym in relevant and new_sym not in relevant:
                relevant.add(new_sym)
                changed = True

    mask = df["old_symbol"].isin(relevant) | df["new_symbol"].isin(relevant)
    return df.loc[mask].reset_index(drop=True)


_CN_CANON_RE = re.compile(r"^(SH|SZ)(\d{6})$")
_CN_SUFFIX_RE = re.compile(r"^(\d{6})\.(SH|SS|SZ|XSHG|XSHE)$")
_US_DASH_CLASS_RE = re.compile(r"^([A-Z]+)-([A-Z])$")
_US_DOT_CLASS_RE = re.compile(r"^([A-Z]+)\.([A-Z])$")


def format_symbol(symbol: str, style: SymbolStyle = "canonical") -> str:
    """Convert a ticker between repository canonical format and vendor formats.

    Supported ``style`` values:

    - ``"canonical"``: ``SH600519`` / ``SZ000001`` / ``BRK.B``
    - ``"yahoo"``:     ``600519.SS`` / ``000001.SZ`` / ``BRK-B``
    - ``"tushare"``:   ``600519.SH`` / ``000001.SZ`` / ``BRK.B``
    - ``"jqdata"``:    ``600519.XSHG`` / ``000001.XSHE`` / ``BRK.B``
    """
    if style not in ("canonical", "yahoo", "tushare", "jqdata"):
        raise ValueError(
            f"Unknown style {style!r}. Available: canonical, yahoo, tushare, jqdata"
        )

    s = symbol.strip().upper()

    # Parse China A-share symbols in any supported notation.
    cn_exchange: str | None = None
    cn_code: str | None = None
    m_cn = _CN_CANON_RE.match(s)
    if m_cn:
        cn_exchange, cn_code = m_cn.group(1), m_cn.group(2)
    else:
        m_suf = _CN_SUFFIX_RE.match(s)
        if m_suf:
            cn_code = m_suf.group(1)
            suf = m_suf.group(2)
            cn_exchange = "SH" if suf in ("SH", "SS", "XSHG") else "SZ"

    if cn_exchange is not None and cn_code is not None:
        if style == "canonical":
            return f"{cn_exchange}{cn_code}"
        if style == "yahoo":
            return f"{cn_code}.{'SS' if cn_exchange == 'SH' else 'SZ'}"
        if style == "tushare":
            return f"{cn_code}.{cn_exchange}"
        return f"{cn_code}.{'XSHG' if cn_exchange == 'SH' else 'XSHE'}"

    # Parse US share-class dot/dash notation (e.g. BRK.B <-> BRK-B).
    if style == "yahoo":
        m_dot = _US_DOT_CLASS_RE.match(s)
        if m_dot:
            return f"{m_dot.group(1)}-{m_dot.group(2)}"
        return s

    m_dash = _US_DASH_CLASS_RE.match(s)
    if m_dash:
        return f"{m_dash.group(1)}.{m_dash.group(2)}"
    return s
