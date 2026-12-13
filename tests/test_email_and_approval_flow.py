"""
Email Notification, HTML Templates, Runbook Triage, and Telegram Approve/Reject Tests.
Uses an in-process TCP SMTP capture server to verify real SMTP wire transmission and HTML payloads,
plus live DB/API integration checks for approve, reject, and unapproved guardrails.
"""

from email import message_from_string
from email.header import decode_header
from pathlib import Path
import socket
import threading
import time
from unittest.mock import patch

from fastapi.testclient import TestClient
import pytest
from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent.parent
load_dotenv(BASE_DIR / ".env")

from src.remediation.controller import RemediationController
from src.remediation.telegram_gate import TelegramApprovalGate
from src.triage.normalizer import AlertNormalizer, NormalizedAlert
from src.triage.classifier import GeminiTriageClassifier
from src.triage.webhook_service import app
from src.verification.email_notifier import EmailNotifier
from src.verification.notifier import IncidentNotifier


class LocalSMTPTrap:
    """Minimal RFC-compliant SMTP capture server on localhost for end-to-end SMTP tests."""

    def __init__(self):
        self.messages = []
        self._sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self._sock.bind(("127.0.0.1", 0))
        self._sock.listen(5)
        self.port = self._sock.getsockname()[1]
        self._stop = False
        self._thread = threading.Thread(target=self._serve, daemon=True)

    def __enter__(self):
        self._thread.start()
        return self

    def __exit__(self, exc_type, exc, tb):
        self._stop = True
        try:
            self._sock.close()
        except Exception:
            pass
        self._thread.join(timeout=2)

    def _serve(self):
        while not self._stop:
            try:
                conn, _ = self._sock.accept()
            except OSError:
                break
            self._handle_client(conn)

    def _handle_client(self, conn: socket.socket):
        with conn:
            conn.sendall(b"220 localhost ESMTP LocalTrap\r\n")
            data_mode = False
            buf = b""
            mail_lines = []
            while True:
                chunk = conn.recv(4096)
                if not chunk:
                    break
                buf += chunk
                while b"\r\n" in buf:
                    line_bytes, buf = buf.split(b"\r\n", 1)
                    line = line_bytes.decode("utf-8", errors="replace")
                    if data_mode:
                        if line == ".":
                            self.messages.append("\r\n".join(mail_lines))
                            mail_lines = []
                            data_mode = False
                            conn.sendall(b"250 OK queued\r\n")
                        else:
                            if line.startswith(".."):
                                line = line[1:]
                            mail_lines.append(line)
                    else:
                        upper = line.upper()
                        if upper.startswith("EHLO") or upper.startswith("HELO"):
                            conn.sendall(b"250-localhost\r\n250 OK\r\n")
                        elif upper.startswith("MAIL FROM:") or upper.startswith("RCPT TO:"):
                            conn.sendall(b"250 OK\r\n")
                        elif upper == "DATA":
                            data_mode = True
                            conn.sendall(b"354 End data with <CR><LF>.<CR><LF>\r\n")
                        elif upper == "QUIT":
                            conn.sendall(b"221 Bye\r\n")
                            return
                        else:
                            conn.sendall(b"250 OK\r\n")


def _extract_html_part(raw_mime: str) -> str:
    msg = message_from_string(raw_mime)
    for part in msg.walk():
        if part.get_content_type() == "text/html":
            return part.get_payload(decode=True).decode("utf-8")
    return ""


def _decode_subject(raw_mime: str) -> str:
    msg = message_from_string(raw_mime)
    parts = decode_header(msg["Subject"])
    return "".join(
        val.decode(enc or "utf-8") if isinstance(val, bytes) else val
        for val, enc in parts
    )


