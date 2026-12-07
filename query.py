#!/usr/bin/env python3
"""Answer any usage or cost question from the /api/usage payload.

One flat table of facts (day x tool x account x project x model, plus the
payer and how the spend counts), then group-by, filters, date ranges and
period comparisons over it. Read-only: nothing here writes a file.

No figure is worked out a second way. Costs and tokens are ccusage's (the
same daily rows and per-account session rows the dashboard uses); real,
covered and not-known use digest.source_status, the rule the weekly report
uses, applied week by week; OpenCode is split by backend with
opencode_backends; seat fees come from seat_prices.team_value.

What the data can and cannot say:
  * cost is the API-equivalent value at list prices, in US dollars, not
    what you were charged; "real" is the part not covered by a plan.
  * tokens are input + output, cache reads and writes excluded (both are
    reported separately).
  * account is known for Claude Code (each signed-in account) and for
    OpenCode (each backend); other tools are one account each.
  * project is known only for Claude Code (the session's folder).

Stdlib only, Python 3.9 compatible.
"""
import calendar
import datetime

import client_names
import digest
import insights
import opencode_backends
import payers as payers_mod
import plan_history
import seat_prices

DIMENSIONS = ("day", "week", "month", "tool", "provider", "account", "project", "model", "payer", "status")
FILTERS = ("tool", "provider", "account", "project", "model", "payer", "status")
METRICS = ("cost", "tokens", "input", "output", "cacheWrite", "cacheRead", "real", "covered", "unknown")
PRESETS = ("today", "yesterday", "this_week", "last_week", "this_month", "last_month",
           "last_7_days", "last_30_days", "this_year", "all")
NO_PROJECT = "n/a (not recorded by this tool)"
TOOL_LABELS = {"claude": "Claude Code", "codex": "Codex", "grok-cli": "Grok CLI", "grok": "Grok CLI",
               "opencode": "OpenCode", "grok-bot": "Grok Bot", "antigravity": "Antigravity"}


def tool_label(tool):
    """Display name for a tool id: the query's own wording first, then the shared
    map the dashboard and menu bar app use, then the id itself."""
    return TOOL_LABELS.get(tool) or client_names.NAMES.get(tool) or tool


CAVEATS = [
    "cost is the API-equivalent value at list prices (USD), not what was charged",
    "real = not covered by a plan; covered = inside a plan; unknown = can't tell (no plan readings, or a limit was hit)",
    "real/covered/unknown follow the weekly report's rules, evaluated week by week",
    "tokens = input + output, cache excluded",
    "account: per signed-in account for Claude Code, per backend for OpenCode, one per tool otherwise",
    "project is recorded only by Claude Code",
    "payer follows the Settings rule: the account's own setting, then the pay-as-you-go choice (API-key usage), then plan data (Team/Enterprise seat = work, Pro/Max = personal), else unlabelled; payerRule says which",
]


# --- dates -----------------------------------------------------------------

def _date(value, name):
    if isinstance(value, datetime.date):
        return value
    try:
        return datetime.date.fromisoformat(str(value)[:10])
    except ValueError:
        raise ValueError("%s must be a date like 2026-12-01" % name)


def _month_start(d):
    return d.replace(day=1)


def _month_end(d):
    return d.replace(day=calendar.monthrange(d.year, d.month)[1])


def _add_months(d, n):
    y, m = divmod(d.month - 1 + n, 12)
    y, m = d.year + y, m + 1
    return d.replace(year=y, month=m, day=min(d.day, calendar.monthrange(y, m)[1]))


def earliest_day(payload):
    days = [str(d.get("period"))[:10] for d in payload.get("daily") or [] if d.get("period")]
    return min(days) if days else None


