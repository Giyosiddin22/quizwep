"""
Quiz Web App — Flask backend
- Admin: /admin (parol bilan kirish, test yaratish, o'chirish)
- Foydalanuvchi: /quiz/<link> (test topshirish)
- SQLite database
"""
import os
import json
import random
import string
import sqlite3
from functools import wraps
from datetime import datetime
from flask import (
    Flask, request, jsonify, session,
    send_from_directory, g
)
from werkzeug.security import generate_password_hash, check_password_hash

app = Flask(__name__, static_folder=".", static_url_path="")
app.secret_key = os.environ.get("SECRET_KEY", "quizweb-secret-2024-uzb")

_default_db = "/tmp/quiz.db" if os.path.exists("/tmp") else "quiz.db"
DB_FILE = os.environ.get("DB_FILE", _default_db)
ADMIN_USERNAME = os.environ.get("ADMIN_USERNAME", "admin")
ADMIN_PASSWORD = os.environ.get("ADMIN_PASSWORD", "admin123")


# ═══════════════════════════════════════════════════════════════
#  DATABASE
# ═══════════════════════════════════════════════════════════════

def init_db():
    db = sqlite3.connect(DB_FILE)
    db.execute("PRAGMA foreign_keys = ON")
    db.executescript("""
        CREATE TABLE IF NOT EXISTS tests (
            id         INTEGER PRIMARY KEY AUTOINCREMENT,
            title      TEXT NOT NULL,
            link       TEXT UNIQUE NOT NULL,
            created_at TEXT DEFAULT (datetime('now'))
        );

        CREATE TABLE IF NOT EXISTS questions (
            id            INTEGER PRIMARY KEY AUTOINCREMENT,
            test_id       INTEGER NOT NULL REFERENCES tests(id) ON DELETE CASCADE,
            question_text TEXT NOT NULL,
            position      INTEGER DEFAULT 0
        );

        CREATE TABLE IF NOT EXISTS options (
            id          INTEGER PRIMARY KEY AUTOINCREMENT,
            question_id INTEGER NOT NULL REFERENCES questions(id) ON DELETE CASCADE,
            option_text TEXT NOT NULL,
            is_correct  INTEGER DEFAULT 0
        );

        CREATE TABLE IF NOT EXISTS results (
            id           INTEGER PRIMARY KEY AUTOINCREMENT,
            test_id      INTEGER NOT NULL REFERENCES tests(id) ON DELETE CASCADE,
            name         TEXT NOT NULL,
            score        INTEGER DEFAULT 0,
            total        INTEGER DEFAULT 0,
            completed_at TEXT DEFAULT (datetime('now'))
        );
    """)
    db.commit()
    db.close()




def get_db():
    # DB ni har safar mavjudligini tekshiramiz (Render /tmp ni reset qilishi mumkin)
    init_db()
    if "db" not in g:
        g.db = sqlite3.connect(DB_FILE)
        g.db.row_factory = sqlite3.Row
        g.db.execute("PRAGMA foreign_keys = ON")
    return g.db


@app.teardown_appcontext
def close_db(e=None):
    db = g.pop("db", None)
    if db:
        db.close()


def gen_link(n=8):
    return "".join(random.choices(string.ascii_lowercase + string.digits, k=n))


# ═══════════════════════════════════════════════════════════════
#  AUTH
# ═══════════════════════════════════════════════════════════════

def login_required(f):
    @wraps(f)
    def decorated(*args, **kwargs):
        if not session.get("admin"):
            return jsonify({"error": "Ruxsat yo'q"}), 401
        return f(*args, **kwargs)
    return decorated


@app.route("/api/login", methods=["POST"])
def login():
    data = request.json or {}
    username = data.get("username", "")
    password = data.get("password", "")
    if username == ADMIN_USERNAME and password == ADMIN_PASSWORD:
        session["admin"] = True
        return jsonify({"ok": True})
    return jsonify({"error": "Login yoki parol noto'g'ri"}), 401