def test_html_templates_render_and_escape_xss():
    """All three HTML templates render cleanly and HTML-escape untrusted inputs."""
    notifier = EmailNotifier()

    alert_html = notifier.render_template(
        "incident_alert.html",
        {
            "incident_id": "inc-123",
            "title": "<script>alert(1)</script> OOM",
            "severity": "CRITICAL",
            "severity_color": "#f87171",
            "severity_bg": "#450a0a",
            "severity_border": "#ef4444",
            "service": "checkout-service",
            "instance": "pod-01",
            "source": "prometheus",
            "timestamp": "2026-12-03 18:00:00 UTC",
            "matched_runbook": "SOP-101",
            "similarity_pct": "95.2%",
            "root_cause": "Memory heap exhausted",
            "diagnostic_summary": "V8 heap > 98%",
            "proposed_command": "docker restart checkout-service",
            "guardrail_status": "PENDING_TELEGRAM_APPROVAL",
            "guardrail_bg": "#451a03",
            "guardrail_color": "#fbbf24",
            "approval_note": "Awaiting Telegram approval",
            "dashboard_url": "http://localhost:3000",
        },
    )
    assert "<script>" not in alert_html
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in alert_html
    assert "SOP-101" in alert_html
    assert "docker restart checkout-service" in alert_html

    res_html = notifier.render_template(
        "incident_resolution.html",
        {
            "incident_id": "inc-123",
            "title": "Memory Leak Fixed",
            "severity": "CRITICAL",
            "approved_by": "telegram:sre",
            "timestamp": "2026-12-03 18:05:00 UTC",
            "verification_details": "HTTP 200 OK",
            "command_output": "$ docker restart checkout-service\nOK",
            "dashboard_url": "http://localhost:3000",
        },
    )
    assert "RESOLVED" in res_html
    assert "HTTP 200 OK" in res_html

    esc_html = notifier.render_template(
        "incident_escalation.html",
        {
            "incident_id": "inc-123",
            "title": "DB Down",
            "reason": "Rejected by operator",
            "failure_details": "Aborted destructive command",
            "timestamp": "2026-12-03 18:10:00 UTC",
            "dashboard_url": "http://localhost:3000",
        },
    )
    assert "CRITICAL P1 ON-CALL ESCALATION" in esc_html
    assert "Rejected by operator" in esc_html


def test_email_notifier_graceful_skip_when_unconfigured(monkeypatch):
    """Unconfigured SMTP returns skipped=True without raising exceptions."""
    monkeypatch.setenv("SMTP_HOST", "")
    monkeypatch.setenv("ONCALL_EMAIL", "")
    notifier = EmailNotifier()
    res = notifier.send_incident_alert(
        incident_id="inc-skip",
        title="Skip Check",
    )
    assert res["sent"] is False
    assert res["skipped"] is True


def test_smtp_delivery_with_local_trap(monkeypatch):
    """EmailNotifier pushes multipart HTML + text email over real SMTP socket."""
    with LocalSMTPTrap() as trap:
        monkeypatch.setenv("SMTP_HOST", "127.0.0.1")
        monkeypatch.setenv("SMTP_PORT", str(trap.port))
        monkeypatch.setenv("SMTP_USER", "")
        monkeypatch.setenv("SMTP_PASSWORD", "")
        monkeypatch.setenv("SMTP_FROM", "aurora@localhost")
        monkeypatch.setenv("ONCALL_EMAIL", "oncall@example.com")
        monkeypatch.setenv("SMTP_USE_TLS", "false")

        notifier = IncidentNotifier()
        alert_res = notifier.send_incident_alert(
            incident_id="inc-smtp-001",
            title="Postgres Pool Exhausted",
            severity="Critical",
            service="supabase-db",
            instance="db-01",
            source="prometheus",
            matched_runbook="SOP-202: Database Connection Pool Starvation",
            similarity_score=0.92,
            root_cause="Idle client sockets holding 100/100 connections.",
            diagnostic_summary="Query timeout > 10s",
            proposed_command="docker restart pgbouncer",
            guardrail_status="AUTO_APPROVED",
        )
        assert alert_res["sent"] is True
        assert len(trap.messages) == 1

        subject = _decode_subject(trap.messages[0])
        html_body = _extract_html_part(trap.messages[0])
        assert "[CRITICAL] Incident Alert: Postgres Pool Exhausted" in subject
        assert "SOP-202: Database Connection Pool Starvation" in html_body
        assert "docker restart pgbouncer" in html_body


