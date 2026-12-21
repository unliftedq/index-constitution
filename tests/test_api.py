import re
import subprocess
import sys
from pathlib import Path

import pandas as pd
import pytest

import index_constitution as ic

ROOT = Path(__file__).resolve().parent.parent


@pytest.mark.parametrize("index", ic.INDICES)
def test_latest_loads(index):
    df = ic.latest(index)
    assert list(df.columns) == ["entity_id", "symbol", "name", "opt_in"]
    assert len(df) > 0
    assert pd.api.types.is_datetime64_any_dtype(df["opt_in"])

    enriched = ic.latest(index, enrich=True)
    assert list(enriched.columns) == [
        "entity_id",
        "symbol",
        "name",
        "share_class",
        "security_type",
        "exchange",
        "currency",
        "opt_in",
    ]
    assert len(enriched) == len(df)


@pytest.mark.parametrize("index", ic.INDICES)
def test_history_loads(index):
    df = ic.history(index)
    assert list(df.columns) == ["entity_id", "symbol", "name", "opt_in", "opt_out"]
    assert len(df) > 0
    assert pd.api.types.is_datetime64_any_dtype(df["opt_in"])
    assert pd.api.types.is_datetime64_any_dtype(df["opt_out"])

    enriched = ic.history(index, enrich=True)
    assert list(enriched.columns) == [
        "entity_id",
        "symbol",
        "name",
        "share_class",
        "security_type",
        "exchange",
        "currency",
        "opt_in",
        "opt_out",
    ]
    assert len(enriched) == len(df)


@pytest.mark.parametrize("index", ic.INDICES)
def test_constituents_at_matches_latest_at_latest_change_date(index):
    as_of = ic.index_info(index)["latest_change_date"]
    hist_now = ic.constituents_at(index, as_of)
    latest_df = ic.latest(index)
    assert set(hist_now["symbol"]) == set(latest_df["symbol"])
    assert hist_now["symbol"].is_unique


def test_is_member_known_case():
    # Apple has been an S&P 500 member since 1982-11-30.
    assert ic.is_member("sp500", "AAPL", "2020-01-02") is True
    assert ic.is_member("sp500", "AAPL", "1980-01-01") is False


def test_tz_aware_dates_preserve_calendar_date():
    shanghai_dt = pd.Timestamp("2026-10-06 00:00:00", tz="Asia/Shanghai")
    utc_dt = pd.Timestamp("2026-10-06 00:00:00", tz="UTC")

    assert ic.is_member("sp500", "TWLO", shanghai_dt) is True
    assert ic.is_member("sp500", "WBD", shanghai_dt) is False
    pd.testing.assert_frame_equal(
        ic.constituents_at("sp500", shanghai_dt),
        ic.constituents_at("sp500", utc_dt),
    )


def test_cache_returns_defensive_copies():
    df1 = ic.latest("dow30")
    original_sym = df1.loc[0, "symbol"]
    df1.loc[0, "symbol"] = "MUTATED"
    assert ic.latest("dow30").loc[0, "symbol"] == original_sym

    ev1 = ic.events("sp500")
    ev1["old_symbol"] = "MUTATED"
    assert (ic.events("sp500")["old_symbol"] != "MUTATED").all()


def test_version_matches_pyproject():
    text = (ROOT / "pyproject.toml").read_text(encoding="utf-8")
    match = re.search(r'(?m)^version\s*=\s*"([^"]+)"', text)
    assert match is not None
    assert ic.__version__ == match.group(1)


def test_unknown_index():
    with pytest.raises(ValueError):
        ic.load("dax")


def test_list_indices():
    assert set(ic.list_indices()) == set(ic.INDICES)


def test_events_loads():
    df = ic.events()
    expected = {
        "event_date",
        "event_type",
        "old_symbol",
        "new_symbol",
        "old_name",
        "new_name",
        "source_url",
        "notes",
    }
    assert expected <= set(df.columns)
    assert "index" not in df.columns
    assert len(df) > 0
    assert pd.api.types.is_datetime64_any_dtype(df["event_date"])
    assert set(df["event_type"]) <= {"ticker_change", "name_change", "merger", "index_deletion"}


def test_events_filter_by_index_includes_multihop_lineages():
    sp = ic.events("sp500")
    assert len(sp) > 0
    # Multi-hop lineage WLP -> ANTM -> ELV must be included for sp500.
    assert ((sp["old_symbol"] == "WLP") & (sp["new_symbol"] == "ANTM")).any()
    assert ((sp["old_symbol"] == "ANTM") & (sp["new_symbol"] == "ELV")).any()

    sp_symbols = set(ic.history("sp500")["symbol"])
    tc = sp[sp["event_type"] == "ticker_change"]
    reachable = set(sp_symbols)
    changed = True
    while changed:
        changed = False
        for old_sym, new_sym in tc[["old_symbol", "new_symbol"]].itertuples(index=False):
            if new_sym in reachable and old_sym not in reachable:
                reachable.add(old_sym)
                changed = True
            elif old_sym in reachable and new_sym not in reachable:
                reachable.add(new_sym)
                changed = True
    for _, row in sp.iterrows():
        assert row["old_symbol"] in reachable or row["new_symbol"] in reachable


