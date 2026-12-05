#!/usr/bin/env python3
"""Seat prices you enter, and the API-equivalent value of each subscription.

When the plan is detected from local data (plan_detection), the default is
the shipped list price for that plan (plan_prices.json, from the provider's
own pricing page), in the account's billing currency or, if that isn't known,
the pricing-region currency (UK/GBP or US/USD). A published GBP row is used
when there is one; otherwise the USD row is used and labelled as a fallback. A price you enter overrides it and is stored per account
in seat-prices.json in the data directory (never in the repo). An account
whose plan is unknown, or whose plan has no public price, shows "set seat
price".

The API-equivalent figure is ccusage's own cost for that account's sessions
(LiteLLM list prices, in US dollars), month to date, with each
session split across the days it ran. It is not converted: when the seat is billed in
another currency we show both amounts side by side rather than inventing an
exchange rate.
"""
import datetime
import json
import os
import re

import data_dir
import plan_history
import plan_prices

PATH = data_dir.path("seat-prices.json")
_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:@|+\-]{0,120}$")
_CURRENCY_RE = re.compile(r"^[A-Z]{3}$")
MAX_AMOUNT = 100000


def load(path=None):
    path = path or PATH
    try:
        with open(path) as f:
            raw = json.load(f)
    except (OSError, ValueError):
        return {}
    if not isinstance(raw, dict):
        return {}
    out = {}
    for key, value in raw.items():
        try:
            out[key] = _clean_entry(value)
        except ValueError:
            continue
    return out


def save(prices, path=None):
    path = path or PATH
    tmp = path + ".tmp"
    with open(tmp, "w") as f:
        json.dump(prices, f, indent=2, sort_keys=True)
    os.replace(tmp, path)


def _clean_entry(value):
    if not isinstance(value, dict):
        raise ValueError("seat price must be an object")
    amount = value.get("amount")
    if isinstance(amount, bool) or not isinstance(amount, (int, float)):
        raise ValueError("amount must be a number")
    amount = float(amount)
    if not (0 < amount <= MAX_AMOUNT):
        raise ValueError("amount must be more than 0 and at most %d" % MAX_AMOUNT)
    currency = value.get("currency")
    if not isinstance(currency, str) or not _CURRENCY_RE.match(currency.strip().upper()):
        raise ValueError("currency must be a three-letter code such as GBP or USD")
    return {"amount": round(amount, 2), "currency": currency.strip().upper(), "period": "month"}


def validate_body(body, billing_currency=None):
    """{accountUuid, amount|null, currency} -> (accountUuid, entry or None).

    amount null removes the price. When the account's billing currency is
    known, the price must be in it."""
    if not isinstance(body, dict):
        raise ValueError("JSON object required")
    account = body.get("accountUuid")
    if not isinstance(account, str) or not _ID_RE.match(account.strip()):
        raise ValueError("accountUuid is required and must be a short id")
    account = account.strip()
    if body.get("amount") is None:
        return account, None
    entry = _clean_entry({"amount": body.get("amount"),
                          "currency": body.get("currency") or billing_currency})
    if billing_currency and entry["currency"] != billing_currency.upper():
        raise ValueError("this account is billed in %s, so the seat price must be in %s"
                         % (billing_currency.upper(), billing_currency.upper()))
    return account, entry


def billing_currencies(max_usage):
    """accountUuid -> billing currency, from each account's own usage-credit
    reading (Claude reports the currency with its credit figures)."""
    out = {}
    for mu in max_usage or []:
        cur = ((mu or {}).get("usageCredits") or {}).get("currency")
        if mu.get("accountUuid") and isinstance(cur, str) and _CURRENCY_RE.match(cur.upper()):
            out[mu["accountUuid"]] = cur.upper()
    return out


def _effective_seat(user_price, default_row):
    """Your price wins; otherwise the shipped list price for the detected plan."""
    if user_price:
        return dict(user_price, source="user")
    if default_row:
        return {"amount": float(default_row["perMonth"]), "currency": default_row["currency"],
                "period": "month", "source": "default"}
    return None


def _list_price(default_row, plan_id, table):
    rows = plan_prices.rows_for(plan_id, table) if plan_id else []
    return {
        "default": default_row,
        "rows": rows,
        "contactSales": bool(rows) and all(r.get("contactSales") or r.get("perMonth") is None for r in rows),
    }