def test_webhook_incident_triggers_html_email_and_runbook_remediation(monkeypatch):
    """Posting an alert to /webhook/alerts triages via runbooks and pushes HTML email."""
    with LocalSMTPTrap() as trap:
        monkeypatch.setenv("SMTP_HOST", "127.0.0.1")
        monkeypatch.setenv("SMTP_PORT", str(trap.port))
        monkeypatch.setenv("SMTP_USER", "")
        monkeypatch.setenv("SMTP_PASSWORD", "")
        monkeypatch.setenv("SMTP_FROM", "aurora@localhost")
        monkeypatch.setenv("ONCALL_EMAIL", "sre@example.com")
        monkeypatch.setenv("SMTP_USE_TLS", "false")
        monkeypatch.setenv("DRY_RUN_DEFAULT", "true")

        client = TestClient(app)
        ts = int(time.time() * 1000)
        payload = {
            "alert_name": "HighMemoryLeakOOM",
            "description": "Container checkout-worker memory exceeded 96% with OOMKilled events.",
            "severity": "Critical",
            "service": "checkout-worker",
            "instance": f"node-email-{ts}",
        }
        with patch.object(TelegramApprovalGate, "send_approval_request", return_value={"sent": False, "simulated": True}):
            resp = client.post("/webhook/alerts", json=payload)

        assert resp.status_code == 201
        data = resp.json()
        assert len(data) == 1
        assert data[0]["incident_id"]
        assert len(trap.messages) == 1

        html_body = _extract_html_part(trap.messages[0])
        assert data[0]["incident_id"] in html_body
        assert "checkout-worker" in html_body


def test_telegram_approve_vs_reject_vs_unapproved_guardrails(monkeypatch):
    """Verify unapproved & rejected commands NEVER execute, while approved commands execute and resolve."""
    ts = int(time.time() * 1000)
    alert = NormalizedAlert(
        source="custom",
        alert_name="TestApprovalGuardrail",
        description="PostgreSQL WAL directory full; requires destructive cleanup.",
        severity="Critical",
        service="postgres-db",
        instance=f"db-guard-{ts}",
        fingerprint=AlertNormalizer.calculate_fingerprint("custom", "TestApprovalGuardrail", "postgres-db", f"db-guard-{ts}"),
    )
    classifier = GeminiTriageClassifier()
    triage = classifier.process_alert(alert)
    incident_id = triage.incident_id

    controller = RemediationController()
    gate = TelegramApprovalGate()

    with patch.object(TelegramApprovalGate, "send_approval_request", return_value={"sent": True, "message_id": 1}):
        rem = controller.process_remediation(
            incident_id=incident_id,
            command="rm -rf /var/lib/postgresql/wal/tmp_*",
            incident_title=triage.title,
            dry_run=True,
        )
    action_id = rem["action_id"]
    assert rem["status"] == "pending_approval"

    # 1. If NOT approved, execution MUST be blocked!
    with pytest.raises(ValueError, match="must be 'approved'"):
        controller.execute_approved_action(action_id, dry_run=True)

    # 2. If REJECTED in Telegram, execution MUST remain blocked and incident escalated!
    ok, msg, acted = gate.handle_callback(
        callback_data=f"reject:{action_id}",
        user_id="5775779049",
        user_name="oncall_tester",
    )
    assert ok is True
    assert acted == action_id
    assert "rejected" in msg.lower()

    with pytest.raises(ValueError, match="rejected"):
        controller.execute_approved_action(action_id, dry_run=True)

    client = TestClient(app)
    pipe_resp = client.get(f"/api/v1/incidents/{incident_id}/pipeline")
    assert pipe_resp.status_code == 200
    pipe_data = pipe_resp.json()
    assert pipe_data["approval_status"] == "rejected"
    assert "Rejected" in pipe_data["next_step_status"]

    triage_resp = client.get(f"/api/v1/incidents/{incident_id}/triage")
    assert triage_resp.status_code == 200
    assert triage_resp.json()["approval_status"] == "rejected"
    assert triage_resp.json()["guardrail_status"] == "REJECTED"

    # 3. Second action that IS approved MUST execute cleanly and resolve incident!
    with patch.object(TelegramApprovalGate, "send_approval_request", return_value={"sent": True, "message_id": 2}):
        rem2 = controller.process_remediation(
            incident_id=incident_id,
            command="rm -rf /var/lib/postgresql/wal/tmp_2",
            incident_title=triage.title,
            dry_run=True,
        )
    action_id_2 = rem2["action_id"]
    ok2, _, _ = gate.handle_callback(
        callback_data=f"approve:{action_id_2}",
        user_id="5775779049",
        user_name="oncall_tester",
    )
    assert ok2 is True
    with patch.object(TelegramApprovalGate, "send_execution_receipt"):
        receipt = controller.execute_approved_action(action_id_2, dry_run=True)
    assert receipt.approval_status == "approved"
    assert receipt.exit_code == 0

    pipe_resolved = client.get(f"/api/v1/incidents/{incident_id}/pipeline").json()
    assert pipe_resolved["current_step_index"] == 6
    assert pipe_resolved["approval_status"] == "approved"


