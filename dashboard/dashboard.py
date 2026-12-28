#!/usr/bin/env python3
"""Dashboard — Flask сервер для мониторинга и управления Prosperous Bot.

Запуск:
  python dashboard.py                  # Разработка
  python dashboard.py --production     # Продакшен (waitress)

Требования:
  pip install flask bcrypt psutil pyyaml
"""

import json
import logging
import os
import sys
from datetime import datetime
from functools import wraps
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from core.pm2_status import read_pm2_status

import yaml

# ─── Paths ────────────────────────────────────────────────────

DASHBOARD_DIR = Path(__file__).parent
TEMPLATES_DIR = DASHBOARD_DIR / "templates"
STATIC_DIR = DASHBOARD_DIR / "static"

# ─── Load config ──────────────────────────────────────────────

CONFIG_PATH = DASHBOARD_DIR / "config.yaml"


def load_config() -> dict:
    if not CONFIG_PATH.exists():
        print(f"[ERROR] config.yaml not found at {CONFIG_PATH}")
        sys.exit(1)
    with open(CONFIG_PATH, "r", encoding="utf-8") as f:
        return yaml.safe_load(f)


config = load_config()

PROJECT_PATH = Path(config["paths"]["project"])
LOGS_PATH = Path(config["paths"]["logs"])
DATA_PATH = Path(config["paths"]["data"])
PM2_LOGS_PATH = Path(config["paths"]["pm2_logs"])

# ─── Imports ─────────────────────────────────────────────────

import flask
import bcrypt
from flask import (
    Flask, request, redirect, url_for,
    session, flash, render_template, jsonify
)

# ─── App factory ──────────────────────────────────────────────


