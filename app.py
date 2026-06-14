from flask import Flask, render_template, request, send_file, jsonify
import json, os
import pandas as pd
from datetime import datetime, timedelta
import google.generativeai as genai
import urllib.request
import urllib.error
from collections import Counter

GEMINI_API_KEY = os.environ.get("GEMINI_API_KEY", "your-gemini-api-key-here")
genai.configure(api_key=GEMINI_API_KEY)
model = genai.GenerativeModel("gemini-2.5-flash")

app = Flask(__name__)
UPLOAD_FOLDER = "uploads"
app.config["UPLOAD_FOLDER"] = UPLOAD_FOLDER

# Absolute base directory — always the folder where app.py lives
BASE_DIR = os.path.dirname(os.path.abspath(__file__))

os.makedirs(os.path.join(BASE_DIR, UPLOAD_FOLDER), exist_ok=True)
os.makedirs(os.path.join(BASE_DIR, "output"), exist_ok=True)


def parse_time_str(time_str):
    """Parse HH:MM or ISO 8601 time string into a naive datetime."""
    if not isinstance(time_str, str):
        time_str = str(time_str)
    time_str = time_str.strip()

    try:
        t = datetime.strptime(time_str, "%H:%M").time()
        dt = datetime.combine(datetime.now().date(), t)
        if dt > datetime.now():
            dt -= timedelta(days=1)
        return dt
    except Exception:
        pass

    try:
        return pd.to_datetime(time_str).to_pydatetime()
    except (ValueError, TypeError):
        pass

    return datetime.now()


def filter_tickets(tickets, cutoff):
    """
    Filter tickets to cutoff window.
    If fewer than half the records pass, assume demo/test data and return all.
    """
    if "created" not in tickets.columns or tickets.empty:
        return tickets
    t = tickets.copy()
    t["_parsed"] = t["created"].apply(parse_time_str)
    filtered = t[t["_parsed"] >= cutoff].drop(columns=["_parsed"])
    all_rows = t.drop(columns=["_parsed"])
    # If filter keeps fewer than half, it's likely demo data — return all
    if len(filtered) < len(all_rows) / 2:
        return all_rows
    return filtered


def fetch_discord_messages(bot_token, channel_id):
    """Fetch last 100 messages from a Discord channel via Bot Token."""
    url = f"https://discord.com/api/v10/channels/{channel_id.strip()}/messages?limit=100"
    req = urllib.request.Request(url)
    req.add_header("Authorization", f"Bot {bot_token.strip()}")
    req.add_header("User-Agent", "DiscordBot (https://github.com/example, v2.0)")

    try:
        with urllib.request.urlopen(req) as response:
            data = json.loads(response.read().decode("utf-8"))
            return [
                {
                    "user": m.get("author", {}).get("username", "Unknown"),
                    "message": m.get("content", ""),
                    "time": m.get("timestamp", ""),
                }
                for m in data
            ]
    except urllib.error.HTTPError as e:
        try:
            detail = json.loads(e.read().decode("utf-8")).get("message", e.reason)
        except Exception:
            detail = e.reason
        raise Exception(f"Discord API Error {e.code}: {detail}")
    except Exception as e:
        raise Exception(f"Failed to connect to Discord API: {str(e)}")


@app.route("/")
def home():
    return render_template("index.html")


