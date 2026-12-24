"""What this installation is for, and who may reach it. The installer writes these settings.

"monitor" only watches. Whatever could submit or stop a job, open somebody's files or change something on
the server is not there at all. "full" has jobs, files and Jupyter as well.
"""

from __future__ import annotations

import ipaddress
import os
from collections.abc import Mapping
from dataclasses import dataclass
from urllib.parse import urlsplit


# What nobody may do where D-aquila only watches, administrators included.
WORK = frozenset({
    "jobs.submit", "jobs.cancel", "jobs.policy.manage", "files.manage", "templates.manage", "approvals.request", "approvals.decide",
})


@dataclass(frozen=True)
class Mode:
    name: str = "full"
    # The address it listens on.
    bind: str = "0.0.0.0"
    # Only people with a role may sign in: administrators, and those they named on the settings screen.
    admins_only: bool = False
    # D-aquila looks after a Prometheus of its own: its lists of nodes, and reading them again.
    collects: bool = True
    # Where jobs are submitted instead.
    ondemand_url: str = ""
    # These are administrators whatever the settings screen says, so that nobody can lock everybody out.
    admin_users: frozenset[str] = frozenset()
    admin_groups: frozenset[str] = frozenset()

    @property
    def monitor(self) -> bool:
        return self.name == "monitor"

    @property
    def local_only(self) -> bool:
        return ipaddress.ip_address(self.bind).is_loopback

    @property
    def off(self) -> frozenset[str]:
        """The permissions that nobody has here."""
        if not self.monitor:
            return frozenset()
        return WORK if self.collects else WORK | {"prometheus.manage"}


def web_address(text: str) -> bool:
    try:
        parts = urlsplit(text)
    except ValueError:
        return False
    return parts.scheme in {"http", "https"} and bool(parts.netloc)


def read(settings: Mapping[str, str]) -> Mode:
    """Stops the program when a setting makes no sense. A guess could open more than somebody meant to."""

    def value(name: str, default: str) -> str:
        return (settings.get(name) or "").strip() or default

    def names(name: str, default: str) -> frozenset[str]:
        return frozenset(part.strip() for part in value(name, default).split(",") if part.strip())

    def choice(name: str, default: str, options: tuple[str, str]) -> str:
        chosen = value(name, default).lower()
        if chosen not in options:
            raise SystemExit(f"{name} must be {options[0]} or {options[1]}, not {chosen}.")
        return chosen

    monitor = choice("D_AQUILA_MODE", "full", ("monitor", "full")) == "monitor"
    bind = value("D_AQUILA_BIND", "127.0.0.1" if monitor else "0.0.0.0")
    # The words that the installer takes, for somebody who writes one of them into .env.
    bind = {"all": "0.0.0.0", "tunnel": "127.0.0.1"}.get(bind.lower(), bind)
    try:
        ipaddress.ip_address(bind)
    except ValueError:
        raise SystemExit(f"D_AQUILA_BIND must be an IP address of this server, not {bind}.") from None
    address = value("D_AQUILA_ONDEMAND_URL", "")
    if address and not web_address(address):
        raise SystemExit(f"D_AQUILA_ONDEMAND_URL must start with http:// or https://, not {address}.")
    return Mode(
        name="monitor" if monitor else "full",
        bind=bind,
        admins_only=choice("D_AQUILA_LOGIN", "admins" if monitor else "everyone", ("admins", "everyone")) == "admins",
        collects=not monitor or value("D_AQUILA_COLLECT", "false").lower() in {"1", "true", "yes", "on"},
        ondemand_url=address,
        admin_users=names("D_AQUILA_ADMIN_USERS", ""),
        # On Ubuntu the administrators of a server are in "sudo". The settings screen already counts root and wheel.
        admin_groups=names("D_AQUILA_ADMIN_GROUPS", "sudo" if monitor else ""),
    )


MODE = read(os.environ)
