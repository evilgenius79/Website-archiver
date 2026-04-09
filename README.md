# Website Archiver

A self-hosted tool for archiving websites locally with a web-based control panel. Supports downloading live websites and recovering sites from the [Wayback Machine](https://web.archive.org/) when the original is no longer available.

![Python](https://img.shields.io/badge/python-3.8%2B-blue)
![License](https://img.shields.io/badge/license-MIT-green)

---

## Features

### Live Website Archiving
- Breadth-first crawler that mirrors an entire live website
- Downloads HTML, CSS, JavaScript, images, fonts, and other assets
- Automatically rewrites all links to relative paths for offline browsing
- Configurable crawl depth (max pages) and politeness delay
- Respects same-domain boundaries to avoid crawling the entire internet

### Wayback Machine Recovery
- Recovers websites that are no longer online using archive.org snapshots
- **Hybrid discovery**: combines CDX API index queries with link extraction from downloaded pages to find all archived content
- **Subdomain-aware**: automatically discovers and fetches assets from `cdn.example.com`, `images.example.com`, etc.
- **Snapshot consistency**: picks the best timestamp per URL so the archived site is coherent
- Strips all Wayback Machine injected toolbars, scripts, and styles
- Rewrites Wayback URLs back to clean local relative paths
- Check availability before downloading to see how many snapshots exist
- Optionally target a specific date (e.g., "what did this site look like in 2020?")

### Web Control Panel
- Clean dark-themed UI accessible from your browser
- **New Archive** tab: choose between Live Website or Wayback Machine source
- **Jobs** tab: real-time progress tracking with auto-refreshing status
- **Archives** tab: browse, view, or delete your saved archives
- One-click "Check" button to verify if a site exists on archive.org

### Local Browsing
- Archived sites are served through the built-in web server
- Click "Browse" on any archive to open it in a new tab
- All links work locally — navigate the archived site as if it were live

---

## Quick Start

### Prerequisites
- Python 3.8 or higher
- pip

### Installation

```bash
# Clone the repository
git clone https://github.com/evilgenius79/Website-archiver.git
cd Website-archiver

# Install dependencies
pip install -r requirements.txt

# Start the server
python app.py
```

Open **http://localhost:5000** in your browser.

### Command-Line Options

```bash
python app.py --host 127.0.0.1 --port 5000        # Default
python app.py --host 0.0.0.0 --port 8080           # Bind to all interfaces
python app.py --debug                                # Enable debug mode (development only)
```

---

## Usage

### Archive a Live Website

1. Go to the **New Archive** tab
2. Select **Live Website**
3. Enter the URL (e.g., `https://example.com`)
4. Set the maximum number of pages to download
5. Click **Start Archiving**
6. Monitor progress in the **Jobs** tab

### Recover a Site from the Wayback Machine

1. Go to the **New Archive** tab
2. Select **Wayback Machine**
3. Enter the URL of the original site (even if it's offline)
4. Click **Check** to see if archive.org has snapshots
5. Optionally enter a date (YYYYMMDD) to target a specific snapshot
6. Click **Start Archiving**
7. The tool will discover and download all archived pages, images, CSS, and JS

### Browse Archived Sites

1. Go to the **Archives** tab
2. Click **Browse** on any completed archive
3. The site opens in a new tab — all links work locally

---

## Project Structure

```
Website-archiver/
├── app.py                  # Flask application & API server
├── requirements.txt        # Python dependencies
├── archiver/
│   ├── __init__.py
│   ├── crawler.py          # Live website crawler (BFS)
│   ├── wayback.py          # Wayback Machine downloader (hybrid CDX + crawl)
│   ├── models.py           # SQLite database models for jobs & archives
│   └── utils.py            # URL handling, path safety, link rewriting
├── templates/
│   └── index.html          # Web UI template
├── static/
│   ├── css/style.css       # Control panel styles
│   └── js/app.js           # Frontend JavaScript
└── archives/               # Downloaded sites stored here (auto-created)
```

---

## API Reference

All endpoints accept and return JSON.

### Jobs

| Method | Endpoint | Description |
|--------|----------|-------------|
| `GET` | `/api/jobs` | List all jobs |
| `GET` | `/api/jobs/<id>` | Get job status and details |
| `POST` | `/api/jobs` | Create a new archive job |
| `POST` | `/api/jobs/<id>/cancel` | Cancel a running job |

**Create job payload:**
```json
{
  "url": "https://example.com",
  "source": "live",
  "max_pages": 500,
  "timestamp": "20230101"
}
```
- `source`: `"live"` for direct crawl, `"wayback"` for archive.org
- `max_pages`: 1–10,000 (default 500)
- `timestamp`: Wayback snapshot date, YYYYMMDD format (optional, defaults to latest)

### Archives

| Method | Endpoint | Description |
|--------|----------|-------------|
| `GET` | `/api/archives` | List all completed archives |
| `DELETE` | `/api/archives/<id>` | Delete an archive and its files |

### Wayback

| Method | Endpoint | Description |
|--------|----------|-------------|
| `POST` | `/api/wayback/check` | Check archive.org for available snapshots |

### Browsing

| Method | Endpoint | Description |
|--------|----------|-------------|
| `GET` | `/browse/<archive_id>/` | Browse an archived site locally |
| `GET` | `/browse/<archive_id>/<path>` | Serve a specific file from the archive |

---

## Security

This tool includes several security protections:

- **SSRF Prevention**: Blocks requests to localhost, private IPs (10.x, 172.16.x, 192.168.x), reserved ranges, loopback, and link-local addresses. Also blocks internal TLDs (.local, .internal, .corp, .lan).
- **Path Traversal Protection**: All file paths are sanitized and verified to stay within the archive directory. `../` sequences in URLs cannot escape the output folder.
- **SQL Injection Prevention**: All database queries use parameterized statements. Column names in dynamic updates are whitelisted.
- **Input Validation**: URLs must be http/https with valid hostnames. Max pages is capped at 10,000. Wayback timestamps are validated as numeric digits.
- **Safe Defaults**: Debug mode is off by default. Server binds to `127.0.0.1` (localhost only) by default.
- **Protocol Restriction**: Only HTTP and HTTPS URLs are accepted.

---

## How It Works

### Live Crawling
The crawler starts at your URL and does a breadth-first traversal. For each page it downloads, it parses the HTML to find links to other pages, stylesheets, scripts, and images on the same domain. Each resource is saved to disk in a directory structure that mirrors the URL path. All links in HTML and CSS are rewritten from absolute URLs to relative file paths so the archived site works when opened locally.

### Wayback Machine Recovery
The Wayback downloader uses a two-phase hybrid approach:

1. **CDX Discovery**: Queries archive.org's CDX API with wildcard patterns (`domain/*`, `*.domain/*`) to find all archived URLs. Paginates through large result sets. Deduplicates by URL and picks the best snapshot timestamp for each page.

2. **Link Crawling**: As each page is downloaded, its HTML and CSS are parsed for additional linked resources (images, scripts, fonts, etc.) that may not have appeared in the CDX index. These are looked up on archive.org and fetched if available.

The Wayback content is cleaned of all injected elements (toolbar, analytics scripts, wombat.js) and URLs pointing to `web.archive.org/web/...` are rewritten to local relative paths.

---

## License

MIT License. See [LICENSE](LICENSE) for details.
