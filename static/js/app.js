/* Website Archiver — Frontend Controller */

const API = '';
let currentSection = 'new-archive';
let pollInterval = null;

// ---------------------------------------------------------------------------
// Navigation
// ---------------------------------------------------------------------------

function showSection(name) {
    document.querySelectorAll('.section').forEach(s => s.classList.remove('active'));
    document.querySelectorAll('.nav-item').forEach(n => n.classList.remove('active'));

    document.getElementById(`section-${name}`).classList.add('active');
    document.querySelector(`.nav-item[data-section="${name}"]`).classList.add('active');
    currentSection = name;

    if (name === 'jobs') loadJobs();
    if (name === 'archives') loadArchives();
}

document.addEventListener('DOMContentLoaded', () => {
    // Nav clicks
    document.querySelectorAll('.nav-item').forEach(item => {
        item.addEventListener('click', () => showSection(item.dataset.section));
    });

    // Source toggle
    document.querySelectorAll('.source-btn').forEach(btn => {
        btn.addEventListener('click', () => {
            document.querySelectorAll('.source-btn').forEach(b => b.classList.remove('active'));
            btn.classList.add('active');
            const source = btn.dataset.source;
            document.getElementById('wayback-options').style.display =
                source === 'wayback' ? 'block' : 'none';
        });
    });

    // Form submit
    document.getElementById('archive-form').addEventListener('submit', startArchive);

    // Wayback check
    document.getElementById('btn-wayback-check').addEventListener('click', checkWayback);

    // Initial load
    showSection('new-archive');
    startPolling();
});

// ---------------------------------------------------------------------------
// Source selection
// ---------------------------------------------------------------------------

function getSelectedSource() {
    const active = document.querySelector('.source-btn.active');
    return active ? active.dataset.source : 'live';
}

// ---------------------------------------------------------------------------
// Start archive job
// ---------------------------------------------------------------------------

async function startArchive(e) {
    e.preventDefault();
    const url = document.getElementById('input-url').value.trim();
    if (!url) return;

    const source = getSelectedSource();
    const maxPages = parseInt(document.getElementById('input-max-pages').value) || 500;
    const timestamp = document.getElementById('input-timestamp')?.value || null;

    const btn = document.getElementById('btn-start');
    btn.disabled = true;
    btn.textContent = 'Starting...';

    try {
        const resp = await fetch(`${API}/api/jobs`, {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ url, source, max_pages: maxPages, timestamp }),
        });
        const data = await resp.json();
        if (resp.ok) {
            document.getElementById('input-url').value = '';
            showSection('jobs');
        } else {
            alert(data.error || 'Failed to start job');
        }
    } catch (err) {
        alert('Network error: ' + err.message);
    } finally {
        btn.disabled = false;
        btn.textContent = 'Start Archiving';
    }
}

// ---------------------------------------------------------------------------
// Check Wayback availability
// ---------------------------------------------------------------------------

async function checkWayback() {
    const url = document.getElementById('input-url').value.trim();
    if (!url) return;

    const btn = document.getElementById('btn-wayback-check');
    const result = document.getElementById('wayback-result');
    btn.disabled = true;
    btn.textContent = 'Checking...';
    result.className = 'wayback-result';
    result.style.display = 'none';

    try {
        const resp = await fetch(`${API}/api/wayback/check`, {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ url }),
        });
        const data = await resp.json();
        if (data.snapshots > 0) {
            result.className = 'wayback-result found';
            result.innerHTML = `Found <strong>${data.snapshots}</strong> snapshot(s) on archive.org.
                Latest: ${formatTimestamp(data.dates[data.dates.length - 1])}`;
        } else {
            result.className = 'wayback-result not-found';
            result.textContent = 'No snapshots found on archive.org for this URL.';
        }
    } catch (err) {
        result.className = 'wayback-result not-found';
        result.textContent = 'Error checking archive.org: ' + err.message;
    } finally {
        btn.disabled = false;
        btn.textContent = 'Check';
    }
}

function formatTimestamp(ts) {
    if (!ts || ts.length < 8) return ts || '';
    return `${ts.slice(0, 4)}-${ts.slice(4, 6)}-${ts.slice(6, 8)}`;
}

// ---------------------------------------------------------------------------
// Jobs list
// ---------------------------------------------------------------------------

async function loadJobs() {
    try {
        const resp = await fetch(`${API}/api/jobs`);
        const jobs = await resp.json();
        renderJobs(jobs);
    } catch (err) {
        console.error('Failed to load jobs', err);
    }
}

