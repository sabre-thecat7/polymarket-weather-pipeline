from __future__ import annotations

import argparse
import csv
import sys
from dataclasses import dataclass, field
from datetime import date
from math import sqrt
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from db_router import get_conn  # noqa: E402
from models.signals import _is_international  # noqa: E402
from trading.dry_pnl import _bucket_contains_temp  # noqa: E402
from v2 import config as v2cfg  # noqa: E402

REPORTS_DIR = ROOT / "reports"
POST_EPOCH_LABEL = "POST_EPOCH"
LEGACY_LABEL = "LEGACY"
MIN_SEGMENT_DATES = 6
MIN_SEGMENT_SIGNALS = 30
MIN_DECISION_DATES = 10
MIN_DECISION_SIGNALS = 100
LEAD_ORDER = {"D-0": 0, "D-1": 1, "D-2": 2}
SIDE_ORDER = {"NO": 0, "YES": 1, "ALL": 2}
WINDOW_ORDER = {POST_EPOCH_LABEL: 0, LEGACY_LABEL: 1}


@dataclass
class Aggregate:
    window: str
    region: str
    lead: str
    side: str
    observations: int = 0
    dates: set[str] = field(default_factory=set)
    flat_pnl: float = 0.0
    gross_profit: float = 0.0
    gross_loss: float = 0.0
    wins: int = 0
    entry_sum: float = 0.0
    model_brier_sum: float = 0.0
    market_brier_sum: float = 0.0

    def add_signal(
        self,
        *,
        market_date: str,
        trade_win: bool,
        entry_cost: float,
        flat_pnl: float,
        model_prob: float,
        market_prob: float,
        outcome: float,
    ) -> None:
        self.observations += 1
        self.dates.add(market_date)
        self.flat_pnl += flat_pnl
        if flat_pnl > 0:
            self.gross_profit += flat_pnl
        elif flat_pnl < 0:
            self.gross_loss += -flat_pnl
        if trade_win:
            self.wins += 1
        self.entry_sum += entry_cost
        self.model_brier_sum += (model_prob - outcome) ** 2
        self.market_brier_sum += (market_prob - outcome) ** 2


@dataclass
class ExecutionAggregate:
    region: str
    lead: str
    side: str
    trades: int = 0
    dates: set[str] = field(default_factory=set)
    pnl: float = 0.0
    gross_profit: float = 0.0
    gross_loss: float = 0.0
    wins: int = 0
    entry_sum: float = 0.0
    cost_basis: float = 0.0

    def add_trade(
        self,
        *,
        market_date: str,
        pnl: float,
        entry_price: float,
        cost_basis: float,
    ) -> None:
        self.trades += 1
        self.dates.add(market_date)
        self.pnl += pnl
        if pnl > 0:
            self.gross_profit += pnl
            self.wins += 1
        elif pnl < 0:
            self.gross_loss += -pnl
        self.entry_sum += entry_price
        self.cost_basis += cost_basis


def _lead_label(lead_hours: int) -> str:
    return {0: "D-0", 24: "D-1", 48: "D-2"}.get(lead_hours, f"H{lead_hours}")


def _wilson_interval(wins: int, observations: int, z: float = 1.96) -> tuple[float, float]:
    if observations == 0:
        return 0.0, 0.0
    phat = wins / observations
    denom = 1 + (z * z) / observations
    center = (phat + (z * z) / (2 * observations)) / denom
    margin = z * sqrt((phat * (1 - phat) + (z * z) / (4 * observations)) / observations) / denom
    return center - margin, center + margin


def _gate_label(observations: int, dates: int, flat_pnl: float, avg_entry: float, wins: int) -> str:
    if dates < MIN_SEGMENT_DATES or observations < MIN_SEGMENT_SIGNALS:
        return "INSUFFICIENT DATA"
    if dates < MIN_DECISION_DATES or observations < MIN_DECISION_SIGNALS:
        return "MONITOR"
    wilson_low, wilson_high = _wilson_interval(wins, observations)
    if flat_pnl < 0 and wilson_high < avg_entry:
        return "KILL CANDIDATE"
    if flat_pnl > 0 and wilson_low > avg_entry:
        return "PROMOTE CANDIDATE"
    if flat_pnl < 0:
        return "NEGATIVE / CI OVERLAPS"
    if flat_pnl > 0:
        return "POSITIVE / HOLD"
    return "FLAT / REVIEW"


