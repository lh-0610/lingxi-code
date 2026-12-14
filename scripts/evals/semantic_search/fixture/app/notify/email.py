"""Reminder e-mails for tasks that are about to be due."""
import smtplib
from email.message import EmailMessage

from ..models import Task


def build_reminder(task: Task, recipient: str, sender: str) -> EmailMessage:
    msg = EmailMessage()
    msg["Subject"] = f"Reminder: {task.title} is due {task.due:%Y-%m-%d %H:%M}"
    msg["From"] = sender
    msg["To"] = recipient
    msg.set_content(
        f"Hi,\n\nyour task \"{task.title}\" is due soon.\n\n"
        f"Notes: {task.notes or '-'}\n\n-- TaskHub"
    )
    return msg


def send_reminder_email(task: Task, recipient: str, settings) -> None:
    """通过 SMTP 给用户发任务到期提醒邮件。"""
    msg = build_reminder(task, recipient, settings.reminder_sender)
    with smtplib.SMTP(settings.smtp_host, settings.smtp_port, timeout=10) as smtp:
        smtp.send_message(msg)


def due_soon(tasks, now, within_hours: int = 24):
    return [t for t in tasks if t.due and not t.done and 0 <= (t.due - now).total_seconds() <= within_hours * 3600]
