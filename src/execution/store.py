# """Paper trading hesap bakiyesi, açık pozisyonlar ve kapalı işlemler için kalıcı SQLite deposu."""

# from __future__ import annotations

# import sqlite3
# from contextlib import contextmanager
# from dataclasses import dataclass
# from datetime import date, datetime
# from pathlib import Path
# from typing import Iterator

# from src.core.time_utils import ensure_utc, ms_to_utc, utc_now, utc_to_ms
# from src.risk.models import OpenPosition
# from src.strategy.models import SignalDirection


# @dataclass
# class PaperAccountState:
#     """Sanal hesap bakiye ve günlük PnL durumu."""

#     initial_equity_usd: float
#     realized_equity_usd: float
#     daily_realized_pnl_usd: float
#     current_utc_day: date


# @dataclass
# class PaperPositionRecord:
#     """SQLite'da saklanan açık paper pozisyon kaydı."""

#     asset: str
#     symbol: str
#     asset_class: str
#     direction: SignalDirection
#     entry_time_utc: datetime
#     last_bar_open_ms: int
#     ideal_entry_price: float
#     entry_price: float
#     initial_stop_loss: float
#     current_stop_loss: float
#     tp1: float
#     tp2: float
#     tp3: float
#     initial_quantity: float
#     remaining_quantity: float
#     leverage: int
#     initial_margin_usd: float
#     planned_risk_usd: float
#     last_mark_price: float
#     tp1_hit: bool = False
#     tp2_hit: bool = False
#     tp3_hit: bool = False
#     bars_held: int = 0
#     realized_ideal_gross_pnl: float = 0.0
#     total_commission_usd: float = 0.0
#     total_slippage_usd: float = 0.0
#     weighted_exit_price_sum: float = 0.0
#     closed_quantity_sum: float = 0.0
#     signal_score: float = 0.0
#     mtf_alignment_level: str = ""
#     entry_regime_1h: str = ""

#     @property
#     def current_margin_usd(self) -> float:
#         if self.initial_quantity <= 0.0:
#             return 0.0
#         return self.initial_margin_usd * (self.remaining_quantity / self.initial_quantity)

#     def unrealized_pnl(self, mark_price: float | None = None) -> float:
#         price = self.last_mark_price if mark_price is None else mark_price
#         if self.direction == SignalDirection.LONG:
#             return (price - self.entry_price) * self.remaining_quantity
#         return (self.entry_price - price) * self.remaining_quantity

#     def to_open_position(self) -> OpenPosition:
#         rem_notional = self.remaining_quantity * self.entry_price
#         rem_risk = abs(self.entry_price - self.current_stop_loss) * self.remaining_quantity
#         return OpenPosition(
#             asset=self.asset,
#             symbol=self.symbol,
#             direction=self.direction,
#             entry_price=self.entry_price,
#             stop_loss=self.current_stop_loss,
#             quantity=self.remaining_quantity,
#             notional_usd=rem_notional,
#             margin_usd=self.current_margin_usd,
#             leverage=self.leverage,
#             risk_usd=rem_risk,
#             opened_at_utc=self.entry_time_utc,
#         )


# @dataclass(frozen=True)
# class PaperClosedTradeRecord:
#     """Kapanmış bir paper trading işleminin kalıcı kaydı."""

#     trade_id: int
#     asset: str
#     symbol: str
#     direction: SignalDirection
#     entry_time_utc: datetime
#     exit_time_utc: datetime
#     entry_price: float
#     avg_exit_price: float
#     initial_stop_loss: float
#     quantity: float
#     leverage: int
#     planned_risk_usd: float
#     gross_pnl_usd: float
#     commission_usd: float
#     slippage_usd: float
#     net_pnl_usd: float
#     r_multiple: float
#     exit_reason: str
#     bars_held: int
#     signal_score: float


# class PaperTradingStore:
#     """Paper trading durumunu SQLite içinde atomik olarak yönetir."""

#     def __init__(
#         self,
#         db_path: Path | str = Path("data/paper_trading.db"),
#         initial_equity_usd: float = 1000.0,
#     ) -> None:
#         self.db_path = Path(db_path)
#         self.db_path.parent.mkdir(parents=True, exist_ok=True)
#         self.default_initial_equity = float(initial_equity_usd)
#         self._init_schema()
#         self._ensure_account_initialized()

#     @contextmanager
#     def _connection(self) -> Iterator[sqlite3.Connection]:
#         conn = sqlite3.connect(self.db_path)
#         try:
#             conn.execute("PRAGMA journal_mode=WAL;")
#             yield conn
#             conn.commit()
#         except Exception:
#             conn.rollback()
#             raise
#         finally:
#             conn.close()

