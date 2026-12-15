"""ReelVault Facebook discovery/retrieval proof of concept (CLI)."""

import argparse
import json
import logging
import sys
from collections import Counter

from .creator import CreatorReelsDiscoverer
from .discover import FeedDiscoverer
from .download import GALLERY_DL, YTDLP, Downloader
from .ig_creator import CreatorDiscoverer as IGCreatorDiscoverer
from .ig_discover import FeedDiscoverer as IGFeedDiscoverer
from .ig_session import InstagramSession
from .reddit import RedditDiscoverer, RedditSession
from .tiktok import TikTokDiscoverer, TikTokSession
from .xcom import XDiscoverer, XSession
from .session import AuthError, FacebookSession
from .store import Vault

IG_REFERER = 'https://www.instagram.com/'

log = logging.getLogger('reelvault')


def setup_logging(verbose):
    logging.basicConfig(
        level=logging.DEBUG if verbose else logging.INFO,
        format='%(levelname)-7s %(message)s',
        stream=sys.stderr,
    )
    logging.getLogger('reelvault.session').setLevel(
        logging.DEBUG if verbose else logging.INFO)


def open_session(args):
    session = FacebookSession(args.cookies)
    session.authenticate()
    return session


def open_ig_session(args):
    session = InstagramSession(args.ig_cookies)
    session.authenticate()
    return session


def ig_downloader(args, vault):
    return Downloader(vault, args.ig_cookies, timeout=args.timeout,
                      prefer_gallery_dl=getattr(args, 'gallery_dl', False),
                      referer=IG_REFERER)


def describe_result(r):
    """One-line summary of a download result."""
    if not r.get('ok'):
        return f"FAIL({r.get('error')})"
    name = (r.get('path') or '').split('/')[-1]
    count = r.get('file_count')
    return f'{name} ({count} files)' if count and count > 1 else name


def cmd_ig_check(args):
    """Verify the Instagram cookie file authenticates."""
    session = open_ig_session(args)
    uid = session.user_id or ''
    masked = f'{uid[:4]}...{uid[-2:]}' if len(uid) > 8 else '(hidden)'
    print('Instagram authentication OK')
    print(f'  logged in as user id : {masked}')
    print(f'  username             : {session.username or "(not reported)"}')
    print(f'  session tokens       : fb_dtsg/lsd/rev recovered')
    print(f'  relay provider flags : {len(session.providers)}')
    print(f'  yt-dlp               : {YTDLP or "NOT FOUND"}')
    print(f'  gallery-dl           : {GALLERY_DL or "NOT FOUND"}')
    return 0


def cmd_ig_discover(args):
    """Walk the Instagram feed and record what was found."""
    session = open_ig_session(args)
    vault = Vault(args.out)
    discoverer = IGFeedDiscoverer(session)

    items = []
    for item in discoverer.discover(limit=args.limit, per_page=args.per_page,
                                    include_sponsored=args.include_sponsored):
        items.append(item)
        vault.save_item(item)
        actor = (item.get('actor') or {}).get('username') or '-'
        print(f"[{item['type']:5}] @{actor[:24]:24} {(item.get('permalink') or '-')[:60]}")

    vault.write_index(items)
    print(f'\nDiscovered {len(items)} Instagram items -> {vault.meta_dir}')
    print('by type:', dict(Counter(i['type'] for i in items)))
    print('by source:', dict(Counter(i.get('source') or '-' for i in items)))
    return 0


