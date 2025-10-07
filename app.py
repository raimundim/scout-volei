from flask import Flask, request, jsonify, render_template, g, send_from_directory, session, redirect, url_for, flash
import sqlite3, os
from datetime import datetime
from werkzeug.security import generate_password_hash, check_password_hash
import csv
from io import StringIO, BytesIO
from reportlab.lib.pagesizes import letter
from reportlab.pdfgen import canvas

DB_PATH = os.path.join(os.path.dirname(__file__), "scout_v2.db")
ADMIN_PASS_ENV = os.environ.get("ADMIN_PASS", "admin")  # change in production

def get_db():
    db = getattr(g, "_database", None)
    if db is None:
        db = g._database = sqlite3.connect(DB_PATH)
        db.row_factory = sqlite3.Row
    return db

def init_db():
    db = get_db()
    cur = db.cursor()
    # users (single admin)
    cur.execute("""
    CREATE TABLE IF NOT EXISTS users (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        username TEXT UNIQUE,
        password_hash TEXT
    );
    """)
    # teams
    cur.execute("""
    CREATE TABLE IF NOT EXISTS teams (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        name TEXT NOT NULL
    );
    """)
    # players
    cur.execute("""
    CREATE TABLE IF NOT EXISTS players (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        name TEXT NOT NULL,
        number TEXT,
        position TEXT,
        team_id INTEGER,
        created_at TEXT,
        FOREIGN KEY(team_id) REFERENCES teams(id)
    );
    """)
    # games
    cur.execute("""
    CREATE TABLE IF NOT EXISTS games (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        name TEXT,
        team_a_id INTEGER,
        team_b_id INTEGER,
        sets_count INTEGER DEFAULT 3,
        points_per_set INTEGER DEFAULT 25,
        started_at TEXT,
        ended_at TEXT,
        active_set INTEGER DEFAULT 1,
        status TEXT DEFAULT 'created',
        FOREIGN KEY(team_a_id) REFERENCES teams(id),
        FOREIGN KEY(team_b_id) REFERENCES teams(id)
    );
    """)
    # events
    cur.execute("""
    CREATE TABLE IF NOT EXISTS events (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        game_id INTEGER,
        set_number INTEGER,
        player_id INTEGER,
        team_id INTEGER,
        event_type TEXT, -- attack/block/serve
        success INTEGER,
        timestamp TEXT,
        FOREIGN KEY(game_id) REFERENCES games(id),
        FOREIGN KEY(player_id) REFERENCES players(id),
        FOREIGN KEY(team_id) REFERENCES teams(id)
    );
    """)
    db.commit()
    # ensure admin user exists
    cur.execute("SELECT * FROM users WHERE username='admin'")
    if not cur.fetchone():
        pwd_hash = generate_password_hash(ADMIN_PASS_ENV)
        cur.execute("INSERT INTO users (username, password_hash) VALUES (?,?)", ("admin", pwd_hash))
        db.commit()

app = Flask(__name__, template_folder="templates", static_folder="static")
app.secret_key = os.environ.get("SECRET_KEY", "dev-secret-key")

@app.before_first_request
def startup():
    init_db()

@app.teardown_appcontext
def close_conn(exception):
    db = getattr(g, "_database", None)
    if db is not None:
        db.close()

# ---- Authentication ----
def login_required(fn):
    from functools import wraps
    @wraps(fn)
    def wrapper(*args, **kwargs):
        if not session.get("user_id"):
            return jsonify({"error":"unauthenticated"}), 401
        return fn(*args, **kwargs)
    return wrapper

@app.route("/api/login", methods=["POST"])
def api_login():
    data = request.get_json()
    user = data.get("username")
    pwd = data.get("password")
    db = get_db()
    cur = db.cursor()
    cur.execute("SELECT * FROM users WHERE username=?", (user,))
    row = cur.fetchone()
    if row and check_password_hash(row["password_hash"], pwd):
        session["user_id"] = row["id"]
        session["username"] = row["username"]
        return jsonify({"status":"ok"})
    return jsonify({"error":"invalid credentials"}), 401

@app.route("/api/logout", methods=["POST"])
def api_logout():
    session.clear()
    return jsonify({"status":"ok"})

# ---- Teams ----
@app.route("/api/teams", methods=["GET","POST"])
@login_required
def api_teams():
    db = get_db(); cur = db.cursor()
    if request.method=="POST":
        name = request.get_json().get("name")
        cur.execute("INSERT INTO teams (name) VALUES (?)", (name,))
        db.commit()
        return jsonify({"id": cur.lastrowid, "name": name}), 201
    cur.execute("SELECT * FROM teams ORDER BY id")
    return jsonify([dict(r) for r in cur.fetchall()])

