"""
Email service for sending emails.
"""

import html
import logging
import smtplib
from email.mime.text import MIMEText
from email.mime.multipart import MIMEMultipart

from app.core.config import settings

logger = logging.getLogger(__name__)


def send_email(to_email: str, subject: str, html_content: str):
    """Send an email using SMTP."""
    try:
        msg = MIMEMultipart()
        msg['From'] = settings.SMTP_USERNAME or "noreply@trustworthy-ta.com"
        msg['To'] = to_email
        msg['Subject'] = subject
        msg.attach(MIMEText(html_content, 'html'))

        with smtplib.SMTP(settings.SMTP_HOST, settings.SMTP_PORT) as server:
            if settings.SMTP_USERNAME and settings.SMTP_PASSWORD:
                server.starttls()
                server.login(settings.SMTP_USERNAME, settings.SMTP_PASSWORD)
            server.send_message(msg)
        return True
    except Exception as e:
        logger.error(f"Failed to send email to {to_email}: {e}")
        return False


def send_verification_email(to_email: str, token: str):
    """Send verification email to user."""
    verification_link = f"{settings.FRONTEND_URL}/verify-email?token={token}"
    
    html_content = f"""
    <html>
        <body>
            <h1>Welcome to Trustworthy TA Agent!</h1>
            <p>Please click the link below to verify your email address:</p>
            <a href="{verification_link}">Verify Email</a>
            <p>This link will expire in 24 hours.</p>
        </body>
    </html>
    """
    
    return send_email(to_email, "Verify Your Email", html_content)


def send_password_reset_email(to_email: str, token: str):
    """Send password reset email to user."""
    reset_link = f"{settings.FRONTEND_URL}/reset-password?token={token}"
    
    html_content = f"""
    <html>
        <body>
            <h1>Password Reset Request</h1>
            <p>You requested to reset your password. Click the link below:</p>
            <a href="{reset_link}">Reset Password</a>
            <p>This link will expire in 24 hours.</p>
            <p>If you didn't request this, ignore this email.</p>
        </body>
    </html>
    """
    
    return send_email(to_email, "Password Reset Request", html_content)

def _one_line(text: str) -> str:
    """Join all whitespace into single spaces, so no line break can reach an email header."""
    return " ".join(text.split())


def send_announcement_email(
    to_email: str, course_name: str, title: str, body: str, course_url: str,
    updated: bool = False,
) -> bool:
    """Send one course announcement to one student.

    The teacher's words are escaped, so they show as plain text and cannot add
    HTML or links to the email; line breaks in the message are kept.
    """
    course = html.escape(course_name)
    heading = html.escape(title)
    message = html.escape(body).replace("\r\n", "\n").replace("\n", "<br>")
    link = html.escape(course_url, quote=True)
    intro = "Updated announcement in" if updated else "New announcement in"

    html_content = f"""
    <html>
        <body>
            <p style="color:#555">{intro} {course}</p>
            <h2>{heading}</h2>
            <p>{message}</p>
            <p><a href="{link}">Open the course</a></p>
            <p style="color:#888;font-size:12px">You get this email because you are enrolled in this course.</p>
        </body>
    </html>
    """

    subject = _one_line(f"[{course_name}] {title}")
    return send_email(to_email, subject, html_content)


def send_material_email(to_email: str, course_name: str, file_name: str, course_url: str) -> bool:
    """Tell one student that new course material is ready. The course and file names
    are escaped, and the subject is kept to one line."""
    course = html.escape(course_name)
    name = html.escape(file_name)
    link = html.escape(course_url, quote=True)

    html_content = f"""
    <html>
        <body>
            <p style="color:#555">New material in {course}</p>
            <h2>{name}</h2>
            <p>Your teacher added new material to the course. You can read it and ask the course assistant about it.</p>
            <p><a href="{link}">Open the course</a></p>
            <p style="color:#888;font-size:12px">You get this email because you are enrolled in this course.</p>
        </body>
    </html>
    """

    subject = _one_line(f"[{course_name}] New material: {file_name}")
    return send_email(to_email, subject, html_content)


def send_deadline_reminder_email(
    to_email: str, course_name: str, title: str, kind: str, due_text: str,
    description, course_url: str,
) -> bool:
    """Remind one student that a deadline is close. The teacher's words are escaped
    and the subject is kept to one line."""
    course = html.escape(course_name)
    heading = html.escape(title)
    what = html.escape(kind.capitalize())
    when = html.escape(due_text)
    details = ""
    if description:
        details = "<p>" + html.escape(description).replace("\r\n", "\n").replace("\n", "<br>") + "</p>"
    link = html.escape(course_url, quote=True)

    html_content = f"""
    <html>
        <body>
            <p style="color:#555">Reminder from {course}</p>
            <h2>{heading}</h2>
            <p><strong>{what}</strong> due <strong>{when}</strong></p>
            {details}
            <p><a href="{link}">Open the course</a></p>
            <p style="color:#888;font-size:12px">You get this email because you are enrolled in this course.</p>
        </body>
    </html>
    """

    subject = _one_line(f"[{course_name}] Reminder: {title} is due {due_text}")
    return send_email(to_email, subject, html_content)
