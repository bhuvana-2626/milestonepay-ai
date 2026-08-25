from __future__ import annotations
 
import os
import textwrap
import traceback
from datetime import datetime
from typing import Optional
 
import streamlit as st
 
from backend.contract_parser import ContractParser, ContractParserError, Milestone
from backend.deliverable_checker import DeliverableChecker, DeliverableCheckerError
from backend.razorpay_service import (
    PayoutNotVerifiedError,
    RazorpayService,
    RazorpayServiceError,
)
 
try:
    import anthropic  # noqa: F401
    _ANTHROPIC_INSTALLED = True
except ImportError:
    _ANTHROPIC_INSTALLED = False
 
try:
    import razorpay  # noqa: F401
    _RAZORPAY_INSTALLED = True
except ImportError:
    _RAZORPAY_INSTALLED = False
 
 
st.set_page_config(
    page_title="MilestonePay AI",
    page_icon="◈",
    layout="wide",
    initial_sidebar_state="expanded",
)
 
SAMPLE_CONTRACT = textwrap.dedent(
    """
    Milestone 1: Backend API Development
    - Implement REST API endpoints for user authentication
    - Set up PostgreSQL database schema with migrations
    - Write unit tests with at least 80% coverage
    Payout: INR 25000
 
    Milestone 2: Frontend Dashboard
    - Build a responsive React dashboard
    - Integrate the dashboard with backend APIs
    - Pass a basic accessibility audit
    Payout: INR 30000
 
    Milestone 3: Deployment and Handover
    - Deploy the application to a production environment
    - Provide complete technical documentation
    - Conduct a knowledge transfer session with the client
    Payout: INR 15000
    """
).strip()
 
_BADGE_COLORS = {
    "green": ("#dcfce7", "#166534"),
    "red": ("#fee2e2", "#991b1b"),
    "amber": ("#fef3c7", "#92400e"),
    "indigo": ("#e0e7ff", "#3730a3"),
    "slate": ("#e2e8f0", "#334155"),
}
 
 
def _inject_css() -> None:
    st.markdown(
        """
        <style>
        @import url('https://fonts.googleapis.com/css2?family=Space+Grotesk:wght@500;600;700&family=IBM+Plex+Mono:wght@400;500&display=swap');
 
        html, body, [class*="css"] { font-family: 'Space Grotesk', sans-serif; }
        code, pre, .stCode { font-family: 'IBM Plex Mono', monospace !important; }
 
        .mp-header {
            padding: 1.4rem 1.8rem;
            border-radius: 14px;
            background: linear-gradient(135deg, #1e1b4b 0%, #312e81 55%, #4338ca 100%);
            color: #eef2ff;
            margin-bottom: 1.4rem;
        }
        .mp-header h1 { margin: 0; font-size: 1.65rem; font-weight: 700; letter-spacing: -0.02em; }
        .mp-header p { margin: 0.3rem 0 0 0; color: #c7d2fe; font-size: 0.92rem; }
 
        .mp-card {
            border: 1px solid #e2e8f0;
            border-radius: 12px;
            padding: 1rem 1.2rem;
            margin-bottom: 0.8rem;
            background: #ffffff;
        }
        .mp-card h4 { margin: 0 0 0.3rem 0; font-size: 1.02rem; }
        .mp-amount { font-family: 'IBM Plex Mono', monospace; font-weight: 600; color: #3730a3; }
 
        .mp-badge {
            display: inline-block;
            padding: 0.18rem 0.65rem;
            border-radius: 999px;
            font-size: 0.72rem;
            font-weight: 600;
            letter-spacing: 0.03em;
            text-transform: uppercase;
            margin-right: 0.35rem;
        }
        .mp-criterion { padding: 0.35rem 0; border-bottom: 1px dashed #e2e8f0; font-size: 0.9rem; }
        .mp-criterion:last-child { border-bottom: none; }
        </style>
        """,
        unsafe_allow_html=True,
    )
 
 
def badge(text: str, color: str = "slate") -> str:
    bg, fg = _BADGE_COLORS.get(color, _BADGE_COLORS["slate"])
    return f'<span class="mp-badge" style="background:{bg};color:{fg};">{text}</span>'
 
 
def log(message: str, level: str = "info") -> None:
    timestamp = datetime.now().strftime("%H:%M:%S")
    st.session_state.logs.append(f"[{timestamp}] {level.upper():<7} {message}")
 
 
def init_session_state() -> None:
    defaults = {
        "logs": [],
        "contract_result": None,
        "verifications": {},
        "contract_text_cache": "",
    }
    for key, value in defaults.items():
        if key not in st.session_state:
            st.session_state[key] = value
 
 