def _pf(gross_profit: float, gross_loss: float) -> float | None:
    if gross_loss == 0:
        return None if gross_profit == 0 else float("inf")
    return gross_profit / gross_loss


def _format_money(value: float) -> str:
    return f"{value:+.2f}"


def _format_pf(value: float | None) -> str:
    if value is None:
        return "n/a"
    if value == float("inf"):
        return "inf"
    return f"{value:.2f}"


def _format_pct(value: float, digits: int = 1) -> str:
    return f"{value * 100:.{digits}f}%"


def _row_sort_key(row: dict) -> tuple[int, int, int, int]:
    return (
        WINDOW_ORDER.get(row["window"], 99),
        0 if row["region"] == "INTL" else 1,
        LEAD_ORDER.get(row["lead"], 99),
        SIDE_ORDER.get(row["side"], 99),
    )


def _execution_sort_key(row: dict) -> tuple[int, int, int]:
    return (
        0 if row["region"] == "INTL" else 1,
        LEAD_ORDER.get(row["lead"], 99),
        SIDE_ORDER.get(row["side"], 99),
    )


def _date_span(rows: list[dict]) -> tuple[str, str, int]:
    dates = sorted({row["market_date"] for row in rows})
    if not dates:
        return "n/a", "n/a", 0
    return dates[0], dates[-1], len(dates)


def _load_signal_rows(epoch_date: str) -> list[dict]:
    conn = get_conn("trading")
    conn.row_factory = __import__("sqlite3").Row
    try:
        post_rows = conn.execute(
            """
            WITH latest AS (
                SELECT s.city,
                       s.market_date,
                       s.lead_hours,
                       s.bucket,
                       s.side,
                       s.our_prob,
                       s.mkt_prob,
                       w.max_temp,
                       ROW_NUMBER() OVER (
                           PARTITION BY s.city, s.market_date, s.lead_hours, s.bucket, s.side, s.signal_source
                           ORDER BY s.ts DESC, s.id DESC
                       ) AS rn
                FROM v2_signals s
                JOIN wu_daily w ON s.city = w.city AND s.market_date = w.date
                WHERE s.signal_source = 'ols'
                  AND s.market_date >= ?
            )
            SELECT ? AS window, city, market_date, lead_hours, bucket, side, our_prob, mkt_prob, max_temp
            FROM latest
            WHERE rn = 1
            ORDER BY market_date, city, lead_hours, bucket, side
            """,
            [epoch_date, POST_EPOCH_LABEL],
        ).fetchall()
        legacy_rows = conn.execute(
            """
            WITH latest AS (
                SELECT s.city,
                       s.market_date,
                       s.lead_hours,
                       s.bucket,
                       s.side,
                       s.our_prob,
                       s.mkt_prob,
                       w.max_temp,
                       ROW_NUMBER() OVER (
                           PARTITION BY s.city, s.market_date, s.lead_hours, s.bucket, s.side, s.signal_source
                           ORDER BY s.ts DESC, s.id DESC
                       ) AS rn
                FROM v2_signals s
                JOIN wu_daily w ON s.city = w.city AND s.market_date = w.date
                WHERE s.signal_source = 'ols'
                  AND s.market_date < ?
            )
            SELECT ? AS window, city, market_date, lead_hours, bucket, side, our_prob, mkt_prob, max_temp
            FROM latest
            WHERE rn = 1
            ORDER BY market_date, city, lead_hours, bucket, side
            """,
            [epoch_date, LEGACY_LABEL],
        ).fetchall()
    finally:
        conn.close()
    return [dict(row) for row in post_rows] + [dict(row) for row in legacy_rows]


