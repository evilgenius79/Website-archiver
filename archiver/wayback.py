"""Wayback Machine downloader — retrieves archived snapshots from archive.org.

Uses a hybrid strategy:
1. CDX API queries to discover all archived URLs (with pagination for large sites)
2. HTML/CSS parsing of downloaded pages to discover additional linked resources
3. Subdomain-aware: discovers and fetches assets from related subdomains
4. Picks the best snapshot timestamp for consistency across the whole site
"""

import os
import time
import logging
import re
from urllib.parse import urlparse, urljoin
from collections import deque

import requests
from bs4 import BeautifulSoup

from .utils import url_to_filepath, get_domain, normalize_url

logger = logging.getLogger(__name__)

CDX_API = 'https://web.archive.org/cdx/search/cdx'
WAYBACK_BASE = 'https://web.archive.org/web'

# Maximum number of results per CDX API page
CDX_PAGE_SIZE = 5000


class WaybackDownloader:
    """Download an archived website from the Wayback Machine.

    Hybrid approach: CDX index discovery + link extraction from downloaded pages.
    """

    def __init__(self, target_url, output_dir, max_pages=500, delay=0.5,
                 timestamp=None, on_progress=None):
        self.target_url = target_url if '://' in target_url else f'https://{target_url}'
        self.domain = get_domain(self.target_url)
        # Build base domain (strip www.) for subdomain matching
        self.base_domain = self.domain.lstrip('www.')
        self.output_dir = output_dir
        self.max_pages = max_pages
        self.delay = delay
        self.timestamp = timestamp  # specific snapshot timestamp, or None for latest
        self.on_progress = on_progress

        self.downloaded = 0
        self.errors = []
        self.cancelled = False

        # Track what we've already downloaded or queued to avoid duplicates
        self.seen_urls = set()
        # Queue of (original_url, timestamp) pairs to download
        self.queue = deque()
        # Cache: original_url -> best timestamp (from CDX)
        self.url_timestamps = {}
        # Discovered subdomains
        self.known_subdomains = set()

        self.session = requests.Session()
        self.session.headers.update({
            'User-Agent': 'Mozilla/5.0 (compatible; WebsiteArchiver/1.0)'
        })

    def cancel(self):
        self.cancelled = True

    def _is_same_site(self, netloc):
        """Check if a netloc belongs to the same site (including subdomains)."""
        netloc = netloc.lower()
        return (netloc == self.domain or
                netloc == self.base_domain or
                netloc.endswith('.' + self.base_domain))

    # ------------------------------------------------------------------
    # CDX API interaction
    # ------------------------------------------------------------------

    def _query_cdx(self, url_pattern, extra_params=None):
        """Query the CDX API with pagination support. Yields snapshot dicts."""
        params = {
            'url': url_pattern,
            'output': 'json',
            'fl': 'timestamp,original,mimetype,statuscode,digest',
            'filter': 'statuscode:200',
            'pageSize': CDX_PAGE_SIZE,
        }
        if extra_params:
            params.update(extra_params)

        # First, find how many pages there are
        count_params = {**params, 'showNumPages': 'true'}
        try:
            resp = self.session.get(CDX_API, params=count_params, timeout=60)
            resp.raise_for_status()
            num_pages = int(resp.text.strip())
        except Exception:
            num_pages = 1

        for page in range(num_pages):
            if self.cancelled:
                break
            page_params = {**params, 'page': page}
            try:
                resp = self.session.get(CDX_API, params=page_params, timeout=60)
                resp.raise_for_status()
                data = resp.json()
            except Exception as e:
                logger.warning("CDX page %d failed: %s", page, e)
                continue

            if len(data) < 2:
                continue

            headers = data[0]
            for row in data[1:]:
                yield dict(zip(headers, row))

    def get_available_snapshots(self):
        """Discover all archived URLs for the site via CDX API.

        Queries multiple patterns to catch subdomains and protocol variants.
        Deduplicates by URL and picks the best timestamp for each.
        """
        # Patterns to search: main domain + wildcard subdomains
        patterns = [
            f'{self.domain}/*',
        ]
        # Also search bare domain (without www) and *.base_domain
        if self.domain != self.base_domain:
            patterns.append(f'{self.base_domain}/*')
        patterns.append(f'*.{self.base_domain}/*')

        best_snapshots = {}  # original_url -> snapshot dict

        for pattern in patterns:
            if self.cancelled:
                break
            logger.info("Querying CDX for pattern: %s", pattern)

            extra = {}
            if self.timestamp:
                # Get snapshots closest to the requested timestamp
                extra['closest'] = self.timestamp
                extra['sort'] = 'closest'

            for snap in self._query_cdx(pattern, extra):
                original = normalize_url(snap['original'])
                # Keep the snapshot closest to the target timestamp,
                # or the latest if no timestamp specified
                if original not in best_snapshots:
                    best_snapshots[original] = snap
                elif self.timestamp:
                    # Closer to target is better
                    current_dist = abs(int(snap['timestamp']) - int(self.timestamp))
                    best_dist = abs(int(best_snapshots[original]['timestamp']) - int(self.timestamp))
                    if current_dist < best_dist:
                        best_snapshots[original] = snap
                else:
                    # Prefer newer
                    if snap['timestamp'] > best_snapshots[original]['timestamp']:
                        best_snapshots[original] = snap

                # Track subdomains
                netloc = urlparse(snap['original']).netloc
                if self._is_same_site(netloc):
                    self.known_subdomains.add(netloc)

            if len(best_snapshots) >= self.max_pages * 2:
                break  # We have plenty to work with

        return list(best_snapshots.values())

    def get_snapshot_dates(self):
        """Get a list of distinct snapshot dates for the main URL."""
        params = {
            'url': self.target_url,
            'output': 'json',
            'fl': 'timestamp',
            'limit': 100,
        }
        resp = self.session.get(CDX_API, params=params, timeout=30)
        resp.raise_for_status()
        data = resp.json()
        if len(data) < 2:
            return []
        return [row[0] for row in data[1:]]

    # ------------------------------------------------------------------
    # Timestamp lookup for discovered URLs
    # ------------------------------------------------------------------

    def _find_best_timestamp(self, url):
        """Look up the best available timestamp for a URL on archive.org."""
        # Check cache first
        normalized = normalize_url(url)
        if normalized in self.url_timestamps:
            return self.url_timestamps[normalized]

        try:
            params = {
                'url': url,
                'output': 'json',
                'fl': 'timestamp',
                'filter': 'statuscode:200',
                'limit': 1,
            }
            if self.timestamp:
                params['closest'] = self.timestamp
                params['sort'] = 'closest'
            else:
                params['sort'] = 'reverse'  # Latest first

            resp = self.session.get(CDX_API, params=params, timeout=15)
            resp.raise_for_status()
            data = resp.json()
            if len(data) >= 2:
                ts = data[1][0]
                self.url_timestamps[normalized] = ts
                return ts
        except Exception:
            pass

        return None

    # ------------------------------------------------------------------
    # Main download loop
    # ------------------------------------------------------------------

    def download(self):
        """Download all available pages from the Wayback Machine.

        Phase 1: Query CDX to build initial URL list.
        Phase 2: Download pages, parsing HTML/CSS for additional URLs,
                 and fetching those from Wayback too (hybrid crawl).
        """
        # Phase 1: CDX discovery
        snapshots = self.get_available_snapshots()
        if not snapshots:
            return {
                'downloaded': 0,
                'errors': 0,
                'error_details': [{'url': self.target_url,
                                   'error': 'No snapshots found on archive.org'}],
                'cancelled': False,
            }

        # Seed the queue with CDX results
        for snap in snapshots:
            original = normalize_url(snap['original'])
            if original not in self.seen_urls:
                self.seen_urls.add(original)
                self.url_timestamps[original] = snap['timestamp']
                self.queue.append((snap['original'], snap['timestamp']))

        total_discovered = len(self.queue)

        # Phase 2: Download + discover loop
        while self.queue and self.downloaded < self.max_pages and not self.cancelled:
            original_url, timestamp = self.queue.popleft()

            try:
                self._download_snapshot(original_url, timestamp)
                self.downloaded += 1
                if self.on_progress:
                    self.on_progress(self.downloaded,
                                     max(total_discovered, self.downloaded + len(self.queue)),
                                     original_url)
            except Exception as e:
                logger.warning("Failed to download %s: %s", original_url, e)
                self.errors.append({'url': original_url, 'error': str(e)})

            if self.delay > 0:
                time.sleep(self.delay)

        return {
            'downloaded': self.downloaded,
            'errors': len(self.errors),
            'error_details': self.errors[:20],
            'cancelled': self.cancelled,
        }

    def _download_snapshot(self, original_url, timestamp):
        """Download a single snapshot from the Wayback Machine."""
        # Use 'id_' flag to get the original content without Wayback toolbar
        wayback_url = f'{WAYBACK_BASE}/{timestamp}id_/{original_url}'

        resp = self.session.get(wayback_url, timeout=30)
        resp.raise_for_status()

        content_type = resp.headers.get('Content-Type', '')
        filepath = url_to_filepath(original_url, self.output_dir)
        os.makedirs(os.path.dirname(filepath), exist_ok=True)

        if 'text/html' in content_type:
            html = resp.text
            # Discover linked resources before cleaning
            self._extract_links_from_html(html, original_url)
            html = self._clean_wayback_html(html, original_url)
            with open(filepath, 'w', encoding='utf-8') as f:
                f.write(html)
        elif 'text/css' in content_type:
            css = resp.text
            self._extract_links_from_css(css, original_url)
            css = self._clean_wayback_css(css, original_url)
            with open(filepath, 'w', encoding='utf-8') as f:
                f.write(css)
        else:
            with open(filepath, 'wb') as f:
                for chunk in resp.iter_content(8192):
                    f.write(chunk)

    # ------------------------------------------------------------------
    # Link extraction from downloaded content (hybrid crawl)
    # ------------------------------------------------------------------

    def _extract_links_from_html(self, html, base_url):
        """Parse HTML to discover additional URLs to fetch from Wayback."""
        soup = BeautifulSoup(html, 'lxml')

        tag_attrs = [
            ('a', 'href'), ('link', 'href'), ('script', 'src'),
            ('img', 'src'), ('source', 'src'), ('video', 'src'),
            ('video', 'poster'), ('audio', 'src'), ('iframe', 'src'),
            ('img', 'srcset'), ('source', 'srcset'),
        ]

        wayback_pattern = re.compile(
            r'https?://web\.archive\.org/web/\d+(?:id_|im_|js_|cs_|)/?(.+)',
            re.IGNORECASE
        )

        for tag_name, attr in tag_attrs:
            for tag in soup.find_all(tag_name):
                val = tag.get(attr)
                if not val:
                    continue

                # Handle srcset (comma-separated list of URLs)
                if attr == 'srcset':
                    for part in val.split(','):
                        url_part = part.strip().split()[0] if part.strip() else ''
                        if url_part:
                            self._maybe_queue_url(url_part, base_url, wayback_pattern)
                else:
                    self._maybe_queue_url(val, base_url, wayback_pattern)

        # Also check inline styles for url() references
        for tag in soup.find_all(style=True):
            for match in re.finditer(r'url\(([^)]+)\)', tag['style']):
                url_val = match.group(1).strip('\'"')
                if not url_val.startswith('data:'):
                    self._maybe_queue_url(url_val, base_url, wayback_pattern)

    def _extract_links_from_css(self, css, base_url):
        """Parse CSS to discover url() references to fetch from Wayback."""
        wayback_pattern = re.compile(
            r'https?://web\.archive\.org/web/\d+(?:id_|im_|js_|cs_|)/?(.+)',
            re.IGNORECASE
        )
        for match in re.finditer(r'url\(([^)]+)\)', css):
            url_val = match.group(1).strip('\'"')
            if not url_val.startswith('data:'):
                self._maybe_queue_url(url_val, base_url, wayback_pattern)

    def _maybe_queue_url(self, href, base_url, wayback_pattern):
        """Resolve a URL, check if it's same-site, and queue for download."""
        if not href or href.startswith(('data:', 'mailto:', 'tel:', 'javascript:', '#')):
            return

        # Strip any Wayback prefix to get the real URL
        wb_match = wayback_pattern.match(href)
        if wb_match:
            href = wb_match.group(1)
            # Re-add protocol if stripped
            if not href.startswith(('http://', 'https://')):
                href = 'https://' + href

        absolute = urljoin(base_url, href)
        parsed = urlparse(absolute)

        # Only queue same-site URLs (including subdomains)
        if not self._is_same_site(parsed.netloc):
            return

        normalized = normalize_url(absolute)
        if normalized in self.seen_urls:
            return

        # Check if this URL exists on archive.org
        ts = self._find_best_timestamp(absolute)
        if ts:
            self.seen_urls.add(normalized)
            self.url_timestamps[normalized] = ts
            self.queue.append((absolute, ts))
        else:
            # Mark as seen so we don't re-check
            self.seen_urls.add(normalized)

    # ------------------------------------------------------------------
    # Content cleaning
    # ------------------------------------------------------------------

    def _clean_wayback_html(self, html, original_url):
        """Remove Wayback Machine injected elements and rewrite links."""
        soup = BeautifulSoup(html, 'lxml')

        # Remove Wayback Machine toolbar and injected scripts
        for element_id in ['wm-ipp-base', 'wm-ipp', 'wm-ipp-print',
                           'donato', 'playback']:
            el = soup.find(id=element_id)
            if el:
                el.decompose()

        # Remove Wayback-injected comment blocks
        for comment in soup.find_all(string=lambda t: isinstance(t, type(soup.new_string('')))
                                     and 'FILE ARCHIVED ON' in str(t)):
            comment.extract()

        # Remove Wayback-injected scripts
        for script in soup.find_all('script'):
            src = script.get('src', '')
            text = script.string or ''
            if ('archive.org' in src or 'web.archive.org' in text or
                    '//archive.org' in src or '_wm.' in text or
                    'wombat.js' in src or 'analytics.js' in src):
                script.decompose()

        # Remove Wayback-injected link/style elements
        for link in soup.find_all('link'):
            href = link.get('href', '')
            if 'archive.org' in href:
                link.decompose()

        for style in soup.find_all('style'):
            text = style.string or ''
            if 'wm-ipp' in text or 'donato' in text:
                style.decompose()

        # Rewrite remaining links: strip Wayback URL prefixes, make local
        tag_attrs = [
            ('a', 'href'), ('link', 'href'), ('script', 'src'),
            ('img', 'src'), ('source', 'src'), ('video', 'src'),
            ('video', 'poster'), ('audio', 'src'), ('iframe', 'src'),
        ]
        wayback_pattern = re.compile(
            r'https?://web\.archive\.org/web/\d+(?:id_|im_|js_|cs_|)/?(https?://.*)',
            re.IGNORECASE
        )

        for tag_name, attr in tag_attrs:
            for tag in soup.find_all(tag_name):
                val = tag.get(attr)
                if not val:
                    continue

                # Handle srcset
                if attr in ('srcset',):
                    tag[attr] = self._rewrite_srcset(val, original_url, wayback_pattern)
                    continue

                tag[attr] = self._rewrite_url(val, original_url, wayback_pattern)

        # Also rewrite srcset on img and source tags
        for tag in soup.find_all(['img', 'source']):
            srcset = tag.get('srcset')
            if srcset:
                tag['srcset'] = self._rewrite_srcset(srcset, original_url, wayback_pattern)

        return str(soup)

    def _rewrite_url(self, val, original_url, wayback_pattern):
        """Rewrite a single URL value to a local relative path."""
        # Strip Wayback prefix
        match = wayback_pattern.match(val)
        if match:
            val = match.group(1)

        parsed = urlparse(val)
        if parsed.netloc and self._is_same_site(parsed.netloc):
            return self._make_relative(val, original_url)
        elif not parsed.netloc and not val.startswith(('data:', 'mailto:', '#', 'javascript:')):
            absolute = urljoin(original_url, val)
            abs_parsed = urlparse(absolute)
            if self._is_same_site(abs_parsed.netloc):
                return self._make_relative(absolute, original_url)
        return val

    def _rewrite_srcset(self, srcset, original_url, wayback_pattern):
        """Rewrite all URLs in a srcset attribute."""
        parts = []
        for entry in srcset.split(','):
            entry = entry.strip()
            if not entry:
                continue
            tokens = entry.split()
            if tokens:
                tokens[0] = self._rewrite_url(tokens[0], original_url, wayback_pattern)
            parts.append(' '.join(tokens))
        return ', '.join(parts)

    def _make_relative(self, target_url, current_url):
        """Convert an absolute URL to a relative local path."""
        local_path = url_to_filepath(target_url, '')
        current_file = url_to_filepath(current_url, '')
        current_dir = os.path.dirname(current_file)
        if current_dir:
            return os.path.relpath(local_path, current_dir)
        return local_path

    def _clean_wayback_css(self, css, original_url):
        """Remove Wayback Machine artifacts from CSS and rewrite urls."""
        # Strip Wayback comment blocks
        css = re.sub(r'/\*\s*FILE ARCHIVED ON.*?\*/', '', css, flags=re.DOTALL)

        # Rewrite url() references
        wayback_url_pattern = re.compile(
            r'url\(\s*[\'"]?https?://web\.archive\.org/web/\d+(?:id_|im_|js_|cs_|)/?(https?://[^)\'"]+)[\'"]?\s*\)'
        )

        def rewrite(match):
            real_url = match.group(1)
            parsed = urlparse(real_url)
            if self._is_same_site(parsed.netloc):
                rel = self._make_relative(real_url, original_url)
                return f'url({rel})'
            return f'url({real_url})'

        css = wayback_url_pattern.sub(rewrite, css)

        # Also rewrite non-Wayback-prefixed same-site URLs
        def rewrite_plain(match):
            url_val = match.group(1).strip('\'"')
            if url_val.startswith('data:') or 'web.archive.org' in url_val:
                return match.group(0)
            absolute = urljoin(original_url, url_val)
            parsed = urlparse(absolute)
            if self._is_same_site(parsed.netloc):
                rel = self._make_relative(absolute, original_url)
                return f'url({rel})'
            return match.group(0)

        css = re.sub(r'url\(([^)]+)\)', rewrite_plain, css)

        return css
