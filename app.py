import requests
import threading
import time
import random
from flask import Flask, render_template_string, request, jsonify, session, redirect, url_for
import os
import logging

# =========================================================
# APP SETUP
# =========================================================
app = Flask(__name__)
app.secret_key = os.environ.get('FLASK_SECRET_KEY', 'vercel_secret_key_default')
APP_PASSWORD = os.environ.get('APP_PASSWORD', "admin")

log = logging.getLogger('werkzeug')
log.setLevel(logging.ERROR)

# =========================================================
# HEADERS (EXACT)
# =========================================================
BASE_HEADERS = {
    "Accept": "application/json, text/plain, */*",
    "Content-Type": "application/json",
    "Origin": "https://student.bennetterp.camu.in",
    "Referer": "https://student.bennetterp.camu.in/v2/timetable",
    "User-Agent": "Mozilla/5.0 (Linux; Android 10; K) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Mobile Safari/537.36"
}

# =========================================================
# SESSION CACHE (THREAD SAFE)
# =========================================================
SESSION_CACHE = {}
SESSION_TTL = 20 * 60  # 20 min
cache_lock = threading.Lock()
log_lock = threading.Lock()

# =========================================================
# AUTH
# =========================================================
def login_with_session(email, password):
    s = requests.Session()
    s.headers.update(BASE_HEADERS)
    try:
        r = s.post(
            "https://student.bennetterp.camu.in/login/validate",
            json={"dtype": "M", "Email": email, "pwd": password},
            timeout=10
        )
        if r.status_code == 200:
            return s
    except:
        pass
    return None


def get_cached_session(email, password):
    now = time.time()
    with cache_lock:
        cached = SESSION_CACHE.get(email)
        if cached and now - cached["ts"] < SESSION_TTL:
            return cached["session"]

    sess = login_with_session(email, password)
    if sess:
        with cache_lock:
            SESSION_CACHE[email] = {"session": sess, "ts": now}
    return sess

# =========================================================
# ATTENDANCE
# =========================================================
def mark_with_session(email, attendance_id, stu_id, sess, password, output_log):
    payload = {
        "attendanceId": attendance_id,
        "StuID": stu_id,
        "offQrCdEnbld": True,
        "isStaff": False
    }

    try:
        # Initial attempt
        r = sess.post(
            "https://student.bennetterp.camu.in/api/Attendance/record-online-attendance",
            json=payload,
            timeout=10
        )

        # Handle Session Expiry (401 Unauthorized)
        if r.status_code == 401:
            sess = login_with_session(email, password)
            if not sess:
                with log_lock:
                    output_log.append(f"❌ [{email}] Re-login failed")
                return
            with cache_lock:
                SESSION_CACHE[email] = {"session": sess, "ts": time.time()}
            r = sess.post(
                "https://student.bennetterp.camu.in/api/Attendance/record-online-attendance",
                json=payload,
                timeout=10
            )

        # Check if the response body actually indicates SUCCESS
        # We replace double quotes with single quotes to make string matching consistent
        response_text = r.text.replace('"', "'")
        is_marked = r.status_code == 200 and "'code':'SUCCESS'" in response_text

        with log_lock:
            # Add a visual emoji prefix so you can quickly see success in the logs
            prefix = "✅" if is_marked else "⚠️"
            output_log.append(
                f"{prefix} [{email}] Status: {r.status_code} | Body: {r.text.strip().replace('"', "'")}"
            )

    except Exception as e:
        with log_lock:
            output_log.append(f"❌ [{email}] Failed: {e}")
def process_student_fast(student, attendance_id, output_log):
    # LINE A: Stagger the start within a 1.2 second window
    # This leaves ~0.8s for the actual network request to finish under 2s
    time.sleep(random.uniform(0.2, 0.6))

    sess = get_cached_session(student['email'], student['password'])
    if not sess:
        with log_lock:
            output_log.append(f"❌ [{student['email']}] Login failed")
        return

    # LINE B: Minimal jitter (50ms to 150ms) to stay fast but avoid perfect sync
    time.sleep(random.uniform(0.14, 0.22))

    mark_with_session(
        student['email'],
        attendance_id,
        student['stu_id'],
        sess,
        student['password'],
        output_log
    )

