import pytest

from app.core.runtime_config import ConfigError, RuntimeConfig, parse_config_text
from tests.conftest import enroll, make_admin, seed_people


def test_shipped_config_is_valid(config_path):
    cfg, _ = parse_config_text(config_path.read_text(encoding="utf-8"))
    assert cfg.tracking.screenshot_interval_min == 10
    assert cfg.lock.threshold_min == 20


def test_invalid_values_rejected():
    with pytest.raises(ConfigError):
        parse_config_text("tracking:\n  screenshot_interval_min: 0\n")
    with pytest.raises(ConfigError):
        parse_config_text("tracking:\n  unknown_key: 1\n")
    with pytest.raises(ConfigError):
        parse_config_text("lock: [broken\n")
    with pytest.raises(ConfigError, match="overrides.departments.Sales"):
        parse_config_text("overrides:\n  departments:\n    Sales:\n      lock:\n        threshold_min: -5\n")


def test_overrides_merge_base_department_employee(tmp_path):
    p = tmp_path / "c.yaml"
    p.write_text(
        "tracking:\n  screenshot_interval_min: 10\n"
        "overrides:\n"
        "  departments:\n    Sales:\n      tracking:\n        screenshot_interval_min: 15\n"
        "  employees:\n    EMP-9:\n      tracking:\n        screenshot_interval_min: 5\n      lock:\n        enabled: false\n",
        encoding="utf-8",
    )
    rc = RuntimeConfig(p)
    assert rc.load()
    assert rc.effective("Engineering", "EMP-1").tracking.screenshot_interval_min == 10
    assert rc.effective("Sales", "EMP-2").tracking.screenshot_interval_min == 15
    emp9 = rc.effective("Sales", "EMP-9")
    assert emp9.tracking.screenshot_interval_min == 5
    assert emp9.lock.enabled is False
    assert emp9.lock.threshold_min == 20  # untouched values keep the base


async def test_bad_edit_keeps_last_good_version(tmp_path):
    p = tmp_path / "c.yaml"
    p.write_text("lock:\n  threshold_min: 20\n", encoding="utf-8")
    rc = RuntimeConfig(p)
    rc.load()
    good = rc.version
    p.write_text("lock:\n  threshold_min: banana\n", encoding="utf-8")
    import os

    os.utime(p, (1, 1))  # force an mtime change
    assert await rc.check_for_changes() is False
    assert rc.version == good
    assert rc.config.lock.threshold_min == 20
    assert rc.last_error is not None


async def test_file_change_notifies_listeners(tmp_path):
    p = tmp_path / "c.yaml"
    p.write_text("lock:\n  threshold_min: 20\n", encoding="utf-8")
    rc = RuntimeConfig(p)
    rc.load()
    seen = []

    async def listener(r):
        seen.append(r.config.lock.threshold_min)

    rc.on_change(listener)
    p.write_text("lock:\n  threshold_min: 30\n", encoding="utf-8")
    import os

    os.utime(p, (2, 2))
    assert await rc.check_for_changes() is True
    assert seen == [30]


async def test_admin_config_api_roundtrip_and_push(app_client, config_path):
    await seed_people(app_client)
    owner = await make_admin(app_client)
    _, reg = await enroll(app_client, owner)
    assert reg["config"]["tracking"]["screenshot_interval_min"] == 10

    r = await app_client.get("/api/admin/config", headers=owner)
    assert r.status_code == 200 and "screenshot_interval_min" in r.json()["yaml"]
    text = r.json()["yaml"].replace("screenshot_interval_min: 10", "screenshot_interval_min: 12")

    r = await app_client.post("/api/admin/config/validate", json={"yaml": "lock:\n  threshold_min: nope\n"}, headers=owner)
    assert r.json()["valid"] is False

    r = await app_client.put("/api/admin/config", json={"yaml": "tracking: [\n"}, headers=owner)
    assert r.status_code == 422

    # A connected laptop receives the new config immediately.
    from app.services.realtime import hub

    class FakeConn:
        device_id = reg["device_id"]
        sent: list = []

        async def send_json(self, data):
            self.sent.append(data)

    conn = FakeConn()
    hub.register(conn)
    r = await app_client.put("/api/admin/config", json={"yaml": text}, headers=owner)
    assert r.status_code == 200, r.text
    assert "screenshot_interval_min: 12" in config_path.read_text(encoding="utf-8")
    assert config_path.with_suffix(".yaml.bak").exists()
    pushed = [m for m in conn.sent if m["type"] == "config.updated"]
    assert pushed and pushed[-1]["config"]["tracking"]["screenshot_interval_min"] == 12

    r = await app_client.get("/api/admin/config/effective", params={"employee_id": "EMP-1"}, headers=owner)
    assert r.json()["config"]["tracking"]["screenshot_interval_min"] == 12


async def test_manager_cannot_edit_config(app_client):
    await seed_people(app_client)
    mgr = await make_admin(app_client, role="manager", email="mgr@test.local", crm_employee_id="MGR-1")
    r = await app_client.get("/api/admin/config", headers=mgr)
    assert r.status_code == 403
