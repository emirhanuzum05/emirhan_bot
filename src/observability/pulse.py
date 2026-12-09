from __future__ import annotations

import html
import math
import sqlite3
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Literal

AlertSeverity = Literal["INFO", "WARN", "CRIT"]


@dataclass(frozen=True)
class PoissonRateCheck:
    hours_since_last_signal: float
    expected_monthly_signals: float
    signals_last_24h: int
    p_zero_silence: float
    p_burst_24h: float
    severity: AlertSeverity
    summary: str


@dataclass(frozen=True)
class AlertMessage:
    key: str
    severity: AlertSeverity
    title: str
    body: str
    created_at_utc: datetime


def _ensure_utc(dt: datetime) -> datetime:
    return dt.astimezone(timezone.utc) if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def _poisson_upper_tail(k: int, lam: float) -> float:
    if k <= 0:
        return 1.0
    if lam <= 0.0:
        return 0.0
    cdf = 0.0
    term = math.exp(-lam)
    for j in range(k):
        if j > 0:
            term *= lam / j
        cdf += term
    return max(0.0, min(1.0, 1.0 - cdf))


def evaluate_poisson_signal_rate(
    *,
    hours_since_last_signal: float,
    expected_monthly_signals: float = 7.5,
    signals_last_24h: int = 0,
    warn_silence_p: float = 0.05,
    crit_silence_p: float = 0.01,
    warn_burst_p: float = 0.01,
    min_burst_count: int = 3,
) -> PoissonRateCheck:
    """Sessizlik ve ani sinyal patlamasını Poisson dağılımıyla denetler."""
    lam_daily = max(1e-6, expected_monthly_signals / 30.0)
    mu_silence = lam_daily * (max(0.0, hours_since_last_signal) / 24.0)
    p_zero = math.exp(-mu_silence)
    p_burst = _poisson_upper_tail(signals_last_24h, lam_daily)

    if signals_last_24h >= min_burst_count and p_burst < warn_burst_p:
        sev: AlertSeverity = "WARN"
        msg = (
            f"Anormal sinyal patlaması: son 24s {signals_last_24h} sinyal "
            f"(P={p_burst * 100:.2f}% | beklenen ~{lam_daily:.2f}/gün). Cooldown/döngü kontrolü önerilir."
        )
    elif p_zero < crit_silence_p:
        sev = "CRIT"
        msg = (
            f"Kritik sessizlik: {hours_since_last_signal:.0f} saattir sinyal yok "
            f"(P(0)={p_zero * 100:.2f}%). Kapı hunisi ve Altın Örnek derhal incelenmeli."
        )
    elif p_zero < warn_silence_p:
        sev = "WARN"
        msg = (
            f"Uzun sessizlik uyarısı: {hours_since_last_signal:.0f} saattir sinyal yok "
            f"(P(0)={p_zero * 100:.2f}%). Piyasa sıkışık olabilir; huniyi kontrol et."
        )
    else:
        sev = "INFO"
        msg = (
            f"Sinyal hızı normal: {hours_since_last_signal:.0f} saat sessizlik "
            f"(P(0)={p_zero * 100:.1f}%, beklenen {expected_monthly_signals:.1f}/ay)."
        )

    return PoissonRateCheck(
        hours_since_last_signal=round(hours_since_last_signal, 2),
        expected_monthly_signals=expected_monthly_signals,
        signals_last_24h=signals_last_24h,
        p_zero_silence=round(p_zero, 6),
        p_burst_24h=round(p_burst, 6),
        severity=sev,
        summary=msg,
    )


class TieredAlertDispatcher:
    """Seviyeli bildirim yönlendirici: INFO günlük Nabız kartına gider, WARN/CRIT cooldown ile anlık iletilir."""

    def __init__(self, cooldown_minutes: int = 60) -> None:
        self.cooldown = timedelta(minutes=cooldown_minutes)
        self._last_sent_by_key: dict[str, datetime] = {}
        self._daily_info_buffer: list[AlertMessage] = []

    def submit(self, alert: AlertMessage) -> bool:
        now = _ensure_utc(alert.created_at_utc)
        if alert.severity == "INFO":
            self._daily_info_buffer.append(alert)
            return False

        last_ts = self._last_sent_by_key.get(alert.key)
        if last_ts is not None and (now - last_ts) < self.cooldown:
            return False

        self._last_sent_by_key[alert.key] = now
        return True

    def drain_daily_infos(self) -> list[AlertMessage]:
        items = list(self._daily_info_buffer)
        self._daily_info_buffer.clear()
        return items


