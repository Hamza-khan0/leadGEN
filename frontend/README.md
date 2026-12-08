# LeadGEN dashboard

The dashboard reads the existing FastAPI and SQLite backend. It lists canonical leads with cursor pagination and filters for search, campaign, exact source URL, and last-seen date. Lead detail includes public contacts, source observations, the saved summary and draft, and the WhatsApp package. Campaign detail includes its schedule, preparation handoffs, run counts, and per-source outcomes. Delivery history shows package text, destination, status, and receipts.

Settings are scoped to the selected WhatsApp chat. Each switch updates only its own agent. When both are off, new packages contain the lead details and sources. A change applies when a new lead enters packaging. Existing packages keep their saved content.

## Start locally

Use Node.js 22.12 or later and Python 3.11.5 or later for the backend. Start FastAPI on `127.0.0.1` using the project setup and start any workers needed for new data. The dashboard can inspect existing SQLite records while the workers are stopped. [Backend setup](../workflow.md#run-the-connected-backend)

Run these PowerShell commands from the project root. The gateway reads the internal API token and chat allowlist from the root `.env` at startup. FastAPI reads the same file.

```powershell
Set-Location frontend
npm ci
npm run build
npm start
```

Open the dashboard and sign in with your account email and password. [Local dashboard](http://127.0.0.1:4173)

| Setting | Purpose |
| --- | --- |
| `LEADGEN_DASHBOARD_EMAIL` and `LEADGEN_DASHBOARD_PASSWORD` | Optional fallback credentials if no saved account exists |
| `LEADGEN_DASHBOARD_PORT` | Local dashboard port, default `4173` |
| `LEADGEN_DASHBOARD_API_URL` | FastAPI loopback URL, default `http://127.0.0.1:8000` |
| `LEADGEN_WHATSAPP_TOKEN` | The existing internal FastAPI bearer token |
| `LEADGEN_WHATSAPP_CHATS` | The same authorized WhatsApp IDs configured in FastAPI |

Create the local account with `npm run account:create` from the frontend folder if the account file is missing. Pass a different email after `--` to choose another sign-in address. The command prints the generated password once and refuses to overwrite an existing account. The gateway stores the email, a random salt, and a scrypt hash under `.runtime/dashboard-account.json`. The sign-in email can be a label for the local account.

The Node gateway serves the built dashboard and a fixed set of same-origin data routes. It attaches the internal bearer token server-side. FastAPI verifies that the gateway and backend chat scopes match. Browser sessions expire after eight hours and are cleared when the gateway stops. Sign-in throttling, an HTTP-only same-site cookie, origin checks for writes, security headers, and a loopback-only listener protect the local workspace. The gateway exposes read operations and updates to the two agent settings. WhatsApp send, claim, and reconciliation operations stay on the internal API.

Rebuild after changing the React code. The committed lockfile keeps dependency installation repeatable. The production build includes the TypeScript check.