#     def _init_schema(self) -> None:
#         with self._connection() as conn:
#             conn.execute(
#                 """
#                 CREATE TABLE IF NOT EXISTS paper_account (
#                     id INTEGER PRIMARY KEY CHECK (id = 1),
#                     initial_equity_usd REAL NOT NULL,
#                     realized_equity_usd REAL NOT NULL,
#                     daily_realized_pnl_usd REAL NOT NULL,
#                     current_utc_day TEXT NOT NULL,
#                     updated_at_ms INTEGER NOT NULL
#                 )
#                 """
#             )
#             conn.execute(
#                 """
#                 CREATE TABLE IF NOT EXISTS paper_positions (
#                     asset TEXT PRIMARY KEY,
#                     symbol TEXT NOT NULL,
#                     asset_class TEXT NOT NULL,
#                     direction TEXT NOT NULL,
#                     entry_time_ms INTEGER NOT NULL,
#                     last_bar_open_ms INTEGER NOT NULL,
#                     ideal_entry_price REAL NOT NULL,
#                     entry_price REAL NOT NULL,
#                     initial_stop_loss REAL NOT NULL,
#                     current_stop_loss REAL NOT NULL,
#                     tp1 REAL NOT NULL,
#                     tp2 REAL NOT NULL,
#                     tp3 REAL NOT NULL,
#                     initial_quantity REAL NOT NULL,
#                     remaining_quantity REAL NOT NULL,
#                     leverage INTEGER NOT NULL,
#                     initial_margin_usd REAL NOT NULL,
#                     planned_risk_usd REAL NOT NULL,
#                     last_mark_price REAL NOT NULL,
#                     tp1_hit INTEGER NOT NULL,
#                     tp2_hit INTEGER NOT NULL,
#                     tp3_hit INTEGER NOT NULL,
#                     bars_held INTEGER NOT NULL,
#                     realized_ideal_gross_pnl REAL NOT NULL,
#                     total_commission_usd REAL NOT NULL,
#                     total_slippage_usd REAL NOT NULL,
#                     weighted_exit_price_sum REAL NOT NULL,
#                     closed_quantity_sum REAL NOT NULL,
#                     signal_score REAL NOT NULL,
#                     mtf_alignment_level TEXT NOT NULL,
#                     entry_regime_1h TEXT NOT NULL
#                 )
#                 """
#             )
#             conn.execute(
#                 """
#                 CREATE TABLE IF NOT EXISTS paper_trades (
#                     trade_id INTEGER PRIMARY KEY AUTOINCREMENT,
#                     asset TEXT NOT NULL,
#                     symbol TEXT NOT NULL,
#                     direction TEXT NOT NULL,
#                     entry_time_ms INTEGER NOT NULL,
#                     exit_time_ms INTEGER NOT NULL,
#                     entry_price REAL NOT NULL,
#                     avg_exit_price REAL NOT NULL,
#                     initial_stop_loss REAL NOT NULL,
#                     quantity REAL NOT NULL,
#                     leverage INTEGER NOT NULL,
#                     planned_risk_usd REAL NOT NULL,
#                     gross_pnl_usd REAL NOT NULL,
#                     commission_usd REAL NOT NULL,
#                     slippage_usd REAL NOT NULL,
#                     net_pnl_usd REAL NOT NULL,
#                     r_multiple REAL NOT NULL,
#                     exit_reason TEXT NOT NULL,
#                     bars_held INTEGER NOT NULL,
#                     signal_score REAL NOT NULL
#                 )
#                 """
#             )

#     def _ensure_account_initialized(self) -> None:
#         now = utc_now()
#         with self._connection() as conn:
#             row = conn.execute("SELECT id FROM paper_account WHERE id = 1").fetchone()
#             if row is None:
#                 conn.execute(
#                     """
#                     INSERT INTO paper_account (
#                         id, initial_equity_usd, realized_equity_usd,
#                         daily_realized_pnl_usd, current_utc_day, updated_at_ms
#                     )
#                     VALUES (1, ?, ?, 0.0, ?, ?)
#                     """,
#                     (
#                         self.default_initial_equity,
#                         self.default_initial_equity,
#                         now.date().isoformat(),
#                         utc_to_ms(now),
#                     ),
#                 )

#     def reset_account(self, initial_equity_usd: float) -> None:
#         """Paper hesabı sıfırlar, tüm açık pozisyonları ve işlem geçmişini temizler."""
#         now = utc_now()
#         with self._connection() as conn:
#             conn.execute("DELETE FROM paper_positions")
#             conn.execute("DELETE FROM paper_trades")
#             conn.execute(
#                 """
#                 INSERT OR REPLACE INTO paper_account (
#                     id, initial_equity_usd, realized_equity_usd,
#                     daily_realized_pnl_usd, current_utc_day, updated_at_ms
#                 )
#                 VALUES (1, ?, ?, 0.0, ?, ?)
#                 """,
#                 (
#                     float(initial_equity_usd),
#                     float(initial_equity_usd),
#                     now.date().isoformat(),
#                     utc_to_ms(now),
#                 ),
#             )

#     def get_account(self, now_utc: datetime | None = None) -> PaperAccountState:
#         """Güncel hesap bakiyesini döndürür; yeni UTC günü başladıysa günlük PnL'i sıfırlar."""
#         ref_utc = utc_now() if now_utc is None else ensure_utc(now_utc)
#         today = ref_utc.date()

#         with self._connection() as conn:
#             row = conn.execute(
#                 """
#                 SELECT initial_equity_usd, realized_equity_usd,
#                        daily_realized_pnl_usd, current_utc_day
#                 FROM paper_account WHERE id = 1
#                 """
#             ).fetchone()
#             assert row is not None
#             init_eq = float(row[0])
#             real_eq = float(row[1])
#             daily_pnl = float(row[2])
#             saved_day = date.fromisoformat(str(row[3]))

#             if saved_day != today:
#                 daily_pnl = 0.0
#                 conn.execute(
#                     """
#                     UPDATE paper_account
#                     SET daily_realized_pnl_usd = 0.0,
#                         current_utc_day = ?,
#                         updated_at_ms = ?
#                     WHERE id = 1
#                     """,
#                     (today.isoformat(), utc_to_ms(ref_utc)),
#                 )

#         return PaperAccountState(
#             initial_equity_usd=init_eq,
#             realized_equity_usd=real_eq,
#             daily_realized_pnl_usd=daily_pnl,
#             current_utc_day=today,
#         )

