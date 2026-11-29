import base64

from fastapi.testclient import TestClient

from app.collectors.mock_provider import MockLinuxProvider
from app.config import Settings
from app.control.mock_control import MockControlProvider
from app.main import create_app


def _read_ws_output_until(ws_term, expected: str, max_frames: int = 30) -> str:
    """Collect terminal WebSocket output frames until expected text appears."""
    collected = ""
    for _ in range(max_frames):
        msg = ws_term.receive_json()
        if msg["type"] == "output":
            collected += msg["data"]
            if expected in collected:
                return collected
    raise AssertionError(f"Expected {expected!r} in terminal output, got: {collected!r}")


def test_full_system_center_end_to_end_flow() -> None:
    settings = Settings(
        provider_mode="mock",
        control_mode="mock",
        terminal_mode="mock",
        api_token="e2e-master-token",
        allowed_origins=("http://localhost:8000",),
        control_allowed_units=("nginx.service",),
    )
    app = create_app(
        settings=settings,
        provider=MockLinuxProvider(),
        control_provider=MockControlProvider(allowed_units=("nginx.service",)),
    )
    headers = {"Authorization": "Bearer e2e-master-token"}

    with TestClient(app) as client:
        assert client.get("/").status_code == 200
        assert client.get("/assets/app.js").status_code == 200

        overview = client.get("/api/v1/system/overview")
        assert overview.status_code == 200
        assert overview.json()["host"]["hostname"] == "mock-linux-node"

        with client.websocket_connect("/ws/v1/telemetry?interval=1") as ws_metric:
            frame = ws_metric.receive_json()
            assert "cpu" in frame and "memory" in frame

        restart = client.post(
            "/api/v1/control/services/nginx.service/action",
            json={"action": "restart"},
            headers=headers,
        )
        assert restart.status_code == 200

        logs = client.get("/api/v1/control/logs?unit=nginx.service", headers=headers)
        assert logs.status_code == 200
        assert any("restart" in entry["message"] for entry in logs.json())

        containers = client.get("/api/v1/control/containers", headers=headers)
        assert containers.status_code == 200
        assert len(containers.json()) >= 1

        ticket_resp = client.post(
            "/api/v1/terminal/tickets",
            json={"shell": "/bin/bash", "cols": 100, "rows": 30},
            headers=headers,
        )
        assert ticket_resp.status_code == 200
        ws_path = ticket_resp.json()["ws_path"]

        with client.websocket_connect(
            ws_path, headers={"Origin": "http://localhost:8000"}
        ) as ws_term:
            ready = ws_term.receive_json()
            assert ready["type"] == "ready"
            session_id = ready["session_id"]

            sessions = client.get("/api/v1/terminal/sessions", headers=headers).json()
            assert any(s["session_id"] == session_id for s in sessions)

            ws_term.send_json({"type": "input", "data": "uname -a\r"})
            collected = ""
            for _ in range(20):
                msg = ws_term.receive_json()
                if msg["type"] == "output":
                    collected += msg["data"]
                    if "Linux mock-linux-node" in collected:
                        break
            assert "Linux mock-linux-node" in collected

            term_del = client.delete(
                f"/api/v1/terminal/sessions/{session_id}", headers=headers
            )
            assert term_del.status_code == 200

        assert app.state.terminal_manager.active_count == 0


