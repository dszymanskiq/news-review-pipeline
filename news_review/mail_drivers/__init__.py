from collections.abc import Callable

from .base import MailDriver
from .gmail import GmailDriver
from .n8n import N8nDriver
from .outlook import OutlookDriver
from .smtp import SMTPDriver

DRIVERS: dict[str, Callable[[], MailDriver]] = {
    "n8n": N8nDriver.from_env,
    "gmail": GmailDriver.from_env,
    "outlook": OutlookDriver.from_env,
    "smtp": SMTPDriver.from_env,
}
