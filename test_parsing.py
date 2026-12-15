"""Offline tests for the parsing paths the live feed sample did not exercise.

Run: python3 test_parsing.py
"""

import unittest

from reelvault.creator import extract_reels, normalise_handle, reels_url
from reelvault.discover import (classify, collect_edges, expand_units, extract_links,
                                extract_media, normalise_link, parse_chunks, parse_story)


class LinkNormalisation(unittest.TestCase):
    def test_unwraps_l_php_redirector(self):
        wrapped = ('https://l.facebook.com/l.php?u=https%3A%2F%2Fexample.com%2Fstory'
                   '&h=AT1abc')
        self.assertEqual(normalise_link(wrapped), 'https://example.com/story')

    def test_rejects_facebook_internal_urls(self):
        for url in ('https://www.facebook.com/photo.php?fbid=1',
                    'https://fb.watch/abc/',
                    'https://scontent-fra3-1.xx.fbcdn.net/v/t39.jpg'):
            self.assertIsNone(normalise_link(url), url)

    def test_keeps_external_urls(self):
        self.assertEqual(normalise_link('https://example.com/a'), 'https://example.com/a')

    def test_rejects_non_http(self):
        self.assertIsNone(normalise_link(None))
        self.assertIsNone(normalise_link('javascript:void(0)'))


class Classification(unittest.TestCase):
    def test_reel_from_permalink(self):
        self.assertEqual(classify('https://www.facebook.com/reel/123/', set(), [], [{}], []),
                         'reel')

    def test_plain_video(self):
        self.assertEqual(
            classify('https://www.facebook.com/u/videos/123/', {'video'}, [], [{'id': '1'}], []),
            'video')

    def test_album_from_multiple_photos(self):
        self.assertEqual(classify('https://x/posts/1', set(), [{}, {}], [], []), 'album')

    def test_single_photo(self):
        self.assertEqual(classify('https://x/posts/1', {'photo'}, [{}], [], []), 'photo')

    def test_shared_article_beats_preview_photo(self):
        """A shared article has a preview Photo but must classify as a link."""
        self.assertEqual(
            classify('https://x/posts/1', {'share'}, [{'id': 'preview'}], [],
                     [{'url': 'https://example.com/a'}]),
            'link')

    def test_link_without_photo(self):
        self.assertEqual(classify('https://x/posts/1', set(), [], [],
                                  [{'url': 'https://example.com'}]), 'link')

    def test_text_only(self):
        self.assertEqual(classify('https://x/posts/1', set(), [], [], []), 'text')


class MediaExtraction(unittest.TestCase):
    def test_picks_largest_photo_variant(self):
        node = {'__typename': 'Photo', 'id': 'p1',
                'photo_image': {'uri': 'https://cdn/big.jpg', 'width': 2048, 'height': 1536},
                'viewer_image': {'uri': 'https://cdn/small.jpg', 'width': 320, 'height': 240}}
        photos, _ = extract_media(node)
        self.assertEqual(photos[0]['image_url'], 'https://cdn/big.jpg')

    def test_video_direct_url_preference(self):
        node = {'__typename': 'Video', 'id': 'v1',
                'browser_native_sd_url': 'https://cdn/sd.mp4',
                'playable_url_quality_hd': 'https://cdn/hd.mp4',
                'permalink_url': 'https://www.facebook.com/reel/9/'}
        _, videos = extract_media(node)
        self.assertEqual(videos[0]['direct_url'], 'https://cdn/hd.mp4')

    def test_external_link_extracted_and_unwrapped(self):
        node = {'__typename': 'ExternalWebLink',
                'url': 'https://l.facebook.com/l.php?u=https%3A%2F%2Fnews.example%2Fx',
                'title': 'Headline'}
        links = extract_links(node)
        self.assertEqual(links[0]['url'], 'https://news.example/x')
        self.assertEqual(links[0]['title'], 'Headline')