@app.route("/api/logout", methods=["POST"])
def logout():
    session.pop("admin", None)
    return jsonify({"ok": True})


@app.route("/api/me")
def me():
    return jsonify({"admin": bool(session.get("admin"))})


# ═══════════════════════════════════════════════════════════════
#  ADMIN API — TESTLAR
# ═══════════════════════════════════════════════════════════════

@app.route("/api/tests", methods=["GET"])
@login_required
def list_tests():
    db = get_db()
    rows = db.execute("""
        SELECT t.*, COUNT(q.id) as question_count
        FROM tests t
        LEFT JOIN questions q ON q.test_id = t.id
        GROUP BY t.id
        ORDER BY t.created_at DESC
    """).fetchall()
    return jsonify([dict(r) for r in rows])


@app.route("/api/tests", methods=["POST"])
@login_required
def create_test():
    data = request.json or {}
    title = (data.get("title") or "").strip()
    questions_raw = data.get("questions", "").strip()

    if not title:
        return jsonify({"error": "Nom bo'sh bo'lmasin"}), 400
    if not questions_raw:
        return jsonify({"error": "Savollar bo'sh bo'lmasin"}), 400

    questions, errors = parse_questions(questions_raw)
    if not questions:
        return jsonify({"error": "Savollar topilmadi", "details": errors}), 400

    questions = questions[:100]
    link = gen_link()

    db = get_db()
    cur = db.execute("INSERT INTO tests (title, link) VALUES (?, ?)", (title, link))
    test_id = cur.lastrowid

    for i, q in enumerate(questions):
        cur2 = db.execute(
            "INSERT INTO questions (test_id, question_text, position) VALUES (?, ?, ?)",
            (test_id, q["text"], i)
        )
        q_id = cur2.lastrowid
        for opt in q["options"]:
            db.execute(
                "INSERT INTO options (question_id, option_text, is_correct) VALUES (?, ?, ?)",
                (q_id, opt["text"], int(opt["is_correct"]))
            )

    db.commit()
    return jsonify({
        "ok": True,
        "test_id": test_id,
        "link": link,
        "question_count": len(questions),
        "skipped": len(errors)
    })


@app.route("/api/tests/<int:test_id>", methods=["DELETE"])
@login_required
def delete_test(test_id):
    db = get_db()
    db.execute("DELETE FROM tests WHERE id = ?", (test_id,))
    db.commit()
    return jsonify({"ok": True})


@app.route("/api/tests/<int:test_id>/results")
@login_required
def test_results(test_id):
    db = get_db()
    rows = db.execute("""
        SELECT * FROM results WHERE test_id = ?
        ORDER BY completed_at DESC
    """, (test_id,)).fetchall()
    return jsonify([dict(r) for r in rows])


# ═══════════════════════════════════════════════════════════════
#  FOYDALANUVCHI API
# ═══════════════════════════════════════════════════════════════

@app.route("/api/quiz/<link>")
def get_quiz(link):
    db = get_db()
    test = db.execute("SELECT * FROM tests WHERE link = ?", (link,)).fetchone()
    if not test:
        return jsonify({"error": "Test topilmadi"}), 404

    questions = db.execute(
        "SELECT * FROM questions WHERE test_id = ? ORDER BY position",
        (test["id"],)
    ).fetchall()

    qs = []
    for q in questions:
        opts = db.execute(
            "SELECT id, option_text FROM options WHERE question_id = ?",
            (q["id"],)
        ).fetchall()
        qs.append({
            "id": q["id"],
            "text": q["question_text"],
            "options": [{"id": o["id"], "text": o["option_text"]} for o in opts]
        })

    # Aralashtiramiz
    random.shuffle(qs)
    for q in qs:
        random.shuffle(q["options"])

    return jsonify({
        "title": test["title"],
        "test_id": test["id"],
        "questions": qs
    })


