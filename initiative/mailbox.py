"""Who wrote to whom, about what and when. Reads headers over IMAP and never a body.

The folder is opened with EXAMINE and headers are fetched with PEEK: the server itself refuses any change, and nothing
is marked as read. The password is never stored here; a command of the owner's prints it.
"""
from datetime import datetime, timezone
from email import message_from_bytes, policy
from email.utils import getaddresses, parsedate_to_datetime
import imaplib
import json
import os
from pathlib import Path
import re
import ssl
import stat
import subprocess
import time

NAME = 'mail.json'
KEYS = dict(host=str, user=str, password_command=list, port=int, security=str, sent=str, inbox=str)
DEFAULTS = dict(port=993, security='ssl', sent='Sent', inbox='INBOX')
LOCAL = ('localhost', '127.0.0.1', '::1')
LIMIT = 200         # newest messages looked at in one folder
MONTHS = 'Jan Feb Mar Apr May Jun Jul Aug Sep Oct Nov Dec'.split()


def config(root):
    path = Path(root)/NAME
    info = path.lstat()
    if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or stat.S_IMODE(info.st_mode) != 0o600 or info.st_size > 8192:
        raise PermissionError(f'{NAME} must be your own file, with permission 0600')
    row = json.loads(path.read_text())
    if not isinstance(row, dict) or set(row)-set(KEYS) or not {'host', 'user', 'password_command'} <= set(row):
        raise ValueError(f'{NAME}: expected host, user and password_command, and optionally port, security, sent and inbox')
    row = DEFAULTS | row
    command = row['password_command']
    if (not all(type(row[key]) is shape for key, shape in KEYS.items()) or row['security'] not in ('ssl', 'starttls')
            or not command or not all(isinstance(x, str) and x for x in command) or not os.path.isabs(command[0])
            or not all(re.fullmatch(r'[ -~]{1,200}', row[key]) for key in ('host', 'user', 'sent', 'inbox'))):
        raise ValueError(f'{NAME}: invalid value')
    return row


def _connect(cfg, timeout):
    context = ssl.create_default_context()
    if cfg['host'] in LOCAL:
        # A bridge on this same computer signs its own certificate; nothing leaves the machine.
        context.check_hostname, context.verify_mode = False, ssl.CERT_NONE
    if cfg['security'] == 'ssl':
        return imaplib.IMAP4_SSL(cfg['host'], cfg['port'], ssl_context=context, timeout=timeout)
    box = imaplib.IMAP4(cfg['host'], cfg['port'], timeout=timeout)
    try:
        box.starttls(context)
    except BaseException:
        box.shutdown()
        raise
    return box


def _good(answer):
    status, data = answer
    if status != 'OK':
        raise ValueError('mail refused')
    return data


def headers(cfg, folder, since, timeout):
    """Newest first: dict(id, people, subject, at). ``people`` are the others: recipients in Sent, the sender elsewhere."""
    end = time.monotonic()+timeout
    shown = subprocess.run(cfg['password_command'], stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                           timeout=timeout, check=True).stdout.decode().rstrip('\r\n')
    box = _connect(cfg, max(.1, end-time.monotonic()))
    try:
        _good(box.login(cfg['user'], shown))
        _good(box.select('"'+cfg[folder].replace('\\', '\\\\').replace('"', '\\"')+'"', readonly=True))
        day = datetime.fromtimestamp(since-86400, timezone.utc)  # IMAP compares whole days, in the zone of each message
        found = _good(box.uid('SEARCH', None, 'SENTSINCE', f'{day.day:02}-{MONTHS[day.month-1]}-{day.year}'))
        ids = (found[0] or b'').split()[-LIMIT:]
        parts = _good(box.uid('FETCH', b','.join(ids).decode(), '(BODY.PEEK[HEADER.FIELDS (MESSAGE-ID SUBJECT FROM TO CC DATE)])')) if ids else []
    finally:
        try:
            box.logout()
        except (OSError, imaplib.IMAP4.error):
            box.shutdown()
    out = []
    for part in parts:
        if not isinstance(part, tuple):
            continue
        try:
            mail = message_from_bytes(part[1][:16384], policy=policy.default)
            sent = parsedate_to_datetime(str(mail['Date']))
            at = (sent if sent.tzinfo else sent.replace(tzinfo=timezone.utc)).timestamp()
            fields = ('To', 'Cc') if folder == 'sent' else ('From',)
            people = getaddresses([str(value) for field in fields for value in mail.get_all(field, [])])
            if at >= since and people:
                out.append(dict(id=str(mail['Message-ID'] or part[0]), people=people[:10], subject=' '.join(str(mail['Subject'] or '').split()), at=at))
        except (ValueError, TypeError, IndexError, AttributeError, LookupError):
            continue
    return sorted(out, key=lambda m: -m['at'])