def format_immediate_alert_html(alert: AlertMessage) -> str:
    icon = "\U0001f6a8" if alert.severity == "CRIT" else "\u26a0\ufe0f"
    ts_txt = _ensure_utc(alert.created_at_utc).strftime("%Y-%m-%d %H:%M UTC")
    return (
        f"{icon} <b>[{alert.severity}] {html.escape(alert.title)}</b>\n"
        f"{html.escape(alert.body)}\n"
        f"<i>Zaman: {ts_txt}</i>"
    )


def collect_pulse_metrics(
    db_path: str | Path,
    now_utc: datetime | None = None,
    lookback_hours: int = 24,
) -> dict[str, Any]:
    """observability.db dosyasından salt-okunur 24 saatlik Nabız istatistiklerini çeker."""
    now = _ensure_utc(now_utc or datetime.now(timezone.utc))
    since_iso = (now - timedelta(hours=lookback_hours)).isoformat()
    path = Path(db_path)

    if not path.exists():
        return {
            "funnel": [],
            "top_near_misses": [],
            "latest_regimes": [],
            "shadow_summary": {"open": 0, "closed": 0, "avg_net_r": None},
            "decisions_24h": {},
            "db_size_kb": 0.0,
        }

    uri = f"file:{path.resolve().as_posix()}?mode=ro"
    con = sqlite3.connect(uri, uri=True)
    con.row_factory = sqlite3.Row
    try:
        funnel = [
            dict(r)
            for r in con.execute(
                """
                SELECT gate_name, COUNT(*) AS total, SUM(passed) AS passed_count,
                       ROUND(100.0 * SUM(passed) / COUNT(*), 1) AS pass_rate_pct
                FROM gate_log
                WHERE candle_ts_utc >= ?
                GROUP BY gate_name
                ORDER BY pass_rate_pct ASC
                """,
                (since_iso,),
            ).fetchall()
        ]

        top_nm = [
            dict(r)
            for r in con.execute(
                """
                SELECT symbol, direction, passed_gates, total_gates, near_miss_score, blocking_gate, candle_ts_utc
                FROM near_miss
                WHERE candle_ts_utc >= ?
                ORDER BY near_miss_score DESC
                LIMIT 3
                """,
                (since_iso,),
            ).fetchall()
        ]

        latest_regimes = [
            dict(r)
            for r in con.execute(
                """
                SELECT r.symbol, r.regime_label, r.bars_in_regime, r.adx_or_er
                FROM regime_log r
                INNER JOIN (
                    SELECT symbol, MAX(candle_ts_utc) AS max_ts
                    FROM regime_log
                    GROUP BY symbol
                ) m ON r.symbol = m.symbol AND r.candle_ts_utc = m.max_ts
                ORDER BY r.symbol ASC
                """
            ).fetchall()
        ]

        sh_open = int(con.execute("SELECT COUNT(*) FROM shadow_trades WHERE status = 'OPEN'").fetchone()[0])
        sh_closed_row = con.execute(
            "SELECT COUNT(*) AS cnt, AVG(net_r) AS avg_r FROM shadow_trades WHERE status != 'OPEN'"
        ).fetchone()
        sh_closed = int(sh_closed_row["cnt"] or 0)
        sh_avg_r = round(float(sh_closed_row["avg_r"]), 3) if sh_closed_row["avg_r"] is not None else None

        dec_rows = con.execute(
            """
            SELECT action, COUNT(*) AS cnt
            FROM decision_journal
            WHERE candle_ts_utc >= ?
            GROUP BY action
            """,
            (since_iso,),
        ).fetchall()
        decisions_24h = {str(r["action"]): int(r["cnt"]) for r in dec_rows}
    finally:
        con.close()

    return {
        "funnel": funnel,
        "top_near_misses": top_nm,
        "latest_regimes": latest_regimes,
        "shadow_summary": {"open": sh_open, "closed": sh_closed, "avg_net_r": sh_avg_r},
        "decisions_24h": decisions_24h,
        "db_size_kb": round(path.stat().st_size / 1024.0, 1),
    }