def _value_entry(key, label, provider, api, sessions, month_start, today_s, billing_currency,
                 user_price, detection, table, region_currency=None, fraction=1.0, credits=None,
                 segments=None, days_in_month=None):
    plan_id = (detection or {}).get("planId")
    preferred = billing_currency or region_currency
    default_row = plan_prices.default_for(plan_id, preferred, table)
    usd_row = plan_prices.default_for(plan_id, "USD", table)
    seat = _effective_seat(user_price, default_row)
    entry = {
        "accountUuid": key,
        "key": key,
        "provider": provider,
        "label": label,
        "monthStart": month_start,
        "through": today_s,
        "apiEquivalentUsd": round(api, 2),
        "sessions": sessions,
        "billingCurrency": billing_currency,
        "plan": detection,
        "listPrice": _list_price(default_row, plan_id, table),
        "userSeat": user_price,
        "seat": seat,
        "multiple": None,
        "periodFraction": round(fraction, 4),
        "seatForPeriod": round(seat["amount"] * fraction, 2) if seat and seat.get("amount") else None,
        "credits": credits,
        "usdList": None,
        "multipleUsdList": None,
    }
    if seat and seat.get("currency") == "USD" and seat.get("amount"):
        entry["multiple"] = round(api / (seat["amount"] * fraction), 1)
    # The seat may be billed in pounds while usage value is in US dollars. We
    # never convert; when the provider publishes a US dollar list price for
    # the same plan, the ratio against that is given separately and labelled.
    if usd_row and usd_row.get("perMonth"):
        entry["usdList"] = {"amount": float(usd_row["perMonth"]), "currency": "USD"}
        entry["multipleUsdList"] = round(api / (float(usd_row["perMonth"]) * fraction), 1)
    entry["currency"] = billing_currency or (seat or {}).get("currency")
    if segments and not user_price:
        _apply_segments(entry, segments, api, preferred, table, days_in_month)
    return entry


def _apply_segments(entry, segments, api, preferred, table, days_in_month):
    """The plan changed inside the period: price each stretch at its own
    tier's list price. A price you entered is one amount for the seat, so it
    is never split. If any stretch has no list price, or they are billed in
    different currencies, the period stays priced at the current plan."""
    rows = [plan_prices.default_for(s["planId"], preferred, table) for s in segments]
    if not all(r and r.get("perMonth") for r in rows) or len({r["currency"] for r in rows}) != 1:
        return
    amount = sum(float(r["perMonth"]) * s["days"] for r, s in zip(rows, segments)) / days_in_month
    entry["planSegments"] = [dict(s, amount=float(r["perMonth"]), currency=r["currency"])
                             for r, s in zip(rows, segments)]
    entry["seatForPeriod"] = round(amount, 2)
    if rows[0]["currency"] == "USD" and amount:
        entry["multiple"] = round(api / amount, 1)
    usd = [plan_prices.default_for(s["planId"], "USD", table) for s in segments]
    if all(r and r.get("perMonth") for r in usd):
        usd_amount = sum(float(r["perMonth"]) * s["days"] for r, s in zip(usd, segments)) / days_in_month
        if usd_amount:
            entry["multipleUsdList"] = round(api / usd_amount, 1)


def _credits_used(mu):
    c = (mu or {}).get("usageCredits") or {}
    if c.get("usedMinor") is None:
        return None
    scale = 10 ** int(c.get("exponent") or 2)
    return {"used": round(float(c["usedMinor"]) / scale, 2),
            "limit": round(float(c["limitMinor"]) / scale, 2) if c.get("limitMinor") is not None else None,
            "currency": c.get("currency"), "kind": "current reading"}


def period_fraction(start, end):
    """Share of a monthly seat that a period covers: 1.0 for a calendar
    month to date, otherwise days / days in the start date's month."""
    import calendar
    if start.day == 1 and end.month == start.month and end.year == start.year:
        return 1.0
    days = (end - start).days + 1
    return days / calendar.monthrange(start.year, start.month)[1]


