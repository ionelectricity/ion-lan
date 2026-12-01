# Signing in to the iON cloud

API v4 takes an access token of the iON account's Cognito user pool, in the header `Authorization: Bearer <token>`. Both packages get one with OAuth 2.1: the authorization code flow with PKCE, through the user's browser. This page describes the scopes, the flow, how the packages keep and renew tokens, and the app client the flow needs, which doesn't exist yet.

## The user pool

| | |
|---|---|
| User pool | `eu-central-1_Fzbfyp34o` |
| Issuer | `https://cognito-idp.eu-central-1.amazonaws.com/eu-central-1_Fzbfyp34o` (`ISSUER`) |
| Discovery document | `{issuer}/.well-known/openid-configuration` |
| Authorization endpoint | `https://auth.ionelectricity.com/oauth2/authorize` |
| Token endpoint | `https://auth.ionelectricity.com/oauth2/token` |
| Revocation endpoint | `https://auth.ionelectricity.com/oauth2/revoke` |

The packages read the endpoints from the discovery document, once per session, and check that the document names the same issuer and supports PKCE with S256. The issuer and every endpoint must be `https://` URLs; `http://` is accepted only for localhost (for tests), so a token never travels unencrypted. Each endpoint can be given instead (`authorization_endpoint=`, `token_endpoint=`, `revocation_endpoint=` in Python; `authorizationEndpoint`, `tokenEndpoint`, `revocationEndpoint` in JavaScript).

## Scopes

The pool's resource server `https://api.ionelectricity.com/v4` defines three scopes. Both packages export them, with the two OpenID Connect scopes the flow asks for by default:

| Constant (both languages) | Scope | For |
|---|---|---|
| `SCOPE_READ` | `https://api.ionelectricity.com/v4/read` | Telemetry, events, shadows, timetable status |
| `SCOPE_CONTROL` | `https://api.ionelectricity.com/v4/control` | Switching relay groups, changing their modes |
| `SCOPE_CONFIGURE` | `https://api.ionelectricity.com/v4/configure` | Device settings, such as a relay's limits (relayConfig) |
| `SCOPE_OPENID` | `openid` | An ID token |
| `SCOPE_EMAIL` | `email` | The account's e-mail address in the ID token |

`DEFAULT_SCOPES` is `openid`, `email` and the read scope. Ask for control or configure only when the program needs them.

API v4's REST routes check the token's signature against the pool's keys, its expiry and its `sub`, and that the device is in one of the user's sites. They don't check its scopes or its audience (sampaio96/han_blue, amplify/lambdas/api_v4/auth.py: `verify_token` decodes with `verify_aud` off and reads no scope), so today any access token of the pool works for every route. The MCP server on the same API does check scopes. Ask for the scopes a program needs anyway, so it keeps working if the REST routes start to check them.

## The flow

`sign_in()` (Python) and `signIn()` (JavaScript) run these steps:

