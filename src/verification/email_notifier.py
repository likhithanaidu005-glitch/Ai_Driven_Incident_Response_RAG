"""
HTML Email Notification Engine (SMTP)
Renders responsive HTML email templates for incident alerts, resolutions, and P1 escalations,
and dispatches them to configured on-call recipients via SMTP.
"""

from dataclasses import dataclass
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
import hashlib
import hmac
import html
import os
from pathlib import Path
import smtplib
from string import Template
import time
from typing import Any, Dict, List, Optional, Tuple
from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent.parent.parent
TEMPLATES_DIR = Path(__file__).resolve().parent / "templates"
load_dotenv(BASE_DIR / ".env")

SEVERITY_STYLES: Dict[str, Dict[str, str]] = {
    "CRITICAL": {"color": "#f87171", "bg": "#450a0a", "border": "#ef4444"},
    "HIGH": {"color": "#fbbf24", "bg": "#451a03", "border": "#f59e0b"},
    "MEDIUM": {"color": "#fde047", "bg": "#422006", "border": "#eab308"},
    "LOW": {"color": "#38bdf8", "bg": "#082f49", "border": "#0ea5e9"},
}


@dataclass
class EmailConfig:
    smtp_host: str
    smtp_port: int
    smtp_user: str
    smtp_password: str
    smtp_from: str
    oncall_emails: List[str]
    dashboard_url: str
    use_ssl: bool
    use_tls: bool

    @classmethod
    def from_env(cls) -> "EmailConfig":
        """Load SMTP configuration from environment variables at call time."""
        host = (os.getenv("SMTP_HOST") or "").strip()
        port_raw = (os.getenv("SMTP_PORT") or "587").strip()
        try:
            port = int(port_raw)
        except ValueError:
            port = 587

        user = (os.getenv("SMTP_USER") or "").strip()
        password = os.getenv("SMTP_PASSWORD") or ""
        sender = (os.getenv("SMTP_FROM") or user or "aurora-sre@localhost").strip()
        oncall_raw = (os.getenv("ONCALL_EMAIL") or "").strip()
        recipients = [addr.strip() for addr in oncall_raw.split(",") if addr.strip()]
        dashboard_url = (os.getenv("DASHBOARD_URL") or "http://localhost:3000").strip()

        ssl_env = (os.getenv("SMTP_USE_SSL") or "").strip().lower()
        tls_env = (os.getenv("SMTP_USE_TLS") or "").strip().lower()
        use_ssl = ssl_env == "true" or (ssl_env == "" and port == 465)
        use_tls = tls_env == "true" or (tls_env == "" and not use_ssl and port in (587, 25))

        return cls(
            smtp_host=host,
            smtp_port=port,
            smtp_user=user,
            smtp_password=password,
            smtp_from=sender,
            oncall_emails=recipients,
            dashboard_url=dashboard_url,
            use_ssl=use_ssl,
            use_tls=use_tls,
        )