def test_events_unknown_index_and_conflicting_region():
    with pytest.raises(ValueError):
        ic.events("dax")
    with pytest.raises(ValueError):
        ic.events(index="sp500", region="cn")
    with pytest.raises(ValueError):
        ic.events(index="csi300", region="us")


def test_fb_to_meta_canonicalization():
    sp_history = ic.history("sp500")
    assert "FB" not in set(sp_history["symbol"])
    assert "META" in set(sp_history["symbol"])

    members_2020 = ic.constituents_at("sp500", "2020-01-02")
    assert "META" in set(members_2020["symbol"])

    # Old ticker is not auto-resolved.
    assert ic.is_member("sp500", "FB", "2020-01-02") is False
    assert ic.is_member("sp500", "META", "2020-01-02") is True

    sp_events = ic.events("sp500")
    fb_to_meta = sp_events[
        (sp_events["event_type"] == "ticker_change")
        & (sp_events["old_symbol"] == "FB")
        & (sp_events["new_symbol"] == "META")
    ]
    assert len(fb_to_meta) == 1


def test_cn_merger_events():
    csi300_events = ic.events("csi300")
    # CNR (SH601299) merged into CRRC (SH601766) on 2015-06-01.
    cnr = csi300_events[
        (csi300_events["event_type"] == "merger")
        & (csi300_events["old_symbol"] == "SH601299")
        & (csi300_events["new_symbol"] == "SH601766")
    ]
    assert len(cnr) == 1

    # China Merchants Property (SZ000024) absorbed by China Merchants Shekou
    # (SZ001979) on 2015-12-30.
    cmsk = csi300_events[
        (csi300_events["event_type"] == "merger")
        & (csi300_events["old_symbol"] == "SZ000024")
        & (csi300_events["new_symbol"] == "SZ001979")
    ]
    assert len(cmsk) == 1

    # Baotou Aluminum was absorbed by Aluminum Corporation of China.
    baotou = csi300_events[
        (csi300_events["event_type"] == "merger")
        & (csi300_events["old_symbol"] == "SH600472")
        & (csi300_events["new_symbol"] == "SH601600")
    ]
    assert len(baotou) == 1

    csi500_events = ic.events("csi500")
    avic = csi500_events[
        (csi500_events["event_type"] == "merger")
        & (csi500_events["old_symbol"] == "SZ002013")
        & (csi500_events["new_symbol"] == "SH600372")
    ]
    assert len(avic) == 1


def test_cn_index_deletion_uses_latest_removal_date():
    status = ic.symbol_status("csi300", "SH600200")

    assert status["event_type"] == "index_deletion"
    assert status["reason"] == "deleted"
    assert status["event_date"] == pd.Timestamp("2007-10-20")


def test_cn_current_names_are_canonical():
    csi300 = ic.latest("csi300").set_index("symbol")
    csi500 = ic.latest("csi500").set_index("symbol")

    assert csi300.at["SH601006", "name"] == "大秦铁路"
    assert csi300.at["SH601211", "name"] == "国泰海通"
    assert csi300.at["SH688347", "name"] == "华虹宏力"
    assert csi500.at["SZ300765", "name"] == "石药创新"


def test_us_index_deletion_events():
    sp_events = ic.events("sp500")

    ace = sp_events[
        (sp_events["event_type"] == "index_deletion")
        & (sp_events["old_symbol"] == "ACE")
    ]
    assert len(ace) == 1
    row = ace.iloc[0]
    assert pd.isna(row["new_symbol"])
    assert pd.isna(row["new_name"])

    abmd = sp_events[
        (sp_events["event_type"] == "index_deletion")
        & (sp_events["old_symbol"] == "ABMD")
    ]
    assert len(abmd) == 1
    row = abmd.iloc[0]
    assert pd.isna(row["new_symbol"])
    assert pd.isna(row["new_name"])


def test_symbol_status_active_symbol():
    status = ic.symbol_status("sp500", "AAPL")

    assert status["found"] is True
    assert status["is_current"] is True
    assert status["resolved_symbol"] == "AAPL"
    assert status["reason"] == "active"


def test_symbol_status_merger_successors():
    ace = ic.symbol_status("sp500", "ACE")
    assert ace["found"] is True
    assert ace["is_current"] is False
    assert ace["resolved_symbol"] is None
    assert ace["resolved_name"] is None
    assert ace["event_type"] == "index_deletion"
    assert ace["event_date"] == pd.Timestamp("2016-01-19")
    assert ace["reason"] == "deleted"


def test_symbol_status_deleted_symbol():
    abmd = ic.symbol_status("sp500", "ABMD")
    assert abmd["found"] is True
    assert abmd["is_current"] is False
    assert abmd["resolved_symbol"] is None
    assert abmd["resolved_name"] is None
    assert abmd["event_type"] == "index_deletion"
    assert abmd["reason"] == "deleted"


def test_symbol_status_unknown_symbol():
    status = ic.symbol_status("sp500", "NOTASYMBOL")

    assert status["found"] is False
    assert status["is_current"] is False
    assert status["resolved_symbol"] is None
    assert status["reason"] == "unknown"


