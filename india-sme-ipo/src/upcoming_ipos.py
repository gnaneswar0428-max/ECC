"""Parse upcoming / open IPO detail pages (Chittorgarh, public) into a table.

    python3 src/upcoming_ipos.py <snapshot_dir>

<snapshot_dir> holds the gzipped raw pages (*.html.gz) and lists.json
(status per URL). Output: data/cleaned/upcoming_ipos_<date>.json and
outputs/Upcoming_IPOs_<date>.xlsx. Page content is treated as untrusted
data: only text is extracted, nothing is executed.

Board ("Listing At") comes from the page, which states the exchange
platform; it is a secondary source until checked against NSE/BSE.
"""
import glob
import gzip
import html
import json
import os
import re
import sys
from datetime import date, datetime

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from eligibility import assess  # noqa: E402

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
MONTHS = {m: i for i, m in enumerate(["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct",
                                      "Nov", "Dec"], 1)}


def _flat(t):
    x = re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", " | ", t)))
    return re.sub(r"(\| )+", "| ", x)


def _tables(t):
    out = []
    for tb in re.findall(r"<table.*?</table>", t, re.S):
        rows = []
        for r in re.findall(r"<tr.*?</tr>", tb, re.S):
            rows.append([re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", " ", c))).strip()
                         for c in re.findall(r"<t[hd][^>]*>.*?</t[hd]>", r, re.S)])
        out.append(rows)
    return out


def _after(x, label, n=1):
    m = re.search(re.escape(label) + r" \| ((?:[^|]+\| ){%d})" % n, x)
    return " ".join(p.strip() for p in m.group(1).split("|") if p.strip()) if m else None


def _dmy(x, label):
    m = re.search(re.escape(label) + r" \| (\d{1,2}) \| (\w{3}) \| (\d{4})", x)
    return date(int(m.group(3)), MONTHS[m.group(2)], int(m.group(1))).isoformat() if m else None


def _num(s):
    if s is None:
        return None
    s = s.replace(",", "").replace("₹", "").strip()
    try:
        return float(s)
    except ValueError:
        return None


def _fy(label):
    """'31 Mar 2026' -> 2026 for March year-ends; other dates -> None (interim)."""
    try:
        d = datetime.strptime(label.strip(), "%d %b %Y")
    except ValueError:
        return None
    return d.year if d.month == 3 and d.day == 31 else None


def parse(path, status):
    t = gzip.open(path, "rt", encoding="utf-8", errors="replace").read()
    x = _flat(t)
    name = re.search(r"<title>(.*?) IPO", t, re.S)
    rec = {"company": html.unescape(name.group(1)).strip() if name else os.path.basename(path),
           "status_on_snapshot": status,
           "board": _after(x, "Listing At"),
           "open_date": _dmy(x, "IPO Opens"), "close_date": _dmy(x, "IPO Closes"),
           "listing_date": _dmy(x, "Listing"),
           "price_band": _after(x, "Price Band") or (("Fixed " + _after(x, "Issue Price")) if _after(x, "Issue Price") else None), "lot_size": _after(x, "Lot Size"),
           "issue_size_cr": None, "sale_type": _after(x, "Sale Type"), "issue_type": _after(x, "Issue Type"),
           "lead_manager": _after(x, "Lead Manager(s)"), "promoters": _after(x, "Promoters:"),
           "incorporated": None, "market_cap_post_cr": None, "financials": [], "kpis": {}, "objects": []}
    m = re.search(r"Issue Size \| ₹ \| ([\d,.]+) \| Cr", x)
    rec["issue_size_cr"] = _num(m.group(1)) if m else None
    m = re.search(r"Incorporated (?:on|in) ([A-Z][a-z]+ \d{1,2}, \d{4}|\d{4})", x)
    if m:
        s = m.group(1)
        rec["incorporated"] = (datetime.strptime(s, "%B %d, %Y").date().isoformat() if "," in s else f"{s}-01-01")
    for tb in _tables(t):
        if not tb or not tb[0]:
            continue
        head = tb[0][0]
        if head == "Period Ended":
            periods = tb[0][1:]
            rows = {r[0]: r[1:] for r in tb[1:] if len(r) > 1}
            for i, p in enumerate(periods):
                g = lambda k: _num(rows.get(k, [None] * len(periods))[i]) if i < len(rows.get(k, [])) else None  # noqa: E731
                rec["financials"].append({"period": p, "fy": _fy(p), "total_assets_cr": g("Assets"),
                                          "revenue_cr": g("Total Income"), "pat_cr": g("Profit After Tax"),
                                          "ebitda_cr": g("EBITDA"), "net_worth_cr": g("NET Worth"),
                                          "total_debt_cr": g("Total Borrowing")})
        elif head == "KPI":
            rec["kpis"] = {r[0]: r[-1] for r in tb[1:] if len(r) > 1}
        elif head == "Valuation Metric":
            for r in tb[1:]:
                if r and r[0].startswith("Market Cap"):
                    rec["market_cap_post_cr"] = _num(re.sub(r"[^\d.,]", "", r[-1]))
        elif head == "#" and len(tb[0]) > 1 and "Objects" in tb[0][1]:
            rec["objects"] = [r[1] for r in tb[1:] if len(r) > 1 and r[1] and r[1] != "Total"]
    return rec