# ---- Players ----
@app.route("/api/players", methods=["GET","POST"])
@login_required
def api_players():
    db = get_db(); cur = db.cursor()
    if request.method=="POST":
        data = request.get_json()
        cur.execute("INSERT INTO players (name, number, position, team_id, created_at) VALUES (?,?,?,?,?)",
                    (data.get("name"), data.get("number"), data.get("position"), data.get("team_id"), datetime.utcnow().isoformat()))
        db.commit()
        return jsonify({"id": cur.lastrowid}), 201
    cur.execute("SELECT p.*, t.name as team_name FROM players p LEFT JOIN teams t ON t.id=p.team_id ORDER BY p.id")
    return jsonify([dict(r) for r in cur.fetchall()])

@app.route("/api/players/<int:pid>", methods=["PUT","DELETE"])
@login_required
def api_player_modify(pid):
    db = get_db(); cur = db.cursor()
    if request.method=="PUT":
        d = request.get_json()
        cur.execute("UPDATE players SET name=?, number=?, position=?, team_id=? WHERE id=?", (d.get("name"), d.get("number"), d.get("position"), d.get("team_id"), pid))
        db.commit()
        return jsonify({"status":"ok"})
    cur.execute("DELETE FROM players WHERE id=?", (pid,))
    db.commit()
    return jsonify({"status":"deleted"})

# ---- Games ----
@app.route("/api/games", methods=["GET","POST"])
@login_required
def api_games():
    db = get_db(); cur = db.cursor()
    if request.method=="POST":
        d = request.get_json()
        cur.execute("INSERT INTO games (name, team_a_id, team_b_id, sets_count, points_per_set, started_at, status) VALUES (?,?,?,?,?,?,?)",
                    (d.get("name"), d.get("team_a_id"), d.get("team_b_id"), d.get("sets_count",3), d.get("points_per_set",25), datetime.utcnow().isoformat(), "ongoing"))
        db.commit()
        return jsonify({"id": cur.lastrowid}), 201
    cur.execute("SELECT g.*, ta.name as team_a_name, tb.name as team_b_name FROM games g LEFT JOIN teams ta ON ta.id=g.team_a_id LEFT JOIN teams tb ON tb.id=g.team_b_id ORDER BY g.id DESC")
    return jsonify([dict(r) for r in cur.fetchall()])

@app.route("/api/games/<int:gid>/end", methods=["POST"])
@login_required
def api_game_end(gid):
    db = get_db(); cur = db.cursor()
    cur.execute("UPDATE games SET ended_at=?, status='finished' WHERE id=?", (datetime.utcnow().isoformat(), gid))
    db.commit()
    return jsonify({"status":"ended"})

@app.route("/api/games/<int:gid>/set/<int:setnum>/activate", methods=["POST"])
@login_required
def api_activate_set(gid, setnum):
    db = get_db(); cur = db.cursor()
    cur.execute("UPDATE games SET active_set=? WHERE id=?", (setnum, gid))
    db.commit()
    return jsonify({"status":"ok"})

# ---- Events ----
@app.route("/api/events", methods=["GET","POST"])
@login_required
def api_events():
    db = get_db(); cur = db.cursor()
    if request.method=="POST":
        d = request.get_json()
        game_id = d.get("game_id")
        set_number = d.get("set_number")
        player_id = d.get("player_id")
        team_id = d.get("team_id")
        event_type = d.get("event_type")
        success = 1 if d.get("success") else 0
        ts = datetime.utcnow().isoformat()
        cur.execute("INSERT INTO events (game_id,set_number,player_id,team_id,event_type,success,timestamp) VALUES (?,?,?,?,?,?,?)",
                    (game_id,set_number,player_id,team_id,event_type,success,ts))
        db.commit()
        return jsonify({"status":"ok"}), 201
    # GET events (optionally filter by game)
    game_id = request.args.get("game_id")
    if game_id:
        cur.execute("SELECT e.*, p.name as player_name, t.name as team_name FROM events e LEFT JOIN players p ON p.id=e.player_id LEFT JOIN teams t ON t.id=e.team_id WHERE e.game_id=? ORDER BY e.timestamp DESC", (game_id,))
    else:
        cur.execute("SELECT e.*, p.name as player_name, t.name as team_name FROM events e LEFT JOIN players p ON p.id=e.player_id LEFT JOIN teams t ON t.id=e.team_id ORDER BY e.timestamp DESC")
    return jsonify([dict(r) for r in cur.fetchall()])

