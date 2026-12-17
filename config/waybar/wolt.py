#!/usr/bin/env python3
"""Waybar module: ETA of your active Wolt order.

  wolt.py login   paste the __wrtoken cookie value (refresh token)
  wolt.py         print waybar JSON (empty text when no order is active)
  wolt.py open    open tracking page of the active order
"""
import json
import math
import os
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

STATE_DIR = os.path.join(os.environ.get("XDG_CONFIG_HOME", os.path.expanduser("~/.config")), "wolt-waybar")
TOKEN_FILE = os.path.join(STATE_DIR, "token.json")
AUTH_URL = "https://authentication.wolt.com/v1/wauth2/access_token"
ORDERS_URL = "https://consumer-api.wolt.com/order-xp/web/v1/pages/orders"
TRACKING_URL = "https://restaurant-api.wolt.com/v2/order_details/purchase_tracking/"
UA = "Mozilla/5.0 (X11; Linux x86_64) waybar-wolt"

STATUS = {
    "pending_transaction": "paying",
    "received": "sent",
    "fetched": "sent",
    "acknowledged": "accepted",
    "production": "cooking",
    "ready": "on the way",
    "delivered": "delivered",
    "rejected": "rejected",
    "refunded": "refunded",
}
DIM = "#8f9a85"
FG = "#efe7cc"
BRASS = "#e3c171"   # waiting / cooking
FOREST = "#a3d49b"  # on the way
OXBLOOD = "#e07a70" # late


def load_tokens():
    try:
        with open(TOKEN_FILE) as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


def save_tokens(tok):
    os.makedirs(STATE_DIR, mode=0o700, exist_ok=True)
    tmp = TOKEN_FILE + ".tmp"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        json.dump(tok, f)
    os.replace(tmp, TOKEN_FILE)


def http(url, token=None, data=None):
    headers = {"User-Agent": UA, "Accept": "application/json", "App-Language": "en"}
    if token:
        headers["Authorization"] = "Bearer " + token
    body = None
    if data is not None:
        body = urllib.parse.urlencode(data).encode()
        headers["Content-Type"] = "application/x-www-form-urlencoded"
    req = urllib.request.Request(url, data=body, headers=headers)
    with urllib.request.urlopen(req, timeout=10) as r:
        return json.load(r)


def refresh(tok):
    r = http(AUTH_URL, data={"grant_type": "refresh_token", "refresh_token": tok["refresh_token"]})
    tok = {
        "access_token": r.get("access_token") or r.get("accessToken"),
        # Wolt rotates refresh tokens: always keep the newest one
        "refresh_token": r.get("refresh_token") or r.get("refreshToken") or tok["refresh_token"],
        "expires_at": time.time() + int(r.get("expires_in") or r.get("expiresIn") or 1800) - 60,
    }
    save_tokens(tok)
    return tok


def authed(url, tok):
    if not tok.get("access_token") or tok.get("expires_at", 0) < time.time():
        tok = refresh(tok)
    try:
        return http(url, tok["access_token"]), tok
    except urllib.error.HTTPError as e:
        if e.code != 401:
            raise
        tok = refresh(tok)
        return http(url, tok["access_token"]), tok


def list_active(tok):
    page, tok = authed(ORDERS_URL, tok)
    ids = [
        o["purchase_id"]
        for o in page.get("orders", [])
        if (o.get("telemetry") or {}).get("order_status_type") == "IN_PROGRESS"
    ]
    return ids, tok


def track(ids, tok):
    orders = []
    for pid in ids:
        t, tok = authed(TRACKING_URL + pid, tok)
        o = t.get("order_details") or {}
        o.setdefault("order_id", pid)
        drivers = [d for d in t.get("drivers") or [] if d.get("delivering_your_order", True)]
        o["_driver"] = drivers[0] if drivers else None
        orders.append(o)
    return orders, tok


def active_orders(tok):
    ids, tok = list_active(tok)
    return track(ids, tok)


def dist_m(a, b):
    """Haversine distance between two [lon, lat] points, in metres."""
    lon1, lat1, lon2, lat2 = map(math.radians, (a[0], a[1], b[0], b[1]))
    h = math.sin((lat2 - lat1) / 2) ** 2 + math.cos(lat1) * math.cos(lat2) * math.sin((lon2 - lon1) / 2) ** 2
    return 2 * 6371000 * math.asin(math.sqrt(h))


def fmt_dist(m):
    return f"{m / 1000:.1f} km" if m >= 1000 else f"{round(m / 10) * 10:.0f} m"


def ms(v):
    return v.get("$date") if isinstance(v, dict) else v


