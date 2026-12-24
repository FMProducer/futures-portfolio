import os
import json
import time
import asyncio
import random
import tempfile
from copy import deepcopy
from decimal import Decimal
from filelock import FileLock
from typing import Dict, Any

async def safe_load_json(path: str, default: Dict[str, Any], retries: int = 15) -> Dict[str, Any]:
    """
    Безопасное чтение JSON без блокировок.
    Использует ретраи при ошибках чтения или декодирования.
    """
    for attempt in range(retries):
        try:
            return await asyncio.to_thread(safe_load_json_sync, path, default)
        except Exception:
            if attempt == retries - 1:
                return default
            await asyncio.sleep(0.05 + random.random() * 0.1)
    return default

def safe_load_json_sync(path: str, default: Dict[str, Any], retries: int = 5) -> Dict[str, Any]:
    """Синхронная версия безопасного чтения JSON."""
    if not os.path.exists(path):
        return default
        
    for attempt in range(retries):
        try:
            with open(path, "r", encoding="utf-8", errors="replace") as f:
                content = f.read()
                if not content:
                    return default
                return json.loads(content)
        except (json.JSONDecodeError, PermissionError, OSError):
            if attempt == retries - 1:
                return default
            time.sleep(0.05 + random.random() * 0.1)
    return default

async def safe_save_json(path: str, data: Dict[str, Any]) -> None:
    """
    Atomic JSON save; shared configuration updates also hold the account lock.
    Гарантирует целостность данных при сбоях.
    """
    await asyncio.to_thread(safe_save_json_sync, path, data)

def merge_funding_receipts(data, latest):
    """Preserve reserve settlements when a config writer holds an older snapshot."""
    merged = deepcopy(data)
    credits = merged.get("siphoning_credits", {})
    latest_credits = latest.get("siphoning_credits", {})
    paper_credits = merged.get("paper_safe_credits", {})
    for identity, amount in latest.get("paper_safe_credits", {}).items():
        value = Decimal(str(amount))
        if (not identity.startswith("paper:") or identity in credits or identity in latest_credits
                or not value.is_finite() or value <= 0):
            raise ValueError("Invalid PAPER SAFE credit receipt")
        if identity in paper_credits and Decimal(str(paper_credits[identity])) != value:
            raise ValueError("PAPER SAFE credit receipt changed")
        paper_credits[identity] = amount
        merged["paper_safe_credits"] = paper_credits
    for identity, amount in latest_credits.items():
        if identity in paper_credits:
            raise ValueError("Duplicate legacy and PAPER SAFE credit receipt")
        if identity in credits:
            if Decimal(str(credits[identity])) != Decimal(str(amount)):
                raise ValueError("Siphon credit receipt changed")
            continue
        mode = identity.split(":", 1)[0]
        value = Decimal(str(amount))
        if mode not in ("real", "paper") or not value.is_finite() or value <= 0:
            raise ValueError("Invalid siphon credit receipt")
        key = "cash_reserve_usdt" if mode == "real" else "paper_account_free_margin"
        from core.funding import json_decimal
        merged["portfolios"][0][key] = json_decimal(Decimal(str(merged["portfolios"][0].get(key, 0))) + value)
        credits[identity] = amount
        merged["siphoning_credits"] = credits
    emergency = merged.setdefault("emergency_margin_receipts", {}) if latest.get("emergency_margin_receipts") else {}
    for identity, receipt in latest.get("emergency_margin_receipts", {}).items():
        if identity in emergency:
            if emergency[identity] != receipt:
                raise ValueError("Emergency margin receipt changed")
            continue
        mode = identity.split(":", 1)[0]
        settled = Decimal(receipt["settled"])
        if mode not in ("real", "paper") or not settled.is_finite() or settled > 0:
            raise ValueError("Invalid emergency margin receipt")
        key = "cash_reserve_usdt" if mode == "real" else "paper_account_free_margin"
        from core.funding import json_decimal
        portfolio = merged["portfolios"][0]
        balance = Decimal(str(portfolio.get(key, 0))) + settled
        if not balance.is_finite() or balance < 0:
            raise ValueError("Stale config cannot reconcile emergency margin")
        portfolio[key] = json_decimal(balance)
        emergency[identity] = receipt
    if "funding_reserve_totals" in latest:
        old_totals = merged.get("funding_reserve_totals", {})
        if "funding_reserve_receipts" in merged:
            old_totals = {key: str(sum((Decimal(r["settled"]) for r in merged["funding_reserve_receipts"].values()
                                       if r["reserve_key"] == key), Decimal(0)))
                          for key in ("cash_reserve_usdt", "paper_account_free_margin")}
        for key, value in latest["funding_reserve_totals"].items():
            reserve = Decimal(str(merged["portfolios"][0].get(key, 0))) + Decimal(value) - Decimal(old_totals.get(key, "0"))
            if not reserve.is_finite() or reserve < 0:
                raise ValueError("Stale config cannot reconcile funding reserve")
            from core.funding import json_decimal
            merged["portfolios"][0][key] = json_decimal(reserve)
        merged.pop("funding_reserve_receipts", None)
        merged["funding_reserve_totals"] = deepcopy(latest["funding_reserve_totals"])
        if "funding_reserve_checkpoint" in latest:
            merged["funding_reserve_checkpoint"] = latest["funding_reserve_checkpoint"]
        return merged
    receipts = merged.setdefault("funding_reserve_receipts", {})
    for identity, receipt in latest.get("funding_reserve_receipts", {}).items():
        if identity in receipts:
            if receipts[identity] != receipt:
                raise ValueError("Funding reserve receipt changed")
            continue
        key = receipt["reserve_key"]
        if key not in ("cash_reserve_usdt", "paper_account_free_margin"):
            raise ValueError("Invalid funding reserve key")
        portfolio = merged["portfolios"][0]
        value = Decimal(str(portfolio.get(key, 0))) + Decimal(receipt["settled"])
        if not value.is_finite() or value < 0:
            raise ValueError("Stale config cannot reconcile funding reserve")
        from core.funding import json_decimal
        portfolio[key] = json_decimal(value)
        receipts[identity] = receipt
    return merged


