from contextlib import closing
import asyncio
import sys
import os
import json
import logging
import io
import time
import sqlite3
from pathlib import Path
from datetime import datetime

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from core.bank_pilot_roles import paper_child_environment, require_clean_startup_environment
if __name__ == "__main__":
    require_clean_startup_environment()


def latest_return():
    path = ROOT / 'core/paper_budget.sqlite'
    if not path.exists():
        return 0
    with closing(sqlite3.connect(path.as_uri() + '?mode=ro', uri=True)) as db:
        return db.execute("SELECT coalesce(max(ts),0) FROM events WHERE kind='return'").fetchone()[0]


async def wait_for_selection(interval, seen=None):
    from core.paper_budget import reconcile_terminal_allocations
    deadline = time.time() + interval
    seen = latest_return() if seen is None else seen
    while time.time() < deadline:
        returned, blocked = reconcile_terminal_allocations(ROOT, recover=True)
        for ticker, reason in blocked.items():
            logger.error('PAPER allocation retained: %s: %s', ticker, reason)
        current = latest_return()
        if current > seen:
            seen = current
            deadline = current + interval
            logger.info('Selection timer reset after confirmed PAPER return: %s', returned)
        await asyncio.sleep(min(1, max(0, deadline - time.time())))

# Загрузка окружения

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s: %(message)s")
logger = logging.getLogger("SupervisorService")

def get_sleep_interval():
    """Читает supervisor_interval_days из config.json и переводит в секунды"""
    config_path = os.path.join(os.path.dirname(os.path.dirname(__file__)), "config.json")
    try:
        if os.path.exists(config_path):
            with open(config_path, "r", encoding="utf-8") as f:
                config = json.load(f)
            days = config.get("supervisor_interval_days", 0.125)
            # Возвращаем интервал в секундах
            return max(300, days * 86400)
    except Exception as e:
        logger.error(f"Error reading config for interval: {e}")
    return 3600

async def main():
    python_exe = sys.executable
    script_path = os.path.join(os.path.dirname(__file__), "swarm_manager.py")
    
    logger.info("Supervisor Service started (Async Mode).")
    
    while True:
        seen = latest_return()
        # Считываем актуальный интервал перед каждым циклом
        interval_sec = get_sleep_interval()
        
        logger.info(f"--- Running Supervisor Cycle at {datetime.now().strftime('%c')} ---")
        try:
            # Запускаем supervisor.py асинхронно и ждем завершения
            proc = await asyncio.create_subprocess_exec(
                python_exe, script_path,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE, env={**paper_child_environment(), "PYTHONPATH": str(ROOT)}
            )
            
            # Мы можем читать вывод в реальном времени или дождаться окончания
            stdout, stderr = await proc.communicate()
            
            if proc.returncode == 0:
                logger.info("Cycle completed successfully.")
                if stdout:
                    output = stdout.decode('utf-8', errors='replace').strip()
                    for line in output.split('\n'):
                        logger.info(f"SUPERVISOR: {line}")
            else:
                logger.error(f"Cycle failed with exit code {proc.returncode}")
                if stderr:
                    error_output = stderr.decode('utf-8', errors='replace').strip()
                    for line in error_output.split('\n'):
                        logger.error(f"SUPERVISOR ERROR: {line}")
                    
        except Exception as e:
            logger.error(f"Unexpected error during cycle: {e}")
            
        logger.info(f"Sleeping for {interval_sec / 3600:.1f} hours...")
        await wait_for_selection(interval_sec, seen)

if __name__ == "__main__":
    # Force UTF-8 for Windows streams (only when running directly)
    if sys.platform == "win32":
        sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")
        sys.stderr = io.TextIOWrapper(sys.stderr.buffer, encoding="utf-8", errors="replace")
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        logger.info("Supervisor Service stopped by user.")