function renderJobs(jobs) {
    const container = document.getElementById('jobs-list');

    if (!jobs.length) {
        container.innerHTML = `
            <div class="empty-state">
                <div class="icon">&#128230;</div>
                <p>No archiving jobs yet. Start one from the New Archive tab.</p>
            </div>`;
        return;
    }

    container.innerHTML = jobs.map(job => {
        const statusIcons = {
            queued: '&#9203;', running: '&#9881;&#65039;',
            completed: '&#9989;', failed: '&#10060;', cancelled: '&#9898;'
        };
        const pct = job.total > 0 ? Math.round((job.downloaded / job.total) * 100) : 0;
        const isRunning = job.status === 'running';
        const isComplete = job.status === 'completed';

        return `
        <div class="job-item">
            <div class="job-status-icon ${job.status}">${statusIcons[job.status] || '?'}</div>
            <div class="job-info">
                <div class="job-url">${escapeHtml(job.url)}</div>
                <div class="job-meta">
                    ${job.source === 'wayback' ? 'Wayback Machine' : 'Live Site'}
                    &middot; ${job.downloaded} pages
                    ${job.error_count > 0 ? `&middot; ${job.error_count} errors` : ''}
                    ${job.current_url && isRunning ? `<br>Downloading: ${escapeHtml(truncate(job.current_url, 60))}` : ''}
                </div>
            </div>
            <div class="job-progress">
                <div class="progress-bar">
                    <div class="progress-fill ${isComplete ? 'complete' : ''}"
                         style="width: ${isRunning ? (pct || 5) : (isComplete ? 100 : 0)}%"></div>
                </div>
                <div class="progress-text">${isRunning ? pct + '%' : job.status}</div>
            </div>
            <div class="job-actions">
                ${isRunning ? `<button class="btn btn-sm btn-danger" onclick="cancelJob(${job.id})">Cancel</button>` : ''}
            </div>
        </div>`;
    }).join('');
}

async function cancelJob(id) {
    await fetch(`${API}/api/jobs/${id}/cancel`, { method: 'POST' });
    loadJobs();
}

// ---------------------------------------------------------------------------
// Archives list
// ---------------------------------------------------------------------------

async function loadArchives() {
    try {
        const resp = await fetch(`${API}/api/archives`);
        const archives = await resp.json();
        renderArchives(archives);
    } catch (err) {
        console.error('Failed to load archives', err);
    }
}

function renderArchives(archives) {
    const container = document.getElementById('archives-list');

    if (!archives.length) {
        container.innerHTML = `
            <div class="empty-state">
                <div class="icon">&#128451;</div>
                <p>No archived sites yet. Completed jobs will appear here.</p>
            </div>`;
        return;
    }

    container.innerHTML = `<div class="archive-grid">${archives.map(a => `
        <div class="archive-card">
            <div class="archive-domain">${escapeHtml(a.domain)}</div>
            <div class="archive-url" title="${escapeHtml(a.url)}">${escapeHtml(a.url)}</div>
            <div class="archive-stats">
                <span>${a.page_count} pages</span>
                <span>${a.source === 'wayback' ? 'Wayback' : 'Live'}</span>
                <span>${new Date(a.created_at * 1000).toLocaleDateString()}</span>
            </div>
            <div class="archive-actions">
                <a href="/browse/${a.id}/" target="_blank" class="btn btn-sm btn-primary">Browse</a>
                <button class="btn btn-sm btn-danger" onclick="deleteArchive(${a.id})">Delete</button>
            </div>
        </div>
    `).join('')}</div>`;
}

async function deleteArchive(id) {
    if (!confirm('Delete this archive? The files will be permanently removed.')) return;
    await fetch(`${API}/api/archives/${id}`, { method: 'DELETE' });
    loadArchives();
}

// ---------------------------------------------------------------------------
// Polling for live updates
// ---------------------------------------------------------------------------

function startPolling() {
    pollInterval = setInterval(async () => {
        if (currentSection === 'jobs') {
            loadJobs();
        }
    }, 2000);
}

// ---------------------------------------------------------------------------
// Helpers
// ---------------------------------------------------------------------------

function escapeHtml(text) {
    const div = document.createElement('div');
    div.textContent = text;
    return div.innerHTML;
}

function truncate(str, len) {
    return str.length > len ? str.slice(0, len) + '...' : str;
}