def resolve_range(period=None, start=None, end=None, today=None, payload=None):
    """(start, end) dates, inclusive. An explicit start/end wins; otherwise a
    preset; default this_month. A missing end is today."""
    today = today or datetime.date.today()
    if start or end:
        s = _date(start, "start") if start else None
        e = _date(end, "end") if end else today
        if s is None:
            s = _month_start(e)
        if s > e:
            raise ValueError("start is after end")
        return s, e
    p = period or "this_month"
    monday = today - datetime.timedelta(days=today.weekday())
    if p == "today":
        return today, today
    if p == "yesterday":
        y = today - datetime.timedelta(days=1)
        return y, y
    if p == "this_week":
        return monday, today
    if p == "last_week":
        return monday - datetime.timedelta(days=7), monday - datetime.timedelta(days=1)
    if p == "this_month":
        return _month_start(today), today
    if p == "last_month":
        last = _month_start(today) - datetime.timedelta(days=1)
        return _month_start(last), last
    if p == "last_7_days":
        return today - datetime.timedelta(days=6), today
    if p == "last_30_days":
        return today - datetime.timedelta(days=29), today
    if p == "this_year":
        return today.replace(month=1, day=1), today
    if p == "all":
        first = earliest_day(payload or {})
        return (_date(first, "start") if first else today), today
    raise ValueError("period must be one of " + ", ".join(PRESETS))


def previous_range(start, end, mode="like_for_like"):
    """The period to compare against.

    A range that starts on the 1st compares with the month(s) just before.
    Whole months compare with whole months. A month to date compares with the
    same days of the month before ("like_for_like", the default), or with
    the whole month before ("full_previous"). Any other range compares with
    the same number of days just before it."""
    if mode not in ("like_for_like", "full_previous"):
        raise ValueError("compare_mode must be like_for_like or full_previous")
    if start.day == 1:
        months = (end.year - start.year) * 12 + end.month - start.month
        pstart = _add_months(start, -(months + 1))
        if end == _month_end(end) or mode == "full_previous":
            return pstart, _month_end(_add_months(pstart, months))
        pend = min(pstart + datetime.timedelta(days=(end - start).days), start - datetime.timedelta(days=1))
        return pstart, pend
    days = (end - start).days + 1
    return start - datetime.timedelta(days=days), start - datetime.timedelta(days=1)


def week_segments(start, end):
    """Monday-to-Sunday stretches of [start, end], clipped to it."""
    out = []
    s = start
    while s <= end:
        e = min(end, s + datetime.timedelta(days=6 - s.weekday()))
        out.append((s, e))
        s = e + datetime.timedelta(days=1)
    return out


def month_segments(start, end):
    out = []
    s = start
    while s <= end:
        e = min(end, _month_end(s))
        out.append((s, e))
        s = e + datetime.timedelta(days=1)
    return out


# --- facts -----------------------------------------------------------------

STATUS_OF = {"covered": "covered", "real": "real", "no-readings": "unknown", "hit-limit": "unknown"}


def _statuses(payload, start, end, tz, allowance):
    """{day iso: {source id: status}} for each week stretch of the range."""
    sources = payload.get("sources") or []
    has_grok_cli = any(s.get("kind") == "local-live" for s in sources)
    plan_known = digest._grok_plan_known(payload)
    out = {}
    for s0, s1 in week_segments(start, end):
        try:
            peaks = {r["key"]: r["peakPct"] for r in digest.plan_peaks(payload, s0, s1, tz, allowance)}
        except Exception:
            peaks = {}
        st = {}
        for s in sources:
            status, _peak = digest.source_status(s, payload, peaks, plan_known, has_grok_cli)
            st[s.get("id")] = status
        d = s0
        while d <= s1:
            out[d.isoformat()] = st
            d += datetime.timedelta(days=1)
    return out


def _tokens(mb):
    return {"input": int(mb.get("inputTokens") or 0), "output": int(mb.get("outputTokens") or 0),
            "cacheWrite": int(mb.get("cacheCreationTokens") or 0), "cacheRead": int(mb.get("cacheReadTokens") or 0)}