@app.route("/api/quiz/check", methods=["POST"])
def check_answer():
    data = request.json or {}
    option_id = data.get("option_id")
    if not option_id:
        return jsonify({"error": "option_id kerak"}), 400

    db = get_db()
    opt = db.execute("SELECT * FROM options WHERE id = ?", (option_id,)).fetchone()
    if not opt:
        return jsonify({"error": "Javob topilmadi"}), 404

    correct_opt = db.execute(
        "SELECT * FROM options WHERE question_id = ? AND is_correct = 1",
        (opt["question_id"],)
    ).fetchone()

    return jsonify({
        "is_correct": bool(opt["is_correct"]),
        "correct_id": correct_opt["id"] if correct_opt else None,
        "correct_text": correct_opt["option_text"] if correct_opt else ""
    })


@app.route("/api/quiz/result", methods=["POST"])
def save_result():
    data = request.json or {}
    test_id = data.get("test_id")
    name = (data.get("name") or "Anonim").strip()[:50]
    score = int(data.get("score", 0))
    total = int(data.get("total", 0))

    if not test_id:
        return jsonify({"error": "test_id kerak"}), 400

    db = get_db()
    db.execute(
        "INSERT INTO results (test_id, name, score, total) VALUES (?, ?, ?, ?)",
        (test_id, name, score, total)
    )
    db.commit()
    return jsonify({"ok": True})


# ═══════════════════════════════════════════════════════════════
#  PARSER
# ═══════════════════════════════════════════════════════════════

import re

def parse_questions(text: str):
    blocks = re.split(r"\n\s*\n", text.strip())
    questions = []
    errors = []
    opt_re = re.compile(r"^#?[A-Da-d][).]\s*\S")

    for i, block in enumerate(blocks, 1):
        lines = [l.strip() for l in block.splitlines() if l.strip()]
        if not lines:
            continue

        q_lines, o_lines = [], []
        for ln in lines:
            if opt_re.match(ln):
                o_lines.append(ln)
            else:
                if not o_lines:
                    q_lines.append(ln)

        if not q_lines:
            errors.append(f"{i}-savol: savol matni yo'q")
            continue
        if len(o_lines) < 2:
            errors.append(f"{i}-savol: kamida 2 variant kerak")
            continue
        if len(o_lines) > 4:
            errors.append(f"{i}-savol: maksimal 4 variant")
            continue

        options = []
        correct = 0
        ok = True
        for ln in o_lines:
            is_c = ln.startswith("#")
            m = re.match(r"^#?[A-Da-d][).]\s*(.+)$", ln)
            if not m:
                errors.append(f"{i}-savol: format xato: {ln}")
                ok = False
                break
            options.append({"text": m.group(1).strip(), "is_correct": is_c})
            if is_c:
                correct += 1

        if not ok:
            continue
        if correct == 0:
            errors.append(f"{i}-savol: to'g'ri javob belgilanmagan (#)")
            continue
        if correct > 1:
            errors.append(f"{i}-savol: faqat 1 ta to'g'ri javob bo'lishi kerak")
            continue

        questions.append({"text": " ".join(q_lines), "options": options})

    return questions, errors


# ═══════════════════════════════════════════════════════════════
#  SAHIFALAR
# ═══════════════════════════════════════════════════════════════

@app.route("/")
def index():
    return send_from_directory(".", "index.html")


@app.route("/admin")
def admin_page():
    return send_from_directory(".", "admin.html")


@app.route("/quiz/<link>")
def quiz_page(link):
    return send_from_directory(".", "quiz.html")


# ═══════════════════════════════════════════════════════════════
#  MAIN
# ═══════════════════════════════════════════════════════════════

if __name__ == "__main__":
    init_db()
    print("=" * 50)
    print("Quiz Web App ishga tushdi!")
    print(f"Admin: http://localhost:5000/admin")
    print(f"Login: {ADMIN_USERNAME} / {ADMIN_PASSWORD}")
    print("=" * 50)
    app.run(debug=False, host="0.0.0.0", port=5000)
