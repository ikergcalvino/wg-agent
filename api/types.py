"""The formats the API accepts: every value from a client is checked by one of these types before it reaches wg."""

import re
from ipaddress import IPv4Address, IPv6Address, ip_interface, ip_network
from typing import Annotated

from pydantic import AfterValidator, Field, WithJsonSchema

# 32 bytes in base64: 43 characters, the last one with its two low bits unused, and "=".
WG_KEY_PATTERN = re.compile(r"^[A-Za-z0-9+/]{42}[AEIMQUYcgkosw048]=$")
# wg-quick's rule for interface names.
INTERFACE_NAME_PATTERN = re.compile(r"^[a-zA-Z0-9_=+.-]{1,15}$")
# Words wg show reads as commands, not names: `wg show all dump` would return every interface, private keys included.
RESERVED_INTERFACE_NAMES = ("all", "interfaces")
# A number as wg parses it: in hexadecimal only with a lowercase "0x". "off", in any case, is checked before it.
FWMARK_PATTERN = re.compile(r"^(0x[0-9a-fA-F]+|[0-9]+)$")
# host:port, where host is an IPv4 address, a hostname or a bracketed IPv6 address. Its scope id, if any, is an
# interface name: ipaddress alone takes any character there, newlines included.
ENDPOINT_PATTERN = re.compile(
    r"^(?:\[(?P<ipv6>[0-9A-Fa-f:.]+(?:%[a-zA-Z0-9_=+.-]{1,15})?)\]|(?P<host>[^:\[\]]+)):(?P<port>[0-9]{1,5})$"
)
# Digits, hex letters, dots, colons and a mask, for addresses and allowed IPs: ipaddress alone also takes an IPv6 scope
# id ("%..."), which may hold any character, newlines included, and the address is written to the .conf.
ADDRESS_PATTERN = re.compile(r"^[0-9A-Fa-f.:/]+$")
HOSTNAME_PATTERN = re.compile(
    r"^(?=.{1,253}$)[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?(?:\.[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?)*$"
)


def _check_wg_key(value: str) -> str:
    if not WG_KEY_PATTERN.fullmatch(value):
        raise ValueError("Invalid WireGuard key: expected 44 base64 characters, as printed by wg genkey or wg pubkey")
    return value


def _check_interface_name(value: str) -> str:
    if not INTERFACE_NAME_PATTERN.fullmatch(value):
        raise ValueError("Invalid interface name: expected 1 to 15 letters, digits or _=+.-")
    if value in RESERVED_INTERFACE_NAMES:
        raise ValueError(f"Invalid interface name: '{value}' is reserved by wg")
    return value


def _check_address(value: str) -> str:
    for item in value.split(","):
        address = item.strip(" ")  # only spaces: a newline would start a new line in the .conf
        try:
            if not ADDRESS_PATTERN.fullmatch(address):
                raise ValueError
            ip_interface(address)
        except ValueError:
            raise ValueError(f"Invalid address: {address}") from None
    return value


def _check_fwmark(value: str) -> str:
    if value.lower() != "off" and (
        not FWMARK_PATTERN.fullmatch(value) or int(value, 16 if value.startswith("0x") else 10) > 0xFFFFFFFF
    ):
        raise ValueError("Invalid fwmark: expected 'off' or a 32-bit number, in decimal or in hexadecimal with '0x'")
    return value


def _check_allowed_ips(value: str) -> str:
    if value:  # an empty string clears the list
        for item in value.split(","):
            cidr = item.strip(" ")
            network = cidr[1:] if cidr[:1] in ("+", "-") else cidr
            try:
                if not ADDRESS_PATTERN.fullmatch(network):
                    raise ValueError
                ip_network(network, strict=False)
            except ValueError:
                raise ValueError(f"Invalid allowed IP: {cidr}") from None
    return value


def _check_endpoint(value: str) -> str:
    match = ENDPOINT_PATTERN.fullmatch(value)
    try:
        if not match or not 1 <= int(match["port"]) <= 65535:
            raise ValueError
        if match["ipv6"] is not None:
            IPv6Address(match["ipv6"])
        elif not HOSTNAME_PATTERN.fullmatch(match["host"]):
            IPv4Address(match["host"])
    except ValueError:
        raise ValueError("Invalid endpoint: expected IPv4:port, [IPv6]:port or hostname:port") from None
    return value


# The pattern goes in the OpenAPI schema too, so clients see the format; the validator keeps its own error message.
WireGuardKey = Annotated[
    str, AfterValidator(_check_wg_key), WithJsonSchema({"type": "string", "pattern": WG_KEY_PATTERN.pattern})
]
InterfaceName = Annotated[
    str,
    AfterValidator(_check_interface_name),
    WithJsonSchema({"type": "string", "pattern": INTERFACE_NAME_PATTERN.pattern}),
]
Address = Annotated[str, AfterValidator(_check_address)]
Fwmark = Annotated[str, AfterValidator(_check_fwmark)]
Port = Annotated[int, Field(ge=0, le=65535)]
AllowedIPs = Annotated[str, AfterValidator(_check_allowed_ips)]
Endpoint = Annotated[str, AfterValidator(_check_endpoint)]
Keepalive = Annotated[int, Field(ge=0, le=65535)]