def _iso_week(day):
    d = datetime.date.fromisoformat(day)
    return (d - datetime.timedelta(days=d.weekday())).isoformat()


def build_facts(payload, start, end, tz=None, allowance=None, payer_map=None):
    """Flat rows for every day in [start, end]: one per day, tool, account,
    project and model, with cost, the four token kinds, payer and status."""
    tz = tz or datetime.datetime.now().astimezone().tzinfo
    payer_map = payers_mod.rules(payer_map, payload)
    lo, hi = start.isoformat(), end.isoformat()
    sources = payload.get("sources") or []
    by_id = {s.get("id"): s for s in sources}
    grok_tool = "grok-cli" if "grok-cli" in by_id else "grok"
    agent_provider = payload.get("agentProvider") or {}
    statuses = _statuses(payload, start, end, tz, allowance)
    ob = payload.get("opencodeBackends") or {}
    ob_providers = ob.get("providers") or {}
    ob_shares = ob.get("daily") or {}
    facts = []

    def add(day, tool, account, label, provider, project, model, cost, tok, status, aliases=()):
        payer, rule = payer_map.explain([account, tool] + list(aliases))
        facts.append({
            "day": day, "week": _iso_week(day), "month": day[:7],
            "tool": tool, "account": account, "accountLabel": label, "provider": provider or "unknown",
            "project": project, "model": model or "unknown",
            "payer": payer, "payerRule": rule,
            "status": status, "cost": cost, **tok,
        })

    sessions_by_day = {}
    for r in payload.get("accountSessions") or []:
        if (r.get("agent") or "claude") != "claude":
            continue
        day = str(r.get("period") or "")[:10]
        if lo <= day <= hi:
            sessions_by_day.setdefault(day, []).append(r)

    for d in payload.get("daily") or []:
        day = str(d.get("period") or "")[:10]
        if not (lo <= day <= hi):
            continue
        st = statuses.get(day) or {}
        claude_daily = {}
        for sub in d.get("agents") or []:
            agent = sub.get("agent") or "unknown"
            if agent == "claude":
                for mb in sub.get("modelBreakdowns") or []:
                    m = claude_daily.setdefault(mb.get("modelName") or "unknown", {"cost": 0.0, "input": 0, "output": 0, "cacheWrite": 0, "cacheRead": 0})
                    m["cost"] += float(mb.get("cost") or 0.0)
                    for k, v in _tokens(mb).items():
                        m[k] += v
                continue
            if agent == "opencode" and ob.get("found"):
                for mb in sub.get("modelBreakdowns") or []:
                    model = mb.get("modelName")
                    split = (ob_shares.get(day) or {}).get(model) or {None: 1.0}
                    for pid, share in split.items():
                        info = ob_providers.get(pid) or {}
                        flag = info.get("realSpend") if pid else None
                        status = "real" if flag is True else "covered" if flag is False else "unknown"
                        tok = {k: v * share for k, v in _tokens(mb).items()}
                        add(day, "opencode", "opencode:" + (pid or "unknown"),
                            "OpenCode: " + (info.get("label") or pid or "backend not known"),
                            pid or "unknown", NO_PROJECT, model, float(mb.get("cost") or 0.0) * share, tok, status)
                continue
            tool = grok_tool if agent == "grok" else agent
            src = by_id.get(tool) or {}
            raw = st.get(tool)
            if raw in (None, "skip", "split"):
                status = "unknown"
            else:
                status = STATUS_OF.get(raw, "unknown")
            provider = src.get("provider") or agent_provider.get(agent) or ("xai" if agent == "grok" else None)
            aliases = ("grok",) if tool == "grok-cli" else ()
            label = TOOL_LABELS.get(tool) or client_names.NAMES.get(tool) or src.get("label") or tool
            mbs = sub.get("modelBreakdowns") or []
            if not mbs and sub.get("totalCost"):
                mbs = [{"modelName": "unknown", "cost": sub.get("totalCost")}]
            for mb in mbs:
                add(day, tool, tool, label, provider, NO_PROJECT, mb.get("modelName"),
                    float(mb.get("cost") or 0.0), _tokens(mb), status, aliases)

        # Claude Code: per account and project from the session rows, fitted
        # to the session's cost; whatever ccusage's daily figure has beyond
        # them stays visible as unattributed.
        attributed = {}
        for r in sessions_by_day.get(day, []):
            acct = r.get("accountUuid") or "unknown-session"
            raw = st.get(acct)
            status = STATUS_OF.get(raw, "unknown") if raw not in (None, "skip", "split") else "unknown"
            mbs = r.get("modelBreakdowns") or []
            total = float(r.get("totalCost") or 0.0)
            mb_cost = sum(float(mb.get("cost") or 0.0) for mb in mbs)
            if not mbs:
                mbs = [{"modelName": "unknown", "cost": total}]
                mb_cost = total
            scale = (total / mb_cost) if mb_cost > 0 else 0.0
            for mb in mbs:
                model = mb.get("modelName") or "unknown"
                cost = float(mb.get("cost") or 0.0) * scale if mb_cost > 0 else total / len(mbs)
                tok = _tokens(mb)
                a = attributed.setdefault(model, {"cost": 0.0, "input": 0, "output": 0, "cacheWrite": 0, "cacheRead": 0})
                a["cost"] += cost
                for k, v in tok.items():
                    a[k] += v
                add(day, "claude", acct, r.get("label") or acct, "anthropic",
                    r.get("project") or "Unattributed (no cwd recorded)", model, cost, tok, status)
        # Like the weekly report, ccusage's daily Claude figure beyond what
        # the session rows attribute is counted as not known.
        rest = {k: sum(m[k] for m in claude_daily.values()) - sum(x[k] for x in attributed.values())
                for k in ("cost", "input", "output", "cacheWrite", "cacheRead")}
        if rest["cost"] > 0.005 or rest["input"] > 0 or rest["output"] > 0:
            tok = {k: max(0, rest[k]) for k in ("input", "output", "cacheWrite", "cacheRead")}
            add(day, "claude", "unattributed", "Claude Code (not matched to an account)", "anthropic",
                "Unattributed (no cwd recorded)", "unknown", max(0.0, rest["cost"]), tok, "unknown")
    return facts


