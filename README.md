# Internal Services V2

Unified internal web interface consolidating multiple tools into a single Flask application
with dropdown navigation. Deployed on an on-prem server behind IIS (HTTPS via internal AD CS certificate).

---

## Tech Stack

- **Backend:** Flask (Python) + Waitress (production WSGI)
- **Frontend:** Jinja2 templates + Tailwind CSS (CDN)
- **Scheduler:** APScheduler (BackgroundScheduler)
- **Auth:** itsdangerous signed tokens, Werkzeug password hashing
- **Email:** SMTP2GO API

---

## Tabs / Sections

| Section | Description |
|---|---|
| Retail Inventory Manager | Live SKU inventory synced from Fishbowl. Manual and automated sync modes. |
| Retail Promo Manager | Promo code management — create, edit, activate/deactivate discount codes. |
| Various Services | Scheduled internal reports and health checks (On-Time Performance, Tax System Health, Vendor Tracker, WIP Update). |
| Intuiflow | Automated Fishbowl work order pipeline — import pending orders, update/close work orders, upload FB files. Full and partial sync modes with scheduling. |
| Digital Signage | Slideshow management — create/control slideshows, media upload, dedicated preview pages, Google Sheets embed views. |
| Digital Routing Card Manager | QR routing cards for shop-floor batches. Admins register cards and assign them to Intuiflow work orders (one card per batch). Scanning a card opens the **operator portal** (when switched on), where operators record starts, completions, receives, scrap and undos straight into Intuiflow, and close the work order. Includes an activity log with email notifications, and admin and operator how-to guides. With the portal off, scans redirect to the work order in Intuiflow. |
| Settings | User management — invite, deactivate, reactivate, access control. Update & Restart button to pull latest changes and restart the service via NSSM. |

---

## Local Development Setup

**Prerequisites:** Python 3.11+, pip

```bash
# 1. Clone the repo
git clone <repo-url>
cd INTERNAL_SERVICES_V2

# 2. Create and activate virtual environment
python -m venv .venv
.venv\Scripts\activate        # Windows
# source .venv/bin/activate   # macOS/Linux

# 3. Install dependencies
pip install -r requirements.txt
pip install -e ./API_Service_Network

# 4. Create .env file (see Environment Variables section below)

# 5. Run the dev server
python app.py
```

App runs at `http://localhost:5000`. Default login: `admin / changeme`.

---

## Production Deployment

```bash
cd C:\Apps\INTERNAL_SERVICES_V2
.venv\Scripts\python serve.py
```

Waitress binds to `127.0.0.1:5000` with 16 worker threads (sized for ~50 always-on routing portal
kiosks, which refresh every 30 seconds and wait on Intuiflow each time). IIS sits in front, terminates
TLS, and proxies HTTPS traffic to Flask.

The app is managed as a Windows service via NSSM.

---

## Environment Variables

Create a `.env` file at the project root (never commit this file):

```
SECRET_KEY=<random 32+ char string>
ADMIN_EMAIL=<email for error alerts>
SENDER_EMAIL=<from address for outgoing emails>
SMTP2GO_API_KEY=<your smtp2go api key>

FISHBOWL_SERVER_ADDRESS=localhost
FISHBOWL_PROD_PORT=<port>
FISHBOWL_TEST_PORT=<port>
FISHBOWL_APP_NAME=<app name>
FISHBOWL_APP_DESCRIPTION=<description>
FISHBOWL_APP_ID=<id>
FISHBOWL_USERNAME=<username>
FISHBOWL_PASSWORD=<password>
FISHBOWL_COMPANY_NAME=<company name>

INTUIFLOW_PROD_ADDRESS=<url>
INTUIFLOW_PROD_TOKEN=<token>
INTUIFLOW_TEST_ADDRESS=<url>
INTUIFLOW_TEST_TOKEN=<token>
INTUIFLOW_USE_TEST=True            # True = Intuiflow TEST site, False = production

# Digital Routing Card Manager
INTUIFLOW_WORKORDER_BASE_URL=<Intuiflow work order page URL>
INTUIFLOW_LOCATION=<location>
CARD_HOST_BASE_URL=https://RWAS01
INTUIFLOW_TIMEZONE=America/Los_Angeles   # optional; plant time zone of Intuiflow's dates
ROUTING_PORTAL_POLL_SECONDS=30           # optional; how often an open portal page refreshes
ROUTING_PORTAL_DETAIL_TTL_SECONDS=60     # optional; cache time for Intuiflow work order details
```