def test_psky_to_skyd_canonicalization():
    history = ic.history("sp500").set_index("symbol")
    latest = ic.latest("sp500").set_index("symbol")

    assert "PSKY" not in history.index
    assert "PSKY" not in latest.index
    assert history.at["SKYD", "name"] == "Skydance Corporation"
    assert latest.at["SKYD", "opt_in"] == pd.Timestamp("1994-09-30")
    assert ic.is_member("sp500", "SKYD", "2026-10-05") is True
    assert ic.is_member("sp500", "PSKY", "2026-10-05") is False

    status = ic.symbol_status("sp500", "PSKY")
    assert status["resolved_symbol"] == "SKYD"
    assert status["resolved_name"] == "Skydance Corporation"
    assert status["event_type"] == "ticker_change"
    assert status["event_date"] == pd.Timestamp("2026-10-06")


@pytest.mark.parametrize(
    "index,removed,added,effective_date",
    [
        ("sp500", "AVB", "RDDT", "2026-08-18"),
        ("sp500", "TAP", "BE", "2026-09-21"),
        ("sp500", "TTD", "P", "2026-09-21"),
        ("sp500", "BLDR", "ILMN", "2026-09-21"),
        ("sp500", "WBD", "TWLO", "2026-10-06"),
        ("sp500", "KVUE", "OKTA", "2026-11-04"),
        ("sp500", "AES", "SN", "2026-12-02"),
        ("sp500", "TECH", "RKT", "2026-12-04"),
        ("sp500", "ARE", "LNG", "2026-12-21"),
        ("sp500", "MOS", "ROIV", "2026-12-21"),
        ("nasdaq100", "WBD", "MRNA", "2026-10-09"),
        ("nasdaq100", "ALNY", "ANT", "2026-12-21"),
        ("nasdaq100", "CRWV", "GM", "2026-12-21"),
        ("nasdaq100", "DXCM", "HLT", "2026-12-21"),
        ("nasdaq100", "MCHP", "KMB", "2026-12-21"),
        ("nasdaq100", "ODFL", "MDLN", "2026-12-21"),
        ("csi300", "SH601059", "SZ002294", "2026-10-19"),
        ("csi300", "SH600600", "SH688347", "2026-12-11"),
        ("csi500", "SH600363", "SZ301297", "2026-10-09"),
        ("csi500", "SH601198", "SH603083", "2026-10-19"),
        ("csi500", "SH688347", "SH600600", "2026-12-11"),
    ],
)
def test_recent_membership_changes(index, removed, added, effective_date):
    effective = pd.Timestamp(effective_date)
    before = effective - pd.Timedelta(days=1)

    assert ic.is_member(index, removed, before) is True
    assert ic.is_member(index, removed, effective) is False
    assert ic.is_member(index, added, before) is False
    assert ic.is_member(index, added, effective) is True


def test_kraft_heinz_listing_transfer_only_ends_nasdaq_membership():
    assert ic.is_member("nasdaq100", "KHC", "2026-09-13")
    assert not ic.is_member("nasdaq100", "KHC", "2026-09-14")
    assert ic.is_member("sp500", "KHC", "2026-09-14")
    assert ic.symbol_status("nasdaq100", "KHC")["reason"] == "historical_only"


def test_vivmark_preserves_equity_residential_membership():
    assert ic.resolve_symbol("EQR", index="sp500") == "VMRK"
    assert ic.is_member("sp500", "VMRK", "2001-12-03")
    assert ic.symbol_status("sp500", "AVB")["reason"] == "deleted"


def test_vylor_spinoff_temporary_membership():
    assert ic.is_member("sp500", "VYLR", "2026-09-30") is False
    assert ic.is_member("sp500", "VYLR", "2026-10-01") is True
    assert ic.is_member("sp500", "CTVA", "2026-10-05") is True
    assert ic.is_member("sp500", "CTVA", "2026-10-06") is False
    assert len(ic.constituents_at("sp500", "2026-10-01")) == 504
    assert len(ic.constituents_at("sp500", "2026-10-06")) == 503


@pytest.mark.parametrize("index", ["sp500", "nasdaq100"])
def test_wbd_index_deletion_uses_latest_removal_date(index):
    status = ic.symbol_status(index, "WBD")
    assert status["event_type"] == "index_deletion"
    assert status["event_date"] == pd.Timestamp("2026-10-09")
    assert status["resolved_symbol"] is None
    assert status["reason"] == "deleted"


def test_qorvo_index_deletion_preserves_historical_identity():
    status = ic.symbol_status("sp500", "QRVO")
    assert status["event_type"] == "index_deletion"
    assert status["event_date"] == pd.Timestamp("2024-12-23")
    assert status["reason"] == "deleted"
    assert status["resolved_symbol"] is None
    assert ic.is_member("sp500", "QRVO", "2024-01-02") is True


def test_lianchuang_name_change_preserves_symbol():
    history = ic.history("csi500").set_index("symbol")
    assert history.at["SH600363", "name"] == "ST联光"
    events = ic.events("csi500")
    event = events.loc[
        (events["old_symbol"] == "SH600363")
        & (events["event_type"] == "name_change")
    ].iloc[0]
    assert event["event_date"] == pd.Timestamp("2026-09-30")
    assert event["new_name"] == "ST联光"
    assert pd.isna(event["new_symbol"])


