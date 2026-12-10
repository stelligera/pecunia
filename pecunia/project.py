"""Public identity of the project used by the About dialog and by update checks.

Every value here is set only with a value confirmed by the maintainer; None means "not configured". None is a safe
state: the About dialog then omits the donation action, and update checks report that they are not configured
instead of contacting any service. The values are part of the build, never read from the network, the browser or
user files, so a release can never change which repository or which key Pecunia trusts. See
docs/UPDATES.md for the activation steps.
"""

from __future__ import annotations

import re

# GitHub repository "owner/name" of the official public releases (https://github.com/stelligera/pecunia).
REPOSITORY: str | None = "stelligera/pecunia"

# Public key of the release-signing key (ECDSA P-256), exactly the three values of the `.ispublickey` file written by
# `ISSigTool export-public-key`: key-id, public-x and public-y, each 64 lowercase hexadecimal characters.
# Exported and confirmed by the maintainer. Only these public values belong in the build; the private key stays
# offline with its owner. Configuring the channel does not enable automatic checks or change existing preferences.
UPDATE_PUBLIC_KEY: dict[str, str] | None = {
    "key-id": "09c28c794c0fb32bf4a9bfe9c4d86f6270c844ea79ec2bad890fcad7164e6aa8",
    "public-x": "f4976142b9668fa7f8bd68d7ab41eddfc2be78a6f0ffe145d5ff79a211ff057c",
    "public-y": "1f33530fc4c959784bf0a6a05783fa55f6f95e73d5e34dec60e99d290d69fab2",
}

# The single public HTTPS donation link chosen by the maintainer. It opens only when the user chooses it.
DONATION_URL: str | None = "https://paypal.me/flavioragnotti"

# Fixed project website, opened only by an explicit choice in About.
WEBSITE_URL: str = "https://stelligera.eu/"

_NAME = re.compile(r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,38})/[A-Za-z0-9._-]{1,100}")
_HEX64 = re.compile(r"[0-9a-f]{64}")
_DONATION = re.compile(r"https://[a-z0-9.-]+\.[a-z]{2,}/[A-Za-z0-9/_.?=&-]{0,200}")


def valid_repository(value: object) -> bool:
    return type(value) is str and _NAME.fullmatch(value) is not None and ".." not in value


def valid_public_key(value: object) -> bool:
    return (type(value) is dict and set(value) == {"key-id", "public-x", "public-y"}
            and all(type(item) is str and _HEX64.fullmatch(item) for item in value.values()))


def valid_donation_url(value: object) -> bool:
    return type(value) is str and _DONATION.fullmatch(value) is not None


def donation_url() -> str | None:
    """The configured donation link, or None. An invalid value is treated as not configured, never shown."""
    return DONATION_URL if valid_donation_url(DONATION_URL) else None