def reset_session() -> None:
    for key in ["contract_result", "verifications", "logs", "contract_text_cache"]:
        st.session_state.pop(key, None)
    init_session_state()
    log("Session reset.")
 
 
def render_sidebar() -> tuple[ContractParser, DeliverableChecker, RazorpayService, bool]:
    with st.sidebar:
        st.markdown("### ⚙ Configuration")
        offline_mode = st.toggle(
            "Offline / Mock Mode",
            value=True,
            help="When on, all API keys below are ignored and every service "
            "runs against its deterministic offline fallback.",
        )
 
        st.markdown("---")
        st.markdown("**Anthropic API Key**")
        anthropic_key = st.text_input(
            "Anthropic API Key",
            type="password",
            disabled=offline_mode,
            label_visibility="collapsed",
            placeholder="sk-ant-...",
        )
        st.caption("Powers contract parsing and deliverable verification.")
 
        st.markdown("---")
        st.markdown("**Razorpay Test Keys**")
        razorpay_key_id = st.text_input(
            "Razorpay Test Key ID",
            type="password",
            disabled=offline_mode,
            label_visibility="collapsed",
            placeholder="rzp_test_key_id",
        )
        razorpay_key_secret = st.text_input(
            "Razorpay Test Key Secret",
            type="password",
            disabled=offline_mode,
            label_visibility="collapsed",
            placeholder="rzp_test_key_secret",
        )
        st.caption("Test-mode credentials only. Live keys are never required.")
 
        st.markdown("---")
        st.markdown("**Service Status**")
 
        # Offline mode is authoritative: pass "" (not None) so the backend
        # never falls through to an ambient ANTHROPIC_API_KEY / RAZORPAY_*
        # environment variable. Passing None instead would let a key sitting
        # in .env silently go live even with the toggle on.
        if offline_mode:
            resolved_anthropic_key: Optional[str] = ""
            resolved_razorpay_id: Optional[str] = ""
            resolved_razorpay_secret: Optional[str] = ""
        else:
            resolved_anthropic_key = anthropic_key or None  # None => allow env fallback
            resolved_razorpay_id = razorpay_key_id or None
            resolved_razorpay_secret = razorpay_key_secret or None
 
        parser = ContractParser(api_key=resolved_anthropic_key)
        checker = DeliverableChecker(api_key=resolved_anthropic_key)
        razorpay_service = RazorpayService(
            key_id=resolved_razorpay_id,
            key_secret=resolved_razorpay_secret,
        )
 
        effective_anthropic_key = resolved_anthropic_key or (
            os.environ.get("ANTHROPIC_API_KEY") if not offline_mode else None
        )
        llm_live = bool(effective_anthropic_key) and _ANTHROPIC_INSTALLED
 
        st.markdown(
            badge("LLM: LIVE", "green") if llm_live else badge("LLM: MOCK / HEURISTIC", "amber"),
            unsafe_allow_html=True,
        )
        st.markdown(
            badge("RAZORPAY: LIVE", "green")
            if razorpay_service.is_live
            else badge("RAZORPAY: MOCK", "amber"),
            unsafe_allow_html=True,
        )
 
        if not offline_mode and (razorpay_key_id or razorpay_key_secret) and not _RAZORPAY_INSTALLED:
            st.warning("`razorpay` package not installed — falling back to mock mode.", icon="⚠")
 
        st.markdown("---")
        if st.button("Reset Session", use_container_width=True):
            reset_session()
            st.rerun()
 
        with st.expander("Execution Log (all events)"):
            st.code("\n".join(st.session_state.logs[-200:]) or "No events yet.", language="text")
 
    return parser, checker, razorpay_service, offline_mode
 
 