def cmd_ig_fetch(args):
    """Discover Instagram feed content, then download it."""
    session = open_ig_session(args)
    vault = Vault(args.out)
    downloader = ig_downloader(args, vault)
    discoverer = IGFeedDiscoverer(session)

    wanted = set(args.types.split(',')) if args.types else None
    items, stats = [], Counter()

    for item in discoverer.discover(limit=args.limit, per_page=args.per_page,
                                    include_sponsored=args.include_sponsored):
        if wanted and item['type'] not in wanted:
            continue
        if args.skip_existing and vault.has_item(item):
            log.info('Skipping already stored %s', item['post_id'])
            stats['skipped'] += 1
            continue

        results = downloader.download_item(item)
        item['downloads'] = results
        items.append(item)
        vault.save_item(item)

        ok = [r for r in results if r.get('ok')]
        stats[item['type']] += 1
        stats['files'] += sum(r.get('file_count') or 1 for r in ok)
        stats['bytes'] += sum(r.get('bytes') or 0 for r in ok)
        stats['items_with_media' if ok else 'items_without_media'] += 1

        actor = (item.get('actor') or {}).get('username') or '-'
        detail = ', '.join(describe_result(r) for r in results) or 'nothing to download'
        print(f"[{item['type']:5}] @{actor[:20]:20} {detail[:84]}")

    vault.write_index(items)
    mb = stats['bytes'] / (1024 * 1024)
    print(f'\nStored {stats["files"]} file(s), {mb:.1f} MiB in {vault.root}')
    print(f'items with media: {stats["items_with_media"]}  '
          f'without: {stats["items_without_media"]}  skipped: {stats["skipped"]}')
    print('by type:', {k: v for k, v in stats.items()
                       if k not in ('files', 'bytes', 'items_with_media',
                                    'items_without_media', 'skipped')})
    return 0


def cmd_ig_creator(args):
    """Discover (and optionally download) one Instagram creator's content."""
    session = open_ig_session(args)
    vault = Vault(args.out)
    discoverer = IGCreatorDiscoverer(session)
    downloader = None if args.no_download else ig_downloader(args, vault)

    items, files, total_bytes = [], 0, 0
    for item in discoverer.discover(args.target, limit=args.limit,
                                    reels_only=args.reels_only):
        if args.skip_existing and vault.has_item(item):
            log.info('Skipping already stored %s', item['post_id'])
            continue

        if downloader:
            results = downloader.download_item(item)
            item['downloads'] = results
            ok = [r for r in results if r.get('ok')]
            files += sum(r.get('file_count') or 1 for r in ok)
            total_bytes += sum(r.get('bytes') or 0 for r in ok)
            detail = ', '.join(describe_result(r) for r in results)
        else:
            detail = item['permalink']

        items.append(item)
        vault.save_item(item)
        actor = (item.get('actor') or {}).get('username') or '-'
        print(f"[{item['type']:5}] @{actor[:18]:18} {detail[:84]}")

    vault.write_index(items)
    if downloader:
        print(f'\nStored {files} file(s), {total_bytes / (1024 * 1024):.1f} MiB '
              f'in {vault.root}')
    else:
        print(f'\nDiscovered {len(items)} item(s); nothing downloaded (--no-download).')
    return 0 if items else 1


def cmd_check(args):
    """Verify the cookie file authenticates."""
    session = open_session(args)
    uid = session.user_id or ''
    masked = f'{uid[:4]}...{uid[-2:]}' if len(uid) > 8 else '(hidden)'
    print('Authentication OK')
    print(f'  logged in as user id : {masked}')
    print(f'  session tokens       : fb_dtsg/lsd/rev recovered')
    print(f'  yt-dlp               : {YTDLP or "NOT FOUND"}')
    print(f'  gallery-dl           : {GALLERY_DL or "NOT FOUND"}')
    return 0


def cmd_discover(args):
    """Walk the feed and record what was found."""
    session = open_session(args)
    vault = Vault(args.out)
    discoverer = FeedDiscoverer(session)

    items = []
    for item in discoverer.discover(limit=args.limit, per_page=args.per_page,
                                    include_sponsored=args.include_sponsored):
        items.append(item)
        vault.save_item(item)
        actor = (item.get('actor') or {}).get('name') or '-'
        print(f"[{item['type']:5}] {actor[:28]:28} {(item.get('permalink') or '-')[:70]}")

    vault.write_index(items)
    print(f'\nDiscovered {len(items)} items -> {vault.meta_dir}')
    print('by type:', dict(Counter(i['type'] for i in items)))
    return 0