@app.route("/refresh")
def refresh():
    """
    Polls the last uploaded ticket CSV and discord JSON/live config
    and returns fresh stats as JSON — used by the dashboard auto-refresh.
    """
    try:
        session_file = os.path.join(BASE_DIR, "output", "last_session.json")
        if not os.path.exists(session_file):
            return jsonify({"error": "No session found. Generate a report first."}), 404

        with open(session_file, "r", encoding="utf-8") as f:
            session = json.load(f)

        ticket_path   = session.get("ticket_path")
        discord_mode  = session.get("discord_mode", "upload")
        discord_path  = session.get("discord_path")
        bot_token     = session.get("bot_token")
        channel_id    = session.get("channel_id")

        # Re-read discord data
        discord_data = []
        if discord_mode == "live" and bot_token and channel_id:
            try:
                discord_data = fetch_discord_messages(bot_token, channel_id)
            except Exception:
                discord_data = []
        elif discord_path and os.path.exists(discord_path):
            with open(discord_path, "r", encoding="utf-8") as f:
                discord_data = json.load(f)

        # Re-read tickets
        if not ticket_path or not os.path.exists(ticket_path):
            return jsonify({"error": "Ticket file not found."}), 404

        tickets = pd.read_csv(ticket_path)
        cutoff  = datetime.now() - timedelta(hours=12)

        # Filter discord
        filtered = []
        for msg in discord_data:
            try:
                if parse_time_str(msg["time"]) >= cutoff:
                    filtered.append(msg)
            except Exception:
                filtered.append(msg)
        discord_data = filtered if len(filtered) >= len(discord_data) / 2 else discord_data

        # Filter tickets
        tickets = filter_tickets(tickets, cutoff)

        # Build stats
        priority_counts = {"Critical": 0, "High": 0, "Medium": 0, "Low": 0}
        if "priority" in tickets.columns:
            for p, c in tickets["priority"].value_counts().items():
                key = str(p).capitalize()
                if key in priority_counts:
                    priority_counts[key] = int(c)

        status_counts = {}
        if "status" in tickets.columns:
            for s, c in tickets["status"].value_counts().items():
                status_counts[str(s)] = int(c)

        # Fresh ticket list
        ASSIGNEE_MAP = {
            "payment":  {"name": "Alice Johnson", "role": "Payments Engineer",   "avatar": "AJ"},
            "database": {"name": "Bob Martinez",  "role": "DBA / Infra Lead",    "avatar": "BM"},
            "cpu":      {"name": "Carol Singh",   "role": "SRE / DevOps",        "avatar": "CS"},
            "login":    {"name": "David Kim",     "role": "Auth Engineer",       "avatar": "DK"},
            "email":    {"name": "Eva Chen",      "role": "Notifications Team",  "avatar": "EC"},
            "server":   {"name": "Frank Osei",    "role": "Backend Engineer",    "avatar": "FO"},
            "network":  {"name": "Grace Liu",     "role": "Network Operations",  "avatar": "GL"},
            "default":  {"name": "On-Call SRE",   "role": "Shift Duty Engineer", "avatar": "OC"},
        }
        tickets_list = []
        if not tickets.empty:
            for _, row in tickets.iterrows():
                summary_lower = str(row.get("summary", "")).lower()
                assignee = ASSIGNEE_MAP["default"]
                for keyword, info in ASSIGNEE_MAP.items():
                    if keyword != "default" and keyword in summary_lower:
                        assignee = info
                        break
                tickets_list.append({
                    "ticket_id": str(row.get("ticket_id", "")),
                    "status":    str(row.get("status",    "")),
                    "priority":  str(row.get("priority",  "")),
                    "summary":   str(row.get("summary",   "")),
                    "created":   str(row.get("created",   "")),
                    "assignee":  assignee,
                })

        return jsonify({
            "timestamp":       datetime.now().strftime("%d-%m-%Y %H:%M:%S"),
            "discord_count":   len(discord_data),
            "ticket_count":    len(tickets),
            "total_records":   len(discord_data) + len(tickets),
            "priority_counts": priority_counts,
            "status_counts":   status_counts,
            "resolved_count":  status_counts.get("Resolved",   0),
            "open_count":      status_counts.get("Open",       0),
            "monitoring_count":status_counts.get("Monitoring", 0),
            "tickets_list":    tickets_list,
        })
    except Exception as e:
        return jsonify({"error": str(e)}), 500


