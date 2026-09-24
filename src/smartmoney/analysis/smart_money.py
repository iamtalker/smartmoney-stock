"""Smart-money calculation kept separate from KRX data retrieval."""

from __future__ import annotations

import pandas as pd


def calculate_smart_money(
    investor_values: pd.DataFrame,
    *,
    foreign: str,
    institution_ex_pension: list[str],
    pension: str,
    individual: str,
) -> pd.Series:
    """Calculate foreign + institution (excluding pension) + pension - individual.

    Investor categories and their names vary by source. The caller must pass
    the exact columns after checking the source's category definitions; missing
    columns raise an error instead of being silently treated as zero.
    """
    required = [foreign, *institution_ex_pension, pension, individual]
    missing = [column for column in required if column not in investor_values.columns]
    if missing:
        raise KeyError(f"투자자 범주 데이터가 없습니다: {', '.join(missing)}")

    return (
        investor_values[foreign]
        + investor_values[institution_ex_pension].sum(axis=1, min_count=len(institution_ex_pension))
        + investor_values[pension]
        - investor_values[individual]
    ).rename("smart_money_krw")