def cmd_fetch(args):
    """Discover, then download what is downloadable."""
    session = open_session(args)
    vault = Vault(args.out)
    downloader = Downloader(vault, args.cookies, timeout=args.timeout,
                            prefer_gallery_dl=args.gallery_dl)
    discoverer = FeedDiscoverer(session)

    wanted = set(args.types.split(',')) if args.types else None
    items, stats = [], Counter()

    for item in discoverer.discover(limit=args.limit, per_page=args.per_page,
                                    include_sponsored=args.include_sponsored):
        if wanted and item['type'] not in wanted:
            continue
        if args.skip_existing and vault.has_item(item):
            log.info('Skipping already stored %s', item['post_id'])
            stats['skipped'] += 1
            continue

        results = downloader.download_item(item)
        item['downloads'] = results
        items.append(item)
        vault.save_item(item)

        ok = [r for r in results if r.get('ok')]
        stats[item['type']] += 1
        stats['files'] += sum(r.get('file_count') or 1 for r in ok)
        stats['bytes'] += sum(r.get('bytes') or 0 for r in ok)
        if ok:
            stats['items_with_media'] += 1
        else:
            stats['items_without_media'] += 1

        actor = (item.get('actor') or {}).get('name') or '-'
        def describe(r):
            if not r.get('ok'):
                return f"FAIL({r.get('error')})"
            name = (r.get('path') or '').split('/')[-1]
            count = r.get('file_count')
            return f'{name} ({count} files)' if count and count > 1 else name

        detail = ', '.join(describe(r) for r in results) or 'nothing to download'
        print(f"[{item['type']:5}] {actor[:24]:24} {detail[:88]}")

    vault.write_index(items)
    mb = stats['bytes'] / (1024 * 1024)
    print(f'\nStored {stats["files"]} file(s), {mb:.1f} MiB in {vault.root}')
    print(f'items with media: {stats["items_with_media"]}  '
          f'without: {stats["items_without_media"]}  skipped: {stats["skipped"]}')
    print('by type:', {k: v for k, v in stats.items()
                       if k not in ('files', 'bytes', 'items_with_media',
                                    'items_without_media', 'skipped')})
    return 0


def cmd_creator(args):
    """Discover (and optionally download) reels from one creator."""
    session = open_session(args)
    vault = Vault(args.out)
    discoverer = CreatorReelsDiscoverer(session)
    downloader = None if args.no_download else Downloader(
        vault, args.cookies, timeout=args.timeout)

    items, files, total_bytes = [], 0, 0
    for item in discoverer.discover(args.target, limit=args.limit):
        if args.skip_existing and vault.has_item(item):
            log.info('Skipping already stored %s', item['post_id'])
            continue

        if downloader:
            results = downloader.download_item(item)
            item['downloads'] = results
            ok = [r for r in results if r.get('ok')]
            files += len(ok)
            total_bytes += sum(r.get('bytes') or 0 for r in ok)
            detail = ', '.join((r.get('path') or '').split('/')[-1] if r.get('ok')
                               else f"FAIL({r.get('error')})" for r in results)
        else:
            detail = item['permalink']

        items.append(item)
        vault.save_item(item)
        actor = (item.get('actor') or {}).get('name') or '-'
        print(f"[reel ] {actor[:22]:22} {detail[:86]}")

    vault.write_index(items)
    if downloader:
        print(f'\nStored {files} file(s), {total_bytes / (1024 * 1024):.1f} MiB in {vault.root}')
    else:
        print(f'\nDiscovered {len(items)} reel(s); nothing downloaded (--no-download).')
    return 0 if items else 1