#     def save_account(self, state: PaperAccountState, now_utc: datetime | None = None) -> None:
#         ref_utc = utc_now() if now_utc is None else ensure_utc(now_utc)
#         with self._connection() as conn:
#             conn.execute(
#                 """
#                 UPDATE paper_account
#                 SET initial_equity_usd = ?,
#                     realized_equity_usd = ?,
#                     daily_realized_pnl_usd = ?,
#                     current_utc_day = ?,
#                     updated_at_ms = ?
#                 WHERE id = 1
#                 """,
#                 (
#                     state.initial_equity_usd,
#                     state.realized_equity_usd,
#                     state.daily_realized_pnl_usd,
#                     state.current_utc_day.isoformat(),
#                     utc_to_ms(ref_utc),
#                 ),
#             )

#     def upsert_position(self, pos: PaperPositionRecord) -> None:
#         with self._connection() as conn:
#             conn.execute(
#                 """
#                 INSERT OR REPLACE INTO paper_positions (
#                     asset, symbol, asset_class, direction, entry_time_ms,
#                     last_bar_open_ms, ideal_entry_price, entry_price,
#                     initial_stop_loss, current_stop_loss, tp1, tp2, tp3,
#                     initial_quantity, remaining_quantity, leverage,
#                     initial_margin_usd, planned_risk_usd, last_mark_price,
#                     tp1_hit, tp2_hit, tp3_hit, bars_held,
#                     realized_ideal_gross_pnl, total_commission_usd,
#                     total_slippage_usd, weighted_exit_price_sum,
#                     closed_quantity_sum, signal_score, mtf_alignment_level,
#                     entry_regime_1h
#                 )
#                 VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
#                 """,
#                 (
#                     pos.asset.upper(),
#                     pos.symbol.upper(),
#                     pos.asset_class,
#                     pos.direction.value,
#                     utc_to_ms(pos.entry_time_utc),
#                     int(pos.last_bar_open_ms),
#                     pos.ideal_entry_price,
#                     pos.entry_price,
#                     pos.initial_stop_loss,
#                     pos.current_stop_loss,
#                     pos.tp1,
#                     pos.tp2,
#                     pos.tp3,
#                     pos.initial_quantity,
#                     pos.remaining_quantity,
#                     int(pos.leverage),
#                     pos.initial_margin_usd,
#                     pos.planned_risk_usd,
#                     pos.last_mark_price,
#                     int(pos.tp1_hit),
#                     int(pos.tp2_hit),
#                     int(pos.tp3_hit),
#                     int(pos.bars_held),
#                     pos.realized_ideal_gross_pnl,
#                     pos.total_commission_usd,
#                     pos.total_slippage_usd,
#                     pos.weighted_exit_price_sum,
#                     pos.closed_quantity_sum,
#                     pos.signal_score,
#                     pos.mtf_alignment_level,
#                     pos.entry_regime_1h,
#                 ),
#             )

#     def delete_position(self, asset: str) -> None:
#         with self._connection() as conn:
#             conn.execute("DELETE FROM paper_positions WHERE asset = ?", (asset.upper(),))

#     def get_open_positions(self) -> list[PaperPositionRecord]:
#         with self._connection() as conn:
#             rows = conn.execute(
#                 """
#                 SELECT asset, symbol, asset_class, direction, entry_time_ms,
#                        last_bar_open_ms, ideal_entry_price, entry_price,
#                        initial_stop_loss, current_stop_loss, tp1, tp2, tp3,
#                        initial_quantity, remaining_quantity, leverage,
#                        initial_margin_usd, planned_risk_usd, last_mark_price,
#                        tp1_hit, tp2_hit, tp3_hit, bars_held,
#                        realized_ideal_gross_pnl, total_commission_usd,
#                        total_slippage_usd, weighted_exit_price_sum,
#                        closed_quantity_sum, signal_score, mtf_alignment_level,
#                        entry_regime_1h
#                 FROM paper_positions
#                 ORDER BY entry_time_ms ASC
#                 """
#             ).fetchall()

#         return [
#             PaperPositionRecord(
#                 asset=r[0],
#                 symbol=r[1],
#                 asset_class=r[2],
#                 direction=SignalDirection(r[3]),
#                 entry_time_utc=ms_to_utc(int(r[4])),
#                 last_bar_open_ms=int(r[5]),
#                 ideal_entry_price=float(r[6]),
#                 entry_price=float(r[7]),
#                 initial_stop_loss=float(r[8]),
#                 current_stop_loss=float(r[9]),
#                 tp1=float(r[10]),
#                 tp2=float(r[11]),
#                 tp3=float(r[12]),
#                 initial_quantity=float(r[13]),
#                 remaining_quantity=float(r[14]),
#                 leverage=int(r[15]),
#                 initial_margin_usd=float(r[16]),
#                 planned_risk_usd=float(r[17]),
#                 last_mark_price=float(r[18]),
#                 tp1_hit=bool(r[19]),
#                 tp2_hit=bool(r[20]),
#                 tp3_hit=bool(r[21]),
#                 bars_held=int(r[22]),
#                 realized_ideal_gross_pnl=float(r[23]),
#                 total_commission_usd=float(r[24]),
#                 total_slippage_usd=float(r[25]),
#                 weighted_exit_price_sum=float(r[26]),
#                 closed_quantity_sum=float(r[27]),
#                 signal_score=float(r[28]),
#                 mtf_alignment_level=str(r[29]),
#                 entry_regime_1h=str(r[30]),
#             )
#             for r in rows
#         ]