@pytest.mark.parametrize(
    "index,count",
    [
        ("csi300", 300),
        ("csi500", 500),
        ("sp500", 503),
        ("nasdaq100", 101),
        ("dow30", 30),
    ],
)
def test_latest_matches_active_history(index, count):
    latest = ic.latest(index)
    active = ic.history(index).loc[lambda df: df["opt_out"].isna()]

    assert len(latest) == count
    assert latest["symbol"].is_unique
    assert active["symbol"].is_unique
    assert set(latest["symbol"]) == set(active["symbol"])


@pytest.mark.parametrize(
    "index,symbols",
    [
        ("sp500", ["SKYD", "RDDT", "BE", "P", "ILMN", "VYLR", "TWLO"]),
        ("nasdaq100", ["MRNA"]),
        ("csi300", ["SZ002294"]),
        ("csi500", ["SZ301297", "SH603083"]),
    ],
)
def test_updated_latest_rows_match_history(index, symbols):
    latest = ic.latest(index).loc[lambda df: df["symbol"].isin(symbols)]
    active = ic.history(index).loc[
        lambda df: df["symbol"].isin(symbols) & df["opt_out"].isna()
    ]

    assert set(latest["symbol"]) == set(symbols)
    columns = ["entity_id", "symbol", "name", "opt_in"]
    pd.testing.assert_frame_equal(
        latest[columns].sort_values("symbol").reset_index(drop=True),
        active[columns].sort_values("symbol").reset_index(drop=True),
    )


def test_symbol_status_name_change_not_misclassified_as_deleted():
    # SH600363 had a name_change on 2026-09-30 and was removed from csi500 on 2026-10-09.
    status = ic.symbol_status("csi500", "SH600363")
    assert status["found"] is True
    assert status["is_current"] is False
    assert status["resolved_symbol"] is None
    assert status["resolved_is_current"] is False
    assert status["event_type"] is None
    assert status["event_date"] == pd.Timestamp("2026-10-09")
    assert status["reason"] == "historical_only"


def test_symbol_status_multihop_and_chronological_chains():
    # Multi-hop active chain: WLP -> ANTM -> ELV
    wlp = ic.symbol_status("sp500", "WLP")
    assert wlp["found"] is True
    assert wlp["is_current"] is False
    assert wlp["resolved_symbol"] == "ELV"
    assert wlp["resolved_name"] == "Elevance Health"
    assert wlp["resolved_is_current"] is True
    assert wlp["event_type"] == "ticker_change"
    assert wlp["event_date"] == pd.Timestamp("2022-06-28")
    assert wlp["reason"] == "replaced"

    # Unrelated index must not claim WLP
    assert ic.symbol_status("dow30", "WLP")["found"] is False

    # Multi-hop into index_deletion: CDAY -> DAY -> deleted
    cday = ic.symbol_status("sp500", "CDAY")
    assert cday["found"] is True
    assert cday["resolved_symbol"] is None
    assert cday["resolved_is_current"] is False
    assert cday["event_type"] == "index_deletion"
    assert cday["event_date"] == pd.Timestamp("2026-02-09")
    assert cday["reason"] == "deleted"

    # Ticker reuse chronological ordering: ACT -> AGN (2015-06-15) skips 2015-03-23 AGN deletion
    # and resolves to 2020-05-12 Allergan plc index deletion.
    act = ic.symbol_status("sp500", "ACT")
    assert act["found"] is True
    assert act["reason"] == "deleted"
    assert act["event_type"] == "index_deletion"
    assert act["event_date"] == pd.Timestamp("2020-05-12")

    # Replaced by non-current successor: KORS -> CPRI (removed from sp500 in 2020)
    kors = ic.symbol_status("sp500", "KORS")
    assert kors["resolved_symbol"] == "CPRI"
    assert kors["resolved_is_current"] is False
    assert kors["reason"] == "replaced"

    # Merger with usable successor: FSR -> USB
    fsr = ic.symbol_status("sp500", "FSR")
    assert fsr["event_type"] == "merger"
    assert fsr["resolved_symbol"] == "USB"
    assert fsr["resolved_is_current"] is True
    assert fsr["reason"] == "replaced"


def test_resolve_symbol():
    assert ic.resolve_symbol("AAPL", index="sp500") == "AAPL"
    assert ic.resolve_symbol("FB", index="sp500") == "META"
    assert ic.resolve_symbol("WLP", index="sp500") == "ELV"
    assert ic.resolve_symbol("WLP", region="us") == "ELV"
    assert ic.resolve_symbol("WLP", index="dow30") is None
    assert ic.resolve_symbol("CDAY", index="sp500") is None
    assert ic.resolve_symbol("JOYG", index="nasdaq100") is None
    assert ic.resolve_symbol("SH600363", index="csi500") == "SH600363"
    assert ic.resolve_symbol("NOTASYMBOL", index="sp500") is None
    with pytest.raises(ValueError):
        ic.resolve_symbol("AAPL", index="sp500", region="cn")


