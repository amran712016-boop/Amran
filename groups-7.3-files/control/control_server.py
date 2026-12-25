"""Standalone control server for the «قروبات/تعليقات» app, meant to run on the owner's own hosting.

What it does, all from one page the owner opens with a master password:
  • Access codes — the owner makes a code for each user. The app does not open until the user types a code the
    server knows and the owner has not stopped. The owner can stop any code at any moment.
  • Keys — the owner puts the Gemini key and the Claude key here and picks which one writes the comments. The keys
    stay on this server (kept sealed on disk); they are never sent to the phones. The app sends the tweet's text
    (and its picture) to this server, and the server writes the reply with the owner's key and sends it back.

Nothing of the main groups/users server is touched: this is a separate service. The app reaches it the same way it
reaches the comments server today — an HTTPS link that carries the server's own certificate fingerprint, so no
certificate authority is needed and the app refuses any other certificate:

    https://<your-host>[:port]/<app-secret>#<certificate-fingerprint>

Run it:
    pip install flask
    python control_server.py                 # makes its data, certificate and secrets on first run, and prints
                                              # the owner page link and the app link.
Useful environment variables (all optional):
    CONTROL_DATA=./control-data              # where it keeps its data, certificate and secrets
    CONTROL_HOST=0.0.0.0   CONTROL_PORT=8443 # where it listens
    CONTROL_PUBLIC_HOST=example.com          # the host to print in the links (else the machine's)
    CONTROL_ADMIN_PASSWORD=...               # set/replace the owner password (else one is made and printed once)
"""
from __future__ import annotations

import base64
import bisect
import calendar
import csv
import errno
import functools
import io
import itertools
import gzip
import hashlib
import heapq
import hmac
import http.cookiejar
import json
import os
import re
import secrets
import shutil
import socket
import ssl
import struct
import subprocess
import sys
import tarfile
import threading
import time
import traceback
import urllib.error
import urllib.parse
import urllib.request
import zlib
from pathlib import Path
from urllib.parse import quote

from flask import Flask, Response, g, jsonify, redirect, request, send_file, session
from werkzeug.serving import ThreadedWSGIServer, WSGIRequestHandler

# ----------------------------------------------------------------------------- where everything lives
DATA_DIR = Path(os.environ.get("CONTROL_DATA") or (Path(__file__).resolve().parent / "control-data"))
SECRETS_PATH = DATA_DIR / "secrets.json"
CODES_PATH = DATA_DIR / "codes.json"
KEYS_PATH = DATA_DIR / "keys.json"
USAGE_PATH = DATA_DIR / "usage.json"
NOTICES_PATH = DATA_DIR / "notices.json"
CHAT_PATH = DATA_DIR / "chat.json"
ACTS_PATH = DATA_DIR / "acts.json"
SUPPORT_PATH = DATA_DIR / "support.json"
MOVE_PATH = DATA_DIR / "move.json"
FAILURES_PATH = DATA_DIR / "failures.json"
FAILURES_DIR = DATA_DIR / "failures"
SCRIPT_DIR = DATA_DIR / "script"
SUPPORT_DIR = DATA_DIR / "support"
CERT_PATH = DATA_DIR / "server.crt"
CERT_KEY_PATH = DATA_DIR / "server.key"

LISTEN_HOST = os.environ.get("CONTROL_HOST") or "0.0.0.0"
LISTEN_PORT = int(os.environ.get("CONTROL_PORT") or 8443)

TOKEN_DAYS = 30                      # how long an app stays unlocked before it must check the code again
LOCK = threading.Lock()


# ----------------------------------------------------------------------------- private files (owner-only on disk)
def read_private_json(path: Path) -> dict | None:
    try:
        loaded = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None
    except (OSError, json.JSONDecodeError):
        return None
    return loaded if isinstance(loaded, dict) else None


_known: dict[str, tuple] = {}


def known_of(path: Path, make):
    """make(what this file holds), made again only when the file has changed since (a count for the panel's top bar,
    asked for with every answer, does not read a big file each time)."""
    try:
        stat = path.stat()
        sign = (stat.st_mtime_ns, stat.st_size, stat.st_ino)
    except OSError:
        sign = None
    held = _known.get(str(path))
    if held is None or held[0] != sign:
        held = _known[str(path)] = (sign, make(read_private_json(path) or {}))
    return held[1]


def write_private_json(path: Path, payload: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(json.dumps(payload, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    try:
        os.chmod(temporary, 0o600)
    except OSError:
        pass
    temporary.replace(path)
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass


# ----------------------------------------------------------------------------- the server's own secrets
def new_secret(length: int = 40) -> str:
    return secrets.token_urlsafe(length)[:length].replace("-", "x").replace("_", "y")


def hash_password(password: str, salt: str) -> str:
    return hashlib.scrypt(password.encode("utf-8"), salt=bytes.fromhex(salt), n=1 << 14, r=8, p=1, dklen=32).hex()


# ---- Ed25519 (RFC 8032), pure Python: signs and checks the «ربط» move order (no crypto package needed) ----
_ED_P = 2 ** 255 - 19
_ED_L = 2 ** 252 + 27742317777372353535851937790883648493
_ED_D = -121665 * pow(121666, _ED_P - 2, _ED_P) % _ED_P
_ED_I = pow(2, (_ED_P - 1) // 4, _ED_P)


def _ed_xrecover(y: int) -> int:
    xx = (y * y - 1) * pow(_ED_D * y * y + 1, _ED_P - 2, _ED_P)
    x = pow(xx, (_ED_P + 3) // 8, _ED_P)
    if (x * x - xx) % _ED_P:
        x = x * _ED_I % _ED_P
    return _ED_P - x if x & 1 else x


_ED_BY = 4 * pow(5, _ED_P - 2, _ED_P) % _ED_P
_ED_BX = _ed_xrecover(_ED_BY)
_ED_B = (_ED_BX, _ED_BY, 1, _ED_BX * _ED_BY % _ED_P)


def _ed_add(p, q):
    x1, y1, z1, t1 = p
    x2, y2, z2, t2 = q
    a = (y1 - x1) * (y2 - x2) % _ED_P
    b = (y1 + x1) * (y2 + x2) % _ED_P
    c = t1 * 2 * _ED_D * t2 % _ED_P
    d = z1 * 2 * z2 % _ED_P
    e, f, g, h = b - a, d - c, d + c, b + a
    return (e * f % _ED_P, g * h % _ED_P, f * g % _ED_P, e * h % _ED_P)


def _ed_mul(s: int, p):
    q = (0, 1, 1, 0)
    while s > 0:
        if s & 1:
            q = _ed_add(q, p)
        p = _ed_add(p, p)
        s >>= 1
    return q


def _ed_encode(p) -> bytes:
    x, y, z, _ = p
    zi = pow(z, _ED_P - 2, _ED_P)
    x, y = x * zi % _ED_P, y * zi % _ED_P
    return (y | ((x & 1) << 255)).to_bytes(32, "little")


def _ed_decode(s: bytes):
    y = int.from_bytes(s, "little")
    sign, y = y >> 255, y & ((1 << 255) - 1)
    if y >= _ED_P:
        raise ValueError("bad point")
    x = _ed_xrecover(y)
    if (x & 1) != sign:
        x = _ED_P - x
    if (-x * x + y * y - 1 - _ED_D * x * x * y * y) % _ED_P or (x == 0 and sign):
        raise ValueError("bad point")
    return (x, y, 1, x * y % _ED_P)


def _ed_secret(seed: bytes) -> tuple[int, bytes]:
    h = hashlib.sha512(seed).digest()
    a = int.from_bytes(h[:32], "little")
    a = (a & ((1 << 254) - 8)) | (1 << 254)
    return a, h[32:]


def ed_public(seed: bytes) -> bytes:
    return _ed_encode(_ed_mul(_ed_secret(seed)[0], _ED_B))


def ed_sign(seed: bytes, message: bytes) -> bytes:
    a, prefix = _ed_secret(seed)
    public = _ed_encode(_ed_mul(a, _ED_B))
    r = int.from_bytes(hashlib.sha512(prefix + message).digest(), "little") % _ED_L
    big_r = _ed_encode(_ed_mul(r, _ED_B))
    k = int.from_bytes(hashlib.sha512(big_r + public + message).digest(), "little") % _ED_L
    return big_r + ((r + k * a) % _ED_L).to_bytes(32, "little")


def ed_verify(public: bytes, message: bytes, signature: bytes) -> bool:
    if len(public) != 32 or len(signature) != 64:
        return False
    try:
        point_a, point_r = _ed_decode(public), _ed_decode(signature[:32])
    except ValueError:
        return False
    s = int.from_bytes(signature[32:], "little")
    if s >= _ED_L:
        return False
    k = int.from_bytes(hashlib.sha512(signature[:32] + public + message).digest(), "little") % _ED_L
    return _ed_encode(_ed_mul(s, _ED_B)) == _ed_encode(_ed_add(point_r, _ed_mul(k, point_a)))


# ---- «الربط»: moving the apps to a new server ----
# A key pair made from the control panel's password alone (the same on any server with the same password): the
# apps keep its public half (sent with every check), and a move order signed with it is the only one they follow.
# Its private half is never kept: it is made again from the password when «ربط» is pressed.
# The order travels through a public relay (ntfy.sh), encrypted, on a topic named from the public key; apps that
# cannot reach their server read it there, check the signature, then move.
MOVE_SALT = b"groups-control-move-v1"
MOVE_RELAY = (os.environ.get("CONTROL_RELAY") or "https://ntfy.sh").rstrip("/")
MOVE_REPEAT_HOURS = 6                 # the order is sent again this often (the relay keeps messages ~12 h)
MOVE_REPEAT_DAYS = 90                 # and for this long, for phones that were off


def move_seed(password: str) -> bytes:
    return hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), MOVE_SALT, 600_000, 32)


def move_topic(public: bytes) -> str:
    return "gg" + hashlib.sha256(b"gg-relay|" + public).hexdigest()[:30]


def move_code(public_hex: str) -> str:
    """A short code for the owner to compare between the old and the new server (same password, same code)."""
    if not public_hex:
        return ""
    digest = hashlib.sha256(b"gg-code|" + bytes.fromhex(public_hex)).hexdigest()[:8].upper()
    return digest[:4] + "-" + digest[4:]


def _move_stream(public: bytes, nonce: bytes, length: int) -> bytes:
    key = hashlib.sha256(b"gg-move-enc|" + public).digest()
    out = bytearray()
    counter = 0
    while len(out) < length:
        out += hashlib.sha256(key + nonce + counter.to_bytes(4, "big")).digest()
        counter += 1
    return bytes(out[:length])


def move_seal(seed: bytes, link: str, at: int) -> str:
    public = ed_public(seed)
    signature = ed_sign(seed, f"gg-move|{link}|{at}".encode("utf-8"))
    plain = json.dumps({"v": 1, "link": link, "at": at, "sig": signature.hex()}, separators=(",", ":")).encode("utf-8")
    nonce = secrets.token_bytes(16)
    body = bytes(a ^ b for a, b in zip(plain, _move_stream(public, nonce, len(plain))))
    return "ggmv1." + base64.urlsafe_b64encode(nonce + body).decode("ascii")


def move_publish(record: str, public: bytes) -> str:
    """Puts the order on the relay; "" when done, else why not."""
    try:
        request_ = urllib.request.Request(f"{MOVE_RELAY}/{move_topic(public)}", data=record.encode("ascii"), method="POST",
                                          headers={"User-Agent": "groups-control/1.0", "Content-Type": "text/plain"})
        with urllib.request.urlopen(request_, timeout=20) as answer:
            answer.read(4096)
        return ""
    except Exception as exc:
        return f"{type(exc).__name__}: {str(exc)[:120]}"


def load_move() -> dict:
    data = read_private_json(MOVE_PATH) or {}
    return data if isinstance(data, dict) else {}


def republish_moves_in_background() -> None:
    while True:
        move = load_move()
        now = int(time.time())
        if move.get("record") and move.get("public") and now < int(move.get("until") or 0) \
                and now - int(move.get("published") or 0) >= MOVE_REPEAT_HOURS * 3600 - 60:
            if not move_publish(move["record"], bytes.fromhex(move["public"])):
                move["published"] = now
                write_private_json(MOVE_PATH, move)
        time.sleep(600)


# ---- «نسخة احتياطية»: everything this server keeps, in one file, encrypted with the control panel's password ----
# All of data/ goes in it: the users with their balances and every line of «سجل الرصيد», the keys (the writers' and
# Binance's) and the transfers used already, the settings, «التحليلات», the chat, the users' messages with their
# pictures and videos, the failures, the groups' messages and the bot's log, the published script and APK, and the
# server's own secrets and certificate. A file added to data/ later goes in by itself (every .json there, and the folders named here).
# The file (GGBAK2): its mark, a salt and a nonce; a tar of those files, encrypted as it is written, so a big one is
# never in memory; and a seal over all of it (HMAC), checked before anything in it is read. The older backups (GGBAK1,
# one JSON of the small files, without Binance's keys) are restored as they always were.
BACKUP_MAGIC, BACKUP_MAGIC_OLD, BACKUP_MAGIC_PART = b"GGBAK2", b"GGBAK1", b"GGPART"
BACKUP_FOLDERS = ("ledger", "analytics", "reports", "failures", "support", "group-messages", "bot-log", "script", "app")
BACKUP_NAME = re.compile(r"(?:(?:" + "|".join(BACKUP_FOLDERS) + r")/(?:[0-9A-Za-z_][0-9A-Za-z._-]{0,99}/){0,2}"
                         r"[0-9A-Za-z_][0-9A-Za-z._-]{0,99}|[0-9A-Za-z_-]{1,60}\.json|server\.(?:crt|key))")
BACKUP_NOT = re.compile(r"support/pending/.*|.*\.(?:tmp|part|restore)")       # (what is on its way in, not kept yet)
BACKUP_PLAIN = (".json", ".jsonl", ".txt", ".py", ".crt", ".key")            # (compressed in it, up to this size:)
BACKUP_PLAIN_MAX = 32 * 1024 * 1024
BACKUP_BLOCK = 1 << 16
BACKUP_OUT = DATA_DIR / "backup-out"            # (a backup made, until it is downloaded: BACKUP_OUT_HOURS at most)
BACKUP_OUT_HOURS = 2
BACKUP_PART = 20 * 1024 * 1024                  # («تطبيق المالك» saves a bigger one in parts of this size)
RESTORE_READY = DATA_DIR / "restore-ready"      # (a backup opened and checked: it takes the data's place at the next start)
# What an older backup holds:
BACKUP_FILES = ("secrets.json", "codes.json", "keys.json", "usage.json", "notices.json", "acts.json", "support.json",
                "move.json", "prices.json", "welcomed.json", "lifetime.json", "pace.json", "history.json", "prompt.json",
                "devices.json", "activity.json", "income.json", "groups.json", "server.crt", "server.key")
BACKUP_LEDGER = re.compile(r"ledger/[0-9A-Za-z_-]{1,64}\.jsonl\.gz")     # («سجل الرصيد»: each user's, compressed)
BACKUP_LEDGER_OLD = re.compile(r"ledger/old/[0-9A-Za-z_-]{1,64}/\d{10}-\d{10}\.jsonl\.gz")   # (its archived parts)
BACKUP_MAX = 512 * 1024 * 1024
BACKUP_ANALYTICS = re.compile(r"analytics/(?:meta|\d{4}-\d{2})\.json")      # («التحليلات»: each month's file)
BACKUP_NEEDS = ("secrets.json", "server.crt", "server.key")


def _backup_keys(password: str, salt: bytes) -> tuple[bytes, bytes]:
    key = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, 300_000, 64)
    return key[:32], key[32:]


def _xor(data: bytes, stream: bytes) -> bytes:
    """data ^ stream, byte by byte (as whole numbers: the same bytes, at once)."""
    return (int.from_bytes(data, "big") ^ int.from_bytes(stream[:len(data)], "big")).to_bytes(len(data), "big")


def _backup_block(key: bytes, number: int, data: bytes) -> bytes:
    """One block of a backup, encrypted or decrypted: with its own stretch of the key's stream (SHAKE-256)."""
    return _xor(data, hashlib.shake_256(key + number.to_bytes(8, "big")).digest(len(data)))


class _BackupWriter:
    """What is written to it goes to the file encrypted, block by block; close() puts the seal at the end."""

    def __init__(self, out, password: str):
        salt, nonce = secrets.token_bytes(16), secrets.token_bytes(16)
        enc_key, mac_key = _backup_keys(password, salt)
        self.out, self.key, self.number, self.held = out, enc_key + nonce, 0, bytearray()
        head = BACKUP_MAGIC + salt + nonce
        self.seal = hmac.new(mac_key, head, hashlib.sha256)
        out.write(head)

    def write(self, data) -> int:
        self.held += data
        while len(self.held) >= BACKUP_BLOCK:
            self._put(bytes(self.held[:BACKUP_BLOCK]))
            del self.held[:BACKUP_BLOCK]
        return len(data)

    def _put(self, plain: bytes) -> None:
        body = _backup_block(self.key, self.number, plain)
        self.number += 1
        self.seal.update(body)
        self.out.write(body)

    def close(self) -> None:
        if self.held:
            self._put(bytes(self.held))
        self.held = bytearray()
        self.out.write(self.seal.digest())


class _BackupReader:
    """A backup, decrypted as it is read; its seal is checked first, over the whole file (ValueError: the reason)."""

    def __init__(self, source, password: str):
        source.seek(0, 2)
        size = source.tell()
        source.seek(0)
        head = source.read(38)
        if not head.startswith(BACKUP_MAGIC) or size < 38 + 32:
            raise ValueError("هذا ليس ملف نسخة احتياطية من لوحة التحكّم.")
        enc_key, mac_key = _backup_keys(password, head[6:22])
        seal, left = hmac.new(mac_key, head, hashlib.sha256), size - 38 - 32
        while left:
            data = source.read(min(left, 1 << 20))
            if not data:
                raise ValueError("ملف النسخة ناقص. نزّله من جديد.")
            seal.update(data)
            left -= len(data)
        if not hmac.compare_digest(seal.digest(), source.read(32)):
            raise ValueError("كلمة المرور لا تطابق كلمة مرور هذه النسخة، أو الملف تالف أو ناقص.")
        source.seek(38)
        self.source, self.key, self.number, self.left, self.held = source, enc_key + head[22:38], 0, size - 38 - 32, b""

    def read(self, size: int = -1) -> bytes:
        out = []
        while size:
            if not self.held:
                if not self.left:
                    break
                body = self.source.read(min(self.left, BACKUP_BLOCK))
                if not body:
                    raise ValueError("ملف النسخة ناقص. نزّله من جديد.")
                self.held = _backup_block(self.key, self.number, body)
                self.number += 1
                self.left -= len(body)
            piece = self.held if size < 0 else self.held[:size]
            self.held = self.held[len(piece):]
            size -= len(piece) if size > 0 else 0
            out.append(piece)
        return b"".join(out)


def backup_names(apk: bool = True):
    """Every file of data/ that goes in a backup (the published APK, a big file, only when apk is on), one after the
    other as they are taken: a folder's own files before the ones in the folders inside it are looked for. So a line
    of «سجل الرصيد» on its way to the archive meanwhile is in one or the other (or both: its reader knows it). A
    group's record goes before its messages (one that comes meanwhile is kept, and only not known as read)."""
    names = sorted(path.name for path in DATA_DIR.glob("*") if path.is_file())
    yield from (name for name in names if BACKUP_NAME.fullmatch(name))
    for folder in BACKUP_FOLDERS:
        if folder == "app" and not apk:
            continue
        for depth in (1, 2):
            inside = (DATA_DIR / folder).glob("*") if depth == 1 else (
                path for place in sorted((DATA_DIR / folder).glob("*")) if place.is_dir() for path in place.rglob("*"))
            found = [path.relative_to(DATA_DIR).as_posix() for path in inside if path.is_file()]
            found.sort(key=lambda name: (name.rsplit("/", 1)[0], not name.endswith("/group.json"), name))
            yield from (name for name in found if BACKUP_NAME.fullmatch(name) and not BACKUP_NOT.fullmatch(name))


def backup_pack(password: str, out, apk: bool = True) -> None:
    """Everything this server keeps, written to out (an open file) as one encrypted backup."""
    for flush in (analytics_flush, chat_flush):          # (what is counted or read but not written yet)
        try:
            flush()
        except Exception:
            pass
    writer = _BackupWriter(out, password)
    with tarfile.open(fileobj=writer, mode="w|", format=tarfile.PAX_FORMAT) as tar:
        def put(name: str, data: bytes, when: float) -> None:
            if name.endswith(BACKUP_PLAIN):
                name, data = name + ".z", zlib.compress(data, 5)
            info = tarfile.TarInfo(name)
            info.size, info.mtime, info.mode = len(data), int(when), 0o600
            tar.addfile(info, io.BytesIO(data))

        def take(name: str) -> tuple[bytes, float] | None:
            try:
                return (DATA_DIR / name).read_bytes(), (DATA_DIR / name).stat().st_mtime
            except OSError:
                return None                              # (gone meanwhile: a user or a message deleted just now)

        put("backup.json", json.dumps({"v": 2, "at": int(time.time()), "folders": [
            name for name in BACKUP_FOLDERS if name != "app" or apk]}).encode("utf-8"), time.time())
        with LOCK:                                       # (the users, what they used and their prices: of one moment)
            small = {name: take(name) for name in backup_names(apk=False) if "/" not in name}
        for name, found in small.items():
            if found:
                put(name, *found)
        small.clear()
        for name in backup_names(apk):
            if "/" not in name:
                continue
            if name.startswith("ledger/") and name.count("/") == 1:
                with _ledger_lock:                       # (as it is between two changes)
                    found = take(name)
                if found:
                    put(name, *found)
                continue
            try:
                with open(DATA_DIR / name, "rb") as source:
                    kept = os.fstat(source.fileno())
                    if name.endswith(BACKUP_PLAIN) and kept.st_size <= BACKUP_PLAIN_MAX:
                        put(name, source.read(kept.st_size), kept.st_mtime)
                        continue
                    info = tarfile.TarInfo(name)         # (a picture, a video, the APK: as it is, straight from the disk)
                    info.size, info.mtime, info.mode = kept.st_size, int(kept.st_mtime), 0o600
                    tar.addfile(info, source)
            except FileNotFoundError:
                continue
    writer.close()


def backup_size(apk: bool = True) -> int:
    """About how big a backup is now, in bytes."""
    size = 0
    for name in backup_names(apk):
        try:
            one = (DATA_DIR / name).stat().st_size
        except OSError:
            continue
        size += one // 5 if name.endswith(BACKUP_PLAIN) and one <= BACKUP_PLAIN_MAX else one
    return size


_backup_about: dict = {"at": 0.0, "size": 0}


def backup_about() -> tuple[int, int]:
    """For the panel's card: about how big a backup is now, and how much of it is the app's files (APK)."""
    apk = sum(path.stat().st_size for path in (DATA_DIR / "app").glob("*.apk"))
    if time.monotonic() - _backup_about["at"] > 600 or not _backup_about["at"]:
        _backup_about.update(size=backup_size(apk=False), at=time.monotonic())
    return _backup_about["size"] + apk, apk


def _backup_place(folder: Path, name: str):
    """A file of a backup, opened to be written in its place under folder (its folders and it: the owner's only)."""
    place = folder
    for step in name.split("/")[:-1]:
        place = place / step
        place.mkdir(exist_ok=True, mode=0o700)
    return os.fdopen(os.open(folder / name, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "wb")


def backup_unpack(source, password: str, folder: Path) -> dict:
    """The files of a backup (an open file), put in folder; {"at", "folders"}: when it was made, and which of data/'s
    folders it holds whole. ValueError with the reason for the owner when it is not a whole backup of this password's."""
    source.seek(0)
    if source.read(6) == BACKUP_MAGIC_OLD:
        return _backup_unpack_old(source, password, folder)
    about, have = {}, set()
    with tarfile.open(fileobj=_BackupReader(source, password), mode="r|") as tar:
        for info in tar:
            packed = info.name.endswith(".z")
            name = info.name[:-2] if packed else info.name
            if not info.isfile() or not (name == "backup.json" or BACKUP_NAME.fullmatch(name)):
                continue
            data = tar.extractfile(info)
            if name == "backup.json":                    # (the first in it)
                about = json.loads(zlib.decompress(data.read()).decode("utf-8"))
                about["folders"] = [folder for folder in about.get("folders") or [] if folder in BACKUP_FOLDERS]
                continue
            if "/" in name and name.split("/")[0] not in about.get("folders", []):
                continue
            with _backup_place(folder, name) as handle:
                if packed:
                    handle.write(zlib.decompress(data.read()))
                else:
                    shutil.copyfileobj(data, handle, 1 << 20)
            os.utime(folder / name, (info.mtime, info.mtime))
            have.add(name)
    if not about or not have.issuperset(BACKUP_NEEDS):
        raise ValueError("النسخة ناقصة: لا تحمل أسرار الخادم وشهادته.")
    return {"at": int(about.get("at") or 0), "whole": True, "folders": about["folders"]}


def _backup_unpack_old(source, password: str, folder: Path) -> dict:
    """A backup of before (GGBAK1): the files it holds, put in folder as the server keeps them."""
    source.seek(0)
    blob = source.read(BACKUP_MAX + 1)
    if len(blob) > BACKUP_MAX:
        raise ValueError("ملف النسخة أكبر من 512MB، فلا يُستعاد من اللوحة.")
    if len(blob) < len(BACKUP_MAGIC_OLD) + 32 + 32:
        raise ValueError("هذا ليس ملف نسخة احتياطية من لوحة التحكّم.")
    body, mac = blob[38:-32], blob[-32:]
    enc_key, mac_key = _backup_keys(password, blob[6:22])
    if not hmac.compare_digest(hmac.new(mac_key, blob[:38] + body, hashlib.sha256).digest(), mac):
        raise ValueError("كلمة المرور لا تطابق كلمة مرور هذه النسخة، أو الملف تالف.")
    data = json.loads(_xor(body, key_stream(enc_key, blob[22:38], len(body))).decode("utf-8"))
    files = {name: value for name, value in (data.get("files") or {}).items()
             if name in BACKUP_FILES or BACKUP_LEDGER.fullmatch(name) or BACKUP_LEDGER_OLD.fullmatch(name)
             or BACKUP_ANALYTICS.fullmatch(name)}
    if not set(files).issuperset(BACKUP_NEEDS):
        raise ValueError("النسخة ناقصة: لا تحمل أسرار الخادم وشهادته.")
    for name, value in files.items():
        content = base64.b64decode(value)
        if BACKUP_LEDGER.fullmatch(name):
            name, content = name[:-len(".gz")], gzip.decompress(content)
        with _backup_place(folder, name) as handle:
            handle.write(content)
    # (it holds «سجل الرصيد» and «التحليلات» whole, and the reports' ids inside usage.json; of the other files, only
    # the ones in it take the place of this server's)
    return {"at": int(data.get("at") or 0), "whole": False, "folders": ["ledger", "analytics", "reports"]}


class BackupParts:
    """The parts of one backup (as «تطبيق المالك» saves a big one), or the one file it is, read as one file."""

    def __init__(self, files: list):
        parts, self.at = [], 0
        for file in files:
            file.seek(0)
            head = file.read(18)
            file.seek(0, 2)
            size = file.tell()
            if head.startswith(BACKUP_MAGIC_PART) and len(head) == 18:
                parts.append((int.from_bytes(head[14:16], "big"), int.from_bytes(head[16:18], "big"), head[6:14], file, 18, size - 18))
            else:
                parts.append((1, 1, b"", file, 0, size))
        parts.sort(key=lambda part: part[0])
        count = parts[0][1] if parts else 0
        if len({part[2] for part in parts}) > 1 or any(part[1] != count for part in parts) or (count == 1 and len(parts) > 1):
            raise ValueError("الملفات المختارة ليست أجزاء نسخة واحدة.")
        have = {part[0] for part in parts}
        if have != set(range(1, count + 1)):
            missing = "، ".join(str(number) for number in range(1, count + 1) if number not in have)
            raise ValueError(f"هذه النسخة {count} ملفات، وينقص منها رقم {missing}. اخترها كلها معًا.")
        self.parts = [part for index, part in enumerate(parts) if not index or part[0] != parts[index - 1][0]]
        self.size = sum(part[5] for part in self.parts)

    def tell(self) -> int:
        return self.at

    def seek(self, offset: int, whence: int = 0) -> int:
        self.at = offset + (self.size if whence == 2 else self.at if whence == 1 else 0)
        return self.at

    def read(self, size: int = -1) -> bytes:
        size = self.size - self.at if size < 0 else size
        out, start = [], 0
        for _, _, _, file, skip, length in self.parts:
            if size > 0 and start <= self.at < start + length:
                file.seek(skip + self.at - start)
                piece = file.read(min(size, start + length - self.at))
                out.append(piece)
                self.at += len(piece)
                size -= len(piece)
            start += length
        return b"".join(out)


def restore_put() -> None:
    """(At the start, before anything is read.) A backup that «استعادة» opened and checked takes the place of this
    server's data, which goes to before-restore-…: only names change, in the same folder, so it is done at once. One
    cut short goes on at the next start, and one that cannot be done is undone."""
    order = read_private_json(RESTORE_READY / "order.json")
    if not order:                                    # (none, or one whose opening was cut short)
        shutil.rmtree(RESTORE_READY, ignore_errors=True)
        return
    keep, fresh, moves = DATA_DIR / str(order["keep"]), RESTORE_READY / "data", []

    def move(source: Path, target: Path) -> None:
        os.replace(source, target)
        moves.append((source, target))

    try:
        if not order.get("moved"):
            keep.mkdir(parents=True, exist_ok=True, mode=0o700)
            old = {path.name for path in fresh.iterdir()} | {name for name in order.get("folders") or [] if name in BACKUP_FOLDERS}
            if order.get("whole"):                   # (a file of this server's that the backup does not have goes too)
                old |= {path.name for path in DATA_DIR.iterdir() if BACKUP_NAME.fullmatch(path.name)}
            for name in sorted(old):
                if (DATA_DIR / name).exists():
                    move(DATA_DIR / name, keep / name)
            write_private_json(RESTORE_READY / "order.json", dict(order, moved=True))
        for path in sorted(fresh.iterdir()):
            move(path, DATA_DIR / path.name)
        print(f"استُعيدت النسخة الاحتياطية. ما كان قبلها في {keep.name}", flush=True)
    except OSError as exc:
        print(f"تعذّرت استعادة النسخة ({exc}): يبقى ما كان.", flush=True)
        for source, target in reversed(moves):
            try:
                os.replace(target, source)
            except OSError as again:
                print(f"  {target.name}: {again}", flush=True)
    shutil.rmtree(RESTORE_READY, ignore_errors=True)


restore_put()
shutil.rmtree(BACKUP_OUT, ignore_errors=True)          # (a backup made before this start, and not downloaded)


def load_secrets() -> dict:
    data = read_private_json(SECRETS_PATH) or {}
    changed = False
    if not data.get("seal_secret"):
        data["seal_secret"] = secrets.token_hex(32); changed = True
    if not data.get("token_secret"):
        data["token_secret"] = secrets.token_hex(32); changed = True
    if not data.get("session_secret"):
        data["session_secret"] = secrets.token_hex(32); changed = True
    if not data.get("api_secret") or not re.fullmatch(r"[A-Za-z0-9_\-]{16,64}", data["api_secret"]):
        data["api_secret"] = new_secret(40); changed = True
    if not data.get("admin_path") or not re.fullmatch(r"[A-Za-z0-9_\-]{16,64}", data["admin_path"]):
        data["admin_path"] = new_secret(40); changed = True
    if not data.get("app_dl") or not re.fullmatch(r"[A-Za-z0-9_\-]{16,64}", data["app_dl"]):
        data["app_dl"] = new_secret(24); changed = True       # (the app's download link: fixed, kept in backups)
    forced = os.environ.get("CONTROL_ADMIN_PASSWORD")
    if forced:
        data["admin_salt"] = secrets.token_hex(16)
        data["admin_hash"] = hash_password(forced, data["admin_salt"])
        data["admin_plain_once"] = ""
        changed = True
    if not data.get("admin_hash"):
        made = new_secret(12)
        data["admin_salt"] = secrets.token_hex(16)
        data["admin_hash"] = hash_password(made, data["admin_salt"])
        data["admin_plain_once"] = made            # printed once on first start, then forgotten
        changed = True
    if forced or data.get("admin_plain_once"):
        # «الربط»: the public half of the key made from the password (see move_seed); apps keep it.
        data["move_public"] = ed_public(move_seed(forced or data["admin_plain_once"])).hex()
        changed = True
    if changed:
        write_private_json(SECRETS_PATH, data)
    return data


SECRETS = load_secrets()


# ----------------------------------------------------------------------------- sealing keys at rest
def seal_material() -> bytes:
    return hashlib.sha256(b"control-seal|" + SECRETS["seal_secret"].encode("utf-8")).digest()


def key_stream(material: bytes, nonce: bytes, length: int) -> bytes:
    out = bytearray()
    counter = 0
    while len(out) < length:
        out += hashlib.sha256(material + nonce + counter.to_bytes(4, "big")).digest()
        counter += 1
    return bytes(out[:length])


def seal_key(text: str) -> str:
    if not text:
        return ""
    material, nonce, raw = seal_material(), os.urandom(16), text.encode("utf-8")
    body = bytes(a ^ b for a, b in zip(raw, key_stream(material, nonce, len(raw))))
    tag = hmac.new(material, nonce + body, hashlib.sha256).digest()[:16]
    return "s1:" + base64.b64encode(nonce + tag + body).decode("ascii")


def open_key(sealed) -> str:
    if not isinstance(sealed, str) or not sealed.startswith("s1:"):
        return ""
    try:
        data = base64.b64decode(sealed[3:], validate=True)
    except ValueError:
        return ""
    if len(data) <= 32:
        return ""
    nonce, tag, body = data[:16], data[16:32], data[32:]
    material = seal_material()
    if not hmac.compare_digest(tag, hmac.new(material, nonce + body, hashlib.sha256).digest()[:16]):
        return ""
    try:
        return bytes(a ^ b for a, b in zip(body, key_stream(material, nonce, len(body)))).decode("utf-8")
    except UnicodeDecodeError:
        return ""


# ----------------------------------------------------------------------------- access codes
def load_codes() -> list:
    data = read_private_json(CODES_PATH) or {}
    codes = data.get("codes")
    return codes if isinstance(codes, list) else []


def save_codes(codes: list) -> None:
    write_private_json(CODES_PATH, {"version": 1, "codes": codes})


def make_code() -> str:
    # Easy to read and type: letters and digits without the ones people confuse (0/O, 1/I/L).
    alphabet = "ABCDEFGHJKMNPQRSTUVWXYZ23456789"
    return "-".join("".join(secrets.choice(alphabet) for _ in range(4)) for _ in range(3))


def find_code(entered: str) -> dict | None:
    entered = re.sub(r"[^A-Za-z0-9]", "", str(entered or "")).upper()
    if not entered:
        return None
    with LOCK:
        for row in load_codes():
            if re.sub(r"[^A-Za-z0-9]", "", row.get("code", "")).upper() == entered:
                return row
    return None


# ----------------------------------------------------------------------------- the keys and which one writes
def load_keys() -> dict:
    data = read_private_json(KEYS_PATH) or {}
    return {
        "engine": data.get("engine") if data.get("engine") in ("gemini", "claude") else "gemini",
        # Gemini goes either straight to Google ("google", the default) or through OpenRouter ("openrouter")
        # with the owner's OpenRouter key and an OpenRouter model id.
        "gemini_provider": data.get("gemini_provider") if data.get("gemini_provider") in ("google", "openrouter") else "google",
        "gemini_sealed": data.get("gemini_sealed") or "",
        "gemini_model": data.get("gemini_model") or "",
        "openrouter_sealed": data.get("openrouter_sealed") or "",
        "openrouter_model": data.get("openrouter_model") or "",
        "claude_sealed": data.get("claude_sealed") or "",
        "claude_model": data.get("claude_model") or "",
    }


def save_keys(keys: dict) -> None:
    write_private_json(KEYS_PATH, {"version": 1, **keys})


# ----------------------------------------------------------------------------- what each user (and account) used
COST_PER_COMMENT = 0.01            # التكلفة لكل تعليق (قبل «أسعار الخدمات»، وسعره الأول فيها)

# «أسعار الخدمات»: what each service costs the user, as the owner sets them: a comment, and each successful
# repost, like and bookmark. A cost is counted at the price of its time (a new price does not change what was
# counted before). At first: a comment as before, the others free.
SERVICES = ("repost", "like", "bookmark", "comment")
PRICES_PATH = DATA_DIR / "prices.json"


def load_prices() -> dict:
    data = read_private_json(PRICES_PATH) or {}
    prices = {"repost": 0.0, "like": 0.0, "bookmark": 0.0, "comment": COST_PER_COMMENT}
    for name in SERVICES:
        try:
            value = float(data.get(name))
        except (TypeError, ValueError):
            continue
        if 0 <= value <= 100:
            prices[name] = round(value, 4)
    return prices


def save_prices(prices: dict, welcome: float | None = None) -> None:
    welcome = load_welcome() if welcome is None else welcome
    write_private_json(PRICES_PATH, {"version": 1, **{name: round(float(prices.get(name) or 0), 4) for name in SERVICES},
                                     "welcome": round(float(welcome), 2)})


# «خدمات مجانية»: services the owner gives one user for free, whatever their price (set in that user's options).
# They are not taken from that user's balance, a task of them alone starts with no balance, and they add nothing to
# that user's cost. What was counted before stays as it was.
SERVICE_NAMES = {"repost": "الرتويت", "like": "الإعجاب", "bookmark": "المرجعية", "comment": "التعليق"}


def free_of(row: dict | None) -> list:
    """The services this user has for free, in the usual order."""
    chosen = (row or {}).get("free")
    return [name for name in SERVICES if isinstance(chosen, list) and name in chosen]


# «سعر خاص»: a price the owner gives one user for a service, in place of «أسعار الخدمات» (set in that user's options).
# It stays when the general price changes; emptied, that user pays the general price again; 0 makes it one of their
# «خدمات مجانية» (one place for what is free). What was counted before stays as it was.
def custom_prices_of(row: dict | None) -> dict:
    """This user's own prices (service -> dollars), in the usual order."""
    chosen = (row or {}).get("prices")
    out = {}
    for name in SERVICES:
        try:
            value = float(chosen[name]) if isinstance(chosen, dict) and chosen.get(name) is not None else 0.0
        except (TypeError, ValueError):
            continue
        if 0 < value <= 100:
            out[name] = round(value, 4)
    return out


def prices_for(row: dict | None, prices: dict | None = None) -> dict:
    """«أسعار الخدمات» as this user pays them: their «سعر خاص» in place of the general one, their free ones at 0."""
    out = dict(load_prices() if prices is None else prices)
    out.update(custom_prices_of(row))
    for name in free_of(row):
        out[name] = 0.0
    return out


def free_for_app(row: dict | None, prices: dict | None = None) -> list:
    """What the app shows its user as free for them: their free services that have a price for the others."""
    prices = load_prices() if prices is None else prices
    return [name for name in free_of(row) if float(prices.get(name) or 0) > 0]


# «البوت»: it shows only in the apps of the users the owner turns it on for (in that user's options). An app hears of it
# with the answers to what it asks here. Turned off, it goes from the app, and one at work there takes on no new round.
BOT_OFF = "البوت غير مفعّل لحسابك الآن."


def bot_on(row: dict | None) -> bool:
    return (row or {}).get("bot") is True


# «رصيد الحساب الجديد»: whoever makes an account in the app starts with this trial balance ($1 until the owner sets
# another in «أسعار الخدمات»; 0 gives none). Once per phone: a phone that already had an account or a code, or got
# it before (its account deleted since), starts a new account at $0, so a new account is not a new $1 each time.
WELCOME_DEFAULT = 1.0
WELCOME_NOTE = "رصيد تجريبي (حساب جديد)"
WELCOMED_PATH = DATA_DIR / "welcomed.json"


def load_welcome() -> float:
    data = read_private_json(PRICES_PATH) or {}
    try:
        value = float(data.get("welcome", WELCOME_DEFAULT))
    except (TypeError, ValueError):
        return WELCOME_DEFAULT
    return round(value, 2) if 0 <= value <= 100 else WELCOME_DEFAULT


# «الأجهزة»: a user (a code or an account) on any number of phones (each that signs in with it is added to its
# phones), or on one phone only, the first, until the owner frees it («تحرير الأجهزة»), as it was before.
DEVICES_PATH = DATA_DIR / "devices.json"
DEVICES_KEPT = 50                   # the phones remembered after the first (the oldest of them goes beyond this)


def one_device() -> bool:
    data = read_private_json(DEVICES_PATH) or {}
    return bool(data.get("one_device"))


def devices_of(row: dict) -> list:
    """The phones this user signed in on: the first one, then the others."""
    found = []
    for device in [row.get("bound_device") or ""] + list(row.get("devices") or []):
        if device and device not in found:
            found.append(device)
    return found


def allowed_devices(row: dict) -> list:
    """The phones this user may work on now (one only, the first, when «جهاز واحد» is chosen)."""
    if one_device():
        return [row["bound_device"]] if row.get("bound_device") else []
    return devices_of(row)


def add_device(row: dict, device: str) -> None:
    """(Under LOCK.) This phone signs in with this user: its first one, or one more of them."""
    if not row.get("bound_device"):
        row["bound_device"] = device
        return
    if device == row["bound_device"]:
        return
    others = [item for item in (row.get("devices") or []) if item and item != device and item != row["bound_device"]]
    row["devices"] = (others + [device])[-DEVICES_KEPT:]


def phone_of(body: dict) -> str:
    """The phone as Android knows it for the app (its ANDROID_ID, hashed by the app): the same after the app is deleted
    and installed again, or its data cleared. "" from an app too old to send it."""
    value = str(body.get("hw") or "").strip().lower()
    return value if re.fullmatch(r"[0-9a-f]{32}", value) else ""


def account_made_on(codes: list, phone: str) -> dict | None:
    """The account already made on this phone (one per phone), if it is still there."""
    if not phone:
        return None
    return next((row for row in codes if row.get("account") and row.get("hw") == phone), None)


def take_welcome(codes: list, device: str, phone: str = "") -> float:
    """(Under LOCK, as an account is made on this phone.) Its trial balance, or 0: an app too old to say which phone it
    is on (it could be deleted and installed again for another), or a phone that had it already or signed in before."""
    amount = load_welcome()
    if amount <= 0 or not phone or any(device in devices_of(row) for row in codes):
        return 0.0
    keys = [hashlib.sha256(("welcome-phone|" + phone).encode("utf-8")).hexdigest()[:32]]
    if device:
        keys.append(hashlib.sha256(("welcome|" + device).encode("utf-8")).hexdigest()[:32])
    data = read_private_json(WELCOMED_PATH) or {}
    phones = data.get("devices") if isinstance(data.get("devices"), list) else []
    if any(key in phones for key in keys):
        return 0.0
    phones.extend(keys)
    write_private_json(WELCOMED_PATH, {"devices": phones[-100000:]})
    return amount


# «سرعة التنفيذ»: how long the app takes to type a whole comment, how long it waits between one button press and the
# next, and how long once a tweet has loaded before its first press, in seconds (each time at random between «من»
# and «إلى»). Set in the users tab, given to every
# app with each task's start, so every user's next task goes at it.
PACE_PATH = DATA_DIR / "pace.json"
PACE_DEFAULTS = {"typing": (3.0, 8.0), "gap": (0.3, 1.0), "settle": (0.6, 1.5), "in_page": (1, 3)}
PACE_LIMITS = {"typing": 60.0, "gap": 10.0, "settle": 10.0, "in_page": 50}
# ("in_page": how many tweets the app opens inside the same X page, without loading it in full, before the next
# one is loaded in full: whole numbers, from 1)


# «الدفع عبر Binance»: the app's «شحن رصيد» shows the owner's Binance Pay ID; a user sends it dollar coins (USDT),
# then types the amount and the transfer's Order ID. With the owner's Binance API key (reading only), this server
# finds that transfer in the owner's Binance Pay history: received (not sent), in a dollar coin, of the amount typed,
# and not used before; then the user's balance is topped up by what arrived, at once, with a line in its «سجل
# الرصيد» (and a note to the owner in «رسائل العملاء»). Without a key, the request goes to «رسائل العملاء» for the
# owner to check by hand. The key and its secret stay in this server's private folder; the panel never shows them.
BINANCE_PATH = DATA_DIR / "binance.json"
TOPUPS_PATH = DATA_DIR / "topups.json"          # the transfers used already: each tops up one balance, once
BINANCE_API = os.environ.get("CONTROL_BINANCE_API", "https://api.binance.com").rstrip("/")
TOPUP_COINS = ("USDT", "USDC", "FDUSD")         # counted as dollars, one for one
TOPUP_LOOKBACK_DAYS = 30
# A transfer is searched newest first: the last day, then the week, then the rest of TOPUP_LOOKBACK_DAYS (Binance
# gives at most TOPUP_PAGE records an answer: a window that comes back full is searched again in halves). Each search
# weighs 3000 of the 180000 a minute Binance allows an account, so one check makes TOPUP_SEARCH_CALLS at most.
TOPUP_WINDOWS_DAYS = (1, 7, TOPUP_LOOKBACK_DAYS)
TOPUP_PAGE = 100
TOPUP_SEARCH_CALLS = 8
TOPUP_TRIES_PER_HOUR = 12
TOPUP_MAX = 10000.0
_topup_tries: dict[str, list] = {}
BINANCE_BLOCKED_SECONDS = 86400                 # Binance refused this server's location: by hand for a day, then tried again


def load_binance() -> dict:
    data = read_private_json(BINANCE_PATH) or {}
    return {"binance_id": re.sub(r"\D", "", str(data.get("binance_id") or ""))[:20],
            "note": str(data.get("note") or "").strip()[:500],
            "key": str(data.get("key") or "").strip()[:128], "secret": str(data.get("secret") or "").strip()[:128],
            "blocked": int(data.get("blocked") or 0)}


def binance_blocked(data: dict) -> bool:
    """Binance refused this server's location lately (its «restricted location»): transfers are checked by hand."""
    return bool(data.get("blocked")) and time.time() - int(data["blocked"]) < BINANCE_BLOCKED_SECONDS


def binance_mark_blocked(blocked: bool) -> None:
    with LOCK:
        data = load_binance()
        data["blocked"] = int(time.time()) if blocked else 0
        write_private_json(BINANCE_PATH, {"version": 1, **data})


def public_payment() -> dict:
    """What the app shows in «شحن رصيد» (never the key)."""
    data = load_binance()
    return {"binance_id": data["binance_id"], "note": data["note"],
            "auto": bool(data["key"] and data["secret"]) and not binance_blocked(data), "coins": list(TOPUP_COINS)}


class BinanceError(RuntimeError):
    def __init__(self, message: str, restricted: bool = False):
        super().__init__(message)
        self.restricted = restricted            # (Binance refuses this server's location: HTTP 451)


def binance_history(key: str, secret: str, start: int | None = None, end: int | None = None) -> list:
    """The owner's Binance Pay transactions from «start» to «end» (ms; by default the last TOPUP_LOOKBACK_DAYS), at
    most TOPUP_PAGE of them (GET /sapi/v1/pay/transactions)."""
    now = int(time.time() * 1000)
    end = now if end is None else int(end)
    start = end - TOPUP_LOOKBACK_DAYS * 86_400_000 if start is None else int(start)
    query = urllib.parse.urlencode({"startTime": start, "endTime": end, "limit": TOPUP_PAGE,
                                    "recvWindow": 10000, "timestamp": now})
    signature = hmac.new(secret.encode("utf-8"), query.encode("utf-8"), hashlib.sha256).hexdigest()
    request_ = urllib.request.Request(f"{BINANCE_API}/sapi/v1/pay/transactions?{query}&signature={signature}",
                                      headers={"X-MBX-APIKEY": key, "User-Agent": "bot-grob-control"})
    try:
        with urllib.request.urlopen(request_, timeout=15) as response:
            data = json.loads(response.read().decode("utf-8") or "{}")
    except urllib.error.HTTPError as exc:
        try:
            said = json.loads(exc.read().decode("utf-8") or "{}")
        except (ValueError, OSError):
            said = {}
        message = str(said.get("msg") or exc.reason or "")
        raise BinanceError(f"Binance: {message} ({said.get('code', exc.code)})",
                           restricted=exc.code == 451 or "restricted location" in message.lower()) from exc
    except (urllib.error.URLError, OSError, ValueError) as exc:
        raise BinanceError(f"تعذّر الوصول إلى Binance ({type(exc).__name__}).") from exc
    if str(data.get("code")) not in ("000000", "0") and data.get("success") is not True:
        raise BinanceError(f"Binance: {data.get('message') or data.get('msg') or 'جواب غير متوقع'}")
    rows = data.get("data")
    return [row for row in rows if isinstance(row, dict)] if isinstance(rows, list) else []


_ARABIC_DIGITS = str.maketrans("٠١٢٣٤٥٦٧٨٩۰۱۲۳۴۵۶۷۸۹", "01234567890123456789")


def _tx_key(value) -> str:
    return re.sub(r"[^A-Z0-9]", "", str(value or "").translate(_ARABIC_DIGITS).upper())


def tx_matches(tx_id, typed: str) -> bool:
    """The Order ID the user typed is this transfer's (as Binance writes it, with or without its letters before)."""
    a, b = _tx_key(tx_id), _tx_key(typed)
    if len(b) < 6 or not a:
        return False
    return a == b or (len(b) >= 8 and a.endswith(b)) or (len(a) >= 8 and b.endswith(a))


def topup_ids(tx: dict) -> list:
    """A Binance Pay transfer's own numbers: «orderId», the Order ID its receipt shows in the Binance app, and
    Binance's «transactionId» (not always the same number). Either one, typed, finds the transfer."""
    ids = []
    for field in ("orderId", "transactionId"):
        value = str(tx.get(field) or "").strip()
        if value and value not in ids:
            ids.append(value)
    return ids


def _tx_amount(tx: dict) -> float:
    """What a transfer brought (positive: received; negative: the owner sent it)."""
    try:
        return float(tx.get("amount") or 0)
    except (TypeError, ValueError):
        return 0.0


def topup_pick(rows: list, typed: str) -> dict | None:
    """The transfer whose Order ID (or transactionId) is the one typed; a received one before a sent one."""
    matches = [tx for tx in rows if any(tx_matches(value, typed) for value in topup_ids(tx))]
    return next((tx for tx in matches if _tx_amount(tx) > 0), matches[0] if matches else None)


def topup_used(topups: dict, ids) -> bool:
    """Whether a balance was topped up already with this transfer, by any of its numbers (automatically: kept under
    its transactionId with its other numbers; by hand: under the Order ID the user wrote)."""
    ids = [value for value in ids if value]
    for used, entry in topups["used"].items():
        known = [used] + ([str(value) for value in (entry.get("ids") or [])] if isinstance(entry, dict) else [])
        if any(tx_matches(old, new) for old in known for new in ids):
            return True
    return False


def binance_find(key: str, secret: str, typed: str) -> tuple:
    """The transfer of this Order ID in the owner's Binance Pay history (or None), and every transfer looked at.
    Newest first (TOPUP_WINDOWS_DAYS); a window that comes back full is searched again in halves, newer half first."""
    now = int(time.time() * 1000)
    edges = [now] + [now - days * 86_400_000 for days in TOPUP_WINDOWS_DAYS]
    windows = [(edges[i + 1], edges[i]) for i in range(len(edges) - 1)]
    seen, calls = [], 0
    while windows and calls < TOPUP_SEARCH_CALLS:
        start, end = windows.pop(0)
        rows = binance_history(key, secret, start, end)
        calls += 1
        seen.extend(rows)
        found = topup_pick(rows, typed)
        if found:
            return found, seen
        if len(rows) >= TOPUP_PAGE and end - start > 3_600_000:
            middle = (start + end) // 2
            windows[:0] = [(middle, end), (start, middle)]
    return None, seen


def load_topups() -> dict:
    data = read_private_json(TOPUPS_PATH) or {}
    return {"used": data.get("used") if isinstance(data.get("used"), dict) else {}}


def topup_request_of(item: dict | None) -> dict | None:
    """A «طلب شحن رصيد» not handled yet: the amount and the Order ID the user wrote (for «تأكيد وشحن»)."""
    if not isinstance(item, dict) or item.get("kind") != "topup" or item.get("handled"):
        return None
    text = str(item.get("text") or "")
    amount = re.search(r"المبلغ:\s*\$?\s*([\d.]+)", text)
    order = re.search(r"رقم العملية:\s*(\S+)", text)
    if not amount:
        return None
    return {"amount": topup_amount(amount.group(1)), "order_id": order.group(1)[:80] if order else ""}


def topup_amount(raw) -> float:
    text = str(raw or "").strip().translate(str.maketrans("٠١٢٣٤٥٦٧٨٩۰۱۲۳۴۵۶۷۸۹٫،", "01234567890123456789.."))
    try:
        return round(float(re.sub(r"[^\d.]", "", text) or "0"), 2)
    except ValueError:
        return 0.0


def load_pace() -> dict:
    data = read_private_json(PACE_PATH) or {}
    out = {}
    for key, default in PACE_DEFAULTS.items():
        try:
            low, high = (round(float(value), 2) for value in data.get(key))
        except (TypeError, ValueError):
            low, high = default
        if key == "in_page":
            low, high = int(low), int(high)
        out[key] = [low, high] if (1 if key == "in_page" else 0) <= low <= high <= PACE_LIMITS[key] else list(default)
    out["in_page_on"] = data.get("in_page_on") is True     # «الفتح السريع»: off unless turned on in the panel
    out["via_home"] = data.get("via_home") is not False     # «عبر الصفحة الرئيسية»: on unless turned off
    return out


def form_dollars(raw) -> float:
    """A dollar amount typed in the panel (Arabic digits, $ and spaces are fine; empty is 0), or -1 if not a number."""
    raw = str(raw or "").strip().translate(str.maketrans("٠١٢٣٤٥٦٧٨٩٫،", "0123456789..")).replace("$", "").replace(" ", "")
    try:
        return float(raw or "0")
    except ValueError:
        return -1.0


def _with_cost(row: dict, count_key: str) -> dict:
    """Usage counted before the prices had its comments only, at the old fixed price: its cost is set from that once."""
    if "cost" not in row:
        row["cost"] = round(int(row.get(count_key) or 0) * COST_PER_COMMENT, 4)
    return row


def load_usage() -> dict:
    data = read_private_json(USAGE_PATH) or {}
    return data if isinstance(data, dict) else {}


# The ids of each user's last reports, so that one the app sends again (its answer was lost on the way) is not counted
# twice: data/reports/<user id>.txt, a line for each, added as they come. They were kept in usage.json, and nearly all
# of it: every comment and every report wrote the ids of all the users again, while the panel waited for its turn.
REPORTS_DIR = DATA_DIR / "reports"
REPORTS_KEPT = 3000


def _reports_path(code_id: str) -> Path | None:
    clean = re.sub(r"[^0-9A-Za-z_-]", "", str(code_id or ""))[:64]
    return REPORTS_DIR / f"{clean}.txt" if clean else None


def _reports_write(path: Path, ids: list) -> None:
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    temporary = path.with_suffix(".tmp")
    with os.fdopen(os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w", encoding="utf-8") as handle:
        handle.write("".join(f"{one}\n" for one in ids[-REPORTS_KEPT:]))
    os.replace(temporary, path)


def reports_of(code_id: str, code: dict) -> list:
    """(Under LOCK.) The ids of this user's reports, oldest first. The ones still in their usage row (kept there by the
    versions before) go to their file."""
    path = _reports_path(code_id)
    try:
        ids = path.read_text(encoding="utf-8").split() if path else []
    except (OSError, UnicodeDecodeError):
        ids = []
    if isinstance(code.get("seen"), list):
        ids = [word for word in (re.sub(r"\s", "", str(one))[:40] for one in code["seen"]) if word] + ids
        if path and ids:
            _reports_write(path, ids)
        del code["seen"]
    return ids


def reports_add(code_id: str, ids: list, before: int) -> None:
    """(Under LOCK.) The ids just counted; before: how many the file had."""
    path = _reports_path(code_id)
    if not path or not ids:
        return
    try:
        path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        with os.fdopen(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600), "a", encoding="utf-8") as handle:
            handle.write("".join(f"{one}\n" for one in ids))
        if before + len(ids) > REPORTS_KEPT * 2:
            _reports_write(path, path.read_text(encoding="utf-8").split())
    except OSError as exc:                           # (they are counted already: only a repeated one may count again)
        print(f"تقارير التنفيذ: {exc}", flush=True)


def reports_out_of_usage() -> None:
    """(At the start.) The ids the versions before kept in usage.json, to their files."""
    with LOCK:
        usage = load_usage()
        rows = [(code_id, row) for code_id, row in usage.items() if isinstance(row, dict) and "seen" in row]
        try:
            for code_id, row in rows:
                reports_of(code_id, row)
                row.pop("seen", None)
            if rows:
                write_private_json(USAGE_PATH, usage)
        except OSError as exc:                       # (a full disk: they stay in usage.json, and go with their next report)
            print(f"تقارير التنفيذ: {exc}", flush=True)


def record_comment(code_id: str, account: str, name: str, price: float = COST_PER_COMMENT) -> None:
    """Count one written comment, at its price, against this code and the X account that asked for it."""
    account = (account or "—")[:48]
    with LOCK:
        usage = load_usage()
        code = _with_cost(usage.setdefault(code_id, {"total": 0, "accounts": {}}), "total")
        code.setdefault("accounts", {})
        if "ccost" not in code:
            code["ccost"] = comment_cost(code)            # (its comments before this was kept apart)
        code["total"] = int(code.get("total") or 0) + 1
        code["cost"] = round(float(code.get("cost") or 0) + price, 4)
        code["ccost"] = round(float(code.get("ccost") or 0) + price, 4)
        services = code.setdefault("services", {})
        services["comment"] = int(services.get("comment") or 0) + 1
        who = _with_cost(code["accounts"].setdefault(account, {"n": 0, "name": ""}), "n")
        who["n"] = int(who.get("n") or 0) + 1
        who["cost"] = round(float(who.get("cost") or 0) + price, 4)
        if name:
            who["name"] = name[:40]
        write_private_json(USAGE_PATH, usage)
        history_add({"comment": 1})
        analytics_count(code_id, {"comment": 1})
    income_add(price)


def record_actions(code_id: str, items: list, prices: dict, charged: list | None = None) -> float:
    """Successful reposts, likes and bookmarks the app reports: counted, with their cost at today's prices. A report
    the app sends again (its answer was lost) has the same id and is not counted twice. Returns the cost added;
    charged (for «سجل الرصيد») gets each one that cost something: which, its tweet, the X account."""
    added = 0.0
    with LOCK:
        usage = load_usage()
        code = _with_cost(usage.setdefault(code_id, {"total": 0, "accounts": {}}), "total")
        code.setdefault("accounts", {})
        services = code.setdefault("services", {})
        seen, new = reports_of(code_id, code), []
        known = set(seen)
        for item in items:
            report = re.sub(r"\s", "", str(item.get("id") or ""))[:40]
            if report and report in known:
                continue
            done = item.get("done") if isinstance(item.get("done"), dict) else {}
            account = (str(item.get("account") or "") or "—")[:48]
            who = _with_cost(code["accounts"].setdefault(account, {"n": 0, "name": ""}), "n")
            acts = who.setdefault("acts", {})
            for action in ("repost", "like", "bookmark"):
                try:
                    count = max(0, min(1000, int(done.get(action) or 0)))
                except (TypeError, ValueError):
                    count = 0
                if not count:
                    continue
                cost = count * float(prices.get(action) or 0)
                services[action] = int(services.get(action) or 0) + count
                acts[action] = int(acts.get(action) or 0) + count
                who["cost"] = round(float(who.get("cost") or 0) + cost, 4)
                code["cost"] = round(float(code.get("cost") or 0) + cost, 4)
                added += cost
                if charged is not None and cost > 0:
                    charged.append({"kind": "service", "action": action, "amount": -cost, "count": count,
                                    "tweet": str(item.get("tweet") or "")[:25],
                                    "url": tweet_link(item.get("tweet"), item.get("url")),
                                    "account": str(item.get("name") or "")[:40]})
            if item.get("name"):
                who["name"] = str(item.get("name"))[:40]
            if report:
                new.append(report)
                known.add(report)
        write_private_json(USAGE_PATH, usage)
        reports_add(code_id, new, len(seen))
    income_add(added)
    return round(added, 4)


# «منذ البداية»: what «تصفير التكلفة» clears is kept here, so the panel can show all the comments and all the cost
# since the beginning under the numbers now (with the users deleted since, whose counts stay in usage.json).
LIFETIME_PATH = DATA_DIR / "lifetime.json"


# What the comments alone cost (the cost above is of every paid service). Kept apart since it was added («ccost»);
# for what was counted before, the comments at the comment price, never more than the whole. The summary no longer
# shows it (the owner keeps only «تعليقات مكتوبة» there), but it is still kept, so it can come back with its history.
def _comment_price_then() -> float:
    return load_prices()["comment"] or COST_PER_COMMENT


def comment_cost(row: dict, price: float | None = None) -> float:
    """What a usage row's comments cost (since it was last cleared)."""
    if "ccost" in row:
        try:
            return float(row.get("ccost") or 0)
        except (TypeError, ValueError):
            return 0.0
    whole = float(_with_cost(dict(row), "total").get("cost") or 0)
    count = int(row.get("total") or 0)
    return round(min(whole, count * (_comment_price_then() if price is None else price)), 4) if count else 0.0


def _lifetime_cleared() -> dict:
    data = read_private_json(LIFETIME_PATH) or {}
    try:
        out = {"comments": int(data.get("comments") or 0), "cost": float(data.get("cost") or 0)}
        out["ccost"] = (float(data.get("ccost") or 0) if "ccost" in data
                        else round(min(out["cost"], out["comments"] * _comment_price_then()), 4))
        return out
    except (TypeError, ValueError):
        return {"comments": 0, "cost": 0.0, "ccost": 0.0}


def _add_up(totals: dict, rows) -> dict:
    price = _comment_price_then()
    for row in rows:
        if isinstance(row, dict):
            totals["comments"] += int(row.get("total") or 0)
            totals["cost"] += float(_with_cost(dict(row), "total").get("cost") or 0)
            totals["ccost"] += comment_cost(row, price)
    return totals


def _keep_cleared(rows) -> None:
    """(Under LOCK.) Counts about to be cleared go into the totals since the beginning."""
    totals = _add_up(_lifetime_cleared(), rows)
    write_private_json(LIFETIME_PATH, {"version": 1, "comments": totals["comments"], "cost": round(totals["cost"], 4),
                                       "ccost": round(totals["ccost"], 4)})


def lifetime_totals(usage: dict | None = None) -> dict:
    """All the comments and all the cost since the beginning: what is counted now plus what was cleared; and what
    the comments alone cost."""
    totals = _add_up(_lifetime_cleared(), (load_usage() if usage is None else usage).values())
    return {"comments": totals["comments"], "cost": round(totals["cost"], 2), "comment_cost": round(totals["ccost"], 2)}


def reset_usage(code_id: str) -> None:
    """تصفير تكلفة رمز واحد (ويبقى محسوبًا في «منذ البداية»)."""
    with LOCK:
        usage = load_usage()
        if code_id in usage:
            _keep_cleared([usage[code_id]])
            usage.pop(code_id, None)
            write_private_json(USAGE_PATH, usage)


def reset_all_usage() -> None:
    """تصفير كل التكاليف (ويبقى محسوبًا في «منذ البداية»)."""
    with LOCK:
        _keep_cleared(load_usage().values())
        write_private_json(USAGE_PATH, {})


def _cost(row: dict, count_key: str) -> float:
    if "cost" in row:
        return round(float(row.get("cost") or 0), 2)
    return round(int(row.get(count_key) or 0) * COST_PER_COMMENT, 2)


def usage_of(code_id: str, data: dict | None = None, price: float | None = None) -> dict:
    row = (data if data is not None else load_usage()).get(code_id) or {"total": 0, "accounts": {}}
    accounts = sorted(
        ({"id": key, "name": value.get("name") or "", "n": int(value.get("n") or 0), "cost": _cost(value, "n")}
         for key, value in (row.get("accounts") or {}).items() if isinstance(value, dict)),
        key=lambda item: (-item["cost"], -item["n"]))
    total = int(row.get("total") or 0)
    return {"total": total, "cost": _cost(row, "total"), "ccost": round(comment_cost(row, price), 2), "accounts": accounts}


def usage_by_account(code_id: str, user: dict | None = None) -> dict:
    """What the app shows its user: the comments of their code and their cost, by X account, and the prices as this
    user pays them (with what is free for them). Accounts go by their @name: one signed in again (in the app, or
    after the app was installed again) is the same account, whatever its new key; one whose name was never read
    stays on its own."""
    row = load_usage().get(code_id) or {"total": 0, "accounts": {}}
    merged: dict[str, dict] = {}
    for key, value in (row.get("accounts") or {}).items():
        if not isinstance(value, dict):
            continue
        name = str(value.get("name") or "").strip().lstrip("@")[:40]
        slot = merged.setdefault(name.lower() if name else "id:" + str(key), {"name": name, "n": 0, "cost": 0.0})
        slot["n"] += int(value.get("n") or 0)
        slot["cost"] += _cost(value, "n")
        if name and not slot["name"]:
            slot["name"] = name
    accounts = sorted(
        ({"name": slot["name"], "n": slot["n"], "cost": round(slot["cost"], 2)} for slot in merged.values()),
        key=lambda item: (-item["cost"], -item["n"]))
    total = int(row.get("total") or 0)
    base = load_prices()
    prices = prices_for(user, base)
    return {"total": total, "cost": _cost(row, "total"), "price": prices["comment"], "prices": prices,
            "free": free_for_app(user, base), "accounts": accounts}


# ----------------------------------------------------------------------------- how each user pays
# «آجل»: the comments are counted and the owner collects their cost later (as before). «مسبق»: the user has a
# balance the owner tops up (or gives as a trial); each service takes its price from it («أسعار الخدمات»), and with
# too little left it is not done. Any user can be either; one who makes an account in the app starts «مسبق».
PAY_LATER, PAY_PREPAID = "later", "prepaid"
LEDGER_KEEP = 100


def pay_of(row: dict) -> str:
    return PAY_PREPAID if row.get("pay") == PAY_PREPAID else PAY_LATER


def balance_of(row: dict) -> float:
    try:
        return round(float(row.get("balance") or 0), 4)
    except (TypeError, ValueError):
        return 0.0


def money(amount: float) -> str:
    """$1.25 ($0.035 when it is not whole cents), and −$0.40 for a balance below zero (a debt the next top-up pays
    first), as the panel's usd() writes it. Kept whole inside Arabic text (else it shows as 1.25$ or 0.40$−)."""
    amount = round(float(amount or 0), 4)
    whole = abs(abs(amount) * 100 - round(abs(amount) * 100)) < 1e-6
    text = f"{abs(amount):.2f}" if whole else f"{abs(amount):.4f}".rstrip("0")
    return "\u2066" + ("−$" if amount < 0 else "$") + text + "\u2069"


# A «مسبق» user cannot start a task without balance for its paid services, but a task that started goes on to its
# end even when the balance runs out on the way (the balance may go below zero; the next top-up pays that first).
# At its start the app gets a pass signed here, which lets that task's comments through.
TASK_PASS_HOURS = 12


def make_task_pass(code_id: str) -> str:
    until = int(time.time()) + TASK_PASS_HOURS * 3600
    sig = hmac.new(SECRETS["token_secret"].encode("utf-8"), f"task|{code_id}|{until}".encode("utf-8"), hashlib.sha256).hexdigest()[:32]
    return f"{until}.{sig}"


def task_pass_ok(code_id: str, value) -> bool:
    try:
        until_text, sig = str(value or "").split(".", 1)
        until = int(until_text)
    except ValueError:
        return False
    good = hmac.new(SECRETS["token_secret"].encode("utf-8"), f"task|{code_id}|{until}".encode("utf-8"), hashlib.sha256).hexdigest()[:32]
    return until > time.time() and hmac.compare_digest(sig, good)


def take_comment_price(code_id: str, price: float = COST_PER_COMMENT, in_task: bool = False,
                       taken: dict | None = None) -> str:
    """Before a prepaid user's comment its price is taken from the balance at once (so two comments at the same
    moment cannot both spend the last cent). "" when it may go ahead, else why not. A «آجل» user always may, and
    so does a comment of a task that started with balance (its pass): the balance may then go below zero. taken
    (for «سجل الرصيد»): when it was taken, and the balance it left."""
    with LOCK:
        codes = load_codes()
        row = next((item for item in codes if item.get("id") == code_id), None)
        if taken is not None:
            taken.update(at=int(time.time()), pay=pay_of(row or {}), after=None)
        if row is None or pay_of(row) != PAY_PREPAID:
            return ""
        balance = balance_of(row)
        if price <= 0:
            return ""
        if balance + 1e-9 < price and not in_task:
            return f"رصيدك لا يكفي لكتابة التعليقات (الرصيد {money(balance)}). قم بشحن رصيدك."
        row["balance"] = round(balance - price, 4)
        save_codes(codes)
        if taken is not None:
            taken["after"] = row["balance"]
    return ""


def give_back_comment_price(code_id: str, price: float = COST_PER_COMMENT) -> None:
    """The comment was not written after all: its price goes back to the balance."""
    with LOCK:
        codes = load_codes()
        row = next((item for item in codes if item.get("id") == code_id), None)
        if row is not None and pay_of(row) == PAY_PREPAID and price > 0:
            row["balance"] = round(balance_of(row) + price, 4)
            save_codes(codes)


# ----------------------------------------------------------------------------- «سجل الرصيد»
# Every change to a user's balance, one line each, in data/ledger/<user id>.jsonl: each service it paid for (which
# one, the tweet's link, the X account that did it, and for a comment the comment written), a top-up (Binance Pay,
# or a request confirmed by hand), what the owner added or took off, and the trial balance; with the balance it
# left. A «آجل» user's services too (their cost, collected later). The panel shows it on the user's card, the app
# in its balance window: the newest LEDGER_LINES_KEPT lines. Nothing is dropped: past LEDGER_ARCHIVE_BATCH more,
# the oldest go, compressed, to data/ledger/old/<user id>/<first line>-<last line>.jsonl.gz (a part is written
# whole and never changed), and the panel's «تنزيل السجل كاملًا» (CSV) has every line since the beginning.
LEDGER_DIR = DATA_DIR / "ledger"
LEDGER_OLD_DIR = LEDGER_DIR / "old"
LEDGER_LINES_KEPT = 3000
LEDGER_ARCHIVE_BATCH = 2000
LEDGER_SORT_WINDOW = 5000          # (the whole CSV is put in time order this many lines at a time)
LEDGER_PAGE = 40
LEDGER_KINDS = {"service", "topup", "add", "fix", "gift"}
_ledger_lock = threading.Lock()
_ledger_state: dict[str, list] = {}           # user id -> [next line number, lines in the file]


def _ledger_path(code_id: str) -> Path | None:
    clean = re.sub(r"[^0-9A-Za-z_-]", "", str(code_id or ""))[:64]
    return LEDGER_DIR / f"{clean}.jsonl" if clean else None


def tweet_link(tweet_id, url="") -> str:
    """The tweet's own link on x.com (as the app gave it, else by its number); "" when there is none."""
    url = str(url or "").strip()[:300]
    if re.fullmatch(r"https://(?:x|twitter|mobile\.x|mobile\.twitter)\.com/[A-Za-z0-9_]{1,15}/status/\d{5,25}(?:[/?#].*)?", url):
        return url.split("?")[0].split("#")[0]
    found = re.search(r"\d{5,25}", str(tweet_id or "")) or re.search(r"/status/(\d{5,25})", url)
    return f"https://x.com/i/web/status/{found.group(found.lastindex or 0)}" if found else ""


def _ledger_lines(path: Path) -> list[str]:
    try:
        return path.read_text(encoding="utf-8").splitlines()
    except (OSError, UnicodeDecodeError):
        return []


def _ledger_number(line: str) -> int:
    try:
        return int(json.loads(line).get("n") or 0)
    except (ValueError, TypeError, AttributeError):
        return 0


def _ledger_old_dir(code_id: str) -> Path | None:
    clean = re.sub(r"[^0-9A-Za-z_-]", "", str(code_id or ""))[:64]
    return LEDGER_OLD_DIR / clean if clean else None


def _ledger_old_parts(code_id: str) -> list[tuple[int, int, Path]]:
    """This user's archived parts: (first line number, last line number, file), oldest first."""
    folder = _ledger_old_dir(code_id)
    parts = []
    for path in folder.glob("*.jsonl.gz") if folder is not None and folder.is_dir() else []:
        found = re.fullmatch(r"(\d{10})-(\d{10})\.jsonl\.gz", path.name)
        if found:
            parts.append((int(found.group(1)), int(found.group(2)), path))
    return sorted(parts)


def _ledger_state_of(code_id: str, path: Path) -> list:
    """(Under _ledger_lock.) This user's next line number and how many lines the file has, read once."""
    state = _ledger_state.get(code_id)
    if state is None:
        lines, last = _ledger_lines(path), 0
        for line in reversed(lines):
            last = _ledger_number(line)
            if last:
                break
        last = max([last] + [part[1] for part in _ledger_old_parts(code_id)])   # (numbers go on after the archive)
        state = _ledger_state[code_id] = [last + 1, len(lines)]
    return state


def _ledger_archive_unlocked(code_id: str, path: Path, state: list) -> None:
    """(Under _ledger_lock.) All but the newest LEDGER_LINES_KEPT lines go to the archive, in one part, and only then
    the file keeps the newest. A stop in between loses nothing: the next time, lines already in a part are not
    written again (and reading skips any it has read)."""
    lines = _ledger_lines(path)
    moved, kept = lines[:-LEDGER_LINES_KEPT], lines[-LEDGER_LINES_KEPT:]
    done = max([0] + [part[1] for part in _ledger_old_parts(code_id)])
    numbered = [(number, line) for number, line in ((_ledger_number(line), line) for line in moved) if number > done]
    folder = _ledger_old_dir(code_id)
    try:
        if numbered and folder is not None:
            for place in (LEDGER_OLD_DIR, folder):
                place.mkdir(parents=True, exist_ok=True)
                os.chmod(place, 0o700)
            first, last = min(number for number, _ in numbered), max(number for number, _ in numbered)
            target = folder / f"{first:010d}-{last:010d}.jsonl.gz"
            temporary = folder / (target.name + ".tmp")
            fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            with os.fdopen(fd, "wb") as handle:
                handle.write(gzip.compress(("\n".join(line for _, line in numbered) + "\n").encode("utf-8")))
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(temporary, target)
        temporary = path.with_suffix(".tmp")
        temporary.write_text("\n".join(kept) + "\n", encoding="utf-8")
        os.chmod(temporary, 0o600)
        os.replace(temporary, path)
        state[1] = len(kept)
    except OSError as exc:                           # (all of it stays in the file meanwhile: tried again later)
        print(f"سجل الرصيد: تعذّر نقل الأقدم إلى الأرشيف ({exc})", flush=True)


_analytics_live = False             # («التحليلات»: counting from the moment its first filling is done)


def ledger_add(code_id: str, entries: list[dict]) -> None:
    """Add these to this user's «سجل الرصيد». Each: kind, amount (+ in, − out), after (the balance it left, or None
    for a «آجل» user's service), and what it was for (action, tweet, url, account, comment, note)."""
    path = _ledger_path(code_id)
    entries = [entry for entry in entries or [] if isinstance(entry, dict) and entry.get("kind") in LEDGER_KINDS]
    if path is None or not entries:
        return
    with _ledger_lock:
        try:
            LEDGER_DIR.mkdir(parents=True, exist_ok=True)
            os.chmod(LEDGER_DIR, 0o700)
        except OSError:
            pass
        state = _ledger_state_of(code_id, path)
        lines, written = [], []
        for entry in entries:
            row = {"n": state[0], "at": int(entry.get("at") or time.time()), "kind": entry["kind"],
                   "amount": round(float(entry.get("amount") or 0), 4)}
            if entry.get("after") is not None:
                row["after"] = round(float(entry["after"]), 4)
            for key, limit in (("action", 12), ("tweet", 25), ("url", 300), ("account", 40), ("comment", 1200),
                               ("note", 120), ("pay", 8)):
                value = str(entry.get(key) or "").strip()[:limit]
                if value:
                    row[key] = value
            if int(entry.get("count") or 1) > 1:
                row["count"] = int(entry["count"])
            lines.append(json.dumps(row, ensure_ascii=False, separators=(",", ":")))
            written.append(row)
            state[0] += 1
        try:
            fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
            with os.fdopen(fd, "a", encoding="utf-8") as handle:
                handle.write("\n".join(lines) + "\n")
        except OSError as exc:
            print(f"سجل الرصيد: تعذّرت الكتابة ({exc})", flush=True)
            return
        state[1] += len(lines)
        if _analytics_live:
            analytics_money(code_id, written)
        if state[1] > LEDGER_LINES_KEPT + LEDGER_ARCHIVE_BATCH:   # (the oldest to the archive: nothing is dropped)
            _ledger_archive_unlocked(code_id, path, state)


def ledger_all(code_id: str) -> list[dict]:
    """This user's «سجل الرصيد», oldest first (in the order the balance changed: by time, then line)."""
    path = _ledger_path(code_id)
    if path is None:
        return []
    with _ledger_lock:
        lines = _ledger_lines(path)
    out = []
    for line in lines:
        try:
            row = json.loads(line)
        except ValueError:
            continue
        if isinstance(row, dict) and row.get("kind") in LEDGER_KINDS:
            out.append(row)
    out.sort(key=lambda row: (int(row.get("at") or 0), int(row.get("n") or 0)))
    return out


def ledger_page(code_id: str, before: str = "", limit: int = LEDGER_PAGE) -> dict:
    """One page of it, newest first: before («at.n» of the last line shown) goes on from there."""
    try:
        at, n = (int(part) for part in str(before).split(".", 1))
        cursor = (at, n)
    except ValueError:
        cursor = None
    every = ledger_all(code_id)
    shown = every[-LEDGER_LINES_KEPT:]               # (the newest; all of it is in the panel's «تنزيل السجل كاملًا»)
    rows = [row for row in reversed(shown)
            if cursor is None or (int(row.get("at") or 0), int(row.get("n") or 0)) < cursor]
    page = rows[:max(1, min(200, limit))]
    last = page[-1] if page else None
    return {"items": page, "more": len(rows) > len(page),
            "next": f"{int(last.get('at') or 0)}.{int(last.get('n') or 0)}" if last and len(rows) > len(page) else "",
            "older": len(every) > len(shown) or bool(_ledger_old_parts(code_id))}


def ledger_everything(code_id: str):
    """Every line of this user's «سجل الرصيد», the archived ones too, oldest first (by time, then line), read a part
    at a time so a long history is never all in memory."""
    path = _ledger_path(code_id)
    if path is None:
        return
    with _ledger_lock:                               # (the parts and the newest as they are at one moment; a part
        parts = _ledger_old_parts(code_id)           # is never changed once written)
        newest = _ledger_lines(path)

    def lines():
        for _, _, part in parts:
            try:
                yield from gzip.decompress(part.read_bytes()).decode("utf-8").splitlines()
            except Exception as exc:
                print(f"سجل الرصيد: تعذّرت قراءة {part.name} ({exc})", flush=True)
        yield from newest

    window, seen, order = [], 0, 0
    for line in lines():
        try:
            row = json.loads(line)
        except ValueError:
            continue
        if not isinstance(row, dict) or row.get("kind") not in LEDGER_KINDS:
            continue
        number = int(row.get("n") or 0)
        if number and number <= seen:
            continue                                 # (read already: a line both in a part and in the file)
        seen = max(seen, number)
        heapq.heappush(window, (int(row.get("at") or 0), number, order, row))
        order += 1
        if len(window) > LEDGER_SORT_WINDOW:
            yield heapq.heappop(window)[3]
    while window:
        yield heapq.heappop(window)[3]


def ledger_forget(code_id: str) -> None:
    path = _ledger_path(code_id)
    if path is None:
        return
    with _ledger_lock:
        _ledger_state.pop(code_id, None)
        try:
            path.unlink()
        except OSError:
            pass
        folder = _ledger_old_dir(code_id)
        if folder is not None and folder.is_dir():
            shutil.rmtree(folder, ignore_errors=True)


def balance_entry(kind: str, amount: float, after, note: str = "", at: int | None = None) -> dict:
    """A top-up, the owner's addition or correction, or the trial balance, for «سجل الرصيد»."""
    return {"kind": kind, "amount": amount, "after": after, "note": note, "at": at or int(time.time())}


def _ledger_from_cards() -> None:
    """The balance history kept before «سجل الرصيد» (each user's last top-ups, on their card) starts it, once."""
    try:
        codes = load_codes()
    except Exception:
        return
    for row in codes:
        old = row.get("ledger") if isinstance(row.get("ledger"), list) else []
        path = _ledger_path(row.get("id"))
        if not old or path is None or path.exists():
            continue
        entries = []
        for item in reversed(old):
            if not isinstance(item, dict):
                continue
            amount, note = float(item.get("amount") or 0), str(item.get("note") or "")
            kind = ("gift" if note == WELCOME_NOTE else "topup" if note.startswith(("Binance Pay", "شحن رصيد"))
                    else "fix" if amount < 0 else "add")
            entries.append(balance_entry(kind, amount, item.get("after"), note, int(item.get("at") or 0) or None))
        ledger_add(row["id"], entries)


_ledger_from_cards()


# ----------------------------------------------------------------------------- «آخر نشاط»
# When each user last used the app for something: started a task, was charged for a service, had a comment written
# (its sign-in counts too: last_seen). Kept apart from codes.json, which it would otherwise rewrite all day: at most
# once every ACTIVITY_EVERY seconds for each user. A user with none for IDLE_AFTER is shown under «غير نشطين».
ACTIVITY_PATH = DATA_DIR / "activity.json"
ACTIVITY_EVERY = 600
IDLE_AFTER = 2 * 86400
_activity: dict | None = None
_activity_lock = threading.Lock()


def load_activity() -> dict:
    global _activity
    with _activity_lock:
        if _activity is None:
            users = (read_private_json(ACTIVITY_PATH) or {}).get("users")
            _activity = {}
            for key, value in (users.items() if isinstance(users, dict) else []):
                try:
                    _activity[str(key)] = int(value)
                except (TypeError, ValueError):
                    continue
        return dict(_activity)


def touch_activity(code_id: str) -> None:
    """This user just used the app (written at most once every ACTIVITY_EVERY seconds)."""
    now = int(time.time())
    load_activity()
    with _activity_lock:
        if not code_id or now - int(_activity.get(code_id) or 0) < ACTIVITY_EVERY:
            return
        _activity[code_id] = now
        write_private_json(ACTIVITY_PATH, {"version": 1, "users": _activity})


def forget_activity(code_id: str) -> None:
    load_activity()
    with _activity_lock:
        if _activity.pop(code_id, None) is not None:
            write_private_json(ACTIVITY_PATH, {"version": 1, "users": _activity})


# ----------------------------------------------------------------------------- «دخل اليوم»
# What the users spent (every paid service, «آجل» and «مسبق», as «إجمالي الدخل» counts it) in quarter-hour slots
# of the last two days, so the panel's page sums today's from the owner's own midnight, in the owner's time zone
# (every time zone's midnight falls on a quarter hour). Started once from «سجل الرصيد», which has the times.
INCOME_PATH = DATA_DIR / "income.json"
INCOME_SLOT = 900
INCOME_SLOTS_KEPT = 2 * 24 * 4 + 8
_income: dict | None = None
_income_lock = threading.Lock()


def _income_unlocked() -> dict:
    global _income
    if _income is None:
        slots = (read_private_json(INCOME_PATH) or {}).get("slots")
        _income = {}
        for key, value in (slots.items() if isinstance(slots, dict) else []):
            try:
                _income[int(key)] = float(value)
            except (TypeError, ValueError):
                continue
    return _income


def _income_save_unlocked() -> None:
    newest = int(time.time() // INCOME_SLOT)
    for key in [key for key in _income if newest - key >= INCOME_SLOTS_KEPT]:
        _income.pop(key, None)
    write_private_json(INCOME_PATH, {"version": 1, "slots": {str(key): round(value, 4) for key, value in sorted(_income.items())}})


def income_add(amount: float, at: float | None = None) -> None:
    """Something was spent just now (a comment, a charged service)."""
    if not amount or amount <= 0:
        return
    slot = int((time.time() if at is None else at) // INCOME_SLOT)
    with _income_lock:
        slots = _income_unlocked()
        slots[slot] = round(slots.get(slot, 0.0) + float(amount), 4)
        _income_save_unlocked()


def income_slots() -> dict:
    with _income_lock:
        return dict(_income_unlocked())


def _income_from_ledgers() -> None:
    """Once, before this was kept: the last two days' paid services from each user's «سجل الرصيد»."""
    if INCOME_PATH.exists():
        return
    since = time.time() - 2 * 86400
    with _income_lock:
        slots = _income_unlocked()
        for path in sorted(LEDGER_DIR.glob("*.jsonl")) if LEDGER_DIR.is_dir() else []:
            for line in _ledger_lines(path):
                try:
                    row = json.loads(line)
                    at, amount = float(row.get("at") or 0), float(row.get("amount") or 0)
                except (ValueError, TypeError, AttributeError):
                    continue
                if row.get("kind") == "service" and at >= since and amount < 0:
                    slot = int(at // INCOME_SLOT)
                    slots[slot] = round(slots.get(slot, 0.0) - amount, 4)
        _income_save_unlocked()


_income_from_ledgers()


# ----------------------------------------------------------------------------- accounts (a name and a password)
# A user may also come in with an account made in the app instead of a code. Inside it is a code like any other
# (the same row: bound to one phone, stopped and released the same way), with a name and a password to sign in.
ACCOUNT_NAME = re.compile(r"^[\w.\-]{3,24}$")
PASSWORD_ROUNDS = 200_000
_signin_failures: dict[str, list] = {}
_signups: dict[str, list] = {}
_signin_lock = threading.Lock()


def account_pw_hash(password: str, salt: bytes | None = None) -> str:
    salt = salt or secrets.token_bytes(16)
    digest = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, PASSWORD_ROUNDS)
    return f"pbkdf2${PASSWORD_ROUNDS}${salt.hex()}${digest.hex()}"


def account_pw_ok(password: str, stored: str) -> bool:
    try:
        kind, rounds, salt, digest = str(stored).split("$")
        if kind != "pbkdf2":
            return False
        mine = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), bytes.fromhex(salt), int(rounds)).hex()
        return hmac.compare_digest(mine, digest)
    except (ValueError, TypeError):
        return False


_NO_ONE = account_pw_hash(secrets.token_hex(8))      # (a name nobody has costs the same time as a wrong password)


def account_key(name) -> str:
    return str(name or "").strip().casefold()


def account_row(codes: list, name: str) -> dict | None:
    key = account_key(name)
    return next((row for row in codes if key and account_key((row.get("account") or {}).get("user")) == key), None)


def _recent(times: list, seconds: float) -> list:
    now = time.time()
    return [moment for moment in times if now - moment < seconds]


def signin_blocked(key: str) -> bool:
    """Five wrong passwords in 15 minutes for one name (or twenty from one address): wait."""
    with _signin_lock:
        for slot, limit in ((key, 5), ("ip:" + (request.remote_addr or ""), 20)):
            _signin_failures[slot] = _recent(_signin_failures.get(slot, []), 900)
            if len(_signin_failures[slot]) >= limit:
                return True
    return False


def signin_failed(key: str) -> None:
    with _signin_lock:
        for slot in (key, "ip:" + (request.remote_addr or "")):
            _signin_failures.setdefault(slot, []).append(time.time())


def signup_allowed() -> bool:
    """At most five new accounts an hour from one address."""
    address = request.remote_addr or ""
    with _signin_lock:
        _signups[address] = _recent(_signups.get(address, []), 3600)
        if len(_signups[address]) >= 5:
            return False
        _signups[address].append(time.time())
    return True


# ----------------------------------------------------------------------------- what each user's app did
# أرقام التنفيذ التي يعرضها التطبيق في رأس صفحته (الرتويت والإعجاب والمرجعية والتعليقات) لكل حساب X، كما
# يرسلها التطبيق: قيمها كاملة في كل مرة (لا زيادات)، فتُستبدل ولا تُعدّ مرتين.
ACT_NAMES = ("repost", "like", "bookmark", "comment")
ACT_MAX_ACCOUNTS = 10


def load_acts() -> dict:
    data = read_private_json(ACTS_PATH) or {}
    return data if isinstance(data, dict) else {}


# «الرسم البياني»: the activity of all the users together, hour by hour (kept HISTORY_HOURS), from the day this server
# started keeping it: reposts, likes and bookmarks as they grow in the apps' reports, comments as they are written.
HISTORY_PATH = DATA_DIR / "history.json"
HISTORY_HOURS = 24 * 90
HISTORY_KEYS = ("repost", "like", "bookmark", "comment")


def history_add(grown: dict) -> None:
    """(Under LOCK.) Add to this hour's counts."""
    if not any(int(grown.get(name) or 0) for name in HISTORY_KEYS):
        return
    data = read_private_json(HISTORY_PATH) or {}
    hours = data.get("hours") if isinstance(data.get("hours"), dict) else {}
    key = str(int(time.time() // 3600))
    row = (list(hours.get(key)) if isinstance(hours.get(key), list) else []) + [0] * 4
    hours[key] = [int(row[i] or 0) + int(grown.get(name) or 0) for i, name in enumerate(HISTORY_KEYS)]
    if len(hours) > HISTORY_HOURS:
        for old in sorted(hours, key=lambda item: int(item) if str(item).isdigit() else 0)[:-HISTORY_HOURS]:
            hours.pop(old, None)
    write_private_json(HISTORY_PATH, {"version": 1, "since": int(data.get("since") or time.time()), "hours": hours})


ACTS_PHONES_KEPT = 60                 # a user's phones whose numbers are kept apart (the oldest is folded into "kept")


def save_acts_of(code_id: str, accounts: list, device: str = "", first_device: str = "") -> None:
    """The app's numbers now, for each of its X accounts: they replace what this phone sent before (each phone of the
    user has its own: one phone's numbers never replace another's). What the app no longer has (it was deleted and
    set up again, or its data cleared: an account gone from its numbers, or one counting again from zero) is kept
    here ("kept"), so the panel's numbers never go down because of the phone. first_device: the user's first phone,
    whose numbers were all the user's before (kept as that phone's)."""
    clean = {}
    for row in accounts[:ACT_MAX_ACCOUNTS]:
        if not isinstance(row, dict):
            continue
        key = re.sub(r"[^A-Za-z0-9]", "", str(row.get("id") or ""))[:48]
        if not key:
            continue
        name = str(row.get("name") or "").strip().lstrip("@")
        if not re.fullmatch(r"[A-Za-z0-9_]{1,15}", name):
            name = ""
        counts = {}
        for act in ACT_NAMES:
            try:
                counts[act] = min(max(0, int(row.get(act) or 0)), 10 ** 9)
            except (TypeError, ValueError):
                counts[act] = 0
        clean[key] = dict(counts, name=name)
    with LOCK:
        data = load_acts()
        before_row = data.get(code_id) or {}
        phones = before_row.get("phones") if isinstance(before_row.get("phones"), dict) else {}
        if isinstance(before_row.get("accounts"), dict) and before_row["accounts"]:
            # (from before a user could have several phones: those were the first phone's numbers)
            phones.setdefault(first_device or device, {"at": int(before_row.get("at") or 0), "accounts": before_row["accounts"]})
        mine = phones.get(device) if isinstance(phones.get(device), dict) else {}
        before = mine.get("accounts") if isinstance(mine.get("accounts"), dict) else {}
        kept = before_row.get("kept") if isinstance(before_row.get("kept"), dict) else {}
        grown = {name: 0 for name in ("repost", "like", "bookmark")}
        for key, old in before.items():
            if not isinstance(old, dict):
                continue
            new = clean.get(key)
            if new is None or any(new[act] < int(old.get(act) or 0) for act in ACT_NAMES):
                # Gone from the app, or counting again from zero (its numbers never go down otherwise): what it
                # had is kept, and what it shows now is new.
                slot = kept.setdefault(key, dict({act: 0 for act in ACT_NAMES}, name=""))
                for act in ACT_NAMES:
                    slot[act] = int(slot.get(act) or 0) + int(old.get(act) or 0)
                slot["name"] = old.get("name") or slot.get("name") or ""
                if new is not None:
                    for name in grown:
                        grown[name] += min(new[name], 100_000)
                continue
            for name in grown:
                step = new[name] - int(old.get(name) or 0)
                if 0 < step < 100_000:
                    grown[name] += step
        # (an account seen for the first time adds nothing to the chart: its numbers are from before)
        now = int(time.time())
        # «آخر تنفيذ»: when its numbers last grew (the app sends them again every hour even when nothing was done)
        changed = int(before_row.get("changed") or 0)
        if sum(grown.values()) > 0:
            changed = now
        elif not changed:
            changed = int(before_row.get("at") or 0)     # (kept from before this was: its last report)
        phones.pop(device, None)
        phones[device] = {"at": now, "accounts": clean}
        while len(phones) > ACTS_PHONES_KEPT:            # (the phone not heard from the longest: its numbers are kept)
            oldest = min(phones, key=lambda key: int((phones[key] or {}).get("at") or 0))
            for key, old in ((phones.pop(oldest) or {}).get("accounts") or {}).items():
                if isinstance(old, dict):
                    slot = kept.setdefault(key, dict({act: 0 for act in ACT_NAMES}, name=""))
                    for act in ACT_NAMES:
                        slot[act] = int(slot.get(act) or 0) + int(old.get(act) or 0)
                    slot["name"] = old.get("name") or slot.get("name") or ""
        data[code_id] = {"at": now, "changed": changed, "phones": phones, **({"kept": kept} if kept else {})}
        write_private_json(ACTS_PATH, data)
        history_add(grown)
        analytics_count(code_id, grown)


def acts_of(code_id: str, data: dict | None = None) -> dict:
    """A user's totals and, by X account (by @name, as the comments are), what their app shows; at is when it
    last sent them (0: never), changed when they last grew (something was done; before that was kept: at)."""
    row = (data if data is not None else load_acts()).get(code_id) or {}
    merged: dict[str, dict] = {}
    # (what each account shows in the app now, on each phone, and what was kept of it when an app lost it: the same
    # @name adds up)
    parts = list((row.get("accounts") or {}).items()) + list((row.get("kept") or {}).items())
    for phone in (row.get("phones") or {}).values():
        if isinstance(phone, dict):
            parts += list((phone.get("accounts") or {}).items())
    for key, value in parts:
        if not isinstance(value, dict):
            continue
        name = str(value.get("name") or "")
        slot = merged.setdefault(name.lower() if name else "id:" + key, dict({act: 0 for act in ACT_NAMES}, name=name))
        for act in ACT_NAMES:
            slot[act] += int(value.get(act) or 0)
    accounts = sorted(merged.values(), key=lambda item: -(item["repost"] + item["like"] + item["bookmark"]))
    totals = {act: sum(item[act] for item in accounts) for act in ACT_NAMES}
    return dict(totals, accounts=accounts, at=int(row.get("at") or 0), changed=int(row.get("changed") or row.get("at") or 0))


# ----------------------------------------------------------------------------- «التحليلات»
# The analytics page: what each user did and spent, hour by hour (UTC hours), kept in data/analytics/<YYYY-MM>.json
# (one file per UTC month; meta.json says when it started). Counted as the panel counts: reposts, likes and bookmarks
# as each user's app shows them grow, comments as they are written; and from «سجل الرصيد», what each paid service cost
# («مسبق» and «آجل» alike, as «إجمالي الدخل») and the top-ups (Binance Pay, a request confirmed by hand, or what the
# owner added). Written at most every ANALYTICS_FLUSH seconds, and before a restart or a backup. The first time, it is
# filled from what was kept before: each user's «سجل الرصيد» (their paid services and top-ups), and the panel's hourly
# chart for what no user's «سجل الرصيد» has (free services, and before the prices), kept apart as «غير موزّع».
ANALYTICS_DIR = DATA_DIR / "analytics"
ANALYTICS_META = ANALYTICS_DIR / "meta.json"
ANALYTICS_FLUSH = 20
AN_WIDTH = 9                         # per user and hour: the four services' counts, what each cost, the top-ups
AN_TOPUP = 8
AN_OTHER = "*"
AN_RANGES = ("today", "7d", "30d", "90d", "365d", "all")
AN_KIND = {"today": "hour", "7d": "day", "30d": "day", "90d": "week", "365d": "month", "all": "month"}
_an_lock = threading.Lock()
_an_flush_lock = threading.Lock()
_an_months: dict[str, dict] = {}     # "YYYY-MM" (UTC) -> {hour number: {user id: [AN_WIDTH numbers]}}
_an_dirty: set[str] = set()
_an_flusher: threading.Thread | None = None


def _an_month(hour: int) -> str:
    return time.strftime("%Y-%m", time.gmtime(hour * 3600))


def _an_load_unlocked(month: str) -> dict:
    """(Under _an_lock.) One month's hours, read once."""
    hours = _an_months.get(month)
    if hours is None:
        raw = (read_private_json(ANALYTICS_DIR / f"{month}.json") or {}).get("hours")
        hours = {}
        for key, users in raw.items() if isinstance(raw, dict) else []:
            if not str(key).isdigit() or not isinstance(users, dict):
                continue
            row = {}
            for code_id, values in users.items():
                if not isinstance(values, list):
                    continue
                numbers = []
                for value in values[:AN_WIDTH]:
                    try:
                        numbers.append(float(value))
                    except (TypeError, ValueError):
                        numbers.append(0.0)
                row[str(code_id)[:64]] = numbers + [0.0] * (AN_WIDTH - len(numbers))
            if row:
                hours[int(key)] = row
        _an_months[month] = hours
    return hours


def _an_add_unlocked(code_id: str, at: float, values: dict) -> None:
    global _an_flusher
    hour = int(at // 3600)
    month = _an_month(hour)
    row = _an_load_unlocked(month).setdefault(hour, {}).setdefault(code_id, [0.0] * AN_WIDTH)
    for index, amount in values.items():
        row[index] = round(row[index] + amount, 6)
    _an_dirty.add(month)
    if _an_flusher is None:
        _an_flusher = threading.Thread(target=_an_flush_loop, daemon=True)
        _an_flusher.start()


def analytics_count(code_id: str, grown: dict) -> None:
    """Services done just now: the app's numbers grew, or a comment was written."""
    values = {index: int(grown.get(name) or 0) for index, name in enumerate(SERVICES) if int(grown.get(name) or 0) > 0}
    if not values or not code_id or not _analytics_live:
        return
    with _an_lock:
        _an_add_unlocked(str(code_id), time.time(), values)


def _an_money_of(entry: dict) -> dict:
    """What a «سجل الرصيد» line adds: a paid service's cost, or a top-up (Binance, confirmed, added by the owner)."""
    try:
        amount = float(entry.get("amount") or 0)
    except (TypeError, ValueError):
        return {}
    if entry.get("kind") == "service" and entry.get("action") in SERVICES and amount < 0:
        return {len(SERVICES) + SERVICES.index(entry["action"]): -amount}
    if entry.get("kind") in ("topup", "add") and amount > 0:
        return {AN_TOPUP: amount}
    return {}


def analytics_money(code_id: str, rows: list) -> None:
    """(From ledger_add.) The money of the lines just written to this user's «سجل الرصيد»."""
    if not code_id or not _analytics_live:
        return
    with _an_lock:
        for row in rows:
            values = _an_money_of(row)
            if values:
                _an_add_unlocked(str(code_id), float(row.get("at") or time.time()), values)


def _an_write(path: Path, payload: dict) -> None:
    """As write_private_json, without the spaces (only this server reads these files)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(path.parent, 0o700)
    except OSError:
        pass
    temporary = path.with_suffix(path.suffix + ".tmp")
    fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as handle:
        handle.write(json.dumps(payload, ensure_ascii=False, separators=(",", ":")))
    os.replace(temporary, path)


def _an_number(value: float):
    return int(value) if value == int(value) else round(value, 6)


def analytics_flush() -> None:
    """What was counted since the last time, to its month's file."""
    with _an_flush_lock:
        with _an_lock:
            if not _an_dirty:
                return
            snapshot = {month: {str(hour): {code_id: [_an_number(value) for value in values] for code_id, values in users.items()}
                                for hour, users in sorted(_an_months.get(month, {}).items())}
                        for month in _an_dirty}
            _an_dirty.clear()
        for month, hours in snapshot.items():
            try:
                _an_write(ANALYTICS_DIR / f"{month}.json", {"version": 1, "hours": hours})
            except OSError as exc:
                with _an_lock:
                    _an_dirty.add(month)
                print(f"التحليلات: تعذّرت الكتابة ({exc})", flush=True)


def _an_flush_loop() -> None:
    while True:
        time.sleep(ANALYTICS_FLUSH)
        try:
            analytics_flush()
        except Exception as exc:
            print(f"التحليلات: {exc}", flush=True)


def _an_fill_once() -> None:
    """The first time: what was kept before, from each user's «سجل الرصيد» and the panel's hourly chart."""
    global _analytics_live
    if ANALYTICS_META.exists():
        _analytics_live = True
        return
    hours: dict[int, dict[str, list]] = {}

    def add(code_id: str, at: float, values: dict) -> None:
        row = hours.setdefault(int(at // 3600), {}).setdefault(code_id, [0.0] * AN_WIDTH)
        for index, amount in values.items():
            row[index] = round(row[index] + amount, 6)

    try:
        try:
            ids = {str(row.get("id")) for row in load_codes() if row.get("id")}
        except Exception:
            ids = set()
        if LEDGER_DIR.is_dir():
            ids |= {path.stem for path in LEDGER_DIR.glob("*.jsonl")}
        if LEDGER_OLD_DIR.is_dir():
            ids |= {path.name for path in LEDGER_OLD_DIR.iterdir() if path.is_dir()}
        for code_id in sorted(ids):
            for entry in ledger_everything(code_id):
                at = float(entry.get("at") or 0)
                if at <= 0:
                    continue
                values = _an_money_of(entry)
                if entry.get("kind") == "service" and entry.get("action") in SERVICES:
                    index = SERVICES.index(entry["action"])
                    values[index] = values.get(index, 0) + max(1, int(entry.get("count") or 1))
                if values:
                    add(code_id, at, values)
        data = read_private_json(HISTORY_PATH) or {}
        for key, counts in (data.get("hours") or {}).items():
            if not str(key).isdigit() or not isinstance(counts, list):
                continue
            hour, rest = int(key), {}
            users = hours.get(hour, {})
            for index in range(len(SERVICES)):
                try:
                    total = int(counts[index] or 0) if index < len(counts) else 0
                except (TypeError, ValueError):
                    total = 0
                known = sum(values[index] for values in users.values())
                if total > known:
                    rest[index] = total - known
            if rest:
                add(AN_OTHER, hour * 3600, rest)
        with _an_lock:                               # (in place of anything a stop left half written before)
            for hour, users in hours.items():
                _an_months.setdefault(_an_month(hour), {})[hour] = users
            _an_dirty.update(_an_months)
        analytics_flush()
    except Exception as exc:                         # (counting goes on from now; what was before is not filled)
        print(f"التحليلات: تعذّر ملء ما قبلها ({exc})", flush=True)
    try:
        _an_write(ANALYTICS_META, {"version": 1, "started": int(time.time())})
    except OSError as exc:
        print(f"التحليلات: {exc}", flush=True)
    _analytics_live = True


def _an_months_between(start: int, end: int) -> list[str]:
    """The UTC months from start to end (times)."""
    year, month = time.gmtime(start)[:2]
    last = time.gmtime(max(start, end - 1))[:2]
    out = []
    while (year, month) <= last:
        out.append(f"{year:04d}-{month:02d}")
        year, month = (year + 1, 1) if month == 12 else (year, month + 1)
    return out


def _an_month_start(year: int, month: int, offset: int) -> int:
    """When a month starts on the owner's clock (offset: seconds east of UTC), as a UTC time."""
    while month < 1:
        year, month = year - 1, month + 12
    return calendar.timegm((year, month, 1, 0, 0, 0)) - offset


def _an_first_hour() -> int | None:
    """(Under _an_lock.) The first hour anything was counted."""
    months = set(_an_months)
    if ANALYTICS_DIR.is_dir():
        months |= {path.stem for path in ANALYTICS_DIR.glob("[0-9][0-9][0-9][0-9]-[0-9][0-9].json")}
    for month in sorted(months):
        hours = [hour for hour, users in _an_load_unlocked(month).items() if users]
        if hours:
            return min(hours)
    return None


def _an_period(range_key: str, now: float, offset: int) -> tuple[list[int], int | None, int | None]:
    """(Under _an_lock.) The edges of the period's buckets (UTC times; the last is now) and the period before it to
    compare with (start, end): hours of today, days, weeks or months, as the owner's clock has them."""
    end = int(now) + 1
    today = int((now + offset) // 86400 * 86400 - offset)
    if range_key == "today":
        return list(range(today, end, 3600)) + [end], today - 86400, end - 86400
    if range_key in ("7d", "30d"):
        days = 7 if range_key == "7d" else 30
        start = today - (days - 1) * 86400
        return list(range(start, today + 1, 86400)) + [end], start - days * 86400, end - days * 86400
    if range_key == "90d":
        start = today - 90 * 86400
        return [start + week * 7 * 86400 for week in range(13)] + [end], start - 91 * 86400, end - 91 * 86400
    year, month = time.gmtime(now + offset)[:2]
    if range_key == "365d":
        edges = [_an_month_start(year, month - back, offset) for back in range(11, -1, -1)] + [end]
        before = _an_month_start(year, month - 23, offset)
        return edges, before, end - (edges[0] - before)
    first = _an_first_hour()
    y, m = time.gmtime(first * 3600 + offset)[:2] if first is not None else (year, month)
    edges = []
    while (y, m) <= (year, month):
        edges.append(_an_month_start(y, m, offset))
        y, m = (y + 1, 1) if m == 12 else (y, m + 1)
    return edges + [end], None, None


def _an_name(row: dict) -> str:
    return str(row.get("label") or (row.get("account") or {}).get("user") or row.get("code") or "")


def _an_user_info(row: dict) -> dict:
    """One user as the page shows them: how they pay, their balance or what they owe, and their X accounts."""
    code_id = row["id"]
    usage, acts = usage_of(code_id), acts_of(code_id)
    accounts: dict[str, dict] = {}
    for item in acts["accounts"]:
        name = str(item.get("name") or "")
        slot = accounts.setdefault(name.lower() or "—", {"name": name, "comment": 0, "repost": 0, "like": 0, "bookmark": 0})
        for key in ("repost", "like", "bookmark"):
            slot[key] += int(item.get(key) or 0)
    for item in usage["accounts"]:
        name = str(item.get("name") or "")
        slot = accounts.setdefault(name.lower() or "—", {"name": name, "comment": 0, "repost": 0, "like": 0, "bookmark": 0})
        slot["comment"] += int(item.get("n") or 0)
    listed = sorted(accounts.values(), key=lambda item: -(item["comment"] + item["repost"] + item["like"] + item["bookmark"]))
    return {"id": code_id, "name": _an_name(row), "pay": pay_of(row), "balance": round(balance_of(row), 4),
            "cost": round(float(usage.get("cost") or 0), 4), "created": int(row.get("created") or 0),
            "last": int(acts.get("changed") or 0), "free": free_of(row), "own": custom_prices_of(row),
            "accounts": listed[:60], "accounts_n": len(listed)}


def analytics_query(range_key: str, tz_minutes: int, user: str = "") -> dict:
    """The page's numbers for one period (and the one before it), for everyone or one user."""
    range_key = range_key if range_key in AN_RANGES else "30d"
    offset = max(-14 * 3600, min(14 * 3600, int(tz_minutes) * 60))
    now, width = time.time(), len(SERVICES)
    with LOCK:
        codes = load_codes()
    by_id = {str(row.get("id")): row for row in codes if row.get("id")}
    user = str(user or "") if str(user or "") in by_id else ""
    with _an_lock:
        edges, prev_start, prev_end = _an_period(range_key, now, offset)
        start, end, n = edges[0], edges[-1], len(edges) - 1
        counts = [[0.0] * width for _ in range(n)]
        spent, topup = [0.0] * n, [0.0] * n
        totals, before, by_hour = [0.0] * AN_WIDTH, [0.0] * AN_WIDTH, [0.0] * 24
        people: dict[str, list] = {}
        active, active_before = set(), set()
        low = start if prev_start is None else min(start, prev_start)
        for month in _an_months_between(low, end):
            for hour, users in _an_load_unlocked(month).items():
                at = hour * 3600
                current = start <= at < end
                if not current and not (prev_start is not None and prev_start <= at < prev_end):
                    continue
                bucket = bisect.bisect_right(edges, at) - 1 if current else 0
                # (one user: only their own numbers of each hour, not a walk through everyone's)
                for code_id, values in (users.items() if not user else ((user, users[user]),) if user in users else ()):
                    did = any(values[:2 * width])
                    if current:
                        row = counts[bucket]
                        for index in range(width):
                            row[index] += values[index]
                        spent[bucket] += sum(values[width:2 * width])
                        topup[bucket] += values[AN_TOPUP]
                        by_hour[int((at + offset) // 3600) % 24] += sum(values[:width])
                        mine = people.setdefault(code_id, [0.0] * AN_WIDTH)
                        for index in range(AN_WIDTH):
                            totals[index] += values[index]
                            mine[index] += values[index]
                        if did and code_id != AN_OTHER:
                            active.add(code_id)
                    else:
                        for index in range(AN_WIDTH):
                            before[index] += values[index]
                        if did and code_id != AN_OTHER:
                            active_before.add(code_id)
        first = _an_first_hour()
    live_since = int((read_private_json(ANALYTICS_META) or {}).get("started") or 0)

    def sums(values: list) -> dict:
        return dict({name: int(round(values[index])) for index, name in enumerate(SERVICES)},
                    spent=round(sum(values[width:2 * width]), 4), topup=round(values[AN_TOPUP], 4))

    acts = load_acts()
    listed, other, gone, gone_n = [], None, [0.0] * AN_WIDTH, 0
    for code_id, values in people.items():
        if code_id == AN_OTHER:
            other = sums(values)
            continue
        row = by_id.get(code_id)
        if row is None:
            gone = [a + b for a, b in zip(gone, values)]
            gone_n += 1
            continue
        if not any(values[:2 * width]):
            continue                                 # (a top-up only: not activity)
        listed.append(dict(sums(values), id=code_id, name=_an_name(row), pay=pay_of(row),
                           last=int(acts_of(code_id, acts).get("changed") or 0)))
    listed.sort(key=lambda item: (-item["spent"], -sum(item[name] for name in SERVICES)))
    born = lambda low, high: sum(1 for row in codes if low <= int(row.get("created") or 0) < high)
    out = {"range": range_key, "kind": AN_KIND[range_key], "tz": offset // 60, "now": int(now), "edges": edges,
           "series": dict({name: [int(round(row[index])) for row in counts] for index, name in enumerate(SERVICES)},
                          spent=[round(value, 4) for value in spent], topup=[round(value, 4) for value in topup]),
           "totals": dict(sums(totals), active=len(active), new=0 if user else born(start, end)),
           "before": dict(sums(before), active=len(active_before), new=0 if user else born(prev_start, prev_end))
           if prev_start is not None else None,
           "spent_by": {name: round(totals[width + index], 4) for index, name in enumerate(SERVICES)},
           "hours": [int(round(value)) for value in by_hour],
           "users": [] if user else listed, "other": None if user else other,
           "gone": dict(sums(gone), n=gone_n) if gone_n and not user else None,
           "people": len(codes), "first": first * 3600 if first is not None else None, "live_since": live_since,
           "user": _an_user_info(by_id[user]) if user else None}
    return out


_an_fill_once()


# ----------------------------------------------------------------------------- the users' messages («مساعدة»)
# From the app's «مساعدة» button: a description of the problem, with up to five pictures or short videos, and what
# the app adds by itself (its version, the phone, its last log lines). Files come one by one first (support-file),
# then the message that names them (support). They are kept in SUPPORT_DIR/<message id>/.
SUPPORT_MAX = 300                     # the newest messages kept (older ones go, with their files)
SUPPORT_TEXT_MAX = 2000
SUPPORT_FILES_MAX = 5
SUPPORT_IMAGE_MAX = 8 * 1024 * 1024
SUPPORT_VIDEO_MAX = 25 * 1024 * 1024
SUPPORT_PENDING_HOURS = 3             # a file never named by a message goes after this
SUPPORT_PER_HOUR = 10                 # messages a code may send in an hour
SUPPORT_SHOWN = 100                   # the newest shown on the panel (the page stays light)


def light_support(item: dict) -> dict:
    """The message as the list keeps it: its log goes to its folder (log.txt), loaded when it is opened."""
    meta = item.get("meta") if isinstance(item.get("meta"), dict) else {}
    log = meta.pop("log", "") if meta else ""
    if log:
        folder = SUPPORT_DIR / str(item["id"])
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "log.txt").write_text(str(log), encoding="utf-8")
        meta["has_log"] = True
    return item


def migrate_heavy_records() -> None:
    """Records kept whole by the earlier version: their heavy parts move out of the lists, once."""
    with LOCK:
        failures = load_failures()
        if any(any(key in item for key in FAILURE_HEAVY) for item in failures["items"]):
            failures["items"] = [light_failure(item) for item in failures["items"]]
            save_failures(failures)
        support = load_support()
        if any(isinstance(item.get("meta"), dict) and "log" in item["meta"] for item in support["items"]):
            support["items"] = [light_support(item) for item in support["items"]]
            save_support(support)


def sniff_media(data: bytes) -> tuple[str, str]:
    """(mime type, extension) by the file's own first bytes, or ("", "") when it is not a picture or video."""
    head = data[:16]
    if head.startswith(b"\xff\xd8\xff"):
        return "image/jpeg", "jpg"
    if head.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png", "png"
    if head[:4] == b"RIFF" and head[8:12] == b"WEBP":
        return "image/webp", "webp"
    if head[:6] in (b"GIF87a", b"GIF89a"):
        return "image/gif", "gif"
    if head[4:8] == b"ftyp":
        brand = head[8:12]
        if brand.startswith(b"3g"):
            return "video/3gpp", "3gp"
        if brand == b"qt  ":
            return "video/quicktime", "mov"
        if brand in (b"heic", b"heix", b"mif1", b"msf1"):
            return "", ""                # (HEIC pictures: browsers do not show them)
        return "video/mp4", "mp4"
    if head.startswith(b"\x1a\x45\xdf\xa3"):
        return "video/webm", "webm"
    return "", ""


def load_support() -> dict:
    data = read_private_json(SUPPORT_PATH) or {}
    items = data.get("items")
    return {"seq": int(data.get("seq") or 0), "items": items if isinstance(items, list) else []}


def save_support(data: dict) -> None:
    write_private_json(SUPPORT_PATH, {"version": 1, "seq": int(data.get("seq") or 0), "items": data.get("items") or []})


def _support_pending_dir() -> Path:
    path = SUPPORT_DIR / "pending"
    path.mkdir(parents=True, exist_ok=True)
    return path


def prune_support_pending() -> None:
    cutoff = time.time() - SUPPORT_PENDING_HOURS * 3600
    for path in _support_pending_dir().glob("*"):
        try:
            if path.stat().st_mtime < cutoff:
                path.unlink()
        except OSError:
            pass


def day_and_time(at) -> str:
    """A moment as the panel shows it in full: its date, and the time by the twelve-hour clock."""
    when = time.localtime(int(at or 0))
    return time.strftime("%Y-%m-%d ", when) + f"{when.tm_hour % 12 or 12}:{when.tm_min:02d} " + ("ص" if when.tm_hour < 12 else "م")


def support_unread() -> int:
    return sum(1 for item in load_support()["items"] if not item.get("read"))


def support_rows(codes: list, only: int = 0) -> list:
    """The newest messages as the panel shows them (only: that one)."""
    names = {row.get("id"): row for row in codes}
    rows = []
    now = int(time.time())
    items = load_support()["items"]
    for item in ([item for item in items if int(item.get("id") or 0) == only] if only else items[:SUPPORT_SHOWN]):
        code = names.get(item.get("code_id")) or {}
        delta = now - int(item.get("at") or 0)
        ago = ("الآن" if delta < 60 else f"قبل {delta // 60} د" if delta < 3600
               else f"قبل {delta // 3600} س" if delta < 86400 else f"قبل {delta // 86400} يوم")
        replies = [dict(r, when=day_and_time(r.get("at")))
                   for r in item.get("replies") or [] if isinstance(r, dict)]
        handled = item.get("handled") if isinstance(item.get("handled"), dict) else None
        rows.append(dict(item, replies=replies, who=code.get("label") or item.get("label") or "مستخدم محذوف",
                         topup=topup_request_of(item), handled=handled,
                         handled_when=day_and_time(handled.get("at")) if handled else "",
                         code=code.get("code") or "", exists=bool(code), ago=ago,
                         when=day_and_time(item.get("at"))))
    return rows


# ----------------------------------------------------------------------------- failures the apps report («الأعطال»)
# Every failure in a user's app (a task that stopped on an error, or ended with actions that failed, or an error in
# the script) arrives here by itself, with that account's log, for the owner to see what went wrong.
FAILURES_MAX = 500
FAILURES_SHOWN = 100                   # the newest shown on the panel (the page stays light)
FAILURE_HEAVY = ("failed", "log", "clicks", "trace")    # kept in failures/<id>.json, loaded when opened
FAILURES_PER_HOUR = 30                # reports a code may send in an hour


def load_failures() -> dict:
    data = read_private_json(FAILURES_PATH) or {}
    items = data.get("items")
    return {"seq": int(data.get("seq") or 0), "items": items if isinstance(items, list) else []}


def save_failures(data: dict) -> None:
    write_private_json(FAILURES_PATH, {"version": 1, "seq": int(data.get("seq") or 0), "items": data.get("items") or []})


def failure_detail_path(failure_id) -> Path:
    return FAILURES_DIR / f"{int(failure_id)}.json"


def drop_failure_details(items: list) -> None:
    for item in items:
        try:
            failure_detail_path(item.get("id") or 0).unlink()
        except (OSError, ValueError, TypeError):
            pass


def light_failure(item: dict) -> dict:
    """The item as the list keeps it: its heavy parts go to their own file."""
    heavy = {key: item.pop(key) for key in FAILURE_HEAVY if key in item}
    failed = heavy.get("failed") or []
    item.setdefault("failed_head", list(failed[:3]))
    item.setdefault("failed_count", len(failed))
    item.setdefault("has_details", any(heavy.get(key) for key in FAILURE_HEAVY))
    if any(heavy.get(key) for key in FAILURE_HEAVY):
        FAILURES_DIR.mkdir(parents=True, exist_ok=True)
        write_private_json(failure_detail_path(item["id"]), heavy)
    return item


def failure_rows(codes: list, only: int = 0) -> list:
    """The newest failures as the panel shows them (only: that one)."""
    names = {row.get("id"): row for row in codes}
    now = int(time.time())
    rows = []
    items = load_failures()["items"]
    for item in ([item for item in items if int(item.get("id") or 0) == only] if only else items[:FAILURES_SHOWN]):
        code = names.get(item.get("code_id")) or {}
        delta = now - int(item.get("at") or 0)
        ago = ("الآن" if delta < 60 else f"قبل {delta // 60} د" if delta < 3600
               else f"قبل {delta // 3600} س" if delta < 86400 else f"قبل {delta // 86400} يوم")
        rows.append(dict(item, who=code.get("label") or item.get("label") or "مستخدم محذوف", code=code.get("code") or "",
                         ago=ago, when=day_and_time(item.get("at"))))
    return rows


# ----------------------------------------------------------------------------- the script the apps run («السكربت»)
# The owner uploads gg.py (and optionally content.py), then publishes it. Each user's app asks this server for the
# latest version and downloads it over its own pinned, token-checked connection — so the algorithm is updated
# without a new APK, and is served only to a device with a valid code.
SCRIPT_GG_MAX = 8 * 1024 * 1024
SCRIPT_CONTENT_MAX = 4 * 1024 * 1024
SCRIPT_META = "script.json"
STAGED_META = "staged.json"


def script_version(text: str) -> str:
    match = re.search(r'^APP_VERSION = "([0-9][0-9.]*)"', text, re.M)
    return match.group(1) if match else ""


VERSION_FORM = re.compile(r"^[0-9]{1,4}(\.[0-9]{1,4}){0,3}$")


def version_tuple(version: str) -> tuple[int, ...]:
    return tuple(int(part) for part in re.findall(r"\d+", version or "")) or (0,)


def next_version(version: str) -> str:
    """1.0 → 1.1, 1.9 → 1.10, 2 → 3. With nothing published, 1.1 (the apps' built-in script is 1.0)."""
    parts = [int(part) for part in re.findall(r"\d+", version or "")] or [1, 0]
    parts[-1] += 1
    return ".".join(str(part) for part in parts)


def stamp_version(raw: bytes, version: str) -> bytes:
    """The script with its APP_VERSION line set to version (the number the owner chose in the panel)."""
    text = raw.decode("utf-8")
    text = re.sub(r'^APP_VERSION = "[^"\n]*"', f'APP_VERSION = "{version}"', text, flags=re.M)
    return text.encode("utf-8")


def check_script(raw: bytes, name: str, want_version: bool) -> tuple[str, str]:
    """(error, version) for an uploaded file; error is "" when it is a usable script/content file."""
    if not raw:
        return f"ملف {name} فارغ.", ""
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError:
        return f"ملف {name} ليس نصًا سليمًا (UTF-8).", ""
    try:
        compile(text, name, "exec")
    except SyntaxError as exc:
        return f"ملف {name} فيه خطأ برمجي: {exc.msg} (سطر {exc.lineno}).", ""
    if want_version:
        version = script_version(text)
        if not version:
            return f"هذا لا يبدو ملف السكربت الصحيح ({name}): لا يوجد فيه سطر APP_VERSION.", ""
        if "flask" not in text.lower():
            return f"هذا لا يبدو ملف السكربت الصحيح ({name}).", ""
        return "", version
    return "", ""


def load_script_meta(name: str) -> dict:
    data = read_private_json(SCRIPT_DIR / name) or {}
    return data if isinstance(data, dict) else {}


def script_file_sha(filename: str) -> str:
    try:
        return hashlib.sha256((SCRIPT_DIR / filename).read_bytes()).hexdigest()
    except OSError:
        return ""


# «تجريبي»: a version published to some users only (to try it before everyone). Its files sit beside the one
# published to everyone (pilot-gg.py, pilot-content.py, pilot.json with the users' code ids). A user among them
# is offered it; everyone else keeps the version published to all.
PILOT_META = "pilot.json"


def pilot_meta() -> dict:
    """The trial version and who gets it; {} when there is none."""
    meta = load_script_meta(PILOT_META)
    return meta if meta.get("version") and (SCRIPT_DIR / "pilot-gg.py").is_file() else {}


def script_for(code_id: str) -> tuple[dict, str, str]:
    """(meta, script file, content file) of the version this user's app gets: the trial one when the user is among
    its users, else the one published to everyone."""
    pilot = pilot_meta()
    if pilot and code_id in (pilot.get("codes") or []):
        return pilot, "pilot-gg.py", "pilot-content.py"
    return load_script_meta(SCRIPT_META), "gg.py", "content.py"


def highest_published_version() -> str:
    """The highest version published (to everyone or as a trial): a new upload must be above it."""
    versions = [str(load_script_meta(SCRIPT_META).get("version") or ""), str(pilot_meta().get("version") or "")]
    versions = [version for version in versions if version]
    return max(versions, key=version_tuple) if versions else ""


def remove_script_files(*names: str) -> None:
    for name in names:
        try:
            (SCRIPT_DIR / name).unlink()
        except OSError:
            pass


def chosen_codes(values: list) -> list:
    """The ticked users that exist, once each, in order."""
    known = {row.get("id") for row in load_codes()}
    return [value for value in dict.fromkeys(str(item) for item in values) if value in known]


# ----------------------------------------------------------------------------- notices to the apps
# تنبيهات وتعليمات يرسلها المالك من اللوحة إلى التطبيقات: للكل أو لمستخدم واحد (رمز). كل تنبيه برقم يزيد،
# والتطبيق يطلب ما بعد آخر رقم وصله، فلا يصله التنبيه مرتين.
NOTICE_KINDS = {"info": "معلومة", "warn": "تنبيه", "urgent": "عاجل"}
NOTICE_MAX = 200                   # أحدث ٢٠٠ تنبيه تبقى على الخادم
NOTICE_TEXT_MAX = 1000
NOTICE_FIRST_DAYS = 7              # جهاز جديد (لم يصله شيء بعد) يأخذ تنبيهات آخر ٧ أيام فقط


def load_notices() -> dict:
    data = read_private_json(NOTICES_PATH) or {}
    items = data.get("items")
    return {"seq": int(data.get("seq") or 0), "items": items if isinstance(items, list) else []}


def save_notices(data: dict) -> None:
    write_private_json(NOTICES_PATH, {"version": 1, "seq": int(data.get("seq") or 0), "items": data.get("items") or []})


def add_notice(text: str, kind: str, target: str) -> None:
    text = (text or "").strip()[:NOTICE_TEXT_MAX]
    if not text:
        return
    kind = kind if kind in NOTICE_KINDS else "info"
    target = target or "all"
    with LOCK:
        if target != "all" and not any(row.get("id") == target for row in load_codes()):
            return                         # (the user was deleted meanwhile: a message for one person goes to no one else)
        data = load_notices()
        data["seq"] += 1
        data["items"].insert(0, {"id": data["seq"], "text": text, "kind": kind, "target": target,
                                 "at": int(time.time()), "seen": []})
        del data["items"][NOTICE_MAX:]
        save_notices(data)


def delete_notice(notice_id) -> None:
    try:
        notice_id = int(notice_id)
    except (TypeError, ValueError):
        return
    with LOCK:
        data = load_notices()
        data["items"] = [item for item in data["items"] if item.get("id") != notice_id]
        save_notices(data)


def notices_for(code_id: str, after: int) -> tuple[list, int]:
    """The notices for this code (to all, or to it) after the number its app last got, oldest first; and the
    newest number, which the app keeps. Each one remembers which codes got it, for the owner to see."""
    now = int(time.time())
    with LOCK:
        data = load_notices()
        if after > data["seq"]:            # the server's notices were started again: the app's number is stale
            after = 0
        out = []
        changed = False
        for item in data["items"]:
            if item.get("target") not in ("all", code_id):
                continue
            if int(item.get("id") or 0) <= after:
                continue
            if after <= 0 and now - int(item.get("at") or 0) > NOTICE_FIRST_DAYS * 86400:
                continue
            out.append({"id": item["id"], "text": item.get("text", ""), "kind": item.get("kind", "info"),
                        "at": item.get("at", 0)})
            seen = item.setdefault("seen", [])
            if code_id not in seen:
                seen.append(code_id)
                changed = True
        if changed:
            save_notices(data)
        return sorted(out, key=lambda item: item["id"])[-30:], data["seq"]


def notice_rows(codes: list) -> list:
    names = {row.get("id"): (row.get("label") or row.get("code") or "") for row in codes}
    total = len(codes)
    rows = []
    for item in load_notices()["items"]:
        target = item.get("target") or "all"
        seen = len(item.get("seen") or [])
        if target == "all":
            to = "الكل"
            reach = f"وصل إلى {seen} من {total}"
        else:
            to = names.get(target) or "مستخدم محذوف"
            reach = "وصل" if seen else "لم يصل بعد"
        delta = int(time.time()) - int(item.get("at") or 0)
        ago = ("الآن" if delta < 60 else f"قبل {delta // 60} د" if delta < 3600
               else f"قبل {delta // 3600} س" if delta < 86400 else f"قبل {delta // 86400} يوم")
        rows.append(dict(item, to=to, reach=reach, ago=ago, kind_name=NOTICE_KINDS.get(item.get("kind"), "معلومة")))
    return rows


# ----------------------------------------------------------------------------- the users' group chat
# «الدردشة»: رسائل بين مستخدمي التطبيق كلهم، كل رسالة باسم كاتبها (اسم حسابه، أو اسم يختاره مرة واحدة من دخل
# برمز)، وتُحذف بعد ٢٤ ساعة. المالك من اللوحة يوقفها ويشغّلها، ويحذف رسالة أو كل الرسائل، ويمنع مستخدمًا من الكتابة،
# ويكتب فيها باسم «الإدارة». تبقى في الذاكرة وتُحفظ في chat.json مع كل تغيير.
# الرد على رسالة يحفظ معه اسم صاحبها وبداية نصها. ولكل مستخدم أثر قراءة (إلى أي رسالة وصل ومتى)، يُعرف منه من
# شاهد كل رسالة ومتى: يراه كاتب الرسالة وحده في «معلومات الرسالة»، والمالك في اللوحة.
# «حذف لدي»: تختفي الرسالة عند هذا المستخدم وحده (تُحفظ أرقام ما أخفاه). «حذف لدى الجميع»: يحذف الكاتب رسالته
# عند الجميع وفي اللوحة، كما لو حذفها المالك.
CHAT_KEEP = 24 * 3600              # each message lives this long
CHAT_MAX = 2000                    # at most this many in those 24 hours (the oldest go first)
CHAT_TEXT_MAX = 500
CHAT_LINES_MAX = 12
CHAT_FIRST = 150                   # an app with nothing yet gets the newest this many
CHAT_GAP = 2                       # seconds between two messages of one user
CHAT_BURST = (20, 300)             # and at most 20 in 5 minutes
CHAT_REPEAT = 120                  # the same text again within this many seconds is refused
CHAT_QUOTE = 160                   # what a reply keeps of the message it answers (characters)
CHAT_TRAIL = 400                   # each reader's steps through the messages, at most (the oldest go first)
CHAT_LAZY = 20                     # read marks are written with the next save, or at most this many seconds later
CHAT_SHOWN = 60                    # the newest the panel shows first («عرض الأقدم» brings the rest)
CHAT_ADMIN = "الإدارة"
CHAT_RESERVED = {"الإدارة", "الادارة", "إدارة", "ادارة", "الإداره", "الاداره", "المشرف", "مشرف", "الدعم", "النظام",
                 "admin", "administrator", "moderator", "mod", "support", "system", "owner"}
CHAT_LOCK = threading.Lock()       # (never held together with LOCK: each is let go before the other is taken)
_chat_state: dict | None = None
_chat_flush = {"dirty": False, "at": 0.0}     # (read marks not yet in chat.json; when it was last written)
_chat_times: dict[str, list] = {}
_chat_people: tuple = (None, {})   # (codes.json's stamp, who may write by user id): not read again for each request
_CHAT_BIDI = re.compile("[‪-‮⁦-⁩]")      # (direction overrides: text that reads other than it is)
_CHAT_CONTROL = re.compile("[\x00-\x08\x0b-\x1f\x7f-\x9f]")
_CHAT_BLANK = re.compile("[\\s​-‏⁠﻿]")


def chat_reserved(name: str) -> bool:
    return account_key(name) in {account_key(item) for item in CHAT_RESERVED}


def _chat() -> dict:
    """(Under CHAT_LOCK.) The chat as kept, read from its file the first time."""
    global _chat_state
    if _chat_state is None:
        data = read_private_json(CHAT_PATH) or {}
        items = [item for item in (data.get("items") or []) if isinstance(item, dict) and isinstance(item.get("id"), int)]
        gone = [item for item in (data.get("gone") or []) if isinstance(item, list) and len(item) == 2]
        muted, names, reads, hid = data.get("muted"), data.get("names"), data.get("reads"), data.get("hidden")
        trails = {}
        for uid, trail in (reads.items() if isinstance(reads, dict) else ()):
            steps = []
            for step in sorted([step[0], step[1]] for step in (trail if isinstance(trail, list) else [])
                               if isinstance(step, list) and len(step) == 2 and all(type(value) is int for value in step)):
                if not steps or step[0] > steps[-1][0]:          # (each further than the one before: bisect needs it)
                    steps.append(step)
            if steps:
                trails[str(uid)] = steps[-CHAT_TRAIL:]
        hidden = {}
        for uid, ids in (hid.items() if isinstance(hid, dict) else ()):
            kept = sorted({value for value in (ids if isinstance(ids, list) else []) if type(value) is int and value > 0})
            if kept:
                hidden[str(uid)] = kept[-CHAT_MAX:]
        _chat_state = {"on": data.get("on") is not False, "seq": int(data.get("seq") or 0), "items": items, "gone": gone,
                       "muted": dict(muted) if isinstance(muted, dict) else {},
                       "names": dict(names) if isinstance(names, dict) else {}, "reads": trails, "hidden": hidden}
    return _chat_state


def _chat_save() -> None:
    """(Under CHAT_LOCK.)"""
    write_private_json(CHAT_PATH, {"version": 1, **_chat()})
    _chat_flush.update(dirty=False, at=time.monotonic())


def _chat_lazy() -> None:
    """(Under CHAT_LOCK.) Read marks go to the file with the next save, or once CHAT_LAZY seconds have passed."""
    if _chat_flush["dirty"] and time.monotonic() - _chat_flush["at"] >= CHAT_LAZY:
        _chat_save()


def chat_flush() -> None:
    """The read marks not written yet (before a restart)."""
    with CHAT_LOCK:
        if _chat_state is not None and _chat_flush["dirty"]:
            _chat_save()


def _chat_prune(data: dict, now: int) -> bool:
    """(Under CHAT_LOCK.) What is older than 24 hours goes; True when something went."""
    edge = now - CHAT_KEEP
    items = [item for item in data["items"] if int(item.get("at") or 0) > edge][-CHAT_MAX:]
    gone = [item for item in data["gone"] if int(item[1] or 0) > edge]
    changed = len(items) != len(data["items"]) or len(gone) != len(data["gone"])
    data["items"], data["gone"] = items, gone
    if changed:                                    # (the readers' steps through messages that are no more)
        oldest = items[0]["id"] if items else data["seq"] + 1
        for uid in list(data["reads"]):
            trail = [step for step in data["reads"][uid] if step[0] >= oldest]
            if trail:
                data["reads"][uid] = trail
            else:
                del data["reads"][uid]
        for uid in list(data["hidden"]):
            ids = [item_id for item_id in data["hidden"][uid] if item_id >= oldest]
            if ids:
                data["hidden"][uid] = ids
            else:
                del data["hidden"][uid]
    return changed


def _chat_read(data: dict, uid: str, seen, now: int) -> bool:
    """(Under CHAT_LOCK.) This user has seen the chat up to message `seen`, now. Each user keeps a trail of such
    steps, [id, when], one for each time it read further: a message was seen at the first step at or past it.
    True when the trail grew."""
    if isinstance(seen, bool):
        return False
    try:
        seen = min(int(seen or 0), data["seq"])
    except (TypeError, ValueError):
        return False
    trail = data["reads"].get(uid) or []
    if seen <= 0 or (trail and seen <= trail[-1][0]):
        return False
    data["reads"][uid] = (trail + [[seen, now]])[-CHAT_TRAIL:]
    return True


def chat_trails(data: dict, people: dict) -> list:
    """(Under CHAT_LOCK.) Each reader still there, with its trail apart: [(user id, [ids], [whens])]."""
    return [(uid, [step[0] for step in trail], [step[1] for step in trail])
            for uid, trail in data["reads"].items() if uid in people and trail]


def chat_readers(item: dict, trails: list) -> list:
    """Who has seen a message (not its writer) and when, the latest first: [(user id, when)]."""
    out = []
    for uid, ids, whens in trails:
        if uid != item.get("uid") and ids[-1] >= item["id"]:
            out.append((uid, max(whens[bisect.bisect_left(ids, item["id"])], int(item.get("at") or 0))))
    out.sort(key=lambda pair: -pair[1])
    return out


def chat_seen_counts(data: dict, me: str, people: dict) -> list:
    """(Under CHAT_LOCK.) For this user's own messages (the newest 200): how many others have seen each,
    [[id, count]] for those seen at all."""
    mine = [item["id"] for item in data["items"] if item.get("uid") == me][-200:]
    if not mine:
        return []
    marks = sorted(trail[-1][0] for uid, trail in data["reads"].items() if uid != me and uid in people)
    out = []
    for item_id in mine:
        count = len(marks) - bisect.bisect_left(marks, item_id)
        if count:
            out.append([item_id, count])
    return out


def chat_quote(data: dict, quoted) -> dict | None:
    """(Under CHAT_LOCK.) What a reply keeps of the message it answers: whose it is, its name and the start of its
    text. It stays when that message is gone after 24 hours; when the owner deletes that message, only that it is
    gone stays (and when the reply was written after it went)."""
    if isinstance(quoted, bool):
        return None
    try:
        quoted = int(quoted or 0)
    except (TypeError, ValueError):
        return None
    if quoted <= 0 or quoted > data["seq"]:
        return None
    item = next((row for row in data["items"] if row["id"] == quoted), None)
    if not item:
        return {"id": quoted, "gone": True}
    text = " ".join(str(item.get("text") or "").split())
    return {"id": quoted, "uid": str(item.get("uid") or ""), "name": str(item.get("name") or ""),
            "text": text[:CHAT_QUOTE] + ("…" if len(text) > CHAT_QUOTE else ""), "admin": bool(item.get("admin"))}


def _chat_add(data: dict, item: dict) -> dict:
    """(Under CHAT_LOCK.) A new message, numbered after the last, then saved."""
    data["seq"] += 1
    item = {"id": data["seq"], **item}
    data["items"].append(item)
    del data["items"][:-CHAT_MAX]
    _chat_save()
    return item


def chat_text(value) -> str:
    """A message as kept: no control or direction-override characters, no runs of blank lines, at most
    CHAT_LINES_MAX lines and CHAT_TEXT_MAX characters; "" when nothing visible is left."""
    text = _CHAT_BIDI.sub("", str(value or "").replace("\r\n", "\n").replace("\r", "\n").replace("\t", " "))
    text = _CHAT_CONTROL.sub("", text)
    lines = []
    for line in text.split("\n"):
        line = re.sub(r"[  ]{2,}", " ", line).strip()
        if line or (lines and lines[-1]):
            lines.append(line)
    while lines and not lines[-1]:
        lines.pop()
    if len(lines) > CHAT_LINES_MAX:
        lines = lines[:CHAT_LINES_MAX - 1] + [" ".join(line for line in lines[CHAT_LINES_MAX - 1:] if line)]
    text = "\n".join(lines)[:CHAT_TEXT_MAX].strip()
    return text if _CHAT_BLANK.sub("", text) else ""


def _stamp(path: Path) -> tuple:
    try:
        found = path.stat()
    except OSError:
        return (0, 0, 0)
    return (found.st_ino, found.st_mtime_ns, found.st_size)     # (each save is a new file: a new inode)


def chat_people() -> dict:
    """Who may use the chat, by user id: whether active, the phones it may work on now, its account's name and the
    owner's name for it. codes.json is read again only once it changed (or «جهاز واحد» did)."""
    global _chat_people
    stamp = (_stamp(CODES_PATH), _stamp(DEVICES_PATH))
    held = _chat_people
    if held[0] == stamp:
        return held[1]
    with LOCK:
        codes = load_codes()
    people = {row["id"]: {"id": row["id"], "active": bool(row.get("active")), "phones": set(allowed_devices(row)),
                          "user": str((row.get("account") or {}).get("user") or ""),
                          "label": str(row.get("label") or row.get("code") or "")}
              for row in codes if row.get("id")}
    _chat_people = (stamp, people)
    return people


def chat_who(token) -> dict | None:
    """The user a token belongs to, as code_from_token decides (an active user, on a phone it may work on)."""
    code_id, device = read_token(token)
    if not code_id or not device:
        return None
    who = chat_people().get(code_id)
    if not who or not who["active"] or device not in who["phones"]:
        return None
    return who


def chat_name(who: dict, data: dict) -> str:
    """(Under CHAT_LOCK.) The name this user writes under: its account's name, or the one it chose (signed in
    with a code); "" when it has none yet."""
    return who["user"] or str(data["names"].get(who["id"]) or "")


def chat_name_taken(name: str, but: str = "") -> bool:
    """Whether a name is one somebody chose for the chat (but this user): a new account may not take it."""
    key = account_key(name)
    with CHAT_LOCK:
        return any(account_key(chosen) == key for uid, chosen in _chat()["names"].items() if uid != but)


def chat_public(item: dict, me: str) -> dict:
    """A message as an app gets it: no user id, only whether it is this app's own (and, for a reply, the message it
    answers: whether that one is this app's own, or that it is gone)."""
    out = {"id": item["id"], "at": int(item.get("at") or 0), "name": str(item.get("name") or ""),
           "text": str(item.get("text") or ""), "mine": bool(me) and item.get("uid") == me, "admin": bool(item.get("admin"))}
    quote = item.get("re")
    if isinstance(quote, dict) and type(quote.get("id")) is int:
        out["re"] = ({"id": quote["id"], "gone": True} if quote.get("gone") else
                     {"id": quote["id"], "name": str(quote.get("name") or ""), "text": str(quote.get("text") or ""),
                      "mine": bool(me) and quote.get("uid") == me, "admin": bool(quote.get("admin"))})
    return out


def chat_ago(seconds: int) -> str:
    return ("الآن" if seconds < 60 else f"قبل {seconds // 60} د" if seconds < 3600 else f"قبل {seconds // 3600} س")


def chat_panel(codes: list, everything: bool = False) -> dict:
    """The owner's «الدردشة» tab: the messages, newest first, each with whom the owner knows it as; and the muted."""
    labels = {row.get("id"): (row.get("label") or row.get("code") or "") for row in codes}
    users = {row.get("id"): str((row.get("account") or {}).get("user") or "") for row in codes}
    people = {row.get("id"): True for row in codes if row.get("id")}
    now = int(time.time())
    with CHAT_LOCK:
        data = _chat()
        if _chat_prune(data, now):
            _chat_save()
        items, muted, names, on = list(data["items"]), dict(data["muted"]), dict(data["names"]), data["on"]
        trails = chat_trails(data, people)
    rows = []
    shown = items if everything else items[-CHAT_SHOWN:]
    for item in reversed(shown):
        uid = str(item.get("uid") or "")
        seen = [users.get(reader) or names.get(reader) or labels.get(reader) or "بدون اسم" for reader, _ in chat_readers(item, trails)]
        quote = item.get("re") if isinstance(item.get("re"), dict) else None
        rows.append({"id": item["id"], "name": item.get("name") or "", "text": item.get("text") or "",
                     "admin": bool(item.get("admin")), "uid": uid, "muted": uid in muted, "chosen": uid in names,
                     "who": (labels.get(uid) or "مستخدم محذوف") if uid else "", "ago": chat_ago(now - int(item.get("at") or 0)),
                     "seen": seen, "re": ({"gone": True} if quote.get("gone") else
                                          {"name": str(quote.get("name") or ""), "text": str(quote.get("text") or "")}) if quote else None})
    quiet = [{"uid": uid, "name": users.get(uid) or names.get(uid) or "", "who": labels.get(uid) or "مستخدم محذوف"}
             for uid in muted]
    return {"on": on, "msgs": rows, "older": len(items) - len(shown), "muted": quiet, "count": len(items),   # ("msgs": a dict's
            # "items" is its method in the page)
            "writers": len({item.get("uid") for item in items if item.get("uid")})}


GEMINI_DEFAULT_MODEL = "gemini-3.5-flash"
CLAUDE_DEFAULT_MODEL = "claude-haiku-5-5"
OPENROUTER_DEFAULT_MODEL = "google/gemini-2.5-flash"


def gemini_ready(keys: dict) -> bool:
    """Whether the Gemini engine has a usable key for its chosen provider (Google's key, or OpenRouter's)."""
    if keys.get("gemini_provider") == "openrouter":
        return bool(keys.get("openrouter_sealed"))
    return bool(keys.get("gemini_sealed"))


def active_engine() -> tuple[str, str, str, str]:
    """(engine, key, model, provider) of the engine chosen to write, or ("", "", "", "") when it has no key
    yet. engine is "gemini"/"claude" (for the app's display); provider is "openrouter" when Gemini is routed
    through OpenRouter, else "" (Claude, or Gemini straight to Google)."""
    keys = load_keys()
    engine = keys["engine"]
    if engine == "claude":
        key = open_key(keys["claude_sealed"])
        return ("claude", key, keys["claude_model"] or CLAUDE_DEFAULT_MODEL, "") if key else ("", "", "", "")
    if keys.get("gemini_provider") == "openrouter":
        key = open_key(keys.get("openrouter_sealed") or "")
        return ("gemini", key, keys.get("openrouter_model") or OPENROUTER_DEFAULT_MODEL, "openrouter") if key else ("", "", "", "")
    key = open_key(keys["gemini_sealed"])
    return ("gemini", key, keys["gemini_model"] or GEMINI_DEFAULT_MODEL, "") if key else ("", "", "", "")


# ----------------------------------------------------------------------------- «رسائل القروبات»
# What is written in the groups the tasks work on, kept to be read as a text file: how each group goes, when it opens
# and when it closes, what its admins write and what its members do. It comes from the apps: a group's messages as the
# collecting of its tweets read them, from the users who agreed to it (their app asks them once), and nothing of their
# other chats. A member is a number here («عضو 14», «مشرف 3» for one known to be an admin): an app sends no name and no
# account, only a mark that stays the same in that group. What is deleted in the group loses its words here too.
# In data/group-messages/<group>/: a file for each day (its messages and what changed in the group, one line each, as
# they came), runs.jsonl (when an app collected there, and up to which tweet), and group.json (its names, its members'
# numbers, and the stretches of messages read so far: what lies between two of them was read by no one).
# After GROUP_KEEP, or when all of it passes GROUPS_SIZE_MAX, the oldest days go.
GROUPS_PATH = DATA_DIR / "groups.json"         # (the switch in the panel, and how many users agreed)
GROUPS_DIR = DATA_DIR / "group-messages"
GROUP_KEEP = 60 * 86400
GROUPS_SIZE_MAX = 200 * 1024 * 1024
GROUPS_MAX = 500
GROUP_SENT_MAX = 4 * 1024 * 1024               # one send of an app, as it comes…
GROUP_OPEN_MAX = 12 * 1024 * 1024              # …and unpacked
GROUP_ROWS_MAX = 2000
GROUP_TEXT_MAX = 4000
GROUP_PEOPLE_MAX = 20000
GROUP_SENDS_PER_HOUR = 150                     # of one user
GROUP_ID = re.compile(r"g[0-9]{5,25}")
GROUP_SEQ = re.compile(r'^\{"s":([0-9]+)', re.M)
GROUPS_LOCK = threading.Lock()                 # (never held together with LOCK)
_groups_held: dict | None = None
_group_sends: dict[str, list] = {}
_groups_swept = 0.0


def load_groups_setting() -> dict:
    """on: whether the apps keep the groups' messages (the switch in the panel); said: each user's answer in the app."""
    data = read_private_json(GROUPS_PATH) or {}
    said = data.get("said") if isinstance(data.get("said"), dict) else {}
    return {"on": data.get("on") is not False, "said": {str(uid): word for uid, word in said.items() if word in ("yes", "no")}}


def groups_on() -> bool:
    return load_groups_setting()["on"]


def groups_switch(on: bool) -> None:
    with GROUPS_LOCK:
        write_private_json(GROUPS_PATH, {"version": 1, **load_groups_setting(), "on": on})


def group_choice(code_id: str, word) -> None:
    """A user's answer in the app, kept when it changes (the panel shows how many agreed, not who)."""
    if word not in ("yes", "no"):
        return
    with GROUPS_LOCK:
        setting = load_groups_setting()
        if setting["said"].get(code_id) != word:
            setting["said"][code_id] = word
            write_private_json(GROUPS_PATH, {"version": 1, **setting})


def _group_known(data: dict) -> dict:
    """What is known of one group: names [[when, name]], people {mark: [number, admin, by which message]}, spans [[first,
    last]] (the stretches read), days {day: [rows, messages, first, last (ms)]}, users {who sent it: when}, gone (the
    deleted ones), runs (the last ones taken), at (its last send)."""
    kinds = {"names": list, "people": dict, "spans": list, "days": dict, "users": dict, "gone": list, "runs": list}
    return {**{key: data[key] if isinstance(data.get(key), kind) else kind() for key, kind in kinds.items()}, "at": int(data.get("at") or 0)}


def _groups() -> dict:
    """(Under GROUPS_LOCK.) Every group kept here, by its id, read from the disk the first time."""
    global _groups_held
    if _groups_held is None:
        _groups_held = {folder.name: _group_known(read_private_json(folder / "group.json") or {})
                        for folder in (sorted(GROUPS_DIR.iterdir()) if GROUPS_DIR.is_dir() else [])
                        if GROUP_ID.fullmatch(folder.name) and folder.is_dir()}
    return _groups_held


def _group_write(path: Path, text: str) -> None:
    """A file written whole, or not at all."""
    temporary = path.with_name(path.name + ".tmp")
    fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as handle:
        handle.write(text)
    os.replace(temporary, path)


def _group_append(path: Path, lines: list) -> None:
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
    with os.fdopen(fd, "a", encoding="utf-8") as handle:
        handle.write("\n".join(lines) + "\n")


def _group_lines(path: Path) -> list:
    """The rows of one of a group's files, as they came."""
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return []
    out = []
    for line in text.split("\n"):
        try:
            row = json.loads(line) if line else None
        except ValueError:
            continue                                 # (a line cut short: its message comes again with the next reading)
        if isinstance(row, dict):
            out.append(row)
    return out


def _whole(value) -> int:
    """A whole number as it came (the number, or its digits), or 0."""
    if isinstance(value, int) and not isinstance(value, bool):
        return value
    text = str(value or "")
    return int(text) if re.fullmatch(r"[0-9]{1,20}", text) else 0


def group_time(seq: int, said: int = 0) -> int:
    """When a message was sent (ms): X's number for it holds the moment. Else what the app said of it, or 0."""
    for at in ((seq >> 22) + 1288834974657, said):
        if 1577836800000 <= at <= int(time.time() * 1000) + 86400000:
            return at
    return 0


def _group_day(at: int) -> str:
    return time.strftime("%Y-%m-%d", time.gmtime(at // 1000))


def group_unpack(packed) -> dict:
    """What an app sent of a group (its rows compressed, in base64), within limits; ValueError when it is not that."""
    opener = zlib.decompressobj()
    try:
        plain = opener.decompress(base64.b64decode(str(packed or ""), validate=True), GROUP_OPEN_MAX)
        data = json.loads(plain.decode("utf-8")) if opener.eof else None
    except (zlib.error, RecursionError):
        data = None
    if not isinstance(data, dict):
        raise ValueError("not a group's messages")
    return data


# What may change in a group, as an app names it.
GROUP_CHANGES = {"new", "name", "about", "pic", "admin", "unadmin", "in", "out", "ask", "deny", "link", "unlink", "rules",
                 "timer", "untimer", "shots", "grok", "pin", "unpin", "closed", "other"}
# What «rules» says of who may do what in the group, by its number at X: 1 the admins only, 0 anyone in it. (Sending is how
# a group is closed and opened.)
GROUP_RULES = {"5": "إرسال الرسائل", "4": "إضافة الأعضاء", "1": "تعديل معلومات القروب", "2": "تغيير مدة الرسائل المؤقتة",
               "3": "منع تصوير الشاشة", "6": "بدء المكالمات"}
GROUP_MEDIA = {"image": "صورة", "gif": "صورة متحركة", "video": "فيديو", "audio": "تسجيل صوتي", "file": "ملف", "svg": "صورة"}


def group_words(value, limit: int) -> str:
    """Text as kept: no control or direction-override characters."""
    text = value.replace("\r\n", "\n").replace("\r", "\n") if isinstance(value, str) else ""
    return _CHAT_CONTROL.sub("", _CHAT_BIDI.sub("", text)).strip()[:limit]


def group_row(raw, edge: int) -> dict | None:
    """A row as an app sends it, checked: its number at X (s), its moment (at, ms), whose it is (u, a mark), and what it is
    (k): a message (m), an edit (e), a reaction (r), a deletion (d), a change in the group (c). None when it is not one,
    or is older than edge."""
    if not isinstance(raw, dict):
        return None
    mark = lambda value: str(value) if re.fullmatch(r"[0-9a-f]{16}", str(value or "")) else ""
    many = lambda value, most: value[:most] if isinstance(value, list) else []
    seq, kind = _whole(raw.get("s")), raw.get("k")
    if not 0 < seq < 1 << 63 or kind not in ("m", "e", "r", "d", "c"):
        return None
    row = {"s": seq, "at": group_time(seq, _whole(raw.get("at"))), "k": kind, "u": mark(raw.get("u"))}
    if row["at"] <= edge:
        return None
    if kind == "m":
        quoted = raw.get("q") if isinstance(raw.get("q"), dict) else {}
        kept = {"t": group_words(raw.get("t"), GROUP_TEXT_MAX), "f": group_words(raw.get("f"), GROUP_TEXT_MAX),
                "a": [str(one) for one in many(raw.get("a"), 20) if re.fullmatch(r"[a-z0-9]{1,12}", str(one))],
                "l": [one for one in (group_words(link, 300) for link in many(raw.get("l"), 20)) if one],
                "q": {"s": _whole(quoted.get("s")), "u": mark(quoted.get("u")), "t": group_words(quoted.get("t"), 300)} if quoted else None,
                "x": 1 if raw.get("x") else 0, "w": [one for one in many(raw.get("w"), 3) if one in ("link", "text", "media")]}
        row.update({key: value for key, value in kept.items() if value})
    elif kind == "e":
        row.update(r=_whole(raw.get("r")), t=group_words(raw.get("t"), GROUP_TEXT_MAX))
    elif kind == "r":
        row.update(r=_whole(raw.get("r")), m=group_words(raw.get("m"), 16), **({"x": 1} if raw.get("x") else {}))
        if not row["r"] or not row["m"]:
            return None
    elif kind == "d":
        row["d"] = [seq for seq in map(_whole, many(raw.get("d"), 500)) if seq]
        if not row["d"]:
            return None
    else:
        rules = raw.get("o") if isinstance(raw.get("o"), dict) else {}
        kept = {"c": raw.get("c") if raw.get("c") in GROUP_CHANGES else "other", "t": group_words(raw.get("t"), 1000),
                "p": [one for one in map(mark, many(raw.get("p"), 300)) if one], "g": [one for one in map(mark, many(raw.get("g"), 100)) if one],
                "n": _whole(raw.get("n")), "r": _whole(raw.get("r")), "v": group_words(raw.get("v"), 20),
                "o": {number: int(bool(rules[number])) for number in GROUP_RULES if number in rules}}
        row.update({key: value for key, value in kept.items() if value})
    return row


def _group_person(state: dict, mark: str) -> int:
    """(Under GROUPS_LOCK.) A member's number in the group, by its mark: the next one for a mark not seen before."""
    if not mark or (mark not in state["people"] and len(state["people"]) >= GROUP_PEOPLE_MAX):
        return 0
    return state["people"].setdefault(mark, [len(state["people"]) + 1, 0, 0])[0]


def _group_admins(state: dict, marks: list, seq: int, admin: bool, whole: bool = False) -> None:
    """(Under GROUPS_LOCK.) These are admins from this message on, or no longer; whole: they are all of its admins."""
    for mark in marks:
        if _group_person(state, mark) and seq >= state["people"][mark][2]:
            state["people"][mark][1:] = [int(admin), seq]
    if whole and marks:
        for mark, person in state["people"].items():
            if person[1] and mark not in marks and seq > person[2]:
                person[1:] = [0, seq]


def _group_put(state: dict, row: dict, gone: set) -> dict:
    """(Under GROUPS_LOCK.) A checked row as it is kept: each member by its number; without the words of a deleted message."""
    number = lambda mark: _group_person(state, mark)
    out = {**row, "u": number(row["u"])}
    if row["k"] == "m" and row.get("q"):
        out["q"] = {**row["q"], "u": number(row["q"]["u"])}
    elif row["k"] == "c":
        change, people, admins = row.get("c"), row.get("p") or [], row.get("g") or []
        if change in ("new", "in") and admins:
            _group_admins(state, admins, row["s"], True, whole=True)
        if change in ("admin", "unadmin"):
            _group_admins(state, people, row["s"], change == "admin")
        for key in ("p", "g"):
            if row.get(key):
                out[key] = [number(mark) for mark in row[key]]
        if change == "name" and row.get("t") and row["t"][:80] not in [name for _, name in state["names"][-1:]]:
            state["names"] = (state["names"] + [[row["at"] // 1000, row["t"][:80]]])[-20:]
    return _group_blank(out, gone)


def _group_blank(row: dict, gone: set) -> dict:
    """A row without the words of the messages that were deleted. Of such a message stays when it was, whose, and what
    kind of thing it held; and nothing of it in a reply to it, or in an edit of it."""
    if row["k"] == "m" and (row.get("x") or row["s"] in gone):
        words = str(row.get("t") or "") + " ".join(row.get("l") or [])
        had = [kind for kind, there in (("link", re.search(r"https?://|\bt\.co/|/status/", words)), ("text", row.get("t")), ("media", row.get("a"))) if there]
        return {**{key: row[key] for key in ("s", "at", "k", "u")}, "x": 1, "w": row.get("w") or had}
    if row["k"] == "m" and row.get("q") and row["q"].get("s") in gone:
        return {**row, "q": {**row["q"], "t": ""}}
    if row["k"] == "e" and row.get("r") in gone:
        return {**row, "t": ""}
    return row


def _group_drop_words(state: dict, folder: Path, seqs: set) -> None:
    """(Under GROUPS_LOCK.) These messages were deleted in the group: what they said goes from the files too (what answers
    or edits a message comes after it: from its day on)."""
    first = min((_group_day(group_time(seq)) for seq in seqs), default="9")
    for day in [day for day in sorted(state["days"]) if day >= first]:
        path = folder / f"{day}.jsonl"
        try:
            text = path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            continue
        if not any(str(seq) in text for seq in seqs):
            continue
        rows = _group_lines(path)
        bare = [_group_blank(row, seqs) for row in rows]
        if bare != rows:
            _group_write(path, "".join(json.dumps(row, ensure_ascii=False, separators=(",", ":")) + "\n" for row in bare))


def span_add(spans: list, low: int, high: int) -> list:
    """Stretches of numbers with one more, those that touch made one."""
    out = []
    for first, last in spans:
        if last + 1 < low or first > high + 1:
            out.append([first, last])
        else:
            low, high = min(first, low), max(last, high)
    return sorted(out + [[low, high]])


def group_have(gid: str, low: int, high: int) -> list:
    """Which of these messages of a group (from low to high) are kept already, for an app not to send them again."""
    with GROUPS_LOCK:
        state = _groups().get(gid)
        return [[max(first, low), min(last, high)] for first, last in (state["spans"] if state else []) if last >= low and first <= high]


def group_take(code_id: str, gid: str, given: dict) -> int:
    """What an app read of a group: its rows; «span», the stretch of messages they are all of; «run», the collecting they
    came with; the group's name, and its admins when the app knows them. What is kept already is not kept twice. How many
    of the rows are new."""
    now = int(time.time())
    raws = given.get("rows") if isinstance(given.get("rows"), list) else []
    rows = [row for row in (group_row(raw, (now - GROUP_KEEP) * 1000) for raw in raws[:GROUP_ROWS_MAX]) if row]
    days: dict[str, list] = {}
    for row in sorted(rows, key=lambda one: one["s"]):
        days.setdefault(_group_day(row["at"]), []).append(row)
    with GROUPS_LOCK:
        groups = _groups()
        if gid not in groups and len(groups) >= GROUPS_MAX:
            return 0
        state, folder, new = groups.setdefault(gid, _group_known({})), GROUPS_DIR / gid, 0
        for place in (GROUPS_DIR, folder):
            place.mkdir(mode=0o700, parents=True, exist_ok=True)
        deleted = [seq for row in rows if row["k"] == "d" for seq in row["d"]]
        gone = set(state["gone"]) | set(deleted)
        state["gone"] = sorted(gone)[-5000:]
        admins = [mark for mark in (given.get("admins") if isinstance(given.get("admins"), list) else [])[:100]
                  if re.fullmatch(r"[0-9a-f]{16}", str(mark))]
        for day, items in days.items():
            path = folder / f"{day}.jsonl"
            try:
                held = {int(seq) for seq in GROUP_SEQ.findall(path.read_text(encoding="utf-8"))}
            except (OSError, UnicodeDecodeError):
                held = set()
            lines, facts = [], list(state["days"].get(day) or [0, 0, 0, 0])
            for row in items:
                if row["s"] in held:
                    continue
                held.add(row["s"])
                lines.append(json.dumps(_group_put(state, row, gone), ensure_ascii=False, separators=(",", ":")))
                facts = [facts[0] + 1, facts[1] + (row["k"] == "m"), min(facts[2] or row["at"], row["at"]), max(facts[3], row["at"])]
            if lines:
                _group_append(path, lines)
                state["days"][day] = facts
                new += len(lines)
        _group_drop_words(state, folder, set(deleted))
        _group_admins(state, admins, 0, True)        # (as the app's list of groups had them: what the group itself said of them comes first)
        name = group_words(given.get("name"), 80).replace("\n", " ")
        if name and name not in [one for _, one in state["names"]]:
            state["names"] = (state["names"] + [[now, name]])[-20:]
        span = given.get("span") if isinstance(given.get("span"), list) and len(given["span"]) == 2 else [0, 0]
        low, high = _whole(span[0]), _whole(span[1])
        if 0 < low <= high and group_time(high) and group_time(high) - group_time(low) <= GROUP_KEEP * 1000 and len(raws) <= GROUP_ROWS_MAX:
            state["spans"] = span_add(state["spans"], low, high)
        run = given.get("run") if isinstance(given.get("run"), dict) else {}
        if re.fullmatch(r"[0-9a-f]{16}", str(run.get("id") or "")) and run["id"] not in state["runs"]:
            _group_append(folder / "runs.jsonl", [json.dumps({"at": now - min(_whole(run.get("ago")), GROUP_KEEP), "stop": str(_whole(run.get("stop")) or ""),
                                                              "tweets": _whole(run.get("tweets")), "found": bool(run.get("found"))})])
            state["runs"] = (state["runs"] + [run["id"]])[-200:]
        state["users"][code_id], state["at"] = now, now
        _group_write(folder / "group.json", json.dumps(state, ensure_ascii=False, separators=(",", ":")))
    groups_sweep()
    return new


def groups_sweep(now_too: bool = False) -> None:
    """Once an hour at most: the days older than GROUP_KEEP go, then the oldest while all of it is over GROUPS_SIZE_MAX."""
    global _groups_swept
    with GROUPS_LOCK:
        if not now_too and _groups_swept and time.monotonic() - _groups_swept < 3600:
            return
        _groups_swept = time.monotonic()
        edge = int(time.time()) - GROUP_KEEP
        files = []
        for gid, state in _groups().items():
            for day in state["days"]:
                try:
                    files.append((day, gid, (GROUPS_DIR / gid / f"{day}.jsonl").stat().st_size))
                except OSError:
                    files.append((day, gid, 0))
        total, changed = sum(size for _, _, size in files), set()
        for day, gid, size in sorted(files):
            if day >= _group_day(edge * 1000) and total <= GROUPS_SIZE_MAX:
                break
            (GROUPS_DIR / gid / f"{day}.jsonl").unlink(missing_ok=True)
            del _groups()[gid]["days"][day]
            total -= size
            changed.add(gid)
        for gid, state in list(_groups().items()):
            folder = GROUPS_DIR / gid
            if not state["days"] and state["at"] < edge:
                shutil.rmtree(folder, ignore_errors=True)
                del _groups()[gid]
                continue
            runs = _group_lines(folder / "runs.jsonl")
            kept = [run for run in runs if int(run.get("at") or 0) >= edge][-5000:]
            if len(kept) < len(runs):
                _group_write(folder / "runs.jsonl", "".join(json.dumps(run) + "\n" for run in kept))
            spans = [span for span in state["spans"] if group_time(span[1]) >= edge * 1000]
            if len(spans) < len(state["spans"]) or gid in changed:
                state["spans"] = spans
                _group_write(folder / "group.json", json.dumps(state, ensure_ascii=False, separators=(",", ":")))


def groups_sweeper() -> None:
    """In the background: the old days go on time, even when nothing comes any more."""
    while True:
        try:
            groups_sweep()
            botlog_sweep()
        except Exception as exc:
            print(f"رسائل القروبات: تعذّر حذف القديم ({exc})", flush=True)
        time.sleep(3600)


def groups_delete(gid: str = "") -> None:
    """What is kept of one group goes, or of all of them."""
    with GROUPS_LOCK:
        for one in [gid] if gid else list(_groups()):
            if one in _groups():
                shutil.rmtree(GROUPS_DIR / one, ignore_errors=True)
                del _groups()[one]


def group_name(gid: str, state: dict) -> str:
    return state["names"][-1][1] if state["names"] else f"قروب {gid[-6:]}"


def groups_rows() -> list[dict]:
    """Each group kept, for the panel: the latest written in first."""
    with GROUPS_LOCK:
        rows = [{"id": gid, "name": group_name(gid, state), "messages": sum(day[1] for day in state["days"].values()),
                 "first": min((day[2] for day in state["days"].values()), default=0), "last": max((day[3] for day in state["days"].values()), default=0),
                 "users": len(state["users"]), "at": state["at"]} for gid, state in _groups().items()]
    return sorted(rows, key=lambda row: -row["last"])


def counted(n: int, one: str, two: str, few: str, many: str) -> str:
    """A number with its noun, as Arabic counts."""
    return one if n == 1 else two if n == 2 else f"{n:,} {few if 3 <= n % 100 <= 10 else many}"


def groups_panel() -> dict:
    """The panel's card that opens the page: how much is kept, and since when nothing came."""
    rows, runs = groups_rows(), sum(row["runs"] for row in botlog_rows())
    return {"on": groups_on(), "groups": counted(len(rows), "قروب واحد", "قروبان", "قروبات", "قروبًا") if rows else "", "runs": botlog_counted(runs) if runs else "",
            "messages": counted(sum(row["messages"] for row in rows), "رسالة واحدة", "رسالتان", "رسائل", "رسالة"),
            "when": seen_text({"last_seen": max((row["at"] for row in rows), default=0)})}


GROUP_WEEK = ("الإثنين", "الثلاثاء", "الأربعاء", "الخميس", "الجمعة", "السبت", "الأحد")
GROUP_GUIDE = ("كل سطر يبدأ بوقته، وبعده «|» لرسالة، و«*» لما يحدث في القروب نفسه (دخول، خروج، صلاحيات، اسم…)، و«#» لتنفيذ من التطبيق "
               "(جمع تغريداته ثم العمل عليها)، و«~» لمدة لم تُقرأ رسائلها.\nالأعضاء بأرقام ثابتة في هذا القروب، و«مشرف» من عُرف أنه مشرف فيه.")


def group_text(gid: str, since: int, tz: int):
    """A group's record as text, from `since` (ms; 0: all of it), the oldest first, in the time of whoever reads it (tz:
    minutes east of UTC). Given as it is read, a day at a time."""
    with GROUPS_LOCK:
        state = _groups().get(gid)
        if state is None:
            return
        state = json.loads(json.dumps(state))        # (as it is at this moment)
    folder = GROUPS_DIR / gid
    admins = {person[0] for person in state["people"].values() if person[1]}
    local = lambda at: time.gmtime(at / 1000 + tz * 60)
    clock = lambda at: time.strftime("%H:%M:%S", local(at))
    date = lambda at: time.strftime("%Y-%m-%d", local(at))
    who = lambda number: ("مشرف " if number in admins else "عضو ") + str(number) if number else "غير معروف"
    names = lambda numbers: "، ".join(who(number) for number in numbers) or "غير معروف"
    theirs = lambda seq: (who(whose[seq]) + " " if whose.get(seq) else "") + f"({clock(group_time(seq))})"      # (a message, by whose and when)
    short = lambda text, most=80: (lambda one: one[:most] + ("…" if len(one) > most else ""))(" ".join(str(text or "").split()))
    days = [day for day in sorted(state["days"]) if not since or day >= _group_day(since)]

    def rows_of(day: str) -> list:
        return sorted((row for row in _group_lines(folder / f"{day}.jsonl") if row.get("s") and int(row.get("at") or 0) >= since),
                      key=lambda row: row["s"])

    # A first look: how much there is, and what later rows say of earlier messages (reactions, edits, deletions).
    messages, writers, first, last = 0, set(), 0, 0
    reacted: dict[int, set] = {}
    whose: dict[int, int] = {}
    for day in days:
        for row in rows_of(day):
            first, last = first or row["at"], max(last, row["at"])
            if row["k"] == "m":
                messages += 1
                writers.add(row.get("u"))
            elif row["k"] == "r":
                one = (row.get("u"), row.get("m"))
                (reacted.setdefault(row["r"], set()).discard if row.get("x") else reacted.setdefault(row["r"], set()).add)(one)
            else:
                whose.update({seq: 0 for seq in row.get("d") or [row.get("r")]})
    runs = sorted((run for run in _group_lines(folder / "runs.jsonl") if int(run.get("at") or 0) * 1000 >= since), key=lambda run: run["at"])
    zone = f"UTC{'+' if tz >= 0 else '-'}{abs(tz) // 60}" + (f":{abs(tz) % 60:02d}" if tz % 60 else "")
    yield f"قروب: {group_name(gid, state)}\n"
    if len(state["names"]) > 1:
        yield "أسماء سابقة: " + "، ".join(f"{name}" for _, name in state["names"][:-1]) + "\n"
    yield f"رقم القروب: {gid[-6:]}\n"
    if not first:
        yield "لا رسائل محفوظة في هذه المدة.\n"
        return
    yield (f"من {date(first)} {clock(first)} إلى {date(last)} {clock(last)} (التوقيت {zone})\n"
           f"الرسائل: {messages:,} · الأعضاء الذين كتبوا: {len(writers):,} · مرات التنفيذ: {len(runs):,}\n{GROUP_GUIDE}\n")

    # What is not a message of the group, by its time: the runs, and what no one read.
    marks = []
    for run in runs:
        start = f" بدءًا من https://x.com/i/web/status/{run['stop']}" + ("" if run.get("found") else " (لم يصل الجمع إليها)") if run.get("stop") else ""
        marks.append((int(run["at"]) * 1000, f"# تنفيذ من التطبيق: جُمعت {int(run.get('tweets') or 0)} تغريدة{start}"))
    for (_, end), (start, _) in zip(state["spans"], state["spans"][1:]):
        began, ended = group_time(end), group_time(start)
        if ended - began >= 60000 and ended > since:
            marks.append((max(began, since) + 1, f"~ من هنا إلى {date(ended)} {clock(ended)} لم تُقرأ الرسائل (لم يصل إليها جمع)"))
    marks.sort(key=lambda mark: -mark[0])            # (taken from its end)

    rules: dict = {}                                 # (what may be done in the group, as last said)
    shown = ""

    def dated(at: int) -> str:                       # (a day's heading, when it is a new day where the file is read)
        nonlocal shown
        if date(at) == shown:
            return ""
        shown = date(at)
        return f"\n===== {GROUP_WEEK[local(at).tm_wday]} {shown} =====\n"

    def allowed(now: dict) -> str:
        return " · ".join(f"{GROUP_RULES[number]}: {'للمشرفين فقط' if now[number] else 'للجميع'}" + (" (تغيّر)" if number in rules and rules[number] != now[number] else "")
                          for number in GROUP_RULES if number in now)

    def spoken(row: dict) -> str:
        parts = []
        if row.get("q"):
            parts.append(f"(رد على {who(row['q'].get('u'))}" + (f": «{short(row['q']['t'])}»" if row["q"].get("t") else "") + ")")
        if row.get("x"):
            kinds = "، ".join({"link": "رابط", "text": "نص", "media": "صورة أو ملف"}.get(kind, "") for kind in row.get("w") or [])
            parts.append("(رسالة محذوفة" + (f": كان فيها {kinds}" if kinds else "") + ")")
        if row.get("t"):
            parts.append(row["t"])
        if row.get("f"):
            parts.append("(رسالة محوّلة) " + row["f"])
        kinds = [GROUP_MEDIA.get(kind, "مرفق") for kind in row.get("a") or []]
        parts += [f"[{kind}{f' ×{kinds.count(kind)}' if kinds.count(kind) > 1 else ''}]" for kind in dict.fromkeys(kinds)]
        parts += row.get("l") or []
        return " ".join(parts) or "(رسالة فارغة)"

    def happened(row: dict) -> str:
        change, by, people, text = row.get("c"), who(row.get("u")), row.get("p") or [], short(row.get("t"), 300)
        alone = people == [row.get("u")]
        now = f" (الأعضاء الآن {row['n']})" if row.get("n") else ""
        which = f"رسالة {theirs(row['r'])}" if row.get("r") else "رسالة"
        said = {"new": f"أُنشئ القروب، أنشأه {by}" + (f"، باسم «{text}»" if text else "") + now,
                "name": f"{by} غيّر اسم القروب" + (f" إلى «{text}»" if text else ""),
                "about": f"{by} غيّر وصف القروب" + (f" إلى «{text}»" if text else ""),
                "pic": f"{by} غيّر صورة القروب", "admin": f"{by} جعل {names(people)} من المشرفين",
                "unadmin": f"{by} أزال الإشراف عن {names(people)}",
                "in": (f"انضم {by}" if alone else f"{by} أضاف {names(people)}") + now,
                "out": f"غادر {by}" if alone else f"{by} أخرج {names(people)}",
                "ask": f"{names(people) if people else by} طلب الانضمام", "deny": f"{by} رفض انضمام {names(people)}",
                "link": f"{by} فتح رابط الدعوة", "unlink": f"{by} أغلق رابط الدعوة",
                "rules": f"{by} غيّر صلاحيات القروب", "timer": f"{by} جعل الرسائل تُحذف وحدها بعد {text}", "untimer": f"{by} أوقف حذف الرسائل وحدها",
                "shots": f"{by} غيّر إعداد تصوير الشاشة ({text})", "grok": f"{by} غيّر إعداد Grok في القروب ({text})",
                "pin": f"{by} ثبّت {which}", "unpin": f"{by} ألغى تثبيت {which}", "closed": f"حُذف حساب {names(people)}"}.get(change)
        return said or f"حدث غير معروف في القروب ({row.get('v') or '؟'})، من {by}" + (f": {text}" if text else "")

    for day in days:
        out = []
        for row in rows_of(day):
            at = row["at"]
            while marks and marks[-1][0] <= at:
                moment, text = marks.pop()
                out.append(dated(moment) + f"{clock(moment)} {text}\n")
            if row["k"] == "r":
                continue                             # (shown under its message)
            line = f"{dated(at)}{clock(at)} "
            if row["k"] == "m":
                if row["s"] in whose:
                    whose[row["s"]] = row.get("u") or 0
                line += f"| {who(row.get('u'))} | " + spoken(row).replace("\n", "\n         ")
                count: dict = {}
                for _, emoji in reacted.pop(row["s"], ()):
                    count[emoji] = count.get(emoji, 0) + 1
                if count:
                    line += "\n         تفاعل: " + " · ".join(f"{emoji} {n}" for emoji, n in sorted(count.items(), key=lambda one: -one[1]))
            elif row["k"] == "e":
                line += f"* {who(row.get('u'))} عدّل رسالته ({clock(group_time(row['r']))})" + (": " + row["t"].replace("\n", "\n         ") if row.get("t") else "")
            elif row["k"] == "d":
                line += f"* {who(row.get('u'))} حذف {len(row['d'])} رسالة: " + "، ".join(theirs(seq) for seq in row["d"][:20]) + ("…" if len(row["d"]) > 20 else "")
            else:
                line += "* " + happened(row)
                now = row.get("o") or {}
                if now and now != rules:
                    line += (": " if row.get("c") == "rules" else ". الصلاحيات الآن: ") + allowed(now)
                    rules = now
            out.append(line + "\n")
        yield "".join(out)
    yield "".join(dated(moment) + f"{clock(moment)} {text}\n" for moment, text in reversed(marks))


# ----------------------------------------------------------------------------- «سجل عمل البوت»
# What the bot did in the users' apps, kept beside the groups' messages and under the same switch, from the users who agreed
# to it: a text file that tells whether it worked as it should. An app writes the lines ready to be read (BotLog in the
# script), with no name, account, PIN or key in them; here they are only kept, and given in the time of whoever reads
# them (⟨ms⟩ in a line is a moment). In the file a user is a number («مستخدم 3»): the name the owner gave is on the
# panel's page alone.
# In data/bot-log/: users.json (each user's number), and <user>/<run>.jsonl: a line for each piece that came, {"n": its
# number, "at", "to": the moments of its first and last lines (ms), "end": 1 when the run ended with it, "z": the piece
# itself, compressed}. After GROUP_KEEP, or when all of it passes BOTLOG_SIZE_MAX, the oldest runs go.
BOTLOG_DIR = DATA_DIR / "bot-log"
BOTLOG_USERS = BOTLOG_DIR / "users.json"
BOTLOG_SIZE_MAX = 60 * 1024 * 1024
BOTLOG_SENT_MAX = 1024 * 1024                  # one piece, as it comes
BOTLOG_ROWS_MAX = 2000
BOTLOG_LINE_MAX = 1200
BOTLOG_PIECES_MAX = 2000                       # of one run
BOTLOG_SENDS_PER_HOUR = 600                    # of one user (what waited on a phone for days comes at once)
BOTLOG_RUN = re.compile(r"[0-9]{10}-[0-9a-f]{8}")
BOTLOG_AT = re.compile(r"⟨([0-9]{13})⟩")
BOTLOG_LOCK = threading.Lock()                 # (never held together with LOCK)
_botlog_held: dict | None = None
_botlog_sends: dict[str, list] = {}


def _botlog_user(code_id) -> str:
    return re.sub(r"[^0-9A-Za-z_-]", "", str(code_id or ""))[:64]


def _botlog_seen(user: str, run: str, piece: dict, size: int) -> None:
    state = _botlog_held.setdefault(user, {}).setdefault(run, {"n": set(), "at": 0, "to": 0, "end": False, "size": 0})
    at, to = _whole(piece.get("at")), _whole(piece.get("to"))
    state["n"].add(_whole(piece.get("n")))
    state.update(at=min(state["at"] or at, at or state["at"]), to=max(state["to"], to), end=state["end"] or bool(piece.get("end")), size=size)


def _botlog() -> dict:
    """(Under BOTLOG_LOCK.) What is kept: {user: {run: {"n": the numbers of its pieces, "at", "to", "end", "size"}}}."""
    global _botlog_held
    if _botlog_held is None:
        _botlog_held = {}
        for path in sorted(BOTLOG_DIR.glob("*/*.jsonl")) if BOTLOG_DIR.is_dir() else []:
            if BOTLOG_RUN.fullmatch(path.stem):
                for piece in _group_lines(path):
                    _botlog_seen(path.parent.name, path.stem, piece, path.stat().st_size)
    return _botlog_held


def _botlog_numbers() -> dict:
    """(Under BOTLOG_LOCK.) {user: number}. A number is one user's for good."""
    given = (read_private_json(BOTLOG_USERS) or {}).get("users")
    return {str(user): _whole(number) for user, number in given.items()} if isinstance(given, dict) else {}


def botlog_take(code_id: str, run: str, number: int, given: dict) -> None:
    """A piece of a run's log, as its app sent it. One that came before is not kept twice."""
    rows = []
    for row in (given["rows"] if isinstance(given.get("rows"), list) else [])[:BOTLOG_ROWS_MAX]:
        if isinstance(row, list) and len(row) == 3 and 1577836800000 <= _whole(row[0]) < 4102444800000:
            where = str(row[1])
            rows.append([_whole(row[0]), where if re.fullmatch(r"[0-9 ]{6,450}", where) else "", " ".join(str(row[2]).split())[:BOTLOG_LINE_MAX]])
    head = [" ".join(str(line).split())[:BOTLOG_LINE_MAX] for line in given["head"][:100]] if isinstance(given.get("head"), list) else []
    end = bool(given.get("end"))
    if not (rows or end):
        return
    user, begun = _botlog_user(code_id), int(run[:10]) * 1000
    piece = {"n": number, "at": min((row[0] for row in rows), default=begun), "to": max((row[0] for row in rows), default=begun), **({"end": 1} if end else {}),
             "z": base64.b64encode(zlib.compress(json.dumps({**({"head": head} if head else {}), "rows": rows}, ensure_ascii=False, separators=(",", ":")).encode("utf-8"), 9)).decode("ascii")}
    with BOTLOG_LOCK:
        kept = _botlog().get(user, {}).get(run)
        if kept and (number in kept["n"] or len(kept["n"]) >= BOTLOG_PIECES_MAX):
            return
        for place in (BOTLOG_DIR, BOTLOG_DIR / user):
            place.mkdir(mode=0o700, parents=True, exist_ok=True)
        numbers = _botlog_numbers()
        if user not in numbers:
            numbers[user] = max(numbers.values(), default=0) + 1
            write_private_json(BOTLOG_USERS, {"version": 1, "users": numbers})
        path = BOTLOG_DIR / user / f"{run}.jsonl"
        _group_append(path, [json.dumps(piece, separators=(",", ":"))])
        _botlog_seen(user, run, piece, path.stat().st_size)


def botlog_sweep() -> None:
    """The runs older than GROUP_KEEP go, then the oldest while all of it is over BOTLOG_SIZE_MAX."""
    with BOTLOG_LOCK:
        runs = sorted((state["to"], user, run, state["size"]) for user, kept in _botlog().items() for run, state in kept.items())
        total, edge = sum(size for _, _, _, size in runs), (int(time.time()) - GROUP_KEEP) * 1000
        for to, user, run, size in runs:
            if to >= edge and total <= BOTLOG_SIZE_MAX:
                break
            (BOTLOG_DIR / user / f"{run}.jsonl").unlink(missing_ok=True)
            del _botlog()[user][run]
            total -= size
        for user in [user for user, kept in _botlog().items() if not kept]:
            shutil.rmtree(BOTLOG_DIR / user, ignore_errors=True)
            del _botlog()[user]


def botlog_delete(user: str = "") -> None:
    """What is kept of one user's bot goes, or of all of them. (Their numbers stay.)"""
    with BOTLOG_LOCK:
        for one in [user] if user else list(_botlog()):
            if one in _botlog():
                shutil.rmtree(BOTLOG_DIR / one, ignore_errors=True)
                del _botlog()[one]


def botlog_rows() -> list[dict]:
    """Each user whose bot's log is kept, for the panel: the latest one first."""
    with BOTLOG_LOCK:
        numbers = _botlog_numbers()
        rows = [{"id": user, "number": numbers.get(user, 0), "runs": len(kept), "at": min(state["at"] for state in kept.values()), "to": max(state["to"] for state in kept.values())}
                for user, kept in _botlog().items() if kept]
    return sorted(rows, key=lambda row: -row["to"])


def botlog_counted(runs: int) -> str:
    return counted(runs, "تشغيل واحد", "تشغيلان", "تشغيلات", "تشغيلًا")


BOTLOG_GUIDE = ("كل سطر يبدأ بوقته، وبعده بين قوسين رقم القروب (آخر ستة أرقام منه، وهو مكتوب في أول ملف رسائله أيضًا).\n"
                "العلامات: «»» ما ظهر للمستخدم، و«·» ما فعله المحرك أو ردّ به X، و«··» خطوات تغريدة فشلت أو طالت، وما بلا علامة وصف لما يجري. وفي التغريدات: ✓ نُفّذ، ✗ فشل، – لم يلزم.\n"
                "لا أسماء هنا ولا حسابات: المستخدم برقمه في لوحة التحكم، والحساب بعلامة ثابتة له.")


def botlog_text(user: str, since: int, tz: int):
    """The bot's log as text (user: one's; "": every one's), from `since` (ms; 0: all of it): run by run, the oldest first, in the
    time of whoever reads it (tz: minutes east of UTC). Given as it is read, a run at a time."""
    with BOTLOG_LOCK:
        numbers = _botlog_numbers()
        runs = sorted((numbers.get(one, 0), state["at"], one, run, state["to"], state["end"]) for one, kept in _botlog().items() if user in ("", one)
                      for run, state in kept.items() if state["to"] >= since)
    local = lambda at: time.gmtime(at / 1000 + tz * 60)
    clock = lambda at: time.strftime("%H:%M:%S", local(at))
    date = lambda at: time.strftime("%Y-%m-%d", local(at))
    span = lambda ms: f"{ms // 3600000}:{ms // 60000 % 60:02d}:{ms // 1000 % 60:02d}"
    zone = f"UTC{'+' if tz >= 0 else '-'}{abs(tz) // 60}" + (f":{abs(tz) % 60:02d}" if tz % 60 else "")
    yield f"سجل عمل البوت (التوقيت {zone})\n" + (f"مرات التشغيل: {len(runs):,}\n{BOTLOG_GUIDE}\n" if runs else "لا سجل محفوظ في هذه المدة.\n")
    for number, at, one, run, to, end in runs:
        pieces = {}
        for piece in _group_lines(BOTLOG_DIR / one / f"{run}.jsonl"):
            pieces.setdefault(_whole(piece.get("n")), piece)
        head, body, shown, before = [], [], "", 0
        for place in sorted(pieces):
            try:
                given = group_unpack(pieces[place].get("z"))
            except ValueError:
                continue
            head = given.get("head") or head
            rows = [row for row in given.get("rows") or [] if row[0] >= since]
            if place != before + 1 and rows:
                body.append("~ هنا جزء من السجل لم يصل\n")
            before = place
            for moment, where, words in rows:
                if date(moment) != shown:
                    shown = date(moment)
                    body.append(f"\n===== {GROUP_WEEK[local(moment).tm_wday]} {shown} =====\n")
                words = BOTLOG_AT.sub(lambda found: ("" if date(int(found[1])) == shown else date(int(found[1])) + " ") + clock(int(found[1])), words)
                body.append(f"{clock(moment)} " + (f"[{where}] " if where else "") + words + "\n")
        yield (f"\n\n{'═' * 60}\nمستخدم {number} · تشغيل من {date(at)} {clock(at)} إلى " + ("" if date(at) == date(to) else date(to) + " ") + f"{clock(to)} (المدة {span(max(0, to - at))})\n"
               + "".join(line + "\n" for line in head)
               + ("" if end else "لم يصل آخر هذا التشغيل: البوت ما زال يعمل، أو أُغلق التطبيق (أو الهاتف) قبل أن ينتهي.\n") + "".join(body))


# ----------------------------------------------------------------------------- writing one reply (ported from the app)
REPLY_MAX_CHARS = 100
REPLY_TWEET_TEXT = 1200
DEFAULT_REPLY_VOICE = "male"
REPLY_VOICES = {
    "male": "You write as a man: when you speak of yourself, use masculine forms (in Arabic: مبسوط، متأكد).",
    "female": "You write as a woman: when you speak of yourself, use feminine forms (in Arabic: مبسوطة، متأكدة).",
    "neutral": "The reply must suit a man or a woman: never use words that show the writer's gender "
               "(in Arabic, no forms like مبسوط or مبسوطة, متأكد or متأكدة).",
}
VOICE_BY_NUMBER = {0: "male", 1: "female", 2: "neutral"}
REPLY_ANGLES = (
    "a frank remark on its point, the way people talk among friends",
    "you disagree with one point in it, and say why",
    "a detail in it that most people will miss",
    "a light, dry joke about the situation",
    "you doubt one part of it, and say what does not add up",
    "a comparison with something from everyday life",
    "what it will lead to, or what comes next",
    "a short question about one point in it",
)
REPLY_LENGTHS = ((6, 10), (8, 13), (10, 16))
REPLY_MANNERS = (
    "short and direct, no emojis",
    "calm and down-to-earth",
    "sarcastic and witty",
    "blunt and critical, but not rude",
    "easygoing; now and then one emoji at the end",
    "curious; sometimes ends with a short question",
    "matter-of-fact; sticks to what the tweet says",
    "playful, with everyday slang",
)
import random  # noqa: E402  (kept near the reply code it serves)

ARABIC_DIACRITICS = re.compile(r"[\u064b-\u0652\u0656-\u0670\u065f]")   # tashkeel marks
HANGING_WORDS = {"و", "او", "أو", "بس", "لكن", "لان", "لأن", "عشان", "اللي", "الي", "في", "من", "على", "عن", "مع", "الى",
                 "إلى", "يعني", "ثم", "حتى", "اذا", "إذا", "لو", "ما", "لا", "كان", "and", "or", "but", "the", "to", "of",
                 "in", "a", "an", "with", "for", "that", "ve", "ama", "ile", "için", "bir", "de", "da"}


def clean_comment(raw: str) -> str:
    text = re.sub(r"\s+", " ", raw or "").strip()
    text = text.replace("**", "")
    text = re.sub(r"^(?:reply|comment|التعليق|الرد|الدعاء)\s*[:\uff1a\-]\s*", "", text, flags=re.I)
    text = re.sub(r"^[\w\u0600-\u06ff]{2,24}\s*[:\uff1a]\s*", "", text)
    text = text.strip("\"'«»“” ")
    if len(text) > 280:
        cut = text[:280]
        end = max(cut.rfind("؟"), cut.rfind("?"), cut.rfind("!"), cut.rfind("."), cut.rfind("…"))
        text = cut[: end + 1] if end >= 40 else cut.rsplit(" ", 1)[0]
    return text.strip()


def polish_comment(text: str) -> str:
    text = ARABIC_DIACRITICS.sub("", text or "")
    text = re.sub(r"(?<=\d),(?=\d{3})", "", text)
    text = re.sub(r"\s*[،,؛;]\s*", " ", text)
    return re.sub(r"\s+", " ", text).strip()


def fit_comment(text: str, limit: int = REPLY_MAX_CHARS) -> str:
    words = text.split()
    while words and len(" ".join(words)) > limit:
        words.pop()
    while words and words[-1].lower() in HANGING_WORDS:
        words.pop()
    return " ".join(words)


def comment_is_complete(text: str) -> bool:
    text = re.sub(r"[\s\u200d\ufe0f\u2600-\u27bf\U0001f000-\U0001faff]+$", "", text or "")
    words = [word for word in text.split() if word]
    if len(words) < (6 if reply_settings()["max_chars"] >= 90 else 4):
        return False
    if re.search(r"[،,؛;:\uff1a\-\u2013\u2014/\\*]$", text.strip()):
        return False
    last = re.sub(r"[.!?؟…\"'«»“”]+$", "", words[-1])
    return len(last) > 2


# «برومبت التعليقات» in the panel: what the model is told for each reply. text is the instructions, where {angle},
# {manner}, {words}, {max_chars} and {voice} are put in for each reply; angles: one drawn for each reply; manners: one
# for each account (always the same one); max_chars: the longest a reply may be. A field left empty (or nothing saved)
# is the built-in one. Users' comments are written here, so a change applies from the next comment, with no update.
PROMPT_PATH = DATA_DIR / "prompt.json"
PROMPT_TEXT_MAX = 8000
PROMPT_LIST_MAX = 40
PROMPT_LINE_MAX = 300
REPLY_CHARS_RANGE = (60, 280)
PROMPT_MARKS = ("{angle}", "{manner}", "{words}", "{max_chars}", "{voice}")
DEFAULT_PROMPT_TEXT = (
    "Write one public reply to this tweet, as an ordinary person scrolling X who comments on what it says. "
    "Read the whole tweet first and answer what it really says (its point, and its ending when it tells a story); "
    "do not guess beyond it.\n"
    "Not personal: the reply is about the tweet's topic, not about you. No stories or experiences of yours, "
    "nothing that happened to you, your family or your friends, and nothing about your own life (nothing like: "
    "صار معي، جربت، شفت بنفسي، أخوي، عندنا في البيت، أتذكر لما، لو كنت مكانه).\n"
    "Speak about its topic, not to please its author: do not compliment, thank or flatter the author, do not "
    "praise the tweet (nothing like: well said, you're right, great post, صدقت، كفو، أبدعت، كلامك ذهب), and do "
    "not just agree. Honest, never rude: no insults, and do not mock the author.\n"
    "This time: {angle}. Your manner (always the same): {manner}.\n"
    "If the tweet is a prayer (دعاء), about religion, a death, an illness or other sad news, leave the angle and "
    "the manner: reply sincerely and respectfully, with no joke and no disagreement.\n"
    "At most {max_chars} characters, spaces included (about {words} words). Finish the sentence. "
    "Never stop mid-word or mid-phrase.\n"
    "Write in the tweet's own language. An Arabic tweet gets everyday spoken Saudi Arabic (عامية سعودية بيضاء), "
    "the way people really type on X, never formal Arabic (فصحى): no words like الأولى، ينبغي، لا تثبت، ما زال، "
    "إذ، لذا، حيث، كما أن. A tweet in another language (English, Turkish…) gets its reply in that language.\n"
    "Plain letters only: no diacritics (no تشكيل: no fatha, damma, kasra, tanween, shadda or sukun), and no "
    "commas (، or ,).\n"
    "{voice}\n"
    "Sound like a real person, specific and casual, not a teacher, a preacher, a brand or an assistant: no "
    "advice or lessons to the author or to people (nothing like: الأولى أن، يجب، الأفضل أن، تذكّر، نصيحتي), no "
    "general wisdom or sayings, no neat conclusion; just make your point about the topic itself.\n"
    "The image is only a screenshot to read the tweet: never mention it, the picture, the post or the tweet "
    "(no الصورة، المنشور، التغريدة); react to what is in them.\n"
    "Do not open with filler (like صراحة، فعلاً، والله) or by repeating the tweet.\n"
    "No hashtags, no links, no quotes, no labels, no introduction. Return only the finished reply."
)
_prompt_trial = threading.local()           # («جرّب»: the settings typed in the panel, not saved yet)


def prompt_lines(raw) -> list:
    """A list typed one per line (or saved as a list): the lines with something in them."""
    rows = raw if isinstance(raw, list) else str(raw or "").splitlines()
    return [re.sub(r"\s+", " ", str(row)).strip() for row in rows if str(row).strip()]


def prompt_settings(data: dict) -> dict:
    """What a reply is written with: each saved field when it is usable, else the built-in one."""
    text = str(data.get("text") or "").strip()
    angles = prompt_lines(data.get("angles"))
    manners = prompt_lines(data.get("manners"))
    try:
        max_chars = int(data.get("max_chars") or 0)
    except (TypeError, ValueError):
        max_chars = 0
    if not REPLY_CHARS_RANGE[0] <= max_chars <= REPLY_CHARS_RANGE[1]:
        max_chars = REPLY_MAX_CHARS
    out = {"text": text or DEFAULT_PROMPT_TEXT, "angles": angles or list(REPLY_ANGLES),
           "manners": manners or list(REPLY_MANNERS), "max_chars": max_chars}
    out["custom"] = (out["text"] != DEFAULT_PROMPT_TEXT or out["angles"] != list(REPLY_ANGLES)
                     or out["manners"] != list(REPLY_MANNERS) or max_chars != REPLY_MAX_CHARS)
    out["angles_text"], out["manners_text"] = "\n".join(out["angles"]), "\n".join(out["manners"])
    return out


def load_prompt() -> dict:
    return prompt_settings(read_private_json(PROMPT_PATH) or {})


def prompt_from_form(form) -> tuple[dict, str]:
    """(what to save, why not) from the panel's prompt form. Whatever equals the built-in one is saved empty, so the
    built-in one (as later versions improve it) is what it stays on."""
    text = str(form.get("text") or "").replace("\r\n", "\n").strip()
    if len(text) > PROMPT_TEXT_MAX:
        return {}, f"التعليمات أطول من {PROMPT_TEXT_MAX} حرف. اختصرها."
    lists = {}
    for key, name in (("angles", "زوايا الرد"), ("manners", "أساليب الحسابات")):
        rows = prompt_lines(form.get(key))
        if len(rows) > PROMPT_LIST_MAX:
            return {}, f"{name}: {PROMPT_LIST_MAX} سطرًا على الأكثر."
        if any(len(row) > PROMPT_LINE_MAX for row in rows):
            return {}, f"{name}: كل سطر {PROMPT_LINE_MAX} حرف على الأكثر."
        lists[key] = rows
    raw = str(form.get("max_chars") or "").strip().translate(str.maketrans("٠١٢٣٤٥٦٧٨٩", "0123456789"))
    if raw and not raw.isdigit():
        return {}, "اكتب أقصى طول للتعليق رقمًا، مثل 100."
    max_chars = int(raw) if raw else REPLY_MAX_CHARS
    if not REPLY_CHARS_RANGE[0] <= max_chars <= REPLY_CHARS_RANGE[1]:
        return {}, f"أقصى طول للتعليق من {REPLY_CHARS_RANGE[0]} إلى {REPLY_CHARS_RANGE[1]} حرفًا."
    return {"text": "" if text == DEFAULT_PROMPT_TEXT else text,
            "angles": [] if lists["angles"] == list(REPLY_ANGLES) else lists["angles"],
            "manners": [] if lists["manners"] == list(REPLY_MANNERS) else lists["manners"],
            "max_chars": 0 if max_chars == REPLY_MAX_CHARS else max_chars}, ""


# «جرّب» with a tweet's link: the tweet is read from FxTwitter, as the app reads it before writing a comment: its text,
# the post it quotes, and its picture only when its own text is too short to say what it is about.
FX_STATUS_URL = "https://api.fxtwitter.com/status/{}"
TWEET_LINK = re.compile(r"^(?:https?://)?(?:www\.|mobile\.)?(?:x|twitter|fxtwitter|vxtwitter|fixupx)\.com/"
                        r"(?:[A-Za-z0-9_]{1,15}|i(?:/web)?)/status(?:es)?/(\d{5,25})(?:[/?#]\S*)?$", re.I)
TWEET_PICTURE = re.compile(r"https://pbs\.twimg\.com/[A-Za-z0-9_./-]{1,200}(?:\?[A-Za-z0-9_=&.-]{1,80})?")
COMMENT_PICTURE_LETTERS = 60
COMMENT_PICTURE_MAX_BYTES = 3_000_000


def fetch_tweet(status_id: str) -> tuple[dict, str]:
    """(FxTwitter's tweet, why not)."""
    asking = urllib.request.Request(FX_STATUS_URL.format(status_id), headers={
        "User-Agent": "x-group-tool/1.0", "Accept": "application/json"})
    try:
        with urllib.request.urlopen(asking, timeout=20) as response:
            data = json.loads(response.read(4 * 1024 * 1024).decode("utf-8"))
    except urllib.error.HTTPError as exc:
        if exc.code in (401, 404, 410):
            return {}, "التغريدة غير موجودة: محذوفة أو من حساب خاص."
        if exc.code in (403, 429, 503):
            return {}, "خدمة قراءة التغريدات لا تجيب الآن. أعد المحاولة بعد قليل، أو الصق نص التغريدة."
        return {}, f"تعذّر جلب التغريدة (HTTP {exc.code}). الصق نصها بدلًا من الرابط."
    except Exception:
        return {}, "تعذّر الاتصال بخدمة قراءة التغريدات. الصق نص التغريدة بدلًا من الرابط."
    tweet = data.get("tweet") if isinstance(data, dict) else None
    if not isinstance(tweet, dict):
        return {}, "التغريدة غير موجودة: محذوفة أو من حساب خاص."
    return tweet, ""


def tweet_material(tweet: dict) -> tuple[str, str]:
    """(the text a reply is written from, the address of the picture to send with it or "") — as the app makes them."""
    body = re.sub(r"[ \t\u00a0]+", " ", str(tweet.get("text") or "")[:2000]).strip()
    quoted = tweet.get("quote") if isinstance(tweet.get("quote"), dict) else {}
    lines = [body] if body else []
    quote_body = re.sub(r"\s+", " ", str(quoted.get("text") or "")[:1000]).strip()
    if quote_body:
        author = quoted.get("author") if isinstance(quoted.get("author"), dict) else {}
        by = str(author.get("screen_name") or "")
        by = by if re.fullmatch(r"[A-Za-z0-9_]{1,30}", by) else ""
        lines.append(f"[The post it quotes{' (by @' + by + ')' if by else ''}: {quote_body[:600]}]")
    picture = ""
    if len(re.sub(r"[\W_]+", "", re.sub(r"https?://\S+", "", body))) < COMMENT_PICTURE_LETTERS:
        for source in (tweet, quoted):
            media = source.get("media") if isinstance(source.get("media"), dict) else {}
            for item in media.get("all") or []:
                if not isinstance(item, dict):
                    continue
                address = item.get("url") if item.get("type") == "photo" else (
                    item.get("thumbnail_url") if item.get("type") in ("video", "gif") else "")
                if isinstance(address, str) and TWEET_PICTURE.fullmatch(address):
                    picture = address
                    break
            if picture:
                break
    if picture:
        lines.append("[The picture sent with it is the tweet's own picture]")
    return "\n".join(lines).strip(), picture


def tweet_picture(address: str) -> bytes | None:
    """A tweet's picture, small (X's picture server only, as JPEG); None when it cannot be had."""
    if not address or not TWEET_PICTURE.fullmatch(address):
        return None
    base = address.split("?", 1)[0]
    stem = re.sub(r"\.(?:jpe?g|png|webp|gif)$", "", base, flags=re.I)
    for url in (stem + "?format=jpg&name=small", base):
        try:
            asking = urllib.request.Request(url, headers={"User-Agent": "x-group-tool/1.0", "Accept": "image/jpeg"})
            with urllib.request.urlopen(asking, timeout=12) as response:
                data = response.read(COMMENT_PICTURE_MAX_BYTES + 1)
        except Exception:
            continue
        if len(data) <= COMMENT_PICTURE_MAX_BYTES and data[:3] == b"\xff\xd8\xff":
            return data
    return None


def reply_settings() -> dict:
    return getattr(_prompt_trial, "settings", None) or load_prompt()


def reply_prompt(voice: str, manner_number: int, before: list) -> str:
    settings = reply_settings()
    low, high = random.choice(REPLY_LENGTHS)               # (for 100 characters: as many more or fewer words)
    scale = settings["max_chars"] / 100
    low, high = max(3, round(low * scale)), max(4, round(high * scale))
    manners = settings["manners"]
    fill = {"{angle}": random.choice(settings["angles"]), "{manner}": manners[int(manner_number) % len(manners)],
            "{words}": f"{low} to {high}", "{max_chars}": str(settings["max_chars"]),
            "{voice}": REPLY_VOICES.get(voice, REPLY_VOICES[DEFAULT_REPLY_VOICE])}
    prompt = settings["text"]
    for mark, value in fill.items():
        prompt = prompt.replace(mark, value)
    before = [str(text) for text in (before or []) if str(text).strip()][:12]
    if before:
        prompt += ("\n\nReplies already written (to this tweet, or your own recent ones). Yours must say something "
                   "else, in another way (another opening, another shape, other words):\n"
                   + "\n".join("- " + text for text in before))
    return prompt


def gemini_thinking_config(model: str) -> dict | None:
    if re.search(r"2\.5", model):
        return {"thinkingBudget": 0}
    if re.search(r"gemini-3|3\.\d", model):
        return {"thinkingLevel": "low"}
    return None


def gemini_is_busy(status: int, detail: str) -> bool:
    if status in (429, 500, 502, 503, 504):
        return True
    return bool(re.search(r"high demand|try again later|unavailable|overloaded|resource exhausted|rate limit|quota",
                          detail or "", re.I))


def gemini_comment(api_key: str, model: str, image: bytes | None, tweet_text: str, voice: str, manner: int, before: list) -> str:
    prompt = reply_prompt(voice, manner, before)
    if image:
        prompt = "Look at the tweet in the image. " + prompt
    if tweet_text:
        prompt += "\n\nTweet text:\n" + tweet_text[:REPLY_TWEET_TEXT]
    parts: list[dict] = [{"text": prompt}]
    if image:
        parts.append({"inlineData": {"mimeType": "image/jpeg", "data": base64.b64encode(image).decode("ascii")}})
    attempts = [(gemini_thinking_config(model), 2048), (None, 4096)]
    busy_waits = (5, 12, 20, 30)
    best, saw_busy = "", False
    for thinking, max_tokens in attempts:
        config: dict = {"temperature": 1.0, "maxOutputTokens": max_tokens}
        if thinking:
            config["thinkingConfig"] = thinking
        body = {"contents": [{"parts": parts}], "generationConfig": config}
        payload, thinking_rejected = None, False
        for try_index in range(len(busy_waits) + 1):
            req = urllib.request.Request(
                "https://generativelanguage.googleapis.com/v1beta/models/" + quote(model, safe="") + ":generateContent",
                data=json.dumps(body).encode("utf-8"),
                headers={"Content-Type": "application/json", "x-goog-api-key": api_key}, method="POST")
            try:
                with urllib.request.urlopen(req, timeout=45) as response:
                    payload = json.loads(response.read().decode("utf-8"))
                break
            except urllib.error.HTTPError as exc:
                detail = ""
                try:
                    parsed = json.loads(exc.read().decode("utf-8", "replace")[:800])
                    detail = str(((parsed.get("error") or {}).get("message") or ""))[:160]
                except Exception:
                    detail = ""
                if api_key and api_key in detail:
                    detail = ""
                if thinking and re.search(r"thinking", detail, re.I):
                    thinking_rejected = True
                    break
                if exc.code in (401, 403):
                    raise RuntimeError("مفتاح Gemini غير صالح أو بلا صلاحية. حاول لاحقًا.") from None
                if gemini_is_busy(getattr(exc, "code", 0) or 0, detail):
                    saw_busy = True
                    if try_index < len(busy_waits):
                        time.sleep(busy_waits[try_index]); continue
                    break
                raise RuntimeError(detail or "رفض Gemini الطلب") from None
            except Exception as exc:
                if try_index < 2:
                    time.sleep(busy_waits[try_index]); continue
                raise RuntimeError("تعذر الاتصال بـ Gemini") from exc
        if thinking_rejected:
            continue
        if not payload:
            break
        candidate = (payload.get("candidates") or [{}])[0]
        texts = [str(part["text"]) for part in ((candidate.get("content") or {}).get("parts") or [])
                 if isinstance(part, dict) and not part.get("thought") and part.get("text")]
        text = clean_comment(" ".join(texts))
        if comment_is_complete(text):
            return text
        if len(text) > len(best):
            best = text
    if comment_is_complete(best):
        return best
    if saw_busy:
        raise RuntimeError("Gemini مشغول مؤقتًا بعد عدة محاولات. أعد المحاولة بعد قليل.")
    return ""


CLAUDE_URL = "https://api.anthropic.com/v1/messages"
CLAUDE_API_VERSION = "2026-10-21"
CLAUDE_EFFORT = "medium"
claude_effort_refused: set = set()


def claude_answer_text(answer: dict) -> str:
    return "\n".join(str(block.get("text") or "") for block in answer.get("content") or []
                     if isinstance(block, dict) and block.get("type") == "text")


def claude_comment(api_key: str, model: str, image: bytes | None, tweet_text: str, voice: str, manner: int, before: list) -> str:
    prompt = reply_prompt(voice, manner, before)
    if image:
        prompt = "Look at the tweet in the image. " + prompt
    if tweet_text:
        prompt += "\n\nTweet text:\n" + tweet_text[:REPLY_TWEET_TEXT]
    content: list[dict] = []
    if image:
        content.append({"type": "image", "source": {"type": "base64", "media_type": "image/jpeg",
                                                     "data": base64.b64encode(image).decode("ascii")}})
    content.append({"type": "text", "text": prompt})
    effort = model not in claude_effort_refused
    busy_waits = (5, 12, 20, 30)
    best, saw_busy = "", False
    for _ in range(2):
        payload = None
        for try_index in range(len(busy_waits) + 1):
            body: dict = {"model": model, "max_tokens": 2048, "messages": [{"role": "user", "content": content}]}
            if effort:
                body["output_config"] = {"effort": CLAUDE_EFFORT}
            req = urllib.request.Request(CLAUDE_URL, data=json.dumps(body).encode("utf-8"), method="POST",
                                         headers={"Content-Type": "application/json", "x-api-key": api_key,
                                                  "anthropic-version": CLAUDE_API_VERSION})
            try:
                with urllib.request.urlopen(req, timeout=60) as response:
                    payload = json.loads(response.read().decode("utf-8"))
                break
            except urllib.error.HTTPError as exc:
                detail, code = "", ""
                try:
                    data = json.loads(exc.read(4096).decode("utf-8", "replace"))
                    error = data.get("error") if isinstance(data, dict) else None
                    if isinstance(error, dict):
                        detail = str(error.get("message") or "")
                        code = str((error.get("details") or {}).get("error_code") or "") if isinstance(error.get("details"), dict) else ""
                except Exception:
                    detail = ""
                detail = re.sub(r"\s+", " ", detail.replace(api_key, "…") if api_key else detail).strip()[:160]
                if effort and exc.code == 400 and re.search(r"effort|output_config", detail, re.I):
                    effort = False
                    claude_effort_refused.add(model)
                    continue
                if exc.code in (401, 403):
                    raise RuntimeError("مفتاح Claude غير صالح أو بلا صلاحية. حاول لاحقًا.") from None
                if code == "enforced_spend_limit_reached" or re.search(r"usage limits|credit balance|billing", detail, re.I):
                    raise RuntimeError("بلغ حساب Claude حد الصرف أو نفد رصيده. حاول لاحقًا.") from None
                if exc.code in (429, 500, 502, 503, 504, 529):
                    saw_busy = True
                    if try_index < len(busy_waits):
                        time.sleep(busy_waits[try_index]); continue
                    break
                raise RuntimeError(("رفض Claude الطلب: " + detail) if detail else f"تعذر الاتصال بـ Claude (رمز {exc.code}).") from None
            except (urllib.error.URLError, OSError, ValueError) as exc:
                if try_index < 2:
                    time.sleep(busy_waits[try_index]); continue
                raise RuntimeError("تعذر الاتصال بـ Claude") from exc
        if not isinstance(payload, dict):
            break
        if payload.get("stop_reason") == "refusal":
            raise RuntimeError("امتنع Claude عن التعليق على هذه التغريدة.")
        text = clean_comment(claude_answer_text(payload))
        if comment_is_complete(text):
            return text
        if len(text) > len(best):
            best = text
    if comment_is_complete(best):
        return best
    if saw_busy:
        raise RuntimeError("Claude مشغول مؤقتًا بعد عدة محاولات. أعد المحاولة بعد قليل.")
    return ""


# Gemini through OpenRouter (https://openrouter.ai): its OpenAI-style chat endpoint, with the owner's
# OpenRouter key and an OpenRouter model id (e.g. google/gemini-2.5-flash). The reply comes out the same.
OPENROUTER_URL = "https://openrouter.ai/api/v1/chat/completions"


def openrouter_comment(api_key: str, model: str, image: bytes | None, tweet_text: str, voice: str, manner: int, before: list) -> str:
    prompt = reply_prompt(voice, manner, before)
    if image:
        prompt = "Look at the tweet in the image. " + prompt
    if tweet_text:
        prompt += "\n\nTweet text:\n" + tweet_text[:REPLY_TWEET_TEXT]
    content: list[dict] = [{"type": "text", "text": prompt}]
    if image:
        content.append({"type": "image_url", "image_url": {"url": "data:image/jpeg;base64," + base64.b64encode(image).decode("ascii")}})
    body = {"model": model, "messages": [{"role": "user", "content": content}], "temperature": 1.0, "max_tokens": 2048}
    busy_waits = (5, 12, 20, 30)
    best, saw_busy = "", False
    for try_index in range(len(busy_waits) + 1):
        req = urllib.request.Request(
            OPENROUTER_URL, data=json.dumps(body).encode("utf-8"),
            headers={"Content-Type": "application/json", "Authorization": "Bearer " + api_key,
                     "X-Title": "qroobat"}, method="POST")
        try:
            with urllib.request.urlopen(req, timeout=45) as response:
                payload = json.loads(response.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            detail = ""
            try:
                parsed = json.loads(exc.read().decode("utf-8", "replace")[:800])
                detail = str(((parsed.get("error") or {}).get("message") or ""))[:160]
            except Exception:
                detail = ""
            if api_key and api_key in detail:
                detail = ""
            if exc.code in (401, 403):
                raise RuntimeError("مفتاح OpenRouter غير صالح أو بلا صلاحية. حاول لاحقًا.") from None
            if gemini_is_busy(getattr(exc, "code", 0) or 0, detail):
                saw_busy = True
                if try_index < len(busy_waits):
                    time.sleep(busy_waits[try_index]); continue
                break
            raise RuntimeError(detail or "رفض OpenRouter الطلب") from None
        except Exception as exc:
            if try_index < 2:
                time.sleep(busy_waits[try_index]); continue
            raise RuntimeError("تعذر الاتصال بـ OpenRouter") from exc
        choice = (payload.get("choices") or [{}])[0]
        raw = (choice.get("message") or {}).get("content")
        if isinstance(raw, list):
            raw = " ".join(str(part.get("text") or "") for part in raw if isinstance(part, dict))
        text = clean_comment(str(raw or ""))
        if comment_is_complete(text):
            return text
        if len(text) > len(best):
            best = text
        break
    if comment_is_complete(best):
        return best
    if saw_busy:
        raise RuntimeError("OpenRouter مشغول مؤقتًا بعد عدة محاولات. أعد المحاولة بعد قليل.")
    return ""


def write_reply(tweet_text: str, image: bytes | None, voice: str, manner: int, before: list) -> str:
    engine, key, model, provider = active_engine()
    if not engine:
        raise RuntimeError("لم يُفعّل أي مفتاح على الخادم بعد. حاول لاحقًا.")
    if engine == "claude":
        writer = claude_comment
    elif provider == "openrouter":
        writer = openrouter_comment
    else:
        writer = gemini_comment
    text = polish_comment(writer(key, model, image, tweet_text, voice, manner, before))
    if not text:
        raise RuntimeError("لم يُكتب تعليق. أعد المحاولة.")
    limit = reply_settings()["max_chars"]
    if len(text) > limit:
        text = fit_comment(text, limit)
    return text


# ----------------------------------------------------------------------------- the app's unlock token
# The token carries the code and the phone it was given to, signed. A copy of it on another phone is useless: that
# phone's own device id will not match the device inside the token, and only the user's phones are let in (see
# allowed_devices: any phone that signed in with it, or the first one only when «جهاز واحد» is chosen).
def make_token(code_id: str, device: str) -> str:
    exp = int(time.time()) + TOKEN_DAYS * 86400
    head = f"{code_id}.{device}.{exp}"
    sig = hmac.new(SECRETS["token_secret"].encode("utf-8"), head.encode("utf-8"), hashlib.sha256).hexdigest()[:32]
    return base64.urlsafe_b64encode(f"{head}.{sig}".encode("utf-8")).decode("ascii")


def read_token(token: str) -> tuple[str, str]:
    """(code id, device) a valid, unexpired token carries, or ("", "")."""
    try:
        head_sig = base64.urlsafe_b64decode(str(token).encode("ascii")).decode("utf-8")
        code_id, device, exp, sig = head_sig.rsplit(".", 3)
    except (ValueError, Exception):
        return "", ""
    good = hmac.new(SECRETS["token_secret"].encode("utf-8"), f"{code_id}.{device}.{exp}".encode("utf-8"), hashlib.sha256).hexdigest()[:32]
    if not hmac.compare_digest(sig, good):
        return "", ""
    try:
        if int(exp) < int(time.time()):
            return "", ""
    except ValueError:
        return "", ""
    return code_id, device


def code_from_token(token: str) -> dict | None:
    """The active code a token belongs to, only when the token's phone is one the code may work on."""
    code_id, device = read_token(token)
    if not code_id or not device:
        return None
    with LOCK:
        for row in load_codes():
            if row.get("id") == code_id and row.get("active") and device in allowed_devices(row):
                return row
    return None


# ----------------------------------------------------------------------------- the app link + certificate
def ensure_certificate() -> None:
    if CERT_PATH.exists() and CERT_KEY_PATH.exists():
        return
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    subprocess.run(["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes",
                    "-keyout", str(CERT_KEY_PATH), "-out", str(CERT_PATH),
                    "-days", "3650", "-subj", "/CN=groups-control"], check=True, capture_output=True)
    try:
        os.chmod(CERT_KEY_PATH, 0o600)
    except OSError:
        pass


def certificate_fingerprint() -> str:
    der = ssl.PEM_cert_to_DER_cert(CERT_PATH.read_text(encoding="utf-8"))
    return hashlib.sha256(der).hexdigest()


def public_host() -> str:
    host = os.environ.get("CONTROL_PUBLIC_HOST")
    if host:
        return host
    try:
        import socket
        return socket.gethostbyname(socket.gethostname())
    except Exception:
        return "YOUR-HOST"


def app_link() -> str:
    host = public_host()
    port = "" if LISTEN_PORT == 443 else f":{LISTEN_PORT}"
    return f"https://{host}{port}/{SECRETS['api_secret']}#{certificate_fingerprint()}"


def admin_link() -> str:
    host = public_host()
    port = "" if LISTEN_PORT == 443 else f":{LISTEN_PORT}"
    return f"https://{host}{port}/{SECRETS['admin_path']}"


# ----------------------------------------------------------------------------- the web app
app = Flask(__name__)
app.secret_key = SECRETS["session_secret"]
API = SECRETS["api_secret"]
ADMIN = SECRETS["admin_path"]
APP_DL = SECRETS["app_dl"]


# «تطبيق المالك» (control/owner-app): the panel in an Android app of the owner's own. It says so in its User-Agent;
# when the owner signs in there, it keeps a login for 90 days (a cookie signed with the server's secret and the
# password's hash: a new password ends it). A browser's login stays as it was, for its session only.
OWNER_APP_MARK = "GroupsOwnerApp/"
OWNER_COOKIE = "gg_owner"
OWNER_DAYS = 90


def _owner_sig(expires: int) -> str:
    return hmac.new(SECRETS["token_secret"].encode("utf-8"), f"owner|{expires}|{SECRETS['admin_hash']}".encode("utf-8"),
                    hashlib.sha256).hexdigest()


def owner_token() -> str:
    expires = int(time.time()) + OWNER_DAYS * 86400
    return f"{expires}.{_owner_sig(expires)}"


def owner_token_ok(value: str) -> bool:
    try:
        expires_text, sig = str(value or "").split(".", 1)
        expires = int(expires_text)
    except ValueError:
        return False
    return expires > time.time() and hmac.compare_digest(sig, _owner_sig(expires))


def logged_in() -> bool:
    if session.get("owner"):
        return True
    if owner_token_ok(request.cookies.get(OWNER_COOKIE) or ""):
        session["owner"] = True
        return True
    return False


def owner_app_link(host: str = "") -> str:
    """What the owner pastes in «تطبيق المالك»: the panel's address, with the certificate's fingerprint after #."""
    if not host:
        host = public_host() + ("" if LISTEN_PORT == 443 else f":{LISTEN_PORT}")
    return f"https://{host}/{ADMIN}#{certificate_fingerprint()}"


LOGIN_PAGE = r"""<!doctype html><html lang="ar" dir="rtl"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1,viewport-fit=cover">
<meta name="theme-color" content="#0c3d3a"><meta name="robots" content="noindex,nofollow">
<title>تسجيل الدخول</title>
<link rel="preconnect" href="https://fonts.googleapis.com"><link rel="preconnect" href="https://fonts.gstatic.com" crossorigin>
<link rel="stylesheet" href="https://fonts.googleapis.com/css2?family=Readex+Pro:wght@300..700&display=swap" media="print" onload="this.media='all'">
<script>try{document.documentElement.dataset.theme=localStorage.getItem('th')||(matchMedia('(prefers-color-scheme:dark)').matches?'dark':'light')}catch(e){}</script>
<style>
:root{--bg:#0c3d3a;--card:#fff;--soft:#f3f6f5;--line:#dce4e2;--ink:#10201f;--mut:#566664;--pri:#0f6b66;--prih:#0b5651;--prik:#fff;--ring:rgba(15,107,102,.22);--bad:#b42318;--badsoft:#fdeae7;color-scheme:light}
[data-theme=dark]{--bg:#0a1f1d;--card:#111b1a;--soft:#182423;--line:#243432;--ink:#e3eeec;--mut:#8c9e9b;--pri:#56c8bf;--prih:#74d6ce;--prik:#05201e;--ring:rgba(86,200,191,.28);--bad:#f6817a;--badsoft:#3a1b19;color-scheme:dark}
*{box-sizing:border-box}
html{-webkit-text-size-adjust:100%}
body{margin:0;min-height:100vh;min-height:100dvh;display:flex;flex-direction:column;background:var(--bg);color:var(--ink);font:400 15px/1.65 "Readex Pro","IBM Plex Sans Arabic","Segoe UI",system-ui,-apple-system,"Noto Sans Arabic",Tahoma,sans-serif;-webkit-tap-highlight-color:transparent}
h1,p{margin:0}
.box{flex:1;display:flex;flex-direction:column;width:100%}
.bh{flex:1;display:flex;flex-direction:column;justify-content:flex-end;padding:40px 24px 28px;color:#eef8f6}
.logo{width:52px;height:52px;border-radius:15px;display:grid;place-items:center;background:#eef8f6;color:#0c3d3a;font-weight:600;font-size:26px;margin-bottom:20px}
h1{font-size:26px;font-weight:600;line-height:1.35}
.bh p{color:#a3cbc6;margin-top:4px}
.bb{background:var(--card);border-radius:24px 24px 0 0;padding:26px 24px calc(28px + env(safe-area-inset-bottom,0px))}
label{display:block;font-size:13.5px;font-weight:500;color:var(--mut);margin-bottom:6px}
.pw{position:relative}
input{width:100%;height:50px;padding:0 14px;padding-left:50px;border-radius:13px;border:1px solid var(--line);background:var(--soft);color:var(--ink);font:inherit;font-size:16px;outline:0}
input:focus{border-color:var(--pri);box-shadow:0 0 0 3px var(--ring);background:var(--card)}
.eye{position:absolute;left:5px;top:5px;width:40px;height:40px;border:0;border-radius:10px;background:none;color:var(--mut);cursor:pointer;display:grid;place-items:center}
.eye[aria-pressed=true]{color:var(--pri)}
.i{width:20px;height:20px;fill:none;stroke:currentColor;stroke-width:1.8;stroke-linecap:round;stroke-linejoin:round}
.btn{width:100%;height:50px;margin-top:16px;border:0;border-radius:13px;background:var(--pri);color:var(--prik);font:inherit;font-weight:600;font-size:16px;cursor:pointer}
.btn:hover{background:var(--prih)}
.alert{display:flex;gap:9px;align-items:flex-start;background:var(--badsoft);color:var(--bad);border-radius:13px;padding:11px 14px;font-size:14px;font-weight:500;margin-bottom:18px}
.alert .i{width:18px;height:18px;flex:none;margin-top:3px}
:focus-visible{outline:2px solid var(--pri);outline-offset:2px}
@media(min-width:560px){
body{align-items:center;justify-content:center;padding:24px;background:var(--soft)}
[data-theme=dark] body{background:#0a1211}
.box{flex:none;width:400px;border-radius:22px;overflow:hidden;border:1px solid var(--line);background:var(--bg)}
.bh{flex:none;padding:32px 28px 26px}
.bb{border-radius:0;padding:26px 28px 30px}
}
@media(prefers-reduced-motion:reduce){*{transition:none!important;animation:none!important}}
</style></head><body>
<main class="box">
<header class="bh"><div class="logo" aria-hidden="true">ق</div><h1>لوحة التحكّم</h1><p>سجّل الدخول لإدارة المستخدمين والمفاتيح.</p></header>
<form class="bb" method="post" action="/{{admin}}/login">
{% if error %}<div class="alert" role="alert"><svg class="i" viewBox="0 0 24 24" aria-hidden="true"><circle cx="12" cy="12" r="10"/><path d="M12 8v4M12 16h.01"/></svg><span>{{error}} تأكّد منها ثم أعد المحاولة.</span></div>{% endif %}
<label for="p">كلمة مرور المالك</label>
<div class="pw"><input id="p" type="password" name="password" autocomplete="current-password" autocapitalize="off" autocorrect="off" spellcheck="false" enterkeyhint="go" autofocus required>
<button type="button" class="eye" aria-label="إظهار كلمة المرور" aria-pressed="false" onclick="var p=document.getElementById('p'),s=p.type=='password';p.type=s?'text':'password';this.setAttribute('aria-pressed',s)"><svg class="i" viewBox="0 0 24 24" aria-hidden="true"><path d="M1 12s4-8 11-8 11 8 11 8-4 8-11 8-11-8-11-8z"/><circle cx="12" cy="12" r="3"/></svg></button></div>
<button class="btn">دخول</button>
</form></main></body></html>
"""

DASHBOARD = r"""<!doctype html>
<html lang="ar" dir="rtl"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1,viewport-fit=cover">
<meta name="theme-color" content="#ffffff"><meta name="robots" content="noindex,nofollow"><meta name="format-detection" content="telephone=no">
<title>لوحة التحكّم</title>
<link rel="preconnect" href="https://fonts.googleapis.com"><link rel="preconnect" href="https://fonts.gstatic.com" crossorigin>
<link rel="stylesheet" href="https://fonts.googleapis.com/css2?family=Readex+Pro:wght@300..700&family=JetBrains+Mono:wght@500;700&display=swap" media="print" onload="this.media='all'">
<script>try{document.documentElement.dataset.theme=localStorage.getItem('th')||(matchMedia('(prefers-color-scheme:dark)').matches?'dark':'light')}catch(e){}</script>
<style>
/* ---- tokens: teal means "working", red means "stopped", everything else stays neutral ---- */
:root{--bg:#eef2f1;--card:#fff;--soft:#f3f6f5;--line:#dce4e2;--dash:#b7c5c2;--ink:#10201f;--mut:#566664;
--pri:#0f6b66;--prih:#0b5651;--prik:#fff;--prisoft:#def0ed;--ring:rgba(15,107,102,.22);
--bad:#b42318;--badk:#fff;--badsoft:#fdeae7;--warn:#7a4f00;--warnsoft:#fbefd2;
--hero:#0c3d3a;--heroline:rgba(255,255,255,.14);--herobd:transparent;--off:#a6b4b1;
--pop:0 18px 48px rgba(12,32,30,.22);--nav:60px;--sb:env(safe-area-inset-bottom,0px);
--mono:"JetBrains Mono",ui-monospace,SFMono-Regular,Menlo,Consolas,monospace;color-scheme:light}
[data-theme=dark]{--bg:#0a1211;--card:#111b1a;--soft:#182423;--line:#243432;--dash:#3a4d4a;--ink:#e3eeec;--mut:#8c9e9b;
--pri:#56c8bf;--prih:#74d6ce;--prik:#05201e;--prisoft:#12322f;--ring:rgba(86,200,191,.28);
--bad:#f6817a;--badk:#2b0a08;--badsoft:#3a1b19;--warn:#f1c35c;--warnsoft:#33290f;
--hero:#0e2a28;--herobd:#1d3d3a;--off:#3b4d4a;--pop:0 18px 48px rgba(0,0,0,.55);color-scheme:dark}

/* ---- base ---- */
*{box-sizing:border-box}[hidden]{display:none!important}
html{-webkit-text-size-adjust:100%}
body{margin:0;color:var(--ink);background:var(--bg);font:400 15px/1.65 "Readex Pro","IBM Plex Sans Arabic","Segoe UI",system-ui,-apple-system,"Noto Sans Arabic",Tahoma,sans-serif;-webkit-tap-highlight-color:transparent}
button,input,select{font:inherit;color:inherit}
button{cursor:pointer;touch-action:manipulation}
h2,h3,p,dl,dd,ul{margin:0}
h2{font-size:18px;font-weight:600;line-height:1.45}
h3{font-size:16px;font-weight:600;line-height:1.45}
.mut{color:var(--mut)}
.i{width:20px;height:20px;fill:none;stroke:currentColor;stroke-width:1.8;stroke-linecap:round;stroke-linejoin:round;flex:none}
:focus-visible{outline:2px solid var(--pri);outline-offset:2px}
.wrap{max-width:1120px;margin:0 auto;padding-inline:16px}

/* ---- top bar + navigation (bottom bar on phones, inline tabs on wide screens) ---- */
.top{background:var(--card);border-bottom:1px solid var(--line)}
.topin{display:flex;align-items:center;gap:12px;min-height:60px}
.brand{display:flex;align-items:center;gap:11px;min-width:0}
.logo{width:38px;height:38px;border-radius:11px;display:grid;place-items:center;background:var(--hero);color:#eef8f6;font-weight:600;font-size:19px;flex:none}
.brand b{display:block;font-size:16px;font-weight:600;line-height:1.4}
.brand small{display:block;font-size:12.5px;color:var(--mut);line-height:1.4}
.acts{display:flex;gap:6px;margin-inline-start:auto}
.ib{width:42px;height:42px;padding:0;border:1px solid var(--line);background:var(--card);border-radius:12px;display:grid;place-items:center;color:var(--mut);flex:none}
.ib:hover{color:var(--ink);background:var(--soft)}
.th .s{display:none}[data-theme=dark] .th .s{display:block}[data-theme=dark] .th .m{display:none}
.nav{position:fixed;inset-inline:0;bottom:0;z-index:30;display:flex;border-top:1px solid var(--line);padding-bottom:var(--sb);overflow-x:auto;overscroll-behavior-x:contain;scrollbar-width:none;
background:linear-gradient(90deg,var(--card) 35%,transparent) left/30px 100% no-repeat local,linear-gradient(-90deg,var(--card) 35%,transparent) right/30px 100% no-repeat local,
linear-gradient(90deg,var(--ring),transparent) left/16px 100% no-repeat,linear-gradient(-90deg,var(--ring),transparent) right/16px 100% no-repeat,var(--card)}
.nav::-webkit-scrollbar{display:none}
.nav button{position:relative;flex:1 0 auto;padding:0 8px;height:var(--nav);display:flex;flex-direction:column;align-items:center;justify-content:center;gap:2px;border:0;background:none;color:var(--mut);font-size:12px;font-weight:500}
.nav .i{width:22px;height:22px}
.nav [aria-current]{color:var(--pri);font-weight:600}
.nav [aria-current]::before{content:"";position:absolute;top:0;inset-inline:30%;height:3px;border-radius:0 0 4px 4px;background:var(--pri)}
.nav .dot{position:absolute;top:9px;inset-inline-start:calc(50% + 7px);width:8px;height:8px;border-radius:50%;background:var(--bad);box-shadow:0 0 0 2px var(--card)}
main{padding-bottom:calc(var(--nav) + var(--sb) + 28px)}
.panel{display:none}.panel.on{display:block}

/* ---- controls ---- */
input{width:100%;height:46px;padding:0 14px;border:1px solid var(--line);border-radius:12px;background:var(--soft);outline:0;font-size:16px}
input:focus{border-color:var(--pri);box-shadow:0 0 0 3px var(--ring);background:var(--card)}
input::placeholder{color:var(--mut);opacity:.8}
.btn{display:inline-flex;gap:8px;align-items:center;justify-content:center;min-height:46px;padding:0 18px;border:0;border-radius:12px;font-weight:600;font-size:15px;white-space:nowrap;color:var(--prik);background:var(--pri)}
.btn:hover{background:var(--prih)}
.btn.ghost{background:var(--card);color:var(--ink);border:1px solid var(--line)}.btn.ghost:hover{background:var(--soft)}
.btn.danger{background:var(--bad);color:var(--badk)}
.btn.wide{width:100%}
.busy{opacity:.6;pointer-events:none}
.l{display:block;font-size:13.5px;font-weight:500;color:var(--mut);margin:16px 0 6px}.l small{font-weight:400}
.pw{position:relative}.pw input{padding-left:50px}
.eye{position:absolute;left:4px;top:4px;width:38px;height:38px;padding:0;border:0;border-radius:10px;background:none;color:var(--mut);display:grid;place-items:center}
.eye[aria-pressed=true]{color:var(--pri)}
.kin:placeholder-shown{direction:rtl}

/* ---- summary ---- */
.note{display:flex;gap:10px;align-items:flex-start;background:var(--warnsoft);color:var(--warn);border-radius:14px;padding:12px 14px;font-size:14px;margin-top:16px}
.note .i{width:18px;height:18px;margin-top:3px}
.note button{border:0;background:none;padding:0;color:inherit;font-weight:600;text-decoration:underline;text-underline-offset:3px}
.hero{background:var(--hero);border:1px solid var(--herobd);color:#eef8f6;border-radius:20px;padding:16px 18px 0;margin-top:16px}
.ht{display:flex;align-items:flex-start;justify-content:space-between;gap:12px}
.tot{display:flex;align-items:baseline;gap:9px}
.tot b{font-size:42px;font-weight:300;line-height:1;font-variant-numeric:tabular-nums}
.tot span{font-size:14px;color:#a3cbc6}
.hb{display:inline-flex;align-items:center;gap:6px;height:40px;padding:0 12px;border:1px solid rgba(255,255,255,.24);border-radius:10px;background:none;color:#d7ebe8;font-size:13px;font-weight:500}
.hb:hover{background:rgba(255,255,255,.08)}a.hb{text-decoration:none}
.hb .i{width:16px;height:16px}
.ratio{display:flex;height:8px;border-radius:99px;background:rgba(255,255,255,.17);overflow:hidden;margin-top:14px}
.ratio i{border-radius:99px;background:#63d6ca}
.rl{display:flex;justify-content:space-between;gap:12px;font-size:13px;color:#a3cbc6;margin-top:7px}
.rl b{color:#fff;font-weight:600;font-variant-numeric:tabular-nums}
.kp{display:grid;grid-template-columns:repeat(6,minmax(0,1fr));margin-top:12px;border-top:1px solid var(--heroline)}
.kp div{grid-column:span 2}.kp div:nth-child(-n+2){grid-column:span 3}   /* (two above: devices, comments; three under) */
.kp div{padding:10px 0 12px;padding-inline-start:14px;border-inline-start:1px solid var(--heroline)}
.kp div:first-child{padding-inline-start:0;border:0}
.kp dt{font-size:12px;color:#a3cbc6;line-height:1.5}
.kp dd{font-size:20px;font-weight:500;line-height:1.4;font-variant-numeric:tabular-nums}
.kpa{display:block;margin-top:1px;font-size:11px;line-height:1.4;color:#a3cbc6;font-variant-numeric:tabular-nums;white-space:nowrap}
.hta{display:flex;flex-wrap:wrap;gap:8px;justify-content:flex-end}.hta form{margin:0}
.setb{display:grid;gap:8px;padding-bottom:12px}.setb .card{margin:0;border-radius:12px;background:var(--soft)}.setb .prc{padding:0 12px}
@media(max-width:599px){.hero{padding:12px 14px 0;margin-top:12px;border-radius:16px}.tot b{font-size:32px}.hb{height:34px;padding:0 10px;font-size:12.5px}.ratio{margin-top:10px;height:6px}.rl{margin-top:5px;font-size:12px}.kp{margin-top:10px}.kp div{padding:7px 0 8px;padding-inline-start:10px}.kp dt{font-size:11px}.kp dd{font-size:16px}.kpa{font-size:10px}}
.hm{display:grid;grid-template-columns:repeat(4,minmax(0,1fr));gap:8px;margin-top:12px}.hm div{display:grid;gap:1px;min-width:0;padding:9px 12px;border-radius:12px;background:rgba(255,255,255,.08);border:1px solid rgba(255,255,255,.12)}.hm span{font-size:12px;color:#a3cbc6;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}.hm b{font-size:20px;font-weight:600;line-height:1.3;font-variant-numeric:tabular-nums;color:#fff;overflow:hidden;text-overflow:ellipsis}.hm small{font-size:11px;color:#a3cbc6;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
@media(max-width:599px){.hm{gap:6px;grid-template-columns:1fr 1fr}.hm div{padding:8px 10px}.hm span{font-size:11.5px}.hm b{font-size:18px}.hm small{font-size:10.5px}}
.idle{margin-top:14px}.idle>summary .prc-h .tg{margin:0}.idle .list{padding-bottom:12px}.idle .u{background:var(--soft)}
.nm .st{font-size:0;gap:0}.ls{display:inline-flex;align-items:center;gap:3px}.ls .i{width:12px;height:12px}
@media(max-width:599px){.hbt{display:none}.hta .hb{width:36px;padding:0;justify-content:center}}

/* ---- search, filter, sort ---- */
.tb{position:sticky;top:0;z-index:10;display:flex;gap:8px;padding:10px 0 8px;margin-top:4px;background:var(--bg)}
.search{position:relative;flex:1;min-width:0}
.search .i{position:absolute;inset-inline-start:13px;top:13px;color:var(--mut);pointer-events:none}
.search input{padding-inline:42px;border-radius:14px;background:var(--card)}
.search input::-webkit-search-cancel-button{display:none}
.qx{position:absolute;inset-inline-end:4px;top:4px;width:38px;height:38px;padding:0;border:0;border-radius:10px;background:none;color:var(--mut);display:grid;place-items:center}
.qx .i{width:17px;height:17px}
.add{border-radius:14px;padding:0 15px}
.add .wd{display:none}
.fr{display:flex;align-items:center;justify-content:space-between;gap:8px;flex-wrap:wrap;margin-bottom:12px}
.seg{display:flex;background:var(--card);border:1px solid var(--line);border-radius:12px;padding:3px}
.seg button{height:38px;padding:0 13px;border:0;border-radius:9px;background:none;color:var(--mut);font-weight:500;font-size:14px}
.seg [aria-pressed=true]{background:var(--ink);color:var(--card);font-weight:600}
.sort{position:relative;display:inline-flex;align-items:center;gap:7px;height:46px;padding:0 12px;border:1px solid var(--line);border-radius:12px;background:var(--card);color:var(--mut);font-size:14px;font-weight:500}
.sort .i{width:17px;height:17px}
.sort select{position:absolute;inset:0;width:100%;height:100%;opacity:0;cursor:pointer;font-size:16px}
.sort:focus-within{outline:2px solid var(--pri);outline-offset:2px}

/* ---- one user ---- */
.list{display:grid;grid-template-columns:minmax(0,1fr);gap:8px}
/* a user: one short row (name, state, balance, ⋮, switch); a tap on the name opens the rest under it */
.u{display:grid;grid-template-columns:minmax(0,1fr) auto auto;align-items:center;gap:10px 8px;background:var(--card);border:1px solid var(--line);border-radius:14px;padding:9px 10px 9px 12px;transition:border-color .2s,box-shadow .2s}
.u.open{border-color:var(--dash);box-shadow:0 6px 18px -12px rgba(0,0,0,.35)}
.who{display:flex;gap:10px;align-items:center;min-width:0;min-height:44px;cursor:pointer;border-radius:10px;-webkit-tap-highlight-color:transparent}
.who:focus-visible{outline:2px solid var(--pri);outline-offset:2px}
.who>.i{flex:none;width:16px;height:16px;margin-inline-start:auto;color:var(--mut);transition:transform .2s}
.u.open .who>.i{transform:rotate(180deg)}
.ub{grid-column:1/-1;display:none;gap:12px;padding:4px 0 2px;border-top:1px solid var(--line);padding-top:12px}
.u.open .ub{display:grid}
.sb b{font-weight:600;color:var(--ink);font-variant-numeric:tabular-nums}.sb.pp b{color:var(--pri)}.sb.low b{color:var(--bad)}
.ibm{width:38px;height:38px;border-radius:11px}
.av{width:40px;height:40px;border-radius:12px;display:grid;place-items:center;flex:none;font-weight:600;font-size:16px;line-height:1;background:hsl(var(--h,174) 50% 50%/.15);color:hsl(var(--h,174) 62% 33%)}
[data-theme=dark] .av{color:hsl(var(--h,174) 58% 72%)}
.nm{min-width:0}
.nm h3{overflow:hidden;text-overflow:ellipsis;white-space:nowrap;font-size:15px}
.nm p{display:flex;flex-wrap:wrap;align-items:center;column-gap:8px;font-size:12px;line-height:1.55;color:var(--mut)}
.st{display:inline-flex;align-items:center;gap:5px;font-weight:600;color:var(--pri)}
.st::before{content:"";width:7px;height:7px;border-radius:50%;background:currentColor}
.sw{position:relative;width:52px;height:32px;padding:0;border:0;border-radius:99px;background:var(--off);flex:none;transition:background .2s}
.sw::after{content:"";position:absolute;inset:-7px -5px}
.sw i{position:absolute;top:3px;inset-inline-start:3px;width:26px;height:26px;border-radius:50%;background:#fff;box-shadow:0 1px 3px rgba(0,0,0,.3);transition:inset-inline-start .2s}
.sw.on{background:var(--pri)}.sw.on i{inset-inline-start:23px}
.cr{grid-column:1/-1;display:flex;gap:8px}
.code{flex:1;min-width:0;display:flex;align-items:center;gap:10px;min-height:46px;padding:0 14px;border:1px dashed var(--dash);border-radius:12px;background:var(--soft);transition:background .2s,border-color .2s}
.code bdi{font:700 15.5px/1 var(--mono);letter-spacing:.05em;direction:ltr;white-space:nowrap}
.code .i{width:18px;height:18px;margin-inline-start:auto;color:var(--mut)}
.code:hover{border-color:var(--pri)}
.code.ok{border-style:solid;border-color:var(--pri);background:var(--prisoft)}.code.ok .i{color:var(--pri)}
.cr .ib{width:46px;height:46px}
.facts{grid-column:1/-1;display:flex;flex-wrap:wrap;align-items:center;gap:0 14px;font-size:13.5px;color:var(--mut)}
.facts b{color:var(--ink);font-weight:600;font-variant-numeric:tabular-nums}
.dev{display:inline-flex;align-items:center;gap:5px;margin-inline-start:auto;font-size:12.5px;font-weight:500}
.dev .i{width:15px;height:15px}
.dev.on{color:var(--pri)}
.u.off .st{color:var(--bad)}
.u.off .av{filter:grayscale(1);opacity:.55}
.u.off h3{color:var(--mut)}
.u.off .code bdi{text-decoration:line-through;color:var(--mut)}
.acc{grid-column:1/-1;min-width:0}
.acc summary{min-height:44px;margin-block:-10px;list-style:none;cursor:pointer;border-radius:8px}
.acc summary::-webkit-details-marker{display:none}
.acc summary>.i{width:17px;height:17px;margin-inline-start:-6px;transition:transform .2s}
.acc[open] summary>.i{transform:rotate(180deg)}
.alh{margin-top:14px;padding-top:12px;border-top:1px solid var(--line);font-size:12.5px;font-weight:500;color:var(--mut)}
.al{list-style:none;padding:0;margin-top:8px;display:grid;gap:11px}
.al li{display:grid;grid-template-columns:minmax(0,1fr) auto auto;gap:5px 14px;align-items:baseline;font-size:13.5px;color:var(--mut)}
.al b{font-weight:500;color:var(--ink);overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.al span{font-variant-numeric:tabular-nums}
.pg{grid-column:1/-1;height:4px;border-radius:9px;background:var(--line);overflow:hidden}
.pg i{display:block;height:100%;border-radius:9px;background:var(--pri)}
.kp div:nth-child(1),.kp div:nth-child(3){padding-inline-start:0;border-inline-start:0}
.kp div:nth-child(n+3){border-top:1px solid var(--heroline)}
.ax{grid-column:1/-1;display:grid;grid-template-columns:repeat(3,minmax(0,1fr));gap:8px}
.ax div{background:var(--soft);border:1px solid var(--line);border-radius:12px;padding:8px 10px;text-align:center;line-height:1.35}
.ax b{display:block;font-size:18px;font-weight:600;color:var(--ink);font-variant-numeric:tabular-nums}
.ax span{font-size:12px;color:var(--mut)}
.axs{display:flex;align-items:center;gap:8px;font-size:12.5px;color:var(--mut)}
.axl{list-style:none;padding:0;margin:10px 0 0;display:grid;gap:9px}
.axl li{display:grid;grid-template-columns:minmax(0,1fr) auto auto auto;gap:4px 12px;align-items:baseline;font-size:13px;color:var(--mut)}
.axl li>b{font-weight:500;color:var(--ink);overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.axl span b{color:var(--ink);font-weight:600;font-variant-numeric:tabular-nums}
.axe{font-size:13px;margin-top:8px}
.axn{grid-column:1/-1;font-size:12.5px;color:var(--mut)}
.empty{text-align:center;padding:40px 20px;color:var(--mut);background:var(--card);border:1px dashed var(--dash);border-radius:16px}
.empty h3{color:var(--ink);margin-bottom:4px}
.empty .btn{margin-top:16px}

/* ---- keys + link ---- */
.card{background:var(--card);border:1px solid var(--line);border-radius:16px;margin-top:16px}
.pad{padding:18px}
.eng{display:grid;gap:10px;margin-top:14px}
.opt{position:relative;display:flex;gap:12px;align-items:center;min-height:66px;padding:10px 14px;border:1.5px solid var(--line);border-radius:14px;background:var(--soft);cursor:pointer}
.opt input{position:absolute;opacity:0;width:1px;height:1px}.au{margin-top:12px}.sa{margin:12px 0 2px}
.opt b{display:block;font-weight:600;line-height:1.45}
.opt small{display:block;font-size:12.5px;color:var(--mut)}
.ck{margin-inline-start:auto;width:24px;height:24px;border-radius:50%;border:1.5px solid var(--dash);display:grid;place-items:center;color:transparent;flex:none}
.ck .i{width:14px;height:14px;stroke-width:3}
.opt:has(input:checked){border-color:var(--pri);background:var(--prisoft)}
.opt:has(input:checked) .ck{background:var(--pri);border-color:var(--pri);color:var(--prik)}
.opt:has(input:focus-visible){outline:2px solid var(--pri);outline-offset:2px}
.pi{width:42px;height:42px;border-radius:12px;display:grid;place-items:center;flex:none;font:700 17px/1 var(--mono);background:var(--card);border:1px solid var(--line)}
.ta{width:100%;box-sizing:border-box;min-height:110px;padding:12px 14px;border:1px solid var(--line);border-radius:12px;background:var(--soft);color:var(--ink);font:inherit;font-size:16px;line-height:1.6;outline:0;resize:vertical}
.ta:focus,.fs:focus{border-color:var(--pri);box-shadow:0 0 0 3px var(--ring);background:var(--card)}
.ta::placeholder{color:var(--mut);opacity:.8}
.fs{width:100%;height:46px;padding:0 12px;border:1px solid var(--line);border-radius:12px;background:var(--soft);font-size:16px;outline:0}
.nk .opt{min-height:58px}
.pi.k-info{color:var(--pri)}.pi.k-warn{color:var(--warn);background:var(--warnsoft)}.pi.k-urgent{color:var(--bad);background:var(--badsoft)}
.nl{list-style:none;padding:0;margin:12px 0 0;display:grid;gap:10px}
.nl li{border:1px solid var(--line);border-radius:14px;padding:10px 12px 12px;background:var(--soft)}
.nh{display:flex;align-items:center;gap:8px;font-size:13px}.nh form{margin-inline-start:auto}.nh .ib{width:36px;height:36px}
.nb{border-radius:99px;padding:1px 10px;font-size:12.5px;font-weight:600;background:var(--prisoft);color:var(--pri)}
.nb.k-warn{background:var(--warnsoft);color:var(--warn)}.nb.k-urgent{background:var(--badsoft);color:var(--bad)}
.ldbar{position:fixed;top:0;inset-inline:0;z-index:200;height:3px;display:none;background:linear-gradient(90deg,transparent,var(--pri),transparent) no-repeat;background-size:45% 100%;animation:ldbar 1s linear infinite}
html.loading .ldbar{display:block}
.ldpill{position:fixed;top:14px;left:50%;transform:translateX(-50%);z-index:201;display:none;align-items:center;gap:9px;padding:9px 16px;border-radius:99px;background:var(--ink);color:var(--card);font-size:14px;font-weight:600;box-shadow:var(--pop);white-space:nowrap}
html.slow .ldpill{display:flex}
.ldpill::before{content:"";width:16px;height:16px;flex:none;border-radius:50%;border:2px solid currentColor;border-top-color:transparent;animation:spin .7s linear infinite}
@keyframes ldbar{0%{background-position:-60% 0}100%{background-position:160% 0}}
.btn.busy,.ib.busy,.hb.busy{opacity:1;position:relative;color:transparent!important;pointer-events:none}
.btn.busy .i,.ib.busy .i,.hb.busy .i{visibility:hidden}
.btn.busy::after,.ib.busy::after,.hb.busy::after{content:"";position:absolute;top:50%;left:50%;width:16px;height:16px;margin:-8px 0 0 -8px;border-radius:50%;border:2px solid rgba(255,255,255,.45);border-top-color:#fff;animation:spin .7s linear infinite}
.btn.ghost.busy::after,.ib.busy::after{border-color:var(--line);border-top-color:var(--pri)}
@keyframes spin{to{transform:rotate(360deg)}}
.lz{margin-top:8px}.lz .wait{color:var(--mut);font-size:13px}.lz h4{margin:10px 0 6px;font-size:13px;color:var(--mut);font-weight:600}
.fl .more{background:none;color:var(--mut);padding-inline:2px}.shown{text-align:center;margin-top:12px;font-size:13px}
.fa-all{display:flex;gap:6px;flex-wrap:wrap}.fa-all form{margin:0}.fa-all .btn{margin:0}
.ft{font-size:14.5px;font-weight:600;line-height:1.6}.fk{display:inline-block;border-radius:99px;padding:0 9px;font-size:12px;font-weight:600;margin-inline-end:4px}
.fk.k-urgent{background:var(--badsoft);color:var(--bad)}.fk.k-warn{background:var(--warnsoft);color:var(--warn)}
.fs2{font-size:12.5px}.fm{font-size:14px}
.fsum{display:flex;flex-wrap:wrap;gap:6px}.fsum span{border:1px solid var(--line);border-radius:9px;padding:3px 10px;font-size:12.5px;color:var(--mut)}.fsum b{color:var(--ink)}.fsum .bad,.fsum .bad b{color:var(--bad)}
.fl{list-style:none;margin:8px 0 0;padding:0;display:grid;gap:4px;font-size:12.5px}.fl li{padding:6px 10px;border-radius:8px;background:var(--soft);overflow-wrap:anywhere}
.prc{padding:0 16px}.prc summary{display:flex;flex-wrap:wrap;gap:6px 12px;align-items:center;min-height:54px;list-style:none;cursor:pointer}
.grl{display:flex;flex-wrap:wrap;gap:6px 12px;align-items:center;min-height:54px;color:inherit;text-decoration:none}.grl>.i{order:1;margin-inline-start:auto;width:18px;height:18px;color:var(--mut);transform:rotate(90deg)}
.prc summary::-webkit-details-marker{display:none}.prc summary>.i{order:1;margin-inline-start:auto;width:18px;height:18px;color:var(--mut);transition:transform .2s}
.prc[open]>summary>.i{transform:rotate(180deg)}.prc-h{display:flex;gap:8px;align-items:center}.prc-h .i{width:18px;height:18px;color:var(--pri)}
.prc-s{order:2;display:flex;flex-wrap:wrap;gap:4px 10px;font-size:12.5px;color:var(--mut);flex-basis:100%;margin-top:-6px;padding-bottom:12px}.prc form{padding-bottom:16px}.prc .mut{margin:0 0 4px;font-size:13px}
.pr-ta{min-height:300px;font-size:14px;line-height:1.75}.pm{display:inline-block;font:12px/1.6 ui-monospace,Menlo,Consolas,monospace;padding:0 6px;border-radius:6px;background:var(--soft);border:1px solid var(--line);color:var(--ink)}
.prt{margin:2px 0 14px;padding:14px;border:1px dashed var(--line);border-radius:14px}.prt .l{margin-top:0}.prt-r{display:flex;gap:8px;margin-top:8px}.prt-r .fs{flex:1;height:44px}.prt-r .btn{flex:none;min-width:96px}
.prt-o{margin:10px 0 0;padding:12px 14px;border-radius:12px;background:var(--soft);border:1px solid var(--line);font-size:15px;line-height:1.75;overflow-wrap:anywhere}.prt-o small{display:block;margin-top:4px;color:var(--mut);font-size:12px}.prt-t{display:-webkit-box;-webkit-line-clamp:3;-webkit-box-orient:vertical;overflow:hidden;margin-bottom:8px;padding-bottom:8px;border-bottom:1px dashed var(--line);font-size:13px;line-height:1.6;color:var(--mut)}.prt-o.bad{color:var(--bad);background:var(--badsoft);border-color:transparent}
.prg{display:grid;grid-template-columns:1fr 1fr;gap:10px}.prw{margin-top:14px;padding-top:14px;border-top:1px solid var(--line)}.prc .prh{margin:6px 0 0;font-size:12px}.prf{display:grid;gap:6px;font-size:13px;font-weight:500;color:var(--mut)}.prf .fs{height:44px;font-variant-numeric:tabular-nums}
.tg{display:inline-block;margin-inline-start:6px;padding:1px 7px;border-radius:99px;font-size:11px;font-weight:600;vertical-align:2px;background:var(--soft);color:var(--mut);border:1px solid var(--line)}
.tg.pp{background:var(--prisoft);color:var(--pri);border-color:transparent}
/* (the bot is turned on for this user: its face at the corner of the picture) */
.av{position:relative}
.bf{position:absolute;inset-inline-end:-6px;bottom:-6px;width:21px;height:21px;border:2px solid var(--card);border-radius:50%;background:#5b55e6}.idle .bf{border-color:var(--soft)}
.bf::before,.bf::after{content:"";position:absolute;top:5.5px;width:3.5px;height:6px;border-radius:2px;background:#fff}.bf::before{left:4px}.bf::after{right:4px}
.bal b{color:var(--pri)}.bal.low b{color:var(--bad)}.fre b{color:var(--pri)}
.frg{display:grid;grid-template-columns:repeat(auto-fit,minmax(140px,1fr));gap:8px;margin-top:12px}.frg .opt{min-height:56px;padding:8px 12px}
.frh{margin-top:12px;font-size:12.5px}
.owg{margin-top:12px}.owa{font-size:11.5px;font-weight:400;color:var(--mut)}
.led{grid-column:1/-1;margin-top:8px;font-size:13px}.led summary{cursor:pointer;color:var(--mut);min-height:32px;display:flex;align-items:center}
.lel{list-style:none;margin:4px 0 0;padding:0;display:grid;gap:6px;max-height:440px;overflow:auto;overscroll-behavior:contain}
.lel li{display:grid;grid-template-columns:1fr auto;align-items:baseline;gap:2px 10px;padding:8px 10px;border-radius:10px;background:var(--soft)}
.lel li>b{font-weight:600}.lel .lam{font-weight:700;font-variant-numeric:tabular-nums}.lel .lin{color:var(--pri)}.lel .lout{color:var(--bad)}
.lel small{grid-column:1/-1;display:flex;flex-wrap:wrap;gap:0 10px;color:var(--mut);font-size:11.5px}.lel small a{color:var(--pri);font-weight:600;text-decoration:none}
.lel q{grid-column:1/-1;quotes:none;margin-top:4px;padding:6px 9px;border:1px solid var(--line);border-radius:8px;background:var(--card);color:var(--ink);font-size:12.5px;line-height:1.6;white-space:pre-wrap;overflow-wrap:anywhere}
.lew{margin:6px 0 0;font-size:12.5px}.lea{display:flex;flex-wrap:wrap;gap:8px;margin-top:8px}
.fl-ok{background:var(--prisoft);color:var(--pri)}.fl-bad{background:var(--badsoft);color:var(--bad)}
.mvd{display:grid;gap:8px;margin:12px 0 4px;font-size:14px}.mvd div{display:flex;gap:12px;align-items:baseline}.mvd dt{color:var(--mut);min-width:72px;flex:none}.mvd dd{margin:0}
.mc{font:700 16px/1 var(--mono);letter-spacing:1px;background:var(--soft);border:1px solid var(--line);border-radius:8px;padding:4px 8px;direction:ltr;display:inline-block}
.mk{display:block;font:500 12px/1.5 var(--mono);word-break:break-all;background:var(--soft);border:1px solid var(--line);border-radius:8px;padding:6px 8px;direction:ltr;margin-bottom:4px}
.bk{display:flex;gap:8px;align-items:center;font-size:14px;margin:10px 0 0;color:var(--pri)}.bk.none{color:var(--warn)}.bk .i{width:18px;height:18px;flex:none}
.ckl{display:flex;gap:10px;align-items:center;margin:14px 0 0;font-size:14px;cursor:pointer}
.hch{margin:0}.hch .i{width:17px;height:17px}
.ckl input{width:20px;height:20px;accent-color:var(--pri);flex:none}
.rs{margin-top:14px}.rs summary{min-height:40px}
.pk{display:none;margin-top:10px;max-height:260px;overflow:auto;border:1px solid var(--line);border-radius:12px;background:var(--soft)}
.pub:has(input[value=some]:checked) .pk,.apub:has(input[value=some]:checked) .pk,.pk.on{display:block}
.pkr{display:flex;gap:10px;align-items:center;min-height:46px;padding:8px 12px;border-bottom:1px solid var(--line);cursor:pointer;font-size:14px}
.pkr:last-child{border-bottom:0}.pkr input{width:20px;height:20px;accent-color:var(--pri);flex:none;margin:0}
.pkn{flex:1;min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;font-weight:500}
.pkc{font:12px/1 var(--mono);color:var(--mut);direction:ltr}.pkr.off .pkn{color:var(--mut)}.pke{margin:0;padding:12px;color:var(--mut);font-size:14px}
.pil{margin-top:18px;padding:14px;border:1.5px dashed var(--pri);border-radius:14px;background:var(--prisoft)}
.pil-h,.pil-w{display:flex;gap:10px;align-items:flex-start;margin:0;font-size:14px;line-height:1.6}.pil-h .i,.pil-w .i{width:18px;height:18px;flex:none;margin-top:2px;color:var(--pri)}
.pil-w{margin-top:10px;color:var(--bad)}.pil-w .i{color:var(--bad)}
.pil-a{display:grid;grid-template-columns:1fr 1fr;gap:8px;margin-top:12px}.pil-a form{margin:0}.pil-a .btn{margin:0;width:100%}
input[type=file].fs{height:auto;padding:10px 12px;width:100%;margin-bottom:4px}
.nav .cnt{position:absolute;top:6px;inset-inline-start:calc(50% + 6px);min-width:18px;height:18px;padding:0 5px;border-radius:99px;background:var(--bad);color:var(--badk);font-style:normal;font-size:11px;font-weight:700;line-height:18px;text-align:center;box-shadow:0 0 0 2px var(--card)}
.sh{display:flex;align-items:center;gap:10px;justify-content:space-between}.sh .btn{margin:0}
.btn.sm{min-height:38px;height:38px;padding:0 13px;font-size:13.5px}
.ml{display:grid;gap:12px;margin-top:16px}
.msg{background:var(--card);border:1px solid var(--line);border-radius:16px;padding:14px;display:grid;gap:10px;min-width:0}
.msg.new{border-color:var(--pri);box-shadow:inset 3px 0 0 var(--pri)}
.mh{display:flex;gap:12px;align-items:center;min-width:0}
.mh p{font-size:12.5px;color:var(--mut)}
.nw{display:inline-block;vertical-align:middle;border-radius:99px;padding:0 9px;font-size:11.5px;font-weight:600;background:var(--prisoft);color:var(--pri)}
.nw.tp{background:#fef0c7;color:#93370d}
.tpc{display:flex;flex-wrap:wrap;align-items:center;gap:8px;margin-top:10px;padding:10px;border-radius:12px;background:#fffaeb;border:1px solid #fedf89}
.tpl{display:flex;align-items:center;gap:6px;font-weight:600}.tpa{width:96px;height:36px}
.tph{margin-top:8px;font-weight:600;color:#067647}
.mt{white-space:pre-wrap;overflow-wrap:anywhere;font-size:15px;line-height:1.75}
.mf{display:grid;grid-template-columns:repeat(auto-fill,minmax(130px,1fr));gap:8px}
.mi{display:block;border-radius:12px;overflow:hidden;border:1px solid var(--line);background:var(--soft);aspect-ratio:3/4}
.mi img{width:100%;height:100%;object-fit:cover;display:block}
.mv{grid-column:1/-1;width:100%;max-height:420px;border-radius:12px;background:#000}
.mm summary{min-height:36px;margin:0}
.md{display:grid;gap:6px;margin:8px 0;font-size:13px}.md div{display:flex;gap:10px}.md dt{color:var(--mut);min-width:64px}.md dd{margin:0;overflow-wrap:anywhere}
.lg{margin:0;max-height:260px;overflow:auto;padding:10px 12px;border-radius:10px;background:var(--soft);border:1px solid var(--line);font:12px/1.6 var(--mono);white-space:pre-wrap;overflow-wrap:anywhere;direction:rtl;text-align:start;unicode-bidi:plaintext}
.mr{border-radius:12px;background:var(--prisoft);padding:9px 12px;font-size:14px}.mr p{white-space:pre-wrap;overflow-wrap:anywhere;margin-top:2px}
.ma{display:flex;flex-wrap:wrap;gap:8px;align-items:flex-start}.ma .btn{margin:0}.ma .ib{width:38px;height:38px}
.ma form{margin:0}.rp{flex-basis:100%}.rp summary{list-style:none;cursor:pointer;display:inline-flex}.rp summary::-webkit-details-marker{display:none}
.rp[open] summary{margin-bottom:10px}.rp .i{width:16px;height:16px}
.cl li.ad{background:var(--prisoft);border-color:transparent}.cl .nh{flex-wrap:wrap}.cl .nh b{font-size:14px}
.cs{display:flex;flex-wrap:wrap;gap:6px 16px;margin-top:10px;font-size:13px;color:var(--mut)}.cs b{color:var(--ink);font-size:15px}
.nx{margin-top:6px;white-space:pre-wrap;overflow-wrap:anywhere}.nr{font-size:12.5px;margin-top:4px}
.cq{margin-top:6px;padding:4px 10px;border-inline-start:3px solid var(--pri);border-radius:6px;background:var(--card);font-size:12.5px;color:var(--mut);overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.cq b{color:var(--ink);font-weight:600}
.cv{margin-top:6px;font-size:12.5px;color:var(--mut)}.cv summary{display:inline-flex;align-items:center;gap:5px;min-height:28px;cursor:pointer;list-style:none}
.cv summary::-webkit-details-marker{display:none}.cv summary .i{width:15px;height:15px}.cv p{margin-top:2px;line-height:1.8;color:var(--ink)}
.g2{display:grid;gap:12px;margin-top:12px}.g2 .card{margin:0}
.ph{display:flex;gap:12px;align-items:center}
.b{display:inline-flex;gap:6px;align-items:center;font-size:12.5px;font-weight:600}
.b::before{content:"";width:7px;height:7px;border-radius:50%;background:currentColor}
.b.on{color:var(--pri)}.b.off{color:var(--bad)}
.tag{margin-inline-start:auto;background:var(--prisoft);color:var(--pri);border-radius:99px;padding:2px 11px;font-size:12.5px;font-weight:600;white-space:nowrap}
.hint{display:flex;gap:8px;align-items:flex-start;font-size:13px;color:var(--mut);margin:14px 0 16px}
.hint .i{width:16px;height:16px;margin-top:3px}
.lk{display:block;direction:ltr;text-align:left;word-break:break-all;font:500 13px/1.75 var(--mono);background:var(--soft);border:1px dashed var(--dash);border-radius:12px;padding:12px 14px;margin-top:14px;-webkit-user-select:all;user-select:all}
.da{display:flex;gap:10px;margin-top:20px}.da .btn{flex:1}
.lk + .da{margin-top:12px}
.notes{list-style:none;padding:0;margin-top:20px;display:grid;gap:10px;color:var(--mut);font-size:14px}
.notes li{display:flex;gap:10px;align-items:flex-start}
.notes .i{width:18px;height:18px;margin-top:3px;color:var(--pri)}

/* ---- dialogs: sheets rise from the bottom on phones ---- */
dialog{border:0;padding:0;background:var(--card);color:var(--ink);box-shadow:var(--pop);max-height:calc(100vh - 24px);overflow:auto}
dialog::backdrop{background:rgba(6,14,13,.55)}
dialog[open]{animation:pop .22s cubic-bezier(.2,.8,.2,1)}
.ask{width:calc(100vw - 32px);max-width:420px;margin:12vh auto auto;border-radius:20px}
.sheet{width:100%;max-width:100%;margin:auto 0 0;border-radius:22px 22px 0 0;padding-bottom:var(--sb)}
.sheet[open]{animation:rise .26s cubic-bezier(.2,.8,.2,1)}
@keyframes rise{from{transform:translateY(100%)}}
@keyframes pop{from{transform:translateY(12px);opacity:0}}
.grab{width:38px;height:4px;border-radius:9px;background:var(--dash);margin:9px auto 0}
.dg{padding:20px 18px 18px}
.dg h3{font-size:18px}
.shh{display:flex;gap:12px;align-items:center;padding:12px 16px 14px;border-bottom:1px solid var(--line)}
.shh div:nth-child(2){min-width:0;flex:1}
.shh h3{overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.shh bdi{display:block;font:500 13px/1.5 var(--mono);color:var(--mut);direction:ltr;text-align:right}
.shl{display:grid;padding:6px 8px 10px}
.shl button{display:flex;gap:13px;align-items:center;width:100%;min-height:52px;padding:6px 10px;border:0;border-radius:12px;background:none;font-size:15.5px;font-weight:500;text-align:start}
.shl button:hover{background:var(--soft)}
.shl a{display:flex;gap:13px;align-items:center;width:100%;min-height:52px;padding:6px 10px;border-radius:12px;color:inherit;text-decoration:none;font-size:15.5px;font-weight:500}
.shl a:hover{background:var(--soft)}.shl a .i{color:var(--mut)}
.shl button .i{color:var(--mut)}
.shl small{display:block;font-size:12.5px;font-weight:400;line-height:1.5;color:var(--mut)}
.shl hr{border:0;border-top:1px solid var(--line);margin:6px 10px}
.shl .del button,.shl .del button .i{color:var(--bad)}
.big{display:block;margin-top:16px;padding:22px 8px;border:1.5px dashed var(--dash);border-radius:14px;background:var(--soft);text-align:center;direction:ltr;font:700 clamp(19px,6.2vw,26px)/1 var(--mono);letter-spacing:.06em;-webkit-user-select:all;user-select:all}
.toasts{position:fixed;inset-inline:0;bottom:calc(var(--nav) + var(--sb) + 14px);z-index:99;display:flex;flex-direction:column;align-items:center;gap:8px;padding:0 16px;pointer-events:none}
.toast{background:var(--ink);color:var(--card);padding:10px 18px;border-radius:12px;font-weight:500;font-size:14px;box-shadow:var(--pop);animation:pop .2s}
.toast.out{opacity:0;transition:opacity .3s}
.toast.bad,.toast.warn{pointer-events:auto;max-width:520px;line-height:1.6}.toast.bad{background:var(--bad);color:var(--badk)}
/* the pieces of the page that come and change by themselves */
[data-b]:not(.panel):not(.setb){display:contents}.noshare [data-share]{display:none!important}
/* a row out of view costs nothing until it comes into it: a long list opens and changes as quickly as a short one */
.u,.msg,.nl>li{content-visibility:auto;contain-intrinsic-size:58px;contain-intrinsic-size:auto 58px}
.msg{contain-intrinsic-size:380px;contain-intrinsic-size:auto 380px}.nl>li{contain-intrinsic-size:165px;contain-intrinsic-size:auto 165px}
.gone{opacity:0;transform:scale(.98);transition:opacity .16s,transform .16s;pointer-events:none}
.sk{height:84px;margin-top:16px;border-radius:16px;border:1px solid var(--line);background:linear-gradient(100deg,var(--card) 40%,var(--soft) 50%,var(--card) 60%) 0/220% 100%;animation:sk 1.2s linear infinite}
.sk + .sk{height:150px;margin-top:12px}.setb .sk{margin:0;height:56px}@keyframes sk{from{background-position:130% 0}to{background-position:-90% 0}}
.err{margin-top:14px;padding:10px 12px;border-radius:12px;background:var(--badsoft);color:var(--bad);font-size:14px;line-height:1.6}
.ub>.wait{color:var(--mut);font-size:14px}.ckl small{color:var(--mut)}

/* ---- wider screens ---- */
@media(min-width:420px){.add .wd{display:inline}}
@media(min-width:600px){
.eng{grid-template-columns:1fr 1fr}
.sheet{width:420px;margin:auto;border-radius:20px;padding-bottom:0}
.sheet[open]{animation-name:pop}
.ask{margin:auto}
.grab{display:none}
.shh{padding-top:16px}
.lk + .da .btn{flex:none}
}
@media(min-width:700px){.list{grid-template-columns:repeat(auto-fill,minmax(330px,1fr));align-items:start;gap:12px}}
@media(min-width:800px){.g2{grid-template-columns:1fr 1fr}.pad{padding:22px}}
@media(min-width:900px){
.wrap{padding-inline:24px}
.topin{min-height:64px}
.nav{position:static;gap:4px;margin-inline-start:20px;padding:0;border:0;background:none;overflow:visible}
.nav button{flex:none;flex-direction:row;gap:8px;height:40px;padding:0 14px;border-radius:10px;font-size:14.5px}
.nav .i{width:19px;height:19px}
.nav [aria-current]{background:var(--prisoft)}
.nav [aria-current]::before{display:none}
.nav .dot{position:static;margin-inline-start:-2px;box-shadow:none}
.nav .cnt{position:static;box-shadow:none}
main{padding-bottom:56px}
.toasts{bottom:24px}
.hero{display:grid;grid-template-columns:minmax(0,1fr) minmax(0,1.15fr);align-items:center;gap:0 30px;padding:22px 26px;margin-top:22px}
.hm{grid-template-columns:1fr 1fr}
.kp{margin:0;border-top:0;border-inline-start:1px solid var(--heroline)}
.kp div{padding:6px 0;padding-inline-start:22px}
.kp div:nth-child(1),.kp div:nth-child(3){padding-inline-start:26px}
.kp dd{font-size:24px}
.tb{padding-top:14px}
.search{max-width:420px}
.add{margin-inline-start:auto}
}
/* wide enough for the four money tiles in one row: they get the wider side (the stats beside them are five) */
@media(min-width:1100px){.hero{grid-template-columns:minmax(0,1.25fr) minmax(0,1fr)}.hm{grid-template-columns:repeat(4,minmax(0,1fr))}}
@media(prefers-reduced-motion:reduce){*{transition:none!important;animation:none!important}}
</style></head><body>
<svg width="0" height="0" style="position:absolute" aria-hidden="true"><defs>
<symbol id="i-moon" viewBox="0 0 24 24"><path d="M21 12.79A9 9 0 1 1 11.21 3 7 7 0 0 0 21 12.79z"/></symbol>
<symbol id="i-sun" viewBox="0 0 24 24"><circle cx="12" cy="12" r="5"/><path d="M12 1v2M12 21v2M4.22 4.22l1.42 1.42M18.36 18.36l1.42 1.42M1 12h2M21 12h2M4.22 19.78l1.42-1.42M18.36 5.64l1.42-1.42"/></symbol>
<symbol id="i-out" viewBox="0 0 24 24"><path d="M9 21H5a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2h4M16 17l5-5-5-5M21 12H9"/></symbol>
<symbol id="i-search" viewBox="0 0 24 24"><circle cx="11" cy="11" r="8"/><path d="m21 21-4.35-4.35"/></symbol>
<symbol id="i-plus" viewBox="0 0 24 24"><path d="M12 5v14M5 12h14"/></symbol>
<symbol id="i-more" viewBox="0 0 24 24"><circle cx="12" cy="5" r="1"/><circle cx="12" cy="12" r="1"/><circle cx="12" cy="19" r="1"/></symbol>
<symbol id="i-copy" viewBox="0 0 24 24"><rect x="9" y="9" width="13" height="13" rx="2"/><path d="M5 15H4a2 2 0 0 1-2-2V4a2 2 0 0 1 2-2h9a2 2 0 0 1 2 2v1"/></symbol>
<symbol id="i-phone" viewBox="0 0 24 24"><rect x="5" y="2" width="14" height="20" rx="2"/><path d="M12 18h.01"/></symbol>
<symbol id="i-reset" viewBox="0 0 24 24"><path d="M1 4v6h6"/><path d="M3.51 15a9 9 0 1 0 2.13-9.36L1 10"/></symbol>
<symbol id="i-trash" viewBox="0 0 24 24"><path d="M3 6h18M19 6l-1 14a2 2 0 0 1-2 2H8a2 2 0 0 1-2-2L5 6m3 0V4a2 2 0 0 1 2-2h4a2 2 0 0 1 2 2v2"/></symbol>
<symbol id="i-chev" viewBox="0 0 24 24"><path d="m6 9 6 6 6-6"/></symbol>
<symbol id="i-clock" viewBox="0 0 24 24"><circle cx="12" cy="12" r="9"/><path d="M12 7v5l3 2"/></symbol>
<symbol id="i-sliders" viewBox="0 0 24 24"><path d="M4 21v-7M4 10V3M12 21v-9M12 8V3M20 21v-5M20 12V3M1 14h6M9 8h6M17 16h6"/></symbol>
<symbol id="i-users" viewBox="0 0 24 24"><path d="M17 21v-2a4 4 0 0 0-4-4H5a4 4 0 0 0-4 4v2"/><circle cx="9" cy="7" r="4"/><path d="M23 21v-2a4 4 0 0 0-3-3.87M16 3.13a4 4 0 0 1 0 7.75"/></symbol>
<symbol id="i-key" viewBox="0 0 24 24"><circle cx="7.5" cy="15.5" r="5.5"/><path d="m11.4 11.6 9.6-9.6M17 6l3 3M14 9l2 2"/></symbol>
<symbol id="i-code" viewBox="0 0 24 24"><path d="M16 18l6-6-6-6M8 6l-6 6 6 6"/></symbol>
<symbol id="i-link" viewBox="0 0 24 24"><path d="M10 13a5 5 0 0 0 7.54.54l3-3a5 5 0 0 0-7.07-7.07l-1.72 1.71"/><path d="M14 11a5 5 0 0 0-7.54-.54l-3 3a5 5 0 0 0 7.07 7.07l1.71-1.71"/></symbol>
<symbol id="i-share" viewBox="0 0 24 24"><path d="M4 12v8a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2v-8M16 6l-4-4-4 4M12 2v13"/></symbol>
<symbol id="i-edit" viewBox="0 0 24 24"><path d="M12 20h9"/><path d="M16.5 3.5a2.12 2.12 0 0 1 3 3L7 19l-4 1 1-4z"/></symbol>
<symbol id="i-check" viewBox="0 0 24 24"><path d="M20 6 9 17l-5-5"/></symbol>
<symbol id="i-x" viewBox="0 0 24 24"><path d="M18 6 6 18M6 6l12 12"/></symbol>
<symbol id="i-eye" viewBox="0 0 24 24"><path d="M1 12s4-8 11-8 11 8 11 8-4 8-11 8-11-8-11-8z"/><circle cx="12" cy="12" r="3"/></symbol>
<symbol id="i-sort" viewBox="0 0 24 24"><path d="M3 6h18M6 12h12M10 18h4"/></symbol><symbol id="i-chart" viewBox="0 0 24 24"><path d="M4 4v16h16M8 15l3.5-4 3 2.5L20 7"/></symbol>
<symbol id="i-alert" viewBox="0 0 24 24"><path d="M10.29 3.86 1.82 18a2 2 0 0 0 1.71 3h16.94a2 2 0 0 0 1.71-3L13.71 3.86a2 2 0 0 0-3.42 0zM12 9v4M12 17h.01"/></symbol>
<symbol id="i-lock" viewBox="0 0 24 24"><rect x="3" y="11" width="18" height="11" rx="2"/><path d="M7 11V7a5 5 0 0 1 10 0v4"/></symbol>
<symbol id="i-msg" viewBox="0 0 24 24"><path d="M21 15a2 2 0 0 1-2 2H7l-4 4V5a2 2 0 0 1 2-2h14a2 2 0 0 1 2 2z"/></symbol>
<symbol id="i-chat" viewBox="0 0 24 24"><path d="M14 9a2 2 0 0 1-2 2H6l-4 4V4a2 2 0 0 1 2-2h8a2 2 0 0 1 2 2z"/><path d="M18 9h2a2 2 0 0 1 2 2v11l-4-4h-6a2 2 0 0 1-2-2v-1"/></symbol>
<symbol id="i-bell" viewBox="0 0 24 24"><path d="M18 8A6 6 0 0 0 6 8c0 7-3 9-3 9h18s-3-2-3-9M13.73 21a2 2 0 0 1-3.46 0"/></symbol>
<symbol id="i-shield" viewBox="0 0 24 24"><path d="M12 22s8-4 8-10V5l-8-3-8 3v7c0 6 8 10 8 10z"/></symbol>
<symbol id="i-home" viewBox="0 0 24 24"><path d="M3 11 12 4l9 7"/><path d="M5.5 9.5V20h4.5v-5.5h4V20h4.5V9.5"/></symbol>
<symbol id="i-bot" viewBox="0 0 24 24"><circle cx="12" cy="12" r="9.5"/><path d="M9 10.4v3.2M15 10.4v3.2"/></symbol>
<symbol id="i-gift" viewBox="0 0 24 24"><path d="M20 12v10H4V12M2 7h20v5H2zM12 22V7M12 7H7.5a2.5 2.5 0 0 1 0-5C11 2 12 7 12 7zM12 7h4.5a2.5 2.5 0 0 0 0-5C13 2 12 7 12 7z"/></symbol>
</defs></svg>

<div class="ldbar" aria-hidden="true"></div><div class="ldpill" role="status" aria-live="polite">جارٍ التنفيذ…</div>
<header class="top"><div class="wrap topin">
<div class="brand"><div class="logo" aria-hidden="true">ق</div><div><b>لوحة التحكّم</b><small>رموز الدخول والمفاتيح</small></div></div>
<nav class="nav" aria-label="أقسام اللوحة">
<button type="button" data-t="users" aria-current="page">{{ic('users')}}<span>المستخدمون</span></button>
<button type="button" data-t="keys">{{ic('key')}}<span>المفاتيح</span><i class="dot" data-d="keys" title="لا يوجد مفتاح للكاتب الحالي" hidden></i></button>
<button type="button" data-t="notices">{{ic('bell')}}<span>التنبيهات</span></button>
<button type="button" data-t="chat">{{ic('chat')}}<span>الدردشة</span><i class="dot" data-d="chat" title="الدردشة متوقفة" hidden></i></button>
<button type="button" data-t="support">{{ic('msg')}}<span>الرسائل</span><i class="cnt" data-c="support" hidden></i></button>
<button type="button" data-t="failures">{{ic('alert')}}<span>الأعطال</span><i class="cnt" data-c="failures" hidden></i></button>
<button type="button" data-t="script">{{ic('code')}}<span>السكربت</span><i class="dot" data-d="script" title="تحديث جاهز للنشر" hidden></i></button>
<button type="button" data-t="link">{{ic('link')}}<span>الربط</span><i class="dot" data-d="link" title="لم تُنزَّل نسخة احتياطية بعد" hidden></i></button>
</nav>
<div class="acts"><button class="ib th" id="th" type="button" aria-label="تبديل المظهر"><span class="m">{{ic('moon')}}</span><span class="s">{{ic('sun')}}</span></button>
<form method="post" action="/{{admin}}/logout" data-full><button class="ib" aria-label="تسجيل الخروج" title="تسجيل الخروج">{{ic('out')}}</button></form></div>
</div></header>

<main class="wrap">
{% if flash %}<div class="note fl-{{flash.kind}}" id="say" role="status">{{ic('alert' if flash.kind != 'ok' else 'check')}}<p>{{flash.text}}</p></div>{% endif %}
{% for name in tabs %}<section class="panel{{ ' on' if name == top.tab else '' }}" id="p-{{name}}" data-b="{{name}}">{% if name == top.tab %}{{ section|safe }}{% endif %}</section>
{% endfor %}</main>

<dialog id="sheet" class="sheet" aria-labelledby="sh-name"><div class="grab"></div>
<div class="shh"><div class="av" id="sh-av" aria-hidden="true"></div><div><h3 id="sh-name"></h3><bdi id="sh-code"></bdi></div><button type="button" class="ib" data-close aria-label="إغلاق">{{ic('x')}}</button></div>
<div class="shl">
<button type="button" id="sh-copy" data-copy="" data-close>{{ic('copy')}}نسخ الرمز</button>
<button type="button" id="sh-share" data-share="" data-close>{{ic('share')}}مشاركة الرمز</button>
<button type="button" id="sh-rename">{{ic('edit')}}تعديل الاسم</button>
<form id="sh-bot" method="post" action="/{{admin}}/code/bot" data-want="u:*"><input type="hidden" name="id"><input type="hidden" name="on" value="1"><button>{{ic('bot')}}<span id="sh-bot-t">تفعيل البوت</span></button></form>
<form id="sh-release" method="post" action="/{{admin}}/code/release" data-want="u:*,sum" data-title="تحرير الأجهزة؟" data-confirm="يخرج الرمز من كل جوال دخل به، ويدخل صاحبه من جديد على الجوال الذي يريده." data-yes="تحرير الأجهزة" data-toast="تم تحرير الأجهزة"><input type="hidden" name="id"><button>{{ic('phone')}}<span>تحرير الأجهزة<small>يخرج من كل جوالاته، ليدخل من جديد على ما يريد</small></span></button></form>
<form id="sh-pay" method="post" action="/{{admin}}/code/pay" data-want="u:*,sum" data-toast="تم تغيير نوع الدفع"><input type="hidden" name="id"><input type="hidden" name="pay" value="prepaid"><button>{{ic('key')}}<span id="sh-pay-t">تحويل إلى دفع مسبق</span></button></form>
<button type="button" id="sh-bal">{{ic('plus')}}<span>إضافة رصيد<small>تجريبي أو شحن، ويُخصم حسب أسعار الخدمات</small></span></button>
<button type="button" id="sh-free">{{ic('gift')}}<span>خدمات مجانية<small id="sh-free-t">اختر ما يكون مجانيًا لهذا المستخدم وحده</small></span></button>
<button type="button" id="sh-own">{{ic('sliders')}}<span>سعر خاص<small id="sh-own-t">سعر لهذا المستخدم وحده بدل السعر العام</small></span></button>
<a id="sh-an" href="/{{admin}}/analytics">{{ic('chart')}}<span>التحليلات<small>نشاطه ودخله بالرسوم البيانية</small></span></a>
<button type="button" id="sh-pw">{{ic('lock')}}<span>تعيين كلمة سر جديدة<small>لصاحب حساب نسي كلمة سره</small></span></button>
<form id="sh-reset" method="post" action="/{{admin}}/code/reset-cost" data-want="u:*,sum" data-title="تصفير التكلفة؟" data-confirm="سيُصفَّر عدّاد التعليقات والتكلفة لهذا المستخدم فقط، ويبقى محسوبًا في «منذ البداية» أعلى الصفحة." data-yes="تصفير التكلفة" data-kind="danger" data-toast="تم تصفير التكلفة"><input type="hidden" name="id"><button>{{ic('reset')}}تصفير التكلفة</button></form>
<hr>
<form class="del" method="post" action="/{{admin}}/code/delete" data-want="sum" data-gone="u" data-title="حذف المستخدم؟" data-confirm="يُحذف رمزه نهائيًا وتُفقد إحصائياته، ولا يمكن التراجع." data-yes="حذف المستخدم" data-kind="danger" data-toast="تم حذف المستخدم"><input type="hidden" name="id"><button>{{ic('trash')}}حذف المستخدم</button></form>
</div></dialog>

<dialog id="nu" class="ask" aria-labelledby="nu-t"><form class="dg" method="post" action="/{{admin}}/code/new" data-want="new,sum"><h3 id="nu-t">إضافة مستخدم</h3><p class="mut">يُنشأ له رمز دخول فريد تعطيه إيّاه.</p>
<label class="l" for="nu-l">اسم المستخدم <small>(اختياري)</small></label><input id="nu-l" name="label" maxlength="40" placeholder="مثال: أحمد" autocomplete="off" enterkeyhint="done">
<div class="da"><button type="button" class="btn ghost" data-close>إلغاء</button><button class="btn">إضافة المستخدم</button></div></form></dialog>

<dialog id="mv" class="ask" aria-labelledby="mv-t"><form class="dg" method="post" action="/{{admin}}/move" data-want="link" data-long>
<h3 id="mv-t">ربط التطبيقات بهذا الخادم</h3>
<p class="mut">تنتقل كل التطبيقات إلى هذا الخادم. تأكّد من عنوانه: هو ما تكتبه في المتصفح لتفتح هذه اللوحة.</p>
<label class="l" for="mv-host">عنوان هذا الخادم</label><input id="mv-host" name="host" dir="ltr" value="{{this_host}}" data-keep required autocomplete="off" autocapitalize="off" spellcheck="false">
<label class="l" for="mv-pw">كلمة مرور لوحة التحكّم <small>(نفس كلمة مرور الخادم القديم)</small></label>
<div class="pw"><input id="mv-pw" type="password" name="password" required autocomplete="current-password"><button type="button" class="eye" data-eye aria-label="إظهار كلمة المرور" aria-pressed="false">{{ic('eye')}}</button></div>
<label class="ckl"><input type="checkbox" name="confirm" value="1" required> أؤكد نقل كل التطبيقات إلى هذا الخادم</label>
<div class="da"><button class="btn" type="submit">{{ic('link')}}ربط</button><button class="btn ghost" type="button" data-close>إلغاء</button></div>
</form></dialog>
<dialog id="bal" class="ask" aria-labelledby="bal-t"><form class="dg" method="post" action="/{{admin}}/code/balance" data-want="u:*,sum" data-toast="تم تحديث الرصيد"><input type="hidden" name="id"><h3 id="bal-t">إضافة رصيد</h3><p class="mut" id="bal-now"></p>
<label class="l" for="bal-a">المبلغ بالدولار <small>(بإشارة سالب للخصم)</small></label><input id="bal-a" class="fs" name="amount" dir="ltr" inputmode="decimal" autocomplete="off" placeholder="2.00" required>
<label class="l" for="bal-n">الوصف <small>(اختياري)</small></label><input id="bal-n" class="fs" name="note" maxlength="60" autocomplete="off" placeholder="رصيد تجريبي">
<div class="da"><button type="button" class="btn ghost" data-close>إلغاء</button><button class="btn">إضافة</button></div></form></dialog>
<dialog id="fre" class="ask" aria-labelledby="fre-t"><form class="dg" method="post" action="/{{admin}}/code/free" data-want="u:*,sum" data-toast="تم حفظ الخدمات المجانية"><input type="hidden" name="id"><h3 id="fre-t">خدمات مجانية</h3><p class="mut" id="fre-for"></p>
<div class="frg">{% for k in ['repost', 'like', 'bookmark', 'comment'] %}<label class="opt"><input type="checkbox" name="{{k}}" value="1"><span><b>{{svc[k]}}</b><small data-gp="{{k}}"></small></span><span class="ck">{{ic('check')}}</span></label>{% endfor %}</div>
<p class="mut frh">لا يُخصم ثمنها من رصيده ولا تُحسب في تكلفته، وتبدأ مهمة بها وحدها ولو كان رصيده صفرًا. ما حُسب قبل ذلك يبقى كما هو.</p>
<div class="da"><button type="button" class="btn ghost" data-close>إلغاء</button><button class="btn">حفظ</button></div></form></dialog>
<dialog id="own" class="ask" aria-labelledby="own-t"><form class="dg" method="post" action="/{{admin}}/code/prices" data-want="u:*,sum" data-toast="تم حفظ السعر الخاص"><input type="hidden" name="id"><h3 id="own-t">سعر خاص</h3><p class="mut" id="own-for"></p>
<div class="prg owg">{% for k in ['comment', 'like', 'repost', 'bookmark'] %}<label class="prf"><span>{{svc[k]}} <small class="owa">العام <bdi dir="ltr" data-gpv="{{k}}"></bdi></small></span><input class="fs" name="{{k}}" dir="ltr" inputmode="decimal" autocomplete="off"></label>{% endfor %}</div>
<p class="mut frh">اتركه فارغًا ليدفع السعر العام، و0 يجعلها مجانية له. يبقى سعره هذا ولو غيّرت السعر العام، ويُطبَّق من الآن؛ ما حُسب قبله يبقى كما هو.</p>
<div class="da"><button type="button" class="btn ghost" data-close>إلغاء</button><button class="btn">حفظ</button></div></form></dialog>
<dialog id="pwd" class="ask" aria-labelledby="pwd-t"><form class="dg" method="post" action="/{{admin}}/code/password" data-want="u:*" data-toast="تم تعيين كلمة السر"><input type="hidden" name="id"><h3 id="pwd-t">كلمة سر جديدة</h3><p class="mut" id="pwd-for"></p>
<label class="l" for="pwd-p">كلمة السر الجديدة <small>(6 أحرف على الأقل)</small></label><input id="pwd-p" class="fs" name="password" dir="ltr" minlength="6" maxlength="128" autocomplete="new-password" required>
<div class="da"><button type="button" class="btn ghost" data-close>إلغاء</button><button class="btn">حفظ</button></div></form></dialog>
<dialog id="rn" class="ask" aria-labelledby="rn-t"><form class="dg" method="post" action="/{{admin}}/code/rename" data-want="u:*" data-toast="تم حفظ الاسم"><input type="hidden" name="id"><h3 id="rn-t">تعديل الاسم</h3><p class="mut">الاسم يظهر لك وحدك في هذه اللوحة، والرمز لا يتغيّر.</p>
<label class="l" for="rn-l">اسم المستخدم</label><input id="rn-l" name="label" maxlength="40" autocomplete="off" enterkeyhint="done">
<div class="da"><button type="button" class="btn ghost" data-close>إلغاء</button><button class="btn">حفظ الاسم</button></div></form></dialog>

<dialog id="rd" class="sheet" aria-labelledby="rd-h"><div class="grab"></div><div class="dg"><h3 id="rd-h">الرمز جاهز</h3><p class="mut" id="rd-t">أعطِ هذا الرمز للمستخدم ليفتح به التطبيق. يرتبط الرمز بأول جوال يُدخَل فيه.</p>
<bdi class="big" id="rd-code"></bdi>
<div class="da"><button type="button" class="btn ghost" id="rd-share" data-share="" data-close>{{ic('share')}}مشاركة</button><button type="button" class="btn" id="rd-copy" data-copy="" data-close>{{ic('copy')}}نسخ الرمز</button></div></div></dialog>

<dialog id="cf" class="sheet" aria-labelledby="cft"><div class="grab"></div><div class="dg"><h3 id="cft"></h3><p class="mut" id="cfm"></p><div class="da"><button type="button" class="btn ghost" data-close>إلغاء</button><button type="button" class="btn" id="cfok">تأكيد</button></div></div></dialog>
<div class="toasts" aria-live="polite"></div>

<script>
(function(){
var D=document,R=D.documentElement,P='/{{admin}}',T={{ top|tojson }},
$=function(s,r){return(r||D).querySelector(s)},
$$=function(s,r){return[].slice.call((r||D).querySelectorAll(s))},
NOW=Date.now();
function lget(k){try{return localStorage.getItem(k)}catch(e){return null}}
function lset(k,v){try{localStorage.setItem(k,v)}catch(e){}}
function sget(k){try{return sessionStorage.getItem(k)}catch(e){return null}}
function sset(k,v){try{v==null?sessionStorage.removeItem(k):sessionStorage.setItem(k,v)}catch(e){}}
/* a value left for the very next page load only (it is dropped if that load comes late) */
function leave(k,v){sset(k,Date.now()+'|'+v)}
function take(k){var v=sget(k);if(v==null)return null;sset(k);var at=v.indexOf('|');return NOW-(+v.slice(0,at))<15000?v.slice(at+1):null}
/* a word for the owner: it goes by itself; a warning, or what went wrong, stays longer (or until it is tapped) */
function toast(m,kind){var t=D.createElement('div'),end=function(){t.classList.add('out');setTimeout(function(){t.remove()},300)};
t.className='toast'+(kind?' '+kind:'');t.textContent=m;$('.toasts').appendChild(t);if(kind)t.onclick=end;setTimeout(end,kind?12000:Math.max(2400,m.length*60))}

/* ---- the panel's answers ----
   The page comes with its frame and the open section; the other sections follow once it shows. A change is sent by
   itself, and what comes back is the pieces of the page that changed. */
var T0=T.v,asked=0,used=Date.now(),waiting=0,slow1,slow2,pill=$('.ldpill');
/* the loading bar, for what takes a while (and its words, for what takes longer) */
function wait(d){waiting+=d;clearTimeout(slow1);clearTimeout(slow2);if(waiting>0){slow1=setTimeout(function(){R.classList.add('loading')},180);slow2=setTimeout(function(){R.classList.add('slow')},1100)}
else{waiting=0;R.classList.remove('loading');R.classList.remove('slow');pill.textContent='جارٍ التنفيذ…'}}
/* one request. A change whose answer was lost on the way is sent again with the same number: the server does it once */
function ask(url,o){o=o||{};return new Promise(function(done,fail){
var no=++asked,left=o.big?1:3,once=o.body?Date.now().toString(36)+Math.random().toString(36).slice(2,12):'';
(function go(){var x=new XMLHttpRequest();left--;x.open(o.body?'POST':'GET',P+url);x.setRequestHeader('X-Panel','1');
if(once)x.setRequestHeader('X-Once',once);if(o.want!=null)x.setRequestHeader('X-Want',o.want);if(!o.big)x.timeout=25000;
if(o.up&&x.upload)x.upload.onprogress=function(e){if(e.lengthComputable)o.up(e.loaded/e.total)};
x.onload=function(){used=Date.now();if(x.status===401||(x.status===200&&/html/.test(x.getResponseHeader('Content-Type')||''))){location.reload();return}
var j=null;try{j=JSON.parse(x.responseText)}catch(e){}
if(j&&typeof j==='object'){j.no=no;done(j)}else if(left>0&&x.status>=500)setTimeout(go,700);else fail(x.status)};
x.onerror=x.ontimeout=function(){if(left>0)setTimeout(go,left>1?350:1500);else fail(0)};x.send(o.body||null)})()})}
/* a connection to the server that waited long is closed; one is opened as the owner reaches for something, before the tap that needs it */
function warm(){if(Date.now()-used>60000){used=Date.now();var x=new XMLHttpRequest();x.open('GET',P+'/parts');x.setRequestHeader('X-Panel','1');x.send()}}

/* the pieces of the page, by name: what to do when one comes, when each came, and what was taken away meanwhile */
var BOOT={},got={},dead={},of={},changes=0,here='',chatAll=false,
LIST={notices:'.nl>li',chat:'.cl>li',support:'.msg',failures:'.msg'};
/* whether an answer is the newest for this piece (one that was asked for before what is here, and comes late, is not) */
function newest(n,no){if(of[n]>no)return false;of[n]=no;return true}
function box(n){return $('[data-b="'+n+'"]')}
/* where a thing is in its piece, to find it again in the new one */
function mark(i){if(i.id)return i.id;var f=i.form;
if(f&&i.name)return f.getAttribute('action')+'|'+(($('input[name=id]',f)||{}).value||'')+'|'+i.name+'|'+(/^(radio|checkbox)$/.test(i.type)?i.value:'');
var a=i.closest('[id]');return(a?a.id:'')+'|'+$$(i.tagName,a||D).indexOf(i)}
function marks(s,b){var m={};$$(s,b).forEach(function(i){m[mark(i)]=i});return m}
/* whether something was written or chosen in a field */
function typed(i){if(i.type==='hidden')return false;if(i.type==='file')return i.files.length>0;if(/^(radio|checkbox)$/.test(i.type))return i.checked!==i.defaultChecked;
if(i.tagName==='SELECT')return i.selectedIndex!==Math.max(0,[].findIndex.call(i.options,function(o){return o.defaultSelected}));return i.value!==i.defaultValue}
/* what is being written in a piece goes on in the one that takes its place (all but what is in the form just sent) */
function held(a,from){var act=D.activeElement;return $$('input,textarea,select',a).filter(function(i){return !(from&&i.form===from)&&(i===act||typed(i))}).map(function(i){return{k:mark(i),i:i,act:i===act}})}
function hand(list,b){if(!list.length)return;var m=marks('input,textarea,select',b);list.forEach(function(h){var i=m[h.k];if(i&&i!==h.i&&i.type===h.i.type)i.parentNode.replaceChild(h.i,i)})}
function focus(list,b){list.forEach(function(h){if(h.act&&b.contains(h.i))h.i.focus({preventScroll:true})})}
/* the rows at the top of the screen (and how tall each row is), and back to where they were on it once the list is there anew */
function rowsOf(b){return $$('.u,.msg,.nl>li',b)}
function nameOf(x){return x.dataset.id||x.id}
function spot(b){var l=window.pageYOffset>0?rowsOf(b):[],s=l.length&&getComputedStyle(l[0]),was={h:{},top:[]};
if(!s||!l[0].offsetParent)return null;was.pad=parseFloat(s.paddingTop)+parseFloat(s.paddingBottom)+parseFloat(s.borderTopWidth)+parseFloat(s.borderBottomWidth);
l.forEach(function(x){var r=x.getBoundingClientRect(),k=nameOf(x);was.h[k]=r.height;if(r.height&&r.bottom>70&&was.top.length<4)was.top.push({k:k,y:r.top})});return was}
function unspot(was,b){if(!was)return;var l=rowsOf(b),at={};l.forEach(function(x){var k=nameOf(x),h=was.h[k];at[k]=x;if(h)x.style.containIntrinsicSize='auto '+(h-was.pad)+'px'});
for(var i=0;i<was.top.length;i++){var x=at[was.top[i].k];if(x){window.scrollBy(0,x.getBoundingClientRect().top-was.top[i].y);return}}}
/* a new piece in place of the old: what was open in it stays open, and what was being written stays */
function put(n,html,from){var b=box(n);if(!b)return;got[n]=Date.now();if(b._h===html)return;
var open=$$('details',b).filter(function(d){return d.open}).map(mark),kept=held(b,from),top=spot(b),
cards=$$('.u.open',b).map(function(u){return u.dataset.id});
b._h=html;b.innerHTML=html;
if(open.length){var ds=marks('details',b);open.forEach(function(k){if(ds[k])ds[k].open=true})}
hand(kept,b);focus(kept,b);
Object.keys(dead).forEach(function(k){var x=D.getElementById(k);if(x&&b.contains(x))x.remove()});
if(BOOT[n])BOOT[n](b);
cards.forEach(function(id){var u=row(id);if(u)setOpen(u,true)});unspot(top,b)}
/* a row, a message or a failure as it is now, in place of what it was: what was open in it stays open, a log already here stays */
function renew(a,html,from){var t=D.createElement('div');t.innerHTML=html;var n=t.firstElementChild,was=$$('details',a),kept=held(a,from),at=$$('button,.who',a).indexOf(D.activeElement);
$$('details',n).forEach(function(d,i){var o=was[i];if(!o||!o.open||o.className!==d.className||(from&&o.contains(from)))return;if(o.classList.contains('rp')||(o.dataset.src&&o.dataset.done))d.parentNode.replaceChild(o,d);else d.open=true});
hand(kept,n);
return {is:n,now:function(){focus(kept,n);if(at>=0&&$$('button,.who',n)[at])$$('button,.who',n)[at].focus({preventScroll:true})}}}
/* what came with an answer: the numbers on the top bar, and the pieces (of another version of the page: it is loaded again) */
function apply(j,from){if(j.reload||(j.top&&j.top.v!==T0)){location.reload();return}
if(j.top&&newest('top',j.no))tops(j.top);var p=j.pieces||{};Object.keys(p).forEach(function(n){if(!newest(n,j.no))return;
var a=/^[mf]:/.test(n)?D.getElementById(n.charAt(0)+n.slice(2)):box(n.split(':')[0]);
if(pending&&a&&a.contains(pending))hold[n]=p[n];else place(n,p[n],from)})}
function place(n,v,from){var id=n.slice(2);
if(n==='bodies'){bodies=v;got.bodies=Date.now();$$('.u.open').forEach(function(u){fill(u,true)})}
else if(n==='new')fresh(v);
else if(n.slice(0,2)==='u:')card(id,v);
else if(/^[mf]:/.test(n)){var a=D.getElementById(n.charAt(0)+id);if(a&&v&&!dead[a.id]){var r=renew(a,v,from);a.parentNode.replaceChild(r.is,a);r.now()}}
else put(n.split(':')[0],v,from)}
/* pieces asked for by themselves. What was asked for before a change and comes after it is not of now: asked for again */
var asking={};
function load(names,quiet){names=names.map(function(n){return n==='chat'&&chatAll?'chat:all':n});var key=names.join(','),was=changes;
if(asking[key])return asking[key];if(!quiet)wait(1);
return asking[key]=ask('/parts?want='+encodeURIComponent(key)).then(function(j){delete asking[key];if(!quiet)wait(-1);
if(!j.ok)throw 500;if(was!==changes)return names.some(function(n){return !got[n.split(':')[0]]})?load(names,true):0;apply(j)},
function(x){delete asking[key];if(!quiet)wait(-1);throw x})}
/* a section just opened: loaded if it is not here yet, looked at again if it is not of now (age: in seconds) */
function need(n,age){var b=box(n);if(!b)return;
if(!got[n]){if(!b.firstElementChild)b.innerHTML='<div class="sk"></div><div class="sk"></div><div class="sk"></div>';
load([n]).then(function(){if(!got[n])throw 0}).catch(function(){if(got[n])return;b.innerHTML='<div class="empty" style="margin-top:16px"><h3>تعذّر التحميل</h3><p>تحقّق من الإنترنت ثم أعد المحاولة.</p><button class="btn" type="button" data-again="'+n+'">إعادة المحاولة</button></div>'})}
else if(Date.now()-got[n]>age*1000&&!(b.contains(D.activeElement)&&/^(INPUT|TEXTAREA|SELECT)$/.test(D.activeElement.tagName)))load(n==='users'?(rows.length?['sum','rows','bodies']:['users','bodies']):[n],true).catch(function(){})}
D.addEventListener('click',function(e){var b=e.target.closest('[data-again]');if(b){var x=box(b.dataset.again);x.innerHTML='';need(b.dataset.again,0)}
if(e.target.closest('[data-older]')){chatAll=true;e.target.closest('[data-older]').classList.add('busy');load(['chat']).catch(function(){toast('تعذّر التحميل. تحقّق من الإنترنت.','bad')})}});
/* the sections not opened yet, one request after the other, so a tap on them finds them here */
function rest(){var steps=[['users'],['bodies','settings'],['keys','notices','script','link'],['support','failures'],['chat']];
(function next(){var s=steps.shift();if(!s)return;s=s.filter(function(n){return !got[n]&&(n!=='settings'||box(n))&&!asking[n]});
if(!s.length)next();else load(s,true).then(next,function(){})})()}

/* sections */
var TABS=['users','keys','notices','chat','support','failures','script','link'];
function quiet(){var s=$('#say');if(s)s.remove()}
function tab(n,byUser,age){if(TABS.indexOf(n)<0)n='users';here=n;if(byUser)quiet();
$$('.panel').forEach(function(p){p.classList.toggle('on',p.id==='p-'+n)});
$$('.nav button').forEach(function(b){if(b.dataset.t===n)b.setAttribute('aria-current','page');else b.removeAttribute('aria-current')});
var nv=$('.nav'),cr=$('.nav [aria-current]').getBoundingClientRect();if(nv.scrollWidth>nv.clientWidth)nv.scrollBy(cr.left+cr.width/2-innerWidth/2,0);
if(byUser&&location.hash&&location.hash!=='#'+n)history.replaceState(null,'',P);lset('tab',n);D.cookie='pt='+n+';path='+P+';max-age=31536000;SameSite=Strict;Secure';if(byUser)window.scrollTo(0,0);need(n,age)}
D.addEventListener('click',function(e){var b=e.target.closest('[data-t]');if(b)tab(b.dataset.t,true,15)});
addEventListener('hashchange',function(){tab((location.hash||'').slice(1),true,2)});
var away=0;D.addEventListener('visibilitychange',function(){if(D.hidden)away=Date.now();else if(away&&Date.now()-away>30000)need(here,20)});

/* light / dark */
var tc=$('meta[name=theme-color]');
function paint(){tc.content=R.dataset.theme==='dark'?'#111b1a':'#ffffff'}
paint();
$('#th').onclick=function(){R.dataset.theme=R.dataset.theme==='dark'?'light':'dark';lset('th',R.dataset.theme);paint()};
if(!navigator.share)R.classList.add('noshare');

/* the numbers and dots of the top bar, and the general prices the dialogs show */
function tops(t){T=t;Object.keys(t.counts).forEach(function(k){var c=$('.cnt[data-c='+k+']');c.hidden=!t.counts[k];c.textContent=t.counts[k];c.title=t.counts[k]+' جديد'});
Object.keys(t.dots).forEach(function(k){$('.dot[data-d='+k+']').hidden=!t.dots[k]});
$$('[data-if]').forEach(function(b){b.hidden=!t.counts[b.dataset.if]});var k=$('#nokey');if(k)k.hidden=!t.dots.keys;
$$('[data-gp]').forEach(function(s){var v=t.prices[s.dataset.gp];s.textContent=v>0?'سعرها للباقين \u2066$'+v+'\u2069':'مجانية للجميع الآن'});
$$('[data-gpv]').forEach(function(s){s.textContent='$'+t.prices[s.dataset.gpv]})}

/* search, filter and sort of the users */
var rows=[],bodies={},low=0,q,so,fl=sget('fl')||'all',cur=null;
function row(id){for(var i=0;i<rows.length;i++)if(rows[i].dataset.id===id)return rows[i];return null}
var ORDER={
'new':function(a,b){return a._i-b._i},
seen:function(a,b){return b.dataset.seen-a.dataset.seen||a._i-b._i},
top:function(a,b){return b.dataset.n-a.dataset.n||a._i-b._i},
acts:function(a,b){return b.dataset.x-a.dataset.x||a._i-b._i},
bot:function(a,b){return !!b.dataset.bot-!!a.dataset.bot||a._i-b._i},
name:function(a,b){return a.dataset.name.localeCompare(b.dataset.name,'ar')||a._i-b._i}};
function filter(){if(!q)return;var s=q.value.trim().toLowerCase(),n=0;
rows.forEach(function(u){var ok=(fl==='all'||u.dataset.s===fl)&&(!s||u.dataset.q.indexOf(s)>-1);u.hidden=!ok;if(ok)n++});
$('#nomatch').hidden=n>0||!rows.length;$('#qx').hidden=!s;var idle=$('#idle');if(idle){var shown=rows.filter(function(u){return u._home.id==='list-idle'&&!u.hidden}).length;idle.hidden=!shown;$('#idle-n').textContent=shown;if(s&&shown)idle.open=true}
$$('#flt button').forEach(function(b){b.setAttribute('aria-pressed',String(b.dataset.f===fl))});sset('fl',fl)}
function sort(){if(!so)return;if(!ORDER[so.value])so.value='new';
$('#sol').textContent=so.options[so.selectedIndex].dataset.s;
rows.slice().sort(ORDER[so.value]).forEach(function(u){u._home.appendChild(u)});sset('so',so.value)}
BOOT.rows=function(){rows=$$('.u');low=0;rows.forEach(function(u,i){u._i=i;u._home=u.parentNode});if(cur)cur=row(cur.dataset.id)||cur;
if(so&&so.value!=='new')sort();filter()};
BOOT.users=function(){q=$('#q');so=$('#so');got.sum=got.rows=got.users;delete got.settings;
if(q){so.value=sget('so')||'new';if(!ORDER[so.value])so.value='new';$('#sol').textContent=so.options[so.selectedIndex].dataset.s;
q.oninput=filter;so.onchange=sort;
$('#qx').onclick=function(){q.value='';filter();q.focus()};
$('#clr').onclick=function(){q.value='';fl='all';filter()};
$$('#flt button').forEach(function(b){b.onclick=function(){fl=b.dataset.f;filter()}})}
BOOT.sum();BOOT.rows();var k=$('#nokey');if(k)k.hidden=!T.dots.keys};
/* «دخل اليوم»: from this phone's own midnight (the server keeps quarter hours of the last two days) */
BOOT.sum=function(){var b=$('#inc-today');if(!b)return;try{var slots=JSON.parse(b.dataset.slots||'{}'),m=new Date();m.setHours(0,0,0,0);
var from=Math.floor(m.getTime()/1000/900),sum=0;Object.keys(slots).forEach(function(k){if(+k>=from)sum+=+slots[k]||0});
b.textContent='$'+(Math.round(sum*100)/100).toFixed(2)}catch(e){}};

/* a user's row: a tap on the name opens the rest under it (another tap closes it). The rest comes after the page, for
   all the users at once; one opened before that is asked for alone */
function setOpen(u,on){u.classList.toggle('open',on);var w=$('.who',u);if(w)w.setAttribute('aria-expanded',String(on));if(on)fill(u)}
function fill(u,again){var b=$('.ub',u),id=u.dataset.id;
if(bodies[id]!=null){if(b._h!==bodies[id]&&(again||!b._h)){var open=$$('details',b).map(function(d){return d.open});b.innerHTML=b._h=bodies[id];$$('details',b).forEach(function(d,i){if(open[i])d.open=true})}return}
b.innerHTML='<p class="wait">جارٍ التحميل…</p>';load(['u:'+id],true).then(function(){if(bodies[id]==null)throw 0}).catch(function(){b.innerHTML='<p class="wait">تعذّر التحميل. أغلقه وافتحه للمحاولة مرة أخرى.</p>'})}
function card(id,v){var u=row(id);if(!v){delete bodies[id];if(u)drop(u);return}
var had=bodies[id];bodies[id]=v.body;if(!u)return;
var r=renew(u,v.head),n=r.is,home=$(v.idle?'#list-idle':'#list')||u._home,on=u.classList.contains('open'),
open=$$('.ub details',u).map(function(d){return d.open});
n._i=u._i;n._home=home;rows[rows.indexOf(u)]=n;if(cur===u)cur=n;
if(home===u._home)u.parentNode.replaceChild(n,u);else{u.remove();home.insertBefore(n,home.firstChild)}
if(on){setOpen(n,true);$$('.ub details',n).forEach(function(d,i){if(open[i])d.open=true})}
r.now();filter()}
function drop(u){rows=rows.filter(function(x){return x!==u});u.remove();filter()}
/* a user just added: the new row, and its code ready to copy or share */
function fresh(v){var home=$('#list');bodies[v.id]=v.body;
if(!row(v.id)&&home){var t=D.createElement('div');t.innerHTML=v.head;var n=t.firstElementChild;n._i=--low;n._home=home;rows.unshift(n);home.insertBefore(n,home.firstChild)}
if(q){q.value='';fl='all';so.value='new';sort();filter()}
var rd=$('#rd');$('#rd-code').textContent=v.code;$('#rd-copy').dataset.copy=v.code;$('#rd-share').dataset.share='رمز الدخول: '+v.code;
$('#rd-t').textContent=v.name?'أعطِ هذا الرمز لـ«'+v.name+'» ليفتح به التطبيق. يرتبط الرمز بأول جوال يُدخَل فيه.':'أعطِ هذا الرمز للمستخدم ليفتح به التطبيق. يرتبط الرمز بأول جوال يُدخَل فيه.';
rd.showModal()}
D.addEventListener('click',function(e){var w=e.target.closest('.u .who');if(w){var u=w.closest('.u');setOpen(u,!u.classList.contains('open'))}});
D.addEventListener('keydown',function(e){var w=e.target.closest&&e.target.closest('.u .who');if(w&&(e.key==='Enter'||e.key===' ')){e.preventDefault();w.click()}});

/* copy and share */
function copy(v,el){
function ok(){toast('تم النسخ');if(el&&el.classList.contains('code')){var us=$('use',el),h=us.getAttribute('href');el.classList.add('ok');us.setAttribute('href','#i-check');setTimeout(function(){el.classList.remove('ok');us.setAttribute('href',h)},1300)}}
function old(){var a=D.createElement('textarea');a.value=v;a.style.cssText='position:fixed;top:0;opacity:0';($('dialog[open]')||D.body).appendChild(a);a.select();var done=false;try{done=D.execCommand('copy')}catch(x){}a.remove();done?ok():toast('تعذّر النسخ. انسخه يدويًا.')}
if(navigator.clipboard&&window.isSecureContext)navigator.clipboard.writeText(v).then(ok,old);else old()}

/* the options sheet of one user */
var sheet=$('#sheet');
function openSheet(u){warm();cur=u;var d=u.dataset,av=$('.av',u),sa=$('#sh-av');
$('#sh-name').textContent=d.name||'بدون اسم';$('#sh-code').textContent=d.code;
sa.textContent=av.textContent;sa.style.setProperty('--h',av.style.getPropertyValue('--h'));
$$('input[name=id]',sheet).forEach(function(i){i.value=d.id});
$('#sh-copy').dataset.copy=d.code;$('#sh-share').dataset.share='رمز الدخول: '+d.code;
$('#sh-release').hidden=!d.bound;$('#sh-reset').hidden=!+d.n;
$('input[name=on]',$('#sh-bot')).value=d.bot?'0':'1';
$('#sh-bot-t').innerHTML=d.bot?'إيقاف البوت<small>مفعّل له الآن. إذا أوقفته يختفي من تطبيقه</small>':'تفعيل البوت<small>يظهر في تطبيقه، ولا يراه من لم تفعّله له</small>';
var pre=d.pay==='prepaid';$('input[name=pay]',$('#sh-pay')).value=pre?'later':'prepaid';
$('#sh-pay-t').innerHTML=pre?'تحويل إلى «آجل»<small>تُحسب التكلفة ويدفعها لاحقًا، ولا يُخصم من الرصيد</small>':'تحويل إلى «دفع مسبق»<small>لا تبدأ مهمة بخدمات مدفوعة بلا رصيد (الرصيد ⁦'+(d.bal||'$0.00')+'⁩)</small>';
$('#sh-pw').hidden=!d.acct;$('#sh-an').href=P+'/analytics?user='+encodeURIComponent(d.id);
$('#sh-free-t').textContent=d.free?'مجاني له الآن: '+d.free.split(',').map(function(k){return SV[k]||k}).join('، '):'اختر ما يكون مجانيًا لهذا المستخدم وحده';
var own=ownOf(u);$('#sh-own-t').textContent=Object.keys(own).length?'سعره الآن: '+Object.keys(own).map(function(k){return (SV[k]||k)+' \u2066$'+own[k]+'\u2069'}).join('، '):'سعر لهذا المستخدم وحده بدل السعر العام';
sheet.showModal()}
var SV={repost:'الرتويت',like:'الإعجاب',bookmark:'المرجعية',comment:'التعليق'};
$('#sh-free').onclick=function(){sheet.close();var g=$('#fre'),on=(cur.dataset.free||'').split(',');$('input[name=id]',g).value=cur.dataset.id;
$$('input[type=checkbox]',g).forEach(function(i){i.checked=on.indexOf(i.name)>=0});
$('#fre-for').textContent='لـ '+(cur.dataset.name||'هذا المستخدم')+' وحده، مهما كانت «أسعار الخدمات». اختر ما يكون مجانيًا له:';show(g)};
function ownOf(u){var o={};(u.dataset.own||'').split(',').forEach(function(p){p=p.split(':');if(p[1])o[p[0]]=p[1]});return o}
$('#sh-own').onclick=function(){sheet.close();var g=$('#own'),own=ownOf(cur),free=(cur.dataset.free||'').split(',');$('input[name=id]',g).value=cur.dataset.id;
$$('input.fs',g).forEach(function(i){i.value=own[i.name]||'';i.placeholder=free.indexOf(i.name)>=0?'مجانية له':'السعر العام'});
$('#own-for').textContent='لـ '+(cur.dataset.name||'هذا المستخدم')+' وحده، بدل «أسعار الخدمات»:';show(g)};
$('#sh-bal').onclick=function(){sheet.close();var g=$('#bal');$('input[name=id]',g).value=cur.dataset.id;
$('#bal-now').textContent=(cur.dataset.name||'المستخدم')+' · الرصيد الآن ⁦'+(cur.dataset.bal||'$0.00')+'⁩'+(cur.dataset.pay==='prepaid'?'':' (هذا المستخدم «آجل»؛ حوّله إلى «مسبق» ليُستخدم رصيده)');
var a=$('#bal-a');a.value='';$('#bal-n').value='';show(g);a.focus()};
$('#sh-pw').onclick=function(){sheet.close();var g=$('#pwd');$('input[name=id]',g).value=cur.dataset.id;
$('#pwd-for').textContent='لحساب '+cur.dataset.acct+'. أعطه كلمة السر الجديدة بعد الحفظ.';var i=$('#pwd-p');i.value='';show(g);i.focus()};
$('#sh-rename').onclick=function(){sheet.close();var d=$('#rn'),i=$('#rn-l');$('input[name=id]',d).value=cur.dataset.id;i.value=cur.dataset.name;show(d);i.focus();i.select()};
/* a dialog, without what went wrong in it before */
function show(d){warm();$$('.err',d).forEach(function(x){x.remove()});d.showModal()}

D.addEventListener('click',function(e){var t=e.target,el;
if((el=t.closest('[data-more]'))){openSheet(el.closest('.u'));return}
if((el=t.closest('[data-open]'))){var d=$('#'+el.dataset.open),i=$('input:not([type=hidden])',d);show(d);if(i){if(!i.hasAttribute('data-keep'))i.value='';i.focus()}return}
if((el=t.closest('[data-eye]'))){var p=$('input',el.parentNode),see=p.type==='password';p.type=see?'text':'password';el.setAttribute('aria-pressed',String(see));return}
if((el=t.closest('[data-copy]')))copy(el.dataset.copy,el);
if((el=t.closest('[data-share]'))&&navigator.share)navigator.share({text:el.dataset.share}).catch(function(){});
if((el=t.closest('[data-close]'))){el=el.closest('dialog');if(el)el.close()}
else if(t.tagName==='DIALOG')t.close()});

/* details that load when opened (a report's log, a message's log): the page itself stays light */
function lazy(d,then){var b=$('.lz',d);if(d.dataset.done){if(then)then(d._data);return}
if(b&&!b.firstChild){var w=D.createElement('p');w.className='wait';w.textContent='جارٍ التحميل…';b.appendChild(w)}
fetch(d.dataset.src,{credentials:'same-origin',cache:'no-store'}).then(function(r){used=Date.now();if(r.status===401){location.reload();throw 0}return r.json()}).then(function(j){
d.dataset.done='1';d._data=j;if(b){b.textContent='';
function part(title,text){if(!text)return;var h=D.createElement('h4');h.textContent=title;var p=D.createElement('pre');p.className='lg';p.textContent=text;b.appendChild(h);b.appendChild(p)}
if(j.failed&&j.failed.length){var h=D.createElement('h4');h.textContent='الإجراءات الفاشلة ('+j.failed.length+')';var u=D.createElement('ul');u.className='fl';
j.failed.forEach(function(x){var li=D.createElement('li');li.dir='auto';li.textContent=x;u.appendChild(li)});b.appendChild(h);b.appendChild(u)}
part('الخطأ',j.trace);part('السجل',j.log);part('سجل النقر',j.clicks);if(!b.firstChild)b.textContent='لا يوجد سجل.'}
if(then)then(j)}).catch(function(x){if(x!==0&&b)b.textContent='تعذّر التحميل. أغلقه وافتحه للمحاولة مرة أخرى.'})}

/* «سجل الرصيد» on a user's card: loaded when opened (newest first), «المزيد» for older ones */
var LW={like:'إعجاب',repost:'إعادة نشر',bookmark:'مرجعية',comment:'تعليق',topup:'شحن رصيد',add:'إضافة رصيد',fix:'خصم',gift:'رصيد تجريبي'};
function usdText(v){v=Math.round(Number(v||0)*10000)/10000;var a=Math.abs(v),t=Math.abs(a*100-Math.round(a*100))<1e-6?a.toFixed(2):a.toFixed(4).replace(/0+$/,'');return '⁦'+(v<0?'−$':'$')+t+'⁩'}
function h12(h,m){return '\u2067'+(h%12||12)+(m||'')+'\u00a0'+(h%24<12?'ص':'م')+'\u2069'}
function t12(d){return h12(d.getHours(),':'+(d.getMinutes()<10?'0':'')+d.getMinutes())}
function whenText(at){var d=new Date(at*1000),n=new Date(),y=new Date(),t=t12(d);y.setDate(n.getDate()-1);
if(d.toDateString()===n.toDateString())return 'اليوم '+t;if(d.toDateString()===y.toDateString())return 'أمس '+t;
return d.getDate()+'/'+(d.getMonth()+1)+(d.getFullYear()!==n.getFullYear()?'/'+d.getFullYear():'')+' '+t}
function ledRow(e){var li=D.createElement('li'),k=e.kind==='service'?e.action:e.kind,b=D.createElement('b'),am=D.createElement('span'),s=D.createElement('small');
b.textContent=(LW[k]||k)+(e.count>1?' ×'+e.count:'');am.className='lam '+(e.amount>0?'lin':'lout');am.dir='ltr';am.textContent=(e.amount>0?'+':'')+usdText(e.amount);
function part(t,el){var x=el||D.createElement('span');if(!el)x.textContent=t;s.appendChild(x)}
part(whenText(e.at));if(e.account){var a=D.createElement('bdi');a.dir='ltr';a.textContent='@'+e.account;part('',a)}
if(e.url){var l=D.createElement('a');l.href=e.url;l.target='_blank';l.rel='noopener';l.textContent='التغريدة ↗';part('',l)}
if(e.note)part(e.note);if(e.after!=null)part('الرصيد بعدها '+usdText(e.after));else if(e.pay==='later')part('آجل');
li.appendChild(b);li.appendChild(am);li.appendChild(s);if(e.comment){var q=D.createElement('q');q.dir='auto';q.textContent=e.comment;li.appendChild(q)}return li}
function ledLoad(d,more){if(!d||d._busy)return;var u=$('.lel',d),m=$('[data-ledmore]',d),w=$('.lew',d);d._busy=1;m.classList.add('busy');
fetch(d.dataset.led+(more&&d._next?'?before='+encodeURIComponent(d._next):''),{credentials:'same-origin',cache:'no-store'}).then(function(r){used=Date.now();if(r.status===401){location.reload();throw 0}return r.json()}).then(function(j){
if(!more)u.textContent='';(j.items||[]).forEach(function(e){u.appendChild(ledRow(e))});d._next=j.next||'';d.dataset.done='1';m.hidden=!j.more;
w.hidden=!!u.firstChild&&(j.more||!j.older);w.textContent=u.firstChild?'هذه أحدث 3000 حركة. الأقدم محفوظ كله في «تنزيل السجل كاملًا».':'لا حركات في الرصيد بعد.'}).catch(function(x){if(x!==0){w.hidden=false;w.textContent='تعذّر التحميل. أغلقه وافتحه للمحاولة مرة أخرى.'}}).then(function(){d._busy=0;m.classList.remove('busy')})}
D.addEventListener('click',function(e){var b=e.target.closest('[data-ledmore]');if(b)ledLoad(b.closest('details'),true)});
D.addEventListener('click',function(e){var b=e.target.closest('[data-fcopy]');if(!b)return;
var d=b.closest('article').querySelector('details[data-src]');if(!d)return;b.classList.add('busy');
lazy(d,function(j){b.classList.remove('busy');copy([j.title,j.message,(j.failed||[]).join('\n'),j.trace,j.log].filter(Boolean).join('\n\n'))})});
D.addEventListener('toggle',function(e){var d=e.target;if(!d.open||!d.dataset)return;
if(d.dataset.src&&!d.dataset.done)lazy(d);if(d.dataset.led&&!d.dataset.done)ledLoad(d,false);if(d.id==='setg')need('settings',30)},true);

/* what the server gives as files: the browser downloads them; «تطبيق المالك» saves them in «التنزيلات» */
function save(url,name){return fetch(url,{credentials:'same-origin'}).then(function(r){used=Date.now();if(!r.ok||/text\/html/.test(r.headers.get('Content-Type')||''))throw 0;return r.blob()}).then(function(b){return new Promise(function(done,fail){
var rd=new FileReader();rd.onload=function(){OwnerApp.saveFile(name,String(rd.result).split(',')[1]||'')?done():fail(1)};rd.onerror=function(){fail(1)};rd.readAsDataURL(b)})})}
if(window.OwnerApp)D.addEventListener('click',function(e){var a=e.target.closest('a[data-file]');if(!a)return;e.preventDefault();if(a.classList.contains('busy'))return;a.classList.add('busy');
save(a.href,a.dataset.file).then(function(){toast('حُفظ الملف في «التنزيلات»')},function(x){toast(x===1?'تعذّر حفظ الملف':'تعذّر تنزيل الملف','bad')}).then(function(){a.classList.remove('busy')})});
/* a backup is ready on the server: a big one is saved by «تطبيق المالك» in parts, all of them needed to restore it */
function backup(j){if(!window.OwnerApp){location.href=j.url;toast('جُهّزت النسخة ('+j.size+')، ويبدأ تنزيلها الآن');return Promise.resolve()}
var n=0,all=j.names.length;return(function next(){if(n>=all){toast(all>1?'حُفظت النسخة في «التنزيلات» في '+all+' ملفات: احتفظ بها كلها معًا':'حُفظت النسخة في «التنزيلات»');return}
pill.textContent='حفظ النسخة… '+(all>1?(n+1)+' من '+all:'');n++;return save(j.url+'?part='+n,j.names[n-1]).then(next)})()}

/* every change is a form; risky ones ask first. A form that takes the whole page elsewhere is sent by the browser.
   While its question is open (pending), what comes in the place of the form waits (hold): another would take its place,
   with what was chosen or written in it. After «إلغاء» it is put; after a yes it is of before, so it is asked for again */
var cf=$('#cf'),pending=null,hold={};
function busy(f,on){var go=$('button:not([type=button])',f);if(go&&!$('.sw',f))go.classList.toggle('busy',on);if(go)go.disabled=on&&!go.classList.contains('sw')}
function start(f,again){var o=f.closest('dialog.sheet');if(o&&o.open)o.close();if(!f.hasAttribute('data-full'))return send(f,again||[]);if(f._sent)return;f._sent=1;
if($$('input[type=file]',f).some(typed))pill.textContent='جارٍ الرفع والتنفيذ…';var go=$('button:not([type=button])',f);if(go)go.classList.add('busy');R.classList.add('loading');R.classList.add('slow');f.submit()}
$('#cfok').onclick=function(){var f=pending,again=Object.keys(hold).map(function(n){return /^[mf]:/.test(n)?f.closest('[data-b]').dataset.b:n.split(':')[0]});
pending=null;hold={};cf.close();if(f)start(f,again)};
cf.addEventListener('close',function(){if(cf.open)return;pending=null;var h=hold;hold={};Object.keys(h).forEach(function(n){place(n,h[n])})});
D.addEventListener('submit',function(e){var f=e.target;e.preventDefault();
if(f.dataset.confirm){var o=f.closest('dialog'),b=$('#cfok');if(o)o.close();pending=f;warm();
$('#cft').textContent=f.dataset.title||'تأكيد الإجراء';$('#cfm').textContent=f.dataset.confirm;
b.textContent=f.dataset.yes||'تأكيد';b.classList.toggle('danger',f.dataset.kind==='danger');cf.showModal();return}
start(f)});
D.addEventListener('change',function(e){var f=e.target.form;if(f&&f.hasAttribute('data-auto'))start(f)});
/* after things were deleted from a list: none is left, or older ones take their place (a little after the last of several) */
var later={};
function after(sec){var n=sec.dataset.b,none=!$(LIST[n],sec);clearTimeout(later[n]);
if(none||$('.shown',sec))later[n]=setTimeout(function(){load([n],true).catch(function(){})},none?0:1200)}
/* sends a change: what it takes away goes at once, a switch turns at once, and both come back if the server did not do it */
function send(f,again){if(f._sent)return;f._sent=1;changes++;quiet();
var act=(f.getAttribute('action')||'').slice(P.length),id=($('input[name=id]',f)||{}).value||'',sec=f.closest('[data-b]'),dlg=f.closest('dialog.ask'),art=f.closest('[data-u]'),
gone=f.dataset.gone,want=f.dataset.want!=null?f.dataset.want:(sec?sec.dataset.b:''),files=f.enctype==='multipart/form-data',body=new FormData(f),items=[],sw=$('.sw',f);
if(!files)body=new URLSearchParams(body);
if(gone){items=gone==='u'?[row(id)]:gone==='all'?$$(LIST[sec.dataset.b],sec):[f.closest(gone)];items=items.filter(Boolean);
if(gone==='u'&&rows.length<2)want='users'}
if(act==='/code/new'&&!rows.length)want='users,bodies,new';
want=want.replace(/\*/g,id).replace(/@/g,art?art.dataset.u:'').split(',').map(function(n){return n==='chat'&&chatAll?'chat:all':n}).join(',');
items.forEach(function(x){if(x.id)dead[x.id]=1;x.classList.add('gone');setTimeout(function(){if(x.classList.contains('gone'))x.hidden=true},170)});
if(sw){sw.classList.toggle('on');sw.setAttribute('aria-checked',String(sw.classList.contains('on')))}else if(!items.length)busy(f,true);
if(dlg)$$('.err',dlg).forEach(function(x){x.remove()});wait(1);
/* (its list came anew meanwhile: whether with the change or without it is not known, so it is asked for again) */
function moved(){var m=sec&&items.some(function(x){return !D.contains(x)});if(m)again.push(sec.dataset.b);return m}
function back(){moved();if(f.hasAttribute('data-auto'))f.reset();items.forEach(function(x){if(x.id)delete dead[x.id];x.classList.remove('gone');x.hidden=false});if(gone==='u')filter();
if(sw){sw.classList.toggle('on');sw.setAttribute('aria-checked',String(sw.classList.contains('on')))}}
function wrong(m){if(dlg&&dlg.open){var p=D.createElement('p');p.className='err';p.setAttribute('role','alert');p.textContent=m;var da=$('.da',dlg);da.parentNode.insertBefore(p,da)}else toast(m,'bad')}
ask(act,{body:body,want:want,big:files||f.hasAttribute('data-long'),up:files?function(p){pill.textContent=p<1?'جارٍ الرفع… '+Math.round(p*100)+'%':'وصل الملف، جارٍ الفحص…'}:null}).then(function(j){
changes++;if(!j.ok)back();else if(dlg){dlg.close();f.reset()}
if(j.ok&&gone==='u'){var u=row(id);if(u)drop(u)}
else if(j.ok&&gone){if(!moved())$$('[data-count]',sec).forEach(function(c){c.textContent=Math.max(0,c.textContent-items.length)});items.forEach(function(x){x.remove()})}
if(j.reload||(j.top&&j.top.v!==T0)){if(j.say||f.dataset.toast)leave('toast',j.say?j.say.text:f.dataset.toast);location.reload();return}
/* (who a user is shows in the other sections too: they are looked at again when opened) */
if(/^\/(code|topup)\//.test(act))['settings','notices','chat','support','failures','script'].forEach(function(n){if(got[n]&&n!==here)got[n]=1});
apply(j,j.ok?f:null);if(j.ok&&gone&&gone!=='u'&&!again.length)after(sec);
if(j.url&&j.names)return backup(j).then(function(){f.reset();load(['link'],true).catch(function(){})},function(x){toast(x===1?'تعذّر حفظ النسخة في «التنزيلات»: تأكد من المساحة':'تعذّر تنزيل النسخة','bad')});
if(!j.ok)wrong((j.say||{}).text||'لم يتم. أعد المحاولة.');else if(j.say)toast(j.say.text,j.say.kind==='ok'?'':j.say.kind);else if(f.dataset.toast)toast(f.dataset.toast);
}).catch(function(x){changes++;back();wrong(x===0?'تعذّر الوصول إلى الخادم، وقد لا يكون التغيير تم. تحقّق من الإنترنت ثم حدّث الصفحة.':'لم يتم: تعذّر على الخادم تنفيذه ('+x+').')}).then(function(){f._sent=0;busy(f,false);wait(-1);if(again.length)load(again.filter(function(n,i){return again.indexOf(n)===i}),true).catch(function(){})})}

/* «برومبت التعليقات»: tried before it is saved */
BOOT.settings=function(){var f=$('#pr-form'),go=$('#pr-go'),out=$('#pr-out');if(!f||!go)return;
function say(text,bad,note,tweet){out.hidden=false;out.className='prt-o'+(bad?' bad':'');out.textContent='';
if(tweet){var t=D.createElement('span');t.className='prt-t';t.textContent=(tweet.by?'\u2066@'+tweet.by+'\u2069: ':'')+(tweet.text||'')+(tweet.picture?' (مع صورتها)':'');out.appendChild(t)}
out.appendChild(D.createTextNode(text));if(note){var s=D.createElement('small');s.textContent=note;out.appendChild(s)}}
go.onclick=function(){var tw=$('#pr-tweet').value.trim();if(!tw){say('الصق رابط تغريدة أو نصها أولًا.',true);return}
var d=new FormData(f);d.append('tweet',tw);d.append('voice',$('#pr-voice').value);go.disabled=true;say('يكتب تعليقًا…');
fetch(P+'/prompt/try',{method:'POST',body:d,credentials:'same-origin'}).then(function(r){return r.json()}).then(function(j){
if(j.ok){say(j.comment,false,'\u2066'+j.chars+' / '+j.limit+'\u2069 حرف',j.tweet)}else{say(j.error||'تعذّرت التجربة.',true)}}).catch(function(){say('تعذّر الاتصال بالخادم.',true)}).then(function(){go.disabled=false})}};
/* publishing a version of the script or the app: the question says to whom */
BOOT.script=function(){[['form.pub',function(v,au){return 'سيصل الإصدار '+v+' إلى كل المستخدمين، '+(au?'ويُثبَّت عندهم تلقائيًا دون زر «تحديث» (بعد انتهاء مهامهم الجارية)':'فيظهر لهم زر «تحديث» في التطبيق')+'. تأكد أنك جرّبت الملف.'},
function(v,n,au){return 'سيصل الإصدار '+v+' إلى '+n+' مستخدم فقط، '+(au?'ويُثبَّت عندهم تلقائيًا دون زر «تحديث» (بعد انتهاء مهامهم الجارية)':'ويظهر لهم زر «تحديث»')+'. الباقون يبقون على الإصدار الحالي.'}],
['form.apub',function(v){return 'يصل الإصدار '+v+' من التطبيق إلى كل المستخدمين، فيظهر زر «تنزيل التطبيق» لكل من نسخته أقدم.'},
function(v,n){return 'يصل الإصدار '+v+' من التطبيق إلى '+n+' مستخدم فقط، ويظهر لهم زر «تنزيل التطبيق». الباقون يبقون على نسختهم.'}]].forEach(function(k){
var f=$(k[0]);if(!f)return;function sync(){var some=$('input[name=target][value=some]',f).checked,n=$$('input[name=codes]:checked',f).length,au=($('input[name=auto]',f)||{}).checked;
f.dataset.confirm=some?(n?k[2](f.dataset.v,n,au):'لم تختر أي مستخدم. اختر من القائمة من يصله الإصدار التجريبي.'):k[1](f.dataset.v,au);f.dataset.yes=some?'نشر تجريبي':'نشر'}
f.addEventListener('change',sync);sync()})};

/* the page as it came: the section in it, then the one to show, then the others */
addEventListener('pageshow',function(e){if(e.persisted){R.classList.remove('loading');R.classList.remove('slow');$$('.busy').forEach(function(b){b.classList.remove('busy');b.disabled=false});$$('form').forEach(function(f){f._sent=0})}});
tops(T);TABS.forEach(function(n){var b=box(n);if(b&&b.firstElementChild){got[n]=NOW;if(BOOT[n])BOOT[n](b)}});
tab((location.hash||'').slice(1)||lget('tab')||T.tab,false,60);
var note=take('toast');if(note&&!$('#say.fl-bad'))toast(note);
setTimeout(rest,D.readyState==='complete'?200:500);
})();
</script>
</body></html>
"""

# What the pieces are made with: an amount, an icon, a user's row and the rest of its card, a message, a failure.
PANEL_MACROS = r"""{% macro usd(v) %}{% set r = (v or 0)|float|round(4) %}{% set a = r|abs %}{{ '−' if r < 0 else '' }}${{ '%.2f'|format(a) if (a * 100 - (a * 100)|round)|abs < 0.000001 else ('%.4f'|format(a)).rstrip('0') }}{% endmacro %}{% macro ic(n) %}<svg class="i" viewBox="0 0 24 24" aria-hidden="true"><use href="#i-{{n}}"/></svg>{% endmacro %}
{% macro uhead(c) %}{% set hue = (c.id[:2]|int(0,16)) * 360 // 256 %}
<article class="u{{ '' if c.active else ' off' }}" data-id="{{c.id}}" data-s="{{ 'on' if c.active else 'off' }}" data-name="{{c.label}}" data-code="{{c.code}}" data-bound="{{ '1' if c.device_count else '' }}" data-pay="{{c.pay}}" data-bot="{{ '1' if c.bot else '' }}" data-bal="{{ usd(c.balance) }}" data-free="{{ c.free|join(',') }}" data-own="{% for k, v in c.own.items() %}{{k}}:{{ '%g'|format(v) }}{% if not loop.last %},{% endif %}{% endfor %}" data-acct="{{c.account_user}}" data-n="{{c.usage.total}}" data-x="{{ c.acts.repost + c.acts.like + c.acts.bookmark }}" data-seen="{{c.active_at}}" data-q="{{ (c.label ~ ' ' ~ c.code ~ ' ' ~ c.code|replace('-','') ~ ' ' ~ c.usage.accounts|map(attribute='name')|join(' '))|lower }}">
<div class="who" role="button" tabindex="0" aria-expanded="false"><div class="av" style="--h:{{hue}}" aria-hidden="true">{{ (c.label or '؟')[:1] }}{% if c.bot %}<i class="bf" title="البوت مفعّل"></i>{% endif %}</div>
<div class="nm"><h3>{{ c.label or 'بدون اسم' }}{% if c.account_user %}<span class="tg">حساب</span>{% endif %}{% if c.pay == 'prepaid' %}<span class="tg pp">مسبق</span>{% endif %}</h3><p><span class="st" title="{{ 'يعمل' if c.active else 'موقوف' }}">{{ 'يعمل' if c.active else 'موقوف' }}</span><span class="ls" title="آخر نشاط">{{ic('clock')}}{{ c.active_text }}</span>{% if c.pay == 'prepaid' %}<span class="sb pp{{ ' low' if c.balance < 0.05 else '' }}">رصيد <b dir="ltr">{{ usd(c.balance) }}</b></span>{% elif c.usage.cost %}<span class="sb">آجل <b dir="ltr">${{ '%.2f'|format(c.usage.cost) }}</b></span>{% endif %}</p></div>{{ic('chev')}}</div>
<button type="button" class="ib ibm" data-more aria-label="خيارات {{ c.label or 'المستخدم' }}">{{ic('more')}}</button>
<form method="post" action="/{{admin}}/code/toggle" data-want="u:*,sum" data-toast="{{ 'تم إيقاف الرمز' if c.active else 'تم تشغيل الرمز' }}"><input type="hidden" name="id" value="{{c.id}}"><button class="sw{{ ' on' if c.active else '' }}" role="switch" aria-checked="{{ 'true' if c.active else 'false' }}" aria-label="رمز {{ c.label or 'بدون اسم' }} يعمل"><i></i></button></form>
<div class="ub"></div></article>{% endmacro %}
{% macro ubody(c) %}<div class="cr"><button type="button" class="code" data-copy="{{c.code}}" aria-label="نسخ الرمز {{c.code}}"><bdi>{{c.code}}</bdi>{{ic('copy')}}</button></div>
{% set facts %}{% if c.pay == 'prepaid' %}<span class="bal{{ ' low' if c.balance < 0.05 else '' }}" title="الرصيد المسبق">رصيد <b dir="ltr">{{ usd(c.balance) }}</b></span>{% endif %}{% if c.free %}<span class="fre" title="خدمات مجانية لهذا المستخدم">مجاني <b>{% for k in c.free %}{{ svc[k] }}{% if not loop.last %} · {% endif %}{% endfor %}</b></span>{% endif %}{% if c.own %}<span class="fre" title="سعر خاص لهذا المستخدم بدل السعر العام">سعر خاص <b>{% for k, v in c.own.items() %}{{ svc[k] }} <bdi dir="ltr">${{ '%g'|format(v) }}</bdi>{% if not loop.last %} · {% endif %}{% endfor %}</b></span>{% endif %}{% if c.bot %}<span class="fre">البوت <b>مفعّل</b></span>{% endif %}<span><b>{{ '{:,}'.format(c.usage.total) }}</b> تعليق</span><span title="التكلفة التقديرية"><b>${{ '%.2f'|format(c.usage.cost) }}</b></span><span class="dev{{ ' on' if c.device_count else '' }}">{{ic('phone')}}{{c.devices_text}}</span>{% endset %}
{% if c.usage.accounts %}<details class="acc"><summary class="facts" title="التعليقات حسب حساب X">{{facts}}{{ic('chev')}}</summary>
<p class="alh">حسابات X ({{c.usage.accounts|length}})</p><ul class="al">
{% for a in c.usage.accounts %}<li><b><bdi>{{ ('@' ~ a.name) if a.name else ('#' ~ a.id[:8]) }}</bdi></b><span>{{ '{:,}'.format(a.n) }} تعليق</span><span>${{ '%.2f'|format(a.cost) }}</span><div class="pg"><i style="width:{{ ((a.n * 100 / c.usage.total)|round|int) if c.usage.total else 0 }}%"></i></div></li>{% endfor %}
</ul></details>{% else %}<div class="facts">{{facts}}</div>{% endif %}
<details class="led" data-led="/{{admin}}/ledger/{{c.id}}"><summary>سجل الرصيد</summary><ul class="lel"></ul><p class="lew mut" hidden></p><div class="lea"><button type="button" class="btn sm ghost" data-ledmore hidden>المزيد</button><a class="btn sm ghost" href="/{{admin}}/ledger-csv/{{c.id}}" data-file="ledger-{{c.id}}.csv">تنزيل السجل كاملًا</a></div></details>
{% if c.acts.at %}<div class="ax" role="group" aria-label="التنفيذ في تطبيق {{ c.label or 'المستخدم' }}">
<div><b>{{ '{:,}'.format(c.acts.repost) }}</b><span>الرتويت</span></div>
<div><b>{{ '{:,}'.format(c.acts.like) }}</b><span>الإعجاب</span></div>
<div><b>{{ '{:,}'.format(c.acts.bookmark) }}</b><span>المرجعية</span></div></div>
<details class="acc axd"><summary class="axs"><span>حسابات <bdi>X</bdi> ({{c.acts.accounts|length}}) · آخر تنفيذ {{c.acts_text}}</span>{{ic('chev')}}</summary>
{% if c.acts.accounts %}<ul class="axl">
{% for a in c.acts.accounts %}<li><b><bdi>{{ ('@' ~ a.name) if a.name else 'حساب بلا اسم' }}</bdi></b><span><b>{{ '{:,}'.format(a.repost) }}</b> رتويت</span><span><b>{{ '{:,}'.format(a.like) }}</b> إعجاب</span><span><b>{{ '{:,}'.format(a.bookmark) }}</b> مرجعية</span></li>{% endfor %}
</ul>{% else %}<p class="mut axe">لا يوجد حساب X في تطبيقه الآن.</p>{% endif %}</details>
{% else %}<p class="axn">لم يرسل تطبيقه أرقام التنفيذ بعد.</p>{% endif %}{% endmacro %}
{% macro mesg(m) %}{% set hue = ((m.code_id or '00')[:2]|int(0,16)) * 360 // 256 %}
<article class="msg{{ '' if m.read else ' new' }}" id="m{{m.id}}" data-u="{{m.code_id}}">
<div class="mh"><div class="av" style="--h:{{hue}}" aria-hidden="true">{{ (m.who or '؟')[:1] }}</div>
<div class="nm"><h3>{{m.who}}{% if m.kind == 'topup' %} <span class="nw tp">طلب شحن رصيد</span>{% endif %}{% if not m.read %} <span class="nw">جديدة</span>{% endif %}</h3><p>{% if m.code %}<bdi>{{m.code}}</bdi> · {% endif %}{{m.ago}} · <span dir="ltr">{{m.when}}</span></p></div></div>
{% if m.text %}<p class="mt">{{m.text}}</p>{% endif %}
{% if m.topup %}<form method="post" action="/{{admin}}/topup/confirm" data-want="m:*,u:@,sum" class="tpc" data-title="تأكيد الشحن؟" data-confirm="هل تأكدت في تطبيق Binance من وصول التحويل؟ يُضاف المبلغ إلى رصيد {{m.who}} ويصله إشعار." data-yes="تأكيد وشحن" data-toast="تم الشحن"><input type="hidden" name="id" value="{{m.id}}"><label class="tpl">المبلغ $<input class="fs tpa" name="amount" dir="ltr" inputmode="decimal" autocomplete="off" value="{{ '%g'|format(m.topup.amount) }}"></label><button class="btn sm">{{ic('check')}}تأكيد وشحن</button></form>
{% elif m.handled %}<p class="tph">✓ شُحن {{ usd(m.handled.amount) }}{{ ' تلقائيًا' if m.handled.auto else '' }} · <span dir="ltr">{{m.handled_when}}</span></p>{% endif %}
{% if m.files %}<div class="mf">{% for f in m.files %}{% set url = '/' ~ admin ~ '/support/' ~ m.id ~ '/' ~ loop.index0 %}{% if (f.type or '').startswith('image/') %}<a class="mi" href="{{url}}" target="_blank" rel="noopener" aria-label="فتح الصورة {{loop.index}}"><img src="{{url}}" alt="صورة {{loop.index}} من المستخدم" loading="lazy"></a>{% else %}<video class="mv" src="{{url}}" controls preload="none" playsinline aria-label="فيديو {{loop.index}} من المستخدم"></video>{% endif %}{% endfor %}</div>{% endif %}
{% if m.meta and (m.meta.version or m.meta.device or m.meta.has_log or m.meta.log) %}<details class="acc mm{{ ' lazy' if m.meta.has_log else '' }}"{% if m.meta.has_log %} data-src="/{{admin}}/support/{{m.id}}/log"{% endif %}><summary class="axs"><span>معلومات الجهاز والسجل</span>{{ic('chev')}}</summary>
<dl class="md">{% if m.meta.version %}<div><dt>الإصدار</dt><dd dir="ltr">{{m.meta.version}}</dd></div>{% endif %}{% if m.meta.device %}<div><dt>الجهاز</dt><dd dir="ltr">{{m.meta.device}}</dd></div>{% endif %}{% if m.meta.accounts %}<div><dt>حسابات X</dt><dd dir="ltr">{{m.meta.accounts}}</dd></div>{% endif %}</dl>
{% if m.meta.has_log %}<div class="lz"></div>{% elif m.meta.log %}<pre class="lg">{{m.meta.log}}</pre>{% endif %}</details>{% endif %}
{% for r in m.replies %}<div class="mr"><b>ردّك</b> <span class="mut" dir="ltr">{{r.when}}</span><p>{{r.text}}</p></div>{% endfor %}
<div class="ma">
{% if m.exists %}<details class="rp"><summary class="btn sm">{{ic('edit')}}ردّ</summary><form method="post" action="/{{admin}}/support/reply" data-want="m:*" data-toast="تم إرسال الرد"><input type="hidden" name="id" value="{{m.id}}"><textarea class="ta" name="text" rows="3" maxlength="1000" required placeholder="اكتب ردّك… يصل إلى تطبيقه في قائمة التنبيهات"></textarea><button class="btn wide" style="margin-top:10px">إرسال الرد</button></form></details>{% endif %}
<form method="post" action="/{{admin}}/support/read" data-want="m:*"><input type="hidden" name="id" value="{{m.id}}"><button class="btn ghost sm">{{ 'تعليم كغير مقروءة' if m.read else 'تعليم كمقروءة' }}</button></form>
<form method="post" action="/{{admin}}/support/delete" data-want="" data-gone=".msg" data-title="حذف الرسالة؟" data-confirm="تُحذف الرسالة ومرفقاتها نهائيًا." data-yes="حذف" data-kind="danger" data-toast="تم حذف الرسالة"><input type="hidden" name="id" value="{{m.id}}"><button class="ib" aria-label="حذف الرسالة">{{ic('trash')}}</button></form>
</div></article>{% endmacro %}
{% macro fail(f) %}{% set hue = ((f.code_id or '00')[:2]|int(0,16)) * 360 // 256 %}
<article class="msg fa{{ '' if f.read else ' new' }}" id="f{{f.id}}">
<div class="mh"><div class="av" style="--h:{{hue}}" aria-hidden="true">{{ (f.who or '؟')[:1] }}</div>
<div class="nm"><h3>{{f.who}}{% if f.account %} · <bdi dir="ltr">@{{f.account}}</bdi>{% endif %}{% if not f.read %} <span class="nw">جديد</span>{% endif %}</h3><p>{{f.ago}} · <span dir="ltr">{{f.when}}</span>{% if f.version %} · الإصدار {{f.version}}{% endif %}</p></div></div>
<p class="ft"><span class="fk k-{{ 'urgent' if f.kind != 'actions' else 'warn' }}">{{ {'task': 'فشلت مهمة', 'actions': 'إجراءات فاشلة', 'error': 'خطأ في السكربت'}.get(f.kind, 'عطل') }}</span> {{f.title}}</p>
{% if f.task %}<p class="mut fs2">المهمة: {{f.task}}</p>{% endif %}
{% if f.message %}<p class="mt fm">{{f.message}}</p>{% endif %}
{% if f.summary %}<div class="fsum">{% if f.summary.requested is defined %}<span>المطلوب <b>{{f.summary.requested}}</b></span>{% endif %}{% if f.summary.done is defined %}<span>المنفَّذ <b>{{f.summary.done}}</b></span>{% endif %}{% if f.summary.failed is defined %}<span class="bad">الفاشل <b>{{f.summary.failed}}</b></span>{% endif %}</div>{% endif %}
{% if f.failed_head %}<ul class="fl">{% for line in f.failed_head %}<li dir="auto">{{line}}</li>{% endfor %}{% if f.failed_count > f.failed_head|length %}<li class="more">و{{ f.failed_count - f.failed_head|length }} أخرى في «التفاصيل والسجل»</li>{% endif %}</ul>{% endif %}
{% if f.has_details %}<details class="acc mm lazy" data-src="/{{admin}}/failures/{{f.id}}"><summary class="axs"><span>التفاصيل والسجل</span>{{ic('chev')}}</summary><div class="lz"></div></details>{% endif %}
{% if f.device %}<p class="mut fs2" dir="ltr">{{f.device}}</p>{% endif %}
<div class="ma"><button type="button" class="btn ghost sm" data-fcopy="/{{admin}}/failures/{{f.id}}">{{ic('copy')}}نسخ</button>
<form method="post" action="/{{admin}}/failures/read" data-want="f:*"><input type="hidden" name="id" value="{{f.id}}"><button class="btn ghost sm">{{ 'تعليم كغير مقروء' if f.read else 'تعليم كمقروء' }}</button></form>
<form method="post" action="/{{admin}}/failures/delete" data-want="" data-gone=".msg" data-toast="حُذف العطل"><input type="hidden" name="id" value="{{f.id}}"><button class="ib" aria-label="حذف العطل">{{ic('trash')}}</button></form></div>
</article>{% endmacro %}
"""

PANEL_USERS = r"""{% if codes %}<div class="note" id="nokey" role="status"{% if not nokey %} hidden{% endif %}>{{ic('alert')}}<p>لا يوجد مفتاح للكاتب الحالي، فلن تُكتب أي تعليقات. <button type="button" data-t="keys">أضف المفتاح</button></p></div>{% endif %}
{% if codes %}
<div data-b="sum">{{ sum|safe }}</div>
<a class="card prc grl" href="/{{admin}}/groups"><span class="prc-h">{{ic('msg')}}<b>رسائل القروبات وسجل البوت</b></span><span class="prc-s">{% if not grp.on %}<span>الحفظ متوقف</span>{% endif %}{% if grp.groups %}<span>{{grp.groups}}</span><span>{{grp.messages}}</span><span>آخرها {{grp.when}}</span>{% elif grp.on %}<span>لا رسائل محفوظة بعد</span>{% endif %}{% if grp.runs %}<span>سجل البوت: {{grp.runs}}</span>{% endif %}</span>{{ic('chev')}}</a>
<details class="card prc setg" id="setg"><summary><span class="prc-h">{{ic('sliders')}}<b>الإعدادات</b></span><span class="prc-s"><span>الأسعار</span><span>الدفع</span><span>سرعة التنفيذ</span><span>الأجهزة</span><span>البرومبت</span></span>{{ic('chev')}}</summary>
<div class="setb" data-b="settings"></div></details>
<div class="tb">
<label class="search">{{ic('search')}}<input id="q" type="search" placeholder="ابحث بالاسم أو الرمز" aria-label="ابحث بالاسم أو الرمز" autocomplete="off" autocapitalize="off" spellcheck="false" enterkeyhint="search"><button type="button" class="qx" id="qx" aria-label="مسح البحث" hidden>{{ic('x')}}</button></label>
<button class="btn add" type="button" data-open="nu" aria-label="إضافة مستخدم">{{ic('plus')}}<span>إضافة<span class="wd"> مستخدم</span></span></button>
</div>
<div class="fr">
<div class="seg" id="flt" role="group" aria-label="تصفية حسب الحالة"><button type="button" data-f="all" aria-pressed="true">الكل</button><button type="button" data-f="on" aria-pressed="false">يعمل</button><button type="button" data-f="off" aria-pressed="false">موقوف</button></div>
<label class="sort">{{ic('sort')}}<span id="sol">الأحدث</span><select id="so" aria-label="ترتيب المستخدمين"><option value="new" data-s="الأحدث">الأحدث إضافةً</option><option value="seen" data-s="آخر نشاط">آخر نشاط</option><option value="top" data-s="الأكثر تعليقًا">الأكثر تعليقًا</option><option value="acts" data-s="الأكثر تنفيذًا">الأكثر تنفيذًا</option><option value="name" data-s="الاسم">الاسم</option><option value="bot" data-s="البوت">المفعّل لهم البوت أولًا</option></select></label>
</div>
{% endif %}
<div data-b="rows">{{ rows|safe }}</div>
{% if not codes %}<div class="empty" style="margin-top:16px"><h3>لا يوجد مستخدمون بعد</h3><p>أضف مستخدمًا ليُنشأ له رمز دخول يفتح به التطبيق.</p><button class="btn" type="button" data-open="nu">{{ic('plus')}}إضافة مستخدم</button></div>{% endif %}
<div class="empty" id="nomatch" hidden><h3>لا نتائج</h3><p>جرّب اسمًا أو رمزًا آخر، أو غيّر التصفية.</p><button class="btn ghost" type="button" id="clr">عرض كل المستخدمين</button></div>"""

PANEL_SUM = r"""<section class="hero" aria-label="ملخّص المستخدمين">
<div>
<div class="ht"><div class="tot"><b>{{stats.users}}</b><span>مستخدم</span></div>
<div class="hta"><a class="hb hch" id="ch-open" href="/{{admin}}/analytics" aria-label="الرسم البياني والتحليلات">{{ic('chart')}}<span class="hbt">الرسم البياني</span></a>
{% if stats.comments %}<form method="post" action="/{{admin}}/reset-cost-all" data-want="sum,rows,bodies" data-title="تصفير كل التكاليف؟" data-confirm="سيُصفَّر عدّاد التعليقات والتكلفة لكل المستخدمين، ويبقى محسوبًا في «منذ البداية» أعلى الصفحة." data-yes="تصفير التكاليف" data-kind="danger" data-toast="تم تصفير كل التكاليف"><button class="hb" aria-label="تصفير التكاليف">{{ic('reset')}}<span class="hbt">تصفير التكاليف</span></button></form>{% endif %}</div></div>
<div class="ratio" aria-hidden="true"><i style="width:{{ stats.active * 100 / stats.users }}%"></i></div>
<div class="rl"><span><b>{{stats.active}}</b> يعمل</span><span><b>{{stats.users - stats.active}}</b> موقوف</span></div>
<div class="hm"><div><span>أرصدة المسبق</span><b dir="ltr">{{ usd(stats.balance) }}</b><small>{% if stats.debt < 0 %}بالسالب <bdi dir="ltr">{{ usd(stats.debt) }}</bdi>{% else %}عند {{stats.prepaid_n}} مستخدم{% endif %}</small></div>
<div><span>ديون الآجل</span><b dir="ltr">${{ '%.2f'|format(stats.later_debt) }}</b><small>على {{stats.later_n}} مستخدم</small></div>
<div><span>دخل اليوم</span><b dir="ltr" id="inc-today" data-slots="{{ stats.income_slots }}">${{ '%.2f'|format(stats.income_today) }}</b><small>منذ منتصف الليل</small></div>
<div><span>إجمالي الدخل</span><b dir="ltr">${{ '%.2f'|format(stats.all_cost) }}</b><small>منذ البداية</small></div></div>
</div>
<dl class="kp">
<div><dt>أجهزة مربوطة</dt><dd>{{stats.bound}}</dd></div>
<div><dt>تعليقات مكتوبة</dt><dd>{{ '{:,}'.format(stats.comments) }}</dd><small class="kpa">منذ البداية <bdi dir="ltr">{{ '{:,}'.format(stats.all_comments) }}</bdi></small></div>
<div><dt>الرتويت</dt><dd>{{ '{:,}'.format(stats.repost) }}</dd></div>
<div><dt>الإعجاب</dt><dd>{{ '{:,}'.format(stats.like) }}</dd></div>
<div><dt>المرجعية</dt><dd>{{ '{:,}'.format(stats.bookmark) }}</dd></div>
</dl>
</section>"""

PANEL_SETTINGS = r"""{% set pn = {'comment': 'تعليق', 'like': 'إعجاب', 'repost': 'إعادة نشر', 'bookmark': 'مرجعية'} %}
<details class="card prc" id="pz-card"><summary><span class="prc-h">{{ic('key')}}<b>أسعار الخدمات</b></span><span class="prc-s">{% for k in ['comment', 'like', 'repost', 'bookmark'] %}<span>{{pn[k]}} <bdi dir="ltr">${{ '%g'|format(prices[k]) }}</bdi></span>{% endfor %}<span>حساب جديد <bdi dir="ltr">${{ '%g'|format(welcome) }}</bdi></span></span>{{ic('chev')}}</summary>
<form method="post" action="/{{admin}}/prices" data-toast="تم حفظ الأسعار"><p class="mut">سعر كل خدمة ناجحة بالدولار، و0 للمجانية. «آجل»: تُجمع التكلفة. «مسبق»: تُخصم من الرصيد، ولا تبدأ مهمة إن لم يكفِ لأرخص خدماتها؛ والمهمة التي بدأت تكمل إلى آخرها ولو نفد الرصيد في نصها (يصير بالسالب، وتسدّه الشحنة التالية). السعر الجديد يُطبَّق من الآن، وما حُسب قبله يبقى. ولتجعل خدمة مجانية لمستخدم بعينه: خياراته ← «خدمات مجانية»، ولسعر غير هذا لمستخدم بعينه: خياراته ← «سعر خاص».</p>
<div class="prg">{% for k in ['comment', 'like', 'repost', 'bookmark'] %}<label class="prf"><span>{{pn[k]}}</span><input class="fs" name="{{k}}" dir="ltr" inputmode="decimal" autocomplete="off" value="{{ '%g'|format(prices[k]) }}"></label>{% endfor %}</div>
<label class="prf prw"><span>رصيد الحساب الجديد</span><input class="fs" name="welcome" dir="ltr" inputmode="decimal" autocomplete="off" value="{{ '%g'|format(welcome) }}"></label>
<p class="mut prh">يُضاف تلقائيًا لكل من ينشئ حسابًا جديدًا في التطبيق، مرة واحدة لكل جوال. و0 يوقفه.</p>
<button class="btn wide" style="margin-top:14px">حفظ الأسعار</button></form></details>
<details class="card prc" id="pay-card"><summary><span class="prc-h">{{ic('key')}}<b>الدفع عبر Binance</b></span><span class="prc-s"><span>{{ ('المعرّف ' ~ pay.binance_id) if pay.binance_id else 'لم يُحدَّد المعرّف' }}</span><span>{{ 'تحقق تلقائي' if pay.auto else ('تحقق يدوي: Binance يرفض موقع الخادم' if pay.blocked else 'تحقق يدوي') }}</span></span>{{ic('chev')}}</summary>
{% if pay.blocked %}<div class="note fl-bad" style="margin:10px 0 0">{{ic('alert')}}<p>Binance يرفض الطلبات من موقع هذا الخادم (عنوان IP في دولة لا تخدمها Binance)، فطلبات الشحن تصلك في «رسائل العملاء» لتتحقق منها بنفسك. تُعاد التجربة تلقائيًا بعد يوم، أو اضغط «اختبار الاتصال».</p></div>{% endif %}
<form method="post" action="/{{admin}}/payment" data-toast="تم الحفظ"><p class="mut">يظهر معرّفك للمستخدم في «شحن رصيد»: يحوّل إليه عبر Binance Pay بعملة USDT، ثم يكتب المبلغ ورقم العملية (Order ID). مع مفتاح Binance API يتحقق الخادم من وصول التحويل إلى حسابك (وارد، بعملة دولارية، بالمبلغ نفسه، ولم يُستخدم من قبل) ويشحن رصيده فورًا. بدون المفتاح يصلك طلبه في «رسائل العملاء» لتتحقق بنفسك.</p>
<p class="l">معرّف Binance Pay (Binance ID)</p>
<input class="fs" name="binance_id" dir="ltr" inputmode="numeric" autocomplete="off" value="{{ pay.binance_id }}" placeholder="123456789">
<p class="l">ملاحظة للمستخدم <small>(اختياري)</small></p>
<textarea class="ta" name="note" maxlength="500" rows="3" placeholder="مثال: أقل شحن 5$.">{{ pay.note }}</textarea>
<p class="l">مفتاح Binance API <small>(للتحقق التلقائي، بصلاحية القراءة فقط)</small></p>
<input class="fs" name="api_key" dir="ltr" autocomplete="off" spellcheck="false" placeholder="{{ 'محفوظ: اتركه فارغًا ليبقى' if pay.has_key else 'API Key' }}">
<p class="l">السر (Secret Key)</p>
<input class="fs" name="api_secret" type="password" dir="ltr" autocomplete="new-password" spellcheck="false" placeholder="{{ 'محفوظ: اتركه فارغًا ليبقى' if pay.has_key else 'Secret Key' }}">
<p class="mut" style="margin-top:8px">أنشئ المفتاح من Binance ← API Management بصلاحية «Enable Reading» فقط، بلا تداول ولا سحب، ويُفضَّل تقييده بعنوان IP هذا الخادم. يبقى على هذا الخادم ولا يظهر في اللوحة.</p>
<button class="btn wide" style="margin-top:14px">حفظ</button></form>
{% if pay.has_key %}<div class="row" style="display:flex;gap:8px;margin-top:10px"><form method="post" action="/{{admin}}/binance/test" data-long style="flex:1"><button class="btn ghost wide">اختبار الاتصال</button></form>
<form method="post" action="/{{admin}}/binance/forget" style="flex:1" data-title="حذف مفتاح Binance؟" data-confirm="يتوقف التحقق التلقائي، وتصلك طلبات الشحن في «رسائل العملاء»." data-yes="حذف" data-kind="danger" data-toast="حُذف المفتاح"><button class="btn ghost wide">حذف المفتاح</button></form></div>{% endif %}</details>
<details class="card prc" id="pc-card"><summary><span class="prc-h">{{ic('sort')}}<b>سرعة التنفيذ</b></span><span class="prc-s"><span>كتابة التعليق <bdi dir="ltr">{{ '%g'|format(pace.typing[0]) }}–{{ '%g'|format(pace.typing[1]) }}</bdi> ث</span><span>بين الأزرار <bdi dir="ltr">{{ '%g'|format(pace.gap[0]) }}–{{ '%g'|format(pace.gap[1]) }}</bdi> ث</span><span>بعد التحميل <bdi dir="ltr">{{ '%g'|format(pace.settle[0]) }}–{{ '%g'|format(pace.settle[1]) }}</bdi> ث</span>{% if pace.in_page_on %}<span>فتح سريع <bdi dir="ltr">{{ pace.in_page[0] }}–{{ pace.in_page[1] }}</bdi> تغريدات{{ '، عبر الرئيسية' if pace.via_home else '' }}</span>{% else %}<span>فتح سريع: متوقف</span>{% endif %}</span>{{ic('chev')}}</summary>
<form method="post" action="/{{admin}}/pace" data-toast="تم حفظ سرعة التنفيذ"><p class="mut">بالثواني، ويختار التطبيق كل مرة رقمًا عشوائيًا بين «من» و«إلى». تُطبَّق على كل المستخدمين من مهمتهم التالية.</p>
<p class="l">مدة كتابة التعليق كله</p>
<div class="prg"><label class="prf"><span>من</span><input class="fs" name="typing_from" dir="ltr" inputmode="decimal" autocomplete="off" value="{{ '%g'|format(pace.typing[0]) }}"></label><label class="prf"><span>إلى</span><input class="fs" name="typing_to" dir="ltr" inputmode="decimal" autocomplete="off" value="{{ '%g'|format(pace.typing[1]) }}"></label></div>
<p class="l">بين نقر كل زر والذي بعده</p>
<div class="prg"><label class="prf"><span>من</span><input class="fs" name="gap_from" dir="ltr" inputmode="decimal" autocomplete="off" value="{{ '%g'|format(pace.gap[0]) }}"></label><label class="prf"><span>إلى</span><input class="fs" name="gap_to" dir="ltr" inputmode="decimal" autocomplete="off" value="{{ '%g'|format(pace.gap[1]) }}"></label></div>
<p class="l">بعد تحميل التغريدة وقبل أول نقرة <small>(لا ينقر قبل أن تظهر أزرار التغريدة)</small></p>
<div class="prg"><label class="prf"><span>من</span><input class="fs" name="settle_from" dir="ltr" inputmode="decimal" autocomplete="off" value="{{ '%g'|format(pace.settle[0]) }}"></label><label class="prf"><span>إلى</span><input class="fs" name="settle_to" dir="ltr" inputmode="decimal" autocomplete="off" value="{{ '%g'|format(pace.settle[1]) }}"></label></div>
<input type="hidden" name="in_page_form" value="1">
<label class="opt au"><input type="checkbox" name="in_page_on" value="1"{% if pace.in_page_on %} checked{% endif %}><span class="pi">{{ic('sort')}}</span><span><b>الفتح السريع للتغريدات</b><small>تُفتح التغريدة داخل صفحة X بدون تحميلها كاملة، بالعدد الذي تحدده تحت. متوقف: كل تغريدة تُحمَّل كاملة</small></span><span class="ck">{{ic('check')}}</span></label>
<label class="opt au"><input type="checkbox" name="via_home" value="1"{% if pace.via_home %} checked{% endif %}><span class="pi">{{ic('home')}}</span><span><b>عبر الصفحة الرئيسية</b><small>مع الفتح السريع والتنفيذ السريع: بعد كل تغريدة تعود صفحة X إلى الرئيسية، ومنها تُفتح التالية (بدون تحميل كامل)، فلا يبقى في الصفحة شيء من التغريدة السابقة. متوقف: من تغريدة إلى تغريدة مباشرة</small></span><span class="ck">{{ic('check')}}</span></label>
<p class="l">عدد التغريدات التي تُفتح بدون تحميل الصفحة كاملة <small>(مع الفتح السريع؛ عدد صحيح، وبعدها تُحمَّل التغريدة التالية كاملة)</small></p>
<div class="prg"><label class="prf"><span>من</span><input class="fs" name="in_page_from" dir="ltr" inputmode="numeric" autocomplete="off" value="{{ pace.in_page[0] }}"></label><label class="prf"><span>إلى</span><input class="fs" name="in_page_to" dir="ltr" inputmode="numeric" autocomplete="off" value="{{ pace.in_page[1] }}"></label></div>
<button class="btn wide" style="margin-top:14px">حفظ سرعة التنفيذ</button></form></details>
<details class="card prc" id="dv-card"><summary><span class="prc-h">{{ic('phone')}}<b>الأجهزة</b></span><span class="prc-s"><span>{{ 'جهاز واحد لكل مستخدم' if one_device else 'عدة أجهزة لكل مستخدم' }}</span><span>الأجوال المسجّلة: <bdi dir="ltr">{{stats.bound}}</bdi></span></span>{{ic('chev')}}</summary>
<form method="post" action="/{{admin}}/devices" data-want="settings,sum,rows,bodies" data-toast="تم الحفظ"><p class="mut">على كم جوال يعمل رمز المستخدم أو حسابه. الرصيد والتعليقات والأرقام واحدة له على كل جوالاته.</p>
<div class="eng">
<label class="opt"><input type="radio" name="one_device" value="0"{% if not one_device %} checked{% endif %}><span class="pi">{{ic('users')}}</span><span><b>عدة أجهزة</b><small>يدخل برمزه أو حسابه من أي جوال، وتعمل كلها معًا</small></span><span class="ck">{{ic('check')}}</span></label>
<label class="opt"><input type="radio" name="one_device" value="1"{% if one_device %} checked{% endif %}><span class="pi">{{ic('lock')}}</span><span><b>جهاز واحد</b><small>يعمل على أول جوال دخل به فقط، حتى «تحرير الأجهزة»؛ وأجواله الأخرى تخرج</small></span><span class="ck">{{ic('check')}}</span></label>
</div>
<button class="btn wide" style="margin-top:14px">حفظ</button></form></details>
<details class="card prc" id="pr-card"><summary><span class="prc-h">{{ic('edit')}}<b>برومبت التعليقات</b></span><span class="prc-s"><span>{{ 'مُعدَّل' if prompt.custom else 'الافتراضي' }}</span><span>حتى <bdi dir="ltr">{{prompt.max_chars}}</bdi> حرف</span><span><bdi dir="ltr">{{prompt.angles|length}}</bdi> زاوية · <bdi dir="ltr">{{prompt.manners|length}}</bdi> أسلوب</span></span>{{ic('chev')}}</summary>
<form method="post" action="/{{admin}}/prompt" data-toast="تم حفظ البرومبت" id="pr-form"><p class="mut">ما يُطلب من الذكاء الاصطناعي في كل تعليق. التعليقات تُكتب على هذا الخادم، فيُطبَّق التعديل على كل المستخدمين من التعليق التالي، بلا تحديث للتطبيق أو السكربت.</p>
<label class="l" for="pr-text">التعليمات</label>
<textarea id="pr-text" class="ta pr-ta" name="text" dir="auto" rows="12" maxlength="8000" spellcheck="false">{{prompt.text}}</textarea>
<p class="mut prh">يوضع في كل تعليق مكان: <bdi class="pm">{angle}</bdi> زاوية من القائمة · <bdi class="pm">{manner}</bdi> أسلوب الحساب · <bdi class="pm">{words}</bdi> عدد الكلمات · <bdi class="pm">{max_chars}</bdi> أقصى طول · <bdi class="pm">{voice}</bdi> صيغة الرد التي اختارها المستخدم (مذكر، مؤنث، محايد).</p>
<label class="l" for="pr-angles">زوايا الرد <small>(سطر لكل زاوية، تُختار واحدة عشوائيًا لكل تعليق)</small></label>
<textarea id="pr-angles" class="ta" name="angles" dir="auto" rows="6" spellcheck="false">{{prompt.angles_text}}</textarea>
<label class="l" for="pr-manners">أساليب الكتابة <small>(سطر لكل أسلوب، ولكل حساب أسلوب ثابت منها)</small></label>
<textarea id="pr-manners" class="ta" name="manners" dir="auto" rows="6" spellcheck="false">{{prompt.manners_text}}</textarea>
<label class="prf prw"><span>أقصى طول للتعليق (حروف مع المسافات)</span><input class="fs" name="max_chars" dir="ltr" inputmode="numeric" autocomplete="off" value="{{prompt.max_chars}}"></label>
<p class="mut prh">من 60 إلى 280، وعدد الكلمات المطلوب يتبعه تلقائيًا. الخانة الفارغة تعني الافتراضي.</p>
<button class="btn wide" style="margin-top:14px">حفظ البرومبت</button></form>
<div class="prt"><p class="l">جرّب قبل الحفظ</p>
<textarea id="pr-tweet" class="ta" rows="3" dir="auto" maxlength="4000" placeholder="الصق رابط التغريدة أو نصها…" aria-label="رابط تغريدة أو نصها للتجربة"></textarea>
<div class="prt-r"><select id="pr-voice" class="fs" aria-label="صيغة الرد"><option value="male">مذكر</option><option value="female">مؤنث</option><option value="neutral">محايد</option></select><button type="button" class="btn ghost" id="pr-go">جرّب</button></div>
<p id="pr-out" class="prt-o" aria-live="polite" hidden></p>
<p class="mut prh">يكتب تعليقًا واحدًا بما هو مكتوب أعلاه ولو لم تحفظه، بمفتاحك الحالي، ولا يُحسب على أي مستخدم. ومن الرابط يقرأ التغريدة كما يقرأها التطبيق: نصها، والتغريدة التي تقتبسها، وصورتها إن كان نصها قصيرًا.</p></div>
{% if prompt.custom %}<form method="post" action="/{{admin}}/prompt/reset" data-title="استعادة البرومبت الافتراضي؟" data-confirm="تُمسح تعديلاتك على التعليمات والزوايا والأساليب والطول، ويعود كل شيء كما كان في البداية." data-yes="استعادة الافتراضي" data-kind="danger" data-toast="عاد البرومبت الافتراضي"><button class="btn ghost wide" style="margin:0 0 16px">استعادة الافتراضي</button></form>{% endif %}
</details>"""

PANEL_ROWS = r"""<div class="list" id="list">
{% for c in codes if not c.idle %}{{ uhead(c) }}{% endfor %}
</div>
{% if stats.idle %}<details class="card prc idle" id="idle"><summary><span class="prc-h">{{ic('clock')}}<b>غير نشطين</b><span class="tg" id="idle-n">{{stats.idle}}</span></span><span class="prc-s">لم يستخدموا التطبيق منذ يومين أو أكثر</span>{{ic('chev')}}</summary>
<div class="list" id="list-idle">
{% for c in codes if c.idle %}{{ uhead(c) }}{% endfor %}
</div></details>{% endif %}"""

PANEL_KEYS = r"""<div class="card pad"><h2>الكاتب الحالي</h2><p class="mut">اختر المحرّك الذي يكتب التعليقات. يمكنك التبديل بينهما في أي لحظة.</p>
<form class="eng" method="post" action="/{{admin}}/engine" data-auto data-toast="تم تغيير الكاتب">
<label class="opt"><input type="radio" name="engine" value="gemini" {{ 'checked' if engine=='gemini' else '' }}><span class="pi" aria-hidden="true">G</span><span><b>Gemini</b><small>{{ 'المفتاح مضبوط' if gemini_set else 'لا يوجد مفتاح' }}</small></span><span class="ck">{{ic('check')}}</span></label>
<label class="opt"><input type="radio" name="engine" value="claude" {{ 'checked' if engine=='claude' else '' }}><span class="pi" aria-hidden="true">C</span><span><b>Claude</b><small>{{ 'المفتاح مضبوط' if claude_set else 'لا يوجد مفتاح' }}</small></span><span class="ck">{{ic('check')}}</span></label>
</form>
{% if nokey %}<div class="note" role="status">{{ic('alert')}}<p>الكاتب المختار بلا مفتاح، فلن تُكتب أي تعليقات. أضف مفتاحه في الأسفل أو اختر الكاتب الآخر.</p></div>{% endif %}
<p style="margin:14px 2px 6px;font-weight:700;font-size:14px">اتصال Gemini</p>
<form class="eng" method="post" action="/{{admin}}/gemini-provider" data-auto data-toast="تم تغيير اتصال Gemini">
<label class="opt"><input type="radio" name="provider" value="google" {{ 'checked' if gemini_provider=='google' else '' }}><span class="pi" aria-hidden="true">G</span><span><b>مباشر Google</b><small>{{ 'المفتاح مضبوط' if google_set else 'لا يوجد مفتاح' }}</small></span><span class="ck">{{ic('check')}}</span></label>
<label class="opt"><input type="radio" name="provider" value="openrouter" {{ 'checked' if gemini_provider=='openrouter' else '' }}><span class="pi" aria-hidden="true">R</span><span><b>عبر OpenRouter</b><small>{{ 'المفتاح مضبوط' if openrouter_set else 'لا يوجد مفتاح' }}</small></span><span class="ck">{{ic('check')}}</span></label>
</form>
{% if engine=='gemini' and gemini_provider=='openrouter' and not openrouter_set %}<div class="note" role="status">{{ic('alert')}}<p>اخترت «عبر OpenRouter» دون مفتاح OpenRouter. أضف المفتاح في الأسفل.</p></div>{% endif %}
</div>
<div class="g2">
{% for k in [('gemini','Gemini',google_set,gemini_model,gemini_default,'G','الصق مفتاح Gemini'),('claude','Claude',claude_set,claude_model,claude_default,'C','الصق مفتاح Claude (sk-ant-…)')] %}
<form class="card pad" method="post" action="/{{admin}}/key" data-toast="تم حفظ إعدادات {{k[1]}}"><input type="hidden" name="which" value="{{k[0]}}">
<div class="ph"><span class="pi" aria-hidden="true">{{k[5]}}</span><div><h3>{{k[1]}}</h3><span class="b {{ 'on' if k[2] else 'off' }}">{{ 'المفتاح مضبوط' if k[2] else 'لا يوجد مفتاح' }}</span></div>{% if engine==k[0] %}<span class="tag">الكاتب الحالي</span>{% endif %}</div>
<label class="l" for="k-{{k[0]}}">مفتاح API</label>
<div class="pw"><input class="kin" id="k-{{k[0]}}" type="password" name="api_key" dir="ltr" autocomplete="off" autocapitalize="off" autocorrect="off" spellcheck="false" placeholder="{{ 'الصق مفتاحًا جديدًا للتبديل' if k[2] else k[6] }}"><button type="button" class="eye" data-eye aria-label="إظهار المفتاح" aria-pressed="false">{{ic('eye')}}</button></div>
<label class="l" for="m-{{k[0]}}">النموذج</label><input id="m-{{k[0]}}" name="model" dir="ltr" value="{{k[3]}}" placeholder="{{k[4]}}" autocomplete="off" autocapitalize="off" autocorrect="off" spellcheck="false">
<p class="hint">{{ic('lock')}}<span>يُحفظ المفتاح مختومًا على الخادم ولا يُرسل إلى الأجهزة.</span></p>
<button class="btn wide">حفظ الإعدادات</button></form>
{% endfor %}
<form class="card pad" method="post" action="/{{admin}}/key" data-toast="تم حفظ إعدادات OpenRouter"><input type="hidden" name="which" value="openrouter">
<div class="ph"><span class="pi" aria-hidden="true">R</span><div><h3>OpenRouter</h3><span class="b {{ 'on' if openrouter_set else 'off' }}">{{ 'المفتاح مضبوط' if openrouter_set else 'لا يوجد مفتاح' }}</span></div>{% if engine=='gemini' and gemini_provider=='openrouter' %}<span class="tag">الكاتب الحالي</span>{% endif %}</div>
<label class="l" for="k-openrouter">مفتاح OpenRouter</label>
<div class="pw"><input class="kin" id="k-openrouter" type="password" name="api_key" dir="ltr" autocomplete="off" autocapitalize="off" autocorrect="off" spellcheck="false" placeholder="{{ 'الصق مفتاحًا جديدًا للتبديل' if openrouter_set else 'الصق مفتاح OpenRouter (sk-or-…)' }}"><button type="button" class="eye" data-eye aria-label="إظهار المفتاح" aria-pressed="false">{{ic('eye')}}</button></div>
<label class="l" for="m-openrouter">نموذج Gemini على OpenRouter</label><input id="m-openrouter" name="model" dir="ltr" value="{{openrouter_model}}" placeholder="{{openrouter_default}}" autocomplete="off" autocapitalize="off" autocorrect="off" spellcheck="false">
<p class="hint">{{ic('lock')}}<span>عند اختيار «عبر OpenRouter» تُكتب تعليقات Gemini بهذا المفتاح وهذا النموذج. يُحفظ مختومًا على الخادم ولا يُرسل إلى الأجهزة.</span></p>
<button class="btn wide">حفظ الإعدادات</button></form>
</div>"""

PANEL_NOTICES = r"""<form class="card pad" method="post" action="/{{admin}}/notice/new" data-toast="تم إرسال التنبيه">
<h2>إرسال تنبيه أو تعليمات</h2><p class="mut">تصل الرسالة إلى التطبيق خلال دقيقة تقريبًا، فتفتح قائمة التنبيهات داخله وحدها، ويظهر إشعار على الجوال إن كان التطبيق في الخلفية.</p>
<label class="l" for="n-text">الرسالة</label>
<textarea id="n-text" class="ta" name="text" rows="4" maxlength="1000" required placeholder="اكتب التنبيه أو التعليمات…"></textarea>
<p class="l">النوع</p>
<div class="eng nk">{% for k, name in notice_kinds.items() %}<label class="opt"><input type="radio" name="kind" value="{{k}}" {{ 'checked' if k=='info' else '' }}><span class="pi k-{{k}}" aria-hidden="true">{{ {'info':'i','warn':'!','urgent':'!!'}[k] }}</span><span><b>{{name}}</b><small>{{ {'info':'رسالة عادية','warn':'شيء يجب الانتباه له','urgent':'مهم جدًا، يُعرض بالأحمر'}[k] }}</small></span><span class="ck">{{ic('check')}}</span></label>{% endfor %}</div>
<label class="l" for="n-to">إلى</label>
<select id="n-to" class="fs" name="target"><option value="all">كل المستخدمين</option>{% for c in codes %}<option value="{{c.id}}">{{ c.label or 'بدون اسم' }} — {{c.code}}</option>{% endfor %}</select>
<button class="btn wide" style="margin-top:18px">{{ic('bell')}}إرسال</button>
</form>
<div class="card pad"><h2>المرسَلة</h2>
{% if notices %}<ul class="nl">{% for n in notices %}<li id="n{{n.id}}">
<div class="nh"><span class="nb k-{{n.kind}}">{{n.kind_name}}</span><span class="mut">إلى {{n.to}} · {{n.ago}}</span>
<form method="post" action="/{{admin}}/notice/delete" data-want="" data-gone="li" data-title="حذف التنبيه؟" data-confirm="يُحذف من الخادم فلا يصل إلى من لم يستلمه بعد. ما وصل إلى الأجهزة يبقى في قوائمها." data-yes="حذف" data-kind="danger" data-toast="تم حذف التنبيه"><input type="hidden" name="id" value="{{n.id}}"><button class="ib" aria-label="حذف التنبيه">{{ic('trash')}}</button></form></div>
<p class="nx">{{n.text}}</p><p class="mut nr">{{n.reach}}</p></li>{% endfor %}</ul>
{% else %}<p class="mut" style="margin-top:8px">لم ترسل أي تنبيه بعد.</p>{% endif %}
</div>"""

PANEL_CHAT = r"""<div class="card pad"><div class="sh"><h2>الدردشة</h2>
<form method="post" action="/{{admin}}/chat/switch" data-toast="{{ 'أُوقفت الدردشة' if chat.on else 'شُغّلت الدردشة' }}"><input type="hidden" name="on" value="{{ '0' if chat.on else '1' }}"><button class="sw{{ ' on' if chat.on else '' }}" role="switch" aria-checked="{{ 'true' if chat.on else 'false' }}" aria-label="الدردشة تعمل"><i></i></button></form></div>
<p class="mut">دردشة جماعية بين كل المستخدمين داخل التطبيق: تظهر كل رسالة باسم كاتبها، وتُحذف بعد ٢٤ ساعة. {{ 'تعمل الآن.' if chat.on else 'متوقفة الآن، وزرّها مخفي في التطبيقات.' }}</p>
<p class="cs"><span><b data-count>{{chat.count}}</b> رسالة</span><span><b>{{chat.writers}}</b> مستخدم كتب</span><span>خلال آخر ٢٤ ساعة</span></p>
</div>
<form class="card pad" method="post" action="/{{admin}}/chat/send" data-toast="تم الإرسال">
<h2>اكتب في الدردشة</h2><p class="mut">تظهر رسالتك للجميع باسم «الإدارة» مع علامة مميزة.</p>
<textarea class="ta" name="text" rows="3" maxlength="500" required placeholder="اكتب رسالة…"></textarea>
<button class="btn wide" style="margin-top:12px">{{ic('chat')}}إرسال</button>
</form>
<div class="card pad"><div class="sh"><h2>الرسائل</h2>{% if chat.msgs %}<form method="post" action="/{{admin}}/chat/delete" data-gone="all" data-title="حذف كل الرسائل؟" data-confirm="تُحذف كل رسائل الدردشة من الخادم ومن تطبيقات المستخدمين." data-yes="حذف الكل" data-kind="danger" data-toast="حُذفت كل الرسائل"><input type="hidden" name="id" value="0"><button class="btn ghost sm">حذف الكل</button></form>{% endif %}</div>
{% if chat.msgs %}<ul class="nl cl">{% for m in chat.msgs %}<li id="c{{m.id}}"{{ ' class=ad' if m.admin else '' }}>
<div class="nh"><b><bdi>{{m.name}}</bdi></b>{% if m.admin %}<span class="nb">رسالتك</span>{% elif m.who and m.who|lower != m.name|lower %}<span class="mut"><bdi>{{m.who}}</bdi></span>{% endif %}{% if m.muted %}<span class="nb k-urgent">ممنوع</span>{% endif %}<span class="mut">{{m.ago}}</span>
<form method="post" action="/{{admin}}/chat/delete" data-want="" data-gone="li" data-title="حذف الرسالة؟" data-confirm="تُحذف من الدردشة عند الجميع." data-yes="حذف" data-kind="danger" data-toast="تم حذف الرسالة"><input type="hidden" name="id" value="{{m.id}}"><button class="ib" aria-label="حذف الرسالة">{{ic('trash')}}</button></form></div>
{% if m.re %}<p class="cq">{% if m.re.gone %}ردًّا على رسالة محذوفة{% else %}ردًّا على <b><bdi>{{m.re.name}}</bdi></b>: <bdi>{{m.re.text}}</bdi>{% endif %}</p>{% endif %}
<p class="nx" dir="auto">{{m.text}}</p>
{% if m.seen %}<details class="cv"><summary>{{ic('eye')}}شاهدها {{m.seen|length}}</summary><p>{% for n in m.seen[:60] %}<bdi>{{n}}</bdi>{% if not loop.last %}، {% endif %}{% endfor %}{% if m.seen|length > 60 %} و{{m.seen|length - 60}} غيرهم{% endif %}</p></details>{% endif %}
{% if m.uid %}<div class="ma" style="margin-top:8px">{% if m.muted %}<form method="post" action="/{{admin}}/chat/mute" data-toast="أُلغي المنع"><input type="hidden" name="uid" value="{{m.uid}}"><input type="hidden" name="on" value="0"><button class="btn ghost sm">إلغاء المنع</button></form>
{% else %}<form method="post" action="/{{admin}}/chat/mute" data-title="منع «{{m.name}}» من الكتابة؟" data-confirm="لن يستطيع الكتابة في الدردشة حتى تلغي المنع، وتُحذف رسائله منها الآن." data-yes="منع" data-kind="danger" data-toast="تم المنع"><input type="hidden" name="uid" value="{{m.uid}}"><input type="hidden" name="on" value="1"><input type="hidden" name="wipe" value="1"><button class="btn ghost sm">منع من الكتابة</button></form>{% endif %}
{% if m.chosen %}<form method="post" action="/{{admin}}/chat/rename" data-title="تغيير اسم «{{m.name}}»؟" data-confirm="يُطلب منه اختيار اسم جديد قبل أن يكتب مرة أخرى. رسائله السابقة تبقى باسمها القديم." data-yes="تغيير" data-toast="سيختار اسمًا جديدًا"><input type="hidden" name="uid" value="{{m.uid}}"><button class="btn ghost sm">تغيير اسمه</button></form>{% endif %}</div>{% endif %}
</li>{% endfor %}</ul>
{% if chat.older %}<button type="button" class="btn ghost wide" data-older style="margin-top:12px">عرض الأقدم ({{chat.older}})</button>{% endif %}
{% else %}<p class="mut" style="margin-top:8px">لا رسائل خلال آخر ٢٤ ساعة.</p>{% endif %}
</div>
{% if chat.muted %}<div class="card pad"><h2>الممنوعون من الكتابة</h2><ul class="nl">{% for u in chat.muted %}<li><div class="nh"><b><bdi>{{u.name or 'بدون اسم'}}</bdi></b>{% if u.who and u.who|lower != (u.name or '')|lower %}<span class="mut"><bdi>{{u.who}}</bdi></span>{% endif %}
<form method="post" action="/{{admin}}/chat/mute" data-toast="أُلغي المنع"><input type="hidden" name="uid" value="{{u.uid}}"><input type="hidden" name="on" value="0"><button class="btn ghost sm">إلغاء المنع</button></form></div></li>{% endfor %}</ul></div>{% endif %}"""

PANEL_SUPPORT = r"""<div class="card pad"><div class="sh"><h2>رسائل العملاء</h2><form method="post" action="/{{admin}}/support/read" data-if="support"{% if not unread %} hidden{% endif %} data-toast="تم تعليم الكل كمقروء"><input type="hidden" name="id" value="0"><button class="btn ghost sm">تعليم الكل كمقروء</button></form></div>
<p class="mut">تصل من زر «مساعدة» في تطبيق كل مستخدم: وصف المشكلة، والصور أو الفيديو، ومعلومات الجهاز وآخر سطور السجل. ردّك يصل إلى تطبيقه في قائمة التنبيهات.</p></div>
{% if messages %}<div class="ml">{% for m in messages %}{{ mesg(m) }}{% endfor %}</div>
{% if messages_total > messages|length %}<p class="mut shown">تُعرض أحدث {{messages|length}} من {{messages_total}}. احذف القديمة لتظهر.</p>{% endif %}
{% else %}<div class="empty" style="margin-top:16px"><h3>لا توجد رسائل بعد</h3><p>تظهر هنا رسائل المستخدمين من زر «مساعدة» في التطبيق.</p></div>{% endif %}"""

PANEL_FAILURES = r"""<div class="card pad"><div class="sh"><h2>الأعطال</h2>{% if failures %}<div class="fa-all"><form method="post" action="/{{admin}}/failures/read" data-if="failures"{% if not failures_new %} hidden{% endif %} data-toast="تم تعليم الكل كمقروء"><input type="hidden" name="id" value="0"><button class="btn ghost sm">تعليم الكل كمقروء</button></form><form method="post" action="/{{admin}}/failures/delete" data-gone="all" data-title="حذف كل الأعطال؟" data-confirm="تُحذف كل تقارير الأعطال نهائيًا." data-yes="حذف الكل" data-kind="danger" data-toast="حُذفت كل الأعطال"><input type="hidden" name="id" value="0"><button class="btn ghost sm">حذف الكل</button></form></div>{% endif %}</div>
<p class="mut">يصل هنا تلقائيًا كل فشل في تطبيق أي مستخدم: مهمة توقفت بخطأ، أو اكتملت وفيها إجراءات فاشلة، أو خطأ في السكربت؛ ومعه سجل ذلك الحساب. لا يرى المستخدم شيئًا من ذلك.</p></div>
{% if failures %}<div class="ml">{% for f in failures %}{{ fail(f) }}{% endfor %}</div>
{% if failures_total > failures|length %}<p class="mut shown">تُعرض أحدث {{failures|length}} من {{failures_total}}. احذف القديمة لتظهر.</p>{% endif %}
{% else %}<div class="empty" style="margin-top:16px"><h3>لا توجد أعطال</h3><p>يظهر هنا كل فشل في تطبيقات المستخدمين، تلقائيًا ومعه السجل.</p></div>{% endif %}"""

PANEL_SCRIPT = r"""<div class="card pad"><h2>سكربت التطبيق</h2>
<p class="mut">هذا هو برنامج التطبيق. حدّثه من هنا: ارفع الملف المعدّل ثم اضغط «نشر التحديث»، فيظهر للمستخدمين زر «تحديث» داخل التطبيق، أو يُثبَّت عندهم وحده إن اخترت «تثبيت تلقائي» — دون بناء تطبيق جديد. رقم الإصدار تحدده هنا، ولا حاجة لتعديله داخل الملف.</p>
<dl class="mvd">
<div><dt>للجميع</dt><dd>{% if script_live.version %}الإصدار <b>{{script_live.version}}</b> · نُشر {{script_live_when}}{% if script_live.has_content %} · مع content.py{% endif %}{% if script_live.auto %} · <span class="b on">تثبيت تلقائي</span>{% endif %}{% else %}<span class="mut">لا يوجد سكربت منشور بعد. التطبيقات تعمل بالسكربت المدمج فيها.</span>{% endif %}</dd></div>
{% if script_pilot.version %}<div><dt>تجريبي</dt><dd>الإصدار <b>{{script_pilot.version}}</b> · عند {{script_pilot_names|length}} مستخدم · نُشر {{script_pilot_when}}{% if script_pilot.auto %} · <span class="b on">تثبيت تلقائي</span>{% endif %}</dd></div>{% endif %}
{% if script_staged.version %}<div><dt>المرفوع</dt><dd>الإصدار <b>{{script_staged.version}}</b>{% if script_can_publish %} · <span class="b on">جاهز للنشر</span>{% else %} · <span class="mut">منشور</span>{% endif %}</dd></div>{% endif %}
</dl>
{% if script_live.version %}{% if script_live.auto %}<form method="post" action="/{{admin}}/script/auto" data-toast="أُوقف التثبيت التلقائي"><input type="hidden" name="which" value="live"><input type="hidden" name="auto" value="0"><button class="btn sm ghost sa">{{ic('reset')}}إيقاف التثبيت التلقائي للإصدار {{script_live.version}}</button></form>
{% else %}<form method="post" action="/{{admin}}/script/auto" data-title="تثبيت تلقائي للإصدار {{script_live.version}}؟" data-confirm="يُثبَّت الإصدار {{script_live.version}} وحده عند كل مستخدم نسخته أقدم، دون زر «تحديث»، فور ألا تكون عنده مهمة جارية." data-yes="تثبيت تلقائي" data-toast="صار التثبيت تلقائيًا"><input type="hidden" name="which" value="live"><input type="hidden" name="auto" value="1"><button class="btn sm ghost sa">{{ic('reset')}}تثبيت الإصدار {{script_live.version}} تلقائيًا عند الجميع</button></form>
{% endif %}{% endif %}<form method="post" action="/{{admin}}/script/upload" enctype="multipart/form-data">
<label class="l" for="sc-gg">ملف السكربت (script_original.py أو gg.py)</label>
<input id="sc-gg" class="fs" type="file" name="gg" accept=".py,text/x-python,text/plain" required>
<label class="l" for="sc-content">ملف content.py <small>(اختياري، إن تغيّر)</small></label>
<input id="sc-content" class="fs" type="file" name="content" accept=".py,text/x-python,text/plain">
<label class="l" for="sc-ver">رقم الإصدار <small>(مقترح تلقائيًا، يجب أن يكون أعلى من {{script_floor or "1.0"}})</small></label>
<input id="sc-ver" name="version" dir="ltr" value="{{script_next}}" inputmode="decimal" pattern="[0-9٠-٩]+([.٫][0-9٠-٩]+){0,3}" autocomplete="off" autocapitalize="off" spellcheck="false" required>
<button class="btn wide ghost" style="margin-top:12px">{{ic('code')}}رفع السكربت</button></form>
{% if script_can_publish %}<form class="pub" method="post" action="/{{admin}}/script/publish" data-v="{{script_staged.version}}" data-title="نشر التحديث؟" data-confirm="سيصل الإصدار {{script_staged.version}} إلى كل المستخدمين، فيظهر لهم زر «تحديث» في التطبيق. تأكد أنك جرّبت الملف." data-yes="نشر" data-toast="تم نشر التحديث">
<p class="l">لمن يصل الإصدار {{script_staged.version}}؟</p>
<div class="eng">
<label class="opt"><input type="radio" name="target" value="all" checked><span class="pi">{{ic('users')}}</span><span><b>كل المستخدمين</b><small>يصل إلى كل من نسخته أقدم</small></span><span class="ck">{{ic('check')}}</span></label>
<label class="opt"><input type="radio" name="target" value="some"><span class="pi">{{ic('edit')}}</span><span><b>مستخدمون أختارهم (تجريبي)</b><small>جرّبه عندهم أولًا؛ الباقون يبقون على الإصدار الحالي</small></span><span class="ck">{{ic('check')}}</span></label>
</div>
<div class="pk" role="group" aria-label="من يصله الإصدار التجريبي">{% for c in codes %}<label class="pkr{{ '' if c.active else ' off' }}"><input type="checkbox" name="codes" value="{{c.id}}"><span class="pkn">{{ c.label or 'بدون اسم' }}</span><span class="pkc">{{c.code}}</span></label>{% else %}<p class="pke">لا يوجد مستخدمون بعد.</p>{% endfor %}</div>
<label class="opt au"><input type="checkbox" name="auto" value="1"><span class="pi">{{ic('reset')}}</span><span><b>تثبيت تلقائي</b><small>يُثبَّت عندهم وحده دون زر «تحديث»، فور ألا تكون عندهم مهمة جارية</small></span><span class="ck">{{ic('check')}}</span></label>
<button class="btn wide" style="margin-top:12px">{{ic('check')}}نشر التحديث (الإصدار {{script_staged.version}})</button></form>{% endif %}
{% if script_pilot.version %}<div class="pil">
<p class="pil-h">{{ic('edit')}}<span>الإصدار التجريبي <b>{{script_pilot.version}}</b> يصل الآن إلى: {{ script_pilot_names|join('، ') if script_pilot_names else 'لا أحد (حُذف من اخترتهم)' }}</span></p>
{% if not script_live.version %}<p class="pil-w">{{ic('alert')}}<span>لا يوجد إصدار منشور للجميع بعد، فالمستخدمون الجدد خارج التجربة لا يستطيعون تجهيز التطبيق. انشر للجميع حين تتأكد.</span></p>{% endif %}
<div class="pil-a">
<form method="post" action="/{{admin}}/script/pilot/promote" data-title="نشر للجميع؟" data-confirm="سيصل الإصدار {{script_pilot.version}} إلى كل المستخدمين، {{ 'ويُثبَّت عندهم تلقائيًا دون زر «تحديث».' if script_pilot.auto else 'فيظهر لهم زر «تحديث».' }}" data-yes="نشر للجميع" data-toast="تم النشر للجميع"><button class="btn">{{ic('check')}}نشر للجميع</button></form>
<form method="post" action="/{{admin}}/script/auto" data-toast="{{ 'أُوقف التثبيت التلقائي' if script_pilot.auto else 'صار التثبيت تلقائيًا' }}"><input type="hidden" name="which" value="pilot"><input type="hidden" name="auto" value="{{ '0' if script_pilot.auto else '1' }}"><button class="btn ghost">{{ic('reset')}}{{ 'إيقاف التلقائي' if script_pilot.auto else 'تثبيت تلقائي' }}</button></form>
<form method="post" action="/{{admin}}/script/pilot/cancel" data-title="إلغاء الإصدار التجريبي؟" data-confirm="لن يُعرض الإصدار {{script_pilot.version}} على أحد بعد الآن. من حدّث إليه يبقى على نسخته حتى يُنشر إصدار أعلى للجميع." data-yes="إلغاء التجريبي" data-kind="danger" data-toast="أُلغي الإصدار التجريبي"><button class="btn ghost">إلغاء التجريبي</button></form>
</div>
<details class="rs"><summary>تعديل من يصله</summary>
<form method="post" action="/{{admin}}/script/pilot/users" data-toast="تم حفظ المستخدمين">
<div class="pk on" role="group" aria-label="من يصله الإصدار التجريبي">{% for c in codes %}<label class="pkr{{ '' if c.active else ' off' }}"><input type="checkbox" name="codes" value="{{c.id}}"{% if c.id in script_pilot_ids %} checked{% endif %}><span class="pkn">{{ c.label or 'بدون اسم' }}</span><span class="pkc">{{c.code}}</span></label>{% endfor %}</div>
<button class="btn wide ghost" style="margin-top:10px">حفظ</button></form></details>
</div>{% endif %}
<ul class="notes"><li>{{ic('shield')}}<span>يُنزَّل السكربت عبر اتصال التطبيق المحمي بخادمك، ولا يصل إلا لجهاز يحمل رمزًا صالحًا.</span></li>
<li>{{ic('alert')}}<span>يُجرّب التطبيق تشغيل الإصدار الجديد قبل اعتماده؛ إن لم يعمل، يبقى على القديم ولا يتعطّل.</span></li>
<li>{{ic('edit')}}<span>«تجريبي»: انشر لمستخدمين تختارهم (أنت مثلًا) أولًا، ثم «نشر للجميع» حين تتأكد أنه سليم.</span></li>
<li>{{ic('reset')}}<span>«تثبيت تلقائي»: يسأل التطبيق عن التحديث كل 10 دقائق، ويثبّته وحده حين لا تكون عنده مهمة جارية أو نافذة تسجيل دخول، ثم يعيد تشغيل نفسه. يعمل عند من سكربته فيه هذه الميزة؛ من بقي على إصدار أقدم يظهر له زر «تحديث» هذه المرة فقط.</span></li></ul></div>

<div class="card pad" id="apk"><h2>ملف التطبيق (APK)</h2>
<p class="mut">ارفع آخر نسخة بنيتها من التطبيق، ثم انشرها للجميع أو لمستخدمين تختارهم (تجريبي): يظهر لمن نسخته أقدم زر «تنزيل التطبيق» أعلى صفحة السكربت. ورابط التنزيل الثابت يعطي دائمًا النسخة المنشورة للجميع.</p>
{% set al, ap, ast = app_slots.live, app_slots.pilot, app_slots.staged %}
<dl class="mvd">
<div><dt>للجميع</dt><dd>{% if al %}الإصدار <b>{{al.version}}</b> <span class="mut">(رقم {{al.code}})</span> · {{al.size_text}} · نُشر {{al.when}}{% else %}<span class="mut">لم تُنشر نسخة للجميع بعد.</span>{% endif %}</dd></div>
{% if ap %}<div><dt>تجريبي</dt><dd>الإصدار <b>{{ap.version}}</b> <span class="mut">(رقم {{ap.code}})</span> · عند {{ap.names|length}} مستخدم · نُشر {{ap.when}}</dd></div>{% endif %}
{% if ast %}<div><dt>المرفوع</dt><dd>الإصدار <b>{{ast.version}}</b> <span class="mut">(رقم {{ast.code}})</span> · {{ast.size_text}} · <span class="b on">جاهز للنشر</span>{% if ast.package != app_package %} · <span class="b">حزمة أخرى: <bdi dir="ltr">{{ast.package}}</bdi></span>{% endif %}</dd></div>{% endif %}
</dl>
<form method="post" action="/{{admin}}/app/upload" enctype="multipart/form-data">
<label class="l" for="ap-file">ملف التطبيق <small>(‎.apk)</small></label>
<input id="ap-file" class="fs" type="file" name="apk" accept=".apk,application/vnd.android.package-archive" required>
<button class="btn wide ghost" style="margin-top:12px">{{ic('phone')}}رفع التطبيق</button></form>
{% if ast %}<form class="apub" method="post" action="/{{admin}}/app/publish" data-v="{{ast.version}}" data-title="نشر التطبيق؟" data-confirm="يصل الإصدار {{ast.version}} من التطبيق إلى كل المستخدمين، فيظهر زر «تنزيل التطبيق» لكل من نسخته أقدم." data-yes="نشر" data-toast="تم نشر التطبيق">
<p class="l">لمن يصل الإصدار {{ast.version}}؟</p>
<div class="eng">
<label class="opt"><input type="radio" name="target" value="all" checked><span class="pi">{{ic('users')}}</span><span><b>كل المستخدمين</b><small>يظهر زر «تنزيل التطبيق» لكل من نسخته أقدم</small></span><span class="ck">{{ic('check')}}</span></label>
<label class="opt"><input type="radio" name="target" value="some"><span class="pi">{{ic('edit')}}</span><span><b>مستخدمون أختارهم (تجريبي)</b><small>جرّبه عندهم أولًا؛ الباقون يبقون على نسختهم</small></span><span class="ck">{{ic('check')}}</span></label>
</div>
<div class="pk" role="group" aria-label="من تصله النسخة التجريبية">{% for c in codes %}<label class="pkr{{ '' if c.active else ' off' }}"><input type="checkbox" name="codes" value="{{c.id}}"><span class="pkn">{{ c.label or 'بدون اسم' }}</span><span class="pkc">{{c.code}}</span></label>{% else %}<p class="pke">لا يوجد مستخدمون بعد.</p>{% endfor %}</div>
<label class="ckl" style="margin-top:12px"><input type="checkbox" name="notify" value="1" checked> أرسل لهم تنبيهًا بالنسخة</label>
<button class="btn wide" style="margin-top:12px">{{ic('check')}}نشر التطبيق (الإصدار {{ast.version}})</button></form>{% endif %}
{% if ap %}<div class="pil">
<p class="pil-h">{{ic('edit')}}<span>النسخة التجريبية <b>{{ap.version}}</b> من التطبيق تصل الآن إلى: {{ ap.names|join('، ') if ap.names else 'لا أحد (حُذف من اخترتهم)' }}</span></p>
<div class="pil-a">
<form method="post" action="/{{admin}}/app/pilot/promote" data-title="نشر للجميع؟" data-confirm="يصل الإصدار {{ap.version}} من التطبيق إلى كل المستخدمين، فيظهر زر «تنزيل التطبيق» لكل من نسخته أقدم." data-yes="نشر للجميع" data-toast="تم النشر للجميع"><button class="btn">{{ic('check')}}نشر للجميع</button></form>
<form method="post" action="/{{admin}}/app/pilot/cancel" data-title="إلغاء النسخة التجريبية؟" data-confirm="لن يُعرض الإصدار {{ap.version}} من التطبيق على أحد بعد الآن. من نزّله يبقى عليه." data-yes="إلغاء التجريبي" data-kind="danger" data-toast="أُلغيت النسخة التجريبية"><button class="btn ghost">إلغاء التجريبي</button></form>
</div>
<details class="rs"><summary>تعديل من تصله</summary>
<form method="post" action="/{{admin}}/app/pilot/users" data-toast="تم حفظ المستخدمين">
<div class="pk on" role="group" aria-label="من تصله النسخة التجريبية">{% for c in codes %}<label class="pkr{{ '' if c.active else ' off' }}"><input type="checkbox" name="codes" value="{{c.id}}"{% if c.id in ap.codes %} checked{% endif %}><span class="pkn">{{ c.label or 'بدون اسم' }}</span><span class="pkc">{{c.code}}</span></label>{% endfor %}</div>
<button class="btn wide ghost" style="margin-top:10px">حفظ</button></form></details>
</div>{% endif %}
{% if al %}<p class="l">رابط التنزيل <small>(النسخة المنشورة للجميع)</small></p>
<code class="lk">{{app_dl_link}}</code>
<div class="da"><button type="button" class="btn" data-copy="{{app_dl_link}}">{{ic('copy')}}نسخ الرابط</button><button type="button" class="btn ghost" data-share="{{app_dl_link}}">{{ic('share')}}مشاركة</button></div>
<form method="post" action="/{{admin}}/app/notify" data-title="إرسال تنبيه؟" data-confirm="يصل لكل المستخدمين تنبيه بأن الإصدار {{al.version}} من التطبيق جاهز، مع رابط التنزيل." data-yes="إرسال" data-toast="تم إرسال التنبيه"><button class="btn wide" style="margin-top:12px">{{ic('bell')}}إرسال تنبيه للمستخدمين</button></form>{% endif %}
<ul class="notes"><li>{{ic('shield')}}<span>زر «تنزيل التطبيق» داخل التطبيق يُنزّله عبر اتصاله المحمي بخادمك ويحفظه في «التنزيلات» بلا أي تحذير. أما الرابط فيُفتح في المتصفح، وقد يعرض «الاتصال غير خاص» لأن شهادة خادمك ذاتية: اضغط «متقدم» ثم «متابعة».</span></li>
<li>{{ic('edit')}}<span>«تجريبي»: انشره لمستخدمين تختارهم (أنت مثلًا) أولًا، ثم «نشر للجميع» حين تتأكد أنه يعمل.</span></li>
<li>{{ic('alert')}}<span>ليُثبَّت فوق النسخة الموجودة دون حذفها: نفس مفتاح التوقيع (keystore) الذي بنيت به النسخة السابقة، ورقم إصدار (versionCode) أعلى منها.</span></li></ul></div>
<div class="card pad" id="srv-card"><h2>تحديث لوحة التحكم</h2>
<p class="mut">بدل استبدال <bdi dir="ltr">control_server.py</bdi> في الاستضافة: اختر الملف الجديد أو الصق رابطه، واكتب كلمة مرور اللوحة. يُجرَّب أولًا على نسخة من بياناتك، ولا يُستبدل إلا إن فتحت لوحته؛ ثم يُعاد تشغيل الخادم به خلال ثوانٍ. ويبقى الحالي محفوظًا لـ«الرجوع للإصدار السابق».</p>
<dl class="mvd"><div><dt>يعمل الآن</dt><dd>{% if srv.now %}<bdi dir="ltr">{{srv.now.sha}}</bdi> · {{srv.now.when_text}}{% else %}—{% endif %}</dd></div>{% if srv.prev %}<div><dt>السابق</dt><dd><bdi dir="ltr">{{srv.prev.sha}}</bdi> · {{srv.prev.when_text}}</dd></div>{% endif %}</dl>
<form method="post" action="/{{admin}}/server/update" enctype="multipart/form-data" data-full data-title="تحديث لوحة التحكم؟" data-confirm="يُجرَّب الملف الجديد أولًا، ثم يُستبدل ويُعاد تشغيل الخادم: ثوانٍ قليلة لا تعمل فيها اللوحة والتطبيقات." data-yes="تحديث">
<label class="l" for="sv-file">الملف <small>(control_server.py)</small></label><input id="sv-file" class="fs" type="file" name="file">
<label class="l" for="sv-url">أو رابطه <small>(https)</small></label><input id="sv-url" class="fs" name="url" dir="ltr" inputmode="url" autocomplete="off" spellcheck="false" placeholder="https://github.com/…/control_server.py">
<label class="l" for="sv-pw">كلمة مرور لوحة التحكّم</label>
<div class="pw"><input id="sv-pw" type="password" name="password" required autocomplete="current-password"><button type="button" class="eye" data-eye aria-label="إظهار كلمة المرور" aria-pressed="false">{{ic('eye')}}</button></div>
<button class="btn wide" style="margin-top:14px">{{ic('reset')}}تجربة ثم تحديث</button></form>
{% if srv.prev %}<details class="acc rs"><summary class="axs"><span>الرجوع للإصدار السابق</span>{{ic('chev')}}</summary>
<form method="post" action="/{{admin}}/server/rollback" data-full data-title="الرجوع للإصدار السابق؟" data-confirm="يُوضع الإصدار السابق مكان الحالي ويُعاد تشغيل الخادم." data-yes="الرجوع" data-kind="danger">
<label class="l" for="sv-pw2">كلمة مرور لوحة التحكّم</label>
<div class="pw"><input id="sv-pw2" type="password" name="password" required autocomplete="current-password"><button type="button" class="eye" data-eye aria-label="إظهار كلمة المرور" aria-pressed="false">{{ic('eye')}}</button></div>
<button class="btn wide ghost" style="margin-top:12px">الرجوع للإصدار السابق</button></form></details>{% endif %}
</div>"""

PANEL_LINK = r"""<div class="card pad"><h2>رابط التطبيق</h2><p class="mut">انسخه كاملًا وضعه في التطبيق عند إعداد الخادم.</p>
<code class="lk">{{app_link}}</code>
<div class="da"><button type="button" class="btn" data-copy="{{app_link}}">{{ic('copy')}}نسخ الرابط</button><button type="button" class="btn ghost" data-share="{{app_link}}">{{ic('share')}}مشاركة</button></div>
<ul class="notes"><li>{{ic('shield')}}<span>يحمل الرابط بصمة شهادة الخادم، فلا يقبل التطبيق أي خادم آخر.</span></li><li>{{ic('lock')}}<span>الرابط سرّي: شاركه فقط مع من تعطيه رمز دخول.</span></li></ul></div>

{% if not in_owner_app %}<div class="card pad"><h2>تطبيق المالك</h2><p class="mut">افتح لوحة التحكّم من تطبيق أندرويد خاص بك، ويصلك إشعار عند كل عطل أو رسالة جديدة من المستخدمين. الصق هذا الرابط فيه أول مرة.</p>
<code class="lk">{{owner_link}}</code>
<div class="da"><button type="button" class="btn" data-copy="{{owner_link}}">{{ic('copy')}}نسخ رابط تطبيق المالك</button></div>
<ul class="notes"><li>{{ic('lock')}}<span>هذا الرابط يفتح لوحتك (مع كلمة المرور): لا تعطه أحدًا. يحمل بصمة شهادة الخادم، فلا يقبل التطبيق خادمًا غيره.</span></li></ul></div>{% endif %}

<div class="card pad"><h2>نقل التطبيقات إلى هذا الخادم</h2>
<p class="mut">إذا تعطّل خادمك القديم وشغّلت لوحة التحكّم هنا: اضغط «ربط» وأدخل <b>كلمة مرور لوحة التحكّم نفسها التي كانت على الخادم القديم</b>. يصل للتطبيقات أمر موقَّع بها بأن الخادم انتقل إلى هنا، فتتصل بهذا الخادم خلال دقائق.</p>
<dl class="mvd">
<div><dt>رمز الربط</dt><dd>{% if move_code %}<bdi class="mc">{{move_code}}</bdi> <span class="mut">يجب أن يكون نفسه على الخادم القديم والجديد (يأتي من كلمة المرور).</span>{% else %}<span class="mut">يظهر بعد تسجيل الدخول مرة.</span>{% endif %}</dd></div>
{% if move_public %}<div><dt>مفتاح الربط العام</dt><dd><bdi class="mk" dir="ltr">{{move_public}}</bdi><span class="mut"> يوضع في التطبيق عند بنائه (في السكربت: <bdi dir="ltr">MOVE_KEY</bdi>)، فيتبع التطبيقُ أمر النقل حتى عند تثبيته لأول مرة. عام وآمن، ولا يكشف كلمة المرور.</span>
<button type="button" class="btn ghost sm" data-copy="{{move_public}}" style="margin-top:6px">{{ic('copy')}}نسخ المفتاح</button></dd></div>{% endif %}
<div><dt>آخر ربط</dt><dd>{% if move_when %}{{move_when}}{% if move_active %} · <span class="b on">يُعاد إرساله تلقائيًا</span>{% endif %}{% if not move_moved_here %} <span class="mut">(لخادم آخر)</span>{% endif %}{% else %}<span class="mut">لم يُضغط «ربط» على هذا الخادم.</span>{% endif %}</dd></div>
</dl>
<button class="btn wide" type="button" data-open="mv">{{ic('link')}}ربط التطبيقات بهذا الخادم</button>
<ul class="notes"><li>{{ic('shield')}}<span>لا تتبع التطبيقات إلا أمرًا موقَّعًا بمفتاح من كلمة مرورك، فلا يستطيع أحد غيرك نقلها. ويمرّ الأمر مشفّرًا عبر {{relay}}.</span></li>
<li>{{ic('alert')}}<span>من غير نسخة احتياطية: تنتقل التطبيقات، لكن رموز المستخدمين القديمة لا تعمل هنا، فيطلب التطبيق رمزًا جديدًا تنشئه لهم من «المستخدمون».</span></li></ul></div>

<div class="card pad"><h2>النسخة الاحتياطية</h2>
<p class="mut">ملف واحد فيه كل ما على هذا الخادم: المستخدمون وأرصدتهم وسجلهم كامل، والمفاتيح كلها (ومنها مفتاح Binance وسرّه)، والإعدادات والإحصاءات، والدردشة، ورسائل العملاء بصورها، والأعطال، ورسائل القروبات وسجل البوت، والسكربت وملف التطبيق، وأسرار الخادم وشهادته. مشفّر بكلمة مرور لوحة التحكّم: لا يفتحه إلا من يعرفها، فلا تعطه أحدًا. احفظه خارج هذا الخادم (جوالك أو بريدك)، ونزّل نسخة جديدة كل فترة.</p>
<p class="bk{{ '' if backup_when else ' none' }}">{{ic('shield' if backup_when else 'alert')}}<span>{% if backup_when %}آخر نسخة نُزّلت {{backup_when}}.{% else %}لم تُنزَّل أي نسخة احتياطية بعد.{% endif %} حجمها الآن نحو {{backup_size}}.</span></p>
<form method="post" action="/{{admin}}/backup" data-long><label class="l" for="bk-pw">كلمة مرور لوحة التحكّم</label>
<div class="pw"><input id="bk-pw" type="password" name="password" required autocomplete="current-password"><button type="button" class="eye" data-eye aria-label="إظهار كلمة المرور" aria-pressed="false">{{ic('eye')}}</button></div>
{% if apk_size %}<input type="hidden" name="apk_asked" value="1"><label class="ckl"><input type="checkbox" name="apk" value="1" checked> مع ملف التطبيق (APK) <small>{{apk_size}}</small></label>
{% endif %}<button class="btn wide" style="margin-top:14px">{{ic('shield')}}تنزيل نسخة احتياطية</button></form>
<details class="acc rs"><summary class="axs"><span>استعادة نسخة احتياطية على هذا الخادم</span>{{ic('chev')}}</summary>
<form method="post" action="/{{admin}}/restore" enctype="multipart/form-data" data-full data-title="استعادة النسخة؟" data-confirm="تُستبدل كل بيانات هذا الخادم ببيانات النسخة (يُحفظ ما قبلها في مجلد before-restore)، ثم يُعاد تشغيله. يصير رابط لوحة المالك وكلمة مرورها كما في الخادم القديم." data-yes="استعادة" data-kind="danger">
<label class="l" for="rs-file">ملف النسخة (.ggbak) <small>(إن حُفظت في عدة ملفات فاخترها كلها معًا)</small></label><input id="rs-file" class="fs" type="file" name="file" accept=".ggbak,application/octet-stream" multiple required>
<label class="l" for="rs-pw">كلمة مرور النسخة (كلمة مرور الخادم القديم)</label>
<div class="pw"><input id="rs-pw" type="password" name="password" required autocomplete="off"><button type="button" class="eye" data-eye aria-label="إظهار كلمة المرور" aria-pressed="false">{{ic('eye')}}</button></div>
<label class="ckl"><input type="checkbox" name="confirm" value="1" required> أفهم أن بيانات هذا الخادم تُستبدل</label>
<button class="btn wide danger">استعادة وإعادة التشغيل</button></form></details></div>"""


def seen_text(row: dict) -> str:
    when = row.get("last_seen") or 0
    if not when:
        return "لم يدخل"
    delta = int(time.time()) - int(when)
    if delta < 60:
        return "الآن"
    if delta < 3600:
        return f"قبل {delta // 60} د"
    if delta < 86400:
        return f"قبل {delta // 3600} س"
    return f"قبل {delta // 86400} يوم"


_pages: dict[str, object] = {}


def render_page(source: str, **context) -> str:
    """One of the pages here. Its template is made ready the first time only: Flask's render_template_string does it
    again at every view, and for the panel that took longer than everything else in it."""
    page = _pages.get(source)
    if page is None:
        page = _pages[source] = app.jinja_env.from_string(source)
    return page.render(context)


@app.after_request
def compress_pages(response):
    """The panel's pages and data go compressed to a browser that asks so (about a tenth of their size): the
    phone loads them faster. The apps' requests, the files and the pictures go as they are."""
    if (response.direct_passthrough or response.status_code != 200 or response.headers.get("Content-Encoding")
            or response.mimetype not in ("text/html", "application/json")
            or "gzip" not in (request.headers.get("Accept-Encoding") or "")):
        return response
    body = response.get_data()
    if len(body) < 2048:
        return response
    packed = gzip.compress(body, 5)
    response.set_data(packed)
    response.headers["Content-Encoding"] = "gzip"
    response.headers["Content-Length"] = str(len(packed))
    response.headers.add("Vary", "Accept-Encoding")
    return response


# The panel's page comes in pieces: its frame with the open section at once, the others after it shows, and a change
# brings back only the pieces it changed, by the names in data-b (a section, or a part of one), «u:<id>» (a user's row and
# the rest of its card), «m:<id>» (a message), «f:<id>» (a failure), «bodies» (the rest of every user's card), «new» (the
# user just added). The page's script puts them in their places.
TABS = ("users", "keys", "notices", "chat", "support", "failures", "script", "link")


def panel_json(answer: dict) -> str:
    return json.dumps(answer, ensure_ascii=False, separators=(",", ":"))      # (in the order given: the page follows it)


def panel_asks() -> bool:
    """Whether the panel's own script sent this request: it takes the answer as data (see answer_panel)."""
    return request.headers.get("X-Panel") == "1" and request.path.startswith(f"/{ADMIN}/")


@functools.lru_cache(maxsize=1)
def panel_tools() -> dict:
    """What the pieces are made with (PANEL_MACROS)."""
    made = app.jinja_env.from_string(PANEL_MACROS).make_module({"admin": ADMIN, "svc": SERVICE_NAMES})
    return {name: getattr(made, name) for name in ("usd", "ic", "uhead", "ubody", "mesg", "fail")}


@functools.lru_cache(maxsize=1)
def panel_sign() -> str:
    """Of this version's page: a page left open from before an update of the server is loaded again."""
    return hashlib.sha256("".join((DASHBOARD, PANEL_MACROS, PANEL_USERS, PANEL_SUM, PANEL_SETTINGS, PANEL_ROWS, PANEL_KEYS,
                                   PANEL_NOTICES, PANEL_CHAT, PANEL_SUPPORT, PANEL_FAILURES, PANEL_SCRIPT, PANEL_LINK)
                                  ).encode("utf-8")).hexdigest()[:12]


def _unread_in(data: dict) -> int:
    items = data.get("items")
    return sum(1 for item in items if not item.get("read")) if isinstance(items, list) else 0


def _phones_text(n: int) -> str:
    return ("غير مربوط", "جهاز مربوط", "جهازان")[n] if n < 3 else f"{n} {'أجهزة' if n <= 10 else 'جهازًا'}"


class Panel:
    """What the page shows at this moment, each part of it read and made only when a piece needs it."""

    def __init__(self):
        self.now = int(time.time())

    # -- what it is made from
    @functools.cached_property
    def codes(self) -> list:
        with LOCK:
            return load_codes()

    @functools.cached_property
    def usage(self) -> dict:
        return load_usage()

    @functools.cached_property
    def acts(self) -> dict:
        return load_acts()

    @functools.cached_property
    def activity(self) -> dict:
        return load_activity()

    @functools.cached_property
    def comment_price(self) -> float:
        return _comment_price_then()

    @functools.cached_property
    def keys(self) -> dict:
        return load_keys()

    @functools.cached_property
    def nokey(self) -> bool:
        """The chosen writer has no key: no comment is written."""
        return not (gemini_ready(self.keys) if self.keys["engine"] == "gemini" else self.keys["claude_sealed"])

    def row(self, code: dict) -> dict:
        """A user as the page shows it (no password hash, no phones' ids, no ledger go into the page)."""
        code_id = code.get("id")
        row = {key: value for key, value in code.items() if key not in ("ledger", "account", "devices", "hw")}
        acts = acts_of(code_id, self.acts)
        # (its last execution as its app reports it, a task started or a service charged here, or its sign-in)
        acted = max(int(self.activity.get(code_id) or 0), int(acts["changed"] or 0), int(code.get("last_seen") or 0))
        phones = len(devices_of(code))
        row.update(usage=usage_of(code_id, self.usage, self.comment_price), acts=acts, pay=pay_of(code), balance=balance_of(code),
                   free=free_of(code), own=custom_prices_of(code), account_user=str((code.get("account") or {}).get("user") or ""),
                   acts_text=seen_text({"last_seen": acts["changed"]}) if acts["changed"] else "",
                   device_count=phones, devices_text=_phones_text(phones),
                   active_at=max(acted, int(code.get("created") or 0)), active_text=seen_text({"last_seen": acted}))
        row["idle"] = self.now - row["active_at"] > IDLE_AFTER
        return row

    @functools.cached_property
    def rows(self) -> list:
        return [self.row(code) for code in self.codes]

    @functools.cached_property
    def stats(self) -> dict:
        rows = self.rows
        prepaid = [r for r in rows if r["pay"] == PAY_PREPAID]
        later = [r for r in rows if r["pay"] != PAY_PREPAID]
        since_start = lifetime_totals(self.usage)
        income = income_slots()                      # («دخل اليوم»: from this server's midnight; the page redoes it
        midnight = time.mktime(time.localtime()[:3] + (0, 0, 0, 0, 0, -1))   # from the owner's own)
        return {
            "users": len(rows), "active": sum(1 for r in rows if r.get("active")),
            "bound": sum(r["device_count"] for r in rows), "idle": sum(1 for r in rows if r["idle"]),
            "comments": sum(r["usage"]["total"] for r in rows), "cost": round(sum(r["usage"]["cost"] for r in rows), 2),
            "repost": sum(r["acts"]["repost"] for r in rows), "like": sum(r["acts"]["like"] for r in rows),
            "bookmark": sum(r["acts"]["bookmark"] for r in rows),
            "all_comments": since_start["comments"], "all_cost": since_start["cost"],
            "income_today": round(sum(v for k, v in income.items() if k * INCOME_SLOT >= midnight), 2),
            "income_slots": json.dumps({str(k): v for k, v in income.items()}, separators=(",", ":")),
            # «مسبق»: what their balances hold now (and what the ones below zero owe); «آجل»: what they owe, their cost
            # since it was last cleared («تصفير التكلفة», when the owner collects it).
            "balance": round(sum(r["balance"] for r in prepaid if r["balance"] > 0), 4),
            "debt": round(sum(r["balance"] for r in prepaid if r["balance"] < 0), 4), "prepaid_n": len(prepaid),
            "later_debt": round(sum(r["usage"]["cost"] for r in later), 4),
            "later_n": sum(1 for r in later if r["usage"]["cost"] > 0)}

    @functools.cached_property
    def script(self) -> dict:
        """The three versions of the script on the server, and whether the uploaded one waits to be published."""
        live, staged, pilot = load_script_meta(SCRIPT_META), load_script_meta(STAGED_META), pilot_meta()
        sign = lambda meta: (meta.get("sha256"), meta.get("content_sha256"))
        return {"live": live, "staged": staged, "pilot": pilot,
                "waits": bool(staged.get("version")) and all(sign(staged) != sign(meta) for meta in (live, pilot))}

    # -- what the top bar shows, sent with every answer
    def top(self) -> dict:
        with CHAT_LOCK:
            chat_on = bool(_chat()["on"])
        return {"v": panel_sign(), "prices": load_prices(),
                "counts": {"support": known_of(SUPPORT_PATH, _unread_in), "failures": known_of(FAILURES_PATH, _unread_in)},
                "dots": {"keys": self.nokey, "chat": not chat_on, "script": self.script["waits"], "link": not SECRETS.get("last_backup")}}

    # -- the pieces
    def piece(self, name: str):
        """A piece by its name (None: there is no such thing, or it is gone)."""
        kind, _, of = name.partition(":")
        if kind == "u":
            code = next((code for code in self.codes if code.get("id") == of), None)
            return self._card(self.row(code)) if code else None
        if kind in ("m", "f"):
            found = (support_rows if kind == "m" else failure_rows)(self.codes, _whole(of) or -1)
            return panel_tools()["mesg" if kind == "m" else "fail"](found[0]) if found else None
        if kind == "new":
            code = next((code for code in self.codes if code.get("id") == g.get("new_code")), None)
            return dict(self._card(self.row(code)), id=code["id"], code=code["code"], name=code.get("label") or "") if code else None
        if kind == "bodies":
            body = panel_tools()["ubody"]
            return {row["id"]: body(row) for row in self.rows}
        if kind == "chat":
            return self._show(PANEL_CHAT, chat=chat_panel(self.codes, of == "all"))
        make = getattr(self, f"_{kind}", None) if kind in TABS + ("sum", "rows", "settings") else None
        return make() if make else None

    def pieces(self, names) -> dict:
        """The pieces asked for. One that cannot be made is left out (the log says why), and the others still come."""
        made = {}
        for name in names:
            try:
                made[name] = self.piece(name)
            except Exception:
                app.logger.exception("the panel's %s", name)
        return made

    def _show(self, source: str, **context) -> str:
        return render_page(source, admin=ADMIN, **panel_tools(), **context)

    def _card(self, row: dict) -> dict:
        tools = panel_tools()
        return {"head": tools["uhead"](row), "body": tools["ubody"](row), "idle": row["idle"]}

    def _users(self) -> str:
        return self._show(PANEL_USERS, codes=self.codes, nokey=self.nokey, grp=groups_panel() if self.codes else {},
                          sum=self._sum(), rows=self._rows())

    def _sum(self) -> str:
        return self._show(PANEL_SUM, stats=self.stats) if self.codes else ""

    def _rows(self) -> str:
        return self._show(PANEL_ROWS, codes=self.rows, stats=self.stats)

    def _settings(self) -> str:
        binance = load_binance()
        return self._show(PANEL_SETTINGS, prices=load_prices(), welcome=load_welcome(), pace=load_pace(), prompt=load_prompt(),
                          one_device=one_device(), stats={"bound": sum(len(devices_of(code)) for code in self.codes)},
                          pay=dict(public_payment(), has_key=bool(binance["key"]), blocked=binance_blocked(binance)))

    def _keys(self) -> str:
        keys = self.keys
        return self._show(
            PANEL_KEYS, engine=keys["engine"], nokey=self.nokey, gemini_set=gemini_ready(keys), claude_set=bool(keys["claude_sealed"]),
            gemini_model=keys["gemini_model"], claude_model=keys["claude_model"], gemini_default=GEMINI_DEFAULT_MODEL,
            claude_default=CLAUDE_DEFAULT_MODEL, gemini_provider=keys["gemini_provider"], google_set=bool(keys["gemini_sealed"]),
            openrouter_set=bool(keys["openrouter_sealed"]), openrouter_model=keys["openrouter_model"],
            openrouter_default=OPENROUTER_DEFAULT_MODEL)

    def _notices(self) -> str:
        return self._show(PANEL_NOTICES, codes=self.codes, notices=notice_rows(self.codes), notice_kinds=NOTICE_KINDS)

    def _support(self) -> str:
        items = load_support()["items"]
        return self._show(PANEL_SUPPORT, messages=support_rows(self.codes), messages_total=len(items),
                          unread=sum(1 for item in items if not item.get("read")))

    def _failures(self) -> str:
        items = load_failures()["items"]
        return self._show(PANEL_FAILURES, failures=failure_rows(self.codes), failures_total=len(items),
                          failures_new=sum(1 for item in items if not item.get("read")))

    def _script(self) -> str:
        live, staged, pilot = self.script["live"], self.script["staged"], self.script["pilot"]
        pilot_ids = set(pilot.get("codes") or [])
        when = lambda meta: seen_text({"last_seen": int(meta.get("published_at") or 0)}) if meta.get("published_at") else ""
        return self._show(
            PANEL_SCRIPT, codes=self.codes, srv=server_info(), app_slots=app_panel(self.codes), app_dl_link=app_download_link(),
            app_package=APP_PACKAGE, script_live=live, script_staged=staged, script_pilot=pilot, script_pilot_ids=pilot_ids,
            script_next=next_version(highest_published_version()), script_floor=highest_published_version(),
            script_pilot_names=[code.get("label") or code.get("code") or "" for code in self.codes if code.get("id") in pilot_ids],
            script_pilot_when=when(pilot), script_live_when=when(live), script_can_publish=self.script["waits"])

    def _link(self) -> str:
        move, last_backup = load_move(), int(SECRETS.get("last_backup") or 0)
        size, apk = backup_about()
        return self._show(
            PANEL_LINK, app_link=app_link(), owner_link=owner_app_link(request.host), relay=MOVE_RELAY.split("//")[-1],
            in_owner_app=OWNER_APP_MARK in (request.headers.get("User-Agent") or ""),
            move_code=move_code(SECRETS.get("move_public", "")), move_public=SECRETS.get("move_public", ""),
            move_when=seen_text({"last_seen": int(move.get("at") or 0)}) if move.get("at") else "",
            move_active=bool(move.get("record")) and int(time.time()) < int(move.get("until") or 0),
            move_moved_here=(move.get("link") or "").split("#")[0].split("/")[-1] == SECRETS["api_secret"],
            backup_when=seen_text({"last_seen": last_backup}) if last_backup else "",
            backup_size=size_text(size), apk_size=size_text(apk) if apk else "")


def prepare_pages() -> None:
    """The panel's templates made ready as the server starts, so the first page after it does not wait for them."""
    panel_tools()
    for source in (DASHBOARD, PANEL_USERS, PANEL_SUM, PANEL_ROWS, PANEL_SETTINGS, PANEL_KEYS, PANEL_NOTICES, PANEL_CHAT, PANEL_SUPPORT,
                   PANEL_FAILURES, PANEL_SCRIPT, PANEL_LINK, LOGIN_PAGE):
        if source not in _pages:
            _pages[source] = app.jinja_env.from_string(source)


@app.get(f"/{ADMIN}")
def dashboard():
    if not logged_in():
        return render_page(LOGIN_PAGE, admin=ADMIN, error="")
    panel = Panel()
    tab = request.cookies.get("pt") or ""            # (the section it was left on: the page says so here)
    tab = tab if tab in TABS else TABS[0]
    return render_page(DASHBOARD, admin=ADMIN, **panel_tools(), svc=SERVICE_NAMES, tabs=TABS, this_host=request.host,
                       top=dict(panel.top(), tab=tab), section=panel.pieces([tab]).get(tab) or "", flash=session.pop("flash", None))


@app.get(f"/{ADMIN}/parts")
def panel_parts():
    """The pieces the page asks for by themselves. (Without any: it only opens a connection, ahead of a change.)"""
    if not logged_in():
        return jsonify(ok=False, login=True), 401
    names = list(filter(None, dict.fromkeys((request.args.get("want") or "").split(","))))[:40]
    if not names:
        return jsonify(ok=True)
    panel = Panel()
    return Response(panel_json({"ok": True, "top": panel.top(), "pieces": panel.pieces(names)}), mimetype="application/json",
                    headers={"Cache-Control": "no-store"})


# The page's script sends each change with a number of its own (X-Once), and sends it again with the same number when the
# answer did not arrive: the change is done once, and the second time gets the first one's answer.
ONCE_SECONDS = 180
_once: dict[str, dict] = {}
_once_lock = threading.Lock()


@app.before_request
def do_once():
    number = request.headers.get("X-Once") or ""
    if request.method != "POST" or not panel_asks() or not re.fullmatch(r"[0-9a-z]{8,40}", number) or not logged_in():
        return None
    with _once_lock:
        now = time.monotonic()
        for old in [key for key, held in _once.items() if now - held["at"] > ONCE_SECONDS and held["done"].is_set()]:
            del _once[old]
        held = _once.get(number)
        if held is None:
            _once[number] = g.once = {"at": now, "done": threading.Event(), "answer": None}
            return None
    held["done"].wait(20)
    if held["answer"] is None:
        return Response("", 503)
    g.answered = True
    return Response(held["answer"][1], held["answer"][0], mimetype="application/json")


@app.after_request
def answer_panel(response):
    """To the page's script, a change answers with what to say, the top bar's numbers and the pieces it asked for
    (X-Want), instead of sending it to load the whole page again. A plain form still goes back to the page."""
    if request.method != "POST" or not panel_asks() or g.get("answered"):
        return response
    if response.status_code in (301, 302, 303, 307, 308) or response.status_code >= 400:
        if not logged_in():
            answer, status = {"ok": False, "login": True}, 401
        elif response.status_code >= 400:
            answer, status = {"ok": False, "say": {"kind": "bad", "text": f"لم يتم: خطأ في الخادم ({response.status_code})."}}, 200
        else:
            say = session.pop("flash", None)
            answer, status = {"ok": not say or say.get("kind") != "bad", "say": say}, 200
            try:
                panel, names = Panel(), list(filter(None, dict.fromkeys((request.headers.get("X-Want") or "").split(",")[:40])))
                answer.update(top=panel.top(), pieces=panel.pieces(names), reload=False)
                answer["reload"] = len(answer["pieces"]) < len(names)
            except Exception:
                app.logger.exception("the panel's pieces")
                answer["reload"] = True              # (what was asked is done: the page shows it by loading again)
        response.headers.pop("Location", None)
        response.status_code = status
        response.mimetype = "application/json"
        response.set_data(panel_json(answer))
    held = g.get("once")
    if held is not None and not response.direct_passthrough:
        held["answer"] = (response.status_code, response.get_data())
        held["done"].set()
    return response


@app.teardown_request
def done_once(_error=None):
    held = g.pop("once", None)
    if held is not None:
        held["done"].set()


@app.post(f"/{ADMIN}/login")
def login():
    password = request.form.get("password") or ""
    if hmac.compare_digest(hash_password(password, SECRETS["admin_salt"]), SECRETS["admin_hash"]):
        session["owner"] = True
        if not SECRETS.get("move_public"):
            remember_move_public(password)
        response = redirect(f"/{ADMIN}")
        if OWNER_APP_MARK in (request.headers.get("User-Agent") or ""):
            response.set_cookie(OWNER_COOKIE, owner_token(), max_age=OWNER_DAYS * 86400, secure=True, httponly=True,
                                samesite="Strict", path=f"/{ADMIN}")
        return response
    return render_page(LOGIN_PAGE, admin=ADMIN, error="كلمة المرور غير صحيحة.")


def remember_move_public(password: str) -> str:
    public = ed_public(move_seed(password)).hex()
    data = read_private_json(SECRETS_PATH) or {}
    data["move_public"] = public
    write_private_json(SECRETS_PATH, data)
    SECRETS["move_public"] = public
    return public


def password_ok(password: str) -> bool:
    return bool(password) and hmac.compare_digest(hash_password(password, SECRETS["admin_salt"]), SECRETS["admin_hash"])


def flash(kind: str, text: str) -> None:
    session["flash"] = {"kind": kind, "text": text}


@app.post(f"/{ADMIN}/move")
def move_apps_here():
    """«ربط التطبيقات بهذا الخادم»: a move order signed with the password's key, to this server's app link."""
    if not logged_in():
        return redirect(f"/{ADMIN}")
    password = request.form.get("password") or ""
    if not password_ok(password):
        flash("bad", "كلمة المرور غير صحيحة. لم يتم الربط.")
        return redirect(f"/{ADMIN}")
    if request.form.get("confirm") != "1":
        flash("bad", "أكّد النقل أولًا. لم يتم الربط.")
        return redirect(f"/{ADMIN}")
    host = re.sub(r"\s+", "", request.form.get("host") or "")
    if not re.fullmatch(r"(\[[0-9A-Fa-f:]{2,39}\]|[A-Za-z0-9](?:[A-Za-z0-9.\-]{0,251}[A-Za-z0-9])?)(:\d{1,5})?", host):
        flash("bad", "عنوان الخادم غير صالح. اكتب الـ IP أو النطاق (ويمكن معه رقم المنفذ).")
        return redirect(f"/{ADMIN}")
    if not re.search(r"(^[^\[\]:]+|\])(:\d{1,5})$", host) and LISTEN_PORT != 443:
        host = f"{host}:{LISTEN_PORT}"
    seed = move_seed(password)
    public = ed_public(seed)
    if SECRETS.get("move_public") != public.hex():
        remember_move_public(password)
    link = f"https://{host}/{SECRETS['api_secret']}#{certificate_fingerprint()}"
    now = int(time.time())
    record = move_seal(seed, link, now)
    problem = move_publish(record, public)
    write_private_json(MOVE_PATH, {"record": record, "public": public.hex(), "link": link, "at": now,
                                   "until": now + MOVE_REPEAT_DAYS * 86400, "published": 0 if problem else now})
    if problem:
        flash("warn", "حُفظ أمر النقل، لكن تعذّر إرساله الآن (" + problem + "). يحاول الخادم إرساله من جديد تلقائيًا كل ١٠ دقائق حتى ينجح.")
    else:
        flash("ok", "تم الربط. تنتقل التطبيقات إلى هذا الخادم خلال دقائق متى ما تعذّر عليها الوصول للخادم القديم "
                    "(وإلا خلال ٣ ساعات). يُعاد إرسال الأمر كل ٦ ساعات لمدة ٩٠ يومًا.")
    return redirect(f"/{ADMIN}")


_backup_lock = threading.Lock()             # (one backup made, or one opened, at a time)


def disk_trouble(exc: OSError) -> str:
    """Why a file could not be written, for the owner."""
    return "لا توجد مساحة كافية على قرص الخادم" if exc.errno == errno.ENOSPC else str(exc.strerror or exc)


def backup_sweep(keep: int) -> None:
    """The backups made before go: older than BACKUP_OUT_HOURS, or more than the newest keep."""
    files = sorted(BACKUP_OUT.glob("*.ggbak"), key=lambda path: -path.stat().st_mtime) if BACKUP_OUT.is_dir() else []
    for index, path in enumerate(files):
        if index >= keep or time.time() - path.stat().st_mtime > BACKUP_OUT_HOURS * 3600:
            path.unlink(missing_ok=True)


def backup_file_name(path: Path, part: int = 1, parts: int = 1) -> str:
    when = time.strftime("%Y%m%d-%H%M", time.localtime(path.stat().st_mtime))
    return f"control-backup-{when}" + (f"-{part}of{parts}" if parts > 1 else "") + ".ggbak"


@app.post(f"/{ADMIN}/backup")
def backup_download():
    """A backup, made in a file: the page then asks for it by its link (see backup_file); a plain form gets it here."""
    if not logged_in():
        return redirect(f"/{ADMIN}")
    password = request.form.get("password") or ""
    if not password_ok(password):
        flash("bad", "كلمة المرور غير صحيحة. لم تُنزَّل النسخة.")
        return redirect(f"/{ADMIN}#link")
    apk = request.form.get("apk") == "1" or not request.form.get("apk_asked")
    token = secrets.token_hex(12)
    path = BACKUP_OUT / f"{token}.ggbak"
    try:
        with _backup_lock:
            BACKUP_OUT.mkdir(parents=True, exist_ok=True, mode=0o700)
            backup_sweep(1)
            with os.fdopen(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "wb") as out:
                backup_pack(password, out, apk)
    except OSError as exc:
        path.unlink(missing_ok=True)
        flash("bad", f"تعذّر تجهيز النسخة: {disk_trouble(exc)}.")
        return redirect(f"/{ADMIN}#link")
    timer = threading.Timer(BACKUP_OUT_HOURS * 3600 + 60, backup_sweep, (1,))
    timer.daemon = True
    timer.start()
    with LOCK:
        data = read_private_json(SECRETS_PATH) or {}
        data["last_backup"] = int(time.time())
        write_private_json(SECRETS_PATH, data)
        SECRETS["last_backup"] = data["last_backup"]
    if panel_asks():
        size = path.stat().st_size
        parts = max(1, -(-size // BACKUP_PART))
        return jsonify(ok=True, url=f"/{ADMIN}/backup/{token}", size=size_text(size),
                       names=[backup_file_name(path, part, parts) for part in range(1, parts + 1)])
    response = send_file(path, mimetype="application/octet-stream", as_attachment=True, download_name=backup_file_name(path))
    response.call_on_close(lambda: path.unlink(missing_ok=True))
    return response


@app.get(f"/{ADMIN}/backup/<token>")
def backup_file(token):
    """A backup just made: the whole file, or (?part=, for «تطبيق المالك») one part of a big one."""
    if not logged_in():
        return redirect(f"/{ADMIN}")
    path = BACKUP_OUT / f"{token}.ggbak"
    if not re.fullmatch(r"[0-9a-f]{24}", token) or not path.is_file():
        flash("bad", "انتهت مهلة تنزيل هذه النسخة. نزّل نسخة جديدة.")
        return redirect(f"/{ADMIN}#link")
    if not request.args.get("part"):
        return send_file(path, mimetype="application/octet-stream", as_attachment=True, download_name=backup_file_name(path))
    parts = max(1, -(-path.stat().st_size // BACKUP_PART))
    part = _whole(request.args.get("part"))
    if not 1 <= part <= parts:
        return api_err("لا يوجد هذا الجزء.", 404)
    with open(path, "rb") as source:
        source.seek((part - 1) * BACKUP_PART)
        data = source.read(BACKUP_PART)
    if parts > 1:
        data = BACKUP_MAGIC_PART + bytes.fromhex(token)[:8] + part.to_bytes(2, "big") + parts.to_bytes(2, "big") + data
    return Response(data, mimetype="application/octet-stream", headers={"Cache-Control": "no-store"})


RESTORED_PAGE = r"""<!doctype html><html lang="ar" dir="rtl"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><meta name="robots" content="noindex,nofollow"><title>تمت الاستعادة</title>
<style>body{margin:0;min-height:100vh;display:grid;place-items:center;padding:16px;background:#eef2f1;color:#10201f;font:15px/1.7 system-ui,sans-serif}
.box{background:#fff;border:1px solid #dce4e2;border-radius:18px;padding:22px;max-width:520px}h1{font-size:19px;margin:0 0 8px}
code{display:block;direction:ltr;text-align:left;background:#f3f6f5;border:1px solid #dce4e2;border-radius:10px;padding:10px;margin:10px 0;overflow-wrap:anywhere;font-size:13px}
a{color:#0f6b66;font-weight:600}</style></head><body><div class="box">
<h1>تمت استعادة النسخة الاحتياطية</h1>
<p>يُعاد تشغيل خادم التحكّم الآن ليعمل ببيانات النسخة (المستخدمون ورموزهم والمفاتيح والشهادة). صار رابط لوحة المالك
رابطَ الخادم القديم، وكلمة مرورها كلمة مرور النسخة:</p>
<code>{{ link }}</code>
<p><a href="{{ link }}">افتح لوحة التحكّم</a> بعد ثوانٍ، ثم من تبويب «الربط» اضغط «ربط التطبيقات بهذا الخادم».</p>
</div></body></html>"""


@app.post(f"/{ADMIN}/restore")
def backup_restore():
    """A backup in place of this server's data: opened and checked beside it here, then put in its place as the server
    starts again (restore_put), before anything reads or writes there."""
    if not logged_in():
        return redirect(f"/{ADMIN}")
    password = request.form.get("password") or ""
    uploads = [upload for upload in request.files.getlist("file") if upload and upload.filename]
    if request.form.get("confirm") != "1":
        flash("bad", "أكّد الاستعادة أولًا. لم يتغيّر شيء.")
        return redirect(f"/{ADMIN}#link")
    if not uploads:
        flash("bad", "اختر ملف النسخة الاحتياطية.")
        return redirect(f"/{ADMIN}#link")
    if not _backup_lock.acquire(blocking=False):
        flash("bad", "نسخة أخرى تُجهَّز أو تُستعاد الآن. انتظر قليلًا.")
        return redirect(f"/{ADMIN}#link")
    why = ""
    try:
        shutil.rmtree(RESTORE_READY, ignore_errors=True)
        (RESTORE_READY / "data").mkdir(parents=True, mode=0o700)
        os.chmod(RESTORE_READY, 0o700)
        about = backup_unpack(BackupParts([upload.stream for upload in uploads]), password, RESTORE_READY / "data")
        old = read_private_json(RESTORE_READY / "data" / "secrets.json") or {}
        if not old.get("admin_path"):
            raise ValueError("النسخة ناقصة: لا تحمل أسرار الخادم.")
        write_private_json(RESTORE_READY / "order.json", {
            "keep": "before-restore-" + time.strftime("%Y%m%d-%H%M%S"), "whole": about["whole"], "folders": about["folders"]})
    except ValueError as exc:
        why = str(exc) if re.search("[\u0621-\u064a]", str(exc)) else "تعذّر فتح النسخة: الملف تالف."
    except OSError as exc:
        why = f"تعذّرت الاستعادة: {disk_trouble(exc)}."
    except Exception:
        why = "تعذّر فتح النسخة: الملف تالف."
    finally:
        if why:
            shutil.rmtree(RESTORE_READY, ignore_errors=True)
        _backup_lock.release()
    if why:
        flash("bad", why + " لم يتغيّر شيء.")
        return redirect(f"/{ADMIN}#link")
    port = "" if LISTEN_PORT == 443 else f":{LISTEN_PORT}"
    link = f"https://{request.host.split(':')[0] if not request.host.startswith('[') else request.host.split(']')[0] + ']'}{port}/{old['admin_path']}"
    session.clear()
    restart_server_soon("استعادة نسخة احتياطية: يُعاد تشغيل خادم التحكّم…")
    return render_page(RESTORED_PAGE, link=link)


# ----------------------------------------------------------------------------- «تحديث لوحة التحكم»
# The owner gives a new control_server.py from the panel (the file, or its link) instead of replacing it on the
# hosting. It is checked first: a control panel's file, Python that compiles. Then it is started on the side, on
# another port with a copy of this server's data, and its panel must open (signed in with the owner's password)
# and its apps' side answer. Only then is the running file kept as the previous one (.prev) and replaced, and the
# server starts again with it, in a few seconds. «الرجوع للإصدار السابق» puts the previous one back the same way.
SERVER_FILE = Path(__file__).resolve()
SERVER_PREV = SERVER_FILE.with_name(SERVER_FILE.name + ".prev")
SERVER_MAX = 8 * 1024 * 1024
SERVER_TRY_SECONDS = 45
_server_update_lock = threading.Lock()


def server_version(path: Path) -> dict:
    try:
        raw = path.read_bytes()
        when = int(path.stat().st_mtime)
    except OSError:
        return {}
    return {"sha": hashlib.sha256(raw).hexdigest()[:10], "when": when, "when_text": seen_text({"last_seen": when})}


def server_info() -> dict:
    return {"now": server_version(SERVER_FILE), "prev": server_version(SERVER_PREV) if SERVER_PREV.is_file() else {}}


def restart_server_soon(why: str) -> None:
    """Start this server again (the same command, so the file as it is now) once the answer has gone."""
    def again() -> None:
        time.sleep(1.5)
        try:
            analytics_flush()                        # («التحليلات»: what is counted, written before the restart)
        except Exception:
            pass
        try:
            chat_flush()                             # («الدردشة»: who has read how far)
        except Exception:
            pass
        print(why, flush=True)
        for fd in range(3, 4096):                  # (the listening socket closed, so the new start can bind it)
            try:
                os.set_inheritable(fd, False)
            except OSError:
                pass
        os.execv(sys.executable, [sys.executable] + sys.argv)
    threading.Thread(target=again, daemon=True).start()


def server_try(text: str, password: str) -> str:
    """Start this control_server.py on the side (another port, a copy of the data): "" when its panel opened and its
    apps' side answered, else why not (with the end of what it printed)."""
    work = DATA_DIR / "update-check"
    shutil.rmtree(work, ignore_errors=True)
    (work / "data").mkdir(parents=True)
    candidate = work / SERVER_FILE.name
    candidate.write_text(text, encoding="utf-8")
    for path in [*DATA_DIR.glob("*.json"), CERT_PATH, CERT_KEY_PATH]:
        if path.is_file() and path not in (BINANCE_PATH, TOPUPS_PATH):       # (its trial has nothing to do with payments)
            shutil.copy2(path, work / "data" / path.name)
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    env = dict(os.environ, CONTROL_DATA=str(work / "data"), CONTROL_HOST="127.0.0.1", CONTROL_PORT=str(port),
               CONTROL_PUBLIC_HOST="127.0.0.1", CONTROL_RELAY="http://127.0.0.1:9", PYTHONDONTWRITEBYTECODE="1")
    log = open(work / "out.log", "wb")
    proc = subprocess.Popen([sys.executable, str(candidate)], cwd=str(work), env=env, stdin=subprocess.DEVNULL,
                            stdout=log, stderr=subprocess.STDOUT)
    why = ""
    try:
        end = time.time() + SERVER_TRY_SECONDS
        while True:
            if proc.poll() is not None:
                why = "توقف قبل أن يعمل."
                break
            try:
                socket.create_connection(("127.0.0.1", port), timeout=1).close()
                break
            except OSError:
                if time.time() > end:
                    why = "لم يبدأ خلال وقت التجربة."
                    break
                time.sleep(0.5)
        if not why:
            context = ssl.create_default_context()
            context.check_hostname = False
            context.verify_mode = ssl.CERT_NONE            # (its own certificate, on this same machine)
            opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()),
                                                 urllib.request.HTTPSHandler(context=context))
            base = f"https://127.0.0.1:{port}"
            opener.open(f"{base}/{ADMIN}/login", data=urllib.parse.urlencode({"password": password}).encode(), timeout=20).read()
            page = opener.open(f"{base}/{ADMIN}", timeout=30).read().decode("utf-8", "replace")
            answer = json.loads(opener.open(urllib.request.Request(f"{base}/{API}/check", data=b'{"token":""}',
                                                                   headers={"Content-Type": "application/json"}), timeout=20).read())
            missing = set(re.findall(r' data-b="([a-z]+)"', page))
            if missing:                                    # (its sections come by themselves: each of them must)
                made = json.loads(opener.open(f"{base}/{ADMIN}/parts?want=" + ",".join(sorted(missing)), timeout=30).read())
                missing = {name for name in missing if (made.get("pieces") or {}).get(name) is None}
            if 'id="p-users"' not in page or missing:
                why = "فتحت لوحته، لكن صفحتها لم تكتمل."
            elif answer.get("ok") is not True:
                why = "لم يُجب التطبيقات كما يجب."
    except Exception as exc:                               # (it answered with an error, or not at all)
        why = f"تعذّر فتح لوحته ({type(exc).__name__}: {str(exc)[:120]})."
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=8)
        except subprocess.TimeoutExpired:
            proc.kill()
        log.close()
        if why:
            try:
                tail = [line for line in (work / "out.log").read_text("utf-8", "replace").splitlines() if line.strip()][-4:]
            except OSError:
                tail = []
            if tail:
                why += " آخر ما كتبه: " + " | ".join(line.strip()[:200] for line in tail)
        shutil.rmtree(work, ignore_errors=True)
    return why


SERVER_UPDATED_PAGE = r"""<!doctype html><html lang="ar" dir="rtl"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><meta name="robots" content="noindex,nofollow">
<meta http-equiv="refresh" content="8;url={{back}}"><title>{{title}}</title>
<style>body{margin:0;min-height:100vh;display:grid;place-items:center;padding:16px;background:#eef2f1;color:#10201f;font:15px/1.7 system-ui,sans-serif}
.box{background:#fff;border:1px solid #dce4e2;border-radius:18px;padding:22px;max-width:520px}h1{font-size:19px;margin:0 0 8px}
a{color:#0f6b66;font-weight:600}bdi{font-family:ui-monospace,monospace}</style></head><body><div class="box">
<h1>{{title}}</h1><p>{{text}}</p><p>الإصدار <bdi dir="ltr">{{sha}}</bdi>. تُفتح اللوحة وحدها بعد ثوانٍ، أو <a href="{{back}}">افتحها الآن</a>.</p>
</div></body></html>"""


def _server_update_text() -> tuple[str, str]:
    """The new file from the form (the file, or its link): its text, or "" and why not."""
    upload = request.files.get("file")
    link = (request.form.get("url") or "").strip()
    raw = b""
    if upload and upload.filename:
        raw = upload.read(SERVER_MAX + 1)
    elif link:
        if not re.fullmatch(r"https://\S{4,2000}", link):
            return "", "الرابط يجب أن يبدأ بـ https://"
        try:
            with urllib.request.urlopen(urllib.request.Request(link, headers={"User-Agent": "control-server-update"}),
                                        timeout=30) as answer:
                raw = answer.read(SERVER_MAX + 1)
        except Exception as exc:
            return "", f"تعذّر تنزيل الملف من الرابط ({type(exc).__name__})."
    else:
        return "", "اختر ملف control_server.py أو الصق رابطه."
    if not raw:
        return "", "الملف فارغ."
    if len(raw) > SERVER_MAX:
        return "", "الملف أكبر من المسموح (٨ ميجابايت)."
    try:
        text = raw.decode("utf-8").lstrip("\ufeff")
    except UnicodeDecodeError:
        return "", "هذا ليس ملفًا نصيًّا (UTF-8)."
    if 'DASHBOARD = r"""' not in text or "def backup_pack" not in text or "def api_task_start" not in text:
        return "", "هذا ليس ملف لوحة التحكم (control_server.py). تأكد أنه هو، لا سكربت التطبيق."
    try:
        compile(text, SERVER_FILE.name, "exec")
    except SyntaxError as exc:
        return "", f"في الملف خطأ في السطر {exc.lineno}: {exc.msg}."
    return text, ""


@app.post(f"/{ADMIN}/server/update")
def server_update():
    """«تحديث لوحة التحكم»: the new file tried on the side, then put in place of this one, and the server started again."""
    if not logged_in():
        return redirect(f"/{ADMIN}")
    if not password_ok(request.form.get("password") or ""):
        flash("bad", "كلمة المرور غير صحيحة. لم يتغيّر شيء.")
        return redirect(f"/{ADMIN}#script")
    text, why = _server_update_text()
    if why:
        flash("bad", why + " لم يتغيّر شيء.")
        return redirect(f"/{ADMIN}#script")
    if hashlib.sha256(text.encode("utf-8")).hexdigest()[:10] == server_version(SERVER_FILE).get("sha"):
        flash("ok", "هذا الملف هو نفسه الذي يعمل الآن. لم يتغيّر شيء.")
        return redirect(f"/{ADMIN}#script")
    if not _server_update_lock.acquire(blocking=False):
        flash("bad", "تحديث آخر يجري الآن. انتظر قليلًا.")
        return redirect(f"/{ADMIN}#script")
    try:
        why = server_try(text, request.form.get("password") or "")
        if why:
            flash("bad", "لم يُحدَّث: الملف الجديد لم يعمل في التجربة. " + why[:700])
            return redirect(f"/{ADMIN}#script")
        old = server_version(SERVER_FILE).get("sha", "")
        try:
            shutil.copy2(SERVER_FILE, SERVER_PREV)
            temporary = SERVER_FILE.with_name(SERVER_FILE.name + ".new")
            temporary.write_text(text, encoding="utf-8")
            os.replace(temporary, SERVER_FILE)
        except OSError as exc:
            flash("bad", f"تعذّر وضع الملف الجديد مكان القديم ({exc.strerror or exc}). لم يتغيّر شيء.")
            return redirect(f"/{ADMIN}#script")
    finally:
        _server_update_lock.release()
    new = server_version(SERVER_FILE).get("sha", "")
    restart_server_soon(f"حُدِّثت لوحة التحكم ({old} ← {new}): يُعاد تشغيل الخادم…")
    return render_page(SERVER_UPDATED_PAGE, title="تم التحديث", sha=new, back=f"/{ADMIN}#script",
                                  text="جُرّب الملف الجديد ونجح، ووُضع مكان القديم (محفوظًا كإصدار سابق)، ويُعاد تشغيل الخادم الآن.")


@app.post(f"/{ADMIN}/server/rollback")
def server_rollback():
    """«الرجوع للإصدار السابق»: the previous file back in place (and this one kept as the previous), then a restart."""
    if not logged_in():
        return redirect(f"/{ADMIN}")
    if not password_ok(request.form.get("password") or ""):
        flash("bad", "كلمة المرور غير صحيحة. لم يتغيّر شيء.")
        return redirect(f"/{ADMIN}#script")
    if not SERVER_PREV.is_file():
        flash("bad", "لا يوجد إصدار سابق محفوظ.")
        return redirect(f"/{ADMIN}#script")
    with _server_update_lock:
        try:
            temporary = SERVER_FILE.with_name(SERVER_FILE.name + ".new")
            shutil.copy2(SERVER_PREV, temporary)
            shutil.copy2(SERVER_FILE, SERVER_PREV)
            os.replace(temporary, SERVER_FILE)
        except OSError as exc:
            flash("bad", f"تعذّر الرجوع ({exc.strerror or exc}). لم يتغيّر شيء.")
            return redirect(f"/{ADMIN}#script")
    new = server_version(SERVER_FILE).get("sha", "")
    restart_server_soon(f"رجعت لوحة التحكم للإصدار السابق ({new}): يُعاد تشغيل الخادم…")
    return render_page(SERVER_UPDATED_PAGE, title="تم الرجوع للإصدار السابق", sha=new, back=f"/{ADMIN}#script",
                                  text="وُضع الإصدار السابق مكان الحالي (والحالي محفوظ كإصدار سابق)، ويُعاد تشغيل الخادم الآن.")


@app.post(f"/{ADMIN}/logout")
def logout():
    session.clear()
    response = redirect(f"/{ADMIN}")
    response.delete_cookie(OWNER_COOKIE, path=f"/{ADMIN}")
    return response


@app.get(f"/{ADMIN}/pulse")
def owner_pulse():
    """For «تطبيق المالك» (every 15 minutes): the failures and the users' messages newer than the ones it knows."""
    if not logged_in():
        return jsonify(ok=False), 401
    try:
        after_f = int(request.args.get("f") or 0)
        after_m = int(request.args.get("m") or 0)
    except ValueError:
        after_f = after_m = 0
    names = {row.get("id"): (row.get("label") or row.get("code") or "") for row in load_codes()}
    failures = load_failures()["items"]
    messages = load_support()["items"]
    new_f = [item for item in failures if int(item.get("id") or 0) > after_f]
    new_m = [item for item in messages if int(item.get("id") or 0) > after_m]
    return jsonify(
        ok=True,
        f_last=max((int(item.get("id") or 0) for item in failures), default=0),
        m_last=max((int(item.get("id") or 0) for item in messages), default=0),
        failures_new=len(new_f), messages_new=len(new_m),
        failures=[{"id": item.get("id"), "who": names.get(item.get("code_id")) or item.get("label") or "مستخدم",
                   "title": str(item.get("title") or "")[:140]} for item in new_f[:5]],
        messages=[{"id": item.get("id"), "who": names.get(item.get("code_id")) or item.get("label") or "مستخدم",
                   "text": str(item.get("text") or "")[:140]} for item in new_m[:5]])


@app.post(f"/{ADMIN}/code/new")
def code_new():
    if not logged_in():
        return redirect(f"/{ADMIN}")
    label = (request.form.get("label") or "").strip()[:40]
    g.new_code = secrets.token_hex(8)
    with LOCK:
        codes = load_codes()
        codes.insert(0, {"id": g.new_code, "code": make_code(), "label": label,
                         "active": True, "created": int(time.time()), "last_seen": 0, "bound_device": ""})
        save_codes(codes)
    return redirect(f"/{ADMIN}")


@app.post(f"/{ADMIN}/code/toggle")
def code_toggle():
    if not logged_in():
        return redirect(f"/{ADMIN}")
    code_id = request.form.get("id")
    with LOCK:
        codes = load_codes()
        for row in codes:
            if row.get("id") == code_id:
                row["active"] = not row.get("active")
        save_codes(codes)
    return redirect(f"/{ADMIN}")


@app.post(f"/{ADMIN}/code/delete")
def code_delete():
    if not logged_in():
        return redirect(f"/{ADMIN}")
    code_id = request.form.get("id")
    with LOCK:
        save_codes([row for row in load_codes() if row.get("id") != code_id])
    ledger_forget(code_id)
    forget_activity(code_id)
    botlog_delete(_botlog_user(code_id) or "-")
    reports = _reports_path(code_id)
    if reports:
        reports.unlink(missing_ok=True)
    return redirect(f"/{ADMIN}")


@app.post(f"/{ADMIN}/code/release")
def code_release():
    """Unbind a code from its phones: each is signed out, and the user signs in again on the phone (or phones) wanted."""
    if not logged_in():
        return redirect(f"/{ADMIN}")
    code_id = request.form.get("id")
    with LOCK:
        codes = load_codes()
        for row in codes:
            if row.get("id") == code_id:
                row["bound_device"] = ""
                row.pop("devices", None)
        save_codes(codes)
    return redirect(f"/{ADMIN}")


@app.post(f"/{ADMIN}/devices")
def devices_save():
    """«الأجهزة»: each user on any number of phones, or on one only (the first)."""
    if not logged_in():
        return redirect(f"/{ADMIN}")
    one = request.form.get("one_device") == "1"
    with LOCK:
        write_private_json(DEVICES_PATH, {"version": 1, "one_device": one})
        if one:                                     # (the other phones are signed out, and stay out if it is undone)
            codes = load_codes()
            if any(row.get("devices") for row in codes):
                for row in codes:
                    row.pop("devices", None)
                save_codes(codes)
    flash("ok", "صار كل مستخدم على جهاز واحد: يبقى أول جوال دخل به، وتخرج أجواله الأخرى."
          if one else "صار كل مستخدم يدخل برمزه أو حسابه من أي عدد من الأجوال، وتعمل كلها معًا.")
    return redirect(f"/{ADMIN}")


@app.post(f"/{ADMIN}/code/rename")
def code_rename():
    """Change the name the owner sees for a code; the code itself and its phone stay as they are."""
    if not logged_in():
        return redirect(f"/{ADMIN}")
    code_id = request.form.get("id")
    label = (request.form.get("label") or "").strip()[:40]
    with LOCK:
        codes = load_codes()
        for row in codes:
            if row.get("id") == code_id:
                row["label"] = label
        save_codes(codes)
    return redirect(f"/{ADMIN}")


@app.post(f"/{ADMIN}/prices")
def prices_save():
    """«أسعار الخدمات»."""
    if not logged_in():
        return redirect(f"/{ADMIN}")
    prices = load_prices()
    for name in SERVICES:
        value = form_dollars(request.form.get(name))
        if not 0 <= value <= 100:
            flash("bad", "اكتب كل سعر رقمًا بالدولار من 0 إلى 100، مثل 0.01 (و0 للخدمة المجانية).")
            return redirect(f"/{ADMIN}")
        prices[name] = round(value, 4)
    welcome = None                                   # (a form without the field leaves it as it is)
    if request.form.get("welcome") is not None:
        welcome = form_dollars(request.form.get("welcome"))
        if not 0 <= welcome <= 100:
            flash("bad", "اكتب رصيد الحساب الجديد رقمًا بالدولار من 0 إلى 100، مثل 1 (و0 لإيقافه).")
            return redirect(f"/{ADMIN}")
    save_prices(prices, None if welcome is None else round(welcome, 2))
    flash("ok", "حُفظت الأسعار. تُحسب بها الخدمات من الآن، وما حُسب قبلها يبقى كما هو. "
                f"رصيد الحساب الجديد: {money(load_welcome())}.")
    return redirect(f"/{ADMIN}")


ANALYTICS_PAGE = r"""<!doctype html>
<html lang="ar" dir="rtl"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1,viewport-fit=cover">
<meta name="robots" content="noindex,nofollow"><meta name="format-detection" content="telephone=no">
<title>التحليلات</title>
<link rel="preconnect" href="https://fonts.googleapis.com"><link rel="preconnect" href="https://fonts.gstatic.com" crossorigin>
<link rel="stylesheet" href="https://fonts.googleapis.com/css2?family=Readex+Pro:wght@300..700&display=swap" media="print" onload="this.media='all'">
<script>try{document.documentElement.dataset.theme=localStorage.getItem('th')||(matchMedia('(prefers-color-scheme:dark)').matches?'dark':'light')}catch(e){}</script>
<style>
/* the panel's tokens, and the charts': four services in the validated order (repost, like, bookmark, comment),
   money in violet, the hour-of-day activity in the panel's teal */
:root{--bg:#eef2f1;--card:#fff;--soft:#f3f6f5;--line:#dce4e2;--ink:#10201f;--mut:#566664;--pri:#0f6b66;--prisoft:#def0ed;
--bad:#b42318;--pop:0 18px 48px rgba(12,32,30,.22);--grid:#e8eeec;--axis:#c3cfcc;--up:#006c10;--down:#b42318;
--c-repost:#257de0;--c-like:#f47230;--c-bookmark:#00b894;--c-comment:#f2a600;--c-money:#6a4ce2;--c-act:#0f6b66;
--track:rgba(106,76,226,.14);color-scheme:light}
[data-theme=dark]{--bg:#0a1211;--card:#111b1a;--soft:#182423;--line:#243432;--ink:#e3eeec;--mut:#8c9e9b;--pri:#56c8bf;--prisoft:#12322f;
--bad:#f6817a;--pop:0 18px 48px rgba(0,0,0,.55);--grid:#1c2a28;--axis:#334643;--up:#53c556;--down:#f6817a;
--c-repost:#338ced;--c-like:#e76624;--c-bookmark:#00a888;--c-comment:#d28e05;--c-money:#9887ef;--c-act:#56c8bf;
--track:rgba(152,135,239,.2);color-scheme:dark}
*{box-sizing:border-box}[hidden]{display:none!important}
html{-webkit-text-size-adjust:100%}
body{margin:0;background:var(--bg);color:var(--ink);font:400 15px/1.6 "Readex Pro","IBM Plex Sans Arabic","Segoe UI",system-ui,-apple-system,"Noto Sans Arabic",Tahoma,sans-serif;-webkit-tap-highlight-color:transparent}
button,select{font:inherit;color:inherit}
h1,h2,p{margin:0}
:focus-visible{outline:2px solid var(--pri);outline-offset:2px}
.wrap{max-width:1120px;margin:0 auto;padding-inline:16px}
.bar{position:sticky;top:0;z-index:5;background:var(--card);border-bottom:1px solid var(--line)}
.barin{display:flex;align-items:center;gap:10px;min-height:56px}
.back{display:inline-flex;align-items:center;gap:6px;height:38px;padding:0 10px 0 12px;border:1px solid var(--line);border-radius:10px;color:var(--ink);text-decoration:none;font-size:14px;font-weight:500;flex:none}
.back svg,.rf svg{width:18px;height:18px;fill:none;stroke:currentColor;stroke-width:1.9;stroke-linecap:round;stroke-linejoin:round}
.bar h1{font-size:17px;font-weight:600;white-space:nowrap}
.upd{margin-inline-start:auto;font-size:12px;color:var(--mut);white-space:nowrap}
.rf{display:grid;place-items:center;width:38px;height:38px;border:1px solid var(--line);border-radius:10px;background:none;cursor:pointer;flex:none}
main{padding-bottom:44px;transition:opacity .2s}
.busy main{opacity:.55}
.filters{display:flex;flex-wrap:wrap;gap:8px;align-items:center;margin-top:14px}
.seg{display:flex;gap:2px;padding:4px;border-radius:12px;background:var(--card);border:1px solid var(--line);overflow-x:auto;max-width:100%;scrollbar-width:none}
.seg::-webkit-scrollbar{display:none}
.seg button{flex:none;height:34px;padding:0 11px;border:0;border-radius:9px;background:none;color:var(--mut);font-size:13.5px;font-weight:600;cursor:pointer;white-space:nowrap}
.seg button[aria-checked=true]{background:var(--prisoft);color:var(--pri)}
.who{flex:1 1 200px;min-width:0}
.who select{width:100%;height:44px;padding:0 12px;border:1px solid var(--line);border-radius:12px;background:var(--card);font-size:14px}
.sr{position:absolute;width:1px;height:1px;overflow:hidden;clip:rect(0 0 0 0);white-space:nowrap}
.scope{margin-top:10px;font-size:12.5px;color:var(--mut)}
.note{margin-top:12px;padding:12px 14px;border-radius:12px;background:var(--card);border:1px solid var(--line);font-size:13.5px}
.note button{margin-inline-start:8px;height:32px;padding:0 12px;border:1px solid var(--line);border-radius:9px;background:var(--soft);cursor:pointer}
.kpis{display:grid;gap:10px;margin-top:12px}
.hero{background:var(--card);border:1px solid var(--line);border-radius:16px;padding:16px 18px;display:flex;flex-direction:column;justify-content:center;min-width:0}
.hero .lbl,.tile .lbl{font-size:13px;color:var(--mut)}
.hero .val{display:block;font-size:48px;font-weight:600;line-height:1.12;letter-spacing:-.5px;margin-top:4px;overflow-wrap:anywhere}
.delta{display:inline-flex;align-items:center;gap:4px;font-size:12.5px;font-weight:600;margin-top:4px}
.delta.up{color:var(--up)}.delta.down{color:var(--down)}.delta.flat{color:var(--mut);font-weight:500}
.tiles{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:10px}
.tile{background:var(--card);border:1px solid var(--line);border-radius:14px;padding:11px 13px;min-width:0}
.tile .lbl{display:flex;align-items:center;gap:6px;font-size:12.5px}
.tile .lbl i{width:10px;height:10px;border-radius:3px;background:var(--c);flex:none}
.tile .val{display:block;font-size:22px;font-weight:600;line-height:1.3;margin-top:2px;overflow-wrap:anywhere}
.tile .delta{display:flex}
.card{background:var(--card);border:1px solid var(--line);border-radius:16px;padding:16px;margin-top:12px;min-width:0}
#c-user .facts{margin-top:6px}#c-user .tv{margin-top:8px}
.card h2{font-size:16px;font-weight:600}
.sub{font-size:12.5px;color:var(--mut);margin-top:2px}
.plot{position:relative;margin-top:12px;direction:ltr;min-height:100px}
.plot svg{display:block;width:100%;overflow:visible;touch-action:pan-y}
.plot svg:focus-visible{outline:2px solid var(--pri);outline-offset:4px;border-radius:6px}
.empty{padding:38px 8px;text-align:center;color:var(--mut);font-size:13px;direction:rtl}
.lg{display:flex;flex-wrap:wrap;gap:6px;margin-top:12px}
.lg button{display:inline-flex;align-items:center;gap:7px;min-height:34px;padding:0 11px;border:1px solid var(--line);border-radius:99px;background:var(--card);font-size:12.5px;cursor:pointer}
.lg button[aria-pressed=false]{opacity:.45}
.lg i,.split i,.uc i{width:10px;height:10px;border-radius:3px;background:var(--c);flex:none;display:inline-block}
.lg b{font-weight:600;font-variant-numeric:tabular-nums}
.tv{margin-top:10px}.tv summary{cursor:pointer;font-size:13px;color:var(--mut);min-height:32px;display:flex;align-items:center}
.tw{overflow:auto;max-height:320px;margin-top:6px;border:1px solid var(--line);border-radius:10px}
table{border-collapse:collapse;width:100%;font-size:12.5px}
th,td{padding:7px 10px;border-bottom:1px solid var(--line);text-align:start;white-space:nowrap}
tr:last-child td{border-bottom:0}
th{position:sticky;top:0;background:var(--soft);font-weight:600;color:var(--mut)}
td.n,th.n{font-variant-numeric:tabular-nums;text-align:end}
.g2{display:grid;gap:12px;margin-top:12px}.g2>.card{margin-top:0}
.split{list-style:none;margin:14px 0 0;padding:0;display:grid;gap:13px}
.split li{display:grid;grid-template-columns:1fr auto;gap:5px 10px;align-items:center}
.split .nm{display:flex;align-items:center;gap:7px;font-size:13.5px}
.split .v{font-size:13px;font-variant-numeric:tabular-nums}.split .v span{color:var(--mut)}
.split .b{grid-column:1/-1;height:10px}
.split .b i{display:block;height:100%;width:var(--w);min-width:2px;border-radius:4px 0 0 4px;background:var(--c)}
.ulist{list-style:none;margin:10px 0 0;padding:0;display:grid;gap:2px}
.urow{display:grid;grid-template-columns:minmax(0,1fr) auto;gap:3px 10px;width:100%;padding:10px;border:0;border-radius:12px;background:none;text-align:start;cursor:pointer}
.urow:hover{background:var(--soft)}
.urow.dim{cursor:default;opacity:.8}.urow.dim:hover{background:none}
.un{font-weight:600;font-size:14px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.us{font-weight:600;font-size:14px;font-variant-numeric:tabular-nums;white-space:nowrap}.us small{font-weight:400;color:var(--mut)}
.ub{grid-column:1/-1;height:6px;border-radius:99px;background:var(--track);overflow:hidden}
.ub i{display:block;height:100%;border-radius:99px;background:var(--c-money)}
.uc{grid-column:1/-1;display:flex;flex-wrap:wrap;gap:2px 12px;font-size:12px;color:var(--mut)}
.uc span{display:inline-flex;align-items:center;gap:5px}.uc i{width:8px;height:8px;border-radius:2px}
.more{margin-top:8px;width:100%;height:40px;border:1px solid var(--line);border-radius:12px;background:none;cursor:pointer;font-size:13.5px}
.uhead{display:flex;align-items:center;gap:8px;flex-wrap:wrap}
.chip{display:inline-block;padding:1px 9px;border-radius:99px;background:var(--soft);border:1px solid var(--line);font-size:12px;color:var(--mut)}
.chip.pp{background:var(--prisoft);color:var(--pri);border-color:transparent}
.allb{margin-inline-start:auto;height:34px;padding:0 12px;border:1px solid var(--line);border-radius:10px;background:none;font-size:13px;cursor:pointer}
.facts{display:flex;flex-wrap:wrap;gap:4px 14px;margin-top:8px;font-size:12.5px;color:var(--mut)}.facts b{color:var(--ink);font-weight:600}
.foot{margin-top:14px;font-size:12px;color:var(--mut);line-height:1.75}
.tip{position:fixed;z-index:20;pointer-events:none;min-width:150px;max-width:270px;padding:9px 12px;border:1px solid var(--line);border-radius:12px;background:var(--card);box-shadow:var(--pop);font-size:12.5px}
.tip .t{color:var(--mut);margin-bottom:3px}
.tip .r{display:flex;align-items:center;gap:8px;margin-top:3px}
.tip .r i{width:14px;height:3px;border-radius:2px;background:var(--c);flex:none}
.tip .r b{font-variant-numeric:tabular-nums;font-weight:600}.tip .r span{color:var(--mut)}
.tip .r.sum{border-top:1px solid var(--line);margin-top:6px;padding-top:6px}
@media(max-width:480px){th,td{padding:7px 6px}table{font-size:12px}}
@media(min-width:760px){.kpis{grid-template-columns:minmax(0,1fr) minmax(0,2fr)}.tiles{grid-template-columns:repeat(4,minmax(0,1fr))}.hero .val{font-size:52px}}
@media(min-width:900px){.g2{grid-template-columns:1fr 1fr}}
@media(prefers-reduced-motion:reduce){*{transition:none!important}}
</style></head>
<body data-admin="{{admin}}">
<header class="bar"><div class="wrap barin">
<a class="back" href="/{{admin}}"><svg viewBox="0 0 24 24" aria-hidden="true"><path d="m9 6 6 6-6 6"/></svg><span>اللوحة</span></a>
<h1>التحليلات</h1>
<span class="upd" id="upd" aria-live="polite"></span>
<button type="button" class="rf" id="rf" aria-label="تحديث الأرقام"><svg viewBox="0 0 24 24" aria-hidden="true"><path d="M21 12a9 9 0 1 1-2.64-6.36M21 4v5h-5"/></svg></button>
</div></header>
<main class="wrap">
<section class="filters" aria-label="المدة والمستخدم">
<div class="seg" id="seg" role="radiogroup" aria-label="المدة">
<button type="button" role="radio" data-r="today" aria-checked="false">اليوم</button>
<button type="button" role="radio" data-r="7d" aria-checked="false">7 أيام</button>
<button type="button" role="radio" data-r="30d" aria-checked="true">30 يومًا</button>
<button type="button" role="radio" data-r="90d" aria-checked="false">3 أشهر</button>
<button type="button" role="radio" data-r="365d" aria-checked="false">سنة</button>
<button type="button" role="radio" data-r="all" aria-checked="false">الكل</button>
</div>
<label class="who"><span class="sr">المستخدم</span><select id="user"><option value="">كل المستخدمين</option>{% for u in users %}<option value="{{u.id}}">{{u.name}}</option>{% endfor %}</select></label>
</section>
<p class="scope" id="scope"></p>
<div class="note" id="err" role="alert" hidden><span>تعذّر جلب الأرقام.</span><button type="button" id="retry">أعد المحاولة</button></div>
<section class="card" id="c-user" hidden aria-labelledby="u-name"></section>
<section class="kpis" id="kpis" aria-label="الأرقام الرئيسية"><div class="hero"><span class="lbl">الدخل</span><b class="val">…</b></div></section>
<section class="card" aria-labelledby="h-income"><h2 id="h-income">الدخل</h2><p class="sub" id="s-income"></p>
<div class="plot" id="p-income"><p class="empty">جارٍ التحميل…</p></div>
<details class="tv"><summary>عرض كجدول</summary><div class="tw"><table id="t-income"></table></div></details></section>
<section class="card" aria-labelledby="h-services"><h2 id="h-services">الخدمات المنفّذة</h2><p class="sub" id="s-services"></p>
<div class="lg" id="lg-services" aria-label="الخدمات (اضغط لإخفاء خدمة أو إظهارها)"></div>
<div class="plot" id="p-services"><p class="empty">جارٍ التحميل…</p></div>
<details class="tv"><summary>عرض كجدول</summary><div class="tw"><table id="t-services"></table></div></details></section>
<div class="g2">
<section class="card" aria-labelledby="h-split"><h2 id="h-split">الدخل حسب الخدمة</h2><p class="sub">من أين جاء دخل هذه المدة.</p><ul class="split" id="split"></ul></section>
<section class="card" aria-labelledby="h-hours"><h2 id="h-hours">أوقات النشاط</h2><p class="sub" id="s-hours"></p>
<div class="plot" id="p-hours"><p class="empty">جارٍ التحميل…</p></div>
<details class="tv"><summary>عرض كجدول</summary><div class="tw"><table id="t-hours"></table></div></details></section>
</div>
<section class="card" id="c-users" aria-labelledby="h-users"><h2 id="h-users">المستخدمون</h2><p class="sub" id="s-users"></p><ol class="ulist" id="ulist"></ol>
<button type="button" class="more" id="umore" hidden></button></section>
<p class="foot" id="foot"></p>
</main>
<div class="tip" id="tip" hidden></div>
<script>{% raw %}
(function(){
'use strict';
var D=document,B=D.body,ADMIN=B.dataset.admin,NS='http://www.w3.org/2000/svg';
var SV=[{k:'repost',n:'الرتويت',c:'var(--c-repost)'},{k:'like',n:'الإعجاب',c:'var(--c-like)'},
{k:'bookmark',n:'المرجعية',c:'var(--c-bookmark)'},{k:'comment',n:'التعليقات',c:'var(--c-comment)'}];
var ONE={repost:'رتويت',like:'إعجاب',bookmark:'مرجعية',comment:'تعليق'};
var MONTHS=['يناير','فبراير','مارس','أبريل','مايو','يونيو','يوليو','أغسطس','سبتمبر','أكتوبر','نوفمبر','ديسمبر'];
var WD=['الأحد','الإثنين','الثلاثاء','الأربعاء','الخميس','الجمعة','السبت'];
var RANGE={today:'اليوم','7d':'آخر 7 أيام','30d':'آخر 30 يومًا','90d':'آخر 3 أشهر (13 أسبوعًا)','365d':'آخر 12 شهرًا',all:'منذ البداية'};
var PREV={today:'بأمس حتى الساعة نفسها','7d':'بالأيام السبعة قبلها','30d':'بالثلاثين يومًا قبلها','90d':'بالأسابيع الـ13 قبلها','365d':'بالاثني عشر شهرًا قبلها'};
var UNIT={hour:'لكل ساعة',day:'لكل يوم',week:'لكل أسبوع',month:'لكل شهر'};
var st={range:'30d',user:'',data:null,off:{},all:false,seq:0};
var tip=D.getElementById('tip'),$=function(id){return D.getElementById(id)};

function el(tag,cls,text){var e=D.createElement(tag);if(cls)e.className=cls;if(text!=null)e.textContent=text;return e}
function sv(tag,attrs){var e=D.createElementNS(NS,tag);for(var k in attrs)e.setAttribute(k,attrs[k]);return e}
function num(v){return Math.round(Number(v)||0).toLocaleString('en-US')}
function one(v){return (Math.round(v*10)/10).toString()}
function compact(v){var a=Math.abs(v);return a>=1e6?one(v/1e6)+'M':a>=1e4?one(v/1e3)+'K':num(v)}
function usd(v){v=Number(v)||0;var a=Math.abs(v),s=v<0?'−':'';if(a===0)return '$0';
if(a<0.01)return s+'$'+a.toFixed(4).replace(/0+$/,'');
return s+'$'+a.toLocaleString('en-US',{minimumFractionDigits:a>=1e5?0:2,maximumFractionDigits:a>=1e5?0:2})}
function tick(v,step,money){if(!money)return compact(v);var a=Math.abs(v);if(a>=1e4)return '$'+one(v/1e3)+'K';
var d=0,f;while(d<6&&Math.abs(Math.round(f=step*Math.pow(10,d))-f)>1e-9*Math.pow(10,d))d++;   /* (the step's own decimals: 0.25 → $0.25) */
return '$'+v.toFixed(d?Math.max(2,d):0)}
function share(part,whole){var p=whole>0?part/whole*100:0;return p>0&&p<0.5?'<1%':Math.round(p)+'%'}
function day(t){return new Date(t*1000+43200000)}   /* (midday of a day bucket: its date, whatever the clock change) */
function h12(h,m){return '\u2067'+(h%12||12)+(m||'')+'\u00a0'+(h%24<12?'ص':'م')+'\u2069'}
function t12(d){return h12(d.getHours(),':'+(d.getMinutes()<10?'0':'')+d.getMinutes())}
function shortLabel(kind,t){var d=new Date(t*1000);if(kind==='hour')return h12(d.getHours());d=day(t);
if(kind==='month')return MONTHS[d.getMonth()];return d.getDate()+'/'+(d.getMonth()+1)}
function longLabel(kind,i,e){var a=new Date(e[i]*1000);
if(kind==='hour')return 'الساعة '+h12(a.getHours())+' – '+h12(a.getHours()+1);a=day(e[i]);
if(kind==='day')return WD[a.getDay()]+' '+a.getDate()+'/'+(a.getMonth()+1)+'/'+a.getFullYear();
if(kind==='week'){var b=new Date(e[i+1]*1000-43200000);return a.getDate()+'/'+(a.getMonth()+1)+' – '+b.getDate()+'/'+(b.getMonth()+1)}
return MONTHS[a.getMonth()]+' '+a.getFullYear()}
function dateText(t){var d=new Date(t*1000);return d.getDate()+'/'+(d.getMonth()+1)+'/'+d.getFullYear()}
function ago(t){if(!t)return 'لم ينفّذ بعد';var s=Date.now()/1000-t;if(s<90)return 'الآن';if(s<3600)return 'قبل '+Math.round(s/60)+' دقيقة';
if(s<86400)return 'قبل '+Math.round(s/3600)+' ساعة';var d=Math.round(s/86400);return d===1?'أمس':'قبل '+d+' يوم'}
function nice(max){var p=Math.pow(10,Math.floor(Math.log10(max/5))),c=[1,2,2.5,5,10];for(var i=0;i<c.length;i++){if(max/(c[i]*p)<=5)return c[i]*p}return 10*p}   /* (at most five steps up to the top) */

/* ---- the tooltip: values first, the series second, a short line of its color as the key ---- */
function showTip(x,y,title,rows,sum){tip.replaceChildren(el('div','t',title));
rows.forEach(function(r){var row=el('div','r'),k=el('i');k.style.setProperty('--c',r.c);row.append(k,el('b',null,r.v),el('span',null,r.n));tip.append(row)});
if(sum){var s=el('div','r sum');s.append(el('b',null,sum.v),el('span',null,sum.n));tip.append(s)}
tip.hidden=false;var tw=tip.offsetWidth,th=tip.offsetHeight,left=Math.max(8,Math.min(innerWidth-tw-8,x-tw/2)),top=y-th-14;
if(top<64)top=y+18;tip.style.left=left+'px';tip.style.top=top+'px'}
function hideTip(){tip.hidden=true}

/* ---- columns: thin, rounded data end, square at the baseline, a 2px surface gap between stacked parts; one
   hit area per column (the column's whole height), arrows on the keyboard ---- */
function bar(x,y,w,yb,r){r=Math.max(0,Math.min(r,w/2,yb-y));
return 'M'+x+' '+yb+'V'+(y+r)+'a'+r+' '+r+' 0 0 1 '+r+' '+(-r)+'H'+(x+w-r)+'a'+r+' '+r+' 0 0 1 '+r+' '+r+'V'+yb+'Z'}
function columns(box,o){box.replaceChildren();var n=o.labels.length,vis=o.series.filter(function(s){return !s.off}),tot=[],i,max=0;
for(i=0;i<n;i++){var t=0;vis.forEach(function(s){t+=s.v[i]||0});tot.push(t);if(t>max)max=t}
if(!(max>0)){box.append(el('p','empty',o.empty||'لا يوجد شيء في هذه المدة.'));return}
var step=o.money?nice(max):Math.max(1,Math.ceil(nice(max))),top=Math.ceil(max/step-1e-9)*step,g,widest=0;for(g=0;g<=top+step/1e6;g+=step)widest=Math.max(widest,tick(g,step,o.money).length);
var W=Math.max(280,box.clientWidth),H=o.h||236,L=widest*7+12,R=6,T=22,BM=26,ph=H-T-BM,pw=W-L-R,slot=pw/n,bw=Math.max(2,Math.min(24,slot*0.62));
var X=function(k){return L+slot*(k+0.5)},Y=function(v){return T+ph*(1-v/top)};
var svg=sv('svg',{viewBox:'0 0 '+W+' '+H,height:H,role:'img',tabindex:'0','aria-label':o.title+'. الأسهم تعرض قيمة كل عمود.'});
for(g=0;g<=top+step/1e6;g+=step){svg.append(sv('line',{x1:L,x2:W-R,y1:Y(g),y2:Y(g),stroke:g?'var(--grid)':'var(--axis)','stroke-width':1,'shape-rendering':'crispEdges'}));
var tx=sv('text',{x:L-8,y:Y(g)+4,'text-anchor':'end','font-size':11,fill:'var(--mut)',style:'font-variant-numeric:tabular-nums'});tx.textContent=tick(g,step,o.money);svg.append(tx)}
var band=sv('rect',{x:0,y:T-6,width:slot,height:ph+6,rx:6,fill:'var(--soft)',visibility:'hidden'});svg.append(band);
for(i=0;i<n;i++){var base=T+ph,parts=vis.filter(function(s){return (s.v[i]||0)>0}),cum=0;
parts.forEach(function(s,j){var h=(s.v[i]/top)*ph,yb=base-cum-(j?2:0),yt=base-cum-h;cum+=h;if(yb-yt<0.6)return;
svg.append(sv('path',{d:bar(X(i)-bw/2,yt,bw,yb,j===parts.length-1?4:0),fill:s.c}))})}
var lw=o.kind==='month'?46:o.kind==='hour'?34:30,every=Math.max(1,Math.ceil((lw+8)/slot));
for(i=0;i<n;i++){if((o.anchor==='start'?i:n-1-i)%every)continue;var lx=sv('text',{x:X(i),y:H-8,'text-anchor':'middle','font-size':11,fill:'var(--mut)'});lx.textContent=o.labels[i];svg.append(lx)}
if(o.mark!=null&&tot[o.mark]>0){var tw=(o.markText||'').length*6.8,ax=X(o.mark),an='middle';
if(ax+tw/2>W-2){ax=W-2;an='end'}else if(ax-tw/2<L){ax=L;an='start'}
var mx=sv('text',{x:ax,y:Y(tot[o.mark])-7,'text-anchor':an,'font-size':11.5,'font-weight':600,fill:'var(--ink)'});mx.textContent=o.markText||'';svg.append(mx)}
var hit=sv('rect',{x:L,y:0,width:pw,height:H,fill:'transparent'});svg.append(hit);box.append(svg);
var cur=-1;function show(k,cx,cy){cur=k;band.setAttribute('x',L+slot*k);band.setAttribute('visibility','visible');
var r=svg.getBoundingClientRect(),sx=r.width/W,rows=vis.slice().reverse().map(function(s){return {c:s.c,v:o.money?usd(s.v[k]||0):num(s.v[k]||0),n:s.n}});
showTip(cx!=null?cx:r.left+X(k)*sx,cy!=null?cy:r.top+Y(tot[k])*sx,o.tipTitle(k),rows,vis.length>1?{v:num(tot[k]),n:'المجموع'}:null)}
function at(ev){var r=svg.getBoundingClientRect(),x=(ev.clientX-r.left)*W/r.width;return Math.max(0,Math.min(n-1,Math.floor((x-L)/slot)))}
hit.addEventListener('pointermove',function(ev){show(at(ev),ev.clientX,ev.clientY)});
hit.addEventListener('pointerdown',function(ev){show(at(ev),ev.clientX,ev.clientY)});
hit.addEventListener('pointerleave',function(ev){if(ev.pointerType==='mouse'){band.setAttribute('visibility','hidden');hideTip()}});
svg.addEventListener('focus',function(){show(cur<0?n-1:cur)});svg.addEventListener('blur',function(){band.setAttribute('visibility','hidden');hideTip()});
svg.addEventListener('keydown',function(ev){var k=ev.key==='ArrowRight'?1:ev.key==='ArrowLeft'?-1:0;if(ev.key==='Home'){show(0);ev.preventDefault()}
else if(ev.key==='End'){show(n-1);ev.preventDefault()}else if(k){show(Math.max(0,Math.min(n-1,(cur<0?n-1:cur)+k)));ev.preventDefault()}
else if(ev.key==='Escape'){band.setAttribute('visibility','hidden');hideTip()}})}

/* ---- the same numbers as a table ---- */
function table(t,head,rows){t.replaceChildren();var tr=el('tr');head.forEach(function(h,i){tr.append(el('th',i?'n':null,h))});var th=el('thead');th.append(tr);
var tb=el('tbody');rows.forEach(function(r){var row=el('tr');r.forEach(function(c,i){row.append(el('td',i?'n':null,c))});tb.append(row)});t.append(th,tb)}

function delta(cur,prev){var s=el('span','delta flat');if(prev==null){s.hidden=true;return s}
if(!prev){s.textContent=cur>0?'جديد في هذه المدة':'—';return s}
var p=(cur-prev)/prev*100,r=Math.round(Math.abs(p));if(!r){s.textContent='كما قبلها';return s}
s.className='delta '+(p>0?'up':'down');s.textContent=(p>0?'▲ ':'▼ ')+r+'%';s.title=(p>0?'زيادة ':'نقص ')+r+'% عن الفترة السابقة';return s}

function kpis(){var d=st.data,t=d.totals,b=d.before,u=d.user,box=$('kpis');box.replaceChildren();
var hero=el('div','hero');hero.append(el('span','lbl',u?'دخله في هذه المدة':'الدخل في هذه المدة'),el('b','val',usd(t.spent)),delta(t.spent,b&&b.spent));
var list=[];
if(u){list.push({n:'الشحن',v:usd(t.topup),d:delta(t.topup,b&&b.topup)});
list.push(u.pay==='prepaid'?{n:'الرصيد الآن',v:usd(u.balance)}:{n:'عليه الآن («آجل»)',v:usd(u.cost)});}
else{list.push({n:'المستخدمون النشطون',v:num(t.active)+' من '+num(d.people),d:delta(t.active,b&&b.active)});
list.push({n:'مستخدمون جدد',v:num(t.new),d:delta(t.new,b&&b.new)});
list.push({n:'الشحن',v:usd(t.topup),d:delta(t.topup,b&&b.topup)});
list.push({n:'متوسط دخل المستخدم',t:'الدخل مقسومًا على المستخدمين النشطين',v:usd(t.active?t.spent/t.active:0),d:delta(t.active?t.spent/t.active:0,b?(b.active?b.spent/b.active:0):null)});}
SV.forEach(function(s){list.push({n:s.n,c:s.c,v:num(t[s.k]),d:delta(t[s.k],b&&b[s.k])})});
if(u){list.push({n:'حسابات X',v:num(u.accounts_n)});list.push({n:'آخر تنفيذ',v:ago(u.last)})}
var tiles=el('div','tiles');list.forEach(function(x){var tile=el('div','tile'),lb=el('span','lbl');if(x.c){var sw=el('i');sw.style.setProperty('--c',x.c);lb.append(sw)}
lb.append(D.createTextNode(x.n));if(x.t)tile.title=x.t;tile.append(lb,el('b','val',x.v));if(x.d)tile.append(x.d);tiles.append(tile)});box.append(hero,tiles)}

function labels(){var d=st.data;return d.edges.slice(0,-1).map(function(t){return shortLabel(d.kind,t)})}
function income(){var d=st.data,v=d.series.spent,peak=-1;v.forEach(function(x,i){if(x>0&&(peak<0||x>v[peak]))peak=i});
$('s-income').textContent='ما صرفه '+(d.user?'هذا المستخدم':'المستخدمون')+' على الخدمات المدفوعة («مسبق» و«آجل»)، '+UNIT[d.kind]+'. الأعلى مكتوب فوق عموده.';
columns($('p-income'),{kind:d.kind,labels:labels(),money:true,series:[{k:'spent',n:'الدخل',c:'var(--c-money)',v:v}],mark:peak<0?null:peak,
markText:peak<0?'':usd(v[peak]),title:'الدخل '+UNIT[d.kind],empty:'لا دخل في هذه المدة.',tipTitle:function(i){return longLabel(d.kind,i,d.edges)}});
table($('t-income'),['الفترة','الدخل','الشحن'],v.map(function(x,i){return [longLabel(d.kind,i,d.edges),usd(x),usd(d.series.topup[i])]}).reverse())}

function services(){var d=st.data,lg=$('lg-services');lg.replaceChildren();
var series=SV.map(function(s){return {k:s.k,n:s.n,c:s.c,v:d.series[s.k],off:!!st.off[s.k]}});
series.forEach(function(s){var b=el('button');b.type='button';b.setAttribute('aria-pressed',String(!s.off));var k=el('i');k.style.setProperty('--c',s.c);
b.append(k,el('span',null,s.n),el('b',null,num(d.totals[s.k])));b.onclick=function(){var on=series.filter(function(x){return !x.off}).length;
if(!s.off&&on===1)return;st.off[s.k]=!st.off[s.k];services()};lg.append(b)});
$('s-services').textContent='ما نفّذته تطبيقات '+(d.user?'هذا المستخدم':'المستخدمين')+' (كما في أرقام اللوحة)، '+UNIT[d.kind]+'.';
columns($('p-services'),{kind:d.kind,labels:labels(),series:series,title:'الخدمات المنفّذة '+UNIT[d.kind],empty:'لا خدمات منفّذة في هذه المدة.',
tipTitle:function(i){return longLabel(d.kind,i,d.edges)}});
table($('t-services'),['الفترة'].concat(SV.map(function(s){return s.n}),['المجموع']),d.series.repost.map(function(x,i){var row=[longLabel(d.kind,i,d.edges)],sum=0;
SV.forEach(function(s){row.push(num(d.series[s.k][i]));sum+=d.series[s.k][i]});row.push(num(sum));return row}).reverse())}

function split(){var d=st.data,box=$('split'),total=0,list=SV.map(function(s){total+=d.spent_by[s.k];return {s:s,v:d.spent_by[s.k]}});box.replaceChildren();
list.sort(function(a,b){return b.v-a.v});var max=list[0].v;
if(!(total>0)){box.append(el('li','empty','لا دخل في هذه المدة.'));return}
list.forEach(function(x){var li=el('li'),nm=el('span','nm'),k=el('i');k.style.setProperty('--c',x.s.c);nm.append(k,D.createTextNode(x.s.n));
var v=el('span','v');v.append(D.createTextNode(usd(x.v)+' '),el('span',null,'· '+share(x.v,total)));
var b=el('span','b'),f=el('i');f.style.setProperty('--c',x.s.c);f.style.setProperty('--w',(x.v/max*100)+'%');if(!(x.v>0))f.style.display='none';b.append(f);
li.append(nm,v,b);box.append(li)})}

function hours(){var d=st.data,v=d.hours,peak=-1,sum=0;v.forEach(function(x,i){sum+=x;if(x>0&&(peak<0||x>v[peak]))peak=i});
$('s-hours').textContent='مجموع الخدمات في كل ساعة من اليوم خلال هذه المدة، بتوقيت جهازك.'+(peak<0?'':' أكثر ساعة نشاطًا: '+h12(peak)+'.');
columns($('p-hours'),{kind:'hour',h:200,anchor:'start',labels:v.map(function(x,i){return h12(i)}),series:[{k:'act',n:'خدمة',c:'var(--c-act)',v:v}],mark:peak<0?null:peak,
markText:peak<0?'':num(v[peak]),title:'أوقات النشاط',empty:'لا نشاط في هذه المدة.',tipTitle:function(i){return 'الساعة '+h12(i)+' – '+h12(i+1)}});
table($('t-hours'),['الساعة','الخدمات'],v.map(function(x,i){return [h12(i),num(x)]}))}

function counts(u){var c=el('span','uc');SV.forEach(function(s){if(!u[s.k])return;var x=el('span'),k=el('i');k.style.setProperty('--c',s.c);
x.append(k,D.createTextNode(num(u[s.k])+' '+ONE[s.k]));c.append(x)});return c}
function users(){var d=st.data,card=$('c-users'),list=$('ulist'),more=$('umore');card.hidden=!!d.user;if(d.user)return;list.replaceChildren();
var total=d.totals.spent,shown=st.all?d.users:d.users.slice(0,12);
$('s-users').textContent=d.users.length?'من نفّذ أو صرف في هذه المدة ('+num(d.users.length)+')، الأكثر دخلًا أولًا. اضغط على مستخدم لترى تحليلاته.':'';
if(!d.users.length&&!d.other&&!d.gone){list.append(el('li','empty','لا نشاط للمستخدمين في هذه المدة.'))}
shown.forEach(function(u){var li=el('li'),b=el('button','urow');b.type='button';var s=el('b','us',usd(u.spent));
if(total>0&&u.spent>0)s.append(el('small',null,' · '+share(u.spent,total)));
var meter=el('span','ub'),f=el('i');f.style.width=(total>0?u.spent/total*100:0)+'%';meter.append(f);
b.append(el('span','un',u.name||'بدون اسم'),s,meter,counts(u));b.setAttribute('aria-label',(u.name||'بدون اسم')+'، '+usd(u.spent)+'. اعرض تحليلاته');
b.onclick=function(){pick(u.id)};li.append(b);list.append(li)});
[[d.other,'غير موزّع','خدمات من قبل بدء التحليلات لا يُعرف مستخدمها (المجانية، وما قبل الأسعار)'],[d.gone,'مستخدمون محذوفون',d.gone?num(d.gone.n)+' مستخدم حُذف بعد ما نفّذه':'']].forEach(function(x){
if(!x[0])return;var li=el('li'),r=el('div','urow dim');r.append(el('span','un',x[1]),el('b','us',usd(x[0].spent)),counts(x[0]),el('span','uc',x[2]));li.append(r);list.append(li)});
more.hidden=d.users.length<=12;more.textContent=st.all?'عرض أقل':'عرض الكل ('+num(d.users.length)+')';}

function userCard(){var d=st.data,u=d.user,card=$('c-user');card.hidden=!u;if(!u)return;card.replaceChildren();
var head=el('div','uhead'),h=el('h2',null,u.name||'بدون اسم');h.id='u-name';head.append(h,el('span','chip'+(u.pay==='prepaid'?' pp':''),u.pay==='prepaid'?'مسبق':'آجل'));
var all=el('button','allb','كل المستخدمين');all.type='button';all.onclick=function(){pick('')};head.append(all);card.append(head);
var f=el('p','facts');function fact(a,b){var x=el('span');x.append(D.createTextNode(a+' '),el('b',null,b));f.append(x)}
if(u.created)fact('منذ',dateText(u.created));fact('آخر تنفيذ',ago(u.last));
if(u.free&&u.free.length)fact('مجاني له',u.free.map(function(k){return ONE[k]}).join('، '));
var own=Object.keys(u.own||{});if(own.length)fact('سعر خاص',own.map(function(k){return ONE[k]+' '+usd(u.own[k])}).join('، '));card.append(f);
if(u.accounts.length){var det=el('details','tv');det.open=true;det.append(el('summary',null,'حسابات X ('+num(u.accounts_n)+')، منذ البداية'));var w=el('div','tw'),t=el('table');
table(t,['الحساب'].concat(SV.map(function(s){return s.n})),u.accounts.map(function(a){return [a.name?'@'+a.name:'—'].concat(SV.map(function(s){return num(a[s.k])}))}));
w.append(t);det.append(w);card.append(det)}}

function scope(){var d=st.data,s=(d.user?'«'+(d.user.name||'بدون اسم')+'»':'كل المستخدمين')+' · '+RANGE[d.range];
if(d.before)s+='، والأسهم ▲▼ مقارنةً '+PREV[d.range];$('scope').textContent=s+' · بتوقيت جهازك.';
var f=[];if(d.live_since)f.push('يُسجَّل نشاط كل مستخدم ودخله ساعةً بساعة منذ '+dateText(d.live_since)+(d.first&&d.first<d.live_since?'، وما قبل ذلك من «سجل الرصيد» والرسم البياني السابق':'')+'.');
f.push('«الدخل»: ما صرفه المستخدمون على الخدمات المدفوعة، كما في «إجمالي الدخل». «الشحن»: ما شحنوه من رصيد (Binance، والطلبات المؤكدة، وما تضيفه أنت).');
$('foot').textContent=f.join(' ');var n=new Date(d.now*1000);$('upd').textContent='حُدِّث '+t12(n)}

function render(){if(!st.data)return;hideTip();scope();kpis();userCard();income();services();split();hours();users()}
function charts(){if(!st.data)return;hideTip();income();services();hours()}

function load(){var seq=++st.seq,tz=-new Date().getTimezoneOffset();B.classList.add('busy');$('err').hidden=true;
fetch('/'+ADMIN+'/analytics/data?range='+st.range+'&tz='+tz+(st.user?'&user='+encodeURIComponent(st.user):''),{credentials:'same-origin',cache:'no-store'})
.then(function(r){if(r.status===401||r.status===403){location.href='/'+ADMIN;throw 0}return r.json()})
.then(function(j){if(seq!==st.seq)return;if(!j||!j.ok)throw 1;st.data=j;if(st.user&&!j.user){st.user='';sync()}render()})
.catch(function(e){if(e!==0&&seq===st.seq)$('err').hidden=false}).then(function(){if(seq===st.seq)B.classList.remove('busy')})}
function sync(){$('user').value=st.user;Array.prototype.forEach.call($('seg').children,function(b){b.setAttribute('aria-checked',String(b.dataset.r===st.range))});
var q=new URLSearchParams();if(st.range!=='30d')q.set('range',st.range);if(st.user)q.set('user',st.user);
try{history.replaceState(null,'',location.pathname+(q.toString()?'?'+q.toString():''))}catch(e){}}
function pick(id){st.user=id;st.all=false;sync();scrollTo({top:0,behavior:'smooth'});load()}

(function(){var q=new URLSearchParams(location.search),r=q.get('range');if(r&&RANGE[r])st.range=r;st.user=q.get('user')||'';
if(st.user&&!D.querySelector('#user option[value="'+st.user.replace(/[^0-9A-Za-z_-]/g,'')+'"]'))st.user='';sync()})();
$('seg').addEventListener('click',function(ev){var b=ev.target.closest('button');if(!b||b.dataset.r===st.range)return;st.range=b.dataset.r;st.all=false;sync();load()});
$('seg').addEventListener('keydown',function(ev){var bs=Array.prototype.slice.call($('seg').children),i=bs.findIndex(function(b){return b.dataset.r===st.range}),k=ev.key==='ArrowLeft'?1:ev.key==='ArrowRight'?-1:0;
if(!k)return;ev.preventDefault();var nb=bs[Math.max(0,Math.min(bs.length-1,i+k))];nb.focus();nb.click()});
$('user').addEventListener('change',function(){pick(this.value)});
$('umore').addEventListener('click',function(){st.all=!st.all;users()});
$('rf').addEventListener('click',load);$('retry').addEventListener('click',load);
D.addEventListener('pointerdown',function(ev){if(!ev.target.closest('.plot'))hideTip()});
var rt=0,lastW=innerWidth;addEventListener('resize',function(){if(innerWidth===lastW)return;lastW=innerWidth;clearTimeout(rt);rt=setTimeout(charts,150)});   /* (a phone's bar showing or hiding changes only the height) */
D.addEventListener('visibilitychange',function(){if(!D.hidden&&st.data&&Date.now()/1000-st.data.now>60)load()});
load()})();
{% endraw %}</script>
</body></html>"""


@app.get(f"/{ADMIN}/analytics")
def analytics_page():
    """«التحليلات»: the full page (its numbers come from analytics_data, for the period and user chosen there)."""
    if not logged_in():
        return redirect(f"/{ADMIN}")
    with LOCK:
        codes = load_codes()
    users = sorted(({"id": str(row["id"]), "name": _an_name(row) or "بدون اسم"} for row in codes if row.get("id")),
                   key=lambda item: item["name"].lower())
    return render_page(ANALYTICS_PAGE, admin=ADMIN, users=users)


@app.get(f"/{ADMIN}/analytics/data")
def analytics_data():
    """The analytics page's numbers: range (today, 7d, 30d, 90d, 365d, all), tz (the owner's minutes east of UTC),
    user (one user's, or everyone's)."""
    if not logged_in():
        return jsonify(ok=False), 401
    try:
        tz = int(request.args.get("tz") or 0)
    except ValueError:
        tz = 0
    return jsonify(ok=True, **analytics_query(str(request.args.get("range") or "30d"), tz, str(request.args.get("user") or "")))


GROUPS_PAGE = r"""<!doctype html>
<html lang="ar" dir="rtl"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1,viewport-fit=cover">
<meta name="robots" content="noindex,nofollow"><meta name="format-detection" content="telephone=no">
<title>رسائل القروبات وسجل البوت</title>
<link rel="preconnect" href="https://fonts.googleapis.com"><link rel="preconnect" href="https://fonts.gstatic.com" crossorigin>
<link rel="stylesheet" href="https://fonts.googleapis.com/css2?family=Readex+Pro:wght@300..700&display=swap" media="print" onload="this.media='all'">
<script>try{document.documentElement.dataset.theme=localStorage.getItem('th')||(matchMedia('(prefers-color-scheme:dark)').matches?'dark':'light')}catch(e){}</script>
<style>
/* the panel's tokens */
:root{--bg:#eef2f1;--card:#fff;--soft:#f3f6f5;--line:#dce4e2;--ink:#10201f;--mut:#566664;--pri:#0f6b66;--prih:#0b5651;--prik:#fff;--prisoft:#def0ed;
--bad:#b42318;--badk:#fff;--badsoft:#fdeae7;--warn:#7a4f00;--warnsoft:#fbefd2;--off:#a6b4b1;--pop:0 18px 48px rgba(12,32,30,.22);color-scheme:light}
[data-theme=dark]{--bg:#0a1211;--card:#111b1a;--soft:#182423;--line:#243432;--ink:#e3eeec;--mut:#8c9e9b;--pri:#56c8bf;--prih:#74d6ce;--prik:#05201e;--prisoft:#12322f;
--bad:#f6817a;--badk:#2b0a08;--badsoft:#3a1b19;--warn:#f1c35c;--warnsoft:#33290f;--off:#3b4d4a;--pop:0 18px 48px rgba(0,0,0,.55);color-scheme:dark}
*{box-sizing:border-box}[hidden]{display:none!important}
html{-webkit-text-size-adjust:100%}
body{margin:0;background:var(--bg);color:var(--ink);font:400 15px/1.65 "Readex Pro","IBM Plex Sans Arabic","Segoe UI",system-ui,-apple-system,"Noto Sans Arabic",Tahoma,sans-serif;-webkit-tap-highlight-color:transparent}
button{font:inherit;color:inherit;cursor:pointer;touch-action:manipulation}
h1,h2,h3,p,ul{margin:0}form{margin:0}
:focus-visible{outline:2px solid var(--pri);outline-offset:2px}
svg{fill:none;stroke:currentColor;stroke-width:1.9;stroke-linecap:round;stroke-linejoin:round;flex:none}
.wrap{max-width:760px;margin:0 auto;padding-inline:16px}
.bar{position:sticky;top:0;z-index:5;background:var(--card);border-bottom:1px solid var(--line)}
.barin{display:flex;align-items:center;gap:10px;min-height:56px}
.back{display:inline-flex;align-items:center;gap:6px;height:38px;padding:0 10px 0 12px;border:1px solid var(--line);border-radius:10px;color:var(--ink);text-decoration:none;font-size:14px;font-weight:500;flex:none}
.back svg{width:18px;height:18px}
.bar h1{font-size:17px;font-weight:600;white-space:nowrap}
main{padding-bottom:44px}
.note{display:flex;gap:10px;background:var(--prisoft);color:var(--pri);border-radius:14px;padding:12px 14px;font-size:14px;margin-top:14px}
.card{background:var(--card);border:1px solid var(--line);border-radius:16px;padding:16px;margin-top:14px;min-width:0}
.card h2{font-size:16px;font-weight:600}
.sub{font-size:13px;color:var(--mut);margin-top:4px}
.top{display:flex;align-items:center;justify-content:space-between;gap:12px}
.sw{position:relative;width:52px;height:32px;padding:0;border:0;border-radius:99px;background:var(--off);flex:none;transition:background .2s}
.sw::after{content:"";position:absolute;inset:-7px -5px}
.sw i{position:absolute;top:3px;inset-inline-start:3px;width:26px;height:26px;border-radius:50%;background:#fff;box-shadow:0 1px 3px rgba(0,0,0,.3);transition:inset-inline-start .2s}
.sw.on{background:var(--pri)}.sw.on i{inset-inline-start:23px}
.facts{display:flex;flex-wrap:wrap;gap:4px 14px;margin-top:10px;padding-top:10px;border-top:1px solid var(--line);font-size:13px;color:var(--mut)}
.facts b{color:var(--ink);font-weight:600;font-variant-numeric:tabular-nums}
.seg{display:flex;gap:2px;padding:4px;margin-top:12px;border-radius:12px;background:var(--soft);border:1px solid var(--line);overflow-x:auto;scrollbar-width:none}
.seg::-webkit-scrollbar{display:none}
.seg button{flex:1 0 auto;height:36px;padding:0 10px;border:0;border-radius:9px;background:none;color:var(--mut);font-size:13.5px;font-weight:600;white-space:nowrap}
.seg button[aria-checked=true]{background:var(--prisoft);color:var(--pri)}
.list{list-style:none;padding:0;margin-top:12px;display:grid;gap:10px}
.g{display:grid;grid-template-columns:minmax(0,1fr) auto;gap:4px 10px;align-items:center;border:1px solid var(--line);border-radius:14px;padding:12px;background:var(--soft)}
.g h3{font-size:15px;font-weight:600;line-height:1.5;overflow-wrap:anywhere}
.g p{font-size:12.5px;color:var(--mut);line-height:1.7}
.g h3 small{font-size:12px;font-weight:500;color:var(--mut);white-space:nowrap}
.g .n{color:var(--ink);font-weight:600;font-variant-numeric:tabular-nums}
.ga{display:flex;gap:8px;align-items:center}
.btn{display:inline-flex;gap:7px;align-items:center;justify-content:center;min-height:42px;padding:0 14px;border:0;border-radius:12px;font-weight:600;font-size:14px;white-space:nowrap;text-decoration:none;color:var(--prik);background:var(--pri)}
.btn:hover{background:var(--prih)}
.btn svg{width:17px;height:17px}
.btn.ghost{background:var(--card);color:var(--ink);border:1px solid var(--line)}.btn.ghost:hover{background:var(--soft)}
.btn.danger{background:var(--bad);color:var(--badk)}
.btn.wide{width:100%;margin-top:12px;min-height:46px}
.btn.del{color:var(--bad)}
.ib{width:42px;height:42px;padding:0;border:1px solid var(--line);background:var(--card);border-radius:12px;display:grid;place-items:center;color:var(--mut);flex:none}
.ib svg{width:18px;height:18px}
.busy{position:relative;color:transparent!important;pointer-events:none}
.busy::after{content:"";position:absolute;top:50%;left:50%;width:16px;height:16px;margin:-8px 0 0 -8px;border-radius:50%;border:2px solid rgba(255,255,255,.45);border-top-color:#fff;animation:spin .7s linear infinite}
.btn.ghost.busy::after{border-color:var(--line);border-top-color:var(--pri)}
@keyframes spin{to{transform:rotate(360deg)}}
.empty{text-align:center;padding:30px 12px;color:var(--mut);font-size:13.5px}.empty b{display:block;color:var(--ink);font-size:15px;font-weight:600;margin-bottom:4px}
.foot{margin-top:14px;font-size:12.5px;color:var(--mut);line-height:1.8}
dialog{width:min(420px,calc(100vw - 32px));padding:20px;border:1px solid var(--line);border-radius:20px;background:var(--card);color:var(--ink);box-shadow:var(--pop)}
dialog::backdrop{background:rgba(6,14,13,.5)}
dialog h3{font-size:16px;font-weight:600}dialog p{margin-top:6px;font-size:14px;color:var(--mut)}
.da{display:grid;grid-template-columns:1fr 1fr;gap:10px;margin-top:18px}
.toast{position:fixed;bottom:22px;left:50%;transform:translateX(-50%);z-index:20;max-width:calc(100vw - 32px);padding:10px 16px;border-radius:12px;background:var(--ink);color:var(--card);font-size:14px;font-weight:500;box-shadow:var(--pop)}
@media(max-width:430px){.g{grid-template-columns:minmax(0,1fr)}.ga .btn{flex:1}.ga{margin-top:6px}}
@media(prefers-reduced-motion:reduce){*{transition:none!important;animation:none!important}}
</style></head>
<body data-admin="{{admin}}">
<svg width="0" height="0" style="position:absolute" aria-hidden="true"><defs>
<symbol id="i-file" viewBox="0 0 24 24"><path d="M12 4v11m0 0 4.5-4.5M12 15l-4.5-4.5M4 19.5h16"/></symbol>
<symbol id="i-trash" viewBox="0 0 24 24"><path d="M3 6h18M19 6l-1 14a2 2 0 0 1-2 2H8a2 2 0 0 1-2-2L5 6m3 0V4a2 2 0 0 1 2-2h4a2 2 0 0 1 2 2v2"/></symbol>
</defs></svg>
<header class="bar"><div class="wrap barin">
<a class="back" href="/{{admin}}"><svg viewBox="0 0 24 24" aria-hidden="true"><path d="m9 6 6 6-6 6"/></svg><span>اللوحة</span></a>
<h1>رسائل القروبات والبوت</h1>
</div></header>
<main class="wrap">
{% if flash %}<p class="note" role="status">{{flash.text}}</p>{% endif %}
<section class="card" aria-labelledby="h-keep">
<div class="top"><h2 id="h-keep">حفظ رسائل القروبات وسجل البوت</h2>
<form method="post" action="/{{admin}}/groups/switch"><input type="hidden" name="on" value="{{ 0 if on else 1 }}"><button class="sw{{ ' on' if on }}" role="switch" aria-checked="{{ 'true' if on else 'false' }}" aria-labelledby="h-keep"><i></i></button></form></div>
<p class="sub">{% if on %}عندما ينفّذ مستخدم على قروب تُحفظ هنا رسائل ذلك القروب: نص كل رسالة ووقتها، ومتى تغيّرت صلاحيات القروب أو اسمه أو أعضاؤه، ومتى بدأ التنفيذ. وعندما يعمل البوت عند من فعّلته له يُحفظ سجل عمله. يُسأل المستخدم في تطبيقه عن كل واحد منهما مرة واحدة، ولا يُحفظ إلا ما وافق عليه.{% else %}الحفظ متوقف: لا تُرسل التطبيقات أي رسالة ولا سجل، وما حُفظ من قبل باقٍ هنا.{% endif %}</p>
<p class="facts"><span>رسائل القروبات: وافق <b>{{yes}}</b></span><span>لم يوافق <b>{{no}}</b></span></p>
</section>
{% if groups or runs %}<section class="card" aria-labelledby="h-span">
<h2 id="h-span">مدة الملفات</h2>
<p class="sub">اختر المدة، ثم نزّل الملف الذي تريده من الأسفل.</p>
<div class="seg" id="seg" role="radiogroup" aria-labelledby="h-span">
<button type="button" role="radio" data-d="1" aria-checked="false">24 ساعة</button>
<button type="button" role="radio" data-d="7" aria-checked="false">7 أيام</button>
<button type="button" role="radio" data-d="30" aria-checked="false">30 يومًا</button>
<button type="button" role="radio" data-d="0" aria-checked="true">الكل</button>
</div>
</section>{% endif %}
<section class="card" aria-labelledby="h-bot">
<h2 id="h-bot">سجل عمل البوت</h2>
{% if runs %}<p class="sub">كل ما فعله البوت بأوقاته: متى فُتح القروب ومتى شارك، ونتيجة كل تغريدة، ومتى أرسل «تم»، وأي خطأ وسببه.</p>
<ul class="list" id="bots">{% for r in runs %}
<li class="g"><div><h3><bdi>{{r.label}}</bdi> <small>مستخدم {{r.number}}</small></h3>
<p><span class="n">{{r.count}}</span> · آخرها <span data-at="{{r.to}}"></span></p></div>
<div class="ga"><a class="btn" href="/{{admin}}/groups/bot/{{r.id}}" data-file="{{r.file}}"><svg aria-hidden="true"><use href="#i-file"/></svg>ملف نص</a>
<form method="post" action="/{{admin}}/groups/bot/delete" data-title="حذف سجل البوت لهذا المستخدم؟" data-confirm="يُحذف كل ما حُفظ من عمل البوت عند «&#x2068;{{r.label}}&#x2069;» من هذا الخادم. ما يعمله بعد ذلك يُحفظ من جديد."><input type="hidden" name="id" value="{{r.id}}"><button class="ib" aria-label="حذف سجل البوت عند {{r.label}}"><svg aria-hidden="true"><use href="#i-trash"/></svg></button></form></div></li>{% endfor %}</ul>
{% if runs|length > 1 %}<a class="btn wide" href="/{{admin}}/groups/bot/all" data-file="{{runs_file}}"><svg aria-hidden="true"><use href="#i-file"/></svg>كل السجلات في ملف واحد</a>{% endif %}
{% else %}<p class="empty"><b>لا سجل بعد</b>يصل مع أول تشغيل للبوت عند مستخدم فعّلته له ووافق على الحفظ في تطبيقه.</p>{% endif %}
</section>
<section class="card" aria-labelledby="h-files">
<h2 id="h-files">ملفات القروبات</h2>
{% if groups %}<p class="sub">رسائل كل قروب في ملف نص مرتّب بالوقت.</p>
<ul class="list" id="groups">{% for g in groups %}
<li class="g"><div><h3><bdi>{{g.name}}</bdi></h3>
<p><span class="n">{{g.count}}</span> · من {{g.from}}</p>
{% if g.last %}<p>من <span data-at="{{g.first}}"></span> إلى <span data-at="{{g.last}}"></span></p>{% endif %}</div>
<div class="ga"><a class="btn" href="/{{admin}}/groups/file/{{g.id}}" data-file="{{g.file}}"><svg aria-hidden="true"><use href="#i-file"/></svg>ملف نص</a>
<form method="post" action="/{{admin}}/groups/delete" data-title="حذف رسائل هذا القروب؟" data-confirm="تُحذف كل الرسائل المحفوظة من «&#x2068;{{g.name}}&#x2069;» من هذا الخادم. ما يُقرأ بعد ذلك يُحفظ من جديد."><input type="hidden" name="id" value="{{g.id}}"><button class="ib" aria-label="حذف رسائل {{g.name}}"><svg aria-hidden="true"><use href="#i-trash"/></svg></button></form></div></li>{% endfor %}</ul>
{% if groups|length > 1 %}<a class="btn wide" href="/{{admin}}/groups/file/all" data-file="{{all_file}}"><svg aria-hidden="true"><use href="#i-file"/></svg>كل القروبات في ملف واحد</a>{% endif %}
{% else %}<p class="empty"><b>لا رسائل محفوظة بعد</b>تصل مع أول تنفيذ على قروب عند مستخدم وافق على الحفظ.</p>{% endif %}
</section>
<p class="foot">لا تصل أسماء الأعضاء ولا حساباتهم: يظهر كل عضو برقم ثابت في قروبه، والمشرف باسم «مشرف»، وروابط التغريدات والإشارات (@) بلا اسم الحساب. وفي سجل البوت المستخدم برقمه، بلا اسمه ولا حسابه ولا رمزه. ما يُحذف في القروب يُحذف نصه هنا، وكل رسالة تبقى {{keep}} يومًا ثم تُحذف وحدها. تدخل هذه الرسائل في النسخة الاحتياطية.</p>
{% if groups|length > 1 %}<form method="post" action="/{{admin}}/groups/delete" data-title="حذف رسائل كل القروبات؟" data-confirm="تُحذف كل الرسائل المحفوظة من كل القروبات من هذا الخادم. ما يُقرأ بعد ذلك يُحفظ من جديد."><input type="hidden" name="id" value="all"><button class="btn ghost wide del">حذف رسائل كل القروبات</button></form>{% endif %}
</main>
<dialog id="cf" aria-labelledby="cft"><h3 id="cft"></h3><p id="cfm"></p><div class="da"><button type="button" class="btn ghost" id="cfno">إلغاء</button><button type="button" class="btn danger" id="cfok">حذف</button></div></dialog>
<div class="toast" id="toast" role="status" hidden></div>
<script>{% raw %}
(function(){
'use strict';
var D=document,$=function(id){return D.getElementById(id)},all=function(s){return [].slice.call(D.querySelectorAll(s))};
var toastAt=0;function toast(text){var t=$('toast');t.textContent=text;t.hidden=false;clearTimeout(toastAt);toastAt=setTimeout(function(){t.hidden=true},3200)}
function h12(h,m){return '\u2067'+(h%12||12)+(m||'')+'\u00a0'+(h%24<12?'ص':'م')+'\u2069'}
function t12(d){return h12(d.getHours(),':'+(d.getMinutes()<10?'0':'')+d.getMinutes())}
function when(at){var d=new Date(at),n=new Date(),y=new Date(),t=t12(d);y.setDate(n.getDate()-1);
if(d.toDateString()===n.toDateString())return 'اليوم '+t;if(d.toDateString()===y.toDateString())return 'أمس '+t;
return d.getDate()+'/'+(d.getMonth()+1)+(d.getFullYear()!==n.getFullYear()?'/'+d.getFullYear():'')+' '+t}
all('[data-at]').forEach(function(e){e.textContent=when(+e.dataset.at)});

/* the files: for the period chosen (kept for the next time), in this phone's own time */
var links=all('a[data-file]');links.forEach(function(a){a._to=a.getAttribute('href')});
function period(d){all('#seg button').forEach(function(b){b.setAttribute('aria-checked',String(b.dataset.d===d))});
links.forEach(function(a){a.href=a._to+'?days='+d+'&tz='+(-new Date().getTimezoneOffset())})}
var kept='0';try{kept=localStorage.getItem('gdays')||'0'}catch(e){}
if(!D.querySelector('#seg [data-d="'+kept+'"]'))kept='0';period(kept);
all('#seg button').forEach(function(b){b.onclick=function(){period(b.dataset.d);try{localStorage.setItem('gdays',b.dataset.d)}catch(e){}}});

/* in «تطبيق المالك» a file is saved by the app, in «التنزيلات» */
if(window.OwnerApp)D.addEventListener('click',function(e){var a=e.target.closest('a[data-file]');if(!a)return;e.preventDefault();if(a.classList.contains('busy'))return;a.classList.add('busy');
fetch(a.href,{credentials:'same-origin'}).then(function(r){if((r.headers.get('Content-Disposition')||'').indexOf('attachment')<0){location.reload();throw 0}return r.blob()})
.then(function(b){if(b.size>40*1048576)throw 1;return new Promise(function(done,fail){var f=new FileReader();f.onload=function(){done(String(f.result).split(',')[1]||'')};f.onerror=fail;f.readAsDataURL(b)})})
.then(function(data){a.classList.remove('busy');toast(OwnerApp.saveFile(a.dataset.file,data)?'حُفظ الملف في «التنزيلات»':'تعذّر حفظ الملف')})
.catch(function(x){a.classList.remove('busy');if(x!==0)toast(x===1?'الملف كبير. اختر مدة أقصر.':'تعذّر تنزيل الملف. أعد المحاولة.')})});

/* deleting asks first */
var cf=$('cf'),pending=null;
D.addEventListener('submit',function(e){var f=e.target;if(!f.dataset.confirm)return;e.preventDefault();pending=f;$('cft').textContent=f.dataset.title;$('cfm').textContent=f.dataset.confirm;cf.showModal()});
$('cfno').onclick=function(){cf.close()};cf.addEventListener('click',function(e){if(e.target===cf)cf.close()});
$('cfok').onclick=function(){var f=pending;cf.close();if(f)f.submit()};
})();
{% endraw %}</script>
</body></html>"""


@app.get(f"/{ADMIN}/groups")
def groups_page():
    """«رسائل القروبات»: the switch, and each group's file."""
    if not logged_in():
        return redirect(f"/{ADMIN}")
    setting, day = load_groups_setting(), time.strftime("%Y-%m-%d")
    said = list(setting["said"].values())
    with LOCK:
        labels = {_botlog_user(row.get("id")): str(row.get("label") or "") for row in load_codes()}
    return render_page(
        GROUPS_PAGE, admin=ADMIN, on=setting["on"], yes=said.count("yes"), no=said.count("no"), keep=GROUP_KEEP // 86400,
        groups=[{**row, "file": f"group-{row['id'][-6:]}-{day}.txt", "count": counted(row["messages"], "رسالة واحدة", "رسالتان", "رسائل", "رسالة"),
                 "from": counted(row["users"], "مستخدم واحد", "مستخدمين اثنين", "مستخدمين", "مستخدمًا")} for row in groups_rows()],
        all_file=f"groups-{day}.txt",
        runs=[{**row, "label": labels.get(row["id"]) or "بلا اسم", "count": botlog_counted(row["runs"]), "file": f"bot-{row['number']}-{day}.txt"} for row in botlog_rows()],
        runs_file=f"bot-{day}.txt",
        flash=session.pop("flash", None))


def file_period() -> tuple[int, int]:
    """(since when (ms; 0: all that is kept), the reader's time zone in minutes) of a text file, as the page asks for it."""
    try:
        days, tz = max(0, int(request.args.get("days") or 0)), max(-840, min(840, int(request.args.get("tz") or 0)))
    except ValueError:
        days, tz = 0, 0
    return (int(time.time()) - days * 86400) * 1000 if days else 0, tz


def text_file(text, name: str):
    return app.response_class(text, mimetype="text/plain; charset=utf-8", headers={
        "Content-Disposition": f"attachment; filename*=UTF-8''{quote(name)}", "Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"})


@app.get(f"/{ADMIN}/groups/file/<gid>")
def groups_file(gid: str):
    """A group's messages (or every group's: «all») as a text file, for the last days asked for (0: all that is kept)."""
    if not logged_in():
        return redirect(f"/{ADMIN}")
    since, tz = file_period()
    rows = [row for row in groups_rows() if gid in ("all", row["id"])]
    if not rows:
        return "لا رسائل محفوظة من هذا القروب.", 404

    def text():
        yield "\ufeff"
        for place, row in enumerate(rows):
            yield "\n\n\n" if place else ""
            yield from group_text(row["id"], since, tz)

    name = re.sub(r"[^\w.-]+", "-", rows[0]["name"]).strip("-")[:50] if gid != "all" else ""
    return text_file(text(), f"رسائل-{name or gid if gid != 'all' else 'القروبات'}-{time.strftime('%Y-%m-%d')}.txt")


@app.get(f"/{ADMIN}/groups/bot/<user>")
def botlog_file(user: str):
    """What the bot did for a user (or for every one: «all») as a text file, for the last days asked for."""
    if not logged_in():
        return redirect(f"/{ADMIN}")
    since, tz = file_period()
    rows = [row for row in botlog_rows() if user in ("all", row["id"])]
    if not rows:
        return "لا سجل محفوظ للبوت عند هذا المستخدم.", 404

    def text():
        yield "\ufeff"
        yield from botlog_text("" if user == "all" else user, since, tz)

    return text_file(text(), "سجل-البوت" + ("" if user == "all" else f"-مستخدم-{rows[0]['number']}") + f"-{time.strftime('%Y-%m-%d')}.txt")


@app.post(f"/{ADMIN}/groups/bot/delete")
def botlog_forget():
    if not logged_in():
        return redirect(f"/{ADMIN}")
    botlog_delete(_botlog_user(request.form.get("id")) or "-")
    flash("ok", "حُذف سجل البوت لهذا المستخدم.")
    return redirect(f"/{ADMIN}/groups")


@app.post(f"/{ADMIN}/groups/switch")
def groups_set():
    if not logged_in():
        return redirect(f"/{ADMIN}")
    groups_switch(request.form.get("on") == "1")
    return redirect(f"/{ADMIN}/groups")


@app.post(f"/{ADMIN}/groups/delete")
def groups_forget():
    if not logged_in():
        return redirect(f"/{ADMIN}")
    gid = request.form.get("id") or ""
    if gid == "all" or GROUP_ID.fullmatch(gid):
        groups_delete("" if gid == "all" else gid)
        flash("ok", "حُذفت رسائل كل القروبات." if gid == "all" else "حُذفت رسائل القروب.")
    return redirect(f"/{ADMIN}/groups")


@app.post(f"/{ADMIN}/pace")
def pace_save():
    """«سرعة التنفيذ»: comment typing and the wait between buttons, from / to, in seconds."""
    if not logged_in():
        return redirect(f"/{ADMIN}")
    pace = load_pace()
    for key, name in (("typing", "كتابة التعليق"), ("gap", "الانتظار بين الأزرار"), ("settle", "الانتظار بعد تحميل التغريدة"),
                      ("in_page", "عدد التغريدات بدون تحميل الصفحة كاملة")):
        if request.form.get(key + "_from") is None and request.form.get(key + "_to") is None:
            continue                                 # (a form from before this pair: it stays as it is)
        low, high = form_dollars(request.form.get(key + "_from")), form_dollars(request.form.get(key + "_to"))
        if key == "in_page":
            if not (low == low and high == high and low >= 1 and high >= 1 and low == int(low) and high == int(high)):
                flash("bad", f"اكتب {name} أعدادًا صحيحة من 1، مثل 1 و3.")
                return redirect(f"/{ADMIN}")
            if low > high:
                flash("bad", f"في {name}: «من» يجب ألا يكون أكبر من «إلى».")
                return redirect(f"/{ADMIN}")
            if high > PACE_LIMITS[key]:
                flash("bad", f"{name} حتى {PACE_LIMITS[key]:g} على الأكثر.")
                return redirect(f"/{ADMIN}")
            pace[key] = [int(low), int(high)]
            continue
        if low < 0 or high < 0 or low != low or high != high:          # (and not «nan»)
            flash("bad", f"اكتب {name} بالثواني أرقامًا، مثل {dict(typing='3 و8', gap='0.3 و1', settle='0.6 و1.5')[key]}.")
            return redirect(f"/{ADMIN}")
        if low > high:
            flash("bad", f"في {name}: «من» يجب ألا يكون أكبر من «إلى».")
            return redirect(f"/{ADMIN}")
        if high > PACE_LIMITS[key]:
            flash("bad", f"{name} حتى {PACE_LIMITS[key]:g} ثانية على الأكثر.")
            return redirect(f"/{ADMIN}")
        pace[key] = [round(low, 2), round(high, 2)]
    if request.form.get("in_page_form"):                  # (a form with the switches: checked or not)
        pace["in_page_on"] = request.form.get("in_page_on") == "1"
        pace["via_home"] = request.form.get("via_home") == "1"
    write_private_json(PACE_PATH, {"version": 1, **pace})
    flash("ok", f"حُفظت سرعة التنفيذ: كتابة التعليق من {pace['typing'][0]:g} إلى {pace['typing'][1]:g} ثانية، وبين الأزرار من "
                f"{pace['gap'][0]:g} إلى {pace['gap'][1]:g}، وبعد تحميل التغريدة من {pace['settle'][0]:g} إلى {pace['settle'][1]:g}، "
                + (f"والفتح السريع مشغّل: تحميل الصفحة كاملة بعد {pace['in_page'][0]} إلى {pace['in_page'][1]} تغريدات"
                   + ("، والتنقل عبر الصفحة الرئيسية. " if pace.get("via_home") else "، والتنقل من تغريدة إلى تغريدة مباشرة. ")
                   if pace.get("in_page_on") else "والفتح السريع متوقف: كل تغريدة تُحمَّل كاملة. ")
                + "تُطبَّق على كل المستخدمين من مهمتهم التالية.")
    return redirect(f"/{ADMIN}")


@app.post(f"/{ADMIN}/payment")
def payment_save():
    """«الدفع عبر Binance»: the Binance Pay ID shown to users, a note, and the API key for checking transfers."""
    if not logged_in():
        return redirect(f"/{ADMIN}")
    data = load_binance()
    binance_id = re.sub(r"\s+", "", str(request.form.get("binance_id") or ""))
    if binance_id and not re.fullmatch(r"\d{5,20}", binance_id):
        flash("bad", "معرّف Binance Pay أرقام فقط (من 5 إلى 20 رقمًا).")
        return redirect(f"/{ADMIN}")
    note = str(request.form.get("note") or "").replace("\r\n", "\n").strip()
    if len(note) > 500:
        flash("bad", "الملاحظة حتى 500 حرف.")
        return redirect(f"/{ADMIN}")
    key = str(request.form.get("api_key") or "").strip()
    secret = str(request.form.get("api_secret") or "").strip()
    for value, name in ((key, "مفتاح API"), (secret, "السر")):
        if value and not re.fullmatch(r"[A-Za-z0-9]{16,128}", value):
            flash("bad", f"{name} غير صالح: انسخه من Binance كما هو.")
            return redirect(f"/{ADMIN}")
    if bool(key) != bool(secret) and not (data["key"] and data["secret"]):
        flash("bad", "اكتب مفتاح API والسر معًا.")
        return redirect(f"/{ADMIN}")
    data.update(binance_id=binance_id, note=note)
    if key:
        data["key"] = key
    if secret:
        data["secret"] = secret
    write_private_json(BINANCE_PATH, {"version": 1, **data})
    flash("ok", "حُفظ الدفع عبر Binance: " + ("التحقق تلقائي." if data["key"] and data["secret"] else
                                            "بلا مفتاح API تصلك طلبات الشحن في «رسائل العملاء» لتتحقق بنفسك."))
    return redirect(f"/{ADMIN}")


@app.post(f"/{ADMIN}/binance/test")
def binance_test():
    """Reads the last transfers with the saved key: that it works, and how Binance writes their Order IDs."""
    if not logged_in():
        return redirect(f"/{ADMIN}")
    data = load_binance()
    if not (data["key"] and data["secret"]):
        flash("bad", "احفظ مفتاح API والسر أولًا.")
        return redirect(f"/{ADMIN}")
    try:
        rows = binance_history(data["key"], data["secret"])
    except BinanceError as exc:
        if exc.restricted:
            binance_mark_blocked(True)
            flash("bad", "Binance يرفض الطلبات من موقع هذا الخادم (عنوان IP في دولة لا تخدمها Binance حسب شروط الأهلية)، "
                         "فالتحقق التلقائي لا يعمل من هنا. المفتاح سليم. طلبات الشحن تصلك الآن في «رسائل العملاء» لتتحقق بنفسك.")
        else:
            flash("bad", f"لم ينجح الاتصال: {exc}")
        return redirect(f"/{ADMIN}")
    binance_mark_blocked(False)
    received = sorted((row for row in rows if topup_amount(row.get("amount")) > 0 and _tx_amount(row) > 0),
                      key=lambda row: int(row.get("transactionTime") or 0), reverse=True)
    # (both numbers: the user types the Order ID of the receipt; either one is accepted)
    last = "، ".join(f"{row.get('amount')} {row.get('currency')}: " + " · ".join(
        f"{name} {row.get(field)}" for field, name in (("orderId", "Order ID"), ("transactionId", "Transaction ID"))
        if row.get(field)) for row in received[:3])
    flash("ok", f"الاتصال يعمل: {len(rows)} عملية في آخر {TOPUP_LOOKBACK_DAYS} يومًا، منها {len(received)} واردة."
                + (f" آخرها: {last}." if last else ""))
    return redirect(f"/{ADMIN}")


@app.post(f"/{ADMIN}/binance/forget")
def binance_forget():
    if not logged_in():
        return redirect(f"/{ADMIN}")
    data = load_binance()
    data.update(key="", secret="")
    write_private_json(BINANCE_PATH, {"version": 1, **data})
    flash("ok", "حُذف مفتاح Binance: طلبات الشحن تصلك في «رسائل العملاء».")
    return redirect(f"/{ADMIN}")


@app.post(f"/{ADMIN}/prompt")
def prompt_save():
    """«برومبت التعليقات»: the instructions, the angles, the manners and the longest reply."""
    if not logged_in():
        return redirect(f"/{ADMIN}")
    saved, problem = prompt_from_form(request.form)
    if problem:
        flash("bad", problem + " لم يُحفظ شيء.")
        return redirect(f"/{ADMIN}")
    write_private_json(PROMPT_PATH, {"version": 1, **saved, "saved_at": int(time.time())})
    settings = load_prompt()
    missing = [mark for mark in PROMPT_MARKS if mark not in settings["text"]]
    note = (" لاحظ أن التعليمات بلا " + "، ".join(missing) + "، فلا يوضع ما تعنيه.") if missing else ""
    flash("ok", "حُفظ برومبت التعليقات، ويُطبَّق على كل المستخدمين من التعليق التالي." + note)
    return redirect(f"/{ADMIN}")


@app.post(f"/{ADMIN}/prompt/reset")
def prompt_reset():
    if not logged_in():
        return redirect(f"/{ADMIN}")
    try:
        PROMPT_PATH.unlink()
    except OSError:
        pass
    flash("ok", "عاد برومبت التعليقات إلى الافتراضي.")
    return redirect(f"/{ADMIN}")


@app.post(f"/{ADMIN}/prompt/try")
def prompt_try():
    """«جرّب»: one reply to the tweet text typed in the panel, written with the settings as typed there (not saved),
    with the active key, like any comment (it is not counted)."""
    if not logged_in():
        return jsonify(ok=False, error="انتهت الجلسة. أعد تحميل الصفحة وسجّل الدخول."), 401
    saved, problem = prompt_from_form(request.form)
    if problem:
        return jsonify(ok=False, error=problem)
    given = str(request.form.get("tweet") or "").strip()
    if not given:
        return jsonify(ok=False, error="الصق رابط تغريدة أو نصها أولًا.")
    link = TWEET_LINK.match(given)
    image, shown = None, None
    if link:                                    # (a link: the tweet as the app reads it)
        tweet, problem = fetch_tweet(link.group(1))
        if problem:
            return jsonify(ok=False, error=problem)
        text, picture = tweet_material(tweet)
        image = tweet_picture(picture) if picture else None
        if not text and not image:
            return jsonify(ok=False, error="لا نص ولا صورة في هذه التغريدة.")
        author = tweet.get("author") if isinstance(tweet.get("author"), dict) else {}
        shown = {"by": str(author.get("screen_name") or "")[:30], "text": str(tweet.get("text") or "")[:400],
                 "picture": bool(image)}
    else:
        text = given[:4000]
    voice = request.form.get("voice") if request.form.get("voice") in REPLY_VOICES else DEFAULT_REPLY_VOICE
    settings = prompt_settings(saved)
    _prompt_trial.settings = settings
    try:
        comment = write_reply(text, image, voice, random.randrange(len(settings["manners"])), [])
    except RuntimeError as exc:
        return jsonify(ok=False, error=str(exc))
    finally:
        _prompt_trial.settings = None
    return jsonify(ok=True, comment=comment, chars=len(comment), limit=settings["max_chars"], tweet=shown)


@app.post(f"/{ADMIN}/code/pay")
def code_pay():
    """«آجل» or «مسبق» for one user."""
    if not logged_in():
        return redirect(f"/{ADMIN}")
    code_id = request.form.get("id")
    pay = PAY_PREPAID if request.form.get("pay") == PAY_PREPAID else PAY_LATER
    with LOCK:
        codes = load_codes()
        for row in codes:
            if row.get("id") == code_id:
                row["pay"] = pay
        save_codes(codes)
    return redirect(f"/{ADMIN}")


@app.post(f"/{ADMIN}/code/free")
def code_free():
    """«خدمات مجانية» for one user: the services ticked are free for them from now on (what was counted stays)."""
    if not logged_in():
        return redirect(f"/{ADMIN}")
    code_id = request.form.get("id")
    chosen = [name for name in SERVICES if request.form.get(name) == "1"]
    with LOCK:
        codes = load_codes()
        row = next((item for item in codes if item.get("id") == code_id), None)
        if row is None:
            flash("bad", "المستخدم غير موجود.")
            return redirect(f"/{ADMIN}")
        if chosen:
            row["free"] = chosen
        else:
            row.pop("free", None)
        own = {name: value for name, value in custom_prices_of(row).items() if name not in chosen}
        if own:                                      # (a service made free has no «سعر خاص» left: freed again, the
            row["prices"] = own                      # user pays the general price)
        else:
            row.pop("prices", None)
        save_codes(codes)
    return redirect(f"/{ADMIN}")


@app.post(f"/{ADMIN}/code/bot")
def code_bot():
    """«البوت» on or off for one user."""
    if not logged_in():
        return redirect(f"/{ADMIN}")
    code_id, on = request.form.get("id"), request.form.get("on") == "1"
    with LOCK:
        codes = load_codes()
        row = next((item for item in codes if item.get("id") == code_id), None)
        if row is None:
            flash("bad", "المستخدم غير موجود.")
            return redirect(f"/{ADMIN}")
        if on:
            row["bot"] = True
        else:
            row.pop("bot", None)
        save_codes(codes)
    name = f"«{row['label']}»" if row.get("label") else " هذا المستخدم"
    flash("ok", f"تم تفعيل البوت لـ{name}، ويظهر في تطبيقه خلال دقيقة." if on else
          f"تم إيقاف البوت لـ{name}، ويختفي من تطبيقه. إن كان يعمل الآن أكمل ما بدأه ثم توقف.")
    return redirect(f"/{ADMIN}")


@app.post(f"/{ADMIN}/code/prices")
def code_prices():
    """«سعر خاص» for one user: a price per service in place of the general one, from now on (what was counted stays).
    Empty: the general price again; 0: free for them (as in «خدمات مجانية»)."""
    if not logged_in():
        return redirect(f"/{ADMIN}")
    code_id = request.form.get("id")
    typed = {}
    for name in SERVICES:
        raw = request.form.get(name)
        if raw is None:
            continue                                 # (a form without the field leaves it as it is)
        if not raw.strip():
            typed[name] = None
            continue
        value = form_dollars(raw)
        if not 0 <= value <= 100:
            flash("bad", "اكتب السعر الخاص رقمًا بالدولار من 0 إلى 100، مثل 0.008، أو اتركه فارغًا ليدفع السعر العام. لم يتغيّر شيء.")
            return redirect(f"/{ADMIN}")
        typed[name] = round(value, 4)
    with LOCK:
        codes = load_codes()
        row = next((item for item in codes if item.get("id") == code_id), None)
        if row is None:
            flash("bad", "المستخدم غير موجود.")
            return redirect(f"/{ADMIN}")
        own, free = custom_prices_of(row), free_of(row)
        for name, value in typed.items():
            own.pop(name, None)
            if value is None:
                continue                             # (empty: the general price, or free as it was)
            if value > 0:
                own[name] = value
                free = [item for item in free if item != name]
            elif name not in free:
                free.append(name)
        own = {name: own[name] for name in SERVICES if name in own}
        free = [name for name in SERVICES if name in free]
        if own:
            row["prices"] = own
        else:
            row.pop("prices", None)
        if free:
            row["free"] = free
        else:
            row.pop("free", None)
        save_codes(codes)
    return redirect(f"/{ADMIN}")


@app.post(f"/{ADMIN}/code/balance")
def code_balance():
    """Add to (or, with a minus, take from) one user's balance: a trial balance, a top-up, a correction."""
    if not logged_in():
        return redirect(f"/{ADMIN}")
    code_id = request.form.get("id")
    raw = (request.form.get("amount") or "").strip().translate(str.maketrans("٠١٢٣٤٥٦٧٨٩٫،", "0123456789.."))
    raw = raw.replace("$", "").replace(" ", "")
    try:
        amount = round(float(raw), 2)
    except ValueError:
        amount = 0.0
    if not amount or abs(amount) > 10000:
        flash("bad", "اكتب المبلغ رقمًا بالدولار، مثل 2 أو 0.50 (وبإشارة سالب للخصم).")
        return redirect(f"/{ADMIN}")
    note = (request.form.get("note") or "").strip()[:60] or ("رصيد تجريبي" if amount > 0 else "تصحيح")
    with LOCK:
        codes = load_codes()
        row = next((item for item in codes if item.get("id") == code_id), None)
        if row is None:
            flash("bad", "المستخدم غير موجود.")
            return redirect(f"/{ADMIN}")
        row["balance"] = round(balance_of(row) + amount, 4)
        ledger = row.get("ledger") if isinstance(row.get("ledger"), list) else []
        ledger.insert(0, {"at": int(time.time()), "amount": amount, "note": note, "after": round(row["balance"], 2)})
        row["ledger"] = ledger[:LEDGER_KEEP]
        save_codes(codes)
        ledger_add(row["id"], [balance_entry("add" if amount > 0 else "fix", amount, row["balance"], note)])
        name = row.get("label") or row.get("code") or ""
        later = pay_of(row) != PAY_PREPAID
    flash("ok", f"{'أُضيف' if amount > 0 else 'خُصم'} {money(abs(amount))} {'إلى' if amount > 0 else 'من'} رصيد {name}. "
                f"الرصيد الآن {money(row['balance'])}."
                + (" (هذا المستخدم «آجل»: لا يُستخدم الرصيد حتى تحوّله إلى «مسبق».)" if later else ""))
    return redirect(f"/{ADMIN}")


@app.post(f"/{ADMIN}/code/password")
def code_password():
    """A new password for an account (its owner forgot it): the owner gives it to them."""
    if not logged_in():
        return redirect(f"/{ADMIN}")
    code_id = request.form.get("id")
    password = request.form.get("password") or ""
    if not 6 <= len(password) <= 128:
        flash("bad", "كلمة السر 6 أحرف على الأقل.")
        return redirect(f"/{ADMIN}")
    stored = account_pw_hash(password)
    with LOCK:
        codes = load_codes()
        row = next((item for item in codes if item.get("id") == code_id and isinstance(item.get("account"), dict)), None)
        if row is None:
            flash("bad", "هذا المستخدم ليس له حساب بكلمة سر.")
            return redirect(f"/{ADMIN}")
        row["account"]["pw"] = stored
        save_codes(codes)
        key = account_key(row["account"].get("user"))
    with _signin_lock:
        _signin_failures.pop(key, None)
    flash("ok", f"عُيّنت كلمة سر جديدة لـ {row['account'].get('user')}. أعطه إياها، ويدخل بها.")
    return redirect(f"/{ADMIN}")


@app.post(f"/{ADMIN}/code/reset-cost")
def code_reset_cost():
    if not logged_in():
        return redirect(f"/{ADMIN}")
    reset_usage(request.form.get("id"))
    return redirect(f"/{ADMIN}")


@app.post(f"/{ADMIN}/reset-cost-all")
def reset_cost_all():
    if not logged_in():
        return redirect(f"/{ADMIN}")
    reset_all_usage()
    return redirect(f"/{ADMIN}")


@app.post(f"/{ADMIN}/key")
def set_key():
    if not logged_in():
        return redirect(f"/{ADMIN}")
    which = request.form.get("which")
    api_key = (request.form.get("api_key") or "").strip()
    model = (request.form.get("model") or "").strip()[:60]
    if which not in ("gemini", "claude", "openrouter"):
        return redirect(f"/{ADMIN}")
    with LOCK:
        keys = load_keys()
        if api_key:
            keys[f"{which}_sealed"] = seal_key(api_key)
        keys[f"{which}_model"] = model
        save_keys(keys)
    return redirect(f"/{ADMIN}")


@app.post(f"/{ADMIN}/gemini-provider")
def set_gemini_provider():
    if not logged_in():
        return redirect(f"/{ADMIN}")
    provider = request.form.get("provider")
    if provider in ("google", "openrouter"):
        with LOCK:
            keys = load_keys()
            keys["gemini_provider"] = provider
            save_keys(keys)
    return redirect(f"/{ADMIN}")


@app.post(f"/{ADMIN}/engine")
def set_engine():
    if not logged_in():
        return redirect(f"/{ADMIN}")
    engine = request.form.get("engine")
    if engine in ("gemini", "claude"):
        with LOCK:
            keys = load_keys()
            keys["engine"] = engine
            save_keys(keys)
    return redirect(f"/{ADMIN}")


@app.post(f"/{ADMIN}/notice/new")
def notice_new():
    if not logged_in():
        return redirect(f"/{ADMIN}")
    if not request.form.get("target"):                   # (never «everyone» when the choice did not arrive)
        flash("bad", "لم يصل اختيار من يصله التنبيه، فلم يُرسل. اختر من يصله ثم أعد الإرسال.")
        return redirect(f"/{ADMIN}")
    add_notice(request.form.get("text") or "", request.form.get("kind") or "info", request.form["target"])
    return redirect(f"/{ADMIN}")


@app.post(f"/{ADMIN}/notice/delete")
def notice_delete():
    if not logged_in():
        return redirect(f"/{ADMIN}")
    delete_notice(request.form.get("id"))
    return redirect(f"/{ADMIN}")


@app.post(f"/{ADMIN}/chat/switch")
def chat_switch():
    if not logged_in():
        return redirect(f"/{ADMIN}")
    with CHAT_LOCK:
        _chat()["on"] = request.form.get("on") == "1"
        _chat_save()
    return redirect(f"/{ADMIN}")


@app.post(f"/{ADMIN}/chat/send")
def chat_owner_send():
    """The owner writes in the chat, as «الإدارة» (marked as such in the apps)."""
    if not logged_in():
        return redirect(f"/{ADMIN}")
    text = chat_text(request.form.get("text"))
    if text:
        now = int(time.time())
        with CHAT_LOCK:
            data = _chat()
            _chat_prune(data, now)
            _chat_add(data, {"at": now, "uid": "", "name": CHAT_ADMIN, "text": text, "admin": True})
    return redirect(f"/{ADMIN}")


def _chat_drop(data: dict, pick) -> None:
    """(Under CHAT_LOCK.) The messages picked go, and the apps are told so on their next request. A reply to one
    of them keeps only that it answered a message that is gone (not its words)."""
    now = int(time.time())
    kept, dropped = [], set()
    for item in data["items"]:
        if pick(item):
            data["gone"].append([item["id"], now])
            dropped.add(item["id"])
        else:
            kept.append(item)
    for item in kept:
        quote = item.get("re")
        if isinstance(quote, dict) and quote.get("id") in dropped:
            item["re"] = {"id": quote["id"], "gone": True}
    data["items"] = kept
    for uid in list(data["hidden"]):                 # (gone for everyone: no longer hidden for one)
        ids = [item_id for item_id in data["hidden"][uid] if item_id not in dropped]
        if ids:
            data["hidden"][uid] = ids
        else:
            del data["hidden"][uid]


@app.post(f"/{ADMIN}/chat/delete")
def chat_owner_delete():
    """One message (its id), or all of them (id 0)."""
    if not logged_in():
        return redirect(f"/{ADMIN}")
    try:
        target = int(request.form.get("id") or -1)
    except (TypeError, ValueError):
        target = -1
    if target >= 0:
        with CHAT_LOCK:
            data = _chat()
            _chat_drop(data, lambda item: target == 0 or item["id"] == target)
            _chat_save()
    return redirect(f"/{ADMIN}")


@app.post(f"/{ADMIN}/chat/mute")
def chat_owner_mute():
    """A user may write no more (on=1, and with wipe=1 its messages go too), or may again (on=0)."""
    if not logged_in():
        return redirect(f"/{ADMIN}")
    uid = str(request.form.get("uid") or "")[:64]
    if uid:
        with CHAT_LOCK:
            data = _chat()
            if request.form.get("on") == "1":
                data["muted"][uid] = int(time.time())
                if request.form.get("wipe") == "1":
                    _chat_drop(data, lambda item: item.get("uid") == uid)
            else:
                data["muted"].pop(uid, None)
            _chat_save()
    return redirect(f"/{ADMIN}")


@app.post(f"/{ADMIN}/chat/rename")
def chat_owner_rename():
    """A user signed in with a code chooses its chat name again (before it writes once more)."""
    if not logged_in():
        return redirect(f"/{ADMIN}")
    uid = str(request.form.get("uid") or "")[:64]
    with CHAT_LOCK:
        if _chat()["names"].pop(uid, None) is not None:
            _chat_save()
    return redirect(f"/{ADMIN}")


@app.get(f"/{ADMIN}/support/<int:message_id>/<int:index>")
def support_file(message_id: int, index: int):
    if not logged_in():
        return "", 401
    item = next((row for row in load_support()["items"] if row.get("id") == message_id), None)
    files = (item or {}).get("files") or []
    if not 0 <= index < len(files):
        return "", 404
    entry = files[index]
    path = SUPPORT_DIR / str(message_id) / str(entry.get("stored") or "")
    if not path.is_file():
        return "", 404
    response = send_file(path, mimetype=entry.get("type") or "application/octet-stream", conditional=True,
                         download_name=f"{message_id}-{index + 1}.{path.suffix.lstrip('.')}")
    response.headers["Cache-Control"] = "private, max-age=3600"
    return response


@app.get(f"/{ADMIN}/support/<int:message_id>/log")
def support_log(message_id: int):
    """A message's log (the last lines of the app's log when it was sent), loaded when it is opened."""
    if not logged_in():
        return jsonify(ok=False), 401
    try:
        log = (SUPPORT_DIR / str(message_id) / "log.txt").read_text(encoding="utf-8")
    except OSError:
        log = ""
    return jsonify(ok=True, log=log)


@app.post(f"/{ADMIN}/support/read")
def support_read():
    if not logged_in():
        return redirect(f"/{ADMIN}")
    try:
        message_id = int(request.form.get("id") or 0)
    except ValueError:
        return redirect(f"/{ADMIN}")
    with LOCK:
        data = load_support()
        for item in data["items"]:
            if message_id == 0 or item.get("id") == message_id:
                item["read"] = True if message_id == 0 else not item.get("read")
        save_support(data)
    return redirect(f"/{ADMIN}")


@app.post(f"/{ADMIN}/support/delete")
def support_delete():
    if not logged_in():
        return redirect(f"/{ADMIN}")
    try:
        message_id = int(request.form.get("id") or 0)
    except ValueError:
        return redirect(f"/{ADMIN}")
    with LOCK:
        data = load_support()
        data["items"] = [item for item in data["items"] if item.get("id") != message_id]
        save_support(data)
    shutil.rmtree(SUPPORT_DIR / str(message_id), ignore_errors=True)
    return redirect(f"/{ADMIN}")


@app.post(f"/{ADMIN}/topup/confirm")
def topup_confirm():
    """«تأكيد وشحن» under a «طلب شحن رصيد»: the owner saw the transfer arrive in Binance; the user's balance is topped
    up by the amount (as written there, or as the owner corrected it), its Order ID kept as used (it tops up once,
    by hand or automatically), and the user told in the app."""
    if not logged_in():
        return redirect(f"/{ADMIN}")
    try:
        message_id = int(request.form.get("id") or 0)
    except ValueError:
        return redirect(f"/{ADMIN}")
    amount = topup_amount(request.form.get("amount"))
    if not 0 < amount <= TOPUP_MAX:
        flash("bad", "اكتب المبلغ بالدولار، مثل 10.")
        return redirect(f"/{ADMIN}")
    now = int(time.time())
    with LOCK:
        data = load_support()
        item = next((row for row in data["items"] if row.get("id") == message_id), None)
        asked = topup_request_of(item)
        if not asked:
            flash("bad", "الطلب غير موجود، أو شُحن من قبل.")
            return redirect(f"/{ADMIN}")
        order = asked["order_id"]
        topups = load_topups()
        if order and topup_used(topups, [order]):
            flash("bad", f"رقم العملية {order} استُخدم من قبل لشحن رصيد.")
            return redirect(f"/{ADMIN}")
        codes = load_codes()
        target = next((row for row in codes if row.get("id") == item.get("code_id")), None)
        if target is None:
            flash("bad", "المستخدم غير موجود.")
            return redirect(f"/{ADMIN}")
        target["balance"] = round(balance_of(target) + amount, 4)
        ledger = target.get("ledger") if isinstance(target.get("ledger"), list) else []
        ledger.insert(0, {"at": now, "amount": amount, "note": f"Binance Pay · {order[-8:]}" if order else "شحن رصيد",
                          "after": round(target["balance"], 2)})
        target["ledger"] = ledger[:LEDGER_KEEP]
        save_codes(codes)
        ledger_add(target["id"], [balance_entry("topup", amount, target["balance"],
                                                f"Binance Pay · {order}" if order else "شحن رصيد", now)])
        if order:
            topups["used"][order] = {"code_id": target["id"], "amount": amount, "at": now, "by_hand": True}
            write_private_json(TOPUPS_PATH, {"version": 1, **topups})
        item["handled"] = {"at": now, "amount": amount}
        item["read"] = True
        item.setdefault("replies", []).append({"text": f"تم شحن رصيدك بـ {money(amount)}.", "at": now})
        save_support(data)
        name, balance, code_id = target.get("label") or target.get("code") or "", target["balance"], target["id"]
    add_notice(f"تم شحن رصيدك بـ {money(amount)}. رصيدك الآن {money(balance)}.", "info", code_id)
    flash("ok", f"شُحن {money(amount)} إلى رصيد {name}. الرصيد الآن {money(balance)}.")
    return redirect(f"/{ADMIN}")


@app.post(f"/{ADMIN}/support/reply")
def support_reply():
    """The owner's answer: it goes to that user's app as a notice (its notifications list opens by itself)."""
    if not logged_in():
        return redirect(f"/{ADMIN}")
    try:
        message_id = int(request.form.get("id") or 0)
    except ValueError:
        return redirect(f"/{ADMIN}")
    text = (request.form.get("text") or "").strip()[:NOTICE_TEXT_MAX]
    if not text:
        return redirect(f"/{ADMIN}")
    with LOCK:
        data = load_support()
        item = next((row for row in data["items"] if row.get("id") == message_id), None)
        code_id = (item or {}).get("code_id") or ""
        if item is not None:
            item.setdefault("replies", []).append({"text": text, "at": int(time.time())})
            item["read"] = True
            save_support(data)
    if code_id:
        add_notice("ردّ على رسالتك: " + text, "info", code_id)
    return redirect(f"/{ADMIN}")


@app.post(f"/{ADMIN}/failures/read")
def failures_read():
    if not logged_in():
        return redirect(f"/{ADMIN}")
    try:
        failure_id = int(request.form.get("id") or 0)
    except ValueError:
        return redirect(f"/{ADMIN}")
    with LOCK:
        data = load_failures()
        for item in data["items"]:
            if failure_id == 0 or item.get("id") == failure_id:
                item["read"] = True if failure_id == 0 else not item.get("read")
        save_failures(data)
    return redirect(f"/{ADMIN}")


@app.post(f"/{ADMIN}/failures/delete")
def failures_delete():
    if not logged_in():
        return redirect(f"/{ADMIN}")
    try:
        failure_id = int(request.form.get("id") or 0)
    except ValueError:
        return redirect(f"/{ADMIN}")
    with LOCK:
        data = load_failures()
        gone = [item for item in data["items"] if failure_id == 0 or item.get("id") == failure_id]
        data["items"] = [item for item in data["items"] if failure_id != 0 and item.get("id") != failure_id]
        save_failures(data)
    drop_failure_details(gone)
    return redirect(f"/{ADMIN}")


@app.get(f"/{ADMIN}/failures/<int:failure_id>")
def failure_details(failure_id: int):
    """A report's heavy parts (all its failed actions, the log, the clicks), loaded when it is opened."""
    if not logged_in():
        return jsonify(ok=False), 401
    data = read_private_json(failure_detail_path(failure_id)) or {}
    item = next((row for row in load_failures()["items"] if row.get("id") == failure_id), {})
    return jsonify(ok=True, title=item.get("title") or "", message=item.get("message") or "",
                   **{key: data.get(key) or ([] if key == "failed" else "") for key in FAILURE_HEAVY})


@app.get(f"/{ADMIN}/ledger/<code_id>")
def ledger_view(code_id: str):
    """One user's «سجل الرصيد», a page at a time (newest first), when its place on their card is opened."""
    if not logged_in():
        return jsonify(ok=False), 401
    return jsonify(ok=True, **ledger_page(code_id, request.args.get("before") or ""))


LEDGER_WORDS = {"like": "إعجاب", "repost": "إعادة نشر", "bookmark": "مرجعية", "comment": "تعليق", "topup": "شحن رصيد",
                "add": "إضافة رصيد", "fix": "خصم", "gift": "رصيد تجريبي"}


@app.get(f"/{ADMIN}/ledger-csv/<code_id>")
def ledger_csv(code_id: str):
    """All of one user's «سجل الرصيد» since the beginning (the archived lines too) as a spreadsheet (CSV, opens in
    Excel), oldest first, sent as it is read."""
    if not logged_in():
        return redirect(f"/{ADMIN}")
    row = next((item for item in load_codes() if item.get("id") == code_id), None)
    if row is None:
        return "المستخدم غير موجود.", 404
    def text(value) -> str:                         # (a cell a spreadsheet would read as a formula stays text)
        value = str(value or "")
        return "'" + value if value[:1] in ("=", "+", "-", "@", "\t", "\r") else value

    def one(cells: list) -> str:
        out = io.StringIO()
        csv.writer(out).writerow(cells)
        return out.getvalue()

    def sheet():
        yield "﻿" + one(["التاريخ (UTC)", "النوع", "المبلغ", "الرصيد بعده", "حساب X", "رابط التغريدة", "التعليق", "ملاحظة"])
        for entry in ledger_everything(code_id):
            kind = entry.get("action") if entry.get("kind") == "service" else entry.get("kind")
            yield one([time.strftime("%Y-%m-%d %H:%M:%S", time.gmtime(int(entry.get("at") or 0))),
                       LEDGER_WORDS.get(str(kind), str(kind)) + (f" ×{entry['count']}" if int(entry.get("count") or 1) > 1 else ""),
                       f"{float(entry.get('amount') or 0):.4f}".rstrip("0").rstrip("."),
                       "" if entry.get("after") is None else f"{float(entry['after']):.4f}".rstrip("0").rstrip("."),
                       text(entry.get("account")), text(entry.get("url")), text(entry.get("comment")),
                       text(entry.get("note") or ("آجل" if entry.get("pay") == PAY_LATER else ""))])

    name = re.sub(r"[^\w.-]", "_", str(row.get("label") or row.get("code") or code_id))[:40] or "user"
    return app.response_class(sheet(), mimetype="text/csv; charset=utf-8",
                              headers={"Content-Disposition": f"attachment; filename*=UTF-8''{quote('سجل-الرصيد-' + name + '.csv')}",
                                       "Cache-Control": "no-store"})


# ----------------------------------------------------------------------------- the app itself (its APK)
# «ملف التطبيق» in the «السكربت» tab: the owner uploads the app's APK, then publishes it to everyone or, as a trial,
# to the users they choose (as with the script). The apps get it through their own protected connection: their page
# shows «تنزيل التطبيق» when the one meant for them is newer than theirs, and saves it in the phone's downloads (no
# browser, so no warning about the server's own certificate). A fixed secret link gives everyone's (to share anywhere).
APP_DIR = DATA_DIR / "app"
APP_SLOTS = ("staged", "pilot", "live")        # uploaded, not offered yet · a trial for the chosen users · everyone's
APP_MAX = 300 * 1024 * 1024
APP_PACKAGE = "app.tg.groups.session"          # (the users' app; another package is kept, but no app offers it)
APK_MIME = "application/vnd.android.package-archive"


def apk_manifest(raw: bytes) -> dict:
    """package, versionName and versionCode from an APK's AndroidManifest.xml (Android's binary XML)."""
    def u16(at): return struct.unpack_from("<H", raw, at)[0]
    def u32(at): return struct.unpack_from("<I", raw, at)[0]
    if len(raw) < 8 or u16(0) != 0x0003:
        raise ValueError("not binary XML")
    strings: list[str] = []
    res_ids: list[int] = []
    at = u16(2)
    while at + 8 <= len(raw):
        kind, head, size = u16(at), u16(at + 2), u32(at + 4)
        if size < 8 or at + size > len(raw):
            raise ValueError("bad chunk")
        if kind == 0x0001:                                    # the strings
            count, flags, start = u32(at + 8), u32(at + 16), u32(at + 20)
            for i in range(count):
                p = at + start + u32(at + head + 4 * i)
                if flags & 0x100:                             # UTF-8: characters, then bytes
                    p += 2 if raw[p] & 0x80 else 1
                    n = raw[p]; p += 1
                    if n & 0x80:
                        n = ((n & 0x7F) << 8) | raw[p]; p += 1
                    strings.append(raw[p:p + n].decode("utf-8", "replace"))
                else:
                    n = u16(p); p += 2
                    if n & 0x8000:
                        n = ((n & 0x7FFF) << 16) | u16(p); p += 2
                    strings.append(raw[p:p + 2 * n].decode("utf-16-le", "replace"))
        elif kind == 0x0180:                                  # the attribute names' resource ids
            res_ids = [u32(at + 8 + 4 * i) for i in range((size - 8) // 4)]
        elif kind == 0x0102:                                  # the first element: <manifest>
            base = at + 16
            first, step, count = u16(base + 8), u16(base + 10), u16(base + 12)
            found = {}
            for i in range(count):
                a = base + first + i * step
                name_i, raw_i, dtype, data = u32(a + 4), u32(a + 8), raw[a + 15], u32(a + 16)
                rid = res_ids[name_i] if name_i < len(res_ids) else 0
                key = {0x0101021B: "versionCode", 0x0101021C: "versionName"}.get(rid) or \
                    (strings[name_i] if name_i < len(strings) else "")
                if key not in ("package", "versionCode", "versionName"):
                    continue
                if raw_i != 0xFFFFFFFF and raw_i < len(strings):
                    found[key] = strings[raw_i]
                elif dtype == 0x03 and data < len(strings):
                    found[key] = strings[data]
                elif dtype in (0x10, 0x11):
                    found[key] = data
            return found
        at += size
    raise ValueError("no <manifest>")


def apk_info(path: Path) -> dict:
    """What an uploaded APK says about itself, or raises ValueError with the reason for the owner."""
    import zipfile
    try:
        with zipfile.ZipFile(path) as archive:
            if archive.getinfo("AndroidManifest.xml").file_size > 4 * 1024 * 1024:
                raise ValueError("manifest too big")
            manifest = archive.read("AndroidManifest.xml")
            has_code = any(name.startswith("classes") and name.endswith(".dex") for name in archive.namelist())
    except Exception:                       # (not a zip, no manifest, a broken or odd one: all the same to the owner)
        raise ValueError("هذا ليس ملف تطبيق أندرويد (APK). اختر ملف ‎.apk‎ الذي بنيته.") from None
    try:
        info = apk_manifest(manifest)
        code = int(info["versionCode"])
    except (ValueError, KeyError, IndexError, TypeError, struct.error):
        raise ValueError("تعذّرت قراءة رقم إصدار التطبيق من الملف. تأكد أنه ملف APK سليم.") from None
    if not info.get("package") or not has_code:
        raise ValueError("ملف التطبيق ناقص. تأكد أنه ملف APK كامل.")
    return {"package": str(info["package"])[:120], "code": code,
            "version": str(info.get("versionName") or code).strip()[:40] or str(code)}


def app_path(slot: str) -> Path:
    return APP_DIR / f"{slot}.apk"


def app_meta(slot: str = "live") -> dict:
    """One of the kept apps (version, code, package, size, sha256, at; a trial's codes), or {} when there is none."""
    meta = read_private_json(APP_DIR / f"{slot}.json") or {}
    return meta if meta.get("sha256") and app_path(slot).is_file() else {}


def app_drop(slot: str) -> None:
    for path in (app_path(slot), APP_DIR / f"{slot}.json"):
        try:
            path.unlink()
        except OSError:
            pass


def app_move(source: str, target: str, **extra) -> dict:
    """(Under LOCK.) The app in one place goes to another (no copy of a big file), with its record."""
    meta = dict(app_meta(source), **extra)
    os.replace(app_path(source), app_path(target))
    write_private_json(APP_DIR / f"{target}.json", meta)
    try:
        (APP_DIR / f"{source}.json").unlink()
    except OSError:
        pass
    return meta


def app_for(code_id: str) -> tuple[dict, str]:
    """The app meant for this user: their trial if they are in one, else everyone's; ({}, "") when there is none."""
    pilot = app_meta("pilot")
    if pilot and code_id in (pilot.get("codes") or []):
        return pilot, "pilot"
    live = app_meta("live")
    return (live, "live") if live else ({}, "")


def app_panel(codes: list) -> dict:
    """The three places as the panel shows them."""
    names = {row.get("id"): row.get("label") or row.get("code") or "" for row in codes}
    out = {}
    for slot in APP_SLOTS:
        meta = app_meta(slot)
        if meta:
            meta = dict(meta, size_text=size_text(int(meta.get("size") or 0)),
                        when=seen_text({"last_seen": int(meta.get("published_at") or meta.get("at") or 0)}))
            if slot == "pilot":
                meta["names"] = [names[code] for code in meta.get("codes") or [] if code in names]
        out[slot] = meta
    return out


def _app_from_first_build() -> None:
    """The first build of this kept one file, offered to everyone (app.apk): it is everyone's."""
    old = APP_DIR / "app.apk"
    if old.is_file() and (APP_DIR / "app.json").is_file() and not app_path("live").is_file():
        try:
            os.replace(old, app_path("live"))
            os.replace(APP_DIR / "app.json", APP_DIR / "live.json")
        except OSError:
            pass


_app_from_first_build()


def app_file_name(meta: dict) -> str:
    version = re.sub(r"[^0-9A-Za-z._-]", "", str(meta.get("version") or ""))[:40]
    return f"BOT-GROB-{version}.apk" if version else "BOT-GROB.apk"


def app_download_link() -> str:
    """The fixed link (it always gives everyone's latest), at the address the apps use."""
    port = "" if LISTEN_PORT == 443 else f":{LISTEN_PORT}"
    return f"https://{public_host()}{port}/{APP_DL}/BOT-GROB.apk"


def size_text(size: int) -> str:
    return f"{size / 1048576:.1f} ميجابايت" if size >= 1048576 else f"{max(1, round(size / 1024))} كيلوبايت"


@app.post(f"/{ADMIN}/app/upload")
def app_upload():
    """«رفع التطبيق»: the APK, checked (an APK whose package and version can be read), kept ready to publish."""
    if not logged_in():
        return redirect(f"/{ADMIN}")
    upload = request.files.get("apk")
    if not upload or not upload.filename:
        flash("bad", "اختر ملف التطبيق (APK).")
        return redirect(f"/{ADMIN}")
    APP_DIR.mkdir(parents=True, exist_ok=True)
    temporary = APP_DIR / f"upload-{secrets.token_hex(6)}.part"
    digest, size = hashlib.sha256(), 0
    try:
        with open(temporary, "wb") as out:
            while True:
                chunk = upload.stream.read(1 << 20)
                if not chunk:
                    break
                size += len(chunk)
                if size > APP_MAX:
                    raise ValueError("ملف التطبيق أكبر من المسموح (٣٠٠ ميجابايت).")
                digest.update(chunk)
                out.write(chunk)
        info = apk_info(temporary)
        live = app_meta("live")
        if live and info["package"] == live.get("package") and info["code"] < int(live.get("code") or 0):
            raise ValueError(f"رقم البناء (versionCode) في هذا الملف {info['code']} أقل من النسخة المنشورة للجميع "
                             f"({live['code']})، فلن يُثبَّت فوقها. ابنِ التطبيق برقم أعلى.")
        with LOCK:
            temporary.replace(app_path("staged"))
            write_private_json(APP_DIR / "staged.json", {**info, "size": size, "sha256": digest.hexdigest(), "at": int(time.time())})
    except ValueError as exc:
        flash("bad", str(exc))
        return redirect(f"/{ADMIN}")
    except OSError:
        flash("bad", "تعذّر حفظ الملف على الخادم. تأكد من وجود مساحة كافية.")
        return redirect(f"/{ADMIN}")
    finally:
        try:
            temporary.unlink()
        except OSError:
            pass
    other = "" if info["package"] == APP_PACKAGE else (
        f" تنبيه: اسم حزمته {info['package']} لا يطابق تطبيق المستخدمين ({APP_PACKAGE})، فلن يعرضه التطبيق عليهم.")
    flash("ok", f"رُفع التطبيق: الإصدار {info['version']} (رقم {info['code']}) وجاهز للنشر. اختر لمن يصل ثم اضغط «نشر التطبيق».{other}")
    return redirect(f"/{ADMIN}")


def app_notice_to(meta: dict, codes: list | None) -> None:
    """A notice that this version is ready: to everyone with the link, or to each of a trial's users."""
    if codes is None:
        add_notice(f"نسخة جديدة من التطبيق ({meta['version']}) جاهزة. افتح التطبيق واضغط «تنزيل التطبيق» في أعلى الصفحة، "
                   f"أو نزّلها من الرابط: {app_download_link()}", "info", "all")
        return
    for code in codes:
        add_notice(f"نسخة تجريبية من التطبيق ({meta['version']}) جاهزة لك. افتح التطبيق واضغط «تنزيل التطبيق» في أعلى الصفحة.",
                   "info", code)


@app.post(f"/{ADMIN}/app/publish")
def app_publish():
    """The uploaded app goes to everyone, or as a trial to the chosen users; with a notice to them if asked."""
    if not logged_in():
        return redirect(f"/{ADMIN}")
    if not told_to_whom():
        return redirect(f"/{ADMIN}")
    some = request.form.get("target") == "some"
    chosen = chosen_codes(request.form.getlist("codes")) if some else None
    if some and not chosen:
        flash("bad", "اختر مستخدمًا واحدًا على الأقل لتصله النسخة التجريبية.")
        return redirect(f"/{ADMIN}")
    with LOCK:
        if not app_meta("staged"):
            flash("bad", "لا يوجد ملف تطبيق مرفوع لنشره. ارفع الملف أولًا.")
            return redirect(f"/{ADMIN}")
        now = int(time.time())
        if some:
            app_drop("pilot")
            meta = app_move("staged", "pilot", published_at=now, codes=chosen)
        else:
            meta = app_move("staged", "live", published_at=now)
            app_drop("pilot")                       # (everyone has it now: a trial before it is over)
    told = request.form.get("notify") == "1"
    if told:
        app_notice_to(meta, chosen)
    if some:
        flash("ok", f"نُشر الإصدار {meta['version']} من التطبيق تجريبيًا لـ {len(chosen)} مستخدم: يظهر لهم زر «تنزيل التطبيق»"
                    f"{' ووصلهم تنبيه' if told else ''}، والباقون يبقون على نسختهم.")
    else:
        flash("ok", f"نُشر الإصدار {meta['version']} من التطبيق للجميع: يظهر زر «تنزيل التطبيق» لكل من نسخته أقدم"
                    f"{'، ووصلهم تنبيه بالرابط' if told else ''}.")
    return redirect(f"/{ADMIN}")


@app.post(f"/{ADMIN}/app/pilot/promote")
def app_pilot_promote():
    if not logged_in():
        return redirect(f"/{ADMIN}")
    with LOCK:
        if not app_meta("pilot"):
            flash("bad", "لا توجد نسخة تجريبية.")
            return redirect(f"/{ADMIN}")
        meta = app_move("pilot", "live", published_at=int(time.time()))
        meta.pop("codes", None)
        write_private_json(APP_DIR / "live.json", meta)
    flash("ok", f"صار الإصدار {meta['version']} من التطبيق للجميع. اضغط «إرسال تنبيه للمستخدمين» ليصلهم الرابط.")
    return redirect(f"/{ADMIN}")


@app.post(f"/{ADMIN}/app/pilot/cancel")
def app_pilot_cancel():
    if not logged_in():
        return redirect(f"/{ADMIN}")
    with LOCK:
        app_drop("pilot")
    flash("ok", "أُلغيت النسخة التجريبية من التطبيق. من نزّلها يبقى عليها.")
    return redirect(f"/{ADMIN}")


@app.post(f"/{ADMIN}/app/pilot/users")
def app_pilot_users():
    if not logged_in():
        return redirect(f"/{ADMIN}")
    chosen = chosen_codes(request.form.getlist("codes"))
    if not chosen:
        flash("bad", "اختر مستخدمًا واحدًا على الأقل، أو اضغط «إلغاء التجريبي».")
        return redirect(f"/{ADMIN}")
    with LOCK:
        meta = app_meta("pilot")
        if not meta:
            flash("bad", "لا توجد نسخة تجريبية.")
            return redirect(f"/{ADMIN}")
        meta["codes"] = chosen
        write_private_json(APP_DIR / "pilot.json", meta)
    flash("ok", f"تصل النسخة التجريبية الآن إلى {len(chosen)} مستخدم.")
    return redirect(f"/{ADMIN}")


@app.post(f"/{ADMIN}/app/notify")
def app_notify():
    """«إرسال تنبيه»: a notice to all users that everyone's version is ready, with its link."""
    if not logged_in():
        return redirect(f"/{ADMIN}")
    meta = app_meta("live")
    if not meta:
        flash("bad", "انشر التطبيق للجميع أولًا.")
        return redirect(f"/{ADMIN}")
    app_notice_to(meta, None)
    flash("ok", f"أُرسل لكل المستخدمين تنبيه بالإصدار {meta['version']} ورابطه.")
    return redirect(f"/{ADMIN}")


@app.get(f"/{APP_DL}/<name>")
def app_public_download(name):
    """The fixed link to everyone's latest app, for a browser (any name after it gives the same file)."""
    meta = app_meta("live")
    if not meta:
        return "لا يوجد تطبيق منشور بعد.", 404
    return send_file(app_path("live"), mimetype=APK_MIME, as_attachment=True, download_name=app_file_name(meta),
                     conditional=True, max_age=0)


@app.post(f"/{ADMIN}/script/upload")
def script_upload():
    """Stage an uploaded script (and content), checked, ready for «نشر التحديث»."""
    if not logged_in():
        return redirect(f"/{ADMIN}")
    gg = request.files.get("gg")
    content = request.files.get("content")
    if not gg or not gg.filename:
        flash("bad", "اختر ملف السكربت (gg.py / script_original.py).")
        return redirect(f"/{ADMIN}")
    gg_raw = gg.read(SCRIPT_GG_MAX + 1)
    if len(gg_raw) > SCRIPT_GG_MAX:
        flash("bad", "ملف السكربت أكبر من المسموح (٨ ميجابايت).")
        return redirect(f"/{ADMIN}")
    problem, _ = check_script(gg_raw, "السكربت", want_version=True)
    if problem:
        flash("bad", problem)
        return redirect(f"/{ADMIN}")
    live_version = highest_published_version()
    version = (request.form.get("version") or "").strip().translate(str.maketrans("٠١٢٣٤٥٦٧٨٩٫", "0123456789."))
    if not version:
        version = next_version(live_version)
    if not VERSION_FORM.match(version):
        flash("bad", "رقم الإصدار غير صحيح. اكتبه أرقامًا ونقاطًا فقط، مثل 1.1")
        return redirect(f"/{ADMIN}")
    if live_version and version_tuple(version) <= version_tuple(live_version):
        flash("bad", f"رقم الإصدار يجب أن يكون أعلى من آخر إصدار منشور ({live_version})، وإلا لن يظهر التحديث للمستخدمين. "
                     f"مثلًا: {next_version(live_version)}")
        return redirect(f"/{ADMIN}")
    gg_raw = stamp_version(gg_raw, version)
    content_raw = b""
    if content and content.filename:
        content_raw = content.read(SCRIPT_CONTENT_MAX + 1)
        if len(content_raw) > SCRIPT_CONTENT_MAX:
            flash("bad", "ملف content.py أكبر من المسموح (٤ ميجابايت).")
            return redirect(f"/{ADMIN}")
        problem, _ = check_script(content_raw, "content.py", want_version=False)
        if problem:
            flash("bad", problem)
            return redirect(f"/{ADMIN}")
    with LOCK:
        SCRIPT_DIR.mkdir(parents=True, exist_ok=True)
        (SCRIPT_DIR / "staged-gg.py").write_bytes(gg_raw)
        meta = {"version": version, "sha256": hashlib.sha256(gg_raw).hexdigest(),
                "size": len(gg_raw), "at": int(time.time()), "has_content": bool(content_raw)}
        if content_raw:
            (SCRIPT_DIR / "staged-content.py").write_bytes(content_raw)
            meta["content_sha256"] = hashlib.sha256(content_raw).hexdigest()
        else:
            try:
                (SCRIPT_DIR / "staged-content.py").unlink()
            except OSError:
                pass
        write_private_json(SCRIPT_DIR / STAGED_META, meta)
    flash("ok", f"رُفع السكربت (الإصدار {version}) وجاهز للنشر. اضغط «نشر التحديث» ليصل إلى المستخدمين.")
    return redirect(f"/{ADMIN}")


def told_to_whom() -> bool:
    """Whether the choice «كل المستخدمين / مستخدمون أختارهم» arrived: without it nothing is published (never «everyone»)."""
    if request.form.get("target") in ("all", "some"):
        return True
    flash("bad", "لم يصل اختيار من يصله الإصدار، فلم يُنشر شيء. اختر من يصله ثم أعد النشر.")
    return False


@app.post(f"/{ADMIN}/script/publish")
def script_publish():
    """Make the staged script the one the apps download: everyone's, or a trial for the chosen users."""
    if not logged_in():
        return redirect(f"/{ADMIN}")
    if not told_to_whom():
        return redirect(f"/{ADMIN}")
    some = request.form.get("target") == "some"
    auto = request.form.get("auto") == "1"            # («تثبيت تلقائي»: no «تحديث» button, it installs itself)
    with LOCK:
        staged = load_script_meta(STAGED_META)
        if not staged.get("version") or not (SCRIPT_DIR / "staged-gg.py").is_file():
            flash("bad", "لا يوجد سكربت مرفوع لنشره. ارفع الملف أولًا.")
            return redirect(f"/{ADMIN}")
        if some:
            chosen = chosen_codes(request.form.getlist("codes"))
            if not chosen:
                flash("bad", "اختر مستخدمًا واحدًا على الأقل ليصله الإصدار التجريبي.")
                return redirect(f"/{ADMIN}")
            shutil.copy2(SCRIPT_DIR / "staged-gg.py", SCRIPT_DIR / "pilot-gg.py")
            if staged.get("has_content") and (SCRIPT_DIR / "staged-content.py").is_file():
                shutil.copy2(SCRIPT_DIR / "staged-content.py", SCRIPT_DIR / "pilot-content.py")
            else:
                remove_script_files("pilot-content.py")
            write_private_json(SCRIPT_DIR / PILOT_META, dict(staged, published_at=int(time.time()), codes=chosen, auto=auto))
            flash("ok", f"نُشر الإصدار {staged['version']} تجريبيًا لـ {len(chosen)} مستخدم. "
                        + ("يُثبَّت عندهم تلقائيًا خلال دقائق، بعد انتهاء مهامهم الجارية" if auto else
                           "يظهر لهم زر «تحديث» خلال دقيقة تقريبًا") + "، والباقون يبقون على الإصدار الحالي.")
            return redirect(f"/{ADMIN}")
        shutil.copy2(SCRIPT_DIR / "staged-gg.py", SCRIPT_DIR / "gg.py")
        if staged.get("has_content") and (SCRIPT_DIR / "staged-content.py").is_file():
            shutil.copy2(SCRIPT_DIR / "staged-content.py", SCRIPT_DIR / "content.py")
        else:
            try:
                (SCRIPT_DIR / "content.py").unlink()
            except OSError:
                pass
        staged["published_at"] = int(time.time())
        staged["auto"] = auto
        write_private_json(SCRIPT_DIR / SCRIPT_META, staged)
        remove_script_files("pilot-gg.py", "pilot-content.py", PILOT_META)      # (everyone has a newer one now)
    flash("ok", f"نُشر الإصدار {staged['version']}. " + ("يُثبَّت عند المستخدمين تلقائيًا خلال دقائق، بعد انتهاء مهامهم الجارية."
                                                          if auto else "يظهر للمستخدمين زر «تحديث» خلال دقيقة تقريبًا، أو عند فتح الصفحة."))
    return redirect(f"/{ADMIN}")


@app.post(f"/{ADMIN}/script/pilot/promote")
def script_pilot_promote():
    """The trial version goes to everyone."""
    if not logged_in():
        return redirect(f"/{ADMIN}")
    with LOCK:
        pilot = pilot_meta()
        if not pilot:
            flash("bad", "لا يوجد إصدار تجريبي.")
            return redirect(f"/{ADMIN}")
        shutil.copy2(SCRIPT_DIR / "pilot-gg.py", SCRIPT_DIR / "gg.py")
        if pilot.get("has_content") and (SCRIPT_DIR / "pilot-content.py").is_file():
            shutil.copy2(SCRIPT_DIR / "pilot-content.py", SCRIPT_DIR / "content.py")
        else:
            remove_script_files("content.py")
        live = {key: value for key, value in pilot.items() if key != "codes"}
        live["published_at"] = int(time.time())
        write_private_json(SCRIPT_DIR / SCRIPT_META, live)
        remove_script_files("pilot-gg.py", "pilot-content.py", PILOT_META)
    flash("ok", f"نُشر الإصدار {pilot['version']} لكل المستخدمين. " + ("يُثبَّت عندهم تلقائيًا خلال دقائق، بعد انتهاء مهامهم الجارية."
                                                                        if pilot.get("auto") else "يظهر لهم زر «تحديث» خلال دقيقة تقريبًا."))
    return redirect(f"/{ADMIN}")


@app.post(f"/{ADMIN}/script/auto")
def script_auto():
    """«تثبيت تلقائي» on or off for the version published to everyone, or for the trial one."""
    if not logged_in():
        return redirect(f"/{ADMIN}")
    which = "pilot" if request.form.get("which") == "pilot" else "live"
    on = request.form.get("auto") == "1"
    with LOCK:
        meta = pilot_meta() if which == "pilot" else load_script_meta(SCRIPT_META)
        if not meta.get("version"):
            flash("bad", "لا يوجد إصدار منشور بعد.")
            return redirect(f"/{ADMIN}")
        meta["auto"] = on
        write_private_json(SCRIPT_DIR / (PILOT_META if which == "pilot" else SCRIPT_META), meta)
    who = "من اخترتهم في التجربة" if which == "pilot" else "كل مستخدم نسخته أقدم"
    flash("ok", f"يُثبَّت الإصدار {meta['version']} الآن تلقائيًا عند {who}، خلال دقائق وبعد انتهاء مهامهم الجارية، دون زر «تحديث»."
          if on else f"أُوقف التثبيت التلقائي للإصدار {meta['version']}: يظهر زر «تحديث» بدلًا منه.")
    return redirect(f"/{ADMIN}")


@app.post(f"/{ADMIN}/script/pilot/cancel")
def script_pilot_cancel():
    """No one is offered the trial version any more (those who installed it keep it)."""
    if not logged_in():
        return redirect(f"/{ADMIN}")
    with LOCK:
        remove_script_files("pilot-gg.py", "pilot-content.py", PILOT_META)
    flash("ok", "أُلغي الإصدار التجريبي. من حدّث إليه يبقى على نسخته حتى يُنشر إصدار أعلى للجميع، والباقون على الإصدار المنشور للجميع.")
    return redirect(f"/{ADMIN}")


@app.post(f"/{ADMIN}/script/pilot/users")
def script_pilot_users():
    """Change who gets the trial version."""
    if not logged_in():
        return redirect(f"/{ADMIN}")
    with LOCK:
        pilot = pilot_meta()
        if not pilot:
            flash("bad", "لا يوجد إصدار تجريبي.")
            return redirect(f"/{ADMIN}")
        chosen = chosen_codes(request.form.getlist("codes"))
        if not chosen:
            flash("bad", "اختر مستخدمًا واحدًا على الأقل، أو ألغِ الإصدار التجريبي.")
            return redirect(f"/{ADMIN}")
        pilot["codes"] = chosen
        write_private_json(SCRIPT_DIR / PILOT_META, pilot)
    flash("ok", f"صار الإصدار التجريبي {pilot['version']} يصل لـ {len(chosen)} مستخدم.")
    return redirect(f"/{ADMIN}")


# ----------------------------------------------------------------------------- the app API (link protocol)
def api_ok(**data):
    return jsonify(ok=True, **data)


def api_err(message: str, status: int = 200):
    return jsonify(ok=False, error=message), status


@app.post(f"/{API}/activate")
def api_activate():
    body = request.get_json(silent=True) or {}
    device = re.sub(r"[^A-Za-z0-9]", "", str(body.get("device") or ""))[:64]
    if not device:
        return api_err("لم يصل معرّف الجهاز. حدّث التطبيق.")
    row = find_code(body.get("code"))
    if not row:
        return api_err("الرمز غير معروف. تأكد منه وأعد المحاولة.")
    if not row.get("active"):
        return api_err("هذا الرمز موقوف.")
    with LOCK:
        codes = load_codes()
        target = next((item for item in codes if item.get("id") == row["id"]), None)
        if target is None:
            return api_err("الرمز غير معروف.")
        if one_device() and target.get("bound_device") and target["bound_device"] != device:
            return api_err("هذا الرمز مُستخدم على جهاز آخر، ويعمل على جهاز واحد فقط.")
        add_device(target, device)
        target["last_seen"] = int(time.time())
        save_codes(codes)
    engine, _, _, _ = active_engine()
    return api_ok(token=make_token(row["id"], device), engine=engine or "none", move_key=SECRETS.get("move_public", ""), bot=bot_on(row))


def signed_in(row: dict, device: str):
    """The answer for a phone that may come in (as for a code): its token."""
    engine, _, _, _ = active_engine()
    return api_ok(token=make_token(row["id"], device), engine=engine or "none", move_key=SECRETS.get("move_public", ""),
                  pay=pay_of(row), balance=round(balance_of(row), 4), bot=bot_on(row))


def _device_of(body: dict) -> str:
    return re.sub(r"[^A-Za-z0-9]", "", str(body.get("device") or ""))[:64]


@app.post(f"/{API}/register")
def api_register():
    """A new account made in the app: a user like any other, bound to this phone, paying in advance («مسبق»). One account
    per phone: a phone that made one (still there) is told to sign in with it."""
    body = request.get_json(silent=True) or {}
    device = _device_of(body)
    phone = phone_of(body)
    name = str(body.get("user") or "").strip()
    password = str(body.get("password") or "")
    if not device:
        return api_err("لم يصل معرّف الجهاز. حدّث التطبيق.")
    if not ACCOUNT_NAME.match(name):
        return api_err("اسم المستخدم من 3 إلى 24 حرفًا أو رقمًا، بلا مسافات (يُسمح بـ _ و . و -).")
    if not 6 <= len(password) <= 128:
        return api_err("كلمة السر 6 أحرف على الأقل.")
    with LOCK:
        codes = load_codes()
        taken = account_row(codes, name) is not None
        made = account_made_on(codes, phone)
    if made:
        return api_err(f"أُنشئ على هذا الجوال حساب من قبل باسم «{(made.get('account') or {}).get('user') or made.get('label')}». "
                       "سجّل الدخول به. لكل جوال حساب واحد.")
    if chat_reserved(name):
        return api_err("هذا الاسم محجوز. اختر اسمًا آخر.")
    if chat_name_taken(name):
        return api_err("اسم المستخدم مأخوذ. اختر اسمًا آخر.")
    if taken:
        return api_err("اسم المستخدم مأخوذ. اختر اسمًا آخر.")
    if not signup_allowed():
        return api_err("حسابات كثيرة من هذه الشبكة. حاول بعد ساعة.")
    stored = account_pw_hash(password)
    with LOCK:
        codes = load_codes()
        if account_row(codes, name) is not None:
            return api_err("اسم المستخدم مأخوذ. اختر اسمًا آخر.")
        if account_made_on(codes, phone):
            return api_err("أُنشئ على هذا الجوال حساب من قبل. سجّل الدخول به. لكل جوال حساب واحد.")
        now = int(time.time())
        gift = take_welcome(codes, device, phone)
        waits = not phone and load_welcome() > 0 and not any(device in devices_of(row) for row in codes)
        row = {"id": secrets.token_hex(8), "code": make_code(), "label": name, "active": True, "created": now,
               "last_seen": now, "bound_device": device, "pay": PAY_PREPAID, "balance": gift,
               "ledger": [{"at": now, "amount": gift, "note": WELCOME_NOTE, "after": gift}] if gift else [],
               "account": {"user": name, "pw": stored, "at": now}, **({"hw": phone} if phone else {}),
               **({"welcome_pending": now} if waits else {})}
        codes.insert(0, row)
        save_codes(codes)
        if gift:
            ledger_add(row["id"], [balance_entry("gift", gift, gift, WELCOME_NOTE, now)])
    return signed_in(row, device)


@app.post(f"/{API}/login")
def api_login():
    """Sign in with an account's name and password (on the phone it is bound to, as a code is)."""
    body = request.get_json(silent=True) or {}
    device = _device_of(body)
    name = str(body.get("user") or "").strip()
    password = str(body.get("password") or "")
    if not device:
        return api_err("لم يصل معرّف الجهاز. حدّث التطبيق.")
    key = account_key(name)
    if not key or not password:
        return api_err("أدخل اسم المستخدم وكلمة السر.")
    if signin_blocked(key):
        return api_err("محاولات دخول كثيرة. حاول بعد 15 دقيقة.")
    with LOCK:
        row = account_row(load_codes(), name)
    if not account_pw_ok(password, (row.get("account") or {}).get("pw") if row else _NO_ONE) or row is None:
        signin_failed(key)
        return api_err("اسم المستخدم أو كلمة السر غير صحيحة.")
    if not row.get("active"):
        return api_err("هذا الحساب موقوف.")
    with LOCK:
        codes = load_codes()
        target = next((item for item in codes if item.get("id") == row["id"]), None)
        if target is None:
            return api_err("الحساب غير موجود.")
        if one_device() and target.get("bound_device") and target["bound_device"] != device:
            return api_err("هذا الحساب مُستخدم على جهاز آخر، ويعمل على جهاز واحد فقط.")
        add_device(target, device)
        target["last_seen"] = int(time.time())
        save_codes(codes)
    return signed_in(target, device)


WELCOME_CLAIM_DAYS = 3


@app.post(f"/{API}/welcome-claim")
def api_welcome_claim():
    """An account made on the first-run page of an older app (it could not say which phone it was on): its script,
    which can, names the phone now, once. It gets the trial balance only as a new account would: the first account
    made on that phone, on a phone that never had it, within WELCOME_CLAIM_DAYS of being made."""
    body = request.get_json(silent=True) or {}
    row = code_from_token(body.get("token"))
    if not row:
        return api_err("انتهت صلاحية الدخول أو أوقِف الرمز أو نُقل لجهاز آخر. أعد إدخال الرمز.", 200)
    phone = phone_of(body)
    gift = 0.0
    with LOCK:
        codes = load_codes()
        target = next((item for item in codes if item.get("id") == row["id"]), None)
        pending = int((target or {}).get("welcome_pending") or 0)
        if target is None or not pending or not phone:
            return api_ok(gift=0)
        target.pop("welcome_pending", None)
        others = [item for item in codes if item is not target]
        if time.time() - pending <= WELCOME_CLAIM_DAYS * 86400 and not account_made_on(others, phone):
            target["hw"] = phone                     # (this phone's one account)
            gift = take_welcome(others, target.get("bound_device") or "", phone)
            if gift:
                target["balance"] = round(balance_of(target) + gift, 4)
                ledger = target.get("ledger") if isinstance(target.get("ledger"), list) else []
                ledger.insert(0, {"at": int(time.time()), "amount": gift, "note": WELCOME_NOTE, "after": round(target["balance"], 2)})
                target["ledger"] = ledger[:LEDGER_KEEP]
                ledger_add(target["id"], [balance_entry("gift", gift, target["balance"], WELCOME_NOTE)])
        save_codes(codes)
        balance = round(balance_of(target), 4)
    return api_ok(gift=gift, balance=balance)


@app.post(f"/{API}/check")
def api_check():
    body = request.get_json(silent=True) or {}
    row = code_from_token(body.get("token"))
    return api_ok(active=bool(row), move_key=SECRETS.get("move_public", ""), bot=bot_on(row))


@app.post(f"/{API}/usage")
def api_usage():
    """The app's page shows these at its top: the comments written for this code and their cost, in all and by
    X account (kept here, so they stay when the app is installed again)."""
    body = request.get_json(silent=True) or {}
    row = code_from_token(body.get("token"))
    if not row:
        return api_err("انتهت صلاحية الدخول أو أوقِف الرمز أو نُقل لجهاز آخر. أعد إدخال الرمز.", 200)
    group_choice(row["id"], body.get("group_log"))
    return api_ok(**usage_by_account(row["id"], row), pay=pay_of(row), balance=round(balance_of(row), 4), payment=public_payment(),
                  group_log=groups_on(), bot_log=True, bot=bot_on(row))


@app.post(f"/{API}/topup")
def api_topup():
    """«شحن رصيد»: a user's Binance Pay transfer (its amount and Order ID). With the owner's key, checked in the owner's
    Binance Pay history and, when it is there, the balance topped up at once; without one: «manual» (the app sends it
    to «رسائل العملاء»)."""
    body = request.get_json(silent=True) or {}
    row = code_from_token(body.get("token"))
    if not row:
        return api_err("انتهت صلاحية الدخول أو أوقِف الرمز أو نُقل لجهاز آخر. أعد إدخال الرمز.", 200)
    amount = topup_amount(body.get("amount"))
    typed = str(body.get("order_id") or "").strip()[:80]
    if not 0 < amount <= TOPUP_MAX:
        return api_err("اكتب المبلغ الذي حوّلته بالدولار.")
    if len(_tx_key(typed)) < 6:
        return api_err("اكتب رقم العملية (Order ID) من تفاصيل التحويل في Binance.")
    settings = load_binance()
    if not (settings["key"] and settings["secret"]) or binance_blocked(settings):
        return api_ok(manual=True)
    now = time.time()
    with LOCK:
        tries = [at for at in _topup_tries.get(row["id"], []) if now - at < 3600]
        if len(tries) >= TOPUP_TRIES_PER_HOUR:
            return api_err("محاولات كثيرة خلال ساعة. انتظر قليلًا ثم أعد المحاولة.")
        _topup_tries[row["id"]] = tries + [now]
        if topup_used(load_topups(), [typed]):
            return api_err("رقم العملية هذا استُخدم من قبل لشحن رصيد.")
    try:
        found, seen = binance_find(settings["key"], settings["secret"], typed)
    except BinanceError as exc:
        # (not lost: the request goes to the owner, who checks it by hand)
        print(f"شحن رصيد: تعذّر التحقق من Binance، يُرسل للمالك: {exc}", flush=True)
        if exc.restricted:
            binance_mark_blocked(True)
        return api_ok(manual=True)
    came = _tx_amount(found or {})                  # (positive: received; negative: the owner sent it)
    coin = str((found or {}).get("currency") or "").upper()
    if not found or came <= 0:
        # (for the owner: the received transfers of that amount, with both their numbers, to compare with the receipt)
        alike = {tuple(topup_ids(tx)): tx for tx in seen if _tx_amount(tx) > 0 and abs(_tx_amount(tx) - amount) <= 0.01}
        print(f"شحن رصيد: لم يُعثر على رقم العملية {typed} ({money(amount)}) في {len(seen)} عملية لـ "
              f"{row.get('label') or row['id']}"
              + ("؛ الواردة بالمبلغ نفسه: " + "، ".join(" / ".join(ids) for ids in list(alike)[:5]) if alike else ""),
              flush=True)
        return api_err("لم يُعثر على هذا التحويل بعد. تأكد من رقم العملية، أو انتظر دقيقة ثم أعد المحاولة.")
    if coin not in TOPUP_COINS:
        return api_err(f"التحويل بعملة {coin}، والمقبول: {'، '.join(TOPUP_COINS)}.")
    received = round(came, 2)
    if abs(received - amount) > 0.01:
        return api_err("المبلغ الذي كتبته لا يطابق مبلغ هذا التحويل.")
    ids = topup_ids(found) or [typed]
    tx_id = str(found.get("transactionId") or ids[0])                # (kept as used under it, with its other numbers)
    shown = str(found.get("orderId") or typed)                       # (the number on the user's receipt)
    with LOCK:
        topups = load_topups()
        if topup_used(topups, ids):
            return api_err("رقم العملية هذا استُخدم من قبل لشحن رصيد.")
        codes = load_codes()
        target = next((item for item in codes if item.get("id") == row["id"]), None)
        if target is None:
            return api_err("المستخدم غير موجود.")
        target["balance"] = round(balance_of(target) + received, 4)
        ledger = target.get("ledger") if isinstance(target.get("ledger"), list) else []
        ledger.insert(0, {"at": int(now), "amount": received, "note": f"Binance Pay · {shown[-8:]}",
                          "after": round(target["balance"], 2)})
        target["ledger"] = ledger[:LEDGER_KEEP]
        save_codes(codes)
        ledger_add(target["id"], [balance_entry("topup", received, target["balance"], f"Binance Pay · {shown} ({coin})", int(now))])
        topups["used"][tx_id] = {"code_id": row["id"], "amount": received, "coin": coin, "at": int(now), "ids": ids}
        write_private_json(TOPUPS_PATH, {"version": 1, **topups})
        support = load_support()
        support["seq"] += 1
        support["items"].insert(0, {"id": support["seq"], "code_id": row["id"], "label": row.get("label") or "",
                                    "text": f"شُحن رصيده تلقائيًا عبر Binance Pay: {money(received)} ({coin}).\nرقم العملية: {shown}",
                                    "files": [], "meta": {}, "at": int(now), "read": False, "replies": [], "kind": "topup",
                                    "handled": {"at": int(now), "amount": received, "auto": True}})
        del support["items"][SUPPORT_MAX:]
        save_support(support)
        balance, pay = target["balance"], pay_of(target)
    print(f"شحن رصيد عبر Binance Pay: {money(received)} لـ {row.get('label') or row['id']}", flush=True)
    return api_ok(credited=received, balance=round(balance, 4), pay=pay)


@app.post(f"/{API}/task-start")
def api_task_start():
    """A task is about to start (a new one, a retry, or one whose turn came). A «مسبق» user's task with paid services
    needs at least the cheapest of them in the balance; then it gets its pass and goes on to its end."""
    body = request.get_json(silent=True) or {}
    row = code_from_token(body.get("token"))
    if not row:
        return api_err("انتهت صلاحية الدخول أو أوقِف الرمز أو نُقل لجهاز آخر. أعد إدخال الرمز.", 200)
    if body.get("bot") is True and not bot_on(row):       # («البوت» asks as it starts, and before each round it takes on)
        return api_err(BOT_OFF)
    touch_activity(row["id"])
    base = load_prices()
    prices = prices_for(row, base)                  # (this user's free services cost them nothing)
    services = [name for name in body.get("services") if name in SERVICES] if isinstance(body.get("services"), list) else []
    paid = [prices[name] for name in services if prices[name] > 0]
    balance = balance_of(row)
    if pay_of(row) == PAY_PREPAID and paid and balance + 1e-9 < min(paid):
        return api_err(f"رصيدك {money(balance)} لا يكفي لبدء مهمة جديدة. قم بشحن رصيدك.")
    return api_ok(**{"pass": make_task_pass(row["id"]), "pay": pay_of(row), "balance": round(balance, 4), "prices": prices,
                     "free": free_for_app(row, base), "pace": load_pace(), "group_log": groups_on(), "bot_log": True, "bot": bot_on(row)})


@app.post(f"/{API}/charge")
def api_charge():
    """The app's successful reposts, likes and bookmarks: counted at today's prices, and a «مسبق» user's balance pays
    for them. Answers how this user pays now, the balance and the prices."""
    body = request.get_json(silent=True) or {}
    row = code_from_token(body.get("token"))
    if not row:
        return api_err("انتهت صلاحية الدخول أو أوقِف الرمز أو نُقل لجهاز آخر. أعد إدخال الرمز.", 200)
    items = body.get("items") if isinstance(body.get("items"), list) else []
    items = [item for item in items[:500] if isinstance(item, dict)]
    if items:
        touch_activity(row["id"])
    base = load_prices()
    prices = prices_for(row, base)                  # (counted, at 0, when free for this user)
    charged: list = []
    cost = record_actions(row["id"], items, prices, charged) if items else 0.0
    with LOCK:
        codes = load_codes()
        target = next((item for item in codes if item.get("id") == row["id"]), None) or row
        prepaid = pay_of(target) == PAY_PREPAID
        running = balance_of(target)
        now = int(time.time())
        for entry in charged:                       # («سجل الرصيد»: each, with the balance it left)
            running = round(running + entry["amount"], 4)
            entry.update(at=now, after=running if prepaid else None, pay=pay_of(target))
        if cost > 0 and prepaid:
            target["balance"] = round(balance_of(target) - cost, 4)
            save_codes(codes)
        ledger_add(row["id"], charged)
    return api_ok(pay=pay_of(target), balance=round(balance_of(target), 4), prices=prices, free=free_for_app(row, base),
                  charged=cost)


@app.post(f"/{API}/ledger")
def api_ledger():
    """«سجل الرصيد» for the app's balance window: this user's own, a page at a time (newest first)."""
    body = request.get_json(silent=True) or {}
    row = code_from_token(body.get("token"))
    if not row:
        return api_err("انتهت صلاحية الدخول أو أوقِف الرمز أو نُقل لجهاز آخر. أعد إدخال الرمز.", 200)
    return api_ok(pay=pay_of(row), balance=round(balance_of(row), 4), **ledger_page(row["id"], str(body.get("before") or "")))


MY_STATS_KEEP = ("range", "kind", "tz", "now", "edges", "series", "spent_by", "hours")


@app.post(f"/{API}/my-stats")
def api_my_stats():
    """«إحصائياتي» in the app: this user's own numbers for a period (and the one before it to compare with), from the
    analytics store, with their X accounts, prices and balance. Nothing of any other user, nor the owner's own notes
    on this one (its label)."""
    body = request.get_json(silent=True) or {}
    row = code_from_token(body.get("token"))
    if not row:
        return api_err("انتهت صلاحية الدخول أو أوقِف الرمز أو نُقل لجهاز آخر. أعد إدخال الرمز.", 200)
    try:
        tz = int(body.get("tz") or 0)
    except (TypeError, ValueError):
        tz = 0
    data = analytics_query(str(body.get("range") or "30d"), tz, user=row["id"])
    info = data.get("user") or {}
    if info.get("id") != row["id"]:                  # (never everyone's numbers in place of the user's)
        return api_err("الإحصائيات غير متاحة الآن. حاول بعد قليل.")
    mine = lambda part: {key: value for key, value in part.items() if key not in ("active", "new")} if part else None
    return api_ok(**{key: data[key] for key in MY_STATS_KEEP}, totals=mine(data["totals"]), before=mine(data["before"]),
                  since=data.get("first"), pay=info["pay"], balance=info["balance"], created=info["created"],
                  last=info["last"], free=info["free"], prices=prices_for(row), accounts=info["accounts"],
                  accounts_n=info["accounts_n"])


@app.post(f"/{API}/stats")
def api_stats():
    """The app's numbers (as at the top of its page) for each of its X accounts, for the owner to see."""
    body = request.get_json(silent=True) or {}
    row = code_from_token(body.get("token"))
    if not row:
        return api_err("انتهت صلاحية الدخول أو أوقِف الرمز أو نُقل لجهاز آخر. أعد إدخال الرمز.", 200)
    accounts = body.get("accounts")
    if not isinstance(accounts, list):
        return api_err("لم تصل الأرقام.")
    save_acts_of(row["id"], accounts, read_token(body.get("token"))[1], row.get("bound_device") or "")
    return api_ok()


@app.post(f"/{API}/support-file")
def api_support_file():
    """One picture or short video for a message about to be sent; answers its file number for that message."""
    body = request.get_json(silent=True) or {}
    row = code_from_token(body.get("token"))
    if not row:
        return api_err("انتهت صلاحية الدخول أو أوقِف الرمز أو نُقل لجهاز آخر. أعد إدخال الرمز.", 200)
    raw = body.get("data")
    if not isinstance(raw, str) or not raw:
        return api_err("لم يصل الملف.")
    if len(raw) > SUPPORT_VIDEO_MAX * 4 // 3 + 8:
        return api_err("الملف أكبر من المسموح (الفيديو حتى ٢٥ ميجابايت، والصورة حتى ٨).")
    try:
        data = base64.b64decode(raw, validate=True)
    except ValueError:
        return api_err("وصل الملف تالفًا. أعد المحاولة.")
    mime, ext = sniff_media(data)
    if not mime:
        return api_err("نوع الملف غير مدعوم. أرفق صورة (JPG أو PNG) أو فيديو (MP4).")
    if len(data) > (SUPPORT_IMAGE_MAX if mime.startswith("image/") else SUPPORT_VIDEO_MAX):
        return api_err("الملف أكبر من المسموح (الفيديو حتى ٢٥ ميجابايت، والصورة حتى ٨).")
    prune_support_pending()
    file_id = secrets.token_hex(12)
    folder = _support_pending_dir()
    (folder / f"{file_id}.{ext}").write_bytes(data)
    name = re.sub(r"[\x00-\x1f/\\]", "", str(body.get("name") or ""))[:80]
    write_private_json(folder / f"{file_id}.json", {"code_id": row["id"], "type": mime, "ext": ext, "name": name,
                                                    "size": len(data)})
    return api_ok(file=file_id)


@app.post(f"/{API}/support")
def api_support():
    """A message from a user's app (its «مساعدة» button), naming the files it sent before."""
    body = request.get_json(silent=True) or {}
    row = code_from_token(body.get("token"))
    if not row:
        return api_err("انتهت صلاحية الدخول أو أوقِف الرمز أو نُقل لجهاز آخر. أعد إدخال الرمز.", 200)
    text = str(body.get("text") or "").strip()[:SUPPORT_TEXT_MAX]
    ids = body.get("files") if isinstance(body.get("files"), list) else []
    ids = [str(item) for item in ids if re.fullmatch(r"[0-9a-f]{24}", str(item))][:SUPPORT_FILES_MAX]
    if not text and not ids:
        return api_err("اكتب وصف المشكلة.")
    meta = body.get("meta") if isinstance(body.get("meta"), dict) else {}
    meta = {key: str(meta.get(key) or "")[:limit] for key, limit in
            (("version", 40), ("device", 300), ("accounts", 300), ("log", 12000))}
    now = int(time.time())
    folder = _support_pending_dir()
    with LOCK:
        data = load_support()
        recent = sum(1 for item in data["items"] if item.get("code_id") == row["id"] and now - int(item.get("at") or 0) < 3600)
        if recent >= SUPPORT_PER_HOUR:
            return api_err("أرسلت رسائل كثيرة خلال ساعة. انتظر قليلًا ثم أعد الإرسال.")
        files = []
        for file_id in ids:
            info = read_private_json(folder / f"{file_id}.json") or {}
            if info.get("code_id") != row["id"]:
                continue
            source = folder / f"{file_id}.{info.get('ext')}"
            if source.is_file():
                files.append((source, info))
        data["seq"] += 1
        message_id = data["seq"]
        target = SUPPORT_DIR / str(message_id)
        target.mkdir(parents=True, exist_ok=True)
        stored = []
        for index, (source, info) in enumerate(files):
            name = f"{index + 1}.{info.get('ext')}"
            shutil.move(str(source), str(target / name))
            try:
                (folder / f"{source.stem}.json").unlink()
            except OSError:
                pass
            stored.append({"stored": name, "type": info.get("type"), "name": info.get("name") or "",
                           "size": int(info.get("size") or 0)})
        data["items"].insert(0, light_support({"id": message_id, "code_id": row["id"], "label": row.get("label") or "",
                                               "text": text, "files": stored, "meta": meta, "at": now, "read": False,
                                               "replies": [], "kind": "topup" if body.get("kind") == "topup" else "help"}))
        dropped = data["items"][SUPPORT_MAX:]
        del data["items"][SUPPORT_MAX:]
        save_support(data)
    for item in dropped:
        shutil.rmtree(SUPPORT_DIR / str(item.get("id")), ignore_errors=True)
    return api_ok(id=message_id)


@app.post(f"/{API}/failure")
def api_failure():
    """A failure in this app (sent by itself, without asking the user): what failed, and that account's log."""
    body = request.get_json(silent=True) or {}
    row = code_from_token(body.get("token"))
    if not row:
        return api_err("انتهت صلاحية الدخول أو أوقِف الرمز أو نُقل لجهاز آخر. أعد إدخال الرمز.", 200)
    report = body.get("report") if isinstance(body.get("report"), dict) else {}
    text = lambda key, limit: str(report.get(key) or "")[:limit]
    failed = [str(line)[:300] for line in (report.get("failed") or []) if isinstance(line, (str, int, float))][:50]
    summary = report.get("summary") if isinstance(report.get("summary"), dict) else {}
    summary = {key: int(summary[key]) for key in ("requested", "done", "failed")
               if key in summary and str(summary[key]).isdigit()}
    now = int(time.time())
    with LOCK:
        data = load_failures()
        recent = sum(1 for item in data["items"] if item.get("code_id") == row["id"] and now - int(item.get("at") or 0) < 3600)
        if recent >= FAILURES_PER_HOUR:
            return api_ok(kept=False)          # (too many this hour: dropped, the app does not send it again)
        data["seq"] += 1
        data["items"].insert(0, light_failure({
            "id": data["seq"], "code_id": row["id"], "label": row.get("label") or "", "at": now, "read": False,
            "kind": text("kind", 20), "title": text("title", 200), "message": text("message", 1000), "task": text("task", 120),
            "account": text("account", 40), "summary": summary, "failed": failed, "log": text("log", 20000),
            "clicks": text("clicks", 8000), "trace": text("trace", 6000), "version": text("version", 40),
            "device": text("device", 300)}))
        dropped = data["items"][FAILURES_MAX:]
        del data["items"][FAILURES_MAX:]
        save_failures(data)
    drop_failure_details(dropped)
    return api_ok(kept=True)


@app.post(f"/{API}/group-messages")
def api_group_messages():
    """«رسائل القروبات»: what an app read of a group as it collected its tweets there (see group_take), compressed. It
    first asks («ask») which of these messages are kept already, so as to send only the others. on: false when the
    owner stopped it: the app then drops what it has."""
    if (request.content_length or 0) > GROUP_SENT_MAX:
        return api_err("المرسل أكبر من المسموح.")
    body = request.get_json(silent=True) or {}
    row = code_from_token(body.get("token"))
    if not row:
        return api_err("انتهت صلاحية الدخول أو أوقِف الرمز أو نُقل لجهاز آخر. أعد إدخال الرمز.", 200)
    gid = str(body.get("group") or "")
    if not GROUP_ID.fullmatch(gid):
        return api_err("قروب غير معروف.")
    if not groups_on():
        return api_ok(on=False)
    if body.get("ask"):
        return api_ok(on=True, have=group_have(gid, _whole(body.get("low")), _whole(body.get("high"))))
    now = time.time()
    with GROUPS_LOCK:
        sends = [at for at in _group_sends.get(row["id"], []) if now - at < 3600]
        if len(sends) >= GROUP_SENDS_PER_HOUR:
            return api_ok(on=True, kept=False)          # (too many this hour: it comes again later)
        _group_sends[row["id"]] = sends + [now]
    try:
        given = group_unpack(body.get("z"))
    except ValueError:
        return api_err("بيانات غير مفهومة.")
    return api_ok(on=True, kept=True, new=group_take(row["id"], gid, given))


@app.post(f"/{API}/bot-log")
def api_bot_log():
    """«سجل عمل البوت»: a piece of what the bot did in an app (see botlog_take). on: false when the owner stopped it: the app
    then drops what it has."""
    if (request.content_length or 0) > BOTLOG_SENT_MAX:
        return api_err("المرسل أكبر من المسموح.")
    body = request.get_json(silent=True) or {}
    row = code_from_token(body.get("token"))
    if not row:
        return api_err("انتهت صلاحية الدخول أو أوقِف الرمز أو نُقل لجهاز آخر. أعد إدخال الرمز.", 200)
    run, number = str(body.get("run") or ""), _whole(body.get("n"))
    if not BOTLOG_RUN.fullmatch(run) or not 0 < number <= BOTLOG_PIECES_MAX:
        return api_err("سجل غير معروف.")
    if not groups_on():
        return api_ok(on=False)
    now = time.time()
    with BOTLOG_LOCK:
        sends = [at for at in _botlog_sends.get(row["id"], []) if now - at < 3600]
        if len(sends) >= BOTLOG_SENDS_PER_HOUR:
            return api_ok(on=True, kept=False)          # (too many this hour: it comes again later)
        _botlog_sends[row["id"]] = sends + [now]
    try:
        given = group_unpack(body.get("z"))
    except ValueError:
        return api_err("بيانات غير مفهومة.")
    botlog_take(row["id"], run, number, given)
    return api_ok(on=True, kept=True)


@app.post(f"/{API}/script-latest")
def api_script_latest():
    """The app asks for the published script's version, to know whether to offer «تحديث»."""
    body = request.get_json(silent=True) or {}
    row = code_from_token(body.get("token"))
    if not row:
        return api_err("انتهت صلاحية الدخول أو أوقِف الرمز أو نُقل لجهاز آخر. أعد إدخال الرمز.", 200)
    meta, gg_name, content_name = script_for(row["id"])
    if not meta.get("version") or not (SCRIPT_DIR / gg_name).is_file():
        return api_ok(version="")
    return api_ok(version=str(meta.get("version") or ""), sha256=script_file_sha(gg_name),
                  has_content=bool(meta.get("has_content")), content_sha256=script_file_sha(content_name),
                  auto=bool(meta.get("auto")))


@app.post(f"/{API}/script-download")
def api_script_download():
    """The app downloads the published script (gg.py, and content.py when there is one), base64."""
    body = request.get_json(silent=True) or {}
    row = code_from_token(body.get("token"))
    if not row:
        return api_err("انتهت صلاحية الدخول أو أوقِف الرمز أو نُقل لجهاز آخر. أعد إدخال الرمز.", 200)
    meta, gg_name, content_name = script_for(row["id"])
    gg_path = SCRIPT_DIR / gg_name
    if not meta.get("version") or not gg_path.is_file():
        return api_err("لا يوجد سكربت منشور.")
    answer = {"version": str(meta.get("version") or ""),
              "gg": base64.b64encode(gg_path.read_bytes()).decode("ascii")}
    content_path = SCRIPT_DIR / content_name
    if meta.get("has_content") and content_path.is_file():
        answer["content"] = base64.b64encode(content_path.read_bytes()).decode("ascii")
    return api_ok(**answer)


@app.post(f"/{API}/notices")
def api_notices():
    """The owner's notices for this app (to all, or to its code) after the last number it got."""
    body = request.get_json(silent=True) or {}
    row = code_from_token(body.get("token"))
    if not row:
        return api_err("انتهت صلاحية الدخول أو أوقِف الرمز أو نُقل لجهاز آخر. أعد إدخال الرمز.", 200)
    try:
        after = max(0, int(body.get("after") or 0))
    except (TypeError, ValueError):
        after = 0
    items, last = notices_for(row["id"], after)
    return api_ok(notices=items, last=last)


@app.post(f"/{API}/chat")
def api_chat():
    """«الدردشة» for an app: the messages after the last one it has (the newest CHAT_FIRST the first time, or when it
    is far behind: then "fresh", and it starts again from these), the ones the owner deleted, and this user's place
    (its name, whether it may write), and how many others have seen each of its own messages. The app says how far
    it has read («seen»). When the owner stopped the chat: on=false only."""
    body = request.get_json(silent=True) or {}
    who = chat_who(body.get("token"))
    if not who:
        return api_err("انتهت صلاحية الدخول أو أوقِف الرمز أو نُقل لجهاز آخر. أعد إدخال الرمز.", 200)
    try:
        after = max(0, int(body.get("after") or 0))
    except (TypeError, ValueError):
        after = 0
    people = chat_people()
    now = int(time.time())
    with CHAT_LOCK:
        data = _chat()
        if _chat_prune(data, now):
            _chat_save()
        if not data["on"]:
            return api_ok(on=False, now=now)
        if after > data["seq"]:                 # (the chat was started again: what the app holds is not ours)
            after = 0
        if _chat_read(data, who["id"], body.get("seen"), now):
            _chat_flush["dirty"] = True
        _chat_lazy()
        hidden = set(data["hidden"].get(who["id"]) or ())          # («حذف لدي»)
        new = [item for item in data["items"] if item["id"] > after and item["id"] not in hidden]
        fresh = after == 0 or len(new) > CHAT_FIRST
        items = [chat_public(item, who["id"]) for item in new[-CHAT_FIRST:]]
        gone = [item[0] for item in data["gone"] if item[0] <= after] if not fresh else []
        hid = sorted(item_id for item_id in hidden if item_id <= after) if not fresh else []
        me = {"name": chat_name(who, data), "muted": who["id"] in data["muted"], "account": bool(who["user"])}
        last = data["seq"]
        seen = chat_seen_counts(data, who["id"], people)
    return api_ok(on=True, now=now, last=last, items=items, gone=gone, hid=hid, fresh=fresh, me=me, keep=CHAT_KEEP, seen=seen)


@app.post(f"/{API}/chat-send")
def api_chat_send():
    """A message from an app, under its user's name."""
    body = request.get_json(silent=True) or {}
    who = chat_who(body.get("token"))
    if not who:
        return api_err("انتهت صلاحية الدخول أو أوقِف الرمز أو نُقل لجهاز آخر. أعد إدخال الرمز.", 200)
    text = chat_text(body.get("text"))
    if not text:
        return api_err("اكتب رسالة أولًا.")
    now = time.time()
    with CHAT_LOCK:
        data = _chat()
        _chat_prune(data, int(now))
        if not data["on"]:
            return api_err("الدردشة متوقفة الآن.")
        if who["id"] in data["muted"]:
            return api_err("لا يمكنك الكتابة في الدردشة الآن.")
        name = chat_name(who, data)
        if not name:
            return api_err("اختر اسمًا يظهر في الدردشة أولًا.")
        times = [at for at in _chat_times.get(who["id"], []) if now - at < CHAT_BURST[1]]
        if times and now - times[-1] < CHAT_GAP:
            return api_err("أرسلت رسالة للتو. انتظر لحظة ثم أرسل.")
        if len(times) >= CHAT_BURST[0]:
            return api_err("رسائل كثيرة في وقت قصير. انتظر قليلًا ثم أكمل.")
        quote = chat_quote(data, body.get("re"))          # (a reply: the message it answers)
        mine = next((item for item in reversed(data["items"]) if item.get("uid") == who["id"]), None)
        if (mine and mine.get("text") == text and now - int(mine.get("at") or 0) < CHAT_REPEAT
                and (mine.get("re") or {}).get("id") == (quote or {}).get("id")):
            return api_err("أرسلت هذه الرسالة نفسها للتو.")
        _chat_times[who["id"]] = times + [now]
        entry = {"at": int(now), "uid": who["id"], "name": name, "text": text}
        if quote:
            entry["re"] = quote
        item = _chat_add(data, entry)
        last = data["seq"]
    return api_ok(item=chat_public(item, who["id"]), last=last, now=int(now))


@app.post(f"/{API}/chat-delete")
def api_chat_delete():
    """«حذف لدي» (all=false): this user sees a message no more. «حذف لدى الجميع» (all=true): one of this user's own
    messages goes for everyone, as when the owner deletes it (the apps are told; a reply to it keeps only that it
    answered a message that is gone). A message that is gone already: done, as asked."""
    body = request.get_json(silent=True) or {}
    who = chat_who(body.get("token"))
    if not who:
        return api_err("انتهت صلاحية الدخول أو أوقِف الرمز أو نُقل لجهاز آخر. أعد إدخال الرمز.", 200)
    try:
        item_id = 0 if isinstance(body.get("id"), bool) else int(body.get("id") or 0)
    except (TypeError, ValueError):
        item_id = 0
    everyone = body.get("all") is True
    now = int(time.time())
    with CHAT_LOCK:
        data = _chat()
        if _chat_prune(data, now):
            _chat_save()
        if not data["on"]:
            return api_err("الدردشة متوقفة الآن.")
        if item_id <= 0 or item_id > data["seq"]:
            return api_err("لم تعد هذه الرسالة موجودة.")
        item = next((row for row in data["items"] if row["id"] == item_id), None)
        if item and everyone:
            if item.get("uid") != who["id"]:
                return api_err("يمكنك حذف رسائلك أنت فقط لدى الجميع.")
            _chat_drop(data, lambda row: row["id"] == item_id)
            _chat_save()
        elif item:
            hidden = data["hidden"].setdefault(who["id"], [])
            if item_id not in hidden:
                hidden.append(item_id)
                hidden.sort()
                del hidden[:-CHAT_MAX]
                _chat_save()
    return api_ok(id=item_id, all=everyone)


@app.post(f"/{API}/chat-info")
def api_chat_info():
    """«معلومات الرسالة»: who has seen one of this user's own messages, and when, by the names everyone sees in the
    chat (those who have none yet are only counted)."""
    body = request.get_json(silent=True) or {}
    who = chat_who(body.get("token"))
    if not who:
        return api_err("انتهت صلاحية الدخول أو أوقِف الرمز أو نُقل لجهاز آخر. أعد إدخال الرمز.", 200)
    try:
        item_id = 0 if isinstance(body.get("id"), bool) else int(body.get("id") or 0)
    except (TypeError, ValueError):
        item_id = 0
    people = chat_people()
    now = int(time.time())
    with CHAT_LOCK:
        data = _chat()
        if _chat_prune(data, now):
            _chat_save()
        if not data["on"]:
            return api_err("الدردشة متوقفة الآن.")
        item = next((row for row in data["items"] if row["id"] == item_id), None)
        if not item:
            return api_err("لم تعد هذه الرسالة موجودة.")
        if item.get("uid") != who["id"]:
            return api_err("تظهر معلومات رسائلك أنت فقط.")
        readers = chat_readers(item, chat_trails(data, people))
        names = dict(data["names"])
    seen, nameless = [], 0
    for uid, at in readers:
        name = people[uid]["user"] or str(names.get(uid) or "")
        if name:
            seen.append({"name": name, "at": at})
        else:
            nameless += 1
    return api_ok(id=item_id, at=int(item.get("at") or 0), now=now, seen=seen[:300], more=max(0, len(seen) - 300), nameless=nameless)


@app.post(f"/{API}/chat-name")
def api_chat_name():
    """The name a user signed in with a code writes under, chosen once (the owner can let it choose again).
    A user with an account writes under its account's name."""
    body = request.get_json(silent=True) or {}
    who = chat_who(body.get("token"))
    if not who:
        return api_err("انتهت صلاحية الدخول أو أوقِف الرمز أو نُقل لجهاز آخر. أعد إدخال الرمز.", 200)
    if who["user"]:
        return api_err("اسمك في الدردشة هو اسم حسابك.")
    name = str(body.get("name") or "").strip()
    if not ACCOUNT_NAME.match(name):
        return api_err("الاسم من 3 إلى 24 حرفًا أو رقمًا، بلا مسافات (يُسمح بـ _ و . و -).")
    if chat_reserved(name):
        return api_err("هذا الاسم محجوز. اختر اسمًا آخر.")
    key = account_key(name)
    accounts = {account_key(person["user"]) for person in chat_people().values() if person["user"]}
    with CHAT_LOCK:
        data = _chat()
        if data["names"].get(who["id"]):
            return api_err(f"اخترت اسمك في الدردشة من قبل: «{data['names'][who['id']]}».")
        if key in accounts or any(account_key(chosen) == key for uid, chosen in data["names"].items() if uid != who["id"]):
            return api_err("هذا الاسم مأخوذ. اختر اسمًا آخر.")
        data["names"][who["id"]] = name
        _chat_save()
    return api_ok(name=name)


@app.post(f"/{API}/app-latest")
def api_app_latest():
    """The app meant for this user (their trial, else everyone's), for their page to offer «تنزيل التطبيق» when it
    is newer than the one installed."""
    body = request.get_json(silent=True) or {}
    row = code_from_token(body.get("token"))
    if not row:
        return api_err("انتهت صلاحية الدخول أو أوقِف الرمز أو نُقل لجهاز آخر. أعد إدخال الرمز.", 200)
    meta, slot = app_for(row["id"])
    if not meta:
        return api_ok(available=False)
    return api_ok(available=True, version=meta["version"], code=meta["code"], package=meta["package"],
                  size=meta["size"], sha256=meta["sha256"], name=app_file_name(meta), trial=slot == "pilot")


@app.post(f"/{API}/app-download")
def api_app_download():
    """The APK meant for this user, through the app's protected connection; from byte «start» on to go on with a cut
    download. The answer says where it starts, the whole size and the file's fingerprint (a newer file meanwhile is
    another fingerprint: the app then starts again)."""
    body = request.get_json(silent=True) or {}
    row = code_from_token(body.get("token"))
    if not row:
        return api_err("انتهت صلاحية الدخول أو أوقِف الرمز أو نُقل لجهاز آخر. أعد إدخال الرمز.", 200)
    meta, slot = app_for(row["id"])
    if not meta:
        return api_err("لا يوجد تطبيق منشور على خادم التحكّم.")
    path = app_path(slot)
    size = path.stat().st_size
    try:
        start = max(0, int(body.get("start") or 0))
    except (TypeError, ValueError):
        start = 0
    if start >= size:
        return api_err("الجزء المطلوب خارج حجم الملف.")
    marks = {"X-App-Start": str(start), "X-App-Total": str(size), "X-App-Sha256": meta["sha256"]}
    if not start:
        response = send_file(path, mimetype=APK_MIME, as_attachment=True, download_name=app_file_name(meta), max_age=0)
        response.headers.update(marks)
        return response

    def rest():
        with open(path, "rb") as source:
            source.seek(start)
            while True:
                chunk = source.read(1 << 16)
                if not chunk:
                    break
                yield chunk

    return app.response_class(rest(), mimetype=APK_MIME, direct_passthrough=True, headers={
        **marks, "Content-Length": str(size - start), "Content-Disposition": f'attachment; filename="{app_file_name(meta)}"'})


@app.post(f"/{API}/comment")
def api_comment():
    body = request.get_json(silent=True) or {}
    row = code_from_token(body.get("token"))
    if not row:
        return api_err("انتهت صلاحية الدخول أو أوقِف الرمز أو نُقل لجهاز آخر. أعد إدخال الرمز.", 200)
    touch_activity(row["id"])
    tweet_text = str(body.get("text") or "")[:4000]
    image = None
    raw_image = body.get("image")
    if isinstance(raw_image, str) and raw_image:
        try:
            image = base64.b64decode(raw_image, validate=True)
            if len(image) > 4_000_000:
                image = None
        except (ValueError, Exception):
            image = None
    voice = body.get("voice")
    if isinstance(voice, (int, float)):
        voice = VOICE_BY_NUMBER.get(int(voice), DEFAULT_REPLY_VOICE)
    elif voice not in REPLY_VOICES:
        voice = DEFAULT_REPLY_VOICE
    try:
        manner = int(body.get("manner") or 0)
    except (TypeError, ValueError):
        manner = 0
    before = body.get("before") if isinstance(body.get("before"), list) else []
    if not tweet_text and not image:
        return api_err("لا نص ولا صورة للتغريدة.")
    price = prices_for(row)["comment"]              # (0 when comments are free for this user)
    taken: dict = {}
    refused = take_comment_price(row["id"], price, task_pass_ok(row["id"], body.get("pass")), taken)   # («مسبق»: held first)
    if refused:
        return api_err(refused)
    try:
        comment = write_reply(tweet_text, image, voice, manner, before)
    except RuntimeError as exc:
        give_back_comment_price(row["id"], price)
        return api_err(str(exc))
    except BaseException:
        give_back_comment_price(row["id"], price)
        raise
    record_comment(row["id"], str(body.get("account") or ""), str(body.get("name") or ""), price)
    if price > 0:                                   # («سجل الرصيد»: the comment, for which tweet, when its price was taken)
        ledger_add(row["id"], [{"kind": "service", "action": "comment", "amount": -price, "at": taken.get("at"),
                                "after": taken.get("after"), "pay": taken.get("pay"),
                                "tweet": str(body.get("tweet") or "")[:25], "url": tweet_link(body.get("tweet"), body.get("url")),
                                "account": str(body.get("name") or "")[:40], "comment": comment}])
    return api_ok(comment=comment)


@app.get("/")
def root():
    return "control server", 200


class _Body(io.RawIOBase):
    """The body of a request: what its Content-Length says, and nothing of the request after it."""

    def __init__(self, source, size: int):
        super().__init__()
        self.source, self.left = source, size

    def readable(self) -> bool:
        return True

    def readinto(self, into) -> int:
        size = min(len(into), self.left)
        data = self.source.read1(size) if size else b""
        into[:len(data)] = data
        self.left = self.left - len(data) if data else 0      # (nothing came: it was cut off, and no more will)
        return len(data)


class ControlHandler(WSGIRequestHandler):
    """Answers the panel's requests over connections that stay open for the next one: on a phone's network, a new
    connection and its TLS for every tap take longer than the change itself, and Werkzeug closes each one after its
    answer. The apps' requests, and anything unusual, are answered by Werkzeug as they always were."""
    KEPT_SECONDS = 75                  # how long an open connection waits for the panel's next request

    def handle_one_request(self) -> None:
        try:
            come = self.rfile.peek(1)
        except (OSError, ValueError):
            come = b""
        if not come:                                     # (closed by the browser, or waited long enough)
            self.close_connection = True
            return
        self.connection.settimeout(self.server.IDLE_SECONDS)
        super().handle_one_request()

    def run_wsgi(self) -> None:
        place = self.path.split("?", 1)[0]
        size = self.headers.get("Content-Length") or "0"
        if (not (place == f"/{ADMIN}" or place.startswith(f"/{ADMIN}/")) or self.request_version != "HTTP/1.1"
                or not re.fullmatch(r"[0-9]{1,12}", size) or self.headers.get("Transfer-Encoding") or self.headers.get("Expect")):
            super().run_wsgi()
            return
        body = _Body(self.rfile, int(size))
        environ = self.make_environ()
        environ["wsgi.input"] = io.BufferedReader(body, 1 << 16)
        keep = ("close" not in (self.headers.get("Connection") or "").lower()
                and threading.active_count() < self.server.MAX_CONNECTIONS // 2)
        self.close_connection = True                     # (until the whole answer has gone)
        said: list = []

        def start_response(status, headers, exc_info=None):
            said[:] = [status, headers]
            return None

        answer = self.server.app(environ, start_response)
        try:
            pieces = iter(answer)
            first = next(pieces, b"")
            status, headers = said
            names = {name.lower(): value for name, value in headers}
            bare = self.command == "HEAD" or status[:3] in ("204", "304")
            told = int(names["content-length"]) if "content-length" in names else None
            chunked = told is None and not bare
            head = [f"HTTP/1.1 {status}", f"Date: {self.date_time_string()}"] + [f"{name}: {value}" for name, value in headers]
            head += ["Transfer-Encoding: chunked"] * chunked
            head += [f"Connection: {'keep-alive' if keep else 'close'}"] + [f"Keep-Alive: timeout={self.KEPT_SECONDS}"] * keep
            self.log_request(status[:3], "-" if told is None else told)
            ready, sent = ("\r\n".join(head) + "\r\n\r\n").encode("latin-1"), 0
            for piece in itertools.chain((first,), pieces):      # (the head goes with the start of the body, at once)
                sent += len(piece)
                if bare:
                    piece = b""
                elif chunked and piece:
                    piece = b"%x\r\n%s\r\n" % (len(piece), piece)
                whole, ready = ready + piece, b""
                for at in range(0, len(whole), 1 << 18):
                    self.wfile.write(whole[at:at + (1 << 18)])
            if chunked:
                self.wfile.write(b"0\r\n\r\n")
            while body.left:                             # (what the page sent and was not read, before its next request)
                body.read(1 << 16)
            if keep and (bare or chunked or sent == told):
                self.connection.settimeout(self.KEPT_SECONDS)
                self.close_connection = False
        except (ConnectionError, socket.timeout, ssl.SSLError):      # (the browser went away)
            raise
        except Exception:
            print("لوحة التحكم: " + traceback.format_exc(), flush=True)
        finally:
            if hasattr(answer, "close"):
                answer.close()


class TLSServer(ThreadedWSGIServer):
    """The web server. Each connection does its TLS handshake in its own thread, with a time limit: one that never
    finishes it (a page refresh cut short, a scanner on the internet) used to stop the whole server — Flask's own
    server does the handshake in the one thread that accepts every connection, with no time limit."""
    HANDSHAKE_SECONDS = 15
    IDLE_SECONDS = 60                  # a kept-alive connection that sends nothing for this long is closed
    MAX_CONNECTIONS = 200              # beyond this, a new connection is closed at once (a flood, not the owner)

    def __init__(self, host: str, port: int, wsgi_app, tls: ssl.SSLContext):
        super().__init__(host, port, wsgi_app, ControlHandler)   # (a plain socket: no handshake while accepting)
        self.tls = tls
        self.ssl_context = tls                           # (so the requests are seen as https)

    def process_request(self, request, client_address):
        if threading.active_count() > self.MAX_CONNECTIONS:
            self.shutdown_request(request)
            return
        super().process_request(request, client_address)

    def finish_request(self, request, client_address):
        try:
            request.settimeout(self.HANDSHAKE_SECONDS)
            request.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)   # (an answer's last piece does not wait)
            connection = self.tls.wrap_socket(request, server_side=True)
        except (OSError, ValueError):
            return                                       # (no handshake in time, or not TLS: dropped)
        try:
            connection.settimeout(self.IDLE_SECONDS)
            super().finish_request(connection, client_address)
        except (OSError, ValueError):
            pass
        finally:
            try:
                connection.close()
            except OSError:
                pass


def run() -> None:
    ensure_certificate()
    migrate_heavy_records()
    reports_out_of_usage()
    threading.Thread(target=republish_moves_in_background, name="move-republish", daemon=True).start()
    threading.Thread(target=groups_sweeper, name="groups-sweep", daemon=True).start()
    threading.Thread(target=prepare_pages, name="pages", daemon=True).start()
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(str(CERT_PATH), str(CERT_KEY_PATH))
    print("=" * 70, flush=True)
    print("خادم التحكّم يعمل.", flush=True)
    print("لوحة المالك:", admin_link(), flush=True)
    print("رابط تطبيق المالك:", owner_app_link(), flush=True)
    if SECRETS.get("admin_plain_once"):
        print("كلمة مرور المالك (تظهر مرة واحدة، احفظها):", SECRETS["admin_plain_once"], flush=True)
        data = read_private_json(SECRETS_PATH) or {}
        data["admin_plain_once"] = ""
        write_private_json(SECRETS_PATH, data)
    print("رابط التطبيق:", app_link(), flush=True)
    print("=" * 70, flush=True)
    TLSServer(LISTEN_HOST, LISTEN_PORT, app, context).serve_forever()


if __name__ == "__main__":
    run()