# --- aggregation -----------------------------------------------------------

def _empty_metrics():
    return dict.fromkeys(METRICS, 0.0)


def _add(into, f):
    into["cost"] += f["cost"]
    for k in ("input", "output", "cacheWrite", "cacheRead"):
        into[k] += f[k]
    into["tokens"] += f["input"] + f["output"]
    into[f["status"]] += f["cost"]


def _round(m):
    out = {}
    for k, v in m.items():
        out[k] = round(v, 2) if k in ("cost", "real", "covered", "unknown") else int(round(v))
    return out


def _match(f, filters):
    for k, want in (filters or {}).items():
        if want in (None, "", []):
            continue
        wants = want if isinstance(want, list) else [want]
        have = [str(f.get(k))]
        if k == "account":
            have.append(str(f.get("accountLabel")))
        if not any(str(w).lower() in (h.lower() for h in have) for w in wants):
            return False
    return True


def aggregate(facts, group_by=None, filters=None):
    """(totals, {group tuple: metrics}, {group tuple: account label})."""
    group_by = list(group_by or [])
    totals = _empty_metrics()
    groups = {}
    labels = {}
    for f in facts:
        if not _match(f, filters):
            continue
        _add(totals, f)
        key = tuple(f[g] for g in group_by)
        _add(groups.setdefault(key, _empty_metrics()), f)
        if "account" in group_by:
            labels[key] = f.get("accountLabel")
    return totals, groups, labels


