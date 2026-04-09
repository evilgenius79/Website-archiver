"""Shared utility functions for the archiver."""

import ipaddress
import os
import re
import socket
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

    # Build filesystem path — ensure it stays within base_dir
    safe_netloc = sanitize_filename(parsed.netloc)
    # Collapse any '..' segments to prevent path traversal
    clean_path = os.path.normpath(path.lstrip('/'))
    # After normpath, reject anything that still tries to escape
    if clean_path.startswith('..'):
        clean_path = sanitize_filename(clean_path)

    filepath = os.path.join(base_dir, safe_netloc, clean_path)

    # Final safety check: resolved path must be under base_dir
    if base_dir:
        real_base = os.path.realpath(base_dir)
        real_file = os.path.realpath(filepath)
        if not real_file.startswith(real_base + os.sep) and real_file != real_base:
            filepath = os.path.join(base_dir, safe_netloc, sanitize_filename(path))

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


def validate_url(url):
    """Validate and sanitize a user-provided URL.

    Returns (cleaned_url, error_message). error_message is None if valid.
    """
    if not url:
        return None, 'URL is required'

    # Add scheme if missing
    if '://' not in url:
        url = 'https://' + url

    parsed = urlparse(url)

    # Only allow http/https
    if parsed.scheme not in ('http', 'https'):
        return None, 'Only http and https URLs are supported'

    if not parsed.netloc:
        return None, 'Invalid URL: no domain found'

    # Block obviously internal/dangerous hostnames
    hostname = parsed.hostname or ''
    blocked_hosts = {'localhost', '127.0.0.1', '0.0.0.0', '::1', '[::1]'}
    if hostname.lower() in blocked_hosts:
        return None, 'Cannot archive localhost or loopback addresses'

    # Block IP addresses used directly (force domain names for public sites)
    try:
        ip = ipaddress.ip_address(hostname)
        if ip.is_private or ip.is_reserved or ip.is_loopback or ip.is_link_local:
            return None, f'Cannot archive private/internal IP address ({hostname})'
    except ValueError:
        pass  # Not an IP literal — it's a hostname, which is fine

    # Block common internal TLDs/patterns
    if hostname.endswith(('.local', '.internal', '.corp', '.lan')):
        return None, f'Cannot archive internal hostname ({hostname})'

    return url, None


def is_private_ip(hostname):
    """Check if a hostname resolves to a private/internal IP.

    Call this before actually connecting to prevent SSRF.
    Returns True if the address is private/internal.
    """
    try:
        addr_info = socket.getaddrinfo(hostname, None, socket.AF_UNSPEC,
                                       socket.SOCK_STREAM)
        for family, _, _, _, sockaddr in addr_info:
            ip = ipaddress.ip_address(sockaddr[0])
            if ip.is_private or ip.is_reserved or ip.is_loopback or ip.is_link_local:
                return True
    except (socket.gaierror, ValueError):
        pass
    return False


# Upper bound for max_pages to prevent resource exhaustion
MAX_PAGES_LIMIT = 10000
