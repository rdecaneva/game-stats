# How to sign in with decanID

Game Stats uses [decanID](../../../decanid-sso/README.md) (Authentik at https://sso.decaneva.cloud) as its only login. There are no local passwords.

## How it works

- Authorization code flow with PKCE (S256). Settings come from the environment, with these defaults:
  `OIDC_ISSUER=https://sso.decaneva.cloud/application/o/game-stats/`, `OIDC_CLIENT_ID=game-stats`,
  `PUBLIC_ORIGIN=https://stats.decaneva.cloud` (the callback is `PUBLIC_ORIGIN/auth/callback`).
- The ID token's signature, issuer, audience, expiry and nonce are checked before anyone is signed in.
- Access needs the decanID group `stats-users` or `stats-admins`. Admin rights in the app follow
  `stats-admins` on every sign-in; the old Make admin / Remove admin buttons are gone.
- An admin can **Force link** an unlinked player (player edit page): enter the email on their decanID account and the next verified sign-in with it is tied to that player even if the emails differ.
- On a player's first sign-in, an existing player with the same email is linked to the decanID account
  (only if decanID reports the email as verified); otherwise a new player is created. Later sign-ins
  match on the stored issuer and subject, so a changed email doesn't matter.
- Sessions are a signed, HttpOnly cookie (`game_stats_sso_session`). Old password-login cookies no longer work.

## Provisioning (done once)

In the decanid-sso repo: `docker compose exec -T server ak shell < scripts/configure-game-stats.py`.
It creates the `game-stats` OIDC application, the `stats-admins` and `stats-users` groups, and adds the
operator account (default `decan0505`; override with `DECANID_STATS_OPERATOR`) to both groups.

## Give someone access

Add their decanID account to `stats-users` (or `stats-admins`) in Authentik. If they already have a player
record, make sure its email matches their decanID email.

## Back up before changing

`data/stats.db` gained `oidc_issuer` and `oidc_subject` columns on `players` (added automatically at start-up).
The old `password_hash` and `confirm_token` columns are left in place but no longer used.

## Receiving games from Orbit

`POST /api/import/orbit` (bearer token `ORBIT_IMPORT_TOKEN`, no browser session) creates a Twilight Imperium 4 match from a finished Orbit game and stores the full Orbit statistics separately, so editing the match never loses them. The same Orbit game id updates the existing match. Leave the token unset to disable the endpoint (it then answers 503).

## Receiving games from MTG Tabletop

`POST /api/import/mtg-tabletop` (bearer token: a token made on **Admin → API tokens** for "Sending games from MTG Tabletop", or the `MTG_TABLETOP_IMPORT_TOKEN` environment value; no browser session) creates a Magic: The Gathering match from a finished tabletop game: format, turns, duration, and each player's deck and result. Players are matched by email, then by an unambiguous full name; anyone else is added as a new player with their email, so their first decanID sign-in links to that record. The same `tabletopId` updates its match (a corrected winner, a retry) and keeps anything edited here, such as the location. Add `?dry_run=1` to see what would happen without writing anything; the answer includes `same_night_matches`, how many Magic matches already exist on that date.