def sme_check(rec, as_of):
    board = (rec.get("board") or "").upper()
    platform = "NSE Emerge" if "NSE SME" in board else "BSE SME" if "BSE SME" in board else None
    if not platform:
        return None, None
    co = {"legal_form": "Public limited company", "incorporation_date": rec.get("incorporated"),
          "financials": [f for f in rec["financials"] if f["fy"]]}
    r = assess(co, platform, as_of)
    open_items = [f'{x["rule_id"]}: {x["status"]}' for x in r["results"] if x["status"] != "Pass"]
    return platform, r["classification"] + (f" [open: {', '.join(open_items)}]" if open_items else "")


def build(snap_dir):
    lists = json.load(open(os.path.join(snap_dir, "lists.json")))
    snap = lists["snapshot_date"]
    status = {u: k for k in ("upcoming", "open") for u, _ in lists[k]}
    recs = []
    for p in sorted(glob.glob(os.path.join(snap_dir, "*.html.gz"))):
        url = lists["files"][os.path.basename(p)]
        rec = parse(p, status.get(url, "unknown"))
        rec["source_url"] = url
        rec["platform_checked"], rec["sme_eligibility"] = sme_check(rec, snap)
        recs.append(rec)
    recs.sort(key=lambda r: (r["open_date"] or "9999", r["company"]))
    out = os.path.join(ROOT, "data", "cleaned", f"upcoming_ipos_{snap}.json")
    json.dump({"snapshot_date": snap, "source": lists["source"], "records": recs}, open(out, "w"), indent=1)
    write_xlsx(recs, snap, lists["source"])
    return recs


def write_xlsx(recs, snap, source):
    from build import sheet  # reuse styling
    from openpyxl import Workbook
    wb = Workbook()
    rows = []
    for r in recs:
        fys = sorted([f for f in r["financials"] if f["fy"]], key=lambda f: f["fy"], reverse=True)
        latest = fys[0] if fys else {}
        rows.append({"Company": r["company"], "Status on " + snap: r["status_on_snapshot"], "Board": r["board"],
                     "Open": r["open_date"], "Close": r["close_date"], "Listing": r["listing_date"],
                     "Price band": r["price_band"], "Issue size (Rs cr)": r["issue_size_cr"],
                     "Sale type": r["sale_type"], "Post-issue mcap (Rs cr)": r["market_cap_post_cr"],
                     "Incorporated": r["incorporated"], "Latest FY": latest.get("fy"),
                     "Revenue (Rs cr)": latest.get("revenue_cr"), "EBITDA (Rs cr)": latest.get("ebitda_cr"),
                     "PAT (Rs cr)": latest.get("pat_cr"), "Net worth (Rs cr)": latest.get("net_worth_cr"),
                     "Borrowings (Rs cr)": latest.get("total_debt_cr"),
                     "SME eligibility (measurable)": r["sme_eligibility"] or ("n/a (mainboard)" if r["board"] else "unknown"),
                     "Lead manager": r["lead_manager"], "Objects of issue": "; ".join(r["objects"]),
                     "Source": r["source_url"]})
    sheet(wb, "Upcoming_and_Open", rows, first=True,
          note=f"Snapshot {snap}. Source: {source} (secondary aggregator, public pages). Dates, prices and board "
               "should be confirmed on NSE/BSE before any decision. SME eligibility uses this project's engine on the "
               "financials shown (March year-ends only) and is a measurable check, not a legal opinion.")
    fin = [{"Company": r["company"], "Period": f["period"], "FY": f["fy"], "Assets": f["total_assets_cr"],
            "Total income": f["revenue_cr"], "EBITDA": f["ebitda_cr"], "PAT": f["pat_cr"],
            "Net worth": f["net_worth_cr"], "Borrowings": f["total_debt_cr"]} for r in recs for f in r["financials"]]
    sheet(wb, "Pre_IPO_Financials", fin, note="Rs crore, as shown in each offer summary. Interim periods have FY blank.")
    sheet(wb, "KPIs", [{"Company": r["company"], **r["kpis"]} for r in recs if r["kpis"]])
    wb.save(os.path.join(ROOT, "outputs", f"Upcoming_IPOs_{snap}.xlsx"))


if __name__ == "__main__":
    for r in build(sys.argv[1]):
        print(f"{r['company'][:30]:30} {r['status_on_snapshot']:8} {str(r['board']):10} {r['open_date']} "
              f"{r['close_date']} {str(r['price_band']):16} {r['issue_size_cr']} {r['sme_eligibility']}")