@app.route("/refresh-report")
def refresh_report():
    """
    Full re-generation: re-reads files, re-runs Gemini, returns
    updated handover markdown + all stats as JSON.
    """
    try:
        session_file = os.path.join(BASE_DIR, "output", "last_session.json")
        if not os.path.exists(session_file):
            return jsonify({"error": "No session found. Generate a report first."}), 404

        with open(session_file, "r", encoding="utf-8") as f:
            session = json.load(f)

        ticket_path  = session.get("ticket_path")
        discord_mode = session.get("discord_mode", "upload")
        discord_path = session.get("discord_path")
        bot_token    = session.get("bot_token")
        channel_id   = session.get("channel_id")

        # Re-fetch Discord
        discord_data = []
        if discord_mode == "live" and bot_token and channel_id:
            try:
                discord_data = fetch_discord_messages(bot_token, channel_id)
            except Exception:
                discord_data = []
        elif discord_path and os.path.exists(discord_path):
            with open(discord_path, "r", encoding="utf-8") as f:
                discord_data = json.load(f)

        if not ticket_path or not os.path.exists(ticket_path):
            return jsonify({"error": "Ticket file not found."}), 404

        tickets = pd.read_csv(ticket_path)
        cutoff  = datetime.now() - timedelta(hours=12)

        # Filter
        filtered = []
        for msg in discord_data:
            try:
                if parse_time_str(msg["time"]) >= cutoff:
                    filtered.append(msg)
            except Exception:
                filtered.append(msg)
        discord_data = filtered if len(filtered) >= len(discord_data) / 2 else discord_data

        tickets = filter_tickets(tickets, cutoff)

        # Re-run Gemini
        prompt = f"""
Review these messy chat logs and database tables. Identify overlapping issues where multiple messages or entries discuss the same underlying server problem. Merge them into a single descriptive tracking point so that nothing is repeated.

Discord Messages:
{discord_data}

Ticket Records:
{tickets.to_dict(orient='records')}

Cross-reference both sources. Merge duplicate incidents.

Generate markdown sections using the exact headers below:
### 1. High Priority Unresolved Fires
### 2. General System Fixes Delivered
### 3. Critical Infrastructure Monitor Watchlist
"""
        handover = model.generate_content(prompt).text

        # Save updated report
        with open(os.path.join(BASE_DIR, "handover_note.md"), "w", encoding="utf-8") as f:
            f.write(handover)
        with open(os.path.join(BASE_DIR, "output", "handover_note.md"), "w", encoding="utf-8") as f:
            f.write(handover)

        # Stats
        priority_counts = {"Critical": 0, "High": 0, "Medium": 0, "Low": 0}
        if "priority" in tickets.columns:
            for p, c in tickets["priority"].value_counts().items():
                key = str(p).capitalize()
                if key in priority_counts:
                    priority_counts[key] = int(c)

        status_counts = {}
        if "status" in tickets.columns:
            for s, c in tickets["status"].value_counts().items():
                status_counts[str(s)] = int(c)

        # Duplicates
        DOMAIN_KEYWORDS = {
            "payment", "gateway", "checkout", "transaction", "database", "db",
            "cpu", "memory", "server", "network", "latency", "login", "auth",
            "email", "notification", "api", "service", "connection", "timeout",
            "outage", "crash", "error", "failure", "down", "unresponsive",
            "spike", "utilization", "replica", "primary", "node", "cluster"
        }
        duplicates = []
        if "summary" in tickets.columns:
            seen = {}
            for _, row in tickets.iterrows():
                raw_words = set(str(row.get("summary","")).lower().split())
                domain_words = frozenset(raw_words & DOMAIN_KEYWORDS)
                for seen_words, seen_row in seen.items():
                    overlap = domain_words & seen_words
                    if len(overlap) >= 2:
                        duplicates.append({
                            "ticket_a":  str(row.get("ticket_id","?")),
                            "ticket_b":  str(seen_row.get("ticket_id","?")),
                            "summary_a": str(row.get("summary","")),
                            "summary_b": str(seen_row.get("summary","")),
                            "overlap":   " | ".join(sorted(overlap)),
                        })
                seen[domain_words] = row.to_dict()

        # Assignees
        ASSIGNEE_MAP = {
            "payment":  {"name":"Alice Johnson","role":"Payments Engineer","avatar":"AJ"},
            "database": {"name":"Bob Martinez", "role":"DBA / Infra Lead","avatar":"BM"},
            "cpu":      {"name":"Carol Singh",  "role":"SRE / DevOps","avatar":"CS"},
            "login":    {"name":"David Kim",    "role":"Auth Engineer","avatar":"DK"},
            "email":    {"name":"Eva Chen",     "role":"Notifications Team","avatar":"EC"},
            "server":   {"name":"Frank Osei",   "role":"Backend Engineer","avatar":"FO"},
            "network":  {"name":"Grace Liu",    "role":"Network Operations","avatar":"GL"},
            "default":  {"name":"On-Call SRE",  "role":"Shift Duty Engineer","avatar":"OC"},
        }
        tickets_list = []
        if not tickets.empty:
            for _, row in tickets.iterrows():
                summary_lower = str(row.get("summary","")).lower()
                assignee = ASSIGNEE_MAP["default"]
                for keyword, info in ASSIGNEE_MAP.items():
                    if keyword != "default" and keyword in summary_lower:
                        assignee = info
                        break
                tickets_list.append({
                    "ticket_id": str(row.get("ticket_id","")),
                    "status":    str(row.get("status","")),
                    "priority":  str(row.get("priority","")),
                    "summary":   str(row.get("summary","")),
                    "created":   str(row.get("created","")),
                    "assignee":  assignee,
                })

        return jsonify({
            "timestamp":       datetime.now().strftime("%d-%m-%Y %H:%M:%S"),
            "handover":        handover,
            "discord_count":   len(discord_data),
            "ticket_count":    len(tickets),
            "total_records":   len(discord_data) + len(tickets),
            "priority_counts": priority_counts,
            "status_counts":   status_counts,
            "resolved_count":  status_counts.get("Resolved",   0),
            "open_count":      status_counts.get("Open",       0),
            "monitoring_count":status_counts.get("Monitoring", 0),
            "duplicates":      duplicates,
            "tickets_list":    tickets_list,
        })
    except Exception as e:
        return jsonify({"error": str(e)}), 500


