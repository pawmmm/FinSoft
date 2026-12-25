"""Secret stores: where API keys and the session-signing key are kept. Values never reach a database,
a log or the browser (only a fragment of an API key does, see ``connections.keys``).

- ``KeychainStore``: the macOS Keychain, read and written by this process (items it created).
- ``SecurityCliStore``: Keychain items created with Apple's ``security`` tool, read and written through
  that tool so macOS does not ask to grant this process access (value passed on stdin).
- ``EncryptedFileStore``: one encrypted file in the data directory (Fernet: AES-128-CBC + HMAC-SHA256),
  its key from the environment or a mounted secret file — for servers and containers.
- ``MemoryStore``: tests.

Every store maps (service, account) → a string.
"""

import ctypes
import fcntl
import json
import os
import re
import subprocess
import sys
from contextlib import contextmanager
from ctypes import byref, c_char_p, c_int32, c_uint32, c_void_p
from dataclasses import dataclass
from pathlib import Path

NAME = re.compile(r"[A-Za-z0-9_.\-@:]{1,128}")
APP_SERVICE = "org.finsoft.server"           # the app's own secrets (session-signing key)


class SecretStoreError(RuntimeError):
    def __init__(self, code, message):
        super().__init__(message)
        self.code, self.message = code, message


def _check(service, account):
    if not NAME.fullmatch(service or "") or not NAME.fullmatch(account or ""):
        raise ValueError("Secret names use letters, digits and . _ - @ : only")


class SecretStore:
    kind = "abstract"

    def get(self, service, account):
        raise NotImplementedError

    def set(self, service, account, value):
        raise NotImplementedError


class MemoryStore(SecretStore):
    kind = "memory"

    def __init__(self, items=None):
        self.items = dict(items or {})

    def get(self, service, account):
        return self.items.get((service, account))

    def set(self, service, account, value):
        _check(service, account)
        self.items[(service, account)] = value


class KeychainStore(SecretStore):
    kind = "keychain"
    NOT_FOUND = -25300                       # errSecItemNotFound

    def _libraries(self):
        if sys.platform != "darwin":
            raise SecretStoreError("keychain_unavailable", "The Keychain exists only on macOS; set FINSOFT_SECRETS=file.")
        security = ctypes.CDLL("/System/Library/Frameworks/Security.framework/Security")
        core = ctypes.CDLL("/System/Library/Frameworks/CoreFoundation.framework/CoreFoundation")
        security.SecKeychainFindGenericPassword.argtypes = [c_void_p, c_uint32, c_char_p, c_uint32, c_char_p,
                                                           ctypes.POINTER(c_uint32), ctypes.POINTER(c_void_p), ctypes.POINTER(c_void_p)]
        security.SecKeychainFindGenericPassword.restype = c_int32
        security.SecKeychainAddGenericPassword.argtypes = [c_void_p, c_uint32, c_char_p, c_uint32, c_char_p,
                                                          c_uint32, c_void_p, ctypes.POINTER(c_void_p)]
        security.SecKeychainAddGenericPassword.restype = c_int32
        security.SecKeychainItemModifyAttributesAndData.argtypes = [c_void_p, c_void_p, c_uint32, c_void_p]
        security.SecKeychainItemModifyAttributesAndData.restype = c_int32
        security.SecKeychainItemFreeContent.argtypes = [c_void_p, c_void_p]
        security.SecKeychainItemFreeContent.restype = c_int32
        core.CFRelease.argtypes = [c_void_p]
        core.CFRelease.restype = None
        return security, core

    def get(self, service, account):
        security, core = self._libraries()
        svc, acct = service.encode(), account.encode()
        length, data, item = c_uint32(), c_void_p(), c_void_p()
        status = security.SecKeychainFindGenericPassword(None, len(svc), svc, len(acct), acct, byref(length), byref(data), byref(item))
        if status == self.NOT_FOUND:
            return None
        if status:
            raise SecretStoreError("keychain_locked", "The Keychain item is locked or access was denied.")
        try:
            return ctypes.string_at(data, length.value).decode()
        except UnicodeError:
            raise SecretStoreError("secret_invalid", "The stored secret is not text.") from None
        finally:
            security.SecKeychainItemFreeContent(None, data)
            if item:
                core.CFRelease(item)

    def set(self, service, account, value):
        _check(service, account)
        security, core = self._libraries()
        svc, acct, raw = service.encode(), account.encode(), value.encode()
        length, data, item = c_uint32(), c_void_p(), c_void_p()
        status = security.SecKeychainFindGenericPassword(None, len(svc), svc, len(acct), acct, byref(length), byref(data), byref(item))
        try:
            if status == 0:
                security.SecKeychainItemFreeContent(None, data)
                status = security.SecKeychainItemModifyAttributesAndData(item, None, len(raw), c_char_p(raw))
            elif status == self.NOT_FOUND:      # never create a duplicate after an access error
                status = security.SecKeychainAddGenericPassword(None, len(svc), svc, len(acct), acct, len(raw), c_char_p(raw), None)
            if status:
                raise SecretStoreError("keychain_write", "The Keychain did not save the secret. Unlock it or allow access and retry.")
        finally:
            if item:
                core.CFRelease(item)