# ---- Stats ----
@app.route("/api/stats/game/<int:gid>", methods=["GET"])
@login_required
def api_game_stats(gid):
    db = get_db(); cur = db.cursor()
    # game info
    cur.execute("SELECT * FROM games WHERE id=?", (gid,))
    game = cur.fetchone()
    if not game:
        return jsonify({"error":"not found"}), 404
    # teams
    cur.execute("SELECT id, name FROM teams WHERE id IN (?,?)", (game["team_a_id"], game["team_b_id"]))
    teams = {r["id"]: r["name"] for r in cur.fetchall()}
    # per set scores
    cur.execute("""
    SELECT set_number, team_id, SUM(CASE WHEN success=1 THEN 1 ELSE 0 END) as points
    FROM events
    WHERE game_id=?
    GROUP BY set_number, team_id
    """, (gid,))
    set_scores = {}
    for r in cur.fetchall():
        sn = r["set_number"]
        tid = r["team_id"]
        pts = r["points"] or 0
        set_scores.setdefault(sn, {})[tid] = pts
    # per player stats (successes/attempts per type)
    cur.execute("""
    SELECT player_id, p.name as player_name, event_type,
        SUM(CASE WHEN success=1 THEN 1 ELSE 0 END) as successes,
        COUNT(*) as attempts
    FROM events e LEFT JOIN players p ON p.id=e.player_id
    WHERE game_id=?
    GROUP BY player_id, event_type
    """, (gid,))
    players = {}
    for r in cur.fetchall():
        pid = r["player_id"]
        if pid is None: continue
        players.setdefault(pid, {"name": r["player_name"], "by_type": {}})
        players[pid]["by_type"][r["event_type"]] = {"successes": r["successes"], "attempts": r["attempts"], "success_rate": round((r["successes"]/r["attempts"]*100) if r["attempts"] else 0,1)}
    return jsonify({"game": dict(game), "teams": teams, "set_scores": set_scores, "players": players})

# ---- Export CSV ----
@app.route("/api/games/<int:gid>/export/csv", methods=["GET"])
@login_required
def api_export_csv(gid):
    stats = api_game_stats(gid).get_json()
    si = StringIO()
    cw = csv.writer(si)
    cw.writerow(["Game", stats["game"]["name"]])
    cw.writerow([])
    cw.writerow(["Set", "Team", "Points"])
    for setnum, scores in stats["set_scores"].items():
        for tid, pts in scores.items():
            cw.writerow([setnum, stats["teams"].get(tid, tid), pts])
    cw.writerow([])
    cw.writerow(["Player", "Event Type", "Successes", "Attempts", "Success Rate"])
    for pid, p in stats["players"].items():
        for et, v in p["by_type"].items():
            cw.writerow([p["name"], et, v["successes"], v["attempts"], f"{v['success_rate']}%"])
    output = si.getvalue().encode('utf-8')
    return (output, 200, {
        "Content-Type": "text/csv; charset=utf-8",
        "Content-Disposition": f"attachment; filename=game_{gid}_stats.csv"
    })

# ---- Export PDF (reportlab) ----
@app.route("/api/games/<int:gid>/export/pdf", methods=["GET"])
@login_required
def api_export_pdf(gid):
    stats = api_game_stats(gid).get_json()
    buffer = BytesIO()
    p = canvas.Canvas(buffer, pagesize=letter)
    width, height = letter
    y = height - 50
    p.setFont("Helvetica-Bold", 14)
    p.drawString(50, y, f"Game: {stats['game']['name']}")
    y -= 30
    p.setFont("Helvetica", 12)
    p.drawString(50, y, "Set scores:")
    y -= 20
    for setnum, scores in stats["set_scores"].items():
        line = f"Set {setnum}: "
        line += ", ".join([f"{stats['teams'].get(tid, tid)}: {pts}" for tid, pts in scores.items()])
        p.drawString(60, y, line)
        y -= 15
    y -= 10
    p.drawString(50, y, "Player stats:")
    y -= 20
    for pid, pstat in stats["players"].items():
        p.drawString(60, y, f"{pstat['name']}")
        y -= 15
        for et, v in pstat["by_type"].items():
            p.drawString(70, y, f"- {et}: {v['successes']}/{v['attempts']} ({v['success_rate']}%)")
            y -= 12
        y -= 6
        if y < 100:
            p.showPage()
            y = height - 50
    p.save()
    buffer.seek(0)
    return send_file_like(buffer, f"game_{gid}_stats.pdf")

def send_file_like(buffer, filename):
    from flask import send_file
    return send_file(buffer, mimetype='application/pdf', as_attachment=True, download_name=filename)

# ---- Serve frontend ----
@app.route("/")
def index():
    return render_template("index.html")

# Static download of DB (admin)
@app.route("/download/db")
@login_required
def download_db():
    return send_from_directory(os.path.dirname(DB_PATH), os.path.basename(DB_PATH), as_attachment=True)