All variables have fallback defaults so the app will start without a `.env` (credentials
will not function until real values are provided).

**Routing portal and `INTUIFLOW_USE_TEST`:** the operator portal posts real transactions
(start, complete, receive, void, close) to whichever Intuiflow site `INTUIFLOW_USE_TEST` selects —
the same one the Intuiflow sync uses. The portal is switched on and off from the Portal Settings
card on the Routing Cards page and starts **off** on a new install. (The retired
`ROUTING_PORTAL_ENABLED` variable is read once, on first start, to seed that switch — leave it unset
or `False`.)

### Files not in git

These are gitignored and must be copied onto a new machine by hand:

- `.env`
- All `.sql` queries: `API_Service_Network/src/common/Clients/Fishbowl/Queries/`,
  `API_Service_Network/Intuiflow/queries/`, `API_Service_Network/VariousInternalServices/Queries/`
- Email images: `API_Service_Network/src/common/Clients/Email/sources/` (`radian_header.png`,
  `radian_footer.jpg`) — without them branded notification emails fail
- `API_Service_Network/src/common/Clients/Google/credentials.json`

---

## Project Structure

```
INTERNAL_SERVICES_V2/
├── app.py                         ← Flask entry point (dev)
├── serve.py                       ← Waitress entry point (production)
├── config.py                      ← All env-based config (single source of truth)
├── user_store.py                  ← UserStore class — all reads/writes to credentials.json
├── update_and_restart_service.bat ← Stops NSSM, pulls latest GitHub changes, restarts NSSM
├── blueprints/                    ← One blueprint per section (auth, retail, promo, services, settings, signage, intuiflow, routing_cards)
├── templates/                     ← Jinja2 templates, namespaced per section
├── static/js/                     ← Frontend JS (retail.js, promo.js, services.js, signage.js, intuiflow.js, routing_cards.js, routing_portal.js, rc_dialog.js)
└── API_Service_Network/
    ├── src/common/              ← Shared API clients (Fishbowl, Email, Google, Intuiflow, etc.) + Utils (EmailTemplate, Logging)
    ├── RetailInventoryManager/  ← InventoryData, Logger, FishbowlSync classes
    ├── RetailPromoManager/      ← PromoData, PromoLog, PromoManager classes
    ├── VariousInternalServices/ ← Service scripts + scheduler config
    ├── Intuiflow/               ← 4 call stack modules + IntuiflowConfig/IntuiflowLog
    └── DigitalRoutingCardManager/ ← CardData, PortalConfig, portal logic, activity log, notification emails
```

---

## Auth & Access Control

- Users stored in `credentials.json` (hashed passwords, per-section access levels)
- Access levels: `none`, `read`, `write` — per section per user
- Invite flow: Settings page → signed email link → user sets password → account activated
- Password reset: `/forgot-password` → signed email link (1h expiry) → `/reset-password/<token>`
- First run seeds `credentials.json` with `admin / changeme` — **change this immediately**

---

## Auto-created Files

These files are excluded from git and created automatically on first run:

| File | Contents |
|---|---|
| `credentials.json` | User store (seeded with `admin / changeme`) |
| `API_Service_Network/RetailInventoryManager/data.json` | SKU data + RIM config |
| `API_Service_Network/RetailInventoryManager/log.json` | Error log + audit log |
| `API_Service_Network/RetailPromoManager/promo_data.json` | Promo code store |
| `API_Service_Network/RetailPromoManager/promo_log.json` | Promo run history |
| `API_Service_Network/VariousInternalServices/services_config.json` | Service schedule + run state |
| `API_Service_Network/VariousInternalServices/services_log.json` | Service run history |
| `API_Service_Network/Intuiflow/intuiflow_config.json` | Pipeline/module config (schedule, notify, last_run) |
| `API_Service_Network/Intuiflow/intuiflow_log.json` | Pipeline/module run history |
| `API_Service_Network/DigitalRoutingCardManager/routing_cards.json` | Card pool, assignments, portal-only saved counts. Card replacement history lives only here |
| `API_Service_Network/DigitalRoutingCardManager/routing_cards.backup.json` | Nightly copy of `routing_cards.json` (00:15) — a single file, overwritten each night. To restore: stop the service, copy it over `routing_cards.json`, start the service |
| `API_Service_Network/DigitalRoutingCardManager/routing_portal_config.json` | Portal on/off, welcome pop-up, operators, excluded operations, reason codes |
| `API_Service_Network/DigitalRoutingCardManager/routing_cards_log.json` | Routing card activity log (2-week retention) + notification settings |
