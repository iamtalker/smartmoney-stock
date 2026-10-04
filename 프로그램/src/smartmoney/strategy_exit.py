"""청산 규칙(2026-10-04): 가격선 말고 '시간·손실'로 파는 방식 — 차트 전략을 공정하게 시험하려고 추가.
규칙(셋 다 선택, 같이 쓰면 가장 먼저 걸리는 것으로 판다):
- 보유일: 산 날 종가 뒤 N번째 거래일 종가에 판다.
- 손절: 종가가 산 값보다 N% 아래로 내려오면 그 날 종가에 판다.
- 추적손절: 산 뒤 최고 종가보다 N% 아래로 내려오면 그 날 종가에 판다(고점 대비).
가격선(매도선)도 함께 있으면 선에 닿는 날도 후보. 종가만 보므로 장중 손절은 반영되지 않는다(종가 기준).
"""
from __future__ import annotations

import numpy as np

RULE_KEYS = ("보유일", "손절", "추적손절")


def clean(rules: dict | None) -> dict:
    """양수인 규칙만 남긴다(빈 칸·0·음수는 뺌)."""
    out = {}
    for key in RULE_KEYS:
        try:
            value = float((rules or {}).get(key) or 0)
        except (TypeError, ValueError):
            value = 0.0
        if value > 0:
            out[key] = int(value) if key == "보유일" else value
    return out


def sale_index(values: np.ndarray, base: float, line: float | None, rules: dict | None) -> int | None:
    """values[0]이 산 날 종가일 때, 처음 팔게 되는 위치(없으면 None = 끝까지 보유). line = 매도선 가격(없으면 None/NaN)."""
    n = len(values)
    candidates: list[int] = []
    if line is not None and line == line:
        hit = np.nonzero(values >= line)[0]
        if len(hit):
            candidates.append(int(hit[0]))
    rules = rules or {}
    hold = rules.get("보유일")
    if hold and hold < n:
        candidates.append(int(hold))
    stop = rules.get("손절")
    if stop and n > 1:
        hit = np.nonzero(values[1:] <= base * (1 - stop / 100))[0]
        if len(hit):
            candidates.append(int(hit[0]) + 1)
    trail = rules.get("추적손절")
    if trail and n > 1:
        peak = np.maximum.accumulate(values)
        hit = np.nonzero(values[1:] <= peak[1:] * (1 - trail / 100))[0]
        if len(hit):
            candidates.append(int(hit[0]) + 1)
    return min(candidates) if candidates else None
