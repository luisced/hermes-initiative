"""What a private Desktop message looks like in the gateway's own records."""
import json
import re


_UNSAFE = re.compile(r'(?im)^\s*(?:>|\[|```|~~~|[“«"]|(?:From|De):)|<memory-context|'
                     r'<system|\bMEDIA:|\[attached|\[attachment|\x00|-----BEGIN .*KEY|'
                     r'\b(?:password|api[_ -]?key|bearer|contraseña)\s*[:= ]')


def safe_text(text):
    return isinstance(text, str) and 0 < len(text.strip()) <= 8192 and not _UNSAFE.search(text)


def _unique(entries):
    if len(entries) != len(dict(entries)):
        raise ValueError('duplicate_field')
    return dict(entries)


def _desktop(row):
    try:
        obj = json.loads(row['payload_json'], object_pairs_hook=_unique)
        client = obj['surface_v1']['client']
        return (client['kind'] == 'desktop' and client['name'] == 'hermes-desktop'
                and obj['text'] == row['content'] and not any(obj.get(k) for k in
                    ('attachments', 'files', 'images', 'quoted', 'context', 'media')))
    except (ValueError, TypeError, KeyError, RecursionError):
        return False