# =========================================================
# ROUTES (UNCHANGED)
# =========================================================
@app.route('/login', methods=['GET', 'POST'])
def login():
    if request.method == 'POST' and request.form.get('password') == APP_PASSWORD:
        session['logged_in'] = True
        return redirect(url_for('index'))
    return render_template_string(LOGIN_TEMPLATE)

@app.route('/logout')
def logout():
    session.clear()
    return redirect(url_for('login'))

@app.route('/')
def index():
    if not session.get('logged_in'):
        return redirect(url_for('login'))
    return render_template_string(HTML_TEMPLATE)

@app.route('/pre-login', methods=['POST'])
def pre_login_endpoint():
    students = request.json.get('students', [])
    results = []  # <--- MUST initialize this list here

    def worker(s):
            # NEW: Stagger the start of logins (0.05s to 1.2s)
            # This prevents 15 login requests from hitting the server at the exact same millisecond.
            time.sleep(random.uniform(0.05, 1.2))

            # 1. Clear any existing session to ensure a fresh start
            with cache_lock:
                SESSION_CACHE.pop(s['email'], None)

            # 2. Attempt a fresh login
            sess = login_with_session(s['email'], s['password'])
            
            if sess:
                # 3. Store the new session
                with cache_lock:
                    SESSION_CACHE[s['email']] = {"session": sess, "ts": time.time()}
                
                # 4. Report back success
                results.append({
                    "email": s['email'], 
                    "status": "Ready", 
                    "cookie": "SESSION_OK"
                })
            else:
                # 5. Report back failure
                results.append({
                    "email": s['email'], 
                    "status": "Failed", 
                    "cookie": None
                })

    # Start all login threads simultaneously
    threads = []
    for s in students:
        t = threading.Thread(target=worker, args=(s,))
        t.start()
        threads.append(t)

    # Wait for all logins to finish (approx 2-3 seconds)
    for t in threads:
        t.join()

    return jsonify({"results": results})
@app.route('/mark-attendance', methods=['POST'])
def mark_attendance_endpoint():
    data = request.json
    output_log = []
    threads = []

    for s in data.get('students', []):
        t = threading.Thread(
            target=process_student_fast,
            args=(s, data.get('attendance_id'), output_log)
        )
        t.start()
        threads.append(t)

    for t in threads:
        t.join()

    return jsonify({
        "logs": output_log,
        # Change this line:
        "table_data": [{"email": s["email"], "status": "Success" if "'code':'SUCCESS'" in output_log[-1] else "Failed"} for s in data.get("students", [])]
    })

# =========================

# =============================================================================
# TEMPLATES
# =============================================================================

LOGIN_TEMPLATE = """
<!DOCTYPE html>
<html lang="en">
<head>
    <meta charset="UTF-8">
    <meta name="viewport" content="width=device-width, initial-scale=1.0">
    <title>Login | Attendance</title>
    <link href="https://fonts.googleapis.com/css2?family=Inter:wght@400;500;600&display=swap" rel="stylesheet">
    <style>
        body { font-family: 'Inter', sans-serif; background: #0f172a; color: #f1f5f9; display: flex; justify-content: center; align-items: center; height: 100vh; margin: 0; }
        form { background: #1e293b; padding: 2.5rem; border-radius: 16px; box-shadow: 0 4px 6px -1px rgba(0, 0, 0, 0.5); width: 100%; max-width: 320px; text-align: center; border: 1px solid #334155; }
        h2 { margin-top: 0; color: white; font-weight: 600; }
        input { width: 100%; padding: 12px; margin: 15px 0; border: 1px solid #334155; background: #0f172a; color: white; border-radius: 8px; font-size: 1rem; box-sizing: border-box; outline: none; transition: 0.2s; }
        input:focus { border-color: #3b82f6; }
        button { width: 100%; padding: 12px; background: #3b82f6; color: white; border: none; border-radius: 8px; font-weight: 600; cursor: pointer; transition: 0.2s; font-size: 1rem; }
        button:hover { background: #2563eb; }
    </style>
</head>
<body>
    <form method="post">
        <h2>Attendance Bot</h2>
        <input type="password" name="password" placeholder="Enter Access Password" required autofocus>
        <button type="submit">Unlock Dashboard</button>
    </form>
</body>
</html>
"""