def _delta(cur, prev):
    out = {}
    for k in ("cost", "tokens", "real", "covered", "unknown"):
        c, p = cur.get(k) or 0, prev.get(k) or 0
        out[k] = {"change": round(c - p, 2) if isinstance(c, float) else c - p,
                  "pct": insights.pct_change(c, p)}
    return out


def _validate(group_by, filters, sort):
    for g in group_by or []:
        if g not in DIMENSIONS:
            raise ValueError("group_by %r is not one of %s" % (g, ", ".join(DIMENSIONS)))
    for k in (filters or {}):
        if k not in FILTERS:
            raise ValueError("filter %r is not one of %s" % (k, ", ".join(FILTERS)))
    if sort not in METRICS + ("key",):
        raise ValueError("sort must be key or one of " + ", ".join(METRICS))


def run_query(payload, period=None, start=None, end=None, group_by=None, filters=None,
              compare=False, compare_start=None, compare_end=None, compare_mode="like_for_like",
              sort="cost", limit=50,
              include_seats=False, today=None, tz=None, allowance=None, payer_map=None):
    group_by = list(group_by or [])
    _validate(group_by, filters, sort)
    payer_map = payers_mod.rules(payer_map, payload)
    s, e = resolve_range(period, start, end, today=today, payload=payload)
    facts = build_facts(payload, s, e, tz=tz, allowance=allowance, payer_map=payer_map)
    totals, groups, labels = aggregate(facts, group_by, filters)
    prev_groups = {}
    result = {
        "range": {"start": s.isoformat(), "end": e.isoformat(), "days": (e - s).days + 1},
        "groupBy": group_by, "filters": filters or {},
        "totals": _round(totals),
    }
    if compare or compare_start or compare_end:
        if compare_start or compare_end:
            ps, pe = resolve_range(None, compare_start, compare_end, today=today)
        else:
            ps, pe = previous_range(s, e, compare_mode)
        pfacts = build_facts(payload, ps, pe, tz=tz, allowance=allowance, payer_map=payer_map)
        ptotals, prev_groups, plabels = aggregate(pfacts, group_by, filters)
        labels = dict(list(plabels.items()) + list(labels.items()))
        first = earliest_day(payload)
        result["previous"] = {"range": {"start": ps.isoformat(), "end": pe.isoformat(), "days": (pe - ps).days + 1},
                              "mode": "explicit" if (compare_start or compare_end) else compare_mode,
                              "totals": _round(ptotals),
                              "complete": bool(first) and first <= ps.isoformat()}
        result["delta"] = _delta(result["totals"], result["previous"]["totals"])
    keys = set(groups) | set(prev_groups)
    rows = []
    for key in keys:
        row = {g: v for g, v in zip(group_by, key)}
        if "account" in group_by:
            row["accountLabel"] = labels.get(key)
        if "tool" in group_by:
            row["toolLabel"] = tool_label(row["tool"])
        cur = _round(groups.get(key) or _empty_metrics())
        row.update(cur)
        if "previous" in result:
            prev = _round(prev_groups.get(key) or _empty_metrics())
            row["previous"] = prev
            row["delta"] = _delta(cur, prev)
        if not any(row.get(k) for k in METRICS) and not any((row.get("previous") or {}).get(k) for k in METRICS):
            continue
        rows.append(row)
    if sort == "key":
        rows.sort(key=lambda r: tuple(str(r.get(g)) for g in group_by))
    else:
        rows.sort(key=lambda r: (-(r.get(sort) or 0), tuple(str(r.get(g)) for g in group_by)))
    limit = max(1, min(int(limit or 50), 1000))
    result["rowCount"] = len(rows)
    result["truncated"] = len(rows) > limit
    result["rows"] = rows[:limit]
    if include_seats:
        result["seats"] = seats(payload, s, e, today=today, payer_map=payer_map)
    result["notes"] = list(CAVEATS)
    return result


