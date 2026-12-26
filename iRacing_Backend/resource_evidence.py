"""Observed consumption envelopes, not probability/confidence intervals."""
import math
from statistics import median


def number(value):
    return float(value) if type(value) in (int, float) and math.isfinite(value) else None


def consumption_evidence(samples, amount, remaining=None, reserve=0., may_extend=False, *, finish_distance=None):
    values = [v for x in list(samples or [])[-5:] if (v := number(x)) is not None and v > 0]
    result = dict(basis='RECENT_OBSERVED_RANGE', observed_laps=len(values),
                  state='WAITING' if not values else 'PROVISIONAL' if len(values)<3 else 'OBSERVED',
                  consumption_range=None, reach_range=None, finish_margin_range=None,
                  additional_range=None, extra_lap_additional_range=None, verdict='UNKNOWN')
    if not values:
        return result
    low, high = min(values), max(values)
    result.update(consumption_range=[round(low,4),round(high,4)], median=round(median(values),4),
                  spread_pct=round(100*(high-low)/median(values),1))
    amount, remaining, reserve = number(amount), number(remaining), number(reserve)
    if amount is None or amount < 0:
        return result
    result['reach_range']=[round(amount/high,3),round(amount/low,3)]
    if remaining is None or remaining < 0 or reserve is None or reserve < 0:
        return result
    # No-stop range and the quantity for a real stop can have different
    # finish lines in a timed race. Keep the latter for both fill ranges.
    distance = remaining if finish_distance is None else number(finish_distance)
    if distance is None or distance < 0:
        return result
    margins=[amount-distance*high,amount-distance*low]
    result['finish_margin_range']=[round(v,3) for v in margins]
    result['additional_range']=[round(max(0.,(remaining+reserve)*v-amount),3) for v in (low,high)]
    if may_extend and remaining > 0:
        result['extra_lap_additional_range']=[round(max(0.,(remaining+reserve+1)*v-amount),3) for v in (low,high)]
    if len(values)>=3:
        result['verdict']='SHORT' if margins[1]<-1e-9 else 'SUFFICIENT_IN_OBSERVED_RANGE' if margins[0]>=-1e-9 else 'BORDERLINE'
    return result