#     def insert_closed_trade(
#         self,
#         pos: PaperPositionRecord,
#         exit_time_utc: datetime,
#         avg_exit_price: float,
#         net_pnl_usd: float,
#         r_multiple: float,
#         exit_reason: str,
#     ) -> PaperClosedTradeRecord:
#         with self._connection() as conn:
#             cur = conn.execute(
#                 """
#                 INSERT INTO paper_trades (
#                     asset, symbol, direction, entry_time_ms, exit_time_ms,
#                     entry_price, avg_exit_price, initial_stop_loss, quantity,
#                     leverage, planned_risk_usd, gross_pnl_usd, commission_usd,
#                     slippage_usd, net_pnl_usd, r_multiple, exit_reason,
#                     bars_held, signal_score
#                 )
#                 VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
#                 """,
#                 (
#                     pos.asset.upper(),
#                     pos.symbol.upper(),
#                     pos.direction.value,
#                     utc_to_ms(pos.entry_time_utc),
#                     utc_to_ms(exit_time_utc),
#                     pos.entry_price,
#                     avg_exit_price,
#                     pos.initial_stop_loss,
#                     pos.initial_quantity,
#                     pos.leverage,
#                     pos.planned_risk_usd,
#                     pos.realized_ideal_gross_pnl,
#                     pos.total_commission_usd,
#                     pos.total_slippage_usd,
#                     net_pnl_usd,
#                     r_multiple,
#                     exit_reason,
#                     pos.bars_held,
#                     pos.signal_score,
#                 ),
#             )
#             trade_id = int(cur.lastrowid or 0)

#         return PaperClosedTradeRecord(
#             trade_id=trade_id,
#             asset=pos.asset.upper(),
#             symbol=pos.symbol.upper(),
#             direction=pos.direction,
#             entry_time_utc=pos.entry_time_utc,
#             exit_time_utc=exit_time_utc,
#             entry_price=pos.entry_price,
#             avg_exit_price=avg_exit_price,
#             initial_stop_loss=pos.initial_stop_loss,
#             quantity=pos.initial_quantity,
#             leverage=pos.leverage,
#             planned_risk_usd=pos.planned_risk_usd,
#             gross_pnl_usd=pos.realized_ideal_gross_pnl,
#             commission_usd=pos.total_commission_usd,
#             slippage_usd=pos.total_slippage_usd,
#             net_pnl_usd=net_pnl_usd,
#             r_multiple=r_multiple,
#             exit_reason=exit_reason,
#             bars_held=pos.bars_held,
#             signal_score=pos.signal_score,
#         )

#     def get_closed_trades(self) -> list[PaperClosedTradeRecord]:
#         with self._connection() as conn:
#             rows = conn.execute(
#                 """
#                 SELECT trade_id, asset, symbol, direction, entry_time_ms, exit_time_ms,
#                        entry_price, avg_exit_price, initial_stop_loss, quantity,
#                        leverage, planned_risk_usd, gross_pnl_usd, commission_usd,
#                        slippage_usd, net_pnl_usd, r_multiple, exit_reason,
#                        bars_held, signal_score
#                 FROM paper_trades
#                 ORDER BY exit_time_ms ASC
#                 """
#             ).fetchall()

#         return [
#             PaperClosedTradeRecord(
#                 trade_id=int(r[0]),
#                 asset=r[1],
#                 symbol=r[2],
#                 direction=SignalDirection(r[3]),
#                 entry_time_utc=ms_to_utc(int(r[4])),
#                 exit_time_utc=ms_to_utc(int(r[5])),
#                 entry_price=float(r[6]),
#                 avg_exit_price=float(r[7]),
#                 initial_stop_loss=float(r[8]),
#                 quantity=float(r[9]),
#                 leverage=int(r[10]),
#                 planned_risk_usd=float(r[11]),
#                 gross_pnl_usd=float(r[12]),
#                 commission_usd=float(r[13]),
#                 slippage_usd=float(r[14]),
#                 net_pnl_usd=float(r[15]),
#                 r_multiple=float(r[16]),
#                 exit_reason=str(r[17]),
#                 bars_held=int(r[18]),
#                 signal_score=float(r[19]),
#             )
#             for r in rows
#         ]





















"""Paper trading hesap bakiyesi, bekleyen limit emirleri, açık pozisyonlar ve kapalı işlemler için SQLite deposu."""

from __future__ import annotations

import sqlite3
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import date, datetime
from pathlib import Path
from typing import Iterator

from src.core.time_utils import ensure_utc, ms_to_utc, utc_now, utc_to_ms
from src.risk.models import OpenPosition
from src.strategy.models import SignalDirection


@dataclass
class PaperAccountState:
    """Sanal hesap bakiye ve günlük PnL durumu."""

    initial_equity_usd: float
    realized_equity_usd: float
    daily_realized_pnl_usd: float
    current_utc_day: date


@dataclass
class PaperPendingLimitRecord:
    """Geri çekilme (Pullback) bekleyen kalıcı Maker limit emri kaydı."""

    asset: str
    symbol: str
    asset_class: str
    direction: SignalDirection
    created_at_utc: datetime
    last_bar_open_ms: int
    limit_price: float
    stop_loss: float
    tp1: float
    tp2: float
    tp3: float
    bars_remaining: int
    signal_score: float
    mtf_alignment_level: str
    entry_regime_1h: str
    risk_per_trade_pct: float
    max_leverage_cap: int


