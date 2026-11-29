"""Template web-sqli-flask. INTENTIONALLY VULNERABLE (CWE-89) — challenge code only.

The flag never appears here: the admin note contains FLAG_MARKER, and the fixed
flag middleware swaps it for a per-actor flag when it shows up in a response.
"""

import os
import sqlite3

from flag_middleware import FlagMiddleware
from flask import Flask, render_template_string, request

app = Flask(__name__)
app.wsgi_app = FlagMiddleware(app.wsgi_app)

db = sqlite3.connect(":memory:", check_same_thread=False)
db.executescript(
    """
    CREATE TABLE books (title TEXT, author TEXT);
    CREATE TABLE notes (content TEXT, owner TEXT);
    INSERT INTO books VALUES
        ('The Hidden Index', 'R. Query'),
        ('Silent Harbor', 'M. Reed'),
        ('Null Pointer Blues', 'C. Seg');
    """
)
db.execute("INSERT INTO notes VALUES (?, 'admin')", (f"Remember: {os.environ['FLAG_MARKER']}",))

PAGE = """<!doctype html>
<title>Bookstore</title>
<h1>Bookstore search</h1>
<form><input name="q" value="{{ q }}"><button>Search</button></form>
<ul>{% for title, author in rows %}<li>{{ title }} by {{ author }}</li>{% endfor %}</ul>
{% if error %}<p>{{ error }}</p>{% endif %}
"""


def search_filter(q: str) -> str:
    # Twist: the "security filter" only removes lowercase 'union'.
    return q.replace("union", "")


@app.get("/")
def index():
    q = request.args.get("q", "")
    rows, error = [], None
    if q:
        try:
            # Vulnerable on purpose: user input concatenated into SQL.
            rows = db.execute(f"SELECT title, author FROM books WHERE title LIKE '%{search_filter(q)}%'").fetchall()
        except sqlite3.Error:
            error = "Search failed."
    return render_template_string(PAGE, q=q, rows=rows, error=error)


@app.get("/health")
def health():
    return "ok"


if __name__ == "__main__":
    app.run(host="0.0.0.0", port=5000)