class EmailNotifier:
    """Renders HTML email templates and sends incident lifecycle notifications via SMTP."""

    def __init__(self, templates_dir: Optional[Path] = None):
        self.templates_dir = templates_dir or TEMPLATES_DIR

    @staticmethod
    def _signing_secret() -> bytes:
        secret = (
            os.getenv("EMAIL_ACTION_SECRET")
            or os.getenv("TELEGRAM_BOT_TOKEN")
            or os.getenv("GEMINI_API_KEY")
            or "aurora-sre-email-secret"
        )
        return secret.encode("utf-8")

    @classmethod
    def compute_action_token(cls, action_id: str, decision: str) -> str:
        """Compute deterministic HMAC-SHA256 signature for email approval links."""
        msg = f"{action_id}:{decision.lower()}".encode("utf-8")
        return hmac.new(cls._signing_secret(), msg, hashlib.sha256).hexdigest()

    @classmethod
    def verify_action_token(cls, action_id: str, decision: str, token: str) -> bool:
        """Constant-time verification of a signed email decision token."""
        if not token:
            return False
        expected = cls.compute_action_token(action_id, decision)
        return hmac.compare_digest(expected, token.strip())

    @classmethod
    def build_action_urls(cls, action_id: str, api_base_url: Optional[str] = None) -> Tuple[str, str]:
        """Build signed Approve & Decline action URLs pointing to the FastAPI backend."""
        base = (
            api_base_url
            or os.getenv("API_BASE_URL")
            or os.getenv("VITE_API_BASE_URL")
            or "http://localhost:8000"
        ).strip().rstrip("/")
        approve_tok = cls.compute_action_token(action_id, "approve")
        reject_tok = cls.compute_action_token(action_id, "reject")
        approve_url = f"{base}/api/v1/actions/{action_id}/email-decision?decision=approve&token={approve_tok}"
        reject_url = f"{base}/api/v1/actions/{action_id}/email-decision?decision=reject&token={reject_tok}"
        return approve_url, reject_url

    def is_configured(self, target_email: Optional[str] = None) -> bool:
        """Return True when minimum SMTP host and recipient settings are present."""
        cfg = EmailConfig.from_env()
        recipients = self._resolve_recipients(cfg, target_email)
        return bool(cfg.smtp_host and recipients)

    @staticmethod
    def _resolve_recipients(cfg: EmailConfig, target_email: Optional[str] = None) -> List[str]:
        if target_email:
            return [addr.strip() for addr in target_email.split(",") if addr.strip()]
        return cfg.oncall_emails

    def render_template(
        self,
        template_name: str,
        context: Dict[str, Any],
        raw_html_keys: Optional[set] = None,
    ) -> str:
        """Load an HTML template file and substitute HTML-escaped context placeholders."""
        template_path = self.templates_dir / template_name
        raw_template = template_path.read_text(encoding="utf-8")
        trusted_raw = raw_html_keys or set()
        escaped_context = {
            key: ("" if value is None else str(value))
            if key in trusted_raw
            else html.escape("" if value is None else str(value), quote=True)
            for key, value in context.items()
        }
        return Template(raw_template).safe_substitute(escaped_context)

    def send_html_email(
        self,
        subject: str,
        html_body: str,
        text_body: Optional[str] = None,
        to_email: Optional[str] = None,
        timeout: int = 15,
    ) -> Dict[str, Any]:
        """Send an HTML + plain-text multipart email over SMTP."""
        cfg = EmailConfig.from_env()
        recipients = self._resolve_recipients(cfg, to_email)

        if not cfg.smtp_host or not recipients:
            print("[!] Email notification skipped: SMTP_HOST or ONCALL_EMAIL not configured in .env.", flush=True)
            return {"sent": False, "skipped": True, "reason": "smtp_not_configured"}

        # Require credentials for non-local relays unless explicitly omitted in a local test relay
        is_local_relay = cfg.smtp_host in ("localhost", "127.0.0.1")
        if not is_local_relay and (not cfg.smtp_user or not cfg.smtp_password):
            print("[!] Email notification skipped: SMTP_USER or SMTP_PASSWORD not configured in .env.", flush=True)
            return {"sent": False, "skipped": True, "reason": "smtp_credentials_missing"}

        msg = MIMEMultipart("alternative")
        msg["Subject"] = subject
        msg["From"] = cfg.smtp_from
        msg["To"] = ", ".join(recipients)

        plain_fallback = text_body or "An AURORA SRE incident notification has been issued. View this email in an HTML-capable client."
        msg.attach(MIMEText(plain_fallback, "plain", "utf-8"))
        msg.attach(MIMEText(html_body, "html", "utf-8"))

        try:
            if cfg.use_ssl:
                with smtplib.SMTP_SSL(cfg.smtp_host, cfg.smtp_port, timeout=timeout) as server:
                    if cfg.smtp_user and cfg.smtp_password:
                        server.login(cfg.smtp_user, cfg.smtp_password)
                    server.sendmail(cfg.smtp_from, recipients, msg.as_string())
            else:
                with smtplib.SMTP(cfg.smtp_host, cfg.smtp_port, timeout=timeout) as server:
                    server.ehlo()
                    if cfg.use_tls and server.has_extn("starttls"):
                        server.starttls()
                        server.ehlo()
                    if cfg.smtp_user and cfg.smtp_password:
                        server.login(cfg.smtp_user, cfg.smtp_password)
                    server.sendmail(cfg.smtp_from, recipients, msg.as_string())

            print(f"[OK] Email notification sent to {', '.join(recipients)} | Subject: {subject}", flush=True)
            return {"sent": True, "recipients": recipients, "subject": subject}
        except Exception as e:
            print(f"[!] Failed to send email notification: {e}", flush=True)
            return {"sent": False, "error": str(e), "recipients": recipients}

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
        """Render and send the HTML incident alert email when a new incident occurs."""
        cfg = EmailConfig.from_env()
        sev_upper = (severity or "HIGH").upper()
        sev_style = SEVERITY_STYLES.get(sev_upper, SEVERITY_STYLES["HIGH"])

        is_safe = guardrail_status.upper() in ("SAFE", "AUTO_APPROVED", "EXECUTED")
        is_pending = "PENDING" in guardrail_status.upper() or guardrail_status.upper() == "DESTRUCTIVE"
        if is_safe:
            guardrail_bg, guardrail_color = "#064e3b", "#34d399"
        elif is_pending:
            guardrail_bg, guardrail_color = "#451a03", "#fbbf24"
        else:
            guardrail_bg, guardrail_color = "#1e293b", "#cbd5e1"

        similarity_pct = f"{round(similarity_score * 100, 1)}%" if similarity_score and similarity_score <= 1 else (
            f"{round(similarity_score, 1)}%" if similarity_score else "N/A"
        )
        timestamp_str = time.strftime("%Y-%m-%d %H:%M:%S UTC", time.gmtime())

        default_approval_note = (
            "Awaiting operator [Approve] / [Decline] authorization via Email or Telegram before execution."
            if is_pending
            else "Evaluated by deterministic SafetyGuard policy against matched SOP runbook."
        )

        action_buttons_html = ""
        text_action_links = ""
        if action_id and is_pending:
            approve_url, reject_url = self.build_action_urls(action_id)
            safe_approve = html.escape(approve_url, quote=True)
            safe_reject = html.escape(reject_url, quote=True)
            action_buttons_html = (
                '<table role="presentation" cellspacing="0" cellpadding="0" border="0" style="margin:0 auto 14px auto;">'
                "<tr>"
                '<td style="padding-right:10px;">'
                f'<a href="{safe_approve}" style="display:inline-block;padding:12px 20px;background-color:#10b981;color:#052e16;text-decoration:none;font-size:13px;font-weight:800;border-radius:8px;">'
                "&#9989; Approve &amp; Execute"
                "</a>"
                "</td>"
                '<td style="padding-left:10px;">'
                f'<a href="{safe_reject}" style="display:inline-block;padding:12px 20px;background-color:#ef4444;color:#ffffff;text-decoration:none;font-size:13px;font-weight:800;border-radius:8px;">'
                "&#10060; Decline &amp; Escalate"
                "</a>"
                "</td>"
                "</tr>"
                "</table>"
            )
            text_action_links = f"Approve & Execute: {approve_url}\nDecline & Escalate: {reject_url}\n"

        context = {
            "incident_id": incident_id,
            "title": title,
            "severity": sev_upper,
            "severity_color": sev_style["color"],
            "severity_bg": sev_style["bg"],
            "severity_border": sev_style["border"],
            "service": service,
            "instance": instance,
            "source": source,
            "timestamp": timestamp_str,
            "matched_runbook": matched_runbook or "Standard SRE Triage",
            "similarity_pct": similarity_pct,
            "root_cause": root_cause or "AI root-cause diagnostics in progress.",
            "diagnostic_summary": diagnostic_summary or "Telemetry anomaly ingested and triaged.",
            "proposed_command": proposed_command or "No automated CLI command proposed (manual review)",
            "guardrail_status": guardrail_status,
            "guardrail_bg": guardrail_bg,
            "guardrail_color": guardrail_color,
            "approval_note": approval_note or default_approval_note,
            "action_buttons_html": action_buttons_html,
            "dashboard_url": cfg.dashboard_url,
        }

        html_body = self.render_template("incident_alert.html", context, raw_html_keys={"action_buttons_html"})
        text_body = (
            f"[{sev_upper}] AURORA SRE Incident Alert: {title}\n"
            f"Incident ID: {incident_id}\n"
            f"Service: {service} ({instance}) | Source: {source}\n"
            f"Matched Runbook: {context['matched_runbook']} ({similarity_pct})\n"
            f"Root Cause: {context['root_cause']}\n"
            f"Proposed Command ({guardrail_status}): {context['proposed_command']}\n"
            f"{text_action_links}"
            f"Dashboard: {cfg.dashboard_url}\n"
        )
        subject = f"[{sev_upper}] Incident Alert: {title} ({service})"
        return self.send_html_email(subject=subject, html_body=html_body, text_body=text_body, to_email=target_email)

    def send_resolution_report(
        self,
        incident_id: str,
        title: str,
        severity: str,
        verification_details: str,
        approved_by: str = "Autonomous SRE Engine",
        command_output: str = "",
        target_email: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Render and send the HTML incident resolution email."""
        cfg = EmailConfig.from_env()
        timestamp_str = time.strftime("%Y-%m-%d %H:%M:%S UTC", time.gmtime())
        context = {
            "incident_id": incident_id,
            "title": title,
            "severity": (severity or "MEDIUM").upper(),
            "approved_by": approved_by,
            "timestamp": timestamp_str,
            "verification_details": verification_details,
            "command_output": command_output or "Remediation completed cleanly with exit code 0.",
            "dashboard_url": cfg.dashboard_url,
        }
        html_body = self.render_template("incident_resolution.html", context)
        text_body = (
            f"[RESOLVED] Incident Resolved: {title}\n"
            f"Incident ID: {incident_id}\n"
            f"Severity: {context['severity']}\n"
            f"Approved/Executed By: {approved_by}\n"
            f"Verification: {verification_details}\n"
        )
        subject = f"[RESOLVED] {title} ({incident_id[:8]})"
        return self.send_html_email(subject=subject, html_body=html_body, text_body=text_body, to_email=target_email)

    def send_escalation_alert(
        self,
        incident_id: str,
        title: str,
        reason: str,
        failure_details: str,
        target_email: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Render and send the HTML P1 escalation email."""
        cfg = EmailConfig.from_env()
        timestamp_str = time.strftime("%Y-%m-%d %H:%M:%S UTC", time.gmtime())
        context = {
            "incident_id": incident_id,
            "title": title,
            "reason": reason,
            "failure_details": failure_details,
            "timestamp": timestamp_str,
            "dashboard_url": cfg.dashboard_url,
        }
        html_body = self.render_template("incident_escalation.html", context)
        text_body = (
            f"[P1 ESCALATION] {title}\n"
            f"Incident ID: {incident_id}\n"
            f"Reason: {reason}\n"
            f"Details: {failure_details}\n"
            f"Immediate manual intervention required.\n"
        )
        subject = f"[P1 ESCALATION] Manual Action Required: {title}"
        return self.send_html_email(subject=subject, html_body=html_body, text_body=text_body, to_email=target_email)
