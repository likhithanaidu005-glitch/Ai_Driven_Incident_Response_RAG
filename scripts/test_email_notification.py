"""
Live / Local Email Notification Verification Script
Tests HTML email template rendering and SMTP delivery.

Usage:
    python scripts/test_email_notification.py
    python scripts/test_email_notification.py --to you@example.com
    python scripts/test_email_notification.py --preview
"""

import argparse
import os
from pathlib import Path
import sys
from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent.parent
if str(BASE_DIR) not in sys.path:
    sys.path.insert(0, str(BASE_DIR))

load_dotenv(BASE_DIR / ".env")

from src.verification.email_notifier import EmailNotifier


def main():
    parser = argparse.ArgumentParser(description="Test HTML incident email notification")
    parser.add_argument("--to", default=None, help="Override recipient email (defaults to ONCALL_EMAIL in .env)")
    parser.add_argument("--preview", action="store_true", help="Print rendered HTML path / summary without failing if SMTP is blank")
    args = parser.parse_args()

    notifier = EmailNotifier()
    recipient = args.to or os.getenv("ONCALL_EMAIL")

    print("=" * 70)
    print("  AURORA SRE: HTML Incident Email Notification Test")
    print("=" * 70)
    print(f"SMTP_HOST:    {os.getenv('SMTP_HOST') or '(not set)'}")
    print(f"SMTP_PORT:    {os.getenv('SMTP_PORT') or '587'}")
    print(f"SMTP_USER:    {os.getenv('SMTP_USER') or '(not set)'}")
    print(f"ONCALL_EMAIL: {recipient or '(not set)'}")

    res = notifier.send_incident_alert(
        incident_id="INC-EMAIL-TEST-001",
        title="High Memory Utilization on checkout-service (SOP-101)",
        severity="Critical",
        service="checkout-service",
        instance="prod-worker-01",
        source="prometheus",
        matched_runbook="SOP-101: High Memory Usage and OOM Killer Mitigation",
        similarity_score=0.948,
        root_cause="Unbounded V8 heap allocation during batch order serialization.",
        diagnostic_summary="Memory consumption exceeded 95% threshold for 5 consecutive minutes.",
        proposed_command="docker restart checkout-service",
        guardrail_status="PENDING_TELEGRAM_APPROVAL",
        target_email=recipient,
    )

    print(f"\nResult: {res}")
    if res.get("sent"):
        print("[OK] Live HTML incident email dispatched successfully!")
    elif args.preview:
        html_out = notifier.render_template(
            "incident_alert.html",
            {
                "incident_id": "INC-EMAIL-TEST-001",
                "title": "High Memory Utilization on checkout-service (SOP-101)",
                "severity": "CRITICAL",
                "severity_color": "#f87171",
                "severity_bg": "#450a0a",
                "severity_border": "#ef4444",
                "service": "checkout-service",
                "instance": "prod-worker-01",
                "source": "prometheus",
                "timestamp": "Preview",
                "matched_runbook": "SOP-101: High Memory Usage and OOM Killer Mitigation",
                "similarity_pct": "94.8%",
                "root_cause": "Unbounded V8 heap allocation during batch order serialization.",
                "diagnostic_summary": "Memory consumption exceeded 95% threshold for 5 consecutive minutes.",
                "proposed_command": "docker restart checkout-service",
                "guardrail_status": "PENDING_TELEGRAM_APPROVAL",
                "guardrail_bg": "#451a03",
                "guardrail_color": "#fbbf24",
                "approval_note": "Awaiting operator [Approve] / [Reject] click in Telegram.",
                "dashboard_url": os.getenv("DASHBOARD_URL", "http://localhost:3000"),
            },
        )
        print(f"[INFO] Rendered HTML template length: {len(html_out)} bytes")
    else:
        print("[!] Configure SMTP_HOST, SMTP_USER, SMTP_PASSWORD, and ONCALL_EMAIL in .env to send live emails.")
        sys.exit(1)


if __name__ == "__main__":
    main()
