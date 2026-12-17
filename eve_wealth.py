#!/usr/bin/env python3
"""Net worth report across multiple EVE Online characters (ESI API).

Usage:
  uv run eve_wealth.py login <account-label>   # authorize a character, saves refresh token
  uv run eve_wealth.py [report] [--csv out.csv]
"""
import argparse, base64, csv, hashlib, json, secrets, sys, urllib.parse
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import requests
import webbrowser
from http.server import BaseHTTPRequestHandler, HTTPServer

CONFIG = Path(__file__).with_name("config.json")
ESI = "https://esi.evetech.net/latest"
SSO = "https://login.eveonline.com/v2/oauth"
SCOPES = ["esi-skills.read_skills.v1", "esi-wallet.read_character_wallet.v1", "esi-assets.read_assets.v1",
          "esi-wallet.read_corporation_wallets.v1", "esi-assets.read_corporation_assets.v1", "esi-universe.read_structures.v1"]


def log(msg):
    print(msg, file=sys.stderr, flush=True)


UA = {"User-Agent": "eve-wealth-script"}


def load_config():
    if not CONFIG.exists():
        sys.exit("config.json missing: copy config.example.json and fill in client_id.")
    return json.loads(CONFIG.read_text())


def save_config(cfg):
    CONFIG.write_text(json.dumps(cfg, indent=2))
    CONFIG.chmod(0o600)


def wait_for_callback(cfg, state):
    """Run a one-shot local HTTP server and return the query params of the callback."""
    cb = urllib.parse.urlparse(cfg["callback_url"])
    result = {}

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            u = urllib.parse.urlparse(self.path)
            if u.path != cb.path:
                self.send_response(404); self.end_headers(); return
            result.update(urllib.parse.parse_qs(u.query))
            self.send_response(200)
            self.send_header("Content-Type", "text/plain")
            self.end_headers()
            self.wfile.write(b"Authorized. You can close this tab and return to the terminal.")

        def log_message(self, *a):
            pass

    with HTTPServer((cb.hostname, cb.port or 80), Handler) as srv:
        while not result:
            srv.handle_request()
    if result.get("state", [None])[0] != state:
        sys.exit("State mismatch.")
    if "code" not in result:
        sys.exit(f"Authorization failed: {result}")
    return result["code"][0]


def login_one(cfg, label):
    verifier = secrets.token_urlsafe(64)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
    state = secrets.token_urlsafe(16)
    url = f"{SSO}/authorize?" + urllib.parse.urlencode({
        "response_type": "code", "redirect_uri": cfg["callback_url"], "client_id": cfg["client_id"],
        "scope": " ".join(SCOPES), "code_challenge": challenge, "code_challenge_method": "S256", "state": state})
    print("Log in as the character in your browser (opening it now; otherwise open this URL):\n", url)
    webbrowser.open(url)
    code = wait_for_callback(cfg, state)
    r = requests.post(f"{SSO}/token", headers=UA, data={
        "grant_type": "authorization_code", "code": code,
        "client_id": cfg["client_id"], "code_verifier": verifier})
    r.raise_for_status()
    tok = r.json()
    claims = json.loads(base64.urlsafe_b64decode(tok["access_token"].split(".")[1] + "=="))
    char_id = int(claims["sub"].split(":")[-1])
    cfg["characters"] = [c for c in cfg["characters"] if c["character_id"] != char_id]
    cfg["characters"].append({"account": label, "character_id": char_id, "refresh_token": tok["refresh_token"]})
    save_config(cfg)
    print(f"Saved character {claims['name']} ({char_id}) under account '{label}'.\n")


def login(label):
    cfg = load_config()
    while True:
        login_one(cfg, label)
        ans = input(f"Add another? Enter = same account '{label}', type a new account label, or q to finish: ").strip()
        if ans.lower() in ("q", "quit", "n", "no"):
            break
        label = ans or label


def access_token(cfg, ch):
    r = requests.post(f"{SSO}/token", headers=UA, data={
        "grant_type": "refresh_token", "refresh_token": ch["refresh_token"], "client_id": cfg["client_id"]})
    r.raise_for_status()
    data = r.json()
    if data["refresh_token"] != ch["refresh_token"]:  # rotate if changed
        ch["refresh_token"] = data["refresh_token"]
    return data["access_token"]


