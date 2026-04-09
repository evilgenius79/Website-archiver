"""Wayback Machine downloader — retrieves archived snapshots from archive.org."""

import os
import time
import logging
import re
from urllib.parse import urlparse, urljoin

import requests
from bs4 import BeautifulSoup

from .utils import url_to_filepath, get_domain, normalize_url

logger = logging.getLogger(__name__)

CDX_API = 'https://web.archive.org/cdx/search/cdx'
WAYBACK_BASE = 'https://web.archive.org/web'


class WaybackDownloader:
    """Download an archived website from the Wayback Machine."""

    def __init__(self, target_url, output_dir, max_pages=500, delay=0.5,
                 timestamp=None, on_progress=None):
        self.target_url = target_url if '://' in target_url else f'https://{target_url}'
        self.domain = get_domain(self.target_url)
        self.output_dir = output_dir
        self.max_pages = max_pages
        self.delay = delay
        self.timestamp = timestamp  # specific snapshot timestamp, or None for latest
        self.on_progress = on_progress

        self.downloaded = 0
        self.errors = []
        self.cancelled = False

        self.session = requests.Session()
        self.session.headers.update({
            'User-Agent': 'Mozilla/5.0 (compatible; WebsiteArchiver/1.0)'
        })

    def cancel(self):
        self.cancelled = True

    def get_available_snapshots(self):
        """Query the CDX API for available snapshots of the target domain.

        Returns a list of unique URLs that have been archived.
        """
        params = {
            'url': f'{self.domain}/*',
            'output': 'json',
            'fl': 'timestamp,original,mimetype,statuscode',
            'filter': 'statuscode:200',
            'collapse': 'urlkey',
            'limit': self.max_pages,
        }
        if self.timestamp:
            params['to'] = self.timestamp
            params['closest'] = self.timestamp

        resp = self.session.get(CDX_API, params=params, timeout=60)
        resp.raise_for_status()
        data = resp.json()

        if len(data) < 2:
            return []

        headers = data[0]
        rows = data[1:]

        snapshots = []
        for row in rows:
            entry = dict(zip(headers, row))
            snapshots.append(entry)

        return snapshots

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

    def download(self):
        """Download all available pages from the Wayback Machine."""
        snapshots = self.get_available_snapshots()
        if not snapshots:
            return {
                'downloaded': 0,
                'errors': 0,
                'error_details': [{'url': self.target_url,
                                   'error': 'No snapshots found on archive.org'}],
                'cancelled': False,
            }

        total = len(snapshots)
        for snapshot in snapshots:
            if self.cancelled or self.downloaded >= self.max_pages:
                break

            original_url = snapshot['original']
            timestamp = snapshot['timestamp']

            try:
                self._download_snapshot(original_url, timestamp)
                self.downloaded += 1
                if self.on_progress:
                    self.on_progress(self.downloaded, total, original_url)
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
            html = self._clean_wayback_html(html, original_url)
            with open(filepath, 'w', encoding='utf-8') as f:
                f.write(html)
        elif 'text/css' in content_type:
            css = resp.text
            css = self._clean_wayback_css(css, original_url)
            with open(filepath, 'w', encoding='utf-8') as f:
                f.write(css)
        else:
            with open(filepath, 'wb') as f:
                for chunk in resp.iter_content(8192):
                    f.write(chunk)

    def _clean_wayback_html(self, html, original_url):
        """Remove Wayback Machine injected elements and rewrite links."""
        soup = BeautifulSoup(html, 'lxml')

        # Remove Wayback Machine toolbar and injected scripts
        for element_id in ['wm-ipp-base', 'wm-ipp', 'wm-ipp-print',
                           'donato', 'playback']:
            el = soup.find(id=element_id)
            if el:
                el.decompose()

        # Remove Wayback-injected scripts
        for script in soup.find_all('script'):
            src = script.get('src', '')
            text = script.string or ''
            if ('archive.org' in src or 'web.archive.org' in text or
                    '//archive.org' in src or '_wm.' in text):
                script.decompose()

        # Remove Wayback-injected styles
        for link in soup.find_all('link'):
            href = link.get('href', '')
            if 'archive.org' in href:
                link.decompose()

        # Rewrite remaining links: strip Wayback URL prefixes
        tag_attrs = [
            ('a', 'href'), ('link', 'href'), ('script', 'src'),
            ('img', 'src'), ('source', 'src'), ('video', 'src'),
            ('audio', 'src'), ('iframe', 'src'),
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
                # Strip Wayback prefix
                match = wayback_pattern.match(val)
                if match:
                    val = match.group(1)

                parsed = urlparse(val)
                if parsed.netloc and parsed.netloc == self.domain:
                    local_path = url_to_filepath(val, '')
                    current_file = url_to_filepath(original_url, '')
                    current_dir = os.path.dirname(current_file)
                    if current_dir:
                        rel = os.path.relpath(local_path, current_dir)
                    else:
                        rel = local_path
                    tag[attr] = rel
                elif not parsed.netloc:
                    # Already relative, resolve and localize
                    absolute = urljoin(original_url, val)
                    abs_parsed = urlparse(absolute)
                    if abs_parsed.netloc == self.domain:
                        local_path = url_to_filepath(absolute, '')
                        current_file = url_to_filepath(original_url, '')
                        current_dir = os.path.dirname(current_file)
                        if current_dir:
                            rel = os.path.relpath(local_path, current_dir)
                        else:
                            rel = local_path
                        tag[attr] = rel

        return str(soup)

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
            if parsed.netloc == self.domain:
                local_path = url_to_filepath(real_url, '')
                current_file = url_to_filepath(original_url, '')
                current_dir = os.path.dirname(current_file)
                if current_dir:
                    rel = os.path.relpath(local_path, current_dir)
                else:
                    rel = local_path
                return f'url({rel})'
            return f'url({real_url})'

        css = wayback_url_pattern.sub(rewrite, css)
        return css