def test_membership_history():
    strict = ic.membership_history("sp500", "WLP")
    assert strict.empty

    resolved = ic.membership_history("sp500", "WLP", resolve=True)
    assert list(resolved["symbol"]) == ["ELV"]

    # SBC -> T excludes the earlier unrelated AT&T Corp. (1976-07-01..2005-11-18).
    sbc_hist = ic.membership_history("sp500", "SBC", resolve=True)
    assert list(sbc_hist["symbol"]) == ["SBC", "T"]
    assert sbc_hist.iloc[0]["opt_in"] == pd.Timestamp("1983-11-30")
    assert sbc_hist.iloc[1]["opt_in"] == pd.Timestamp("2005-12-01")
    assert set(sbc_hist["entity_id"]) == {"us:att"}

    # ACT -> AGN excludes the earlier original Allergan Inc. (1976-07-01..2015-03-23).
    act_hist = ic.membership_history("sp500", "ACT", resolve=True)
    assert list(act_hist["symbol"]) == ["ACT", "AGN"]
    assert act_hist.iloc[0]["opt_in"] == pd.Timestamp("1999-04-12")
    assert act_hist.iloc[1]["opt_out"] == pd.Timestamp("2020-05-12")
    assert set(act_hist["entity_id"]) == {"us:allergan-plc"}

    # Pre-rename removed member still resolves: JOYG -> JOY in nasdaq100.
    joyg_hist = ic.membership_history("nasdaq100", "JOYG", resolve=True)
    assert list(joyg_hist["symbol"]) == ["JOY"]


def test_changes():
    chg = ic.changes("sp500", "2026-10-01", "2026-10-06")
    assert list(chg.columns) == ["date", "action", "entity_id", "symbol", "name"]
    assert pd.api.types.is_datetime64_any_dtype(chg["date"])
    assert set(chg["action"]) == {"add", "remove"}
    assert ((chg["symbol"] == "VYLR") & (chg["action"] == "add") & (chg["date"] == pd.Timestamp("2026-10-01"))).any()
    assert ((chg["symbol"] == "WBD") & (chg["action"] == "remove") & (chg["date"] == pd.Timestamp("2026-10-06"))).any()
    assert ((chg["symbol"] == "TWLO") & (chg["action"] == "add") & (chg["date"] == pd.Timestamp("2026-10-06"))).any()

    empty = ic.changes("dow30", "1900-01-01", "1900-01-02")
    assert empty.empty
    assert list(empty.columns) == ["date", "action", "entity_id", "symbol", "name"]
    assert pd.api.types.is_datetime64_any_dtype(empty["date"])

    with pytest.raises(ValueError):
        ic.changes("sp500", "2026-10-10", "2026-10-01")


def test_deduplicate_entities_and_securities_master():
    as_of = ic.index_info("sp500")["latest_change_date"]
    raw = ic.constituents_at("sp500", as_of)
    dedup = ic.constituents_at("sp500", as_of, deduplicate_entities=True)
    # S&P 500 has 503 share classes across 500 distinct issuers (GOOG/GOOGL, FOX/FOXA, NWS/NWSA).
    assert len(raw) == 503
    assert len(dedup) == 500
    assert dedup["entity_id"].is_unique

    us_sec = ic.securities("us")
    goog_rows = us_sec.loc[us_sec["symbol"].isin(["GOOG", "GOOGL"])]
    assert set(goog_rows["entity_id"]) == {"us:alphabet"}
    assert set(goog_rows["share_class"]) == {"Class A", "Class C"}

    all_sec = ic.securities()
    assert set(all_sec["region"]) == {"us", "cn"}