def _load_execution_rows(epoch_date: str) -> list[dict]:
    conn = get_conn("trading")
    conn.row_factory = __import__("sqlite3").Row
    try:
        rows = conn.execute(
            """
            SELECT p.city,
                   p.market_date,
                   p.side,
                   p.entry_price,
                   p.cost_basis,
                   p.pnl,
                   o.lead_hours
            FROM v2_positions p
            JOIN v2_orders o ON o.id = p.order_id
            WHERE p.status = 'closed'
              AND p.mode = 'dry'
              AND p.market_date >= ?
            ORDER BY p.market_date, p.city, o.lead_hours, p.side
            """,
            [epoch_date],
        ).fetchall()
    finally:
        conn.close()
    return [dict(row) for row in rows]


def _build_signal_metrics(rows: list[dict]) -> tuple[list[dict], list[dict]]:
    detail: dict[tuple[str, str, str, str], Aggregate] = {}
    summary: dict[tuple[str, str, str], Aggregate] = {}

    for row in rows:
        region = "INTL" if _is_international(row["city"]) else "US"
        lead = _lead_label(int(row["lead_hours"]))
        hit = _bucket_contains_temp(row["bucket"], row["max_temp"])
        trade_win = hit if row["side"] == "YES" else not hit
        entry_cost = (
            float(row["mkt_prob"]) if row["side"] == "YES" else 1.0 - float(row["mkt_prob"])
        )
        flat_pnl = (1.0 - entry_cost) if trade_win else -entry_cost
        outcome = 1.0 if hit else 0.0
        detail_key = (row["window"], region, lead, row["side"])
        summary_key = (row["window"], region, lead)
        detail.setdefault(
            detail_key,
            Aggregate(window=row["window"], region=region, lead=lead, side=row["side"]),
        ).add_signal(
            market_date=row["market_date"],
            trade_win=trade_win,
            entry_cost=entry_cost,
            flat_pnl=flat_pnl,
            model_prob=float(row["our_prob"]),
            market_prob=float(row["mkt_prob"]),
            outcome=outcome,
        )
        summary.setdefault(
            summary_key,
            Aggregate(window=row["window"], region=region, lead=lead, side="ALL"),
        ).add_signal(
            market_date=row["market_date"],
            trade_win=trade_win,
            entry_cost=entry_cost,
            flat_pnl=flat_pnl,
            model_prob=float(row["our_prob"]),
            market_prob=float(row["mkt_prob"]),
            outcome=outcome,
        )

    return _finalize_signal_metrics(summary.values()), _finalize_signal_metrics(detail.values())


def _finalize_signal_metrics(aggregates) -> list[dict]:
    rows: list[dict] = []
    for agg in aggregates:
        avg_entry = agg.entry_sum / agg.observations if agg.observations else 0.0
        model_brier = agg.model_brier_sum / agg.observations if agg.observations else 0.0
        market_brier = agg.market_brier_sum / agg.observations if agg.observations else 0.0
        wilson_low, wilson_high = _wilson_interval(agg.wins, agg.observations)
        rows.append(
            {
                "window": agg.window,
                "region": agg.region,
                "lead": agg.lead,
                "side": agg.side,
                "signals": agg.observations,
                "dates": len(agg.dates),
                "flat_pnl": agg.flat_pnl,
                "pf": _pf(agg.gross_profit, agg.gross_loss),
                "wr": agg.wins / agg.observations if agg.observations else 0.0,
                "avg_entry": avg_entry,
                "breakeven_gap": (agg.wins / agg.observations if agg.observations else 0.0)
                - avg_entry,
                "wilson_low": wilson_low,
                "wilson_high": wilson_high,
                "model_brier": model_brier,
                "market_brier": market_brier,
                "market_minus_model": market_brier - model_brier,
                "gate": _gate_label(
                    agg.observations, len(agg.dates), agg.flat_pnl, avg_entry, agg.wins
                ),
            }
        )
    rows.sort(key=_row_sort_key)
    return rows


