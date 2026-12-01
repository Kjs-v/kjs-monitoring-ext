import pytest

from app.core.runtime_config import get_runtime_config
from app.services.activity import clean_link
from tests.conftest import ago, crm_event, enroll, make_admin, seed_people


@pytest.mark.parametrize("url, want", [
    ("https://user:pw@a.com:8443/x/y?token=secret#f", "https://a.com:8443/x/y"),
    ("http://[::1]:80/a?b", "http://[::1]:80/a"),
    ("javascript:alert(1)", None), ("file:///C:/x", None), ("https://a.com:bad/", None), ("", None), (None, None),
])
def test_clean_link(url, want):
    assert clean_link(url) == want


@pytest.mark.parametrize("on", [False, True])
async def test_links_are_stored_only_when_switched_on(app_client, monkeypatch, on):
    monkeypatch.setattr(get_runtime_config().config.tracking, "record_links", on)
    get_runtime_config()._effective_cache.clear()
    await seed_people(app_client)
    owner = await make_admin(app_client)
    dev, reg = await enroll(app_client, owner)
    assert reg["config"]["tracking"]["record_links"] is on
    await crm_event(app_client, "EMP-1", "punch_in", ago(30))
    event = {"source": "web", "started_at": ago(5).isoformat(), "ended_at": ago(1).isoformat(),
             "domain": "a.com", "url": "https://a.com/page?token=secret"}
    for stored in (1, 0):  # a retried upload is not stored twice
        r = await app_client.post("/api/agent/events", headers=dev, json={"events": [event]})
        assert r.json()["stored"] == stored
    tz = get_runtime_config().config.tz
    r = await app_client.get("/api/admin/timeline", headers=owner,
                             params={"employee_id": "EMP-1", "date": ago(1).astimezone(tz).date().isoformat()})
    assert [e["url"] for e in r.json()["events"]] == (["https://a.com/page"] if on else [None])
