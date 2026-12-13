"""
Incident Resolution & Escalation Notifier (Phase 5)
Dispatches final incident resolution reports or P1 on-call escalation alerts
to Telegram and Email (SMTP).
"""

import os
import sys
import time
from pathlib import Path
from typing import Any, Dict, Optional
import requests
from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent.parent.parent
if str(BASE_DIR) not in sys.path:
    sys.path.insert(0, str(BASE_DIR))

from src.verification.email_notifier import EmailNotifier

load_dotenv(BASE_DIR / ".env")


class IncidentNotifier:
    def __init__(self, email_notifier: Optional[EmailNotifier] = None):
        self.bot_token = os.getenv("TELEGRAM_BOT_TOKEN")
        self.chat_id = os.getenv("TELEGRAM_CHAT_ID")
        self.api_url = f"https://api.telegram.org/bot{self.bot_token}" if self.bot_token else None
        self.email_notifier = email_notifier or EmailNotifier()

    def send_incident_alert(
        self,
        incident_id: str,
        title: str,
        severity: str = "High",
        service: str = "infrastructure",
        instance: str = "unknown-host",
        source: str = "webhook",
        matched_runbook: Optional[str] = None,
        similarity_score: float = 0.0,
        root_cause: str = "",
        diagnostic_summary: str = "",
        proposed_command: Optional[str] = None,
        guardrail_status: str = "PENDING_REVIEW",
        approval_note: str = "",
        action_id: Optional[str] = None,
        target_email: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Dispatch an HTML email alert whenever a new incident is created."""
        return self.email_notifier.send_incident_alert(
            incident_id=incident_id,
            title=title,
            severity=severity,
            service=service,
            instance=instance,
            source=source,
            matched_runbook=matched_runbook,
            similarity_score=similarity_score,
            root_cause=root_cause,
            diagnostic_summary=diagnostic_summary,
            proposed_command=proposed_command,
            guardrail_status=guardrail_status,
            approval_note=approval_note,
            action_id=action_id,
            target_email=target_email,
        )

    def send_resolution_notification(
        self,
        incident_id: str,
        title: str,
        severity: str,
        verification_details: str,
        target_chat_id: Optional[str] = None,
        approved_by: str = "Autonomous SRE Engine",
        command_output: str = "",
        target_email: Optional[str] = None,
    ) -> bool:
        """Send a formatted green resolution notification to Telegram and HTML Email."""
        tg_sent = False
        recipient = target_chat_id or self.chat_id
        if self.bot_token and recipient:
            message = (
                f"🟢 <b>INCIDENT RESOLVED & ARCHIVED</b>\n\n"
                f"<b>Incident:</b> {title}\n"
                f"<b>Incident ID:</b> <code>{incident_id}</code>\n"
                f"<b>Severity:</b> {severity}\n"
                f"<b>Status:</b> ✅ <b>RESOLVED</b>\n"
                f"<b>Verification:</b> {verification_details}\n\n"
                f"<i>AI Root Cause Post-Mortem generated and persisted in Supabase audit store.</i>"
            )

            try:
                resp = requests.post(
                    f"{self.api_url}/sendMessage",
                    json={"chat_id": recipient, "text": message, "parse_mode": "HTML"},
                    timeout=10,
                )
                tg_sent = resp.status_code == 200
            except Exception as e:
                print(f"[!] Could not send resolution notice to Telegram: {e}", flush=True)

        email_res = self.email_notifier.send_resolution_report(
            incident_id=incident_id,
            title=title,
            severity=severity,
            verification_details=verification_details,
            approved_by=approved_by,
            command_output=command_output,
            target_email=target_email,
        )
        return tg_sent or bool(email_res.get("sent"))

    def send_escalation_alert(
        self,
        incident_id: str,
        title: str,
        reason: str,
        failure_details: str,
        target_chat_id: Optional[str] = None,
        target_email: Optional[str] = None,
    ) -> bool:
        """Send an urgent red P1 on-call escalation alert to Telegram and HTML Email."""
        tg_sent = False
        recipient = target_chat_id or self.chat_id
        if self.bot_token and recipient:
            message = (
                f"🔥 <b>CRITICAL P1 ON-CALL ESCALATION</b> 🔥\n\n"
                f"<b>Incident:</b> {title}\n"
                f"<b>Incident ID:</b> <code>{incident_id}</code>\n"
                f"<b>Status:</b> ⚠️ <b>ESCALATED TO HUMAN SRE</b>\n"
                f"<b>Escalation Reason:</b> {reason}\n"
                f"<b>Failure Details:</b> {failure_details}\n\n"
                f"<b>Action Required:</b> Immediate manual intervention required by primary on-call engineer."
            )

            try:
                resp = requests.post(
                    f"{self.api_url}/sendMessage",
                    json={"chat_id": recipient, "text": message, "parse_mode": "HTML"},
                    timeout=10,
                )
                tg_sent = resp.status_code == 200
            except Exception as e:
                print(f"[!] Could not send escalation alert to Telegram: {e}", flush=True)

        email_res = self.email_notifier.send_escalation_alert(
            incident_id=incident_id,
            title=title,
            reason=reason,
            failure_details=failure_details,
            target_email=target_email,
        )
        return tg_sent or bool(email_res.get("sent"))
