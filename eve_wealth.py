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

CONFIG = Path(__file__).with_name("config.json")
ESI = "https://esi.evetech.net/latest"
SSO = "https://login.eveonline.com/v2/oauth"
SCOPES = ["esi-skills.read_skills.v1", "esi-wallet.read_character_wallet.v1", "esi-assets.read_assets.v1",
          "esi-wallet.read_corporation_wallets.v1", "esi-assets.read_corporation_assets.v1"]
PLEX_TYPE = 44992
UA = {"User-Agent": "eve-wealth-script"}


def load_config():
    if not CONFIG.exists():
        sys.exit("config.json missing: copy config.example.json and fill in client_id.")
    return json.loads(CONFIG.read_text())


def save_config(cfg):
    CONFIG.write_text(json.dumps(cfg, indent=2))
    CONFIG.chmod(0o600)


def login(label):
    cfg = load_config()
    verifier = secrets.token_urlsafe(64)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
    state = secrets.token_urlsafe(16)
    url = f"{SSO}/authorize?" + urllib.parse.urlencode({
        "response_type": "code", "redirect_uri": cfg["callback_url"], "client_id": cfg["client_id"],
        "scope": " ".join(SCOPES), "code_challenge": challenge, "code_challenge_method": "S256", "state": state})
    print("Open in browser, log in as the character, then paste the full redirected URL here:\n", url)
    redirected = urllib.parse.urlparse(input("\nRedirect URL: ").strip())
    q = urllib.parse.parse_qs(redirected.query)
    if q.get("state", [None])[0] != state:
        sys.exit("State mismatch.")
    r = requests.post(f"{SSO}/token", headers=UA, data={
        "grant_type": "authorization_code", "code": q["code"][0],
        "client_id": cfg["client_id"], "code_verifier": verifier})
    r.raise_for_status()
    tok = r.json()
    claims = json.loads(base64.urlsafe_b64decode(tok["access_token"].split(".")[1] + "=="))
    char_id = int(claims["sub"].split(":")[-1])
    cfg["characters"] = [c for c in cfg["characters"] if c["character_id"] != char_id]
    cfg["characters"].append({"account": label, "character_id": char_id, "refresh_token": tok["refresh_token"]})
    save_config(cfg)
    print(f"Saved character {claims['name']} ({char_id}) under account '{label}'.")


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
    for p in range(2, int(first.headers.get("X-Pages", 1)) + 1):
        out += esi(path, token, page=p).json()
    return out


def corp_report(sessions, corp_names, prices):
    """One row per distinct corp; needs Accountant (wallet) / Director (assets) roles."""
    out, seen = [], set()
    for corp, tok in sessions:
        if corp in seen:
            continue
        wallet = assets = None
        try:
            wallet = sum(w["balance"] for w in esi(f"/corporations/{corp}/wallets/", tok).json())
        except requests.HTTPError:
            pass
        try:
            assets = sum(prices.get(a["type_id"], 0) * a["quantity"]
                         for a in paged(f"/corporations/{corp}/assets/", tok) if not a.get("is_blueprint_copy"))
        except requests.HTTPError:
            pass
        if wallet is None and assets is None:
            continue  # this character lacks roles; try another from same corp
        seen.add(corp)
        out.append([corp_names[corp], wallet or 0, assets or 0, (wallet or 0) + (assets or 0)])
    return out


def report(csv_path):
    cfg = load_config()
    if not cfg["characters"]:
        sys.exit("No characters; run: uv run eve_wealth.py login <account>")
    prices = {p["type_id"]: p.get("average_price", 0) or 0 for p in esi("/markets/prices/").json()}
    plex_price = prices.get(PLEX_TYPE, 0)
    corp_names = {}
    sessions = []

    def one(ch):
        cid, tok = ch["character_id"], access_token(cfg, ch)
        pub = esi(f"/characters/{cid}/").json()
        corp = pub["corporation_id"]
        if corp not in corp_names:
            corp_names[corp] = esi(f"/corporations/{corp}/").json()["name"]
        sp = esi(f"/characters/{cid}/skills/", tok).json()["total_sp"]
        wallet = esi(f"/characters/{cid}/wallet/", tok).json()
        plex = assets = 0
        for a in paged(f"/characters/{cid}/assets/", tok):
            if a["type_id"] == PLEX_TYPE and a.get("location_flag") == "PlexVault":
                plex += a["quantity"]
            elif not a.get("is_blueprint_copy"):
                assets += prices.get(a["type_id"], 0) * a["quantity"]
        pv = plex * plex_price
        sessions.append((corp, tok))
        return [ch["account"], pub["name"], pub["birthday"][:10], corp_names[corp], sp,
                wallet, assets, plex, pv, wallet + assets + pv]

    with ThreadPoolExecutor(4) as ex:
        rows = list(ex.map(one, cfg["characters"]))
    save_config(cfg)
    corp_rows = corp_report(sessions, corp_names, prices)
    header = ["Account", "Character Name", "Character DOB", "Corp", "Skill Points", "Wallet",
              "Asset Value", "Plex In Vault", "Plex Value", "Total Value"]
    rows.append(["TOTAL", "", "", "", sum(r[4] for r in rows), *[sum(r[i] for r in rows) for i in range(5, 10)]])
    fmt = [[str(c) if i < 4 else (f"{c:,}" if i in (4, 7) else f"{c:,.2f}") for i, c in enumerate(r)] for r in rows]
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
    a = ap.parse_args()
    login(a.label) if a.cmd == "login" else report(a.csv)
