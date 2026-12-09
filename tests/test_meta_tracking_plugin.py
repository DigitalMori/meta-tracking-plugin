"""Meta Tracking plugin: hashing, Purchase events, Conversions API client, outbox delivery and HTTP endpoints.

Run from a ZenShop checkout (it needs ZenShop's conftest and database fixtures):
install the plugin as app/plugins/meta_tracking, copy this file into ZenShop/tests/ and run pytest.
"""

import hashlib
import uuid
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from typing import Any, Dict, List, Optional

import httpx
import pytest
from starlette.testclient import TestClient

from app.core.collaborators import get_password_hasher
from app.core.consent import CONSENT_COOKIE, ConsentState, purposes_fingerprint
from app.core.events import event_bus
from app.core.plugins import plugin_manager
from app.core.security import create_access_token
from app.db.models import OrderItemORM, OrderORM, RoleORM, UserORM
from app.main import app
from app.plugins.meta_tracking import runtime
from app.plugins.meta_tracking.capi_client import ConversionsApiClient, ConversionsApiError, SendResult
from app.plugins.meta_tracking.config import (
    ACCESS_TOKEN_KEY,
    BROWSER_EVENTS_KEY,
    PIXEL_ID_KEY,
    SERVER_EVENTS_KEY,
    TEST_EVENT_CODE_KEY,
    MetaTrackingConfig,
)
from app.plugins.meta_tracking.dispatcher import MAX_ATTEMPTS, OutboxDispatcher, retry_delay
from app.plugins.meta_tracking.events import build_purchase_event, build_test_event, purchase_event_id
from app.plugins.meta_tracking.models import MetaTrackingEventORM, MetaTrackingVisitorORM
from app.plugins.meta_tracking.plugin import MetaTrackingPlugin
from app.plugins.meta_tracking.repository import CLAIM_LEASE, EventOutboxRepository
from app.plugins.meta_tracking.user_data import build_user_data, sha256
from app.plugins.meta_tracking.worker import BATCH_SIZE, BackgroundFlusher
from tests.conftest import ADMIN_HEADERS, TestingSessionLocal

PIXEL_ID = "123456789012345"
TOKEN = "EAAB-test-access-token"
API = "/api/v1/plugins/meta_tracking"
NOW = datetime(2026, 11, 25, 12, 0, tzinfo=timezone.utc)