def test_reclassified_us_events_and_dow30_canonicalization():
    # Live-successor renames/mergers previously misclassified as delisting now resolve cleanly.
    for old_sym, expected_new, idx, expected_curr in [
        ("GPS", "GAP", "sp500", False),
        ("FBHS", "FBIN", "sp500", False),
        ("ADS", "BFH", "sp500", False),
        ("FII", "FHI", "sp500", False),
        ("NCR", "VYX", "sp500", False),
        ("DWDP", "DD", "sp500", True),
        ("UTX", "RTX", "sp500", True),
        ("HWP", "HPQ", "sp500", True),
        ("NLOK", "GEN", "nasdaq100", False),
        ("MYL", "VTRS", "nasdaq100", False),
    ]:
        assert ic.resolve_symbol(old_sym, index=idx) == expected_new
        st = ic.symbol_status(idx, old_sym)
        assert st["reason"] == "replaced"
        assert st["resolved_symbol"] == expected_new
        assert st["resolved_is_current"] is expected_curr

    # index_deletion event_date matches the symbol's latest index opt_out across the region.
    assert ic.symbol_status("sp500", "CMA")["event_date"] == pd.Timestamp("2024-06-24")
    assert ic.symbol_status("sp500", "ODP")["event_date"] == pd.Timestamp("2010-12-17")
    assert ic.symbol_status("sp500", "HBI")["event_date"] == pd.Timestamp("2021-12-20")
    assert ic.symbol_status("sp500", "MXIM")["event_date"] == pd.Timestamp("2021-08-30")
    assert ic.symbol_status("sp500", "JNPR")["event_date"] == pd.Timestamp("2025-07-09")
    assert ic.symbol_status("sp500", "WBA")["event_date"] == pd.Timestamp("2025-08-28")

    # Multi-hop renamed-then-deleted chains: WFMI -> WFM -> deleted, TSO -> ANDV -> deleted.
    assert ic.resolve_symbol("WFMI", index="sp500") is None
    assert ic.symbol_status("sp500", "WFMI")["reason"] == "deleted"
    assert ic.symbol_status("sp500", "WFMI")["event_date"] == pd.Timestamp("2017-08-29")
    assert ic.resolve_symbol("TSO", index="sp500") is None
    assert ic.symbol_status("sp500", "TSO")["reason"] == "deleted"
    assert ic.symbol_status("sp500", "TSO")["event_date"] == pd.Timestamp("2018-10-01")

    # Baker Hughes & AlliedSignal mergers, plus Sears vs Sprint entity separation.
    assert ic.resolve_symbol("BHI", index="sp500") == "BKR"
    assert ic.resolve_symbol("ALD", index="dow30") == "HON"
    assert "NDOI" not in set(ic.history("nasdaq100")["symbol"])
    assert "NDOI" not in set(ic.securities("us")["symbol"])
    assert ic.history("nasdaq100").loc[lambda df: df["symbol"] == "FOX", "opt_in"].iloc[0] == pd.Timestamp("2019-03-19")
    assert ic.history("dow30").loc[lambda df: df["symbol"] == "S", "entity_id"].iloc[0] == "us:sears"
    assert ic.history("sp500").loc[lambda df: df["symbol"] == "S", "entity_id"].iloc[0] == "us:sprint"

    # Newly added CN absorption mergers, ticker change, and split deletion.
    assert ic.resolve_symbol("SH600849", index="csi300") == "SH601607"
    assert ic.resolve_symbol("SH600832", index="csi300") == "SH600637"
    assert ic.resolve_symbol("SH600631", index="csi300") == "SH600827"
    assert ic.resolve_symbol("SH600591", index="csi300") == "SH600115"
    assert ic.resolve_symbol("SH600001", index="csi300") == "SZ000709"
    assert ic.resolve_symbol("SH600786", index="csi300") == "SH600875"
    assert ic.symbol_status("csi300", "SH600003")["reason"] == "deleted"

    # Authoritative exchange assignments for active US stocks (no NYSE stocks mislabeled NASDAQ).
    us_sec = ic.securities("us").drop_duplicates("symbol").set_index("symbol")
    assert us_sec.at["ORCL", "exchange"] == "NYSE"
    assert us_sec.at["DELL", "exchange"] == "NYSE"
    assert us_sec.at["NCLH", "exchange"] == "NYSE"
    assert us_sec.at["CBOE", "exchange"] == "CBOE"
    assert us_sec.at["AAPL", "exchange"] == "NASDAQ"

    # dow30 old tickers are merged under canonical symbols matching sp500.
    dow_syms = set(ic.history("dow30")["symbol"])
    for old_sym in ("HWP", "PM", "XON", "UTX", "DWDP"):
        assert old_sym not in dow_syms


def test_format_symbol():
    assert ic.format_symbol("SH600519", "canonical") == "SH600519"
    assert ic.format_symbol("SH600519", "yahoo") == "600519.SS"
    assert ic.format_symbol("SH600519", "tushare") == "600519.SH"
    assert ic.format_symbol("SH600519", "jqdata") == "600519.XSHG"
    assert ic.format_symbol("SZ000001", "yahoo") == "000001.SZ"
    assert ic.format_symbol("SZ000001", "jqdata") == "000001.XSHE"
    assert ic.format_symbol("600519.SS", "canonical") == "SH600519"
    assert ic.format_symbol("000001.XSHE", "canonical") == "SZ000001"
    assert ic.format_symbol("BRK.B", "yahoo") == "BRK-B"
    assert ic.format_symbol("BRK-B", "canonical") == "BRK.B"
    assert ic.format_symbol("AAPL", "yahoo") == "AAPL"
    with pytest.raises(ValueError):
        ic.format_symbol("AAPL", "bloomberg")  # type: ignore[arg-type]


@pytest.mark.parametrize("index", ic.INDICES)
def test_index_info(index):
    info = ic.index_info(index)
    assert info["index"] == index
    assert info["region"] in ic.REGIONS
    assert info["currency"] in {"USD", "CNY"}
    assert info["current_count"] == len(ic.latest(index))
    assert info["unique_entities"] <= info["current_count"]
    assert info["history_rows"] == len(ic.history(index))
    assert info["unique_symbols"] == ic.history(index)["symbol"].nunique()
    assert info["inception_date"] <= info["history_start_date"]
    assert info["history_start_date"] <= info["reliable_from"]
    assert info["reliable_from"] <= info["latest_change_date"]
    assert info["expected_count_min"] <= info["current_count"] <= info["expected_count_max"]
    assert len(info["notes"]) > 0


# ---------------------------------------------------------------------------
# Global & cross-file CSV data-quality invariants
# ---------------------------------------------------------------------------


def test_all_csv_files_are_utf8_no_bom_lf():
    for folder in ("latest", "history", "event", "security", "metadata"):
        csv_files = sorted((ROOT / folder).glob("*.csv"))
        assert len(csv_files) > 0
        for csv_path in csv_files:
            raw = csv_path.read_bytes()
            assert not raw.startswith(b"\xef\xbb\xbf"), f"BOM found in {csv_path}"
            assert b"\r\n" not in raw, f"CRLF found in {csv_path}"