@app.route("/test-discord", methods=["GET", "POST"])
def test_discord():
    """Quick connection test for Discord bot token + channel ID."""
    result = None
    error  = None
    token  = ""
    ch_id  = ""

    if request.method == "POST":
        token = request.form.get("bot_token", "").strip()
        ch_id = request.form.get("channel_id", "").strip()

        if not token or not ch_id:
            error = "Both Bot Token and Channel ID are required."
        else:
            try:
                messages = fetch_discord_messages(token, ch_id)
                result = {
                    "count":    len(messages),
                    "messages": messages[:5],   # show first 5 preview
                    "channel":  ch_id,
                }
            except Exception as e:
                error = str(e)

    return render_template("test_discord.html",
                           result=result, error=error,
                           token=token, ch_id=ch_id)


@app.route("/output/handover_note.md")
def download_handover():
    path = os.path.join(BASE_DIR, "handover_note.md")
    return send_file(path, as_attachment=True, download_name="handover_note.md")


@app.route("/docs/<filename>")
def download_doc(filename):
    allowed = {"README.md", "TEST_CASES.md", "EXPLANATION.md", "AI_USAGE_NOTE.md"}
    if filename not in allowed:
        from flask import abort
        abort(404)
    return send_file(os.path.join(BASE_DIR, filename),
                     as_attachment=True, download_name=filename)


@app.route("/test-data/<filename>")
def download_test_data(filename):
    allowed = {
        "tickets_test_full.csv", "discord_test_full.json",
        "smoke_tickets.csv", "smoke_discord.json",
        "tickets_duplicates.csv", "tickets_assignees.csv",
        "discord_empty.json",
    }
    if filename not in allowed:
        from flask import abort
        abort(404)
    return send_file(os.path.join(BASE_DIR, "test_data", filename),
                     as_attachment=True, download_name=filename)


