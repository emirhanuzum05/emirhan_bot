"""Kripto türev indikatörleri ve geleceğe bakmayan (backward) hizalama testleri."""

from __future__ import annotations

from datetime import datetime, timezone

import numpy as np
import pandas as pd
import pytest

from src.core.time_utils import utc_to_ms
from src.indicators.derivatives import (
    DERIVATIVE_FEATURE_COLUMNS,
    align_derivatives_to_ohlcv,
    calculate_funding_zscore,
    calculate_long_short_features,
    calculate_oi_change_pct,
)


def test_funding_zscore_matches_hand_calculation() -> None:
    """Funding z-skorunun sabit seride 0, sıçramada beklenen z değerini verdiğini doğrular."""
    rates = pd.Series([0.01, 0.01, 0.01, 0.04])
    z = calculate_funding_zscore(rates, window=3)

    assert pd.isna(z.iloc[0])
    assert pd.isna(z.iloc[1])
    assert z.iloc[2] == pytest.approx(0.0, abs=1e-9)
    assert z.iloc[3] == pytest.approx(np.sqrt(2.0), abs=1e-6)


def test_oi_change_and_long_short_features() -> None:
    """Open Interest % değişimi ve Long/Short z-skoru hesabını doğrular."""
    oi = pd.Series([1000.0, 1100.0, 1250.0])
    oi_chg = calculate_oi_change_pct(oi, periods=2)

    assert pd.isna(oi_chg.iloc[0])
    assert pd.isna(oi_chg.iloc[1])
    assert oi_chg.iloc[2] == pytest.approx(25.0, abs=1e-9)

    ls = pd.Series([1.0, 1.0, 1.0, 1.6])
    ls_df = calculate_long_short_features(ls, window=3)
    assert ls_df["ls_ratio_zscore"].iloc[2] == pytest.approx(0.0, abs=1e-9)
    assert ls_df["ls_ratio_zscore"].iloc[3] > 1.0


def test_align_derivatives_never_peeks_into_future() -> None:
    """Mum kapanışından 1 milisaniye SONRA gelen türev verisi ASLA o muma eşlenmemelidir."""
    # 1 saatlik mum: 07:00:00 -> 07:59:59.999 UTC
    open_ms = utc_to_ms(datetime(2026, 12, 1, 7, 0, 0, tzinfo=timezone.utc))
    close_ms = open_ms + 3600 * 1000 - 1  # 07:59:59.999

    ohlcv_df = pd.DataFrame(
        [
            {
                "open_time_ms": open_ms,
                "close_time_ms": close_ms,
                "close": 60000.0,
            }
        ]
    )

    # Funding 00:00'da (-0.001) ve 08:00'da (+0.050 - GELECEK!)
    fr_past = utc_to_ms(datetime(2026, 12, 1, 0, 0, 0, tzinfo=timezone.utc))
    fr_future = utc_to_ms(datetime(2026, 12, 1, 8, 0, 0, tzinfo=timezone.utc))
    funding_df = pd.DataFrame(
        [
            {"funding_time_ms": fr_past, "funding_rate": -0.001},
            {"funding_time_ms": fr_future, "funding_rate": 0.050},
        ]
    )

    # OI 07:00'da (1000 - GEÇMİŞ) ve 08:00'da (9999 - GELECEK!)
    oi_past = utc_to_ms(datetime(2026, 12, 1, 7, 0, 0, tzinfo=timezone.utc))
    oi_future = utc_to_ms(datetime(2026, 12, 1, 8, 0, 0, tzinfo=timezone.utc))
    deriv_df = pd.DataFrame(
        [
            {"timestamp_ms": oi_past, "open_interest": 1000.0, "long_short_ratio": 1.2},
            {"timestamp_ms": oi_future, "open_interest": 9999.0, "long_short_ratio": 3.5},
        ]
    )

    aligned = align_derivatives_to_ohlcv(
        ohlcv_df=ohlcv_df,
        funding_df=funding_df,
        derivatives_df=deriv_df,
    )

    # Kesinlikle geçmiş değerler gelmeli, 08:00 değerleri sızmamalı
    assert aligned["funding_rate"].iloc[0] == pytest.approx(-0.001)
    assert aligned["open_interest"].iloc[0] == pytest.approx(1000.0)
    assert aligned["long_short_ratio"].iloc[0] == pytest.approx(1.2)


def test_align_derivatives_graceful_degradation_for_commodities() -> None:
    """Altın/Brent gibi türev verisi olmayan varlıklarda çökmeden NaN sütunlar dönmelidir."""
    open_ms = utc_to_ms(datetime(2026, 12, 1, 7, 0, 0, tzinfo=timezone.utc))
    ohlcv_df = pd.DataFrame(
        [{"open_time_ms": open_ms, "close_time_ms": open_ms + 3599_999}]
    )

    aligned = align_derivatives_to_ohlcv(
        ohlcv_df=ohlcv_df, funding_df=None, derivatives_df=None
    )

    assert list(aligned.columns) == DERIVATIVE_FEATURE_COLUMNS
    assert aligned.isna().all().all()