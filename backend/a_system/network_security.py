from __future__ import annotations

import ipaddress
import socket

from .errors import AppError


def resolve_allowed_host(host: str, port: int, allowed_networks: list[str]) -> list[str]:
    try:
        networks = [ipaddress.ip_network(value, strict=False) for value in allowed_networks]
    except ValueError as exc:
        raise RuntimeError("ALLOWED_DATABASE_NETWORKS contains an invalid CIDR") from exc
    try:
        records = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    except socket.gaierror as exc:
        raise AppError(422, "database_host_unresolved", "Database host cannot be resolved") from exc
    addresses = sorted({item[4][0] for item in records})
    if not addresses:
        raise AppError(422, "database_host_unresolved", "Database host cannot be resolved")
    rejected = [
        value
        for value in addresses
        if not any(ipaddress.ip_address(value) in network for network in networks)
    ]
    if rejected:
        raise AppError(
            422,
            "database_host_not_allowed",
            "Database host is outside the allowed networks",
            f"Rejected resolved addresses: {', '.join(rejected)}",
        )
    return addresses
