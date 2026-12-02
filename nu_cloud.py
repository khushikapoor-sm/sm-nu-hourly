#!/usr/bin/env python3
# Self-contained hourly NU report for Stable Money (cloud scheduled task version).
import sys, time, calendar, json, urllib.request, urllib.error, datetime as dt

HOST = "https://posthog.stablemoney.in"
PID  = "1"
import os as _os
KEY  = (sys.argv[1] if len(sys.argv)>1 else _os.environ.get("PH_KEY",""))

def _req(q):
    r = urllib.request.Request(HOST + f"/api/projects/{PID}/query/",
        data=json.dumps({"query":{"kind":"HogQLQuery","query":q}}).encode(), method="POST")
    r.add_header("Authorization","Bearer "+KEY)
    r.add_header("Content-Type","application/json")
    r.add_header("User-Agent","Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/125.0 Safari/537.36")
    with urllib.request.urlopen(r, timeout=120) as resp:
        return json.loads(resp.read().decode())

IST = dt.timezone(dt.timedelta(hours=5, minutes=30))  # fixed offset, no tzdata needed
PRIOR_FLOOR = "2022-01-01"
NU_EVENTS = "event IN ('SM_PAYMENT_SUCCESS','bonds_payment_success')"   # ~100% success; status filter skipped for speed
CHANNELS = ["Organic", "Google", "iOS", "Meta", "Referral", "Untagged", "Affiliates", "Influencers"]


def q(sql, tries=3):
    last = None
    for i in range(tries):
        try:
            r = _req(sql)
            if "results" not in r:
                raise RuntimeError(str(r)[:400])
            return r["results"]
        except SystemExit:
            last = RuntimeError("ph exited (HTTP error)")
            time.sleep(3 * (i + 1))
        except Exception as e:
            last = e
            time.sleep(3 * (i + 1))
    raise last


def classify(ms, plat, fti_ic):
    ms = (ms or "").strip(); msl = ms.lower()
    plat = (plat or "").lower(); fic = (fti_ic or "").strip()
    if plat == "ios" or msl in ("restricted", "apple search ads") or fic in ("restricted", "Apple Search Ads"):
        return "iOS"
    if msl == "googleadwords_int": return "Google"
    if msl == "facebook ads":      return "Meta"
    if msl == "referral":          return "Referral"
    if msl == "organic":           return "Organic"
    if msl.startswith("social_") or "youtube" in msl: return "Influencers"
    if "website" in msl:           return "Organic"
    if msl.endswith("_int") or msl == "cashkaro": return "Affiliates"
    if ms == "":
        if fic in ("Organic", "Referral", "Influencers", "Google", "Meta", "Affiliates"):
            return fic
        return "Untagged"
    return "Organic"


def delta(cur, base):
    if not base: return "—"
    return f"{(cur - base) / base * 100:+.1f}%"


def fmt_block(title, rows_spec, today, yday, lm, aum=False):
    lines = [f"{'':13}{'Today':>8}{'Yday':>8}{'Δ Yd':>9}{'LM':>8}{'Δ LM':>9}"]
    for label, k in rows_spec:
        t, y, l = today[k], yday[k], lm[k]
        tv, yv, lv = (f"{t:.2f}", f"{y:.2f}", f"{l:.2f}") if aum else (str(t), str(y), str(l))
        lines.append(f"{label:13}{tv:>8}{yv:>8}{delta(t,y):>9}{lv:>8}{delta(t,l):>9}")
    return f"*{title}*\n```\n" + "\n".join(lines) + "\n```"