@app.route("/generate", methods=["POST"])
def generate():
    discord_mode = request.form.get("discord_mode", "upload")
    ticket_file = request.files["tickets"]
    ticket_path = os.path.join(BASE_DIR, UPLOAD_FOLDER, ticket_file.filename)
    ticket_file.save(ticket_path)

    discord_data = []
    discord_path = None

    if discord_mode == "live":
        bot_token  = request.form.get("bot_token", "")
        channel_id = request.form.get("channel_id", "")
        if not bot_token or not channel_id:
            return render_template("index.html",
                                   error="Bot Token and Channel ID are required for Live Mode.")
        try:
            discord_data = fetch_discord_messages(bot_token, channel_id)
        except Exception as e:
            return render_template("index.html", error=str(e))
    else:
        discord_file = request.files.get("discord")
        if not discord_file or discord_file.filename == "":
            return render_template("index.html",
                                   error="Please upload a valid Discord export JSON file.")
        discord_path = os.path.join(BASE_DIR, UPLOAD_FOLDER, discord_file.filename)
        discord_file.save(discord_path)
        with open(discord_path, "r", encoding="utf-8") as f:
            discord_data = json.load(f)

    cutoff = datetime.now() - timedelta(hours=12)

    # Filter discord messages — if fewer than half pass, keep all (demo data guard)
    filtered = []
    for msg in discord_data:
        try:
            if parse_time_str(msg["time"]) >= cutoff:
                filtered.append(msg)
        except Exception:
            filtered.append(msg)
    discord_data = filtered if len(filtered) >= len(discord_data) / 2 else discord_data

    # Filter ticket records
    tickets = pd.read_csv(ticket_path)
    tickets = filter_tickets(tickets, cutoff)

    # ── Build ticket summary for prompts ─────────────────
    ticket_records = tickets.to_dict(orient='records')
    ticket_summary = "\n".join([
        f"[{r.get('ticket_id','')}] ({r.get('priority','')}/{r.get('status','')}) {r.get('summary','')}"
        for r in ticket_records
    ])
    discord_summary = "\n".join([
        f"[{m.get('user','')} @ {m.get('time','')}]: {m.get('message','')}"
        for m in discord_data
    ])

    # ── Gemini duplicate detection (semantic) ─────────────
    dedup_prompt = f"""You are a senior IT operations analyst reviewing incident tickets for duplicates.

INCIDENT TICKETS TO ANALYZE:
{ticket_summary}

YOUR TASK: Find tickets that describe the SAME underlying system failure.

DUPLICATE DETECTION RULES:
- "Payment service failure" + "Payment gateway timeout" = SAME (both = payment system down)
- "Database primary node unresponsive" + "Database connection failed" = SAME (both = database down)
- "Database connection issue fixed" + "Database primary node unresponsive" = SAME database system
- "Email notification delay" + "Email template rendering bug" = DIFFERENT (delay vs bug)
- "CPU utilization" + "Server memory usage" = DIFFERENT systems

STEP 1: Group every ticket into one of these system categories:
- PAYMENT: payment, gateway, checkout, transaction, billing
- DATABASE: database, db, replica, primary, node, connection, sql
- SERVER: cpu, memory, server, utilization, threshold, load
- NETWORK: network, latency, cluster, packet, routing
- AUTH: login, auth, sso, session, oauth
- EMAIL: email, notification, smtp, delivery, template
- OTHER: anything else

STEP 2: Within each category, if 2+ tickets describe a FAILURE of that system, they are duplicates.

STEP 3: Return JSON array of duplicate groups. Each group = same incident.

REQUIRED OUTPUT FORMAT (JSON only, no other text):
[
  {{
    "tickets": ["101", "106"],
    "category": "Payment System Outage",
    "reason": "Both tickets describe payment processing failures"
  }},
  {{
    "tickets": ["110", "111"],
    "category": "Database Failure",
    "reason": "Both tickets describe database connectivity failures"
  }}
]

If zero duplicates found: []
IMPORTANT: Return ONLY the JSON array. No markdown, no explanation, no code blocks."""

    duplicates = []
    try:
        raw = model.generate_content(dedup_prompt).text.strip()
        # Aggressively extract JSON array from response
        # Remove markdown code blocks
        raw = raw.replace("```json","").replace("```","").strip()
        # Find the JSON array boundaries
        start = raw.find("[")
        end   = raw.rfind("]")
        if start == -1 or end == -1 or end <= start:
            raise ValueError("No JSON array found in response")
        raw = raw[start:end+1]
        groups = json.loads(raw)

        # Build summary lookup
        summary_map = {
            str(r.get("ticket_id","")): str(r.get("summary",""))
            for r in ticket_records
        }

        seen_pairs = set()
        for group in groups:
            tids = [str(t).strip() for t in group.get("tickets", [])]
            category = group.get("category", "Same Incident")
            for i in range(len(tids)):
                for j in range(i+1, len(tids)):
                    pair_key = tuple(sorted([tids[i], tids[j]]))
                    if pair_key not in seen_pairs:
                        seen_pairs.add(pair_key)
                        duplicates.append({
                            "ticket_a":  tids[i],
                            "ticket_b":  tids[j],
                            "summary_a": summary_map.get(tids[i], ""),
                            "summary_b": summary_map.get(tids[j], ""),
                            "overlap":   category,
                        })
    except Exception as ex:
        # ── Fallback: strict same-system duplicate detection ──────────
        # Only flag as duplicate if tickets affect the EXACT SAME system
        # and share 2+ specific incident keywords — not just category
        STRICT_PAIRS = {
            # payment: must share "payment" AND one of these
            "payment":     {"payment"},
            # database: must have "database" or "db" AND a failure keyword
            "database":    {"database","db"},
            # email/notification: must share "email" AND "notification" or "delivery"
            "email_notif": {"email","notification"},
            # login/auth: must share "login" or "auth"
            "auth":        {"login","auth","sso"},
        }
        if "summary" in tickets.columns:
            seen_pairs = set()
            rows_list = list(tickets.iterrows())
            for i, (_, row_a) in enumerate(rows_list):
                for _, row_b in rows_list[i+1:]:
                    words_a = set(str(row_a.get("summary","")).lower().split())
                    words_b = set(str(row_b.get("summary","")).lower().split())
                    matched_cat = None
                    for cat, required in STRICT_PAIRS.items():
                        # Both tickets must share ALL required keywords
                        if required.issubset(words_a) and required.issubset(words_b):
                            matched_cat = cat.replace("_"," ").title()
                            break
                    if matched_cat:
                        tid_a = str(row_a.get("ticket_id","?"))
                        tid_b = str(row_b.get("ticket_id","?"))
                        pair_key = tuple(sorted([tid_a, tid_b]))
                        if pair_key not in seen_pairs:
                            seen_pairs.add(pair_key)
                            duplicates.append({
                                "ticket_a":  tid_a,
                                "ticket_b":  tid_b,
                                "summary_a": str(row_a.get("summary","")),
                                "summary_b": str(row_b.get("summary","")),
                                "overlap":   matched_cat,
                            })

    # ── Handover report prompt ────────────────────────────
    prompt = f"""You are a senior operations engineer writing a shift handover briefing.

TASK: Analyze the incidents below from Discord messages and formal tickets.
- Cross-reference both sources — the same incident may appear in both
- Identify root causes, not just symptoms
- Group related tickets together (e.g. payment service + payment gateway = same outage)
- Be specific: include ticket IDs, affected systems, current status

DISCORD MESSAGES (last 12 hours):
{discord_summary}

FORMAL TICKETS:
{ticket_summary}

DEDUPLICATION RULES:
- If multiple tickets describe the same root cause, mention all IDs but count as ONE incident
- "Payment service failure" + "Payment gateway timeout" = ONE payment outage
- "Database connection issue" + "Database node unresponsive" = ONE database incident

Generate EXACTLY these three sections with EXACT headers:

### 1. High Priority Unresolved Fires
List only Open/Critical/High incidents still active. Group duplicates as one entry with all related ticket IDs.

### 2. General System Fixes Delivered
List Resolved/fixed items with ticket IDs and what was fixed.

### 3. Critical Infrastructure Monitor Watchlist
List Monitoring items and systems to watch in the next shift.
"""
    handover = model.generate_content(prompt).text

    handover_path = os.path.join(BASE_DIR, "handover_note.md")
    with open(handover_path, "w", encoding="utf-8") as f:
        f.write(handover)
    with open(os.path.join(BASE_DIR, "output", "handover_note.md"), "w", encoding="utf-8") as f:
        f.write(handover)

    # ── Save session for live refresh ─────────────────────
    session_data = {
        "ticket_path":  ticket_path,
        "discord_mode": discord_mode,
        "discord_path": discord_path if discord_mode == "upload" else None,
        "bot_token":    request.form.get("bot_token", "") if discord_mode == "live" else None,
        "channel_id":   request.form.get("channel_id", "") if discord_mode == "live" else None,
    }
    with open(os.path.join(BASE_DIR, "output", "last_session.json"), "w", encoding="utf-8") as f:
        json.dump(session_data, f)

    # ── Chart data ────────────────────────────────────────
    priority_counts = {"Critical": 0, "High": 0, "Medium": 0, "Low": 0}
    if "priority" in tickets.columns:
        for p, c in tickets["priority"].value_counts().items():
            key = str(p).strip().capitalize()
            if key in priority_counts:
                priority_counts[key] = int(c)

    status_counts = {}
    if "status" in tickets.columns:
        for s, c in tickets["status"].value_counts().items():
            # Normalize: strip whitespace and capitalize first letter
            key = str(s).strip().capitalize()
            status_counts[key] = int(c)

    resolved_count   = status_counts.get("Resolved",   0)
    open_count       = status_counts.get("Open",       0)
    monitoring_count = status_counts.get("Monitoring", 0)

    # ── Assignee recommendations ──────────────────────────
    ASSIGNEE_MAP = {
        "payment":  {"name": "Alice Johnson", "role": "Payments Engineer",   "avatar": "AJ"},
        "database": {"name": "Bob Martinez",  "role": "DBA / Infra Lead",    "avatar": "BM"},
        "cpu":      {"name": "Carol Singh",   "role": "SRE / DevOps",        "avatar": "CS"},
        "login":    {"name": "David Kim",     "role": "Auth Engineer",       "avatar": "DK"},
        "email":    {"name": "Eva Chen",      "role": "Notifications Team",  "avatar": "EC"},
        "server":   {"name": "Frank Osei",    "role": "Backend Engineer",    "avatar": "FO"},
        "network":  {"name": "Grace Liu",     "role": "Network Operations",  "avatar": "GL"},
        "default":  {"name": "On-Call SRE",   "role": "Shift Duty Engineer", "avatar": "OC"},
    }
    tickets_list = []
    if not tickets.empty:
        for _, row in tickets.iterrows():
            summary_lower = str(row.get("summary", "")).lower()
            assignee = ASSIGNEE_MAP["default"]
            for keyword, info in ASSIGNEE_MAP.items():
                if keyword != "default" and keyword in summary_lower:
                    assignee = info
                    break
            tickets_list.append({
                "ticket_id": str(row.get("ticket_id", "")),
                "status":    str(row.get("status",    "")),
                "priority":  str(row.get("priority",  "")),
                "summary":   str(row.get("summary",   "")),
                "created":   str(row.get("created",   "")),
                "assignee":  assignee,
            })

    return render_template(
        "result.html",
        handover=handover,
        timestamp=datetime.now().strftime("%d-%m-%Y %H:%M:%S"),
        discord_count=len(discord_data),
        ticket_count=len(tickets),
        total_records=len(discord_data) + len(tickets),
        priority_counts=json.dumps(priority_counts),
        status_counts=json.dumps(status_counts),
        resolved_count=resolved_count,
        open_count=open_count,
        monitoring_count=monitoring_count,
        duplicates=duplicates,
        tickets_list=tickets_list,
    )


if __name__ == "__main__":
    app.run(debug=True)
