# EVE Online Wealth

Reports net worth across multiple EVE Online characters (and their corporations) using the ESI API.

## Output

Character table, one row per character plus a TOTAL row:

`Account, Character Name, Character DOB, Corp, Skill Points, Wallet, Asset Value, Plex In Vault, Plex Value, Total Value`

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
```

## How values are calculated

- **Asset Value**: sum of quantity × ESI `average_price` for every asset. Blueprint copies and items without a market price count as 0.
- **Plex Value**: PLEX in the vault × PLEX `average_price`. Vault PLEX is excluded from Asset Value to avoid double counting.
- **Total Value** = Wallet + Asset Value + Plex Value.
- Prices are CCP's averages, not live Jita prices, so they are approximate.

## Corporation data

- Needs in-game roles: Accountant or Junior Accountant for wallets, Director for assets.
- For each corp, the first character with access is used. Corps with no accessible character are omitted.
- Corp figures are not included in any character's Total Value.
- Re-run `login` for a character after changing scopes. Old tokens keep their old scopes.

## Troubleshooting

- `invalid_scope` at login: the scope isn't enabled on your application.
- HTTP 403 on a character: the token lacks a needed scope. Re-run `login`.
- Plex In Vault is 0 unexpectedly: the script looks for assets with `location_flag == "PlexVault"`. Check your data if you hold PLEX.