@dataclass
class PaperPositionRecord:
    """SQLite'da saklanan açık paper pozisyon kaydı."""

    asset: str
    symbol: str
    asset_class: str
    direction: SignalDirection
    entry_time_utc: datetime
    last_bar_open_ms: int
    ideal_entry_price: float
    entry_price: float
    initial_stop_loss: float
    current_stop_loss: float
    tp1: float
    tp2: float
    tp3: float
    initial_quantity: float
    remaining_quantity: float
    leverage: int
    initial_margin_usd: float
    planned_risk_usd: float
    last_mark_price: float
    tp1_hit: bool = False
    tp2_hit: bool = False
    tp3_hit: bool = False
    bars_held: int = 0
    realized_ideal_gross_pnl: float = 0.0
    total_commission_usd: float = 0.0
    total_slippage_usd: float = 0.0
    weighted_exit_price_sum: float = 0.0
    closed_quantity_sum: float = 0.0
    signal_score: float = 0.0
    mtf_alignment_level: str = ""
    entry_regime_1h: str = ""
    entry_bar_open_ms: int = 0
    entered_via_limit: bool = False

    @property
    def current_margin_usd(self) -> float:
        if self.initial_quantity <= 0.0:
            return 0.0
        return self.initial_margin_usd * (self.remaining_quantity / self.initial_quantity)

    def unrealized_pnl(self, mark_price: float | None = None) -> float:
        price = self.last_mark_price if mark_price is None else mark_price
        if self.direction == SignalDirection.LONG:
            return (price - self.entry_price) * self.remaining_quantity
        return (self.entry_price - price) * self.remaining_quantity

    def to_open_position(self) -> OpenPosition:
        rem_notional = self.remaining_quantity * self.entry_price
        rem_risk = abs(self.entry_price - self.current_stop_loss) * self.remaining_quantity
        return OpenPosition(
            asset=self.asset,
            symbol=self.symbol,
            direction=self.direction,
            entry_price=self.entry_price,
            stop_loss=self.current_stop_loss,
            quantity=self.remaining_quantity,
            notional_usd=rem_notional,
            margin_usd=self.current_margin_usd,
            leverage=self.leverage,
            risk_usd=rem_risk,
            opened_at_utc=self.entry_time_utc,
        )


@dataclass(frozen=True)
class PaperClosedTradeRecord:
    """Kapanmış bir paper trading işleminin kalıcı kaydı."""

    trade_id: int
    asset: str
    symbol: str
    direction: SignalDirection
    entry_time_utc: datetime
    exit_time_utc: datetime
    entry_price: float
    avg_exit_price: float
    initial_stop_loss: float
    quantity: float
    leverage: int
    planned_risk_usd: float
    gross_pnl_usd: float
    commission_usd: float
    slippage_usd: float
    net_pnl_usd: float
    r_multiple: float
    exit_reason: str
    bars_held: int
    signal_score: float


