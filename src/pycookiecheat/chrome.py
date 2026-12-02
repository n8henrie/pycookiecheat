"""pycookiecheat.py :: Retrieve and decrypt cookies from Chrome.

See relevant post at https://n8henrie.com/2013/11/use-chromes-cookies-for-easier-downloading-with-python-requests/  # noqa

Use your browser's cookies to make grabbing data from login-protected sites
easier. Intended for use with Python Requests http://python-requests.org

Accepts a URL from which it tries to extract a domain. If you want to force the
domain, just send it the domain you'd like to use instead.
"""

from __future__ import annotations

import logging
import sqlite3
import sys
from pathlib import Path

import keyring
from cryptography.hazmat.primitives.ciphers import Cipher
from cryptography.hazmat.primitives.ciphers.algorithms import AES
from cryptography.hazmat.primitives.ciphers.modes import CBC
from cryptography.hazmat.primitives.hashes import SHA1
from cryptography.hazmat.primitives.kdf.pbkdf2 import PBKDF2HMAC

from pycookiecheat.common import (
    BrowserType,
    Cookie,
    generate_host_keys,
    get_domain,
    write_cookie_file,
)

logger = logging.getLogger(__name__)


def clean(decrypted: bytes) -> str:
    r"""Strip padding from decrypted value.

    Remove number indicated by padding
    e.g. if last is '\x0e' then ord('\x0e') == 14, so take off 14.

    Args:
        decrypted: decrypted value
    Returns:
        decrypted, stripped of padding
    """
    last = decrypted[-1]
    if isinstance(last, int):
        return decrypted[:-last].decode("utf8")

    try:
        cleaned = decrypted[: -ord(last)].decode("utf8")
    except UnicodeDecodeError:
        logging.error(
            "UTF8 decoding of the decrypted cookie failed. This is most often "
            "due to attempting decryption with an incorrect key. Consider "
            "searching the pycookiecheat issues for `UnicodeDecodeError`."
        )
        raise

    return cleaned


def chrome_decrypt(
    encrypted_value: bytes,
    key: bytes,
    init_vector: bytes,
    cookie_database_version: int,
) -> str:
    """Decrypt Chrome/Chromium's encrypted cookies.

    Args:
        encrypted_value: Encrypted cookie from Chrome/Chromium's cookie file
        key: Key to decrypt encrypted_value
        init_vector: Initialization vector for decrypting encrypted_value
    Returns:
        Decrypted value of encrypted_value
    """
    # Encrypted cookies should be prefixed with 'v10' or 'v11' according to the
    # Chromium code. Strip it off.
    encrypted_value = encrypted_value[3:]

    cipher = Cipher(
        algorithm=AES(key),
        mode=CBC(init_vector),
    )
    decryptor = cipher.decryptor()
    decrypted = decryptor.update(encrypted_value) + decryptor.finalize()

    if cookie_database_version >= 24:
        # Cookies in database version 24 and later include a SHA256
        # hash of the domain to the start of the encrypted value.
        # https://github.com/chromium/chromium/blob/280265158d778772c48206ffaea788c1030b9aaa/net/extras/sqlite/sqlite_persistent_cookie_store.cc#L223-L224  # noqa
        decrypted = decrypted[32:]

    return clean(decrypted)