def test_sync_data_check_passes():
    proc = subprocess.run(
        [sys.executable, str(ROOT / "scripts" / "sync_data.py"), "--check"],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, proc.stdout + proc.stderr


@pytest.mark.parametrize("index", ic.INDICES)
def test_global_history_and_latest_invariants(index):
    raw_hist = pd.read_csv(ROOT / "history" / f"{index}.csv", dtype=str, na_values=[""], keep_default_na=False)
    raw_lat = pd.read_csv(ROOT / "latest" / f"{index}.csv", dtype=str, na_values=[""], keep_default_na=False)

    # Normalized on-disk schemas (history has no redundant name column) and unified sorting.
    assert list(raw_hist.columns) == ["entity_id", "symbol", "opt_in", "opt_out"]
    assert list(raw_lat.columns) == ["entity_id", "symbol", "name", "opt_in"]
    assert raw_lat["symbol"].is_monotonic_increasing
    pd.testing.assert_frame_equal(
        raw_hist,
        raw_hist.sort_values(["symbol", "opt_in", "entity_id"], kind="stable").reset_index(drop=True),
    )

    lat = ic.latest(index)
    hist = ic.history(index)

    # No missing opt_in dates, no inverted/zero-duration intervals, no whitespace padding.
    assert hist["opt_in"].notna().all()
    assert lat["opt_in"].notna().all()
    assert hist["entity_id"].notna().all()
    assert hist["symbol"].notna().all()
    assert hist["name"].notna().all()
    assert (hist["symbol"] == hist["symbol"].str.strip()).all()
    assert (hist["name"] == hist["name"].str.strip()).all()

    closed = hist.loc[hist["opt_out"].notna()]
    assert (closed["opt_in"] < closed["opt_out"]).all()

    # Exact parity between latest and active history rows across entity_id, symbol, name, opt_in.
    cols = ["entity_id", "symbol", "name", "opt_in"]
    active = hist.loc[hist["opt_out"].isna(), cols].sort_values("symbol").reset_index(drop=True)
    lat_sorted = lat[cols].sort_values("symbol").reset_index(drop=True)
    pd.testing.assert_frame_equal(lat_sorted, active)

    # No overlapping membership intervals for the same symbol.
    for sym, grp in hist.groupby("symbol"):
        if len(grp) <= 1:
            continue
        g = grp.sort_values("opt_in", kind="stable")
        for i in range(len(g) - 1):
            cur_out = g.iloc[i]["opt_out"]
            nxt_in = g.iloc[i + 1]["opt_in"]
            assert pd.notna(cur_out), f"{index} {sym}: open interval before subsequent entry"
            assert cur_out <= nxt_in, f"{index} {sym}: overlapping intervals ({cur_out} > {nxt_in})"


@pytest.mark.parametrize("index", ic.INDICES)
def test_constituent_count_within_bounds_since_reliable_from(index):
    info = ic.index_info(index)
    rel_from = info["reliable_from"]
    hist = ic.history(index)
    dates = sorted(
        {rel_from}
        | {d for d in hist["opt_in"].dropna() if d >= rel_from}
        | {d for d in hist["opt_out"].dropna() if d >= rel_from}
    )
    for d in dates:
        members = ic.constituents_at(index, d)
        assert members["symbol"].is_unique
        assert info["expected_count_min"] <= len(members) <= info["expected_count_max"], (
            f"{index} on {d.date()}: count={len(members)} outside "
            f"[{info['expected_count_min']}, {info['expected_count_max']}]"
        )


def test_csi300_and_csi500_mutually_exclusive_since_reliable_from():
    rel_from = ic.index_info("csi500")["reliable_from"]
    c3 = ic.history("csi300")
    c5 = ic.history("csi500")
    dates = sorted(
        {rel_from}
        | {d for d in pd.concat([c3["opt_in"], c3["opt_out"], c5["opt_in"], c5["opt_out"]]).dropna() if d >= rel_from}
    )
    for d in dates:
        s3 = set(ic.constituents_at("csi300", d)["symbol"])
        s5 = set(ic.constituents_at("csi500", d)["symbol"])
        overlap = s3 & s5
        assert not overlap, f"CSI300/CSI500 overlap on {d.date()}: {overlap}"


@pytest.mark.parametrize("region", ic.REGIONS)
def test_security_master_invariants_and_name_hygiene(region):
    raw_sec = pd.read_csv(ROOT / "security" / f"{region}.csv", dtype=str, na_values=[""], keep_default_na=False)
    assert list(raw_sec.columns) == [
        "entity_id",
        "symbol",
        "name",
        "share_class",
        "security_type",
        "exchange",
        "currency",
    ]
    pd.testing.assert_frame_equal(
        raw_sec,
        raw_sec.sort_values(["symbol", "entity_id"], kind="stable").reset_index(drop=True),
    )
    assert not raw_sec.duplicated(["entity_id", "symbol"]).any()
    assert raw_sec["entity_id"].notna().all()
    assert raw_sec["symbol"].notna().all()
    assert raw_sec["name"].notna().all()

    # Referential integrity: security master keys must exactly match keys referenced by region histories.
    region_indices = [idx for idx in ic.INDICES if ic.index_info(idx)["region"] == region]
    used_keys: set[tuple[str, str]] = set()
    for idx in region_indices:
        h = ic.history(idx)
        used_keys.update(zip(h["entity_id"], h["symbol"]))
    master_keys = set(zip(raw_sec["entity_id"], raw_sec["symbol"]))
    assert used_keys == master_keys

    # Name hygiene checks.
    if region == "cn":
        assert not raw_sec["name"].str.contains(r"[\uff01-\uff5e\u3000]", regex=True).any()
        assert not raw_sec["name"].str.contains(r"\s", regex=True).any()
        assert not raw_sec["name"].str.startswith("G").any()
        assert set(raw_sec["exchange"]) <= {"SSE", "SZSE"}
        assert set(raw_sec["currency"]) == {"CNY"}
    else:
        for noisy in (
            r"\(The\)",
            r"\(DE\)",
            r"Ordinary Shares",
            r"American Depositary",
            r"New York Registry",
            r"Capital Stock",
            r"Common Stock",
            r"Subordinate Voting",
            r"\s+\.",
            r"\b(?:Class|Series)\s+[A-Z]\b",
        ):
            assert not raw_sec["name"].str.contains(noisy, regex=True).any(), f"Noisy US name matches {noisy}"
        assert set(raw_sec["currency"]) == {"USD"}
        populated_exch = set(raw_sec["exchange"].dropna())
        assert populated_exch <= {"NYSE", "NASDAQ", "CBOE"}

    # Every active constituent must have a populated exchange in security master.
    for idx in region_indices:
        lat_enriched = ic.latest(idx, enrich=True)
        assert lat_enriched["exchange"].notna().all(), f"{idx} has active stocks missing exchange"


@pytest.mark.parametrize(
    "index,when",
    [
        ("sp500", "2000-01-03"),
        ("sp500", "2010-01-04"),
        ("sp500", "2015-06-15"),
        ("nasdaq100", "2008-06-02"),
        ("dow30", "2003-01-27"),
    ],
)
def test_constituents_at_has_unique_symbols_on_historical_dates(index, when):
    members = ic.constituents_at(index, when)
    assert members["symbol"].is_unique


@pytest.mark.parametrize("region", ic.REGIONS)
def test_global_event_invariants(region):
    ev = ic.events(region=region)

    raw_ev = pd.read_csv(ROOT / "event" / f"{region}.csv", dtype=str)
    raw_dates = pd.to_datetime(raw_ev["event_date"], format="%Y-%m-%d", errors="raise")
    assert raw_dates.is_monotonic_increasing

    assert ev["event_date"].notna().all()
    assert ev["old_symbol"].notna().all()
    assert set(ev["event_type"]) <= {"ticker_change", "name_change", "merger", "index_deletion"}

    if region == "cn":
        assert ev["notes"].str.contains(r"[\u4e00-\u9fff]", regex=True).all()

    deletions = ev.loc[ev["event_type"] == "index_deletion"]
    assert deletions["new_symbol"].isna().all()
    assert deletions["new_name"].isna().all()

    name_changes = ev.loc[ev["event_type"] == "name_change"]
    assert name_changes["new_symbol"].isna().all()
    assert name_changes["new_name"].notna().all()

    replacements = ev.loc[ev["event_type"].isin(["ticker_change", "merger"])]
    assert replacements["new_symbol"].notna().all()
    assert (replacements["old_symbol"] != replacements["new_symbol"]).all()

    # event.new_name must stay aligned with security master canonical name when new_symbol exists there.
    sec_names_by_sym = ic.securities(region).groupby("symbol")["name"].apply(set).to_dict()
    for _, row in replacements.iterrows():
        ns = row["new_symbol"]
        if ns in sec_names_by_sym:
            assert row["new_name"] in sec_names_by_sym[ns], (
                f"{region}: event {row['old_symbol']}->{ns} new_name {row['new_name']!r} "
                f"not in security master {sec_names_by_sym[ns]}"
            )

    region_indices = [idx for idx in ic.INDICES if ic.index_info(idx)["region"] == region]
    region_hist = pd.concat([ic.history(idx) for idx in region_indices], ignore_index=True)

    # Every index_deletion row must match an actual opt_out date in this region's
    # histories, and the latest index_deletion for each symbol must equal max(opt_out).
    for sym, grp in deletions.groupby("old_symbol"):
        sym_outs = set(region_hist.loc[region_hist["symbol"] == sym, "opt_out"].dropna())
        assert sym_outs, f"{region}: index_deletion symbol {sym} has no opt_out in history"
        for d in grp["event_date"]:
            assert d in sym_outs, f"{region}: {sym} index_deletion date {d.date()} not in history opt_out"
        assert grp["event_date"].max() == max(sym_outs), (
            f"{region}: {sym} latest index_deletion {grp['event_date'].max().date()} != max(opt_out) {max(sym_outs).date()}"
        )

    active_syms = set().union(*(set(ic.latest(idx)["symbol"]) for idx in region_indices))
    transitions = ev.loc[ev["event_type"].isin(["ticker_change", "merger", "index_deletion"])]
    assert not transitions["old_symbol"].isin(active_syms).any()

    all_hist_syms = set().union(*(set(ic.history(idx)["symbol"]) for idx in region_indices))
    connected = set(all_hist_syms)
    changed = True
    while changed:
        changed = False
        for old_sym, new_sym in replacements[["old_symbol", "new_symbol"]].itertuples(index=False):
            if new_sym in connected and old_sym not in connected:
                connected.add(old_sym)
                changed = True
            elif old_sym in connected and new_sym not in connected:
                connected.add(new_sym)
                changed = True
    for _, row in ev.iterrows():
        assert row["old_symbol"] in connected or row["new_symbol"] in connected