def _h(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()


def _set_extra(values: Dict[str, Any]) -> None:
    from app.controllers.settings import SettingsController

    with TestingSessionLocal() as db:
        s = SettingsController(db=db).get_or_create_settings()
        extra = dict(s.extra_settings or {})
        for key, value in values.items():
            if value is None:
                extra.pop(key, None)
            else:
                extra[key] = value
        s.extra_settings = extra
        db.commit()


@pytest.fixture
def configured(monkeypatch):
    _set_extra({PIXEL_ID_KEY: PIXEL_ID, ACCESS_TOKEN_KEY: TOKEN})
    kicks: List[int] = []
    monkeypatch.setattr(runtime, "request_delivery", lambda: kicks.append(1))
    yield kicks
    _set_extra({PIXEL_ID_KEY: None, ACCESS_TOKEN_KEY: None, TEST_EVENT_CODE_KEY: None, BROWSER_EVENTS_KEY: None, SERVER_EVENTS_KEY: None})


def _order(**overrides) -> SimpleNamespace:
    data = dict(
        id=7, order_number="ORD-1001", user_id=42, channel="online", total_amount=59.9, base_currency="eur",
        customer_email=" Ada@Example.COM ", customer_first_name="Ada", customer_last_name="Lovelace",
        shipping_name="Ada Lovelace", shipping_phone="+39 333 123 4567", shipping_email=None,
        shipping_city="Reggio Emilia", shipping_postal_code="42 100",
        items=[SimpleNamespace(product_id=3, unit_price=19.95, quantity=2), SimpleNamespace(product_id=None, unit_price=1, quantity=1),
               SimpleNamespace(product_id=8, unit_price=20.0, quantity=1)],
    )
    data.update(overrides)
    return SimpleNamespace(**data)


# ---------- configuration ----------

def test_config_requires_a_numeric_pixel_and_a_token():
    assert not MetaTrackingConfig.from_settings({}).pixel_ready
    assert not MetaTrackingConfig.from_settings({PIXEL_ID_KEY: "abc123"}).pixel_ready
    config = MetaTrackingConfig.from_settings({PIXEL_ID_KEY: f" {PIXEL_ID} ", ACCESS_TOKEN_KEY: TOKEN})
    assert config.pixel_ready and config.conversions_api_ready
    off = MetaTrackingConfig.from_settings({PIXEL_ID_KEY: PIXEL_ID, ACCESS_TOKEN_KEY: TOKEN, BROWSER_EVENTS_KEY: False, SERVER_EVENTS_KEY: "false"})
    assert not off.pixel_ready and not off.conversions_api_ready


def test_access_token_setting_is_encrypted_and_masked_by_the_core():
    from app.core.security.sensitive import is_sensitive_key
    assert is_sensitive_key(ACCESS_TOKEN_KEY)


# ---------- customer data ----------

def test_user_data_is_normalized_and_hashed():
    visitor = SimpleNamespace(fbp="fb.1.1700000000000.123", fbc=None, client_ip="203.0.113.9", user_agent="UA")
    data = build_user_data(_order(), visitor)
    assert data["em"] == [_h("ada@example.com")]
    assert data["ph"] == [_h("393331234567")]
    assert data["fn"] == [_h("ada")] and data["ln"] == [_h("lovelace")]
    assert data["ct"] == [_h("reggioemilia")] and data["zp"] == [_h("42100")]
    assert data["external_id"] == [_h("42")]
    assert data["fbp"] == visitor.fbp and data["client_ip_address"] == "203.0.113.9" and data["client_user_agent"] == "UA"
    assert "fbc" not in data
    flat = repr(data).lower()
    assert "ada@example.com" not in flat and "lovelace" not in flat and "3331234567" not in flat


def test_user_data_falls_back_to_the_shipping_name():
    data = build_user_data(_order(customer_first_name=None, customer_last_name=None, shipping_name="Grace B. Hopper"))
    assert data["fn"] == [_h("grace")] and data["ln"] == [_h("hopper")]


# ---------- events ----------

def test_purchase_event():
    event = build_purchase_event(_order(), None, "USD", NOW, "https://shop.example/checkout")
    assert event["event_name"] == "Purchase" and event["event_id"] == "order-ORD-1001"
    assert event["event_time"] == int(NOW.timestamp()) and event["action_source"] == "website"
    custom = event["custom_data"]
    assert custom["currency"] == "EUR" and custom["value"] == 59.9 and custom["order_id"] == "ORD-1001"
    assert custom["content_type"] == "product_group" and custom["content_ids"] == ["3", "8"]
    assert custom["contents"] == [{"id": "3", "quantity": 2, "item_price": 19.95}, {"id": "8", "quantity": 1, "item_price": 20.0}]
    assert custom["num_items"] == 3


def test_in_store_sales_are_not_sent():
    assert build_purchase_event(_order(channel="pos"), None, "EUR", NOW, "u") is None


# ---------- Conversions API client ----------

def _client(handler, **config) -> ConversionsApiClient:
    cfg = MetaTrackingConfig(pixel_id=PIXEL_ID, access_token=TOKEN, **config)
    return ConversionsApiClient(cfg, http=httpx.Client(transport=httpx.MockTransport(handler)))


def test_client_posts_events_to_the_pixel():
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["url"], seen["body"] = str(request.url), request.read()
        return httpx.Response(200, json={"events_received": 1, "fbtrace_id": "abc"})

    result = _client(handler).send([{"event_name": "Purchase"}], test_event_code="TEST123")
    assert result == SendResult(events_received=1, fbtrace_id="abc")
    assert f"/v24.0/{PIXEL_ID}/events" in seen["url"] and "access_token=" in seen["url"]
    assert b'"test_event_code":"TEST123"' in seen["body"].replace(b" ", b"")


@pytest.mark.parametrize("status,body,retryable", [
    (400, {"error": {"code": 100, "message": "Invalid parameter"}}, False),
    (400, {"error": {"code": 17, "message": "User request limit reached"}}, True),
    (429, {}, True),
    (503, {}, True),
])
def test_client_classifies_errors(status, body, retryable):
    with pytest.raises(ConversionsApiError) as info:
        _client(lambda r: httpx.Response(status, json=body)).send([{}])
    assert info.value.retryable is retryable
    assert TOKEN not in str(info.value)


def test_client_error_includes_meta_user_detail():
    body = {"error": {"code": 100, "message": "Invalid parameter", "error_user_msg": "client_ip_address is required"}}
    with pytest.raises(ConversionsApiError) as info:
        _client(lambda r: httpx.Response(400, json=body)).send([{}])
    assert "client_ip_address is required" in str(info.value)


def test_test_event_carries_ip_and_user_agent():
    event = build_test_event(datetime(2026, 1, 1, tzinfo=timezone.utc), "https://shop.test/", "203.0.113.7", "Mozilla/5.0")
    assert event["user_data"] == {"client_ip_address": "203.0.113.7", "client_user_agent": "Mozilla/5.0"}
    fallback = build_test_event(datetime(2026, 1, 1, tzinfo=timezone.utc), "https://shop.test/", "unknown", None)
    assert fallback["user_data"] == {"client_user_agent": "ZenShop test event"}


def test_test_event_code_drops_the_copied_label():
    assert MetaTrackingConfig.from_settings({TEST_EVENT_CODE_KEY: "test_event_code: TEST920"}).test_event_code == "TEST920"
    assert MetaTrackingConfig.from_settings({TEST_EVENT_CODE_KEY: " TEST920 "}).test_event_code == "TEST920"


def test_network_errors_are_retryable():
    def handler(request):
        raise httpx.ConnectError("down")

    with pytest.raises(ConversionsApiError) as info:
        _client(handler).send([{}])
    assert info.value.retryable


# ---------- outbox and delivery ----------

@pytest.fixture
def db():
    session = TestingSessionLocal()
    session.query(MetaTrackingEventORM).delete()
    session.commit()
    yield session
    session.query(MetaTrackingEventORM).delete()
    session.commit()
    session.close()


def test_enqueue_is_idempotent(db):
    outbox = EventOutboxRepository(db)
    assert outbox.enqueue("order-X", "Purchase", {"a": 1}, order_id=1)
    assert not outbox.enqueue("order-X", "Purchase", {"a": 2}, order_id=1)
    db.commit()
    assert db.query(MetaTrackingEventORM).count() == 1


def test_claimed_events_are_leased(db):
    outbox = EventOutboxRepository(db)
    outbox.enqueue("order-L", "Purchase", {}, order_id=1)
    db.commit()
    now = datetime.now(timezone.utc)
    assert len(outbox.claim_due(now, 10)) == 1
    db.commit()
    assert outbox.claim_due(now, 10) == []  # another worker cannot take it
    assert len(outbox.claim_due(now + CLAIM_LEASE + timedelta(seconds=1), 10)) == 1  # the first worker died


class _FakeClient:
    def __init__(self, errors: Optional[List[Optional[ConversionsApiError]]] = None):
        self.errors = list(errors or [])
        self.sent: List[Dict[str, Any]] = []

    def send(self, events, test_event_code=""):
        error = self.errors.pop(0) if self.errors else None
        if error:
            raise error
        self.sent.extend(events)
        return SendResult(events_received=len(events))


def _dispatch(db, client, now) -> Any:
    return OutboxDispatcher(EventOutboxRepository(db), client, db.commit, clock=lambda: now).flush()


def test_delivery_success_retry_and_discard(db):
    outbox = EventOutboxRepository(db)
    for name in ("ok", "flaky", "bad"):
        outbox.enqueue(f"order-{name}", "Purchase", {"event_id": f"order-{name}"})
    db.commit()
    client = _FakeClient([None, ConversionsApiError("busy", retryable=True), ConversionsApiError("invalid", retryable=False)])
    now = datetime.now(timezone.utc)

    stats = _dispatch(db, client, now)
    assert (stats.sent, stats.retried, stats.discarded) == (1, 1, 1)
    rows = {e.event_id: e for e in db.query(MetaTrackingEventORM).all()}
    assert rows["order-ok"].status == "sent" and rows["order-ok"].sent_at is not None
    assert rows["order-flaky"].status == "pending" and rows["order-flaky"].attempts == 1
    assert rows["order-bad"].status == "discarded" and "invalid" in rows["order-bad"].last_error

    assert _dispatch(db, _FakeClient(), now).sent == 0  # not due yet (backoff)
    later = now + retry_delay(1) + timedelta(seconds=1)
    assert _dispatch(db, _FakeClient(), later).sent == 1


def test_events_are_discarded_after_the_last_attempt(db):
    outbox = EventOutboxRepository(db)
    outbox.enqueue("order-max", "Purchase", {})
    db.commit()
    db.query(MetaTrackingEventORM).update({"attempts": MAX_ATTEMPTS - 1})
    db.commit()
    stats = _dispatch(db, _FakeClient([ConversionsApiError("busy", retryable=True)]), datetime.now(timezone.utc))
    assert stats.discarded == 1


def test_retry_delay_grows_and_is_capped():
    assert retry_delay(1) == timedelta(minutes=1) and retry_delay(3) == timedelta(minutes=4)
    assert retry_delay(30) == timedelta(hours=6)


def test_worker_drains_full_batches_and_survives_errors():
    calls = []

    def flush(limit):
        calls.append(limit)
        if len(calls) == 3:
            raise RuntimeError("db down")
        return SimpleNamespace(sent=BATCH_SIZE, retried=0, discarded=0)

    BackgroundFlusher(flush).run_once()
    assert len(calls) == 3


# ---------- Purchase tracking on the real event bus ----------

def _customer(db, consenting: bool = True) -> UserORM:
    role = db.query(RoleORM).filter_by(name="customer").first()
    user = UserORM(email=f"mt-{uuid.uuid4().hex[:8]}@example.com", first_name="Ada", last_name="Lovelace",
                   password=get_password_hasher().hash("Secret-Passw0rd!"), role_id=role.id, is_active=True)
    db.add(user)
    db.flush()
    if consenting:
        db.add(MetaTrackingVisitorORM(user_id=user.id, fbp="fb.1.1700000000000.42", client_ip="203.0.113.1", user_agent="UA"))
    db.commit()
    return user


def _paid_order(db, user: UserORM, channel: str = "online") -> OrderORM:
    order = OrderORM(order_number=f"ORD-MT-{uuid.uuid4().hex[:8]}", user_id=user.id, status="pending",
                     total_amount=25.0, shipping_address="Via Roma 1", shipping_city="Milano", channel=channel)
    db.add(order)
    db.flush()
    db.add(OrderItemORM(order_id=order.id, product_id=1, product_name="Thing", unit_price=12.5, quantity=2, total_price=25.0))
    db.commit()
    return order


def _queued(order_number: str) -> Optional[MetaTrackingEventORM]:
    with TestingSessionLocal() as db:
        return db.query(MetaTrackingEventORM).filter_by(event_id=purchase_event_id(order_number)).first()


def test_paid_order_of_a_consenting_customer_is_queued_once(configured, db):
    order = _paid_order(db, _customer(db))
    for _ in range(2):  # e.g. processing -> shipped -> processing again
        event_bus.publish("order.status_changed", order_id=order.id, old_status="pending", new_status="processing")
    queued = _queued(order.order_number)
    assert queued is not None and queued.status == "pending"
    assert queued.payload["custom_data"]["value"] == 25.0
    assert queued.payload["user_data"]["fbp"] == "fb.1.1700000000000.42"
    assert len(configured) == 1  # delivery requested once


def test_nothing_is_queued_without_consent_payment_or_configuration(configured, db):
    order = _paid_order(db, _customer(db, consenting=False))
    event_bus.publish("order.status_changed", order_id=order.id, old_status="pending", new_status="processing")
    assert _queued(order.order_number) is None

    consenting_order = _paid_order(db, _customer(db))
    event_bus.publish("order.status_changed", order_id=consenting_order.id, old_status="pending", new_status="shipped")
    assert _queued(consenting_order.order_number) is None

    pos_order = _paid_order(db, _customer(db), channel="pos")
    event_bus.publish("order.status_changed", order_id=pos_order.id, old_status="pending", new_status="processing")
    assert _queued(pos_order.order_number) is None

    _set_extra({SERVER_EVENTS_KEY: False})
    event_bus.publish("order.status_changed", order_id=consenting_order.id, old_status="shipped", new_status="processing")
    assert _queued(consenting_order.order_number) is None


def test_subscription_is_idempotent():
    MetaTrackingPlugin()
    MetaTrackingPlugin()
    handlers = event_bus._subscribers.get("order.status_changed", [])
    assert handlers.count(runtime.purchase_tracker().on_order_status_changed) == 1


# ---------- plugin declaration ----------

def test_consent_and_csp_only_once_a_pixel_is_configured(configured):
    plugin = MetaTrackingPlugin()
    assert plugin.get_consent_purposes()[0]["category"] == "marketing"
    assert plugin.get_storefront_csp_sources()["script-src"] == ["https://connect.facebook.net"]
    _set_extra({PIXEL_ID_KEY: None, ACCESS_TOKEN_KEY: None})
    assert plugin.get_consent_purposes() == [] and plugin.get_storefront_csp_sources() == {}


def test_storefront_shows_the_banner_and_allows_the_pixel(configured):
    response = TestClient(app).get("/")
    assert 'id="zenConsentBanner"' in response.text
    assert "zenshopMetaTracking" in response.text
    assert "https://connect.facebook.net" in response.headers["content-security-policy"]
    assert TOKEN not in response.text


# ---------- HTTP endpoints ----------

def _consent_cookie() -> str:
    purposes = plugin_manager.get_active_consent_purposes()
    return ConsentState(frozenset({"marketing"}), purposes_fingerprint(purposes)).serialize()


def _customer_client(user: UserORM, consent: Optional[str]) -> TestClient:
    http = TestClient(app)
    token = create_access_token({"sub": str(user.id), "role": "customer", "user_id": user.id})
    http.headers["Authorization"] = f"Bearer {token}"
    if consent:
        http.cookies.set(CONSENT_COOKIE, consent)
    return http


def test_public_config_never_exposes_the_token(configured):
    body = TestClient(app).get(f"{API}/config").json()
    assert body == {"pixel_id": PIXEL_ID, "share_identifiers": True}


def test_visitor_ids_are_stored_only_with_consent(configured, db):
    user = _customer(db, consenting=False)
    payload = {"fbp": "fb.1.1700000000000.987654", "fbc": "fb.1.1700000000000.AbC_dEf"}

    assert TestClient(app).post(f"{API}/visitor", json=payload).json() == {"stored": False}  # anonymous
    assert _customer_client(user, None).post(f"{API}/visitor", json=payload).json() == {"stored": False}
    stale = ConsentState(frozenset({"marketing"}), "0" * 12).serialize()  # given for other purposes
    assert _customer_client(user, stale).post(f"{API}/visitor", json=payload).json() == {"stored": False}

    http = _customer_client(user, _consent_cookie())
    assert http.post(f"{API}/visitor", json={"fbp": "not-an-fbp", "fbc": payload["fbc"]}).json() == {"stored": True}
    assert http.post(f"{API}/visitor", json=payload).json() == {"stored": True}
    db.expire_all()
    row = db.query(MetaTrackingVisitorORM).filter_by(user_id=user.id).one()
    assert row.fbp == payload["fbp"] and row.fbc == payload["fbc"]

    assert http.delete(f"{API}/visitor").json() == {"forgotten": True}
    assert db.query(MetaTrackingVisitorORM).filter_by(user_id=user.id).count() == 0


def test_admin_endpoints_need_the_permission(configured):
    assert TestClient(app).get(f"{API}/admin/summary").status_code in (401, 403)
    summary = TestClient(app).get(f"{API}/admin/summary", headers=ADMIN_HEADERS)
    assert summary.status_code == 200
    assert summary.json()["conversions_api_ready"] is True


def test_admin_retry_flush_and_test_event(configured, db, monkeypatch):
    outbox = EventOutboxRepository(db)
    outbox.enqueue("order-admin", "Purchase", {"event_id": "order-admin"})
    db.commit()
    event = db.query(MetaTrackingEventORM).filter_by(event_id="order-admin").one()
    outbox.mark_discarded(event, "boom")
    db.commit()

    http = TestClient(app)
    assert http.post(f"{API}/admin/events/{event.id}/retry", headers=ADMIN_HEADERS).json() == {"queued": True}
    sent: List[Any] = []
    monkeypatch.setattr(ConversionsApiClient, "send", lambda self, events, test_event_code="": sent.append((events, test_event_code)) or SendResult(1))
    assert http.post(f"{API}/admin/flush", headers=ADMIN_HEADERS).json() == {"sent": 1, "retried": 0, "discarded": 0}
    assert sent[0][1] == ""  # real events never carry the test code

    assert http.post(f"{API}/admin/test-event", headers=ADMIN_HEADERS).status_code == 409  # no test code yet
    _set_extra({TEST_EVENT_CODE_KEY: "TEST42"})
    assert http.post(f"{API}/admin/test-event", headers=ADMIN_HEADERS).json() == {"events_received": 1}
    assert sent[-1][1] == "TEST42"


def test_backoffice_page_renders(configured):
    page = TestClient(app).get("/backoffice/plugins/meta_tracking/events", headers=ADMIN_HEADERS)
    assert page.status_code == 200
    assert "metaTrackingAdmin" in page.text


def test_visitor_endpoints_are_rate_limited(configured, monkeypatch):
    from app.plugins.meta_tracking import router as tracking_router

    monkeypatch.setattr(tracking_router.visitor_limiter, "requests_limit", 2)
    monkeypatch.setattr(tracking_router.visitor_limiter, "name", "meta_tracking_visitor_test")
    http = TestClient(app)
    codes = [http.post(f"{API}/visitor", json={}).status_code for _ in range(3)]
    assert codes[:2] == [200, 200] and codes[2] == 429
    assert http.delete(f"{API}/visitor").status_code == 429       # same budget for the other verb
