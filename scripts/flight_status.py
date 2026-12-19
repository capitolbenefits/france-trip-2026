"""Checks flight status for the France trip and writes status.json.

Runs every hour from GitHub Actions. Nothing is looked up until the day
before a flight. That day it is checked once (at the 8 AM Eastern run), then
every hour from 12 hours before departure until it lands. Needs the repository secret AERODATABOX_KEY (a RapidAPI key
for the AeroDataBox API). Without it the script changes nothing.
"""
import json, os, re, sys, urllib.request
from datetime import datetime, timedelta, timezone

# number, departure airport, local departure date, departure UTC, arrival UTC
FLIGHTS = [
    ("DL152",  "MSP", "2026-12-23", "2026-12-23T21:35", "2026-12-24T06:10"),
    ("DL9447", "IAD", "2026-12-23", "2026-12-23T23:20", "2026-12-24T06:40"),
    ("AF7302", "CDG", "2026-12-24", "2026-12-24T07:35", "2026-12-24T09:10"),
    ("DL9245", "AMS", "2026-12-24", "2026-12-24T08:35", "2026-12-24T10:35"),
    ("AF7347", "MRS", "2026-12-31", "2026-12-31T06:30", "2026-12-31T08:00"),
    ("DL153",  "CDG", "2026-12-31", "2026-12-31T09:30", "2026-12-31T19:10"),
    ("DL8504", "MRS", "2026-12-31", "2026-12-31T08:40", "2026-12-31T10:15"),
    ("DL8710", "CDG", "2026-12-31", "2026-12-31T12:40", "2026-12-31T21:30"),
]
HOURLY_BEFORE = timedelta(hours=12)
DAILY_FROM = timedelta(hours=40)  # covers the 8 AM Eastern run the day before
DAILY_HOUR_UTC = 13  # 8 AM Eastern
PATH = os.path.join(os.path.dirname(__file__), "..", "status.json")


def utc(s):
    return datetime.fromisoformat(s).replace(tzinfo=timezone.utc)


def parse_time(t):
    """AeroDataBox times look like '2026-12-23 21:35Z' (utc) or '2026-12-23 15:35-06:00' (local)."""
    if not t:
        return None
    s = t.strip().replace(" ", "T").replace("Z", "+00:00")
    try:
        return datetime.fromisoformat(s)
    except ValueError:
        return None


def clock(local):
    m = re.search(r"(\d{1,2}):(\d{2})", local or "")
    if not m:
        return ""
    h, mi = int(m.group(1)), m.group(2)
    return f"{h % 12 or 12}:{mi} {'AM' if h < 12 else 'PM'}"


def lookup(key, number, date):
    url = f"https://aerodatabox.p.rapidapi.com/flights/number/{number}/{date}?withAircraftImage=false&withLocation=false"
    req = urllib.request.Request(url, headers={
        "X-RapidAPI-Key": key,
        "X-RapidAPI-Host": "aerodatabox.p.rapidapi.com",
        "User-Agent": "france-trip-status",
    })
    with urllib.request.urlopen(req, timeout=30) as r:
        if r.status == 204:
            return []
        return json.loads(r.read().decode() or "[]")


def describe(leg):
    dep, arr = leg.get("departure") or {}, leg.get("arrival") or {}
    st = (leg.get("status") or "Unknown").replace(" ", "")

    def delay(side):
        s = parse_time((side.get("scheduledTime") or {}).get("utc"))
        r = parse_time((side.get("revisedTime") or {}).get("utc"))
        return round((r - s).total_seconds() / 60) if s and r else 0

    bits = []
    if dep.get("terminal"):
        bits.append(f"Terminal {dep['terminal']}")
    if dep.get("gate"):
        bits.append(f"Gate {dep['gate']}")
    dep_rev = clock((dep.get("revisedTime") or {}).get("local"))
    arr_rev = clock((arr.get("revisedTime") or {}).get("local"))

    if st in ("Canceled", "CanceledUncertain"):
        return {"s": "Canceled", "k": "bad", "d": "Contact the airline", "raw": st}
    if st == "Diverted":
        return {"s": "Diverted", "k": "bad", "d": "Check the airline app", "raw": st}
    if st == "Arrived":
        late = delay(arr)
        return {"s": "Landed" + (f", {late} min late" if late >= 15 else ""), "k": "done",
                "d": f"Arrived {arr_rev}" if arr_rev else "", "raw": st}
    if st in ("Departed", "EnRoute", "Approaching"):
        return {"s": "In the air", "k": "air", "d": f"Lands about {arr_rev}" if arr_rev else "", "raw": st}
    late = delay(dep)
    if late >= 15 or st == "Delayed":
        if dep_rev:
            bits.insert(0, f"Now departs {dep_rev}")
        return {"s": f"Delayed {late} min" if late >= 15 else "Delayed", "k": "late", "d": " · ".join(bits), "raw": st}
    label = {"Boarding": "Boarding", "GateClosed": "Gate closed", "CheckIn": "On time, check-in open"}.get(st, "On time")
    return {"s": label, "k": "ok", "d": " · ".join(bits), "raw": st}


def main():
    key = os.environ.get("AERODATABOX_KEY", "").strip()
    force = os.environ.get("FORCE", "") == "1"
    now = datetime.now(timezone.utc)
    if not key:
        print("No AERODATABOX_KEY secret yet; nothing to do.")
        return
    if now > utc("2027-01-01T06:00"):
        print("Trip is over.")
        return
    try:
        data = json.load(open(PATH))
    except Exception:
        data = {"flights": {}}
    flights = data.setdefault("flights", {})
    changed = False
    for number, origin, date, dep_s, arr_s in FLIGHTS:
        dep, arr = utc(dep_s), utc(arr_s)
        prev = flights.get(number, {})
        if now > arr + timedelta(hours=2) and prev.get("k") in ("done", "bad"):
            continue
        hourly = dep - HOURLY_BEFORE <= now <= arr + timedelta(hours=2)
        daily = dep - DAILY_FROM <= now < dep - HOURLY_BEFORE and now.hour == DAILY_HOUR_UTC
        if not (force or hourly or daily):
            continue
        try:
            legs = lookup(key, number, date)
        except Exception as e:
            print(f"{number}: lookup failed: {e}")
            continue
        if isinstance(legs, dict):
            legs = [legs]
        leg = next((l for l in legs if ((l.get("departure") or {}).get("airport") or {}).get("iata") == origin), None)
        if not leg:
            print(f"{number}: no matching leg from {origin}")
            continue
        info = describe(leg)
        info["checked"] = now.strftime("%Y-%m-%dT%H:%M:%SZ")
        flights[number] = info
        changed = True
        print(f"{number}: {info['s']} {info.get('d', '')}")
    if changed:
        data["updated"] = now.strftime("%Y-%m-%dT%H:%M:%SZ")
        data["source"] = "AeroDataBox"
        with open(PATH, "w") as f:
            json.dump(data, f, separators=(",", ":"))


if __name__ == "__main__":
    sys.exit(main())