def test_v2_full_stack_e2e_flow() -> None:
    """Verify full v2.0 backend + frontend integration across telemetry, files, containers, PTY, and audit."""
    settings = Settings(
        provider_mode="mock",
        control_mode="mock",
        terminal_mode="mock",
        file_manager_mode="mock",
        api_token="e2e-v2-master-token",
        allowed_origins=("http://localhost:8000",),
        control_allowed_units=("nginx.service",),
        telemetry_poll_interval=0.25,
        telemetry_cache_ttl=0.1,
    )
    app = create_app(settings=settings)
    headers = {"Authorization": "Bearer e2e-v2-master-token"}

    with TestClient(app) as client:
        # 1. Frontend & health baseline
        assert client.get("/").status_code == 200
        assert client.get("/assets/js/files.js").status_code == 200
        health_resp = client.get("/api/v1/health")
        assert health_resp.status_code == 200
        health = health_resp.json()
        assert health["status"] == "ok"
        assert health["provider"] == "mock"
        assert health["poller_active"] is True

        # Trigger an auth audit failure before authenticated workflows
        denied_auth = client.get(
            "/api/v1/control/capabilities",
            headers={"Authorization": "Bearer invalid-token"},
        )
        assert denied_auth.status_code == 401

        # 2. Telemetry overview, ring-buffer history, and listening ports
        overview_resp = client.get("/api/v1/system/overview")
        assert overview_resp.status_code == 200
        overview = overview_resp.json()
        assert overview["host"]["hostname"] == "mock-linux-node"
        assert overview["host"]["cpu_model"] is not None
        assert overview["host"]["temperature_c"] is not None

        history_resp = client.get("/api/v1/system/history?limit=10")
        assert history_resp.status_code == 200
        history = history_resp.json()
        assert len(history) >= 1
        assert "cpu_percent" in history[0]
        assert "memory_percent" in history[0]
        assert "rx_bytes_per_sec" in history[0]
        assert "tx_bytes_per_sec" in history[0]

        ports_resp = client.get("/api/v1/system/ports")
        assert ports_resp.status_code == 200
        ports = ports_resp.json()
        assert any(p["local_port"] == 22 and p["protocol"] == "tcp" for p in ports)
        assert any(p["local_port"] == 8000 and p["state"] == "LISTEN" for p in ports)

        # 3. Control capabilities discovery
        cap_resp = client.get("/api/v1/control/capabilities", headers=headers)
        assert cap_resp.status_code == 200
        cap = cap_resp.json()
        assert cap["version"] == "2.0.0"
        assert cap["provider_mode"] == "mock"
        assert cap["control_mode"] == "mock"
        assert cap["terminal_mode"] == "mock"
        assert cap["file_manager_mode"] == "mock"
        assert cap["allow_file_mutations"] is True
        assert cap["allow_container_mutations"] is True
        assert cap["allowed_units"] == ["nginx.service"]
        assert "/tmp" in cap["file_manager_roots"]

        # 4. Process & service control mutations (audited under 'process' and 'service')
        proc_sig = client.post(
            "/api/v1/control/processes/412/signal",
            json={"signal": "SIGHUP"},
            headers=headers,
        )
        assert proc_sig.status_code == 200
        assert proc_sig.json()["status"] == "ok"

        svc_restart = client.post(
            "/api/v1/control/services/nginx.service/action",
            json={"action": "restart"},
            headers=headers,
        )
        assert svc_restart.status_code == 200
        assert svc_restart.json()["status"] == "ok"

        # 5. Sandboxed file manager full lifecycle
        roots_resp = client.get("/api/v1/files/roots", headers=headers)
        assert roots_resp.status_code == 200
        assert "/tmp" in roots_resp.json()

        list_resp = client.get("/api/v1/files/list?path=/tmp", headers=headers)
        assert list_resp.status_code == 200
        assert list_resp.json()["path"] == "/tmp"

        mkdir_resp = client.post(
            "/api/v1/files/mkdir",
            json={"path": "/tmp/e2e_v2_dir"},
            headers=headers,
        )
        assert mkdir_resp.status_code == 200
        assert mkdir_resp.json()["action"] == "mkdir"

        write_resp = client.post(
            "/api/v1/files/write",
            json={"path": "/tmp/e2e_v2_dir/draft.txt", "content": "v2 e2e content\n"},
            headers=headers,
        )
        assert write_resp.status_code == 200
        assert write_resp.json()["action"] == "write"

        read_resp = client.get(
            "/api/v1/files/read?path=/tmp/e2e_v2_dir/draft.txt", headers=headers
        )
        assert read_resp.status_code == 200
        assert read_resp.json()["content"] == "v2 e2e content\n"

        rename_resp = client.post(
            "/api/v1/files/rename",
            json={
                "source": "/tmp/e2e_v2_dir/draft.txt",
                "destination": "/tmp/e2e_v2_dir/final.txt",
            },
            headers=headers,
        )
        assert rename_resp.status_code == 200
        assert rename_resp.json()["action"] == "rename"
        assert (
            client.get(
                "/api/v1/files/read?path=/tmp/e2e_v2_dir/draft.txt", headers=headers
            ).status_code
            == 404
        )
        assert (
            client.get(
                "/api/v1/files/read?path=/tmp/e2e_v2_dir/final.txt", headers=headers
            ).json()["content"]
            == "v2 e2e content\n"
        )

        upload_bytes = b"binary-e2e-\x00\x01\x02-payload"
        upload_resp = client.post(
            "/api/v1/files/upload",
            json={
                "path": "/tmp/e2e_v2_dir/blob.bin",
                "content_base64": base64.b64encode(upload_bytes).decode("ascii"),
                "overwrite": False,
            },
            headers=headers,
        )
        assert upload_resp.status_code == 200
        assert upload_resp.json()["action"] == "upload"

        download_resp = client.get(
            "/api/v1/files/download?path=/tmp/e2e_v2_dir/blob.bin", headers=headers
        )
        assert download_resp.status_code == 200
        assert download_resp.content == upload_bytes
        assert "attachment;" in download_resp.headers["content-disposition"]

        del_file = client.delete(
            "/api/v1/files?path=/tmp/e2e_v2_dir/final.txt", headers=headers
        )
        assert del_file.status_code == 200
        assert del_file.json()["action"] == "delete"

        del_dir = client.delete(
            "/api/v1/files?path=/tmp/e2e_v2_dir", headers=headers
        )
        assert del_dir.status_code == 200
        assert (
            client.get("/api/v1/files/list?path=/tmp/e2e_v2_dir", headers=headers).status_code
            == 404
        )

        # 6. Docker container control & logs workflow
        stop_container = client.post(
            "/api/v1/control/containers/caddy-proxy/action",
            json={"action": "stop"},
            headers=headers,
        )
        assert stop_container.status_code == 200
        assert stop_container.json()["action"] == "stop"

        restart_container = client.post(
            "/api/v1/control/containers/caddy-proxy/action",
            json={"action": "restart"},
            headers=headers,
        )
        assert restart_container.status_code == 200
        assert restart_container.json()["action"] == "restart"

        container_logs = client.get(
            "/api/v1/control/containers/caddy-proxy/logs?tail=50", headers=headers
        )
        assert container_logs.status_code == 200
        log_payload = container_logs.json()
        assert log_payload["container_id"] == "caddy-proxy"
        assert any("action 'stop'" in line for line in log_payload["lines"])
        assert any("action 'restart'" in line for line in log_payload["lines"])

        # 7. Terminal ticket + WebSocket + rich mock shell commands + resize + terminate
        ticket_resp = client.post(
            "/api/v1/terminal/tickets",
            json={"shell": "/bin/bash", "cols": 110, "rows": 32},
            headers=headers,
        )
        assert ticket_resp.status_code == 200
        ws_path = ticket_resp.json()["ws_path"]

        with client.websocket_connect(
            ws_path, headers={"Origin": "http://localhost:8000"}
        ) as ws_term:
            ready = ws_term.receive_json()
            assert ready["type"] == "ready"
            assert ready["cols"] == 110
            assert ready["rows"] == 32
            session_id = ready["session_id"]

            ws_term.send_json({"type": "resize", "cols": 132, "rows": 40})
            ws_term.send_json({"type": "input", "data": "stty size\r"})
            _read_ws_output_until(ws_term, "40 132")

            ws_term.send_json(
                {"type": "input", "data": "cat /etc/os-release | grep Ubuntu\r"}
            )
            _read_ws_output_until(ws_term, "Ubuntu 24.04.1 LTS")

            ws_term.send_json({"type": "input", "data": "ss -tulnp\r"})
            _read_ws_output_until(ws_term, "0.0.0.0:80")

            term_del = client.delete(
                f"/api/v1/terminal/sessions/{session_id}", headers=headers
            )
            assert term_del.status_code == 200
            assert term_del.json()["status"] == "terminated"

        assert app.state.terminal_manager.active_count == 0

        # 8. Security audit trail verification across all categories
        audit_resp = client.get("/api/v1/control/audit?limit=100", headers=headers)
        assert audit_resp.status_code == 200
        audit_events = audit_resp.json()
        categories = {ev["category"] for ev in audit_events}
        assert {"auth", "process", "service", "container", "file", "terminal"} <= categories

        file_audit = client.get(
            "/api/v1/control/audit?limit=50&category=file", headers=headers
        )
        assert file_audit.status_code == 200
        file_actions = {ev["action"] for ev in file_audit.json()}
        assert {"mkdir", "write", "rename", "upload", "delete"} <= file_actions

        container_audit = client.get(
            "/api/v1/control/audit?limit=50&category=container", headers=headers
        )
        assert container_audit.status_code == 200
        assert any(
            ev["target"] == "caddy-proxy" and ev["action"] == "restart"
            for ev in container_audit.json()
        )