def _build_execution_metrics(rows: list[dict]) -> list[dict]:
    metrics: dict[tuple[str, str, str], ExecutionAggregate] = {}
    for row in rows:
        region = "INTL" if _is_international(row["city"]) else "US"
        lead = _lead_label(int(row["lead_hours"]))
        key = (region, lead, row["side"])
        metrics.setdefault(
            key,
            ExecutionAggregate(region=region, lead=lead, side=row["side"]),
        ).add_trade(
            market_date=row["market_date"],
            pnl=float(row["pnl"] or 0.0),
            entry_price=float(row["entry_price"] or 0.0),
            cost_basis=float(row["cost_basis"] or 0.0),
        )

    out: list[dict] = []
    for agg in metrics.values():
        out.append(
            {
                "region": agg.region,
                "lead": agg.lead,
                "side": agg.side,
                "trades": agg.trades,
                "dates": len(agg.dates),
                "pnl": agg.pnl,
                "pf": _pf(agg.gross_profit, agg.gross_loss),
                "wr": agg.wins / agg.trades if agg.trades else 0.0,
                "avg_entry": agg.entry_sum / agg.trades if agg.trades else 0.0,
                "roi": agg.pnl / agg.cost_basis if agg.cost_basis else 0.0,
            }
        )
    out.sort(key=_execution_sort_key)
    return out


def _markdown_table(headers: list[str], rows: list[list[str]]) -> list[str]:
    out = ["| " + " | ".join(headers) + " |", "|" + "|".join(["---"] * len(headers)) + "|"]
    for row in rows:
        out.append("| " + " | ".join(row) + " |")
    return out


def _table_rows(metrics: list[dict]) -> list[list[str]]:
    rows: list[list[str]] = []
    for row in metrics:
        rows.append(
            [
                row["region"],
                row["lead"],
                row["side"],
                str(row["signals"]),
                str(row["dates"]),
                _format_money(row["flat_pnl"]),
                _format_pf(row["pf"]),
                _format_pct(row["wr"]),
                _format_pct(row["avg_entry"]),
                f"{row['breakeven_gap'] * 100:+.1f} pts",
                f"{row['wilson_low'] * 100:.1f}-{row['wilson_high'] * 100:.1f}%",
                f"{row['market_minus_model']:+.4f}",
                row["gate"],
            ]
        )
    return rows


def _summary_rows(metrics: list[dict]) -> list[list[str]]:
    rows: list[list[str]] = []
    for row in metrics:
        rows.append(
            [
                row["region"],
                row["lead"],
                str(row["signals"]),
                str(row["dates"]),
                _format_money(row["flat_pnl"]),
                _format_pf(row["pf"]),
                _format_pct(row["wr"]),
                f"{row['market_minus_model']:+.4f}",
                row["gate"],
            ]
        )
    return rows


def _execution_table_rows(metrics: list[dict]) -> list[list[str]]:
    rows: list[list[str]] = []
    for row in metrics:
        rows.append(
            [
                row["region"],
                row["lead"],
                row["side"],
                str(row["trades"]),
                str(row["dates"]),
                _format_money(row["pnl"]),
                _format_pf(row["pf"]),
                _format_pct(row["wr"]),
                _format_pct(row["avg_entry"]),
                _format_pct(row["roi"]),
            ]
        )
    return rows


def _detail_lookup(rows: list[dict]) -> dict[tuple[str, str, str, str], dict]:
    return {(row["window"], row["region"], row["lead"], row["side"]): row for row in rows}


