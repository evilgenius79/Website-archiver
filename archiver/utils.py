"""Shared utility functions for the archiver."""

import os
import re
from urllib.parse import urlparse, urljoin, urlunparse, unquote


def sanitize_filename(name):
    """Convert a string into a safe filesystem name."""
    name = re.sub(r'[<>:"/\\|?*]', '_', name)
    name = name.strip('. ')
    return name or 'unnamed'


def url_to_filepath(url, base_dir):
    """Convert a URL to a local file path for storage.

    Maps URL paths to filesystem paths, adding index.html for directory-like URLs.
    """
    parsed = urlparse(url)
    path = unquote(parsed.path)

    if not path or path == '/':
        path = '/index.html'
    elif path.endswith('/'):
        path = path + 'index.html'
    elif '.' not in os.path.basename(path):
        path = path + '/index.html'

    # Include query string in filename if present
    if parsed.query:
        dir_part = os.path.dirname(path)
        base_part = os.path.basename(path)
        name, ext = os.path.splitext(base_part)
        query_hash = sanitize_filename(parsed.query)[:50]
        path = os.path.join(dir_part, f"{name}_{query_hash}{ext}")

    # Build filesystem path
    filepath = os.path.join(base_dir, parsed.netloc, path.lstrip('/'))
    return filepath


def rewrite_links(html, original_url, base_dir, domain):
    """Rewrite absolute links in HTML to relative local paths."""
    from bs4 import BeautifulSoup

    soup = BeautifulSoup(html, 'lxml')

    tag_attrs = [
        ('a', 'href'), ('link', 'href'),
        ('script', 'src'), ('img', 'src'),
        ('source', 'src'), ('source', 'srcset'),
        ('video', 'src'), ('audio', 'src'),
        ('iframe', 'src'),
    ]

    for tag_name, attr in tag_attrs:
        for tag in soup.find_all(tag_name):
            val = tag.get(attr)
            if not val:
                continue
            absolute = urljoin(original_url, val)
            parsed = urlparse(absolute)
            if parsed.netloc == domain:
                local_path = url_to_filepath(absolute, '')
                # Make relative from the current file's directory
                current_file = url_to_filepath(original_url, '')
                current_dir = os.path.dirname(current_file)
                if current_dir:
                    rel = os.path.relpath(local_path, current_dir)
                else:
                    rel = local_path
                tag[attr] = rel

    return str(soup)


def rewrite_css_urls(css_text, original_url, domain):
    """Rewrite url() references in CSS to local paths."""
    def replace_url(match):
        url_val = match.group(1).strip('\'"')
        if url_val.startswith('data:'):
            return match.group(0)
        absolute = urljoin(original_url, url_val)
        parsed = urlparse(absolute)
        if parsed.netloc == domain:
            local_path = url_to_filepath(absolute, '')
            current_file = url_to_filepath(original_url, '')
            current_dir = os.path.dirname(current_file)
            if current_dir:
                rel = os.path.relpath(local_path, current_dir)
            else:
                rel = local_path
            return f'url({rel})'
        return match.group(0)

    return re.sub(r'url\(([^)]+)\)', replace_url, css_text)


def get_domain(url):
    """Extract the domain (netloc) from a URL."""
    return urlparse(url).netloc


def normalize_url(url):
    """Normalize a URL by removing fragments and standardizing."""
    parsed = urlparse(url)
    return urlunparse((parsed.scheme, parsed.netloc, parsed.path,
                       parsed.params, parsed.query, ''))
