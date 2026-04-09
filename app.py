"""Website Archiver — Flask application with web UI and local browsing server."""

import os
import shutil
import threading
import logging
import json
import time

from flask import (Flask, render_template, request, jsonify, send_from_directory,
                   abort, redirect, url_for)

from archiver.crawler import SiteCrawler
from archiver.wayback import WaybackDownloader
from archiver.models import (
    init_db, create_job, update_job, get_job, get_all_jobs,
    create_archive, get_all_archives, delete_archive
)
from archiver.utils import get_domain

app = Flask(__name__)

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
ARCHIVES_DIR = os.path.join(BASE_DIR, 'archives')
os.makedirs(ARCHIVES_DIR, exist_ok=True)

logging.basicConfig(level=logging.INFO,
                    format='%(asctime)s [%(levelname)s] %(message)s')

# Track running jobs so they can be cancelled
running_jobs = {}  # job_id -> crawler/downloader instance


# ---------------------------------------------------------------------------
# Web UI
# ---------------------------------------------------------------------------

@app.route('/')
def index():
    return render_template('index.html')


# ---------------------------------------------------------------------------
# API: Jobs
# ---------------------------------------------------------------------------

@app.route('/api/jobs', methods=['GET'])
def api_list_jobs():
    return jsonify(get_all_jobs())


@app.route('/api/jobs/<int:job_id>', methods=['GET'])
def api_get_job(job_id):
    job = get_job(job_id)
    if not job:
        abort(404)
    return jsonify(job)


@app.route('/api/jobs', methods=['POST'])
def api_create_job():
    data = request.get_json()
    url = data.get('url', '').strip()
    source = data.get('source', 'live')  # 'live' or 'wayback'
    max_pages = int(data.get('max_pages', 500))
    timestamp = data.get('timestamp')  # optional Wayback timestamp

    if not url:
        return jsonify({'error': 'URL is required'}), 400
    if source not in ('live', 'wayback'):
        return jsonify({'error': 'source must be "live" or "wayback"'}), 400

    job_id = create_job(url, source, max_pages, timestamp)

    # Start archiving in a background thread
    thread = threading.Thread(target=_run_job, args=(job_id,), daemon=True)
    thread.start()

    return jsonify({'job_id': job_id}), 201


@app.route('/api/jobs/<int:job_id>/cancel', methods=['POST'])
def api_cancel_job(job_id):
    job = get_job(job_id)
    if not job:
        abort(404)
    worker = running_jobs.get(job_id)
    if worker:
        worker.cancel()
    update_job(job_id, status='cancelled', finished_at=time.time())
    return jsonify({'status': 'cancelled'})


# ---------------------------------------------------------------------------
# API: Archives (completed downloads)
# ---------------------------------------------------------------------------

@app.route('/api/archives', methods=['GET'])
def api_list_archives():
    return jsonify(get_all_archives())


@app.route('/api/archives/<int:archive_id>', methods=['DELETE'])
def api_delete_archive(archive_id):
    rec = delete_archive(archive_id)
    if rec and rec['path'] and os.path.isdir(rec['path']):
        shutil.rmtree(rec['path'], ignore_errors=True)
    return jsonify({'status': 'deleted'})


# ---------------------------------------------------------------------------
# API: Wayback helpers
# ---------------------------------------------------------------------------

@app.route('/api/wayback/check', methods=['POST'])
def api_wayback_check():
    """Check archive.org for available snapshots of a URL."""
    data = request.get_json()
    url = data.get('url', '').strip()
    if not url:
        return jsonify({'error': 'URL is required'}), 400

    try:
        dl = WaybackDownloader(url, '', max_pages=0)
        dates = dl.get_snapshot_dates()
        return jsonify({'url': url, 'snapshots': len(dates), 'dates': dates})
    except Exception as e:
        return jsonify({'error': str(e)}), 500


# ---------------------------------------------------------------------------
# Local browsing — serve archived sites
# ---------------------------------------------------------------------------

@app.route('/browse/<int:archive_id>/')
@app.route('/browse/<int:archive_id>/<path:filepath>')
def browse_archive(archive_id, filepath='index.html'):
    """Serve files from an archived site for local browsing."""
    archives = get_all_archives()
    archive = next((a for a in archives if a['id'] == archive_id), None)
    if not archive:
        abort(404)

    site_dir = archive['path']
    if not os.path.isdir(site_dir):
        abort(404)

    # If filepath is a directory, try index.html inside it
    full_path = os.path.join(site_dir, filepath)
    if os.path.isdir(full_path):
        filepath = os.path.join(filepath, 'index.html')
        full_path = os.path.join(site_dir, filepath)

    if not os.path.isfile(full_path):
        abort(404)

    directory = os.path.dirname(full_path)
    filename = os.path.basename(full_path)
    return send_from_directory(directory, filename)


# ---------------------------------------------------------------------------
# Background job runner
# ---------------------------------------------------------------------------

def _run_job(job_id):
    """Execute an archiving job in a background thread."""
    job = get_job(job_id)
    if not job:
        return

    url = job['url']
    source = job['source']
    max_pages = job['max_pages']
    timestamp = job['timestamp']

    domain = get_domain(url if '://' in url else f'https://{url}')
    output_dir = os.path.join(ARCHIVES_DIR, f'job_{job_id}_{domain}')
    os.makedirs(output_dir, exist_ok=True)

    update_job(job_id, status='running', output_dir=output_dir)

    def progress_callback(downloaded, total, current_url):
        update_job(job_id, downloaded=downloaded, total=total,
                   current_url=current_url)

    try:
        if source == 'live':
            worker = SiteCrawler(url, output_dir, max_pages=max_pages,
                                 on_progress=progress_callback)
        else:
            worker = WaybackDownloader(url, output_dir, max_pages=max_pages,
                                       timestamp=timestamp,
                                       on_progress=progress_callback)

        running_jobs[job_id] = worker
        result = worker.crawl() if source == 'live' else worker.download()
        del running_jobs[job_id]

        status = 'cancelled' if result.get('cancelled') else 'completed'
        update_job(
            job_id,
            status=status,
            downloaded=result['downloaded'],
            error_count=result['errors'],
            error_details=json.dumps(result['error_details']),
            finished_at=time.time(),
        )

        if result['downloaded'] > 0:
            create_archive(
                job_id=job_id,
                domain=domain,
                url=url,
                source=source,
                path=output_dir,
                page_count=result['downloaded'],
            )

    except Exception as e:
        logging.exception("Job %d failed", job_id)
        update_job(job_id, status='failed',
                   error_details=json.dumps([{'error': str(e)}]),
                   finished_at=time.time())
        running_jobs.pop(job_id, None)


# ---------------------------------------------------------------------------
# Startup
# ---------------------------------------------------------------------------

init_db()

if __name__ == '__main__':
    app.run(host='0.0.0.0', port=5000, debug=True)