def render_contract_tab(parser: ContractParser) -> None:
    st.subheader("Parse a contract into structured milestones")
 
    source_choice = st.radio(
        "Contract source",
        ["Paste contract text", "Use sample contract"],
        horizontal=True,
        label_visibility="collapsed",
    )
 
    default_text = SAMPLE_CONTRACT if source_choice == "Use sample contract" else st.session_state.contract_text_cache
    contract_text = st.text_area(
        "Contract text",
        value=default_text,
        height=280,
        placeholder="Paste the full contract text here...",
        label_visibility="collapsed",
    )
    st.session_state.contract_text_cache = contract_text
 
    if st.button("Parse Contract", type="primary"):
        try:
            with st.spinner("Extracting milestones..."):
                result = parser.parse(contract_text)
            st.session_state.contract_result = result
            st.session_state.verifications = {}
            log(f"Contract parsed via {result.source} extraction ({len(result.milestones)} milestones).", "success")
            st.success(f"Extracted {len(result.milestones)} milestone(s) using {result.source.upper()} extraction.")
        except ContractParserError as exc:
            log(f"Contract parsing failed: {exc}", "error")
            st.error(str(exc))
        except Exception as exc:
            log(f"Unexpected error while parsing contract: {exc}", "error")
            st.error(f"Unexpected error: {exc}")
 
    result = st.session_state.contract_result
    if not result:
        st.info("Parse a contract above to see extracted milestones here.")
        return
 
    st.markdown("#### Extracted Milestones")
    st.markdown(badge(f"SOURCE: {result.source.upper()}", "indigo"), unsafe_allow_html=True)
 
    for milestone in result.milestones:
        st.markdown(
            f"""
            <div class="mp-card">
                <h4>{milestone.name}</h4>
                <span class="mp-amount">{milestone.payout_amount:,.2f} {milestone.currency}</span>
            </div>
            """,
            unsafe_allow_html=True,
        )
        with st.expander(f"Acceptance criteria — {milestone.name}", expanded=False):
            for criterion in milestone.criteria:
                st.markdown(f"- {criterion}")
 
 
def render_verification_tab(checker: DeliverableChecker) -> None:
    st.subheader("Submit and verify a deliverable against milestone criteria")
 
    result = st.session_state.contract_result
    if not result or not result.milestones:
        st.info("Parse a contract in the **Contract Setup** tab first.")
        return
 
    milestone_names = [m.name for m in result.milestones]
    selected_name = st.selectbox("Milestone", milestone_names)
    milestone: Milestone = next(m for m in result.milestones if m.name == selected_name)
 
    with st.expander("Acceptance criteria for this milestone", expanded=True):
        for criterion in milestone.criteria:
            st.markdown(f"- {criterion}")
 
    deliverable_input = st.text_area(
        "Deliverable — paste text/code, or provide a repo/file URL",
        height=180,
        placeholder="Paste the deliverable, or a URL such as https://github.com/org/repo",
    )
 
    if st.button("Run Verification", type="primary"):
        try:
            with st.spinner("Evaluating deliverable against acceptance criteria..."):
                check_result = checker.check(deliverable_input, milestone.criteria)
            st.session_state.verifications[selected_name] = check_result
            level = "success" if check_result.verified else "warning"
            log(
                f"Verification for '{selected_name}' via {check_result.source}: "
                f"verified={check_result.verified}.",
                level,
            )
        except DeliverableCheckerError as exc:
            log(f"Verification failed for '{selected_name}': {exc}", "error")
            st.error(str(exc))
        except Exception as exc:
            log(f"Unexpected error during verification: {exc}", "error")
            st.error(f"Unexpected error: {exc}")
 
    check_result = st.session_state.verifications.get(selected_name)
    if not check_result:
        st.caption("No verification run yet for this milestone.")
        return
 
    st.markdown("#### Result")
    source_badge = badge(f"{check_result.source.upper()} CHECK", "indigo")
    verdict_badge = badge("VERIFIED", "green") if check_result.verified else badge("NOT VERIFIED", "red")
    st.markdown(f"{source_badge} {verdict_badge}", unsafe_allow_html=True)
 
    for cr in check_result.criteria_results:
        icon = "✅" if cr.satisfied else "❌"
        st.markdown(
            f'<div class="mp-criterion">{icon} <strong>{cr.criterion}</strong><br>'
            f'<span style="color:#64748b;font-size:0.85rem;">{cr.reasoning}</span></div>',
            unsafe_allow_html=True,
        )
 
    st.markdown("**Summary**")
    st.write(check_result.summary)
 
 
