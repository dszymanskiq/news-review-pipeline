from .base import OutboxMessage


def preview(message: OutboxMessage) -> str:
    body = message.text_body or message.html_body or ""
    return f"To: {message.recipient}\nSubject: {message.subject}\n\n{body}"
