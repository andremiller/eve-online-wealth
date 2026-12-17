# EVE Online Wealth

Reports net worth across multiple EVE Online characters (and their corporations) using the ESI API.

## Output

Character table, one row per character plus a TOTAL row:

`Account, Character Name, Character DOB, Corp, Skill Points, Wallet, Asset Value, Total Value`

Followed by a corp table (one row per distinct corp): `Corp, Wallet, Asset Value, Total Value`.

## Requirements

- [uv](https://docs.astral.sh/uv/)
- A free EVE SSO application (needed for any private data such as wallet and assets)

## Setup

1. **Register an application** at <https://developers.eveonline.com/>.
   - Connection type: *Authentication & API Access*
   - Callback URL: `http://localhost:8080/callback`
   - Scopes:
     - `esi-skills.read_skills.v1`
     - `esi-wallet.read_character_wallet.v1`
     - `esi-assets.read_assets.v1`
     - `esi-wallet.read_corporation_wallets.v1`
     - `esi-assets.read_corporation_assets.v1`
     - `esi-universe.read_structures.v1` (names for player-owned structures in asset detail)
2. **Create your config:**
   ```sh
   cp config.example.json config.json
   ```
   Put the application's Client ID in `client_id`. `config.json` holds your refresh tokens, is git-ignored and is created with mode 600. Never commit it.
3. **Authorize each character:**
   ```sh
   uv run eve_wealth.py login <account-label>
   ```
   Your browser opens the EVE login. Log in as the character; the script listens on the callback port (8080) and captures the result automatically. It then asks whether to add another character: press Enter for the same account, type a new account label for a different account, or `q` to finish. The callback port must be free and match `callback_url`.

## Usage

```sh
uv run eve_wealth.py                  # print report
uv run eve_wealth.py --csv out.csv    # also write the character table to CSV
uv run eve_wealth.py --assets assets.csv  # per-item asset detail CSV
```

## Asset detail

`--assets FILE` writes every asset for all characters and corps (where accessible) with columns `Char/Corp Name, Location, Qty, Item Name, Item Value, Total Value`, sorted by owner then total value. Identical items in the same location are merged into one row. Items inside ships or containers show as `Station > Container`. Corp items in divisions show the hangar (e.g. `[CorpSAG1]`). Player-owned structure names can't be resolved without the `esi-universe.read_structures.v1` scope (add it to your app and re-run `login`); otherwise they show as `Structure <id>`.

## How values are calculated

- **Asset Value**: sum of quantity × ESI `average_price` for every asset. Blueprint copies and items without a market price count as 0.
- **Total Value** = Wallet + Asset Value.
- Prices are CCP's averages, not live Jita prices, so they are approximate.

## Corporation data

- Needs in-game roles: Accountant or Junior Accountant for wallets, Director for assets.
- For each corp, the first character with access is used. Corps with no accessible character are omitted.
- Corp figures are not included in any character's Total Value.
- Re-run `login` for a character after changing scopes. Old tokens keep their old scopes.

## Troubleshooting

- `invalid_scope` at login: the scope isn't enabled on your application.
- HTTP 403 on a character: the token lacks a needed scope. Re-run `login`.