class SecurityCliStore(SecretStore):
    kind = "keychain"

    def __init__(self, runner=subprocess.run):
        self.run = runner

    def get(self, service, account):
        found = self.run(["security", "find-generic-password", "-s", service, "-a", account, "-w"],
                         capture_output=True, text=True)
        return (found.stdout.strip() or None) if found.returncode == 0 else None

    def set(self, service, account, value):
        _check(service, account)
        if '"' in value or "\\" in value or "\n" in value:
            raise ValueError("The secret contains characters the Keychain tool cannot take")
        command = f'add-generic-password -U -s "{service}" -a "{account}" -w "{value}"\n'
        done = self.run(["security", "-i"], input=command, capture_output=True, text=True)
        if done.returncode != 0 or "error" in (done.stderr or "").lower():
            raise SecretStoreError("keychain_write", "The Keychain did not save the key. Unlock the Keychain or allow access and retry.")


class EncryptedFileStore(SecretStore):
    kind = "file"

    def __init__(self, path, key):
        from cryptography.fernet import Fernet
        if not key:
            raise SecretStoreError("secret_key_missing", "Set FINSOFT_SECRET_KEY or FINSOFT_SECRET_KEY_FILE "
                                   "(create a key with: python -m finsoft secret-key).")
        try:
            self.fernet = Fernet(key.encode() if isinstance(key, str) else key)
        except (ValueError, TypeError):
            raise SecretStoreError("secret_key_invalid", "The secret key is not a valid key (python -m finsoft secret-key makes one).") from None
        self.path = Path(path)

    @staticmethod
    def new_key():
        from cryptography.fernet import Fernet
        return Fernet.generate_key().decode()

    @contextmanager
    def _locked(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        lock = self.path.with_name(self.path.name + ".lock")
        with open(lock, "a+b") as handle:
            os.chmod(lock, 0o600)
            fcntl.flock(handle, fcntl.LOCK_EX)
            yield

    def _read(self):
        from cryptography.fernet import InvalidToken
        if not self.path.exists():
            return {}
        try:
            return json.loads(self.fernet.decrypt(self.path.read_bytes()))
        except InvalidToken:
            raise SecretStoreError("secret_key_wrong", "The secrets file cannot be opened with this key.") from None

    def get(self, service, account):
        with self._locked():
            return self._read().get(f"{service}\n{account}")

    def set(self, service, account, value):
        _check(service, account)
        with self._locked():
            items = self._read()
            items[f"{service}\n{account}"] = value
            temporary = self.path.with_name(self.path.name + ".new")
            descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            with os.fdopen(descriptor, "wb") as out:
                out.write(self.fernet.encrypt(json.dumps(items, sort_keys=True).encode()))
                out.flush()
                os.fsync(out.fileno())
            os.replace(temporary, self.path)


@dataclass
class Secrets:
    """The stores an installation uses: ``app`` for secrets FinSoft creates and reads itself; ``tool`` for
    Keychain items made with Apple's ``security`` tool (the same store as ``app`` outside the Keychain)."""
    app: SecretStore
    tool: SecretStore

    @property
    def kind(self):
        return self.app.kind


def open_secrets(config):
    if config.secrets == "file":
        store = EncryptedFileStore(config.secrets_path, config.secret_key)
        return Secrets(store, store)
    return Secrets(KeychainStore(), SecurityCliStore())


def memory_secrets(items=None):
    store = MemoryStore(items)
    return Secrets(store, store)