def get_macos_config(browser: BrowserType) -> dict:
    """Get settings for getting Chrome/Chromium cookies on MacOS.

    Args:
        browser: Enum variant representing browser of interest
    Returns:
        Config dictionary for Chrome/Chromium cookie decryption
    """
    app_support = Path("Library/Application Support")

    match browser:
        case BrowserType.CHROME:
            cookies_suffix = "Google/Chrome/Default/Cookies"
        case BrowserType.CHROMIUM:
            cookies_suffix = "Chromium/Default/Cookies"
        case BrowserType.BRAVE:
            cookies_suffix = "BraveSoftware/Brave-Browser/Default/Cookies"
        case BrowserType.SLACK:
            cookies_suffix = "Slack/Cookies"
        case BrowserType.VIVALDI:
            cookies_suffix = "Vivaldi/Default/Cookies"
        case _:
            errmsg = (
                f"{browser} is not a valid BrowserType for {__name__}"
                ".get_macos_config"
            )
            raise ValueError(errmsg)

    # Cookie location and keyring username in MacOS depends on whether the
    # application was installed from the App Store or direct download. To find
    # out, we simply assume it's direct download and fall back to App Store if
    # it's not there. Currently this distinction is only known for Slack, so
    # that is the only case handled here.
    cookie_file = "~" / app_support / cookies_suffix
    browser_name = browser.title()
    match browser:
        case BrowserType.SLACK if not cookie_file.expanduser().exists():
            cookie_file = (
                "~/Library/Containers/com.tinyspeck.slackmacgap/Data"
                / app_support
                / cookies_suffix
            )
            keyring_username = f"{browser_name} App Store Key"
        case BrowserType.SLACK:
            keyring_username = f"{browser_name} Key"
        case _:
            keyring_username = browser_name

    keyring_service_name = f"{browser_name} Safe Storage"
    key_material = keyring.get_password(keyring_service_name, keyring_username)
    if key_material is None:
        errmsg = (
            "Could not find a password for the pair "
            f"({keyring_service_name}, {keyring_username}). Please manually "
            "verify they exist in `Keychain Access.app`."
        )
        raise ValueError(errmsg)

    config = {
        "key_material": key_material,
        "iterations": 1003,
        "cookie_file": cookie_file,
    }
    return config


def get_linux_config(browser: BrowserType) -> dict:
    """Get the settings for Chrome/Chromium cookies on Linux.

    Args:
        browser: Enum variant representing browser of interest
    Returns:
        Config dictionary for Chrome/Chromium cookie decryption
    """
    match browser:
        case BrowserType.CHROME:
            cookies_suffix = "google-chrome/Default/Cookies"
        case BrowserType.CHROMIUM:
            cookies_suffix = "chromium/Default/Cookies"
        case BrowserType.BRAVE:
            cookies_suffix = "BraveSoftware/Brave-Browser/Default/Cookies"
        case BrowserType.SLACK:
            cookies_suffix = "Slack/Cookies"
        case _:
            raise ValueError(f"{browser} not supported on linux")

    cookie_file = Path("~/.config") / cookies_suffix

    # Set the default linux password
    config = {
        "key_material": "peanuts",
        "iterations": 1,
        "cookie_file": cookie_file,
    }

    browser_name = browser.title()

    # Try to get pass from Gnome / libsecret if it seems available
    # https://github.com/n8henrie/pycookiecheat/issues/12
    key_material = None
    try:
        import gi

        gi.require_version("Secret", "1")
        from gi.repository import Secret
    except ImportError:
        logger.info("Was not able to import `Secret` from `gi.repository`")
    else:
        flags = Secret.ServiceFlags.LOAD_COLLECTIONS
        service = Secret.Service.get_sync(flags)

        gnome_keyring = service.get_collections()
        unlocked_keyrings = service.unlock_sync(gnome_keyring).unlocked

        # While Slack on Linux has its own Cookies file, the password
        # is stored in a keyring named the same as Chromium's, but with
        # an "application" attribute of "Slack".
        keyring_name = f"{browser_name} Safe Storage"

        for unlocked_keyring in unlocked_keyrings:
            for item in unlocked_keyring.get_items():
                if item.get_label() == keyring_name:
                    item_app = item.get_attributes().get(
                        "application", browser
                    )
                    if item_app.lower() != browser.lower():
                        continue
                    item.load_secret_sync()
                    key_material = item.get_secret().get_text()
                    break
            else:
                # Inner loop didn't `break`, keep looking
                continue

            # Inner loop did `break`, so `break` outer loop
            break

    # Try to get pass from keyring, which should support KDE / KWallet
    # if dbus-python is installed.
    if key_material is None:
        try:
            key_material = keyring.get_password(
                f"{browser_name} Keys",
                f"{browser_name} Safe Storage",
            )
        except RuntimeError:
            logger.info("Was not able to access secrets from keyring")

    # Overwrite the default only if a different password has been found
    if key_material is not None:
        config["key_material"] = key_material

    return config