def cmd_reddit(args):
    """Fetch Reddit content from home or a named custom feed."""
    session = RedditSession(args.reddit_cookies)
    session.authenticate()
    vault = Vault(args.out)
    discoverer = RedditDiscoverer(session)
    downloader = None if args.no_download else Downloader(
        vault, args.reddit_cookies, timeout=args.timeout,
        referer='https://www.reddit.com/')

    if args.list_feeds:
        feeds = session.list_custom_feeds()
        print(f'Custom feeds for u/{session.username}: {len(feeds)}')
        for f in feeds:
            print(f"  {f['name']:20} {f['path']}  ({len(f['subreddits'])} subreddits)")
        return 0 if feeds else 1

    if args.feed:
        items = discoverer.custom_feed(args.feed, limit=args.limit)
    else:
        items = discoverer.home(limit=args.limit)

    files, total_bytes = 0, 0
    for item in items:
        if downloader:
            results = downloader.download_item(item)
            item['downloads'] = results
            ok = [r for r in results if r.get('ok')]
            files += sum(r.get('file_count') or 1 for r in ok)
            total_bytes += sum(r.get('bytes') or 0 for r in ok)
            detail = ', '.join(describe_result(r) for r in results)
        else:
            detail = item['permalink']
        vault.save_item(item)
        print(f"[{item['type']:5}] r/{str(item.get('subreddit'))[:18]:18} {detail[:78]}")

    vault.write_index(items)
    if downloader:
        print(f'\nStored {files} file(s), {total_bytes / (1024 * 1024):.1f} MiB in {vault.root}')
    else:
        print(f'\nDiscovered {len(items)} item(s); nothing downloaded.')
    print('by type:', dict(Counter(i['type'] for i in items)))
    return 0 if items else 1


def cmd_x(args):
    """Fetch videos from the X home timeline."""
    session = XSession(args.x_cookies)
    vault = Vault(args.out)
    downloader = None if args.no_download else Downloader(
        vault, args.x_cookies, timeout=args.timeout, referer='https://x.com/')
    discoverer = XDiscoverer(session)

    items, files, total_bytes = [], 0, 0
    for item in discoverer.home_videos(limit=args.limit):
        if downloader:
            results = downloader.download_item(item)
            item['downloads'] = results
            ok = [r for r in results if r.get('ok')]
            files += sum(r.get('file_count') or 1 for r in ok)
            total_bytes += sum(r.get('bytes') or 0 for r in ok)
            detail = ', '.join(describe_result(r) for r in results)
        else:
            detail = item['permalink']
        items.append(item)
        vault.save_item(item)
        print(f"[video] {str((item.get('actor') or {}).get('name'))[:18]:18} {detail[:78]}")

    vault.write_index(items)
    if downloader:
        print(f'\nStored {files} file(s), {total_bytes / (1024 * 1024):.1f} MiB in {vault.root}')
    else:
        print(f'\nDiscovered {len(items)} video(s); nothing downloaded.')
    return 0 if items else 1


def cmd_tiktok(args):
    """Fetch videos from the TikTok home page."""
    session = TikTokSession(args.tiktok_cookies)
    vault = Vault(args.out)
    downloader = None if args.no_download else Downloader(
        vault, args.tiktok_cookies, timeout=args.timeout,
        referer='https://www.tiktok.com/')
    items = TikTokDiscoverer(session).home(limit=args.limit)

    files, total_bytes = 0, 0
    for item in items:
        if downloader:
            results = downloader.download_item(item)
            item['downloads'] = results
            ok = [r for r in results if r.get('ok')]
            files += sum(r.get('file_count') or 1 for r in ok)
            total_bytes += sum(r.get('bytes') or 0 for r in ok)
            detail = ', '.join(describe_result(r) for r in results)
        else:
            detail = item['permalink']
        vault.save_item(item)
        print(f"[video] @{str((item.get('actor') or {}).get('username'))[:17]:17} {detail[:76]}")

    vault.write_index(items)
    if downloader:
        print(f'\nStored {files} file(s), {total_bytes / (1024 * 1024):.1f} MiB in {vault.root}')
    else:
        print(f'\nDiscovered {len(items)} video(s); nothing downloaded.')
    return 0 if items else 1