def esi(path, token=None, **params):
    h = dict(UA)
    if token:
        h["Authorization"] = f"Bearer {token}"
    r = requests.get(f"{ESI}{path}", headers=h, params=params)
    r.raise_for_status()
    return r


def paged(path, token):
    first = esi(path, token, page=1)
    out = first.json()
    pages = int(first.headers.get("X-Pages", 1))
    for p in range(2, pages + 1):
        log(f"    {path}: page {p}/{pages}")
        out += esi(path, token, page=p).json()
    return out


def corp_report(sessions, corp_names, prices, detail):
    """One row per distinct corp; needs Accountant (wallet) / Director (assets) roles."""
    out, seen = [], set()
    for corp, tok in sessions:
        if corp in seen:
            continue
        wallet = assets = None
        log(f"  Corp {corp_names[corp]}: trying wallets and assets...")
        try:
            wallet = sum(w["balance"] for w in esi(f"/corporations/{corp}/wallets/", tok).json())
        except requests.HTTPError:
            pass
        try:
            corp_assets = paged(f"/corporations/{corp}/assets/", tok)
            assets = sum(prices.get(a["type_id"], 0) * a["quantity"]
                         for a in corp_assets if not a.get("is_blueprint_copy"))
            detail.append((corp_names[corp], corp_assets, tok, True))
        except requests.HTTPError:
            pass
        if wallet is None and assets is None:
            continue  # this character lacks roles; try another from same corp
        seen.add(corp)
        out.append([corp_names[corp], wallet or 0, assets or 0, (wallet or 0) + (assets or 0)])
    return out


def resolve_names(ids):
    """Bulk-resolve type/station/system ids via /universe/names/ (max 1000 per call)."""
    ids, out = sorted(set(ids)), {}
    for i in range(0, len(ids), 1000):
        r = requests.post(f"{ESI}/universe/names/", headers=UA, json=ids[i:i + 1000])
        if r.ok:
            out.update({n["id"]: n["name"] for n in r.json()})
        else:  # one bad id fails the batch; fall back to one by one
            for x in ids[i:i + 1000]:
                rr = requests.post(f"{ESI}/universe/names/", headers=UA, json=[x])
                if rr.ok:
                    out[x] = rr.json()[0]["name"]
    return out


def write_asset_detail(path, detail, prices):
    """CSV of all assets: owner, location, qty, item, unit value, total value."""
    ids, locs = set(), set()
    for _, assets, _, _ in detail:
        for a in assets:
            ids.add(a["type_id"])
            if 60000000 <= a["location_id"] < 64000000 or 30000000 <= a["location_id"] < 32000000:
                locs.add(a["location_id"])  # station / solar system
    log(f"Resolving {len(ids)} item and {len(locs)} location names...")
    names = resolve_names(ids)
    names.update(resolve_names(locs))

    # resolve player structures in parallel
    unknown = {}
    for owner, assets, tok, _ in detail:
        items = {a["item_id"] for a in assets}
        for a in assets:
            l = a["location_id"]
            if l not in items and l not in names and l not in unknown:
                unknown[l] = tok
    struct_names = {}

    def lookup(kv):
        loc, tok = kv
        try:
            struct_names[loc] = esi(f"/universe/structures/{loc}/", tok).json()["name"]
        except requests.HTTPError:
            struct_names[loc] = f"Structure {loc}"

    if unknown:
        log(f"Resolving {len(unknown)} structures...")
        with ThreadPoolExecutor(8) as ex:
            list(ex.map(lookup, unknown.items()))
    rows = []
    for owner, assets, tok, is_corp in detail:
        items = {a["item_id"]: a for a in assets}
        agg = {}
        for a in assets:
            chain, loc = [], a["location_id"]
            while loc in items:  # inside a ship/container: walk up to the real location
                chain.append(names.get(items[loc]["type_id"], f"type {items[loc]['type_id']}"))
                loc = items[loc]["location_id"]
            label = names.get(loc) or struct_names.get(loc, f"Location {loc}")
            if chain:
                label += " > " + " > ".join(reversed(chain))
            elif is_corp and a.get("location_flag", "").startswith("CorpSAG"):
                label += f" [{a['location_flag']}]"
            key = (label, a["type_id"], bool(a.get("is_blueprint_copy")))
            agg[key] = agg.get(key, 0) + a["quantity"]
        for (label, tid, bpc), qty in agg.items():
            unit = 0 if bpc else prices.get(tid, 0)
            nm = names.get(tid, f"type {tid}") + (" (copy)" if bpc else "")
            rows.append([owner, label, qty, nm, unit, unit * qty])
    rows.sort(key=lambda r: (r[0], -r[5]))
    with open(path, "w", newline="") as f:
        w = csv.writer(f)
        w.writerow(["Char/Corp Name", "Location", "Qty", "Item Name", "Item Value", "Total Value"])
        w.writerows(rows)
    print(f"\nWrote {len(rows)} asset rows to {path}")