def test_thread_safe_websocket_broadcast_sync():
    """Verify EventWebSocketManager.broadcast_sync delivers messages from worker threads."""
    import asyncio
    from src.triage.events_ws import EventWebSocketManager

    received = []

    class DummyWS:
        async def accept(self):
            return None

        async def send_json(self, msg):
            received.append(msg)

    async def runner():
        mgr = EventWebSocketManager()
        mgr.set_loop(asyncio.get_running_loop())
        await mgr.connect(DummyWS())

        def worker():
            mgr.broadcast_sync({"type": "INCIDENT_REJECTED", "incident_id": "inc-ws-1", "status": "rejected"})

        t = threading.Thread(target=worker)
        t.start()
        t.join(timeout=3)
        await asyncio.sleep(0.05)

    asyncio.run(runner())
    assert len(received) == 1
    assert received[0]["type"] == "INCIDENT_REJECTED"
    assert received[0]["incident_id"] == "inc-ws-1"


def test_email_approve_and_decline_button_endpoints(monkeypatch):
    """Verify signed Email Approve & Decline links validate tokens, update DB, and prevent double execution."""
    monkeypatch.setenv("SMTP_HOST", "")
    monkeypatch.setenv("ONCALL_EMAIL", "")

    ts = int(time.time() * 1000)
    alert = NormalizedAlert(
        source="custom",
        alert_name="TestEmailDecisionLinks",
        description="Disk full requires approval via email button.",
        severity="Critical",
        service="fastapi-dispatcher",
        instance=f"email-btn-{ts}",
        fingerprint=AlertNormalizer.calculate_fingerprint("custom", "TestEmailDecisionLinks", "fastapi-dispatcher", f"email-btn-{ts}"),
    )
    classifier = GeminiTriageClassifier()
    triage = classifier.process_alert(alert)
    incident_id = triage.incident_id

    controller = RemediationController()
    with patch.object(TelegramApprovalGate, "send_approval_request", return_value={"sent": False, "simulated": True}):
        rem1 = controller.process_remediation(
            incident_id=incident_id,
            command="rm -rf /tmp/test_email_approve_1",
            incident_title=triage.title,
            dry_run=True,
        )
        rem2 = controller.process_remediation(
            incident_id=incident_id,
            command="rm -rf /tmp/test_email_decline_2",
            incident_title=triage.title,
            dry_run=True,
        )

    act1 = rem1["action_id"]
    act2 = rem2["action_id"]
    client = TestClient(app)

    # 1. Invalid token must be rejected with 403
    bad_resp = client.get(f"/api/v1/actions/{act1}/email-decision?decision=approve&token=tampered-token")
    assert bad_resp.status_code == 403
    assert "Signature" in bad_resp.text

    # 2. Signed Email Approve button executes action & renders confirmation HTML
    approve_url, _ = EmailNotifier.build_action_urls(act1, api_base_url="http://testserver")
    approve_path = approve_url.replace("http://testserver", "")
    with patch.object(TelegramApprovalGate, "send_execution_receipt"), \
         patch.object(controller.runner, "execute_action") as mock_exec:
        from src.remediation.runner import ExecutionReceipt
        mock_exec.return_value = ExecutionReceipt(
            action_id=act1,
            incident_id=incident_id,
            command="rm -rf /tmp/test_email_approve_1",
            command_type="destructive",
            approval_status="approved",
            exit_code=0,
            stdout="Executed safely in test",
            stderr="",
            dry_run=True,
            duration_ms=12,
            executed_at="2026-12-04 00:00:00 UTC",
        )
        with patch("src.triage.webhook_service.remediation_controller.execute_approved_action", return_value=mock_exec.return_value):
            resp_ok = client.get(approve_path)
    assert resp_ok.status_code == 200
    assert "Remediation Approved" in resp_ok.text

    # Idempotency check: second click returns Already Processed
    resp_dup = client.get(approve_path)
    assert resp_dup.status_code == 200
    assert "Already Processed" in resp_dup.text

    # 3. Signed Email Decline button rejects without executing and escalates incident
    _, reject_url = EmailNotifier.build_action_urls(act2, api_base_url="http://testserver")
    reject_path = reject_url.replace("http://testserver", "")
    resp_rej = client.get(reject_path)
    assert resp_rej.status_code == 200
    assert "Declined" in resp_rej.text

    gate = TelegramApprovalGate()
    ctx2 = gate.get_action_context(act2)
    assert ctx2["approval_status"] == "rejected"
    with pytest.raises(ValueError, match="rejected"):
        controller.execute_approved_action(act2, dry_run=True)