def cmd_list(args):
    """Show what is already in the vault."""
    index = Vault(args.out).load_index()
    if not index:
        print('Vault is empty; run "discover" or "fetch" first.')
        return 1
    if args.json:
        print(json.dumps(index, indent=2, ensure_ascii=False))
        return 0
    print(f'{index["item_count"]} items, by type: {index["counts_by_type"]}')
    for it in index['items']:
        files = [d for d in it.get('downloads') or [] if d.get('ok')]
        print(f"  [{it['type']:5}] {str(it['actor'])[:26]:26} "
              f"files={len(files)} {str(it['permalink'])[:62]}")
    return 0


def build_parser():
    p = argparse.ArgumentParser(
        prog='reelvault',
        description='ReelVault POC: discover and retrieve Facebook feed content '
                    'using a browser-exported cookies.txt.')
    p.add_argument('--cookies', default='cookies.txt',
                   help='Facebook cookies.txt exported from a logged-in browser')
    p.add_argument('--ig-cookies', default='cookies_instagram.txt',
                   help='Instagram cookies.txt (used by the ig-* subcommands)')
    p.add_argument('--reddit-cookies', default='cookies_reddit.txt',
                   help='Reddit cookies.txt (used by the reddit subcommand)')
    p.add_argument('--x-cookies', default='cookies_x.txt',
                   help='X cookies.txt (used by the x subcommand)')
    p.add_argument('--tiktok-cookies', default='cookies_tiktok.txt',
                   help='TikTok cookies.txt (used by the tiktok subcommand)')
    p.add_argument('--out', default='vault', help='local storage directory (default: vault)')
    p.add_argument('-v', '--verbose', action='store_true')
    sub = p.add_subparsers(dest='command', required=True)

    sub.add_parser('check', help='verify cookies authenticate').set_defaults(func=cmd_check)

    for name, func, helptext in (
            ('discover', cmd_discover, 'discover feed content (metadata only)'),
            ('fetch', cmd_fetch, 'discover and download media')):
        sp = sub.add_parser(name, help=helptext)
        sp.add_argument('-n', '--limit', type=int, default=20,
                        help='maximum items to process (default: 20)')
        sp.add_argument('--per-page', type=int, default=6,
                        help='stories requested per feed page (default: 6)')
        sp.add_argument('--include-sponsored', action='store_true',
                        help='keep sponsored/ad units (dropped by default)')
        sp.set_defaults(func=func)

    fetch = sub.choices['fetch']
    fetch.add_argument('--types', help='comma-separated subset: reel,video,photo,album,link,text')
    fetch.add_argument('--gallery-dl', action='store_true',
                       help='use gallery-dl for photo/album posts instead of direct CDN fetch')
    fetch.add_argument('--skip-existing', action='store_true',
                       help='skip items already present in the vault')
    fetch.add_argument('--timeout', type=int, default=300,
                       help='per-download timeout in seconds (default: 300)')

    cre = sub.add_parser('creator', help='download reels from a specific creator')
    cre.add_argument('target', help='handle or URL, e.g. KodeKloudHQ or '
                                    'https://www.facebook.com/KodeKloudHQ/reels/')
    cre.add_argument('-n', '--limit', type=int, default=5,
                     help='maximum reels to take (default: 5)')
    cre.add_argument('--no-download', action='store_true',
                     help='discover and record metadata only')
    cre.add_argument('--skip-existing', action='store_true',
                     help='skip reels already present in the vault')
    cre.add_argument('--timeout', type=int, default=300,
                     help='per-download timeout in seconds (default: 300)')
    cre.set_defaults(func=cmd_creator)

    # -- Instagram ----------------------------------------------------
    sub.add_parser('ig-check', help='verify Instagram cookies authenticate'
                   ).set_defaults(func=cmd_ig_check)

    for name, func, helptext in (
            ('ig-discover', cmd_ig_discover, 'discover Instagram feed content (metadata only)'),
            ('ig-fetch', cmd_ig_fetch, 'discover and download Instagram feed media')):
        sp = sub.add_parser(name, help=helptext)
        sp.add_argument('-n', '--limit', type=int, default=5,
                        help='maximum items to process (default: 5)')
        sp.add_argument('--per-page', type=int, default=8,
                        help='posts requested per feed page (default: 8)')
        sp.add_argument('--include-sponsored', action='store_true',
                        help='keep sponsored/ad units (dropped by default)')
        sp.set_defaults(func=func)

    igf = sub.choices['ig-fetch']
    igf.add_argument('--types', help='comma-separated subset: reel,video,photo,album')
    igf.add_argument('--gallery-dl', action='store_true',
                     help='use gallery-dl for photo/album posts instead of direct CDN fetch')
    igf.add_argument('--skip-existing', action='store_true',
                     help='skip items already present in the vault')
    igf.add_argument('--timeout', type=int, default=300,
                     help='per-download timeout in seconds (default: 300)')

    igc = sub.add_parser('ig-creator', help="download a specific Instagram creator's content")
    igc.add_argument('target', help='handle or URL, e.g. mercedesamg or '
                                    'https://www.instagram.com/mercedesamg/')
    igc.add_argument('-n', '--limit', type=int, default=5,
                     help='maximum items to take (default: 5)')
    igc.add_argument('--reels-only', action='store_true',
                     help='keep only reels (product_type=clips)')
    igc.add_argument('--no-download', action='store_true',
                     help='discover and record metadata only')
    igc.add_argument('--skip-existing', action='store_true',
                     help='skip items already present in the vault')
    igc.add_argument('--timeout', type=int, default=300,
                     help='per-download timeout in seconds (default: 300)')
    igc.set_defaults(func=cmd_ig_creator)

    # -- Reddit -------------------------------------------------------
    rd = sub.add_parser('reddit', help='fetch Reddit home or a custom feed')
    rd.add_argument('--feed', help='custom feed name or URL '
                                   '(e.g. testfeed or /user/<u>/m/testfeed/)')
    rd.add_argument('--list-feeds', action='store_true',
                    help="discover the account's own custom feeds and exit")
    rd.add_argument('-n', '--limit', type=int, default=3,
                    help='maximum items to process (default: 3)')
    rd.add_argument('--no-download', action='store_true',
                    help='discover and record metadata only')
    rd.add_argument('--timeout', type=int, default=300,
                    help='per-download timeout in seconds (default: 300)')
    rd.set_defaults(func=cmd_reddit)

    # -- X ------------------------------------------------------------
    xp = sub.add_parser('x', help='fetch videos from the X home timeline')
    xp.add_argument('-n', '--limit', type=int, default=2,
                    help='maximum videos to fetch (default: 2)')
    xp.add_argument('--no-download', action='store_true',
                    help='discover and record metadata only')
    xp.add_argument('--timeout', type=int, default=300,
                    help='per-download timeout in seconds (default: 300)')
    xp.set_defaults(func=cmd_x)

    # -- TikTok -------------------------------------------------------
    tt = sub.add_parser('tiktok', help='fetch videos from the TikTok home page')
    tt.add_argument('-n', '--limit', type=int, default=2,
                    help='maximum videos to fetch (default: 2)')
    tt.add_argument('--no-download', action='store_true',
                    help='discover and record metadata only')
    tt.add_argument('--timeout', type=int, default=300,
                    help='per-download timeout in seconds (default: 300)')
    tt.set_defaults(func=cmd_tiktok)

    lst = sub.add_parser('list', help='list vault contents')
    lst.add_argument('--json', action='store_true')
    lst.set_defaults(func=cmd_list)
    return p


def main(argv=None):
    args = build_parser().parse_args(argv)
    setup_logging(args.verbose)
    try:
        return args.func(args)
    except AuthError as exc:
        log.error('%s', exc)
        print(f'\nAuthentication problem: {exc}', file=sys.stderr)
        return 2
    except KeyboardInterrupt:
        print('\nInterrupted.', file=sys.stderr)
        return 130


if __name__ == '__main__':
    sys.exit(main())