def render_payout_tab(razorpay_service: RazorpayService) -> None:
    st.subheader("Trigger a gated Razorpay test payout")
 
    result = st.session_state.contract_result
    if not result or not result.milestones:
        st.info("Parse a contract in the **Contract Setup** tab first.")
        return
 
    milestone_names = [m.name for m in result.milestones]
    selected_name = st.selectbox("Milestone", milestone_names, key="payout_milestone_select")
    milestone: Milestone = next(m for m in result.milestones if m.name == selected_name)
 
    verification = st.session_state.verifications.get(selected_name)
    verified = bool(verification and verification.verified)
 
    status_cols = st.columns(3)
    with status_cols[0]:
        st.markdown("**Verification**")
        st.markdown(
            badge("VERIFIED", "green") if verified else badge("NOT VERIFIED", "red"),
            unsafe_allow_html=True,
        )
    with status_cols[1]:
        st.markdown("**Payout Gate**")
        st.markdown(
            badge("UNLOCKED", "green") if verified else badge("LOCKED", "red"),
            unsafe_allow_html=True,
        )
    with status_cols[2]:
        st.markdown("**Razorpay Mode**")
        st.markdown(
            badge("LIVE", "green") if razorpay_service.is_live else badge("MOCK", "amber"),
            unsafe_allow_html=True,
        )
 
    if not verification:
        st.warning(
            "This milestone has not been verified yet. Run verification in the "
            "**Deliverable Verification** tab before attempting a payout.",
            icon="⚠",
        )
    elif not verified:
        st.warning(
            "The last verification for this milestone did not pass. The payout "
            "gate will reject any order or payment link request until it does.",
            icon="⚠",
        )
 
    amount = st.number_input(
        "Payout amount",
        min_value=0.0,
        value=float(milestone.payout_amount),
        step=100.0,
    )
    currency = st.text_input("Currency", value=milestone.currency, max_chars=3)
 
    col_a, col_b = st.columns(2)
    with col_a:
        create_order_clicked = st.button("Create Razorpay Order", use_container_width=True)
    with col_b:
        create_link_clicked = st.button("Generate Payment Link", use_container_width=True, type="primary")
 
    if create_order_clicked:
        log(f"Attempting order creation for '{selected_name}' (verified={verified}).")
        try:
            order = razorpay_service.create_order(
                verified=verified,
                amount=amount,
                currency=currency,
                receipt=f"{selected_name.lower().replace(' ', '-')}",
                notes={"milestone": selected_name},
            )
            log(f"Order created: {order.order_id} ({'mock' if order.is_mock else 'live'}).", "success")
            st.success("Order created.")
            st.json(
                {
                    "order_id": order.order_id,
                    "amount_paise": order.amount_paise,
                    "currency": order.currency,
                    "status": order.status,
                    "mock": order.is_mock,
                }
            )
        except PayoutNotVerifiedError as exc:
            log(f"Order creation blocked: {exc}", "error")
            st.error(f"Payout blocked: {exc}")
        except RazorpayServiceError as exc:
            log(f"Order creation failed: {exc}", "error")
            st.error(str(exc))
        except Exception as exc:
            log(f"Unexpected error creating order: {exc}\n{traceback.format_exc(limit=2)}", "error")
            st.error(f"Unexpected error: {exc}")
 
    if create_link_clicked:
        log(f"Attempting payment link creation for '{selected_name}' (verified={verified}).")
        try:
            link = razorpay_service.create_payment_link(
                verified=verified,
                amount=amount,
                currency=currency,
                description=f"Payout for milestone: {selected_name}",
            )
            log(f"Payment link created: {link.link_id} ({'mock' if link.is_mock else 'live'}).", "success")
            st.success("Payment link created.")
            st.markdown(f"**Payment link:** [{link.short_url}]({link.short_url})")
            st.json(
                {
                    "link_id": link.link_id,
                    "short_url": link.short_url,
                    "amount_paise": link.amount_paise,
                    "currency": link.currency,
                    "status": link.status,
                    "mock": link.is_mock,
                }
            )
        except PayoutNotVerifiedError as exc:
            log(f"Payment link creation blocked: {exc}", "error")
            st.error(f"Payout blocked: {exc}")
        except RazorpayServiceError as exc:
            log(f"Payment link creation failed: {exc}", "error")
            st.error(str(exc))
        except Exception as exc:
            log(f"Unexpected error creating payment link: {exc}\n{traceback.format_exc(limit=2)}", "error")
            st.error(f"Unexpected error: {exc}")
 
    st.markdown("#### Execution Logs")
    st.code("\n".join(st.session_state.logs[-100:]) or "No events yet.", language="text")
 
 
def main() -> None:
    init_session_state()
    _inject_css()
 
    st.markdown(
        """
        <div class="mp-header">
            <h1>◈ MilestonePay AI</h1>
            <p>Contract parsing → deliverable verification → gated Razorpay test payouts</p>
        </div>
        """,
        unsafe_allow_html=True,
    )
 
    parser, checker, razorpay_service, _offline_mode = render_sidebar()
 
    tab1, tab2, tab3 = st.tabs(
        ["📄 Contract Setup", "✅ Deliverable Verification", "💸 Razorpay Payout Gate"]
    )
 
    with tab1:
        render_contract_tab(parser)
    with tab2:
        render_verification_tab(checker)
    with tab3:
        render_payout_tab(razorpay_service)
 
 
if __name__ == "__main__":
    main()
 