1. Make a PKCE code verifier (86 random URL-safe characters) and its S256 challenge, and a random `state`.
2. Start a one-shot web server on the loopback addresses (127.0.0.1, and ::1 where the computer has it) at `http://localhost:<port>/callback`. The port is 8765 unless `redirect_port` (`redirectPort`) says otherwise; 0 picks a free port, which only an authorization server that accepts any loopback port allows (Cognito doesn't).
3. Show the authorization URL: `response_type=code`, `client_id`, `redirect_uri`, `scope`, `state`, `code_challenge` and `code_challenge_method=S256`. Python opens it with the `webbrowser` module and prints it on stderr (`open_browser=False` only prints it). JavaScript prints it on stderr and opens it only with `openBrowser: true`. A function passed as `open_browser` (`openBrowser`) gets the URL instead.
4. The user signs in; Cognito redirects the browser to the local server with `code` and `state`. The server answers with a short page ("Sign-in refused" when the state isn't this sign-in's) and stops. Requests to other paths get a 404 and don't count. Each connection is served on its own and closed after 5 idle seconds, so a browser's spare connection can't hold up the redirect.
5. Refuse the answer unless its `state` matches (`OAuthError` with `error` `state_mismatch`), or if it carries an `error` such as `access_denied`. No answer within the timeout (300 s by default) is an `OAuthError` too.
6. Exchange the code at the token endpoint with `grant_type=authorization_code`, the same `redirect_uri` and the code verifier. A public app client sends its `client_id` in the form. A confidential one, given `client_secret` (`clientSecret`), also authenticates with HTTP Basic (`client_secret_basic`).
7. Keep the tokens in the session's token store.

## Keeping and renewing tokens

- **Renewal.** A session gives the access token to the client for every request. When the token expires within 60 seconds (`refresh_margin`, `refreshMarginSeconds`), it renews it first with `grant_type=refresh_token`. When API v4 answers 401, the client calls the session's `invalidate(token)` and asks again: the session renews, and the client sends the request once more. A second 401 is an `AuthenticationError`. Concurrent requests share one renewal.
- **Rotation.** Cognito returns a new refresh token at a renewal only when the app client rotates refresh tokens. The sessions keep it in place of the old one; otherwise they keep the old one.
- **Shared stores.** Before it renews, a session reads its store again. When another session (another program, or the other package) has saved newer tokens there, it takes those instead, so sessions that share a file don't spend each other's rotated refresh tokens.
- **Refused refresh token.** When the token endpoint answers `invalid_grant` (expired or revoked refresh token) and the store holds nothing newer, the session clears its store and raises `SignInRequiredError`, a kind of `OAuthError`. The program then calls `sign_in()` again.
- **Revoking.** `revoke()` sends the refresh token to the revocation endpoint, which also ends the access tokens issued with it, and clears the store. It needs token revocation turned on for the app client. If the sign-in service refuses or can't be reached, the tokens stay, so `revoke()` can be tried again. A session never clears a store that holds another app client's tokens.
- **Stores.** `MemoryTokenStore` (the default) keeps the tokens for the life of the session. `FileTokenStore(path)` keeps them in a JSON file with permissions 0600, in a folder it creates with 0700, replaced in one step on every save. Both packages use the same file format, so one file serves both: `client_id`, `issuer`, `access_token`, `expires_at` (Unix seconds), `refresh_token`, `id_token`, `token_type` and `scope`. A session ignores a file written for another client id or issuer. Any object with `load()`, `save(data)` and `clear()` can be a store, such as one backed by the system keychain.
- **Secrets.** Neither package logs a token. The `repr()` of `Tokens`, `StaticToken` and the sessions in Python, and `inspect()`, `String()` and `JSON.stringify()` of `Tokens` and `StaticToken` in JavaScript, show `***` instead.

`StaticToken(token)` (`new StaticToken(token)`) passes a token obtained some other way. It can't renew it.

## The app client

The flow needs an app client of the user pool that allows it. Its settings:

| Setting | Value |
|---|---|
| Client secret | None: a public client. Programs on users' computers can't keep a secret. |
| OAuth grant types | Authorization code grant |
| Allowed callback URLs | `http://localhost:8765/callback`, and any other port programs use |
| OpenID Connect scopes | `openid`, `email` |
| Custom scopes | `https://api.ionelectricity.com/v4/read`, `.../control`, `.../configure` |
| Identity providers | Cognito user pool |
| Token revocation | On |
| Refresh token rotation | Either; the packages handle both |

Cognito accepts `http://` callback URLs only for `localhost`, and compares the whole URL, port included, so each port a program uses needs its own entry. With the AWS CLI, a new client looks like this:

```
aws cognito-idp create-user-pool-client --region eu-central-1 \
  --user-pool-id eu-central-1_Fzbfyp34o --client-name ion-cloud \
  --no-generate-secret --supported-identity-providers COGNITO \
  --allowed-o-auth-flows-user-pool-client --allowed-o-auth-flows code \
  --allowed-o-auth-scopes openid email https://api.ionelectricity.com/v4/read \
      https://api.ionelectricity.com/v4/control https://api.ionelectricity.com/v4/configure \
  --callback-urls http://localhost:8765/callback \
  --explicit-auth-flows ALLOW_REFRESH_TOKEN_AUTH --enable-token-revocation
```

To add a callback URL to an existing client, use the Cognito console (App clients, then Login pages). `aws cognito-idp update-user-pool-client` resets every setting it isn't given, so it needs the client's full configuration.

## Open items for the owner

- **No public app client exists yet.** Until one does, both packages have no default client id: `client_id` (`clientId`) is required, and only someone who has created an app client with the settings above can sign in. When it exists, publish its client id (it isn't a secret) and consider making it the packages' default.
- Register the callback URLs that programs will use: at least `http://localhost:8765/callback`.
- Decide whether API v4's REST routes should check the token's scopes and audience; today they accept any access token of the pool.
- Decide whether to turn on refresh token rotation, and the token lifetimes (Cognito's defaults: one hour for access tokens, 30 days for refresh tokens).

The packages were tested against the fake Cognito in `cloud/simulator/fake_cloud.py`, not against the real user pool: see [WORKLOG.md](WORKLOG.md).
