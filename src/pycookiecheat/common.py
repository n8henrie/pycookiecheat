"""Common code for pycookiecheat."""

from __future__ import annotations

import ipaddress
import logging
import typing as t
import urllib.parse
from dataclasses import dataclass
from enum import StrEnum, unique
from pathlib import Path
from warnings import warn

import pycookiecheat

logger = logging.getLogger(__name__)


@dataclass
class Cookie:
    """Internal helper class used to represent a cookie only during processing.

    Cookies returned to the user from the public API are dicts, not instances
    of this class.
    """

    name: str
    value: str
    host_key: str
    path: str
    expires_utc: int
    is_secure: int

    def as_cookie_file_line(self) -> str:
        """Return a string for a Netscape-style cookie file usable by curl.

        See details at http://www.cookiecentral.com/faq/#3.5
        """
        return "\t".join(
            [
                self.host_key,
                "TRUE",
                self.path,
                "TRUE" if self.is_secure else "FALSE",
                str(self.expires_utc),
                self.name,
                self.value,
            ]
        )


def _is_ip_address(hostname: str) -> bool:
    """Tell whether `hostname` is an IP address (IPv6 between brackets)."""
    try:
        ipaddress.ip_address(hostname.removeprefix("[").removesuffix("]"))
    except ValueError:
        return False
    return True


def generate_host_keys(hostname: str) -> t.Iterator[str]:
    """Yield keys for `hostname`, from least to most specific.

    Given a hostname like foo.example.com, this yields the key sequence:

    example.com
    .example.com
    foo.example.com
    .foo.example.com

    Treat hosts without a dot (such as "localhost" or an intranet name) and
    IP addresses explicitly by returning only themselves.
    """
    if "." not in hostname or _is_ip_address(hostname):
        yield hostname
        return

    labels = hostname.split(".")
    for i in range(2, len(labels) + 1):
        domain = ".".join(labels[-i:])
        yield domain
        yield "." + domain


def deprecation_warning(msg: str) -> None:
    """Raise a deprecation warning with the provided message.

    `stacklevel=3` tries to show the appropriate calling code to the user.
    """
    warn(msg, DeprecationWarning, stacklevel=3)


@unique
class BrowserType(StrEnum):
    """Provide discrete values for recognized browsers.

    This utility class helps ensure that the requested browser is specified
    precisely or fails early by matching against user input; internally this
    enum should be preferred as compared to passing strings.

    >>> "chrome" is BrowserType.CHROME
    True
    """

    BRAVE = "brave"
    CHROME = "chrome"
    CHROMIUM = "chromium"
    FIREFOX = "firefox"
    SLACK = "slack"
    VIVALDI = "vivaldi"

    # https://mypy.readthedocs.io/en/stable/common_issues.html#incompatible-overrides
    @classmethod
    def _missing_(cls, value: str) -> BrowserType:  # type: ignore[override]
        """Provide case-insensitive matching for input values.

        >>> BrowserType("chrome")
        <BrowserType.CHROME: 'chrome'>
        >>> BrowserType("FiReFoX")
        <BrowserType.FIREFOX: 'firefox'>
        >>> BrowserType("edge")
        Traceback (most recent call last):
        ValueError: 'edge' is not a valid BrowserType
        """
        folded = value.casefold()
        for member in cls:
            if member.value == folded:
                return member
        raise ValueError(f"{value!r} is not a valid {cls.__qualname__}")


def write_cookie_file(path: Path | str, cookies: list[Cookie]) -> None:
    """Write cookies to a file in Netscape Cookie File format."""
    path = Path(path)
    # Some programs won't recognize this as a valid cookie file without the
    # header
    output = (
        "\n".join(
            ["# Netscape HTTP Cookie File"]
            + [c.as_cookie_file_line() for c in cookies]
        )
        + "\n"
    )
    path.write_text(output)


def get_domain(url: str) -> str:
    """Return the host of url, as browsers store it for cookies.

    That is without the port or the credentials, in lower case, and with IPv6
    addresses between brackets.

    If the scheme is not specified, `https://` is assumed.
    """
    # Without "//", urlsplit("example.org:8443") takes "example.org" for the
    # scheme
    if "//" not in url:
        url = f"https://{url}"

    hostname = urllib.parse.urlsplit(url).hostname or ""
    if ":" in hostname:
        return f"[{hostname}]"
    return hostname


def get_cookies(
    url: str,
    *,
    browser: BrowserType = BrowserType.CHROME,
    as_cookies: bool = False,
    cookie_file: Path | str | None = None,
    curl_cookie_file: str | None = None,
    password: bytes | str | None = None,
    firefox_profile_name: str | None = None,
) -> dict | list[Cookie]:
    """Retrieve cookies from supported browsers on MacOS or Linux.

    Common entrypoint that passes parameters on to `chrome_cookies` or
    `firefox_cookies`

    To facilitate comparison, please try to keep arguments ordered as:
        - `url`, `browser`
        - other parameters common to both above functions, alphabetical
        - parameters with unique to either above function, alphabetical

    Args:
        url: Domain from which to retrieve cookies, starting with http(s)
        browser: Enum variant representing browser of interest
        as_cookies: Return `list[Cookie]` instead of `dict`
        cookie_file: path to alternate file to search for cookies
        curl_cookie_file: Path to save the cookie file to be used with cURL
        password: Optional system password. Unused for Firefox.
        firefox_profile_name: Subdirectory name (or glob pattern) of the
                      Firefox profile to search for cookies (e.g.,
                      ashu3ae.default) -- if none given it will find the
                      configured default profile. Unused for non-Firefox
                      browsers
    Returns:
        Dictionary of cookie values for URL
    """
    if browser == BrowserType.FIREFOX:
        cookies = pycookiecheat.firefox_cookies(
            url,
            browser=browser,
            as_cookies=as_cookies,
            cookie_file=cookie_file,
            curl_cookie_file=curl_cookie_file,
            profile_name=firefox_profile_name,
        )
    else:
        cookies = pycookiecheat.chrome_cookies(
            url,
            browser=browser,
            as_cookies=as_cookies,
            cookie_file=cookie_file,
            curl_cookie_file=curl_cookie_file,
            password=password,
        )

    return cookies