def out(text="", tooltip="", cls=""):
    print(json.dumps({"text": text, "tooltip": tooltip, "class": cls}), flush=True)


def esc(s):
    return s.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


LIST_EVERY = 60      # s, re-check order list (new orders / finished ones)
TRACK_ONWAY = 5      # s, courier position while on the way (like the map)
TRACK_COOKING = 20   # s, while the food is being made


def render(orders):
    """Return (text, tooltip, class) for waybar; empty text hides the module."""
    orders = [o for o in orders if o.get("status") not in ("delivered", "rejected", "refunded")]
    if not orders:
        return "", "", ""
    parts, tips, state = [], [], "cooking"
    now = time.time() * 1000
    for o in sorted(orders, key=lambda o: ms(o.get("delivery_eta")) or 0):
        status = STATUS.get(o.get("status"), o.get("status", "?"))
        drv = o.get("_driver") or {}
        eta = ms(drv.get("delivery_eta")) or ms(o.get("delivery_eta"))
        if eta:
            mins = round((eta - now) / 60000)
            state = "late" if mins < 0 else "onway" if drv.get("location") else "cooking"
            color = {"late": OXBLOOD, "onway": FOREST, "cooking": BRASS}[state]
            text = (f"<span color='{color}'>●</span>  "
                    f"<span color='{FG}' weight='bold'>{max(0, mins)}</span><span color='{DIM}'> min</span>")
            when = time.strftime("%H:%M", time.localtime(eta / 1000))
        else:
            pre = o.get("client_pre_estimate")
            text = f"<span color='{BRASS}'>●</span>  <span color='{FG}'>{pre + ' min' if pre else status}</span>"
            when = "?"
        tip = f"{esc(o.get('venue_name', '?'))}\n{status} · arrives ~{when}"
        dest = ((o.get("delivery_location") or {}).get("coordinates") or {}).get("coordinates")
        if drv.get("location") and dest:
            d = fmt_dist(dist_m(drv["location"], dest))
            text += f"<span color='{DIM}'>  ·  </span><span color='{FG}'>{d}</span>"
            tip += f"\ncourier ({drv.get('vehicle', '?')}) is {d} away"
        parts.append(text)
        tips.append(tip)
    sep = f"<span color='{DIM}'>  ·  </span>"
    return f"<span color='{DIM}'>wolt</span>  " + sep.join(parts), "\n\n".join(tips), state


def main():
    """Long-running: waybar reads one JSON line per update."""
    ids, last_list, last = [], 0, None
    while True:
        tok = load_tokens()  # re-read so `wolt.py login` takes effect without restart
        if not tok.get("refresh_token"):
            line = (f"<span color='{DIM}'>wolt</span> login", "run: wolt.py login", "error")
            delay = 10
        else:
            try:
                if time.time() - last_list >= LIST_EVERY:
                    ids, tok = list_active(tok)
                    last_list = time.time()
                orders, tok = track(ids, tok)
                line = render(orders)
                if not ids or line[0] == "":
                    ids, delay = [], LIST_EVERY
                else:
                    delay = TRACK_ONWAY if line[2] in ("onway", "late") else TRACK_COOKING
            except Exception as e:  # network down, token revoked, API changed...
                line = (f"<span color='{DIM}'>wolt</span> ?", esc(f"{type(e).__name__}: {e}"), "error")
                delay = 30
        if line != last:
            out(*line)
            last = line
        time.sleep(delay)


def login():
    print("Paste the value of the __wrtoken cookie from wolt.com\n"
          "(DevTools → Application → Cookies → https://wolt.com → __wrtoken):")
    raw = urllib.parse.unquote(sys.stdin.readline().strip()).strip('"')
    try:
        j = json.loads(raw)
        rt = j.get("refreshToken") or j.get("refresh_token") if isinstance(j, dict) else None
    except ValueError:
        rt = raw
    if not rt:
        sys.exit("no refresh token in that value; that looks like __wtoken, use __wrtoken instead")
    refresh({"refresh_token": rt})
    print("ok, saved to", TOKEN_FILE)


def open_tracking():
    tok = load_tokens()
    url = "https://wolt.com/en/me/order-history"
    try:
        orders, _ = active_orders(tok)
        if orders:
            url = "https://wolt.com/en/me/order-tracking/" + orders[0]["order_id"]
    except Exception:
        pass
    # own session so the browser isn't killed when this script exits
    subprocess.Popen(["xdg-open", url], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)


if __name__ == "__main__":
    cmd = sys.argv[1] if len(sys.argv) > 1 else ""
    {"login": login, "open": open_tracking}.get(cmd, main)()