HTML_TEMPLATE = """
<!DOCTYPE html>
<html lang="en">
<head>
    <meta charset="UTF-8">
    <meta name="viewport" content="width=device-width, initial-scale=1.0, maximum-scale=1.0, user-scalable=no">
    <title>Attendance Dashboard</title>
    <script src="https://unpkg.com/html5-qrcode@2.3.8/html5-qrcode.min.js"></script>
    <link href="https://fonts.googleapis.com/css2?family=Inter:wght@400;500;600;700&display=swap" rel="stylesheet">
    <style>
        :root {
            --bg-color: #f8fafc; --card-bg: #ffffff; --text-main: #1e293b; --text-muted: #64748b;
            --primary: #3b82f6; --primary-dark: #2563eb; --secondary: #10b981; --danger: #ef4444;
            --border: #e2e8f0; --input-bg: #f8fafc; --shadow: 0 4px 6px -1px rgba(0, 0, 0, 0.05);
            --switch-bg: #cbd5e1; --switch-knob: #ffffff; --row-hover: #f1f5f9;
        }

        body.dark-mode {
            --bg-color: #0f172a; --card-bg: #1e293b; --text-main: #f1f5f9; --text-muted: #94a3b8;
            --primary: #60a5fa; --primary-dark: #3b82f6; --secondary: #34d399; --danger: #f87171;
            --border: #334155; --input-bg: #0f172a; --shadow: 0 4px 6px -1px rgba(0, 0, 0, 0.5);
            --switch-bg: #475569; --switch-knob: #e2e8f0; --row-hover: #334155;
        }

        body { font-family: 'Inter', sans-serif; background: var(--bg-color); color: var(--text-main); margin: 0; padding: 1rem; transition: background 0.3s, color 0.3s; }
        .header { display: flex; justify-content: space-between; align-items: center; margin-bottom: 1.5rem; max-width: 1000px; margin: 0 auto 1.5rem; }
        .wrapper { display: grid; grid-template-columns: 1fr 1fr; gap: 1.5rem; max-width: 1000px; margin: 0 auto; }
        .panel { background: var(--card-bg); padding: 1.5rem; border-radius: 16px; box-shadow: var(--shadow); border: 1px solid var(--border); display: flex; flex-direction: column; }
        
        label { font-size: 0.75rem; font-weight: 700; color: var(--text-muted); margin-bottom: 6px; display: block; text-transform: uppercase; }
        select, input[type="text"] { width: 100%; padding: 12px; border: 1px solid var(--border); border-radius: 10px; font-size: 0.9rem; color: var(--text-main); background: var(--input-bg); box-sizing: border-box; margin-bottom: 1rem; }
        
        button { padding: 12px; border: none; border-radius: 10px; font-weight: 600; cursor: pointer; transition: 0.2s; display: flex; align-items: center; justify-content: center; gap: 8px; font-size: 0.9rem; }
        .btn-primary { background: var(--primary); color: white; }
        .btn-warn { background: #f59e0b; color: white; }
        .btn-ready { background: var(--secondary); color: white; }
        .btn-stop { background: var(--danger); color: white; }
        .btn-outline { background: var(--card-bg); border: 1px solid var(--border); color: var(--text-main); }
        .btn-danger-lite { border: 1px solid var(--danger); color: var(--danger); background: none; }
        .btn-icon { width: 32px; height: 32px; padding: 0; background: none; border: 1px solid var(--border); color: var(--text-muted); }
        .btn-icon:hover { color: var(--danger); border-color: var(--danger); }

        #list { flex-grow: 1; overflow-y: auto; margin: 1rem 0; border-radius: 8px; max-height: 350px; }
        .status-row { display: flex; justify-content: space-between; align-items: center; padding: 10px; background: var(--input-bg); border: 1px solid var(--border); margin-bottom: 6px; border-radius: 8px; }
        .st-badge { font-size: 0.7rem; font-weight: 700; padding: 3px 8px; border-radius: 99px; }

        .switch-container { display: flex; align-items: center; justify-content: space-between; background: var(--input-bg); padding: 12px; border-radius: 12px; margin-bottom: 1rem; border: 1px solid var(--border); }
        .toggle-checkbox { appearance: none; width: 44px; height: 22px; background: var(--switch-bg); border-radius: 99px; position: relative; cursor: pointer; transition: 0.3s; }
        .toggle-checkbox:checked { background: var(--secondary); }
        .toggle-checkbox::after { content: ''; position: absolute; top: 2px; left: 2px; width: 18px; height: 18px; background: white; border-radius: 50%; transition: 0.3s; }
        .toggle-checkbox:checked::after { transform: translateX(22px); }

        #reader { border-radius: 12px; overflow: hidden; background: black; margin-bottom: 1rem; border: 2px solid var(--border); }
        
        /* ZOOM SLIDER UI */
        #zoom-controls { display: flex; align-items: center; gap: 10px; margin-bottom: 1rem; background: var(--input-bg); padding: 10px; border-radius: 10px; border: 1px solid var(--border); }
        .zoom-label { font-size: 0.75rem; font-weight: 700; color: var(--text-muted); }
        input[type=range] { flex: 1; cursor: pointer; }

        #result-box { position: fixed; top: 0; left: 0; width: 100%; height: 100%; background: rgba(0,0,0,0.85); backdrop-filter: blur(4px); z-index: 1000; display: flex; align-items: center; justify-content: center; padding: 20px; box-sizing: border-box; }
        .result-content { background: var(--card-bg); width: 100%; max-width: 550px; border-radius: 20px; padding: 1.5rem; max-height: 90vh; display: flex; flex-direction: column; }
        
        #log-container { flex-grow: 1; overflow-y: auto; border: 1px solid var(--border); border-radius: 12px; margin-bottom: 1rem; }
        .log-header { font-size: 0.7rem; font-weight: 800; background: var(--input-bg); padding: 8px; border-bottom: 1px solid var(--border); color: var(--text-muted); position: sticky; top: 0; }
        .raw-log { font-family: monospace; font-size: 0.75rem; padding: 8px; border-bottom: 1px solid var(--border); color: var(--text-muted); word-break: break-all; }
        .summary-row { display: flex; justify-content: space-between; padding: 10px; border-bottom: 1px solid var(--border); align-items: center; }

        .hidden { display: none !important; }
        @media (max-width: 768px) { .wrapper { grid-template-columns: 1fr; } }
    </style>
</head>
<body>

    <div class="header">
        <h3>⚡ Attendance</h3>
        <div style="display:flex; gap:10px;">
            <button class="btn-outline" id="theme-toggle">🌙</button>
            <a href="/logout" style="text-decoration:none; color:var(--text-muted); font-size:0.8rem;">Logout</a>
        </div>
    </div>

    <div class="wrapper">
        <div class="panel">
            <label>Subject Filter</label>
            <select id="subject-filter">
                <option value="ALL">All Students</option>
                <option value="66856fcfddbf7f33c9b46210">C_333 (Networks)</option>
                <option value="66856fcfddbf7f33c9b4621f">ECO_311 (Economics)</option>
                <option value="66856fcfddbf7f33c9b46197">AINS_485 (AI & Soc)</option>
                <option value="66856fcfddbf7f33c9b46209">ACV_340 (Vision)</option>
                <option value="66856fcfddbf7f33c9b46222">CSKILL_308 (Comm)</option>
                <option value="6949187fac1831f72fbfaee3">GENAI_419 (GenAI)</option>
                <option value="66856fcfddbf7f33c9b46219">SPM_324 (Software)</option>
                <option value="66856fcfddbf7f33c9b46221">ORGB_309 (OB)</option>
            </select>

            <label>⚡ Quick Add (Manual Force)</label>
            <select id="manual-add-select">
                <option value="">Search student to add...</option>
            </select>

            <button class="btn-warn" id="pre-login-btn" style="margin-top:10px;">Initialize Sessions</button>

            <div style="display:flex; justify-content:space-between; align-items:center; margin-top:1rem;">
                <label>Active Queue</label>
                <button onclick="resetSessionQueue()" style="font-size:0.6rem; padding:4px 8px; background:none; border:1px solid var(--border); color:var(--text-muted);">RESET LIST</button>
            </div>

            <div id="list"></div>

            <div style="display:flex; flex-direction:column; gap:8px; margin-top:auto;">
                <label class="btn-outline" style="cursor:pointer; text-align:center; padding:10px; border-radius:10px; border:1px dashed var(--text-muted);">
                    📂 Upload Student JSON <input type="file" id="json-upload" hidden>
                </label>
                <div style="display:flex; gap:8px;">
                    <button class="btn-outline" style="flex:1" onclick="clearSessionCache()">🔄 Clear Cache</button>
                    <button class="btn-danger-lite" style="flex:1" onclick="deleteStudentJSON()">🗑️ Delete JSON</button>
                </div>
            </div>
        </div>

        <div class="panel">
            <div class="switch-container">
                <span style="font-size:0.8rem; font-weight:700;">AUTO-SEND MODE</span>
                <input type="checkbox" id="auto-send-toggle" class="toggle-checkbox" checked>
            </div>

            <div id="reader" class="hidden"></div>
            
            <div id="zoom-controls" class="hidden">
                <span class="zoom-label">ZOOM</span>
                <input type="range" id="zoom-slider" min="1" max="5" step="0.1" value="1">
            </div>

            <button class="btn-primary" id="start-cam" style="height:120px;">📷 Start Camera</button>
            <button class="btn-stop hidden" id="stop-cam">Stop Camera</button>

            <div style="margin-top:auto; padding-top:1rem;">
                <label>Manual QR Code Text</label>
                <div style="display:flex; gap:5px;">
                    <input type="text" id="manual-code" placeholder="Paste ID here..." style="margin:0;">
                    <button id="use-text" class="btn-outline" style="width:70px;">MARK</button>
                </div>
            </div>
        </div>
    </div>

    <div id="result-box" class="hidden">
        <div class="result-content">
            <h2 style="margin:0 0 1rem 0;">Marking Status</h2>
            <div id="log-container">
                <div class="log-header">SUMMARY</div>
                <div id="summary-section"></div>
                <div class="log-header">SERVER FEED (RAW)</div>
                <div id="raw-logs-section"></div>
            </div>
            <button id="next-qr-btn" class="btn-ready" style="margin-bottom:10px; padding:15px;">📷 Scan Another QR</button>
            <button onclick="document.getElementById('result-box').classList.add('hidden'); render();" class="btn-outline">Close Dashboard</button>
        </div>
    </div>

    <audio id="beep" src="data:audio/wav;base64,UklGRl9vT19XQVZFZm10IBAAAAABAAEAQB8AAEAfAAABAAgAZGF0YU9vT19PANkPCz4/rgr5Cg8+v60K+g4QPj/9CvoODz/APww/QD8P/w8+P/8K+g4QPj+tCvoODz6/rQr5Cg8+P60K+QoPPg=="></audio>

    <script>
        let allStudents = [];
        let storedCookies = {}; 
        let completedEmails = new Set(); 
        let retryCounts = {}; 
        let sessionExcluded = new Set();
        let sessionIncluded = new Set();

        window.addEventListener('DOMContentLoaded', () => {
            loadAllFromStorage();
            if(localStorage.getItem('theme') === 'dark') document.body.classList.add('dark-mode');
            applyFilter();
        });

        function loadAllFromStorage() {
            if(localStorage.getItem('my_students')) {
                allStudents = JSON.parse(localStorage.getItem('my_students'));
                populateAddDropdown();
            }
            storedCookies = JSON.parse(localStorage.getItem('my_cookies') || '{}');
            completedEmails = new Set(JSON.parse(localStorage.getItem('my_completed') || '[]'));
            retryCounts = JSON.parse(localStorage.getItem('my_retries') || '{}');
        }

        function populateAddDropdown() {
            const sel = document.getElementById('manual-add-select');
            sel.innerHTML = '<option value="">Search student to add...</option>';
            if(!allStudents) return;
            allStudents.sort((a,b) => a.email.localeCompare(b.email)).forEach(s => {
                sel.innerHTML += `<option value="${s.email}">${s.email.split('@')[0]}</option>`;
            });
            sel.addEventListener('change', (e) => {
                if(e.target.value) {
                    sessionIncluded.add(e.target.value);
                    sessionExcluded.delete(e.target.value);
                    e.target.value = "";
                    render();
                }
            });
        }

        function clearSessionCache() {
            if(confirm("Clear login cookies and marking status? (Student list remains)")) {
                localStorage.removeItem('my_cookies');
                localStorage.removeItem('my_completed');
                localStorage.removeItem('my_retries');
                storedCookies = {};
                completedEmails.clear();
                retryCounts = {};
                sessionExcluded.clear();
                sessionIncluded.clear();
                render();
            }
        }
        
        function resetSessionQueue() {
            if(confirm("Reset status (Done/Failed) for CURRENT session only? Cookies remain.")) {
                completedEmails.clear();
                retryCounts = {};
                localStorage.removeItem('my_completed');
                localStorage.removeItem('my_retries');
                render();
            }
        }

        function deleteStudentJSON() {
            if(confirm("PERMANENTLY DELETE student list? You will need to re-upload JSON.")) {
                localStorage.removeItem('my_students');
                allStudents = [];
                populateAddDropdown();
                render();
            }
        }

        function removeStudent(email) {
            sessionExcluded.add(email);
            sessionIncluded.delete(email);
            render();
        }

        function render() {
            const listDiv = document.getElementById('list');
            const sub = document.getElementById('subject-filter').value;
            
            let displayList = allStudents.filter(s => {
                const inFilter = (sub === "ALL") || (s.subjects && s.subjects.includes(sub));
                if (sessionExcluded.has(s.email)) return false;
                if (sessionIncluded.has(s.email)) return true;
                return inFilter;
            });

            sessionIncluded.forEach(email => {
                if(!displayList.find(s => s.email === email)) {
                    const student = allStudents.find(s => s.email === email);
                    if(student) displayList.push(student);
                }
            });

            listDiv.innerHTML = '';
            displayList.forEach(s => {
                const hasCookie = !!storedCookies[s.email];
                const isDone = completedEmails.has(s.email);
                const fails = retryCounts[s.email] || 0;
                
                let badge = { text: 'Pending', style: 'border:1px solid #f59e0b; color:#f59e0b' };
                if (isDone) badge = { text: 'Done', style: 'border:1px solid #10b981; color:#10b981' };
                else if (fails >= 2) badge = { text: 'Failed', style: 'border:1px solid #ef4444; color:#ef4444' };
                else if (!hasCookie) badge = { text: 'No Login', style: 'border:1px solid #94a3b8; color:#94a3b8' };
                else badge = { text: 'Ready', style: 'border:1px solid #3b82f6; color:#3b82f6' };

                listDiv.innerHTML += `
                    <div class="status-row">
                        <div style="display:flex; flex-direction:column;">
                            <span style="font-size:0.85rem; font-weight:600;">${s.email.split('@')[0]}</span>
                            <span class="st-badge" style="${badge.style}">${badge.text}</span>
                        </div>
                        <button class="btn-icon" onclick="removeStudent('${s.email}')">✕</button>
                    </div>`;
            });
            
            const preBtn = document.getElementById('pre-login-btn');
            if(displayList.length > 0 && displayList.every(s => storedCookies[s.email])) {
                preBtn.innerText = "Sessions Ready";
                preBtn.className = "btn-ready";
            } else {
                preBtn.innerText = "Initialize Sessions";
                preBtn.className = "btn-warn";
            }
        }

        // --- ZOOM LOGIC ---
        function setupZoom() {
            try {
                setTimeout(() => {
                    const videoElement = document.querySelector("#reader video");
                    if (!videoElement || !videoElement.srcObject) return;
                    
                    const [track] = videoElement.srcObject.getVideoTracks();
                    if (!track) return;

                    const capabilities = track.getCapabilities();
                    if (capabilities.zoom) {
                        const slider = document.getElementById('zoom-slider');
                        const controls = document.getElementById('zoom-controls');
                        
                        slider.min = capabilities.zoom.min;
                        slider.max = capabilities.zoom.max;
                        slider.step = capabilities.zoom.step || 0.1;
                        slider.value = track.getSettings().zoom || capabilities.zoom.min;
                        
                        controls.classList.remove('hidden');

                        slider.oninput = (event) => {
                            track.applyConstraints({ advanced: [{ zoom: parseFloat(event.target.value) }] });
                        };
                    }
                }, 1000);
            } catch (e) { console.error("Zoom fail", e); }
        }

        let scanner = null;
        document.getElementById('start-cam').addEventListener('click', async () => {
            document.getElementById('reader').classList.remove('hidden');
            document.getElementById('start-cam').classList.add('hidden');
            document.getElementById('stop-cam').classList.remove('hidden');
            scanner = new Html5Qrcode("reader");
            await scanner.start({ facingMode: "environment" }, { fps: 10, qrbox: 250 }, (txt) => {
    document.getElementById('beep').play();

    if (document.getElementById('auto-send-toggle').checked) {
        runAttendance(txt);
    } else {
        document.getElementById('manual-code').value = txt;
    }

    // ✅ stop camera ONLY through one path
    document.getElementById('stop-cam').click();
});

            setupZoom(); // TRIGGER ZOOM SETUP AFTER CAMERA START
        });

        document.getElementById('stop-cam').addEventListener('click', async () => {
            if(scanner) await scanner.stop();
            document.getElementById('reader').classList.add('hidden');
            document.getElementById('zoom-controls').classList.add('hidden');
            document.getElementById('start-cam').classList.remove('hidden');
            document.getElementById('stop-cam').classList.add('hidden');
        });

        // Other logic (File upload, Mark attendance, Theme) remains consistent...
        document.getElementById('json-upload').addEventListener('change', (e) => {
            const reader = new FileReader();
            reader.onload = (ev) => {
                const data = JSON.parse(ev.target.result);
                if(data.students) {
                    allStudents = data.students;
                    localStorage.setItem('my_students', JSON.stringify(allStudents));
                    populateAddDropdown();
                    render();
                }
            };
            reader.readAsText(e.target.files[0]);
        });

        document.getElementById('subject-filter').addEventListener('change', applyFilter);
        function applyFilter() { render(); }

        document.getElementById('pre-login-btn').addEventListener('click', async () => {
            const sub = document.getElementById('subject-filter').value;
            let targetList = allStudents.filter(s => {
                if (sessionExcluded.has(s.email)) return false;
                if (sessionIncluded.has(s.email)) return true;
                return (sub === "ALL") || (s.subjects && s.subjects.includes(sub));
            });
            if(!targetList.length) return;
            document.getElementById('pre-login-btn').innerText = "Logging in...";
            const res = await fetch('/pre-login', {
                method: 'POST', headers: {'Content-Type': 'application/json'},
                body: JSON.stringify({ students: targetList })
            });
            const data = await res.json();
            data.results.forEach(r => { if(r.cookie) storedCookies[r.email] = r.cookie; });
            localStorage.setItem('my_cookies', JSON.stringify(storedCookies));
            render();
        });

        async function runAttendance(aid) {
            if(!aid) return;
            document.getElementById('result-box').classList.remove('hidden');
            const sub = document.getElementById('subject-filter').value;
            let queue = allStudents.filter(s => {
                if (sessionExcluded.has(s.email)) return false;
                if (sessionIncluded.has(s.email)) return true;
                return (sub === "ALL") || (s.subjects && s.subjects.includes(sub));
            }).filter(s => !completedEmails.has(s.email));

            // FIXED: Added '|| null' to cookie to ensure backend sees missing cookies
            const res = await fetch('/mark-attendance', {
                method: 'POST', headers: {'Content-Type': 'application/json'},
                body: JSON.stringify({ attendance_id: aid, students: queue.map(s => ({...s, cookie: storedCookies[s.email] || null})) })
            });
            const data = await res.json();
            let sumHtml = "";
            data.table_data.forEach(r => {
                if(r.status === 'Success') completedEmails.add(r.email);
                else retryCounts[r.email] = (retryCounts[r.email]||0)+1;
                sumHtml += `<div class="summary-row"><span>${r.email.split('@')[0]}</span><span style="color:${r.status==='Success'?'var(--secondary)':'var(--danger)'}">${r.response}</span></div>`;
            });
            document.getElementById('summary-section').innerHTML = sumHtml;
            document.getElementById('raw-logs-section').innerHTML = data.logs.map(l => `<div class="raw-log">${l}</div>`).join('');
            localStorage.setItem('my_completed', JSON.stringify([...completedEmails]));
            localStorage.setItem('my_retries', JSON.stringify(retryCounts));
        }

        document.getElementById('use-text').addEventListener('click', () => runAttendance(document.getElementById('manual-code').value));
        document.getElementById('theme-toggle').addEventListener('click', () => {
            document.body.classList.toggle('dark-mode');
            localStorage.setItem('theme', document.body.classList.contains('dark-mode') ? 'dark' : 'light');
        });
        document.getElementById('next-qr-btn').addEventListener('click', () => {
    // 1. Clear summary and logs so the screen is empty for the new scan
    document.getElementById('summary-section').innerHTML = "Processing...";
    document.getElementById('raw-logs-section').innerHTML = "";
    
    // 2. Hide box and restart camera
    document.getElementById('result-box').classList.add('hidden');
    document.getElementById('start-cam').click();
});
    </script>
</body>
</html>
"""

if __name__ == '__main__':
    app.run(host='0.0.0.0', port=5000)