def report(csv_path, assets_path):
    cfg = load_config()
    if not cfg["characters"]:
        sys.exit("No characters; run: uv run eve_wealth.py login <account>")
    log("Fetching market prices...")
    prices = {p["type_id"]: p.get("average_price", 0) or 0 for p in esi("/markets/prices/").json()}
    corp_names = {}
    sessions = []
    detail = []

    def one(ch):
        cid, tok = ch["character_id"], access_token(cfg, ch)
        pub = esi(f"/characters/{cid}/").json()
        log(f"[{ch['account']}] {pub['name']}: fetching skills, wallet, assets...")
        corp = pub["corporation_id"]
        if corp not in corp_names:
            corp_names[corp] = esi(f"/corporations/{corp}/").json()["name"]
        sp = esi(f"/characters/{cid}/skills/", tok).json()["total_sp"]
        wallet = esi(f"/characters/{cid}/wallet/", tok).json()
        assets = 0
        char_assets = paged(f"/characters/{cid}/assets/", tok)
        detail.append((pub["name"], char_assets, tok, False))
        for a in char_assets:
            if not a.get("is_blueprint_copy"):
                assets += prices.get(a["type_id"], 0) * a["quantity"]
        sessions.append((corp, tok))
        log(f"[{ch['account']}] {pub['name']}: done ({len(char_assets)} assets)")
        return [ch["account"], pub["name"], pub["birthday"][:10], corp_names[corp], sp,
                wallet, assets, wallet + assets]

    with ThreadPoolExecutor(4) as ex:
        rows = list(ex.map(one, cfg["characters"]))
    save_config(cfg)
    log("Fetching corporation data...")
    corp_rows = corp_report(sessions, corp_names, prices, detail)
    header = ["Account", "Character Name", "Character DOB", "Corp", "Skill Points", "Wallet",
              "Asset Value", "Total Value"]
    rows.append(["TOTAL", "", "", "", sum(r[4] for r in rows), *[sum(r[i] for r in rows) for i in range(5, 8)]])
    fmt = [[str(c) if i < 4 else (f"{c:,}" if i == 4 else f"{c:,.2f}") for i, c in enumerate(r)] for r in rows]
    w = [max(len(x[i]) for x in [header] + fmt) for i in range(len(header))]
    for r in [header] + fmt:
        print("  ".join(c.ljust(w[i]) if i < 4 else c.rjust(w[i]) for i, c in enumerate(r)))
    if corp_rows:
        print("\nCorporations (first character with access per corp)")
        ch_ = ["Corp", "Wallet", "Asset Value", "Total Value"]
        cf = [[r[0]] + [f"{c:,.2f}" for c in r[1:]] for r in corp_rows]
        cw = [max(len(x[i]) for x in [ch_] + cf) for i in range(4)]
        for r in [ch_] + cf:
            print("  ".join(c.ljust(cw[i]) if i == 0 else c.rjust(cw[i]) for i, c in enumerate(r)))
    if assets_path:
        write_asset_detail(assets_path, detail, prices)
    if csv_path:
        with open(csv_path, "w", newline="") as f:
            csv.writer(f).writerows([header] + rows)


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd")
    sub.add_parser("login").add_argument("label")
    rp = sub.add_parser("report")
    for p in (ap, rp):
        p.add_argument("--csv")
        p.add_argument("--assets", metavar="FILE", help="write per-item asset detail CSV")
    a = ap.parse_args()
    login(a.label) if a.cmd == "login" else report(a.csv, a.assets)