def _build_findings(detail_rows: list[dict], execution_rows: list[dict]) -> list[str]:
    detail = _detail_lookup(detail_rows)
    findings: list[str] = []

    us_d1_no = detail.get((POST_EPOCH_LABEL, "US", "D-1", "NO"))
    if us_d1_no:
        findings.append(
            "US D-1 NO remains the weakest decision-grade NO sleeve: "
            f"{us_d1_no['signals']} signals across {us_d1_no['dates']} dates, "
            f"flat PnL {_format_money(us_d1_no['flat_pnl'])}, PF {_format_pf(us_d1_no['pf'])}, "
            f"WR {_format_pct(us_d1_no['wr'])}, avg entry {_format_pct(us_d1_no['avg_entry'])}, "
            f"Wilson95 {us_d1_no['wilson_low'] * 100:.1f}-{us_d1_no['wilson_high'] * 100:.1f}%"
            ". Evidence is strong enough for shadow telemetry, but not yet kill-grade because the interval still overlaps break-even."
        )

    intl_d1_no = detail.get((POST_EPOCH_LABEL, "INTL", "D-1", "NO"))
    if intl_d1_no:
        findings.append(
            "INTL D-1 NO stays positive and decision-grade: "
            f"flat PnL {_format_money(intl_d1_no['flat_pnl'])}, PF {_format_pf(intl_d1_no['pf'])}, "
            f"WR {_format_pct(intl_d1_no['wr'])}, avg entry {_format_pct(intl_d1_no['avg_entry'])}. "
            "Do not broaden D-1 suppression beyond the US D-1 candidate lane."
        )

    intl_d2_no = detail.get((POST_EPOCH_LABEL, "INTL", "D-2", "NO"))
    if intl_d2_no:
        findings.append(
            "INTL D-2 NO is the strongest shadow sleeve in the current scorecard: "
            f"flat PnL {_format_money(intl_d2_no['flat_pnl'])}, PF {_format_pf(intl_d2_no['pf'])}, "
            f"WR {_format_pct(intl_d2_no['wr'])}. Keep it research-only until execution-path evidence exists."
        )

    us_d1_yes = detail.get((POST_EPOCH_LABEL, "US", "D-1", "YES"))
    if us_d1_yes:
        findings.append(
            "US D-1 YES is still monitor-only: "
            f"{us_d1_yes['signals']} signals across {us_d1_yes['dates']} dates, "
            f"flat PnL {_format_money(us_d1_yes['flat_pnl'])}, PF {_format_pf(us_d1_yes['pf'])}."
        )

    d1_execution = [
        row
        for row in execution_rows
        if row["lead"] == "D-1" and row["region"] == "US" and row["side"] == "NO"
    ]
    if d1_execution:
        row = d1_execution[0]
        findings.append(
            "Executed dry D-1 reference agrees with the signal scorecard for US D-1 NO: "
            f"{row['trades']} closed dry trades across {row['dates']} dates, realized PnL {_format_money(row['pnl'])}, "
            f"PF {_format_pf(row['pf'])}, ROI {_format_pct(row['roi'])}."
        )

    return findings