def _period_days(start, end, fraction):
    """The days a seat is spread over: the whole calendar month when the
    period is a month to date (the seat is a full month's price), else the
    days of the period."""
    import calendar
    if fraction == 1.0 and start.day == 1:
        n = calendar.monthrange(start.year, start.month)[1]
        return [start + datetime.timedelta(days=i) for i in range(n)]
    return [start + datetime.timedelta(days=i) for i in range((end - start).days + 1)]


def plan_segments(key, days, detection, history, override, live_today, table):
    """Consecutive stretches of `days` on the same plan, as [{"planId",
    "planLabel", "from", "to", "days"}], or None when the plan is the same
    throughout (or unknown for some day), so callers keep the single-plan
    path exactly as it was."""
    segs = []
    for d in days:
        at = plan_history.plan_at(key, d, detection=detection, history=history, override=override,
                                  today=live_today, table=table)
        if not at or not at.get("planId"):
            return None
        if segs and segs[-1]["planId"] == at["planId"]:
            segs[-1]["to"] = d.isoformat()
            segs[-1]["days"] += 1
        else:
            segs.append({"planId": at["planId"], "planLabel": at.get("planLabel"),
                         "from": d.isoformat(), "to": d.isoformat(), "days": 1})
    return segs if len(segs) > 1 else None


def team_value(max_usage, account_sessions, prices, today=None, detections=None,
               daily=None, table=None, region_currency=None, start=None, end=None,
               plan_history_data=None, plan_overrides=None):
    """One entry per subscription account: each Claude account with a plan
    reading, plus every other tool plan detection knows about (Codex, Grok,
    OpenCode, other ccusage sources). Month to date. Claude accounts are
    attributed per day, each session split across the days it ran; other tools use ccusage's daily
    per-agent cost (one account each)."""
    today = today or datetime.date.today()
    explicit_period = start is not None or end is not None
    start = start or today.replace(day=1)
    end = end or today
    fraction = period_fraction(start, end)
    month_start = start.isoformat()
    today_s = end.isoformat()
    currencies = billing_currencies(max_usage)
    table = table if table is not None else plan_prices.load()
    det = {d.get("key"): d for d in (detections or [])}
    # Live detection describes today, so for a past week it must not stand in
    # for that week's last day; use the real date then.
    live_today = datetime.date.today() if explicit_period else today
    period_days = _period_days(start, end, fraction)
    import calendar
    dim = calendar.monthrange(start.year, start.month)[1]

    def segs_for(key):
        if not plan_history_data and not (plan_overrides or {}).get(key):
            return None
        return plan_segments(key, period_days, det.get(key), plan_history_data, (plan_overrides or {}).get(key),
                             live_today, table)

    out = []
    for mu in max_usage or []:
        uuid = (mu or {}).get("accountUuid")
        if not uuid:
            continue
        api = 0.0
        sessions = 0
        for s in account_sessions or []:
            if s.get("accountUuid") != uuid:
                continue
            period = (s.get("period") or "")[:10]
            if month_start <= period <= today_s:
                api += float(s.get("totalCost") or 0.0)
                sessions += 1 if s.get("sessions") is None else s["sessions"]
        out.append(_value_entry(uuid, mu.get("label"), "claude", api, sessions, month_start, today_s,
                                currencies.get(uuid), (prices or {}).get(uuid), det.get(uuid), table,
                                region_currency=region_currency, fraction=fraction,
                                credits=_credits_used(mu), segments=segs_for(uuid), days_in_month=dim))
    for d in detections or []:
        if d.get("provider") == "claude":
            continue
        key = d.get("key")
        api = 0.0
        days = 0
        for row in daily or []:
            period = (row.get("period") or row.get("date") or "")[:10]
            if not (month_start <= period <= today_s):
                continue
            for a in row.get("agents") or []:
                if a.get("agent") == key and float(a.get("totalCost") or 0) > 0:
                    api += float(a.get("totalCost") or 0.0)
                    days += 1
        entry = _value_entry(key, d.get("label"), d.get("provider"), api, None, month_start, today_s,
                             d.get("billingCurrency"), (prices or {}).get(key), d, table,
                             region_currency=region_currency, fraction=fraction,
                             segments=segs_for(key), days_in_month=dim)
        entry["activeDays"] = days
        out.append(entry)
    return out