def main():
    now = dt.datetime.now(IST)
    cut = now.strftime("%H:%M:%S")
    y = now - dt.timedelta(days=1)
    lm_y, lm_m = (now.year - 1, 12) if now.month == 1 else (now.year, now.month - 1)
    lm = now.replace(year=lm_y, month=lm_m, day=min(now.day, calendar.monthrange(lm_y, lm_m)[1]))
    days = {"today": now, "yday": y, "lm": lm}

    def d0(x): return x.strftime("%Y-%m-%d 00:00:00")
    def dc(x): return x.strftime("%Y-%m-%d ") + cut
    def dend(x): return x.strftime("%Y-%m-%d 23:59:59")
    def mstart(x): return x.strftime("%Y-%m-01 00:00:00")

    earliest = min(d0(lm), d0(y), d0(now), mstart(now), mstart(lm))  # floor for first-ts result set

    # ---- Query 1: first-ever payment per user, only those first-paying on/after `earliest` month ----
    q1 = q(f"""
      SELECT person_id,
             formatDateTime(min(timestamp), '%Y-%m-%d %H:%M:%S') AS first_ts,
             argMin(event='bonds_payment_success', timestamp) AS is_bond
      FROM events
      WHERE {NU_EVENTS} AND timestamp >= toDateTime('{PRIOR_FLOOR} 00:00:00')
      GROUP BY person_id
      HAVING first_ts >= '{earliest[:10]} 00:00:00'
      LIMIT 500000
    """)
    first_ts = {r[0]: r[1] for r in q1}
    first_bond = {r[0]: bool(r[2]) for r in q1}

    # ---- Query 2: all payments on the 3 days (full days) with amounts + person attrs ----
    day_list = "','".join(sorted({now.strftime('%Y-%m-%d'), y.strftime('%Y-%m-%d'), lm.strftime('%Y-%m-%d')}))
    q2 = q(f"""
      SELECT person_id,
             formatDateTime(timestamp, '%Y-%m-%d %H:%M:%S') AS ts,
             event,
             toFloatOrZero(JSONExtractString(properties,'amount')) AS amt,
             JSONExtractString(person.properties.af_install,'media_source') AS ms,
             JSONExtractString(person.properties.af_install,'platform') AS plat,
             JSONExtractString(person.properties.first_transaction_attribution,'install_channel') AS fti_ic,
             toString(person.properties.registration_time_utc) AS reg
      FROM events
      WHERE toDate(timestamp) IN ('{day_list}')
        AND event IN ('SM_PAYMENT_SUCCESS','bonds_payment_success','SB_PAYMENT_DONE')
      LIMIT 500000
    """)
    attrs = {}        # person -> (ms, plat, fti_ic, reg)
    for pid, ts, ev, amt, ms, plat, fic, reg in q2:
        if pid not in attrs:
            attrs[pid] = (ms, plat, fic, reg)

    def nu_window(day):
        s, e = d0(day), dc(day)
        mtag = day.strftime("%Y-%m")
        d = {"Total": 0, "FD": 0, "Bonds": 0, "M0": 0, "Non-M0": 0}
        for c in CHANNELS: d[c] = 0
        for pid, fts in first_ts.items():
            if s <= fts <= e:
                d["Total"] += 1
                d["Bonds" if first_bond.get(pid) else "FD"] += 1
                ms, plat, fic, reg = attrs.get(pid, ("", "", "", ""))
                d["M0" if (reg or "")[:7] == mtag else "Non-M0"] += 1
                d[classify(ms, plat, fic)] += 1
        return d

    def nu_total_fullday(day):
        s, e = d0(day), dend(day)
        return sum(1 for fts in first_ts.values() if s <= fts <= e)

    def aum_window(day, end_str):
        """AUM in [day 00:00, end_str] by users whose first_ts is in day's month up to end_str."""
        s = d0(day); mtag = day.strftime("%Y-%m"); ms_start = mstart(day)
        month_nu = {pid for pid, fts in first_ts.items() if ms_start <= fts <= end_str}
        d = {"Total": 0.0, "FD": 0.0, "Bonds": 0.0, "M0": 0.0, "Non-M0": 0.0}
        for pid, ts, ev, amt, _ms, _p, _f, _r in q2:
            if ev == "bonds_payment_success": continue          # valued via SB_PAYMENT_DONE
            if not (s <= ts <= end_str): continue
            if pid not in month_nu: continue
            prod = "Bonds" if ev == "SB_PAYMENT_DONE" else "FD"
            d["Total"] += amt; d[prod] += amt
            reg = attrs.get(pid, ("", "", "", ""))[3]
            d["M0" if (reg or "")[:7] == mtag else "Non-M0"] += amt
        return {k: v / 1e7 for k, v in d.items()}

    t_nu, y_nu, l_nu = nu_window(now), nu_window(y), nu_window(lm)
    t_au = aum_window(now, dc(now)); y_au = aum_window(y, dc(y)); l_au = aum_window(lm, dc(lm))

    # projection from yesterday's intraday shape
    yfull_nu = nu_total_fullday(y)
    yfull_au = aum_window(y, dend(y))["Total"]
    nu_ratio = yfull_nu / y_nu["Total"] if y_nu["Total"] else 1.0
    au_ratio = yfull_au / y_au["Total"] if y_au["Total"] else 1.0
    proj_nu = round(t_nu["Total"] * nu_ratio)
    proj_au = t_au["Total"] * au_ratio

    hdr = (f"*Hourly NU update — {now.strftime('%a %d %b, %H:%M')} IST*\n"
           f"Today vs yesterday ({y.strftime('%a %d %b')}) and same day last month "
           f"({lm.strftime('%a %d %b')}), each till the same time.")
    b1 = fmt_block("1. New users (NU)",
                   [("Total NU","Total"),("FD","FD"),("Bonds","Bonds"),("M0","M0"),("Non-M0","Non-M0")],
                   t_nu, y_nu, l_nu)
    b2 = fmt_block("2. NU by channel", [(c, c) for c in CHANNELS], t_nu, y_nu, l_nu)
    b3 = fmt_block("3. NU AUM (₹ Cr)",
                   [("Total AUM","Total"),("FD","FD"),("Bonds","Bonds"),("M0","M0"),("Non-M0","Non-M0")],
                   t_au, y_au, l_au, aum=True)
    noisy = (now.hour < 9) or (y_nu["Total"] < 40)   # tiny early-day base => unreliable
    tag = "  ⚠ early, noisy" if noisy else ""
    proj = (f"*4. Projected day-end* (from yesterday's intraday shape){tag}\n```\n"
            f"Total NU : {t_nu['Total']:>5} so far  →  ~{proj_nu} by day-end\n"
            f"NU AUM   : ₹{t_au['Total']:>4.2f}Cr so far  →  ~₹{proj_au:.2f}Cr by day-end\n```")
    foot = ("_PostHog · NU = first-ever FD/RD/Bonds payment, product = first transaction · "
            "NU AUM = paid in window by users whose first payment was this month · "
            "M0 = registered same month as first txn · Channel = AppsFlyer install source "
            "(v2 rules not applied; may differ from the Daily Channel Wise Tracker)._")
    print("\n\n".join([hdr, b1, b2, b3, proj, foot]))


if __name__ == "__main__":
    main()