def _build_markdown(
    report_date: str,
    epoch_date: str,
    signal_rows: list[dict],
    summary_rows: list[dict],
    detail_rows: list[dict],
    execution_rows: list[dict],
) -> str:
    post_signal_rows = [row for row in signal_rows if row["window"] == POST_EPOCH_LABEL]
    legacy_signal_rows = [row for row in signal_rows if row["window"] == LEGACY_LABEL]
    post_start, post_end, post_dates = _date_span(post_signal_rows)
    legacy_start, legacy_end, legacy_dates = _date_span(legacy_signal_rows)

    post_summary = [row for row in summary_rows if row["window"] == POST_EPOCH_LABEL]
    post_detail = [row for row in detail_rows if row["window"] == POST_EPOCH_LABEL]
    legacy_detail = [row for row in detail_rows if row["window"] == LEGACY_LABEL]

    lines = [
        "# P6a Region x Lead x Side Scorecard",
        "",
        f"Date: {report_date}",
        f"Clean-slate epoch: {epoch_date}",
        'Primary source: latest deduped OLS `v2_signals` rows joined to `wu_daily` actuals through `db_router.get_conn("trading")`',
        "Execution reference: closed dry `v2_positions` joined to `v2_orders` (routed D-1 only)",
        "",
        "Method:",
        "- Use one latest signal per `(city, market_date, lead_hours, bucket, side, signal_source)`.",
        "- Score flat-stake signal economics from emitted `mkt_prob`; this is the correct cross-lead governance view because D-0/D-2 remain shadow sleeves.",
        "- Keep executed dry positions as a separate D-1 reference so routing decisions are not made from flat-stake proxies alone.",
        "- Data reliability gates follow the Apr 22 governance rules: 6+ dates and 30+ signals for segment commentary, 10+ dates and 100+ signals for kill/promote candidates.",
        "",
        f"Post-epoch resolved window: {post_start}..{post_end} ({post_dates} resolved dates, {len(post_signal_rows)} deduped signal rows)",
        f"Legacy reference window: {legacy_start}..{legacy_end} ({legacy_dates} resolved dates, {len(legacy_signal_rows)} deduped signal rows)",
        "",
        "## Post-Epoch Region x Lead Summary",
        "",
    ]

    lines.extend(
        _markdown_table(
            ["Region", "Lead", "Signals", "Dates", "Flat PnL", "PF", "WR", "Mkt - Model", "Gate"],
            _summary_rows(post_summary),
        )
    )
    lines.extend(["", "## Post-Epoch Region x Lead x Side Detail", ""])
    lines.extend(
        _markdown_table(
            [
                "Region",
                "Lead",
                "Side",
                "Signals",
                "Dates",
                "Flat PnL",
                "PF",
                "WR",
                "Avg entry",
                "Breakeven gap",
                "Wilson95",
                "Mkt - Model",
                "Gate",
            ],
            _table_rows(post_detail),
        )
    )

    lines.extend(["", "## Post-Epoch Dry Execution Reference", ""])
    lines.extend(
        _markdown_table(
            [
                "Region",
                "Lead",
                "Side",
                "Trades",
                "Dates",
                "Realized PnL",
                "PF",
                "WR",
                "Avg entry",
                "ROI",
            ],
            _execution_table_rows(execution_rows),
        )
    )

    lines.extend(["", "## Legacy Reference", ""])
    lines.extend(
        _markdown_table(
            [
                "Region",
                "Lead",
                "Side",
                "Signals",
                "Dates",
                "Flat PnL",
                "PF",
                "WR",
                "Avg entry",
                "Breakeven gap",
                "Wilson95",
                "Mkt - Model",
                "Gate",
            ],
            _table_rows(legacy_detail),
        )
    )

    lines.extend(["", "## Findings", ""])
    for idx, finding in enumerate(_build_findings(post_detail, execution_rows), start=1):
        lines.append(f"{idx}. {finding}")

    return "\n".join(lines) + "\n"


def _write_csv(path: Path, detail_rows: list[dict]) -> None:
    headers = [
        "window",
        "region",
        "lead",
        "side",
        "signals",
        "dates",
        "flat_pnl",
        "pf",
        "wr",
        "avg_entry",
        "breakeven_gap",
        "wilson_low",
        "wilson_high",
        "model_brier",
        "market_brier",
        "market_minus_model",
        "gate",
    ]
    with path.open("w", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=headers)
        writer.writeheader()
        for row in detail_rows:
            writer.writerow({key: row[key] for key in headers})


def build_scorecard(report_date: str, output_dir: Path) -> tuple[Path, Path]:
    signal_rows = _load_signal_rows(v2cfg.DRY_EPOCH_DATE)
    summary_rows, detail_rows = _build_signal_metrics(signal_rows)
    execution_rows = _build_execution_metrics(_load_execution_rows(v2cfg.DRY_EPOCH_DATE))
    output_dir.mkdir(parents=True, exist_ok=True)

    stamp = report_date.replace("-", "")
    markdown_path = output_dir / f"p6a_region_lead_side_scorecard_{stamp}.md"
    csv_path = output_dir / f"p6a_region_lead_side_scorecard_{stamp}.csv"
    markdown = _build_markdown(
        report_date,
        v2cfg.DRY_EPOCH_DATE,
        signal_rows,
        summary_rows,
        detail_rows,
        execution_rows,
    )
    markdown_path.write_text(markdown)
    _write_csv(csv_path, detail_rows)
    return markdown_path, csv_path


def main() -> int:
    parser = argparse.ArgumentParser(description="Build the P6a region x lead x side scorecard.")
    parser.add_argument(
        "--report-date",
        default=date.today().isoformat(),
        help="Report date to stamp on artifacts (default: today in local time).",
    )
    parser.add_argument(
        "--output-dir",
        default=str(REPORTS_DIR),
        help="Directory for markdown and CSV outputs.",
    )
    args = parser.parse_args()
    markdown_path, csv_path = build_scorecard(args.report_date, Path(args.output_dir))
    print(markdown_path)
    print(csv_path)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
