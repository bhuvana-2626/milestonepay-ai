MilestonePay AI

A small system that reads a contract, extracts its payment milestones, checks whether a submitted deliverable actually satisfies a milestone's acceptance criteria, and — only if that check passes — generates a Razorpay test-mode order or payment link.

The core idea: the LLM decides whether a deliverable looks correct; a separate, deterministic gate decides whether money moves. See DECISIONS.md for the reasoning behind that split.

System overview

Three backend modules, each with an LLM-backed primary path and a deterministic offline fallback, wired together by a Streamlit UI:

Module Responsibility Primary path Fallback
backend/contract_parser.py Extract milestones (name, criteria, payout amount) from contract text Claude, schema-constrained JSON Regex/heuristic block parser
backend/deliverable_checker.py Check a deliverable against a milestone's criteria Claude, per-criterion judgment Keyword-overlap scoring
backend/razorpay_service.py Create a Razorpay test order/payment link, gated on verification Razorpay Python SDK (test keys) Mock order/link generator
app.py Streamlit UI tying the three together — —
Visual flow
┌───────────────────┐ ┌────────────────────────┐ ┌───────────────────┐
│ Tab 1 │ │ Tab 2 │ │ Tab 3 │
│ Contract Setup │ │ Deliverable │ │ Payout Gate │
│ │ │ Verification │ │ │
│ paste / sample │──────► │ pick milestone, │──────► │ pick milestone, │
│ contract text │ Mile- │ paste text / code / URL │ verif- │ hit Create Order or│
│ │ stone[]│ │ ied? │ Generate Link │
└────────┬───────────┘ └────────────┬──────────────┘ └────────┬───────────┘
│ │ │
▼ ▼ ▼
ContractParser.parse() DeliverableChecker.check() RazorpayService
LLM ──► heuristic fallback LLM ──► heuristic fallback .create_order() /
returns Milestone[] returns verified: bool + .create_payment_link()
per-criterion reasoning \_enforce_verified(verified)
raises if verified=False
│
▼
live order / payment link
(or mock, clearly labeled) + execution log

The important arrow is the one into Tab 3: it carries a single bool, nothing else. The payout gate never sees the contract text, the deliverable content, or any LLM output directly.

Project structure
.
├── app.py
├── backend/
│ ├── contract_parser.py
│ ├── deliverable_checker.py
│ └── razorpay_service.py
├── requirements.txt
├── .env.example
├── README.md
└── DECISIONS.md
Installation
bash

# 1. Get the files into a project directory with the structure above.

# 2. Create and activate a virtual environment.

python3 -m venv venv
source venv/bin/activate # Windows: venv\Scripts\activate

# 3. Install dependencies.

pip install -r requirements.txt

# 4. (Optional) Configure credentials.

cp .env.example .env

# then fill in ANTHROPIC_API_KEY / RAZORPAY_TEST_KEY_ID / RAZORPAY_TEST_KEY_SECRET

Step 4 is optional — the app runs fully offline with no keys at all, using the heuristic/mock fallbacks in every module.

Running
bash
streamlit run app.py

Streamlit will print a local URL, typically http://localhost:8501. Open it in a browser.

Configuration

Everything is controlled from the sidebar, live, without restarting the app:

Offline / Mock Mode (default: on) — when on, every service runs on its deterministic fallback regardless of any keys in .env or typed into the sidebar. This toggle is authoritative; see DECISIONS.md §3 for why.
Anthropic API Key — enables LLM-based contract parsing and deliverable verification when Offline Mode is off.
Razorpay Test Key ID / Secret — enables real calls to Razorpay's test-mode API when Offline Mode is off. Only ever use test keys here.
If a field is left blank with Offline Mode off, the app falls back to the corresponding environment variable from .env.
Live/mock status for both the LLM and Razorpay are shown as badges in the sidebar at all times.
Demo walkthrough

This walks through the app exactly as shipped, using the built-in sample contract, entirely in Offline/Mock Mode — no API keys required.

Launch the app with streamlit run app.py. Leave "Offline / Mock Mode" on in the sidebar. You'll see LLM: MOCK / HEURISTIC and RAZORPAY: MOCK badges.
Tab 1 — Contract Setup. Select "Use sample contract" — this loads a three-milestone software contract (Backend API Development, Frontend Dashboard, Deployment and Handover, each with bullet-point criteria and an INR payout amount). Click Parse Contract. You'll see a SOURCE: HEURISTIC badge and three milestone cards, each with its payout amount and an expandable criteria list.
Tab 2 — Deliverable Verification. Pick a milestone, e.g. "Backend API Development." Paste in a deliverable description — for a quick pass, include the actual criteria terms (e.g. mention "REST API endpoints," "authentication," "PostgreSQL," "unit tests," "80% coverage"); for a quick fail, paste something unrelated. Click Run Verification. You'll get a HEURISTIC CHECK badge, an overall VERIFIED or NOT VERIFIED badge, and a ✅/❌ line per criterion with its reasoning.
Tab 3 — Razorpay Payout Gate. Select the same milestone. The Verification and Payout Gate badges reflect whatever Tab 2 produced — NOT VERIFIED / LOCKED if it failed, VERIFIED / UNLOCKED if it passed. Try clicking Create Razorpay Order or Generate Payment Link in both states:
If not verified, the call is rejected with a Payout blocked: error, and the rejection is written to the execution log at the bottom of the tab — the gate is enforced by the backend, not just by disabling a button.
If verified, you'll get a mock order or payment link (clearly labeled mock: true) along with its ID, amount in paise, and status.
Try it with real keys. Turn off Offline/Mock Mode, paste in an Anthropic key and Razorpay test keys, and repeat steps 2–4. Parsing and verification will now show LLM / SOURCE: LLM badges, and successful payouts will create real objects in your Razorpay test dashboard (mock: false).
Inspect the log. The sidebar's "Execution Log" expander (and Tab 3's own log panel) show every parse, verification, and payout attempt with a timestamp — including blocked attempts — for a full audit trail of the session.