# --- seats and plans -------------------------------------------------------

def seats(payload, start, end, today=None, payer_map=None):
    """Seat fees for the range, from seat_prices.team_value month by month
    (a month to date counts as the whole month's seat, as on the dashboard).
    Amounts stay in each seat's own currency; nothing is converted."""
    today = today or datetime.date.today()
    payer_map = payers_mod.rules(payer_map, payload)
    per = {}
    for m0, m1 in month_segments(start, min(end, today)):
        try:
            rows = seat_prices.team_value(
                payload.get("maxUsage"), payload.get("accountSessions"), payload.get("seatPrices") or {},
                today=m1, detections=payload.get("planDetection"), daily=payload.get("daily"),
                table=payload.get("planPrices"), region_currency=(payload.get("pricingRegion") or {}).get("currency"),
                start=m0, end=m1, plan_history_data=payload.get("planHistory"), plan_overrides=payload.get("plans"))
        except Exception:
            rows = []
        for r in rows:
            key = r.get("key")
            e = per.setdefault(key, {"key": key, "label": r.get("label"), "provider": r.get("provider"),
                                     "plan": (r.get("plan") or {}).get("planLabel"),
                                     "currency": r.get("currency"), "seatForPeriod": None,
                                     "seatSource": (r.get("seat") or {}).get("source"),
                                     "apiEquivalentUsd": 0.0, "months": [],
                                     "payer": payer_map.resolve([key] + (["grok-cli"] if key == "grok" else [])),
                                     "payerRule": payer_map.source([key] + (["grok-cli"] if key == "grok" else []))})
            e["apiEquivalentUsd"] = round(e["apiEquivalentUsd"] + (r.get("apiEquivalentUsd") or 0.0), 2)
            if r.get("seatForPeriod") is not None:
                e["seatForPeriod"] = round((e["seatForPeriod"] or 0.0) + r["seatForPeriod"], 2)
            e["months"].append({"start": m0.isoformat(), "end": m1.isoformat(), "seat": r.get("seatForPeriod"),
                                "plan": (r.get("plan") or {}).get("planLabel"),
                                "segments": r.get("planSegments")})
    out = sorted(per.values(), key=lambda x: -(x.get("seatForPeriod") or 0))
    by_payer = {}
    for e in out:
        if e.get("seatForPeriod") is None:
            continue
        cur = by_payer.setdefault(e["payer"], {})
        cur[e.get("currency") or "?"] = round(cur.get(e.get("currency") or "?", 0.0) + e["seatForPeriod"], 2)
    return {"rows": out, "byPayer": by_payer}


def plans(payload, day=None, key=None, today=None):
    """Each plan's detection, recorded history, manual override and the plan
    in force on ``day`` (plan_history.plan_at)."""
    today = today or datetime.date.today()
    day = _date(day, "date") if day else today
    det = {d.get("key"): d for d in payload.get("planDetection") or []}
    hist = payload.get("planHistory") or {}
    overrides = payload.get("plans") or {}
    keys = set(det) | set((hist.get("keys") or {})) | {k for k in overrides if not str(k).startswith("_")}
    if key:
        keys = {k for k in keys if k == key or str((det.get(k) or {}).get("label") or "").lower() == str(key).lower()}
    out = []
    for k in sorted(keys, key=str):
        d = det.get(k) or {}
        at = plan_history.plan_at(k, day, detection=d or None, history=hist,
                                  override=overrides.get(k), today=today, table=payload.get("planPrices"))
        out.append({"key": k, "label": d.get("label"), "provider": d.get("provider"),
                    "detected": {"planId": d.get("planId"), "planLabel": d.get("planLabel"),
                                 "coverage": d.get("coverage")} if d else None,
                    "history": (hist.get("keys") or {}).get(str(k)) or [],
                    "manualOverride": overrides.get(k),
                    "planOn": dict(at, date=day.isoformat()) if at else None})
    return out