class ChunkHandling(unittest.TestCase):
    def test_collect_edges_merges_streamed_chunks(self):
        body = '\n'.join([
            '{"data":{"viewer":{"news_feed":{"edges":[{"node":{"post_id":"1"}}]}}}}',
            '{"label":"stream","path":["viewer","news_feed","edges",1],'
            '"data":{"node":{"post_id":"2"}}}',
            '{"label":"defer","path":["viewer","news_feed"],'
            '"data":{"page_info":{"end_cursor":"CUR2","has_next_page":true}}}',
        ])
        edges, cursor, has_next = collect_edges(parse_chunks(body))
        self.assertEqual([e['node']['post_id'] for e in edges], ['1', '2'])
        self.assertEqual(cursor, 'CUR2')
        self.assertTrue(has_next)

    def test_malformed_lines_are_skipped(self):
        edges, _, _ = collect_edges(parse_chunks('not json\n{"data":{}}'))
        self.assertEqual(edges, [])

    def test_reels_tray_expands_into_separate_items(self):
        node = {'__typename': 'ShowcaseFeedUnit', 'id': 'tray',
                'showcase_item': [
                    {'attachment': {'story': {'post_id': 'r1', 'short_form_video_context': {
                        'video_owner': {'__typename': 'User', 'name': 'A', 'id': '1'}}}}},
                    {'attachment': {'story': {'post_id': 'r2'}}},
                ]}
        self.assertEqual([s['post_id'] for s in expand_units(node)], ['r1', 'r2'])

    def test_parse_story_resolves_reel_owner(self):
        story = {'post_id': 'r1',
                 'short_form_video_context': {
                     'video_owner': {'__typename': 'User', 'name': 'Creator', 'id': '9'}},
                 'attachments': [{'styles': {'attachment': {'media': {
                     '__typename': 'Video', 'id': 'v9',
                     'permalink_url': 'https://www.facebook.com/reel/9/'}}}}]}
        item = parse_story({'node': story})
        self.assertEqual(item['type'], 'reel')
        self.assertEqual(item['actor']['name'], 'Creator')


class CreatorReels(unittest.TestCase):
    def test_handle_from_various_inputs(self):
        for raw in ('KodeKloudHQ',
                    'https://www.facebook.com/KodeKloudHQ',
                    'https://www.facebook.com/KodeKloudHQ/reels/',
                    'https://m.facebook.com/KodeKloudHQ/?ref=x'):
            self.assertEqual(normalise_handle(raw), 'KodeKloudHQ', raw)

    def test_reels_url(self):
        self.assertEqual(reels_url('KodeKloudHQ'),
                         'https://www.facebook.com/KodeKloudHQ/reels/')

    def test_rejects_empty_handle(self):
        with self.assertRaises(ValueError):
            normalise_handle('')

    def test_extracts_only_short_form_video(self):
        """A Page's reels tab also contains ordinary videos; only reels qualify."""
        docs = [{'nodes': [
            {'__typename': 'Video', 'id': '111',
             'permalink_url': 'https://www.facebook.com/reel/111/',
             'owner': {'name': 'KodeKloud', 'id': '9'},
             'playable_duration_in_ms': 169045, 'width': 1080, 'height': 1920},
            {'__typename': 'Video', 'id': '222',
             'permalink_url': 'https://www.facebook.com/KodeKloudHQ/videos/222/',
             'owner': {'name': 'KodeKloud', 'id': '9'}},
        ]}]
        reels = extract_reels(docs)
        self.assertEqual([r['post_id'] for r in reels], ['111'])
        self.assertEqual(reels[0]['type'], 'reel')
        self.assertEqual(reels[0]['actor']['name'], 'KodeKloud')
        self.assertEqual(reels[0]['videos'][0]['height'], 1920)

    def test_owner_hint_used_when_node_has_no_owner(self):
        docs = [{'__typename': 'Video', 'id': '333',
                 'permalink_url': 'https://www.facebook.com/reel/333/'}]
        reels = extract_reels(docs, owner_hint='KodeKloud')
        self.assertEqual(reels[0]['actor']['name'], 'KodeKloud')

    def test_deduplicates_repeated_video_nodes(self):
        node = {'__typename': 'Video', 'id': '444',
                'permalink_url': 'https://www.facebook.com/reel/444/'}
        self.assertEqual(len(extract_reels([{'a': node, 'b': node}])), 1)


if __name__ == '__main__':
    unittest.main(verbosity=2)