def chrome_cookies(
    url: str,
    *,
    browser: BrowserType = BrowserType.CHROME,
    as_cookies: bool = False,
    cookie_file: Path | str | None = None,
    curl_cookie_file: Path | str | None = None,
    password: bytes | str | None = None,
) -> dict | list[Cookie]:
    """Retrieve cookies from Chrome/Chromium on MacOS or Linux.

    To facilitate comparison, please try to keep arguments in `chrome_cookies`
    and `firefox_cookies` ordered as:
        - `url`, `browser`
        - other parameters common to both above functions, alphabetical
        - parameters with unique to either above function, alphabetical

    Args:
        url: Domain from which to retrieve cookies, starting with http(s)
        browser: Enum variant representing browser of interest
        as_cookies: Return `list[Cookie]` instead of `dict`
        cookie_file: Path to alternate file to search for cookies
        curl_cookie_file: Path to save the cookie file to be used with cURL
        password: Optional system password
    Returns:
        Dictionary of cookie values for URL
    """
    domain = get_domain(url)

    # Force a ValueError early if a string of an unrecognized browser is passed
    browser = BrowserType(browser)

    # If running Chrome on MacOS
    match sys.platform:
        case "darwin":
            config = get_macos_config(browser)
        case platform if platform.startswith("linux"):
            config = get_linux_config(browser)
        case _:
            raise OSError("This script only works on MacOS or Linux.")

    # NB 20261201: the salt is now `b"pepper"` in certain contexts, for example
    # on macOS when using a non-default keychain location. In these
    # contexts, one would either need to update the salt below or use the
    # `--disable-features=KeychainKeyProviderUserDataDirProtection` flag,
    # which is the approach we are taking in our tests.
    # See also: https://github.com/chromium/chromium/blob/0de985b1a47f5a7047824c742e6db9e0e8a095d9/chrome/browser/browser_process_impl.cc#L1707
    config.update(
        {
            "init_vector": b" " * 16,
            "length": 16,
            "salt": b"saltysalt",
        }
    )

    if cookie_file is None:
        cookie_file = config["cookie_file"]
    cookie_file = Path(cookie_file)

    match password:
        case bytes():
            config["key_material"] = password
        case str():
            config["key_material"] = password.encode("utf8")
        case _ if isinstance(config["key_material"], str):
            config["key_material"] = config["key_material"].encode("utf8")

    kdf = PBKDF2HMAC(
        algorithm=SHA1(),
        iterations=config["iterations"],
        length=config["length"],
        salt=config["salt"],
    )
    enc_key = kdf.derive(config["key_material"])

    try:
        conn = sqlite3.connect(
            f"file:{cookie_file.expanduser()}?mode=ro", uri=True
        )
    except sqlite3.OperationalError as e:
        logger.error("Unable to connect to cookie_file at %s", cookie_file)
        raise e

    conn.row_factory = sqlite3.Row
    conn.text_factory = bytes

    sql = "select value from meta where key = 'version';"
    cookie_database_version = 0
    try:
        row = conn.execute(sql).fetchone()
        if row:
            cookie_database_version = int(row[0])
        else:
            logger.info("cookie database version not found in meta table")
    except sqlite3.OperationalError:
        logger.info("cookie database is missing meta table")

    # Check whether the column name is `secure` or `is_secure`
    secure_column_name = "is_secure"
    for (
        _sl_no,
        column_name,
        _data_type,
        _is_null,
        _default_val,
        _pk,
    ) in conn.execute("PRAGMA table_info(cookies)"):
        if column_name == "secure":
            secure_column_name = "secure AS is_secure"
            break

    sql = (
        f"select host_key, path, {secure_column_name}, "
        "expires_utc, name, value, encrypted_value "
        "from cookies where host_key like ?"
    )

    cookies: list[Cookie] = []
    for host_key in generate_host_keys(domain):
        for db_row in conn.execute(sql, (host_key,)):
            # if there is a not encrypted value or if the encrypted value
            # doesn't start with the 'v1[01]' prefix, return v
            row = dict(db_row)
            if not row["value"] and (
                row["encrypted_value"][:3] in {b"v10", b"v11"}
            ):
                row["value"] = chrome_decrypt(
                    row["encrypted_value"],
                    key=enc_key,
                    init_vector=config["init_vector"],
                    cookie_database_version=cookie_database_version,
                )
            del row["encrypted_value"]
            for key, value in row.items():
                if isinstance(value, bytes):
                    row[key] = value.decode("utf8")
            cookies.append(Cookie(**row))

    conn.rollback()

    if curl_cookie_file:
        write_cookie_file(curl_cookie_file, cookies)

    if as_cookies:
        return cookies

    return {c.name: c.value for c in cookies}