class PaperTradingStore:
    """Paper trading durumunu SQLite içinde atomik olarak yönetir."""

    def __init__(
        self,
        db_path: Path | str = Path("data/paper_trading.db"),
        initial_equity_usd: float = 1000.0,
    ) -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.default_initial_equity = float(initial_equity_usd)
        self._init_schema()
        self._ensure_account_initialized()

    @contextmanager
    def _connection(self) -> Iterator[sqlite3.Connection]:
        conn = sqlite3.connect(self.db_path)
        try:
            conn.execute("PRAGMA journal_mode=WAL;")
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    def _init_schema(self) -> None:
        with self._connection() as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS paper_account (
                    id INTEGER PRIMARY KEY CHECK (id = 1),
                    initial_equity_usd REAL NOT NULL,
                    realized_equity_usd REAL NOT NULL,
                    daily_realized_pnl_usd REAL NOT NULL,
                    current_utc_day TEXT NOT NULL,
                    updated_at_ms INTEGER NOT NULL
                )
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS paper_positions (
                    asset TEXT PRIMARY KEY,
                    symbol TEXT NOT NULL,
                    asset_class TEXT NOT NULL,
                    direction TEXT NOT NULL,
                    entry_time_ms INTEGER NOT NULL,
                    last_bar_open_ms INTEGER NOT NULL,
                    ideal_entry_price REAL NOT NULL,
                    entry_price REAL NOT NULL,
                    initial_stop_loss REAL NOT NULL,
                    current_stop_loss REAL NOT NULL,
                    tp1 REAL NOT NULL,
                    tp2 REAL NOT NULL,
                    tp3 REAL NOT NULL,
                    initial_quantity REAL NOT NULL,
                    remaining_quantity REAL NOT NULL,
                    leverage INTEGER NOT NULL,
                    initial_margin_usd REAL NOT NULL,
                    planned_risk_usd REAL NOT NULL,
                    last_mark_price REAL NOT NULL,
                    tp1_hit INTEGER NOT NULL,
                    tp2_hit INTEGER NOT NULL,
                    tp3_hit INTEGER NOT NULL,
                    bars_held INTEGER NOT NULL,
                    realized_ideal_gross_pnl REAL NOT NULL,
                    total_commission_usd REAL NOT NULL,
                    total_slippage_usd REAL NOT NULL,
                    weighted_exit_price_sum REAL NOT NULL,
                    closed_quantity_sum REAL NOT NULL,
                    signal_score REAL NOT NULL,
                    mtf_alignment_level TEXT NOT NULL,
                    entry_regime_1h TEXT NOT NULL,
                    entry_bar_open_ms INTEGER NOT NULL DEFAULT 0,
                    entered_via_limit INTEGER NOT NULL DEFAULT 0
                )
                """
            )
            # Mevcut eski paper_trading.db dosyaları için güvenli, idempotent sütun göçü
            existing_cols = {
                r[1] for r in conn.execute("PRAGMA table_info(paper_positions)").fetchall()
            }
            if "entry_bar_open_ms" not in existing_cols:
                conn.execute(
                    "ALTER TABLE paper_positions ADD COLUMN entry_bar_open_ms INTEGER NOT NULL DEFAULT 0"
                )
            if "entered_via_limit" not in existing_cols:
                conn.execute(
                    "ALTER TABLE paper_positions ADD COLUMN entered_via_limit INTEGER NOT NULL DEFAULT 0"
                )

            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS paper_pending_limits (
                    asset TEXT PRIMARY KEY,
                    symbol TEXT NOT NULL,
                    asset_class TEXT NOT NULL,
                    direction TEXT NOT NULL,
                    created_at_ms INTEGER NOT NULL,
                    last_bar_open_ms INTEGER NOT NULL,
                    limit_price REAL NOT NULL,
                    stop_loss REAL NOT NULL,
                    tp1 REAL NOT NULL,
                    tp2 REAL NOT NULL,
                    tp3 REAL NOT NULL,
                    bars_remaining INTEGER NOT NULL,
                    signal_score REAL NOT NULL,
                    mtf_alignment_level TEXT NOT NULL,
                    entry_regime_1h TEXT NOT NULL,
                    risk_per_trade_pct REAL NOT NULL,
                    max_leverage_cap INTEGER NOT NULL
                )
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS paper_trades (
                    trade_id INTEGER PRIMARY KEY AUTOINCREMENT,
                    asset TEXT NOT NULL,
                    symbol TEXT NOT NULL,
                    direction TEXT NOT NULL,
                    entry_time_ms INTEGER NOT NULL,
                    exit_time_ms INTEGER NOT NULL,
                    entry_price REAL NOT NULL,
                    avg_exit_price REAL NOT NULL,
                    initial_stop_loss REAL NOT NULL,
                    quantity REAL NOT NULL,
                    leverage INTEGER NOT NULL,
                    planned_risk_usd REAL NOT NULL,
                    gross_pnl_usd REAL NOT NULL,
                    commission_usd REAL NOT NULL,
                    slippage_usd REAL NOT NULL,
                    net_pnl_usd REAL NOT NULL,
                    r_multiple REAL NOT NULL,
                    exit_reason TEXT NOT NULL,
                    bars_held INTEGER NOT NULL,
                    signal_score REAL NOT NULL
                )
                """
            )

    def _ensure_account_initialized(self) -> None:
        now = utc_now()
        with self._connection() as conn:
            row = conn.execute("SELECT id FROM paper_account WHERE id = 1").fetchone()
            if row is None:
                conn.execute(
                    """
                    INSERT INTO paper_account (
                        id, initial_equity_usd, realized_equity_usd,
                        daily_realized_pnl_usd, current_utc_day, updated_at_ms
                    )
                    VALUES (1, ?, ?, 0.0, ?, ?)
                    """,
                    (
                        self.default_initial_equity,
                        self.default_initial_equity,
                        now.date().isoformat(),
                        utc_to_ms(now),
                    ),
                )

    def reset_account(self, initial_equity_usd: float) -> None:
        """Paper hesabı sıfırlar; bekleyen limitleri, açık pozisyonları ve geçmişi temizler."""
        now = utc_now()
        with self._connection() as conn:
            conn.execute("DELETE FROM paper_pending_limits")
            conn.execute("DELETE FROM paper_positions")
            conn.execute("DELETE FROM paper_trades")
            conn.execute(
                """
                INSERT OR REPLACE INTO paper_account (
                    id, initial_equity_usd, realized_equity_usd,
                    daily_realized_pnl_usd, current_utc_day, updated_at_ms
                )
                VALUES (1, ?, ?, 0.0, ?, ?)
                """,
                (
                    float(initial_equity_usd),
                    float(initial_equity_usd),
                    now.date().isoformat(),
                    utc_to_ms(now),
                ),
            )

    def get_account(self, now_utc: datetime | None = None) -> PaperAccountState:
        """Güncel hesap bakiyesini döndürür; yeni UTC günü başladıysa günlük PnL'i sıfırlar."""
        ref_utc = utc_now() if now_utc is None else ensure_utc(now_utc)
        today = ref_utc.date()

        with self._connection() as conn:
            row = conn.execute(
                """
                SELECT initial_equity_usd, realized_equity_usd,
                       daily_realized_pnl_usd, current_utc_day
                FROM paper_account WHERE id = 1
                """
            ).fetchone()
            assert row is not None
            init_eq = float(row[0])
            real_eq = float(row[1])
            daily_pnl = float(row[2])
            saved_day = date.fromisoformat(str(row[3]))

            if saved_day != today:
                daily_pnl = 0.0
                conn.execute(
                    """
                    UPDATE paper_account
                    SET daily_realized_pnl_usd = 0.0,
                        current_utc_day = ?,
                        updated_at_ms = ?
                    WHERE id = 1
                    """,
                    (today.isoformat(), utc_to_ms(ref_utc)),
                )

        return PaperAccountState(
            initial_equity_usd=init_eq,
            realized_equity_usd=real_eq,
            daily_realized_pnl_usd=daily_pnl,
            current_utc_day=today,
        )

    def save_account(self, state: PaperAccountState, now_utc: datetime | None = None) -> None:
        ref_utc = utc_now() if now_utc is None else ensure_utc(now_utc)
        with self._connection() as conn:
            conn.execute(
                """
                UPDATE paper_account
                SET initial_equity_usd = ?,
                    realized_equity_usd = ?,
                    daily_realized_pnl_usd = ?,
                    current_utc_day = ?,
                    updated_at_ms = ?
                WHERE id = 1
                """,
                (
                    state.initial_equity_usd,
                    state.realized_equity_usd,
                    state.daily_realized_pnl_usd,
                    state.current_utc_day.isoformat(),
                    utc_to_ms(ref_utc),
                ),
            )

    def upsert_pending_limit(self, order: PaperPendingLimitRecord) -> None:
        with self._connection() as conn:
            conn.execute(
                """
                INSERT OR REPLACE INTO paper_pending_limits (
                    asset, symbol, asset_class, direction, created_at_ms,
                    last_bar_open_ms, limit_price, stop_loss, tp1, tp2, tp3,
                    bars_remaining, signal_score, mtf_alignment_level,
                    entry_regime_1h, risk_per_trade_pct, max_leverage_cap
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    order.asset.upper(),
                    order.symbol.upper(),
                    order.asset_class,
                    order.direction.value,
                    utc_to_ms(order.created_at_utc),
                    int(order.last_bar_open_ms),
                    order.limit_price,
                    order.stop_loss,
                    order.tp1,
                    order.tp2,
                    order.tp3,
                    int(order.bars_remaining),
                    order.signal_score,
                    order.mtf_alignment_level,
                    order.entry_regime_1h,
                    order.risk_per_trade_pct,
                    int(order.max_leverage_cap),
                ),
            )

    def delete_pending_limit(self, asset: str) -> None:
        with self._connection() as conn:
            conn.execute(
                "DELETE FROM paper_pending_limits WHERE asset = ?",
                (asset.upper(),),
            )

    def get_pending_limits(self) -> list[PaperPendingLimitRecord]:
        with self._connection() as conn:
            rows = conn.execute(
                """
                SELECT asset, symbol, asset_class, direction, created_at_ms,
                       last_bar_open_ms, limit_price, stop_loss, tp1, tp2, tp3,
                       bars_remaining, signal_score, mtf_alignment_level,
                       entry_regime_1h, risk_per_trade_pct, max_leverage_cap
                FROM paper_pending_limits
                ORDER BY signal_score DESC, asset ASC
                """
            ).fetchall()

        return [
            PaperPendingLimitRecord(
                asset=r[0],
                symbol=r[1],
                asset_class=r[2],
                direction=SignalDirection(r[3]),
                created_at_utc=ms_to_utc(int(r[4])),
                last_bar_open_ms=int(r[5]),
                limit_price=float(r[6]),
                stop_loss=float(r[7]),
                tp1=float(r[8]),
                tp2=float(r[9]),
                tp3=float(r[10]),
                bars_remaining=int(r[11]),
                signal_score=float(r[12]),
                mtf_alignment_level=str(r[13]),
                entry_regime_1h=str(r[14]),
                risk_per_trade_pct=float(r[15]),
                max_leverage_cap=int(r[16]),
            )
            for r in rows
        ]

    def upsert_position(self, pos: PaperPositionRecord) -> None:
        with self._connection() as conn:
            conn.execute(
                """
                INSERT OR REPLACE INTO paper_positions (
                    asset, symbol, asset_class, direction, entry_time_ms,
                    last_bar_open_ms, ideal_entry_price, entry_price,
                    initial_stop_loss, current_stop_loss, tp1, tp2, tp3,
                    initial_quantity, remaining_quantity, leverage,
                    initial_margin_usd, planned_risk_usd, last_mark_price,
                    tp1_hit, tp2_hit, tp3_hit, bars_held,
                    realized_ideal_gross_pnl, total_commission_usd,
                    total_slippage_usd, weighted_exit_price_sum,
                    closed_quantity_sum, signal_score, mtf_alignment_level,
                    entry_regime_1h, entry_bar_open_ms, entered_via_limit
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    pos.asset.upper(),
                    pos.symbol.upper(),
                    pos.asset_class,
                    pos.direction.value,
                    utc_to_ms(pos.entry_time_utc),
                    int(pos.last_bar_open_ms),
                    pos.ideal_entry_price,
                    pos.entry_price,
                    pos.initial_stop_loss,
                    pos.current_stop_loss,
                    pos.tp1,
                    pos.tp2,
                    pos.tp3,
                    pos.initial_quantity,
                    pos.remaining_quantity,
                    int(pos.leverage),
                    pos.initial_margin_usd,
                    pos.planned_risk_usd,
                    pos.last_mark_price,
                    int(pos.tp1_hit),
                    int(pos.tp2_hit),
                    int(pos.tp3_hit),
                    int(pos.bars_held),
                    pos.realized_ideal_gross_pnl,
                    pos.total_commission_usd,
                    pos.total_slippage_usd,
                    pos.weighted_exit_price_sum,
                    pos.closed_quantity_sum,
                    pos.signal_score,
                    pos.mtf_alignment_level,
                    pos.entry_regime_1h,
                    int(pos.entry_bar_open_ms),
                    int(pos.entered_via_limit),
                ),
            )

    def delete_position(self, asset: str) -> None:
        with self._connection() as conn:
            conn.execute("DELETE FROM paper_positions WHERE asset = ?", (asset.upper(),))

    def get_open_positions(self) -> list[PaperPositionRecord]:
        with self._connection() as conn:
            rows = conn.execute(
                """
                SELECT asset, symbol, asset_class, direction, entry_time_ms,
                       last_bar_open_ms, ideal_entry_price, entry_price,
                       initial_stop_loss, current_stop_loss, tp1, tp2, tp3,
                       initial_quantity, remaining_quantity, leverage,
                       initial_margin_usd, planned_risk_usd, last_mark_price,
                       tp1_hit, tp2_hit, tp3_hit, bars_held,
                       realized_ideal_gross_pnl, total_commission_usd,
                       total_slippage_usd, weighted_exit_price_sum,
                       closed_quantity_sum, signal_score, mtf_alignment_level,
                       entry_regime_1h, entry_bar_open_ms, entered_via_limit
                FROM paper_positions
                ORDER BY entry_time_ms ASC
                """
            ).fetchall()

        return [
            PaperPositionRecord(
                asset=r[0],
                symbol=r[1],
                asset_class=r[2],
                direction=SignalDirection(r[3]),
                entry_time_utc=ms_to_utc(int(r[4])),
                last_bar_open_ms=int(r[5]),
                ideal_entry_price=float(r[6]),
                entry_price=float(r[7]),
                initial_stop_loss=float(r[8]),
                current_stop_loss=float(r[9]),
                tp1=float(r[10]),
                tp2=float(r[11]),
                tp3=float(r[12]),
                initial_quantity=float(r[13]),
                remaining_quantity=float(r[14]),
                leverage=int(r[15]),
                initial_margin_usd=float(r[16]),
                planned_risk_usd=float(r[17]),
                last_mark_price=float(r[18]),
                tp1_hit=bool(r[19]),
                tp2_hit=bool(r[20]),
                tp3_hit=bool(r[21]),
                bars_held=int(r[22]),
                realized_ideal_gross_pnl=float(r[23]),
                total_commission_usd=float(r[24]),
                total_slippage_usd=float(r[25]),
                weighted_exit_price_sum=float(r[26]),
                closed_quantity_sum=float(r[27]),
                signal_score=float(r[28]),
                mtf_alignment_level=str(r[29]),
                entry_regime_1h=str(r[30]),
                entry_bar_open_ms=int(r[31]),
                entered_via_limit=bool(r[32]),
            )
            for r in rows
        ]

    def insert_closed_trade(
        self,
        pos: PaperPositionRecord,
        exit_time_utc: datetime,
        avg_exit_price: float,
        net_pnl_usd: float,
        r_multiple: float,
        exit_reason: str,
    ) -> PaperClosedTradeRecord:
        with self._connection() as conn:
            cur = conn.execute(
                """
                INSERT INTO paper_trades (
                    asset, symbol, direction, entry_time_ms, exit_time_ms,
                    entry_price, avg_exit_price, initial_stop_loss, quantity,
                    leverage, planned_risk_usd, gross_pnl_usd, commission_usd,
                    slippage_usd, net_pnl_usd, r_multiple, exit_reason,
                    bars_held, signal_score
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    pos.asset.upper(),
                    pos.symbol.upper(),
                    pos.direction.value,
                    utc_to_ms(pos.entry_time_utc),
                    utc_to_ms(exit_time_utc),
                    pos.entry_price,
                    avg_exit_price,
                    pos.initial_stop_loss,
                    pos.initial_quantity,
                    pos.leverage,
                    pos.planned_risk_usd,
                    pos.realized_ideal_gross_pnl,
                    pos.total_commission_usd,
                    pos.total_slippage_usd,
                    net_pnl_usd,
                    r_multiple,
                    exit_reason,
                    pos.bars_held,
                    pos.signal_score,
                ),
            )
            trade_id = int(cur.lastrowid or 0)

        return PaperClosedTradeRecord(
            trade_id=trade_id,
            asset=pos.asset.upper(),
            symbol=pos.symbol.upper(),
            direction=pos.direction,
            entry_time_utc=pos.entry_time_utc,
            exit_time_utc=exit_time_utc,
            entry_price=pos.entry_price,
            avg_exit_price=avg_exit_price,
            initial_stop_loss=pos.initial_stop_loss,
            quantity=pos.initial_quantity,
            leverage=pos.leverage,
            planned_risk_usd=pos.planned_risk_usd,
            gross_pnl_usd=pos.realized_ideal_gross_pnl,
            commission_usd=pos.total_commission_usd,
            slippage_usd=pos.total_slippage_usd,
            net_pnl_usd=net_pnl_usd,
            r_multiple=r_multiple,
            exit_reason=exit_reason,
            bars_held=pos.bars_held,
            signal_score=pos.signal_score,
        )

    def get_closed_trades(self) -> list[PaperClosedTradeRecord]:
        with self._connection() as conn:
            rows = conn.execute(
                """
                SELECT trade_id, asset, symbol, direction, entry_time_ms, exit_time_ms,
                       entry_price, avg_exit_price, initial_stop_loss, quantity,
                       leverage, planned_risk_usd, gross_pnl_usd, commission_usd,
                       slippage_usd, net_pnl_usd, r_multiple, exit_reason,
                       bars_held, signal_score
                FROM paper_trades
                ORDER BY exit_time_ms ASC
                """
            ).fetchall()

        return [
            PaperClosedTradeRecord(
                trade_id=int(r[0]),
                asset=r[1],
                symbol=r[2],
                direction=SignalDirection(r[3]),
                entry_time_utc=ms_to_utc(int(r[4])),
                exit_time_utc=ms_to_utc(int(r[5])),
                entry_price=float(r[6]),
                avg_exit_price=float(r[7]),
                initial_stop_loss=float(r[8]),
                quantity=float(r[9]),
                leverage=int(r[10]),
                planned_risk_usd=float(r[11]),
                gross_pnl_usd=float(r[12]),
                commission_usd=float(r[13]),
                slippage_usd=float(r[14]),
                net_pnl_usd=float(r[15]),
                r_multiple=float(r[16]),
                exit_reason=str(r[17]),
                bars_held=int(r[18]),
                signal_score=float(r[19]),
            )
            for r in rows
        ]