def update_json_sync(path, update):
    """Commit a read-modify-write under the same lock as other config writers."""
    with FileLock(os.path.abspath(path) + ".lock"):
        from core.funding_store import recover_projection
        recover_projection(path)
        with open(path, encoding="utf-8") as handle:
            data = json.load(handle)
        result = update(data)
        _atomic_save_json(path, data)
        return result


async def update_json(path, update):
    """Async locked read-modify-write; update must mutate data in place or raise."""
    return await asyncio.to_thread(update_json_sync, path, update)


def safe_save_json_sync(path: str, data: Dict[str, Any]) -> None:
    if isinstance(data, dict) and "portfolios" in data:
        with FileLock(os.path.abspath(path) + ".lock"):
            from core.funding_store import recover_projection
            recover_projection(path)
            if os.path.exists(path):
                with open(path, encoding="utf-8") as handle:
                    latest = json.load(handle)
                if latest.get("funding_reserve_receipts") or "funding_reserve_totals" in latest or latest.get("siphoning_credits") or latest.get("paper_safe_credits") or latest.get("emergency_margin_receipts"):
                    data = merge_funding_receipts(data, latest)
            _atomic_save_json(path, data)
    else:
        _atomic_save_json(path, data)


def _atomic_save_json(path: str, data: Dict[str, Any], *, default=None) -> None:
    """Синхронная версия атомарной записи JSON."""
    dir_name = os.path.dirname(os.path.abspath(path))
    if dir_name:
        os.makedirs(dir_name, exist_ok=True)

    fd, temp_path = tempfile.mkstemp(dir=dir_name or ".", prefix=".tmp_state_", suffix=".json")
    try:
        with os.fdopen(fd, 'w', encoding='utf-8') as f:
            json.dump(data, f, indent=2, default=default)

        max_retries = 5
        for i in range(max_retries):
            try:
                # os.replace атомарен на большинстве систем
                os.replace(temp_path, path)
                break
            except PermissionError:
                if i == max_retries - 1:
                    raise
                time.sleep(0.05 * (i + 1))
    finally:
        if os.path.exists(temp_path):
            try:
                os.remove(temp_path)
            except OSError:
                pass
