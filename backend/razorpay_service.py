from __future__ import annotations
 
import logging
import os
import uuid
from dataclasses import dataclass
from typing import Optional
 
logger = logging.getLogger(__name__)
 
try:
    import razorpay
    _RAZORPAY_AVAILABLE = True
except ImportError:
    _RAZORPAY_AVAILABLE = False
 
 
class RazorpayServiceError(Exception):
    """Raised for Razorpay API failures or invalid payout parameters."""
 
 
class PayoutNotVerifiedError(RazorpayServiceError):
    """Raised when a payout is attempted without a verified deliverable."""
 
 
@dataclass(frozen=True)
class PayoutOrder:
    order_id: str
    amount_paise: int
    currency: str
    status: str
    is_mock: bool
 
 
@dataclass(frozen=True)
class PayoutLink:
    link_id: str
    short_url: str
    amount_paise: int
    currency: str
    status: str
    is_mock: bool
 
 
class RazorpayService:
    """Creates Razorpay test-mode orders and payment links, gated on verification."""
 
    def __init__(self, key_id: Optional[str] = None, key_secret: Optional[str] = None) -> None:
        self._key_id = key_id if key_id is not None else os.environ.get("RAZORPAY_TEST_KEY_ID")
        self._key_secret = (
            key_secret if key_secret is not None else os.environ.get("RAZORPAY_TEST_KEY_SECRET")
        )
        self._client: Optional["razorpay.Client"] = None
 
        if _RAZORPAY_AVAILABLE and self._key_id and self._key_secret:
            try:
                self._client = razorpay.Client(auth=(self._key_id, self._key_secret))
            except Exception as exc:
                logger.warning("Failed to initialize Razorpay client: %s", exc)
                self._client = None
        else:
            logger.info(
                "Razorpay client not initialized (missing package or credentials); "
                "operating in mock mode."
            )
 
    @property
    def is_live(self) -> bool:
        """True if a real Razorpay client is configured, False if running in mock mode."""
        return self._client is not None
 
    def create_order(
        self,
        verified: bool,
        amount: float,
        currency: str = "INR",
        receipt: Optional[str] = None,
        notes: Optional[dict] = None,
    ) -> PayoutOrder:
        """
        Creates a Razorpay order for a milestone payout.
 
        Raises PayoutNotVerifiedError if verified is False; no API call is
        made and no order is created in that case.
        """
        self._enforce_verified(verified)
        amount_paise = self._to_paise(amount)
 
        if self._client is None:
            return self._mock_order(amount_paise, currency)
 
        try:
            payload = {
                "amount": amount_paise,
                "currency": currency,
                "receipt": receipt or f"milestonepay-{uuid.uuid4().hex[:12]}",
                "notes": notes or {},
                "payment_capture": 1,
            }
            response = self._client.order.create(data=payload)
        except Exception as exc:
            raise RazorpayServiceError(f"Razorpay order creation failed: {exc}") from exc
 
        return PayoutOrder(
            order_id=response["id"],
            amount_paise=response["amount"],
            currency=response["currency"],
            status=response["status"],
            is_mock=False,
        )
 
    def create_payment_link(
        self,
        verified: bool,
        amount: float,
        currency: str = "INR",
        description: str = "",
        customer_name: Optional[str] = None,
        customer_email: Optional[str] = None,
        customer_contact: Optional[str] = None,
    ) -> PayoutLink:
        """
        Creates a Razorpay payment link for a milestone payout.
 
        Raises PayoutNotVerifiedError if verified is False; no API call is
        made and no link is created in that case.
        """
        self._enforce_verified(verified)
        amount_paise = self._to_paise(amount)
 
        if self._client is None:
            return self._mock_payment_link(amount_paise, currency)
 
        try:
            payload = {
                "amount": amount_paise,
                "currency": currency,
                "description": description,
                "customer": {
                    "name": customer_name or "",
                    "email": customer_email or "",
                    "contact": customer_contact or "",
                },
                "notify": {"sms": bool(customer_contact), "email": bool(customer_email)},
                "reminder_enable": True,
            }
            response = self._client.payment_link.create(payload)
        except Exception as exc:
            raise RazorpayServiceError(f"Razorpay payment link creation failed: {exc}") from exc
 
        return PayoutLink(
            link_id=response["id"],
            short_url=response["short_url"],
            amount_paise=response["amount"],
            currency=response["currency"],
            status=response["status"],
            is_mock=False,
        )
 
    @staticmethod
    def _enforce_verified(verified: bool) -> None:
        if not verified:
            raise PayoutNotVerifiedError(
                "Payout blocked: deliverable has not been verified (verified=False)."
            )
 
    @staticmethod
    def _to_paise(amount: float) -> int:
        if amount <= 0:
            raise RazorpayServiceError(f"Payout amount must be positive, got {amount}.")
        return round(amount * 100)
 
    @staticmethod
    def _mock_order(amount_paise: int, currency: str) -> PayoutOrder:
        return PayoutOrder(
            order_id=f"order_mock_{uuid.uuid4().hex[:14]}",
            amount_paise=amount_paise,
            currency=currency,
            status="created",
            is_mock=True,
        )
 
    @staticmethod
    def _mock_payment_link(amount_paise: int, currency: str) -> PayoutLink:
        link_id = f"plink_mock_{uuid.uuid4().hex[:14]}"
        return PayoutLink(
            link_id=link_id,
            short_url=f"https://rzp.io/i/mock-{link_id}",
            amount_paise=amount_paise,
            currency=currency,
            status="created",
            is_mock=True,
        )
 
