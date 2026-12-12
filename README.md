# Index Constitution

[中文](README.zh.md)

## Purpose

This repository was created to make it easier to train quantitative models on major stock indices. Reliable historical index composition data (constituent additions and removals over time) is notoriously hard to obtain — vendors often charge for it, official sources are scattered across PDFs and announcements, and free APIs rarely expose point-in-time membership. Without this data, backtests suffer from survivorship bias and lookahead bias.

This repo collects and normalizes that information into plain CSV files so it can be consumed directly by research and modeling pipelines.

## Datasets

| Index | Description | Source | Latest constituents |
| --- | --- | --- | --- |
| CSI 300 | Top 300 A-share stocks listed on the Shanghai and Shenzhen exchanges | Official announcements from China Securities Index Co. (csindex.com.cn) | [Eastmoney: CSI 300 constituents](https://data.eastmoney.com/other/index/hs300.html) |
| CSI 500 | 500 mid-cap A-share stocks listed on the Shanghai and Shenzhen exchanges | Official announcements from China Securities Index Co. (csindex.com.cn) | [Eastmoney: CSI 500 constituents](https://data.eastmoney.com/other/index/zz500.html) |
| S&P 500 | 500 leading large-cap U.S. companies listed on U.S. exchanges | [Wikipedia: List of S&P 500 companies](https://en.wikipedia.org/wiki/List_of_S%26P_500_companies) | [Wikipedia: S&P 500 component stocks](https://en.wikipedia.org/wiki/List_of_S%26P_500_companies) |
| NASDAQ-100 | 100 largest non-financial companies listed on the Nasdaq Stock Market | [Wikipedia: NASDAQ-100](https://en.wikipedia.org/wiki/Nasdaq-100) | [Nasdaq: NASDAQ-100 Index quotes](https://www.nasdaq.com/market-activity/quotes/nasdaq-ndx-index) |
| Dow Jones Industrial Average | 30 large U.S. blue-chip companies in the Dow Jones Industrial Average | [Wikipedia: Dow Jones Industrial Average](https://en.wikipedia.org/wiki/Dow_Jones_Industrial_Average) and [Wikipedia: Historical components of the Dow Jones Industrial Average](https://en.wikipedia.org/wiki/Historical_components_of_the_Dow_Jones_Industrial_Average) | [Wikipedia: Dow Jones Industrial Average components](https://en.wikipedia.org/wiki/Dow_Jones_Industrial_Average#Components) |

## Data layout (v2.0 normalized schema)

All CSV files use UTF-8 without BOM, LF line endings, `YYYY-MM-DD` dates, and `snake_case` column names:

- `security/{us,cn}.csv` — single source of truth for canonical security metadata (`entity_id`, `symbol`, `name`, `share_class`, `security_type`, `exchange`, `currency`). Dual-class shares of the same company share an `entity_id` (e.g. `GOOG` and `GOOGL` both map to `us:alphabet`), while distinct companies that historically reused a ticker have separate `entity_id` values.
- `metadata/indices.csv` — index-level metadata (`inception_date`, `history_start_date`, `reliable_from`, `expected_count_min`, `expected_count_max`, `notes`).
- `history/{index}.csv` — normalized membership intervals (`entity_id`, `symbol`, `opt_in`, `opt_out`), sorted by `(symbol, opt_in, entity_id)`.
- `latest/{index}.csv` — active constituent snapshot (`entity_id`, `symbol`, `name`, `opt_in`), derived from `history/` + `security/` via `python scripts/sync_data.py` and sorted by `symbol`.
- `event/{us,cn}.csv` — corporate ticker change, name change, merger, and non-queryable `index_deletion` audit trail, sorted by `event_date`.

## Python package

This repo also ships a small Python library that embeds the CSVs and exposes
them as pandas DataFrames (joining `history/` with `security/` automatically).

Install:

```bash
pip install index-constitution
```

Usage:

```python
import index_constitution as ic

ic.list_indices()                    # ['csi300', 'csi500', 'sp500', 'nasdaq100', 'dow30']
ic.index_info("sp500")               # coverage bounds, reliable_from, unique_entities, metadata
ic.securities("us")                  # canonical security master with entity_id & share_class

ic.latest("sp500")                   # current S&P 500 members (entity_id, symbol, name, opt_in)
ic.latest("sp500", enrich=True)      # include share_class, security_type, exchange, currency
ic.history("csi300")                 # full CSI 300 history with opt_in / opt_out
ic.constituents_at("sp500", "2020-06-30")                        # point-in-time membership
ic.constituents_at("sp500", "2026-10-06", deduplicate_entities=True) # 500 unique issuers
ic.is_member("sp500", "AAPL", "2020-01-02")                      # True
ic.changes("sp500", "2026-01-01", "2026-12-31")                  # additions/removals in window
ic.membership_history("sp500", "WLP", resolve=True)              # intervals across renames
ic.events("sp500")                   # ticker/name change audit trail
ic.resolve_symbol("WLP", index="sp500")     # 'ELV' (follows multi-hop ticker changes)
ic.symbol_status("sp500", "ABMD")           # whether a historical symbol is still usable
ic.format_symbol("SH600519", "yahoo")       # '600519.SS' (also supports tushare, jqdata)
```

### Ticker and name changes

`history/*.csv` and `latest/*.csv` use the current canonical ticker and name for each company across the full membership span (splitting at the ticker-transfer date only when a takeover reuses a ticker already held simultaneously by another constituent, such as `SBC -> T` or `ACT -> AGN`). For example, S&P 500 history lists Meta Platforms only as `META`, even for the period when it traded as `FB`. The `event/us.csv` and `event/cn.csv` files are the audit trail for those changes.

This canonicalization is strongest for pure ticker/name changes. When an event row includes `new_symbol`, it means this dataset treats the new ticker as the usable successor for historical lookup. For example, `FB -> META` means you can use `META` to access the full history for that company in this dataset.

`index_deletion` marks former constituents whose old ticker has ceased to be queryable (no usable successor ticker in this dataset). In that case `new_symbol` and `new_name` are left empty and `event_date` is recorded as the latest index removal date (`max(opt_out)` across the region's indices), while routine index removals whose tickers remain listed are not added to `event/*.csv` (`symbol_status()` reports them as `reason="historical_only"`). For example, `ABMD` remains valid historical S&P 500 membership data, with `event_type="index_deletion"` and `reason="deleted"` because Abiomed stopped trading after Johnson & Johnson acquired it.

Events are not scoped to a single index — a corporate ticker or name change applies to every index that includes the company. `ic.events("sp500")` filters the table to events linked to S&P 500 history, including multi-hop rename chains such as `WLP -> ANTM -> ELV`.

`is_member()` and `constituents_at()` are strict — they do not resolve old tickers automatically. Use `ic.events("sp500")`, `ic.resolve_symbol()`, or `ic.symbol_status()` (which follows multi-hop chains chronologically and reports `resolved_is_current`) to tell whether an old symbol maps to a usable successor ticker or has an `index_deletion` record (`reason="deleted"`).

## Use Cases

- Check the current constituents of an index
- Reconstruct point-in-time index membership for backtesting
- Avoid survivorship bias when training quantitative models
- Keep a consistent structure for adding more indices later