def build_daily_pulse_html(
    *,
    now_utc: datetime,
    metrics: dict[str, Any],
    poisson_check: PoissonRateCheck,
    golden_passed: bool | None = None,
    golden_note: str = "",
    git_sha: str = "unknown",
    config_hash: str = "unknown",
    kill_switch_active: bool = False,
    ram_mb: float | None = None,
    stale_warnings: list[str] | None = None,
) -> str:
    """Günlük Telegram 'Nabız' (Pulse) kartını HTML biçiminde üretir."""
    now = _ensure_utc(now_utc)
    lines: list[str] = [
        f"\U0001fac0 <b>G\u00dcNL\u00dcK NABIZ KARTI</b> ({now.strftime('%Y-%m-%d %H:%M UTC')})",
        "",
        "<b>1. Sistem Vitals</b>",
        f"• Sürüm: <code>{html.escape(git_sha)}</code> | Config: <code>{html.escape(config_hash)}</code>",
        f"• Kill Switch: {'\U0001f534 AKT\u0130F' if kill_switch_active else '\U0001f7e2 KAPALI'} | Obs DB: {metrics.get('db_size_kb', 0.0)} KB"
        + (f" | RAM: {ram_mb:.0f} MB" if ram_mb is not None else ""),
    ]

    if golden_passed is True:
        lines.append(f"• Alt\u0131n \u00d6rnek: \u2705 PASS {html.escape(golden_note)}".strip())
    elif golden_passed is False:
        lines.append(f"• Alt\u0131n \u00d6rnek: \U0001f6a8 FAIL {html.escape(golden_note)}".strip())
    else:
        lines.append("• Alt\u0131n \u00d6rnek: \u26aa \u00c7al\u0131\u015ft\u0131r\u0131lmad\u0131")

    if stale_warnings:
        lines.append(f"• Veri Uyar\u0131s\u0131: \u26a0\ufe0f {html.escape('; '.join(stale_warnings[:3]))}")

    lines.append("")
    lines.append("<b>2. Piyasa Rejimi (Son Kapanış)</b>")
    regimes = metrics.get("latest_regimes") or []
    if regimes:
        for r in regimes:
            adx_txt = f" (ADX {r['adx_or_er']:.1f})" if r.get("adx_or_er") is not None else ""
            lines.append(
                f"• <code>{html.escape(str(r['symbol']))}</code>: "
                f"{html.escape(str(r['regime_label']))} [{r['bars_in_regime']} bar]{adx_txt}"
            )
    else:
        lines.append("• Henüz rejim kaydı yok.")

    lines.append("")
    lines.append("<b>3. Kapı Hunisi (Son 24s — En Çok Eleyenler)</b>")
    funnel = metrics.get("funnel") or []
    if funnel:
        for g in funnel[:4]:
            lines.append(
                f"• <code>{html.escape(str(g['gate_name']))}</code>: "
                f"{g['passed_count']}/{g['total']} ({g['pass_rate_pct']}%)"
            )
    else:
        lines.append("• Son 24 saatte kapı kaydı yok.")

    lines.append("")
    lines.append("<b>4. En Yakın Near-Miss (Son 24s)</b>")
    nms = metrics.get("top_near_misses") or []
    if nms:
        for nm in nms:
            lines.append(
                f"• <code>{html.escape(str(nm['symbol']))}</code> {html.escape(str(nm['direction']))} | "
                f"Skor {nm['near_miss_score']:.2f} ({nm['passed_gates']}/{nm['total_gates']}) "
                f"| Engel: <code>{html.escape(str(nm['blocking_gate']))}</code>"
            )
    else:
        lines.append("• Eşiği geçen near-miss yok.")

    sh = metrics.get("shadow_summary") or {}
    avg_r_txt = f"{sh['avg_net_r']:+.2f}R" if sh.get("avg_net_r") is not None else "—"
    p_icon = "\U0001f7e2" if poisson_check.severity == "INFO" else ("\u26a0\ufe0f" if poisson_check.severity == "WARN" else "\U0001f6a8")
    lines.extend(
        [
            "",
            "<b>5. Gölge Defter &amp; Poisson Kontrolü</b>",
            f"• Gölge İşlemler: Açık {sh.get('open', 0)} | Kapalı {sh.get('closed', 0)} | Ort. Net R: {avg_r_txt}",
            f"• {p_icon} {html.escape(poisson_check.summary)}",
        ]
    )

    return "\n".join(lines)
