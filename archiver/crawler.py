"""Direct website crawler — downloads a live website for local browsing."""

import os
import re
import time
import logging
from urllib.parse import urlparse, urljoin
from collections import deque

import requests
from bs4 import BeautifulSoup

from .utils import (
    url_to_filepath, rewrite_links, rewrite_css_urls,
    get_domain, normalize_url, is_private_ip
)

logger = logging.getLogger(__name__)

# File extensions considered binary/asset (not parsed for links)
ASSET_EXTENSIONS = {
    '.jpg', '.jpeg', '.png', '.gif', '.webp', '.svg', '.ico', '.bmp', '.tiff',
    '.mp4', '.webm', '.ogg', '.mp3', '.wav', '.flac',
    '.woff', '.woff2', '.ttf', '.eot', '.otf',
    '.pdf', '.zip', '.gz', '.tar', '.rar',
    '.map', '.json',
}


class SiteCrawler:
    """Breadth-first crawler that mirrors a live website."""

    def __init__(self, start_url, output_dir, max_pages=500, delay=0.2,
                 on_progress=None):
        self.start_url = start_url if '://' in start_url else f'https://{start_url}'
        self.domain = get_domain(self.start_url)
        self.output_dir = output_dir
        self.max_pages = max_pages
        self.delay = delay
        self.on_progress = on_progress  # callback(downloaded, total_queued, current_url)

        self.visited = set()
        self.queue = deque()
        self.downloaded = 0
        self.errors = []
        self.cancelled = False

        self.session = requests.Session()
        self.session.headers.update({
            'User-Agent': 'Mozilla/5.0 (compatible; WebsiteArchiver/1.0)'
        })

    def cancel(self):
        self.cancelled = True

    def crawl(self):
        """Run the crawl. Returns a summary dict."""
        # SSRF check: verify the target doesn't resolve to a private IP
        if is_private_ip(self.domain):
            return {
                'downloaded': 0,
                'errors': 1,
                'error_details': [{'url': self.start_url,
                                   'error': 'Target resolves to a private/internal IP'}],
                'cancelled': False,
            }

        self.queue.append(self.start_url)
        self.visited.add(normalize_url(self.start_url))

        while self.queue and self.downloaded < self.max_pages and not self.cancelled:
            url = self.queue.popleft()
            try:
                self._download(url)
                self.downloaded += 1
                if self.on_progress:
                    self.on_progress(self.downloaded,
                                     self.downloaded + len(self.queue), url)
            except Exception as e:
                logger.warning("Failed to download %s: %s", url, e)
                self.errors.append({'url': url, 'error': str(e)})

            if self.delay > 0:
                time.sleep(self.delay)

        return {
            'downloaded': self.downloaded,
            'errors': len(self.errors),
            'error_details': self.errors[:20],
            'cancelled': self.cancelled,
        }

    def _download(self, url):
        """Download a single URL and extract links if HTML."""
        resp = self.session.get(url, timeout=30, stream=True)
        resp.raise_for_status()

        content_type = resp.headers.get('Content-Type', '')
        filepath = url_to_filepath(url, self.output_dir)

        os.makedirs(os.path.dirname(filepath), exist_ok=True)

        parsed_path = urlparse(url).path
        ext = os.path.splitext(parsed_path)[1].lower()

        if 'text/html' in content_type:
            html = resp.text
            # Extract and queue new links
            self._extract_links(html, url)
            # Rewrite links for local browsing
            html = rewrite_links(html, url, self.output_dir, self.domain)
            with open(filepath, 'w', encoding='utf-8') as f:
                f.write(html)

        elif 'text/css' in content_type:
            css = resp.text
            self._extract_css_urls(css, url)
            css = rewrite_css_urls(css, url, self.domain)
            with open(filepath, 'w', encoding='utf-8') as f:
                f.write(css)

        else:
            # Binary asset — write directly
            with open(filepath, 'wb') as f:
                for chunk in resp.iter_content(8192):
                    f.write(chunk)

    def _extract_links(self, html, base_url):
        """Parse HTML and queue same-domain links."""
        soup = BeautifulSoup(html, 'lxml')

        # Links from tags
        tag_attrs = [
            ('a', 'href'), ('link', 'href'), ('script', 'src'),
            ('img', 'src'), ('source', 'src'), ('video', 'src'),
            ('audio', 'src'), ('iframe', 'src'),
        ]
        for tag_name, attr in tag_attrs:
            for tag in soup.find_all(tag_name):
                val = tag.get(attr)
                if val:
                    self._maybe_queue(val, base_url)

        # Inline style url() references
        for tag in soup.find_all(style=True):
            for match in re.finditer(r'url\(([^)]+)\)', tag['style']):
                url_val = match.group(1).strip('\'"')
                self._maybe_queue(url_val, base_url)

    def _extract_css_urls(self, css, base_url):
        """Extract and queue url() references from CSS."""
        for match in re.finditer(r'url\(([^)]+)\)', css):
            url_val = match.group(1).strip('\'"')
            if not url_val.startswith('data:'):
                self._maybe_queue(url_val, base_url)

    def _maybe_queue(self, href, base_url):
        """Resolve a reference and queue it if it's on the same domain."""
        if not href or href.startswith(('data:', 'mailto:', 'tel:', 'javascript:')):
            return

        absolute = urljoin(base_url, href)
        parsed = urlparse(absolute)

        if parsed.netloc != self.domain:
            return

        normalized = normalize_url(absolute)
        if normalized not in self.visited:
            self.visited.add(normalized)
            self.queue.append(absolute)
