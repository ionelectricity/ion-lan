# ion-cloud (work in progress)

Clients for the iON cloud API (API v4, `https://api.ionelectricity.com/v4`), from Python or JavaScript. They are the cloud counterparts of `ion-lan` in this repository: the same devices, reached through the user's iON account instead of the local network.

| Package | For | Folder |
|---|---|---|
| `ion-cloud` | Python 3.9 or newer | [python/](python/) |
| `@ionelectricity/cloud` | Node.js 18 or newer, with TypeScript types | [js/](js/) |

Neither package is published. They live in this folder until they get their own repository (`git subtree split --prefix=cloud`).

Sign-in is OAuth 2.1 (authorization code with PKCE) against the iON account's Cognito user pool, with the scopes in [docs/auth.md](docs/auth.md).