def create_app():
    app = Flask(
        __name__,
        template_folder=str(TEMPLATES_DIR),
        static_folder=str(STATIC_DIR),
    )
    app.secret_key = config["server"]["secret_key"]
    app.config["SESSION_COOKIE_HTTPONLY"] = True
    app.config["SESSION_COOKIE_SAMESITE"] = "Lax"
    app.config["PERMANENT_SESSION_LIFETIME"] = 3600

    # Logging
    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(logging.Formatter(
        "[%(asctime)s] %(levelname)s %(name)s: %(message)s"
    ))
    app.logger.addHandler(handler)
    app.logger.setLevel(logging.INFO)

    # ─── Decorators ───────────────────────────────────────────

    def login_required(f):
        @wraps(f)
        def decorated(*args, **kwargs):
            if not session.get("authenticated"):
                flash("Требуется авторизация", "warning")
                return redirect(url_for("login"))
            return f(*args, **kwargs)
        return decorated

    # ─── Routes ───────────────────────────────────────────────

    @app.route("/login", methods=["GET", "POST"])
    def login():
        if session.get("authenticated"):
            return redirect(url_for("dashboard"))

        if request.method == "POST":
            username = request.form.get("username", "").strip()
            password = request.form.get("password", "")

            if (username == config["auth"]["username"] and
                    bcrypt.checkpw(
                        password.encode("utf-8"),
                        config["auth"]["password_hash"].encode("utf-8")
                    )):
                session["authenticated"] = True
                session["username"] = username
                session["csrf_token"] = os.urandom(32).hex()
                session.permanent = True
                app.logger.info(
                    f"User '{username}' logged in from {request.remote_addr}"
                )
                return redirect(url_for("dashboard"))
            else:
                app.logger.warning(
                    f"Failed login for '{username}' from {request.remote_addr}"
                )
                flash("Неверный логин или пароль", "danger")

        return render_template("login.html")

    @app.route("/logout")
    def logout():
        session.clear()
        flash("Вы вышли из системы", "info")
        return redirect(url_for("login"))

    @app.route("/")
    @login_required
    def dashboard():
        return render_template(
            "dashboard.html",
            refresh_sec=config["refresh"]["dashboard_sec"],
            control_enabled=False,
        )

    @app.route("/ticker/<mode>/<ticker>")
    @login_required
    def ticker_detail(mode, ticker):
        return render_template(
            "ticker.html",
            mode=mode, ticker=ticker,
            refresh_sec=config["refresh"]["ticker_sec"],
            control_enabled=False,
        )

    @app.route("/history")
    @login_required
    def history():
        return render_template("history.html")

    @app.route("/logs/<mode>/<ticker>")
    @login_required
    def logs(mode, ticker):
        return render_template(
            "logs.html",
            mode=mode, ticker=ticker,
            refresh_sec=config["refresh"]["logs_sec"],
        )

    @app.route("/settings")
    @login_required
    def settings():
        return render_template("settings.html", config={**config, "control": {"enabled": False, "allowed_commands": []}})

    @app.route("/health")
    def health():
        """Health check endpoint for service-watchdog (no auth required)."""
        now = datetime.now()
        # Direct PM2 check without data_collector (avoids shell issues)
        try:
            procs = read_pm2_status()
            pm2_list = [
                {"name": p.get("name", ""), "status": p.get("pm2_env", {}).get("status", "unknown")}
                for p in procs
            ]
        except Exception:
            pm2_list = []

        # Check supervisor alive
        sup = next((p for p in pm2_list if p.get("name") == "supervisor-service"), None)
        supervisor_ok = sup is not None and sup.get("status") == "online"

        # Check active REAL bots heartbeat (closed/unknown do not count as active).
        from data_collector import _real_tickers, _get_ticker_summary
        real_bots = [_get_ticker_summary(ticker, "real") for ticker in _real_tickers()]
        active_real = [b for b in real_bots if b.get("classification") == "active"]
        unknown_real = [b for b in real_bots if b.get("classification") == "unknown"]
        stale_count = sum(1 for b in active_real if not b.get("heartbeat_ok", True))
        bots_ok = stale_count <= 1

        status = "ok" if (supervisor_ok and bots_ok) else "degraded"
        code = 200 if status == "ok" else 503

        return jsonify({
            "status": status,
            "timestamp": now.isoformat(),
            "supervisor": "online" if supervisor_ok else "offline",
            "stale_bots": stale_count,
            "real_bots": len(active_real),
            "real_unknown_bots": len(unknown_real),
            "real_closed_bots": sum(1 for b in real_bots if b.get("classification") == "closed"),
        }), code

    # ─── API endpoints ─────────────────────────────────────────

    @app.route("/api/swarm-curve")
    @login_required
    def api_swarm_curve():
        from swarm_curve import read_curve
        return jsonify(read_curve(PROJECT_PATH))

    @app.route("/api/overview")
    @login_required
    def api_overview():
        from data_collector import get_system_overview
        return jsonify(get_system_overview())

    @app.route("/api/ticker/<mode>/<ticker>")
    @login_required
    def api_ticker(mode, ticker):
        from data_collector import get_ticker_details
        return jsonify(get_ticker_details(mode, ticker))

    @app.route("/api/history")
    @login_required
    def api_history():
        from data_collector import get_history_data
        return jsonify(get_history_data())

    @app.route("/api/logs/<mode>/<ticker>")
    @login_required
    def api_logs(mode, ticker):
        from data_collector import get_log_tail
        lines = int(request.args.get("lines", 100))
        offset = int(request.args.get("offset", 0))
        return jsonify(get_log_tail(mode, ticker, lines, offset))

    @app.route("/api/pm2/list")
    @login_required
    def api_pm2_list():
        from data_collector import get_pm2_processes
        return jsonify(get_pm2_processes())

    # ─── Control API ───────────────────────────────────────────

    # This candidate deliberately has no process mutation capability.
    # Auth/CSRF checks provide explicit denial responses; valid credentials
    # cannot authorize any control operation. No request body or target is used.
    def _reject_control():
        if session.get("authenticated") is not True:
            return jsonify({"success": False, "error": "Authentication required"}), 401
        expected = session.get("csrf_token")
        supplied = request.headers.get("X-CSRF-Token")
        if (not isinstance(expected, str) or not expected.strip() or
                not isinstance(supplied, str) or not supplied.strip() or
                supplied != expected):
            return jsonify({"success": False, "error": "CSRF validation failed"}), 403
        return jsonify({"success": False, "error": "Dashboard control disabled: read-only policy"}), 403

    @app.route("/api/control/pm2", methods=["POST"])
    def api_control_pm2():
        return _reject_control()

    @app.route("/api/control/emergency-stop", methods=["POST"])
    def api_emergency_stop():
        return _reject_control()

    @app.errorhandler(404)
    def not_found(e):
        if request.path.startswith("/api/"):
            return jsonify({"error": "Not found"}), 404
        return render_template("dashboard.html",
                               error="Страница не найдена"), 404

    @app.errorhandler(500)
    def server_error(e):
        app.logger.error(f"Server error: {e}")
        if request.path.startswith("/api/"):
            return jsonify({"error": "Internal error"}), 500
        return render_template("dashboard.html",
                               error="Ошибка сервера"), 500

    return app


# ─── Entry point ──────────────────────────────────────────────

if __name__ == "__main__":
    import argparse
    parser = argparse.ArgumentParser()
    parser.add_argument("--production", action="store_true")
    parser.add_argument("--host", default=config["server"]["host"])
    parser.add_argument("--port", type=int, default=config["server"]["port"])
    args = parser.parse_args()

    app = create_app()

    print("=" * 60)
    print("  Prosperous Bot Dashboard")
    print(f"  URL: http://{args.host}:{args.port}")
    print("  Press Ctrl+C to stop")
    print("=" * 60)

    if args.production:
        try:
            from waitress import serve
            print("  [production] Running with waitress...")
            serve(app, host=args.host, port=args.port, threads=4)
        except ImportError:
            print("  [production] waitress not installed.")
            print("  Install: pip install waitress")
            print("  Falling back to Flask dev server...")
            app.run(host=args.host, port=args.port, debug=False)
    else:
        app.run(
            host=args.host, port=args.port,
            debug=config["server"]["debug"],
        )
