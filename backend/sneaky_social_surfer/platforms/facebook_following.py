"""The accounts this session follows, used as a discovery surface.

The news feed is a poor crawl target: it is re-ranked on every request, its
cursor is bound to the session that issued it, and it decides what you see.
``/<handle>/following`` is the opposite -- a stable list of accounts this user
chose -- so most of a run's budget is spent walking it instead.

Only the batch Facebook inlines in the page's Relay payload is read. Paginating
the collection needs another persisted query id, and the inline batch is
already more creators than one run can drain.

Cookie values are never logged.
"""

import json
import logging
import re

from ..errors import AuthError
from .facebook_feed import iter_dicts

log = logging.getLogger(__name__)

JSON_BLOCK_RE = re.compile(r'<script type="application/json"[^>]*>(.*?)</script>', re.S)
# The logged-in account's own vanity handle, as Facebook embeds it on the
# homepage. There is no cookie that carries it -- c_user is numeric only.
SELF_HANDLE_RE = re.compile(r'"username":"([A-Za-z0-9.\-]{2,60})"')
PROFILE_ID_RE = re.compile(r'profile\.php\?id=(\d+)')


def self_handle(session):
    """The vanity handle of the logged-in account, or a profile.php fallback."""
    match = SELF_HANDLE_RE.search(session.home_html)
    if match:
        return match.group(1)
    if session.user_id:
        # Accounts with no vanity URL address every tab this way instead.
        return f'profile.php?id={session.user_id}'
    raise AuthError('Could not work out which account these cookies belong to.')


def following_url(handle):
    if handle.startswith('profile.php?id='):
        return f'https://www.facebook.com/{handle}&sk=following'
    return f'https://www.facebook.com/{handle}/following'


def _entry_of(node):
    """Turn one TimelineAppCollectionItem into a creator entry."""
    user = node.get('node') or {}
    url = node.get('url') or user.get('url')
    if not url or user.get('__typename') != 'User':
        return None
    return {
        'id': str(user.get('id') or ''),
        'name': ((node.get('title') or {}).get('text')
                 or user.get('name') or 'unknown'),
        'url': url,
        'subtitle': (node.get('subtitle_text') or {}).get('text'),
    }


def extract_following(html):
    """Pull the followed accounts out of a /following tab payload."""
    entries, seen = [], set()
    for blob in JSON_BLOCK_RE.findall(html):
        try:
            doc = json.loads(blob)
        except (json.JSONDecodeError, ValueError):
            continue
        for node in iter_dicts(doc):
            if node.get('__typename') != 'TimelineAppCollectionItem':
                continue
            entry = _entry_of(node)
            if entry and entry['url'] not in seen:
                seen.add(entry['url'])
                entries.append(entry)
    return entries


def list_following(session, handle=None):
    """Fetch the accounts this session follows, in Facebook's own order."""
    handle = handle or self_handle(session)
    url = following_url(handle)
    code, final_url, body = session.get(url)
    if code != 200:
        raise AuthError(f'Following tab returned HTTP {code}')
    if 'login' in final_url.lower().rsplit('/', 1)[-1]:
        raise AuthError('Facebook redirected to login; cookies are likely expired.')

    entries = extract_following(body)
    # The profile owner appears in the page chrome too; never follow yourself.
    entries = [e for e in entries if e['id'] != session.user_id]
    log.info('Following tab for %s lists %d account(s)', handle, len(entries))
    return entries
