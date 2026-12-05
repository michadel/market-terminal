"""Host telemetry, worker health probing, and aggregated backend diagnostics for QuantGlass Gateway."""

from __future__ import annotations

import asyncio
import ctypes
from datetime import datetime, timezone
import os
import platform
import time
from typing import Any

import httpx


def read_host_memory_mb() -> dict[str, float] | None:
    """Read host physical RAM usage in MiB without requiring external dependencies on Windows."""
    try:
        if os.name == "nt":
            class _MemoryStatusEx(ctypes.Structure):
                _fields_ = [
                    ("dwLength", ctypes.c_ulong),
                    ("dwMemoryLoad", ctypes.c_ulong),
                    ("ullTotalPhys", ctypes.c_ulonglong),
                    ("ullAvailPhys", ctypes.c_ulonglong),
                    ("ullTotalPageFile", ctypes.c_ulonglong),
                    ("ullAvailPageFile", ctypes.c_ulonglong),
                    ("ullTotalVirtual", ctypes.c_ulonglong),
                    ("ullAvailVirtual", ctypes.c_ulonglong),
                    ("sullAvailExtendedVirtual", ctypes.c_ulonglong),
                ]

            stat = _MemoryStatusEx()
            stat.dwLength = ctypes.sizeof(_MemoryStatusEx)
            if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(stat)):
                mib = float(1024 * 1024)
                total_mb = round(float(stat.ullTotalPhys) / mib, 1)
                free_mb = round(float(stat.ullAvailPhys) / mib, 1)
                used_mb = round(max(0.0, total_mb - free_mb), 1)
                used_pct = round((used_mb / total_mb) * 100.0, 1) if total_mb > 0 else 0.0
                return {
                    "total_mb": total_mb,
                    "used_mb": used_mb,
                    "free_mb": free_mb,
                    "used_pct": used_pct,
                }
        else:
            import psutil  # type: ignore[import-not-found]

            vm = psutil.virtual_memory()
            mib = float(1024 * 1024)
            return {
                "total_mb": round(float(vm.total) / mib, 1),
                "used_mb": round(float(vm.used) / mib, 1),
                "free_mb": round(float(vm.available) / mib, 1),
                "used_pct": round(float(vm.percent), 1),
            }
    except Exception:
        return None
    return None


def default_vram_status() -> dict[str, Any]:
    """Return fallback VRAM payload when VramArbiter is not initialized."""
    return {
        "max_vram_mb": 5200.0,
        "safety_margin_mb": 400.0,
        "probe": {
            "total_mb": 6144.0,
            "used_mb": 0.0,
            "free_mb": 6144.0,
            "source": "unavailable",
        },
        "resident_models": [],
        "resident_vram_mb": 0.0,
        "lease_locked": False,
        "max_concurrent_gpu_leases": 0,
        "recent_evictions": [],
    }


async def probe_worker_health(
    http_client: httpx.AsyncClient | None,
    worker_group: str,
    worker_url: str,
    models: list[dict[str, Any]],
) -> dict[str, Any]:
    """Probe an isolated UMAC worker microservice /health endpoint with strict 1.5s timeout."""
    base_url = worker_url.rstrip("/")
    health_url = f"{base_url}/health"
    if http_client is None:
        return {
            "worker_group": worker_group,
            "worker_url": base_url,
            "online": False,
            "status": "offline",
            "ping_ms": None,
            "mode": None,
            "device_available": None,
            "vram_allocated_mb": 0.0,
            "loaded_models": [],
            "version": None,
            "error": "http_client unavailable",
            "models": models,
        }

    t0 = time.perf_counter()
    try:
        resp = await http_client.get(health_url, timeout=httpx.Timeout(1.5))
        ping_ms = round((time.perf_counter() - t0) * 1000.0, 1)
        if resp.status_code != 200:
            return {
                "worker_group": worker_group,
                "worker_url": base_url,
                "online": False,
                "status": "error",
                "ping_ms": ping_ms,
                "mode": None,
                "device_available": None,
                "vram_allocated_mb": 0.0,
                "loaded_models": [],
                "version": None,
                "error": f"HTTP {resp.status_code}",
                "models": models,
            }
        body = resp.json()
        return {
            "worker_group": worker_group,
            "worker_url": base_url,
            "online": True,
            "status": str(body.get("status", "ok")),
            "ping_ms": ping_ms,
            "mode": body.get("mode", "unknown"),
            "device_available": body.get("device_available", "cpu"),
            "vram_allocated_mb": round(float(body.get("vram_allocated_mb", 0.0)), 2),
            "loaded_models": list(body.get("loaded_models", [])),
            "version": body.get("version", ""),
            "error": None,
            "models": models,
        }
    except httpx.ConnectError:
        ping_ms = round((time.perf_counter() - t0) * 1000.0, 1)
        return {
            "worker_group": worker_group,
            "worker_url": base_url,
            "online": False,
            "status": "offline",
            "ping_ms": ping_ms,
            "mode": None,
            "device_available": None,
            "vram_allocated_mb": 0.0,
            "loaded_models": [],
            "version": None,
            "error": "連線遭拒 (服務未啟動)",
            "models": models,
        }
    except httpx.TimeoutException:
        ping_ms = round((time.perf_counter() - t0) * 1000.0, 1)
        return {
            "worker_group": worker_group,
            "worker_url": base_url,
            "online": False,
            "status": "timeout",
            "ping_ms": ping_ms,
            "mode": None,
            "device_available": None,
            "vram_allocated_mb": 0.0,
            "loaded_models": [],
            "version": None,
            "error": "健康檢查逾時 (>1.5s)",
            "models": models,
        }
    except Exception as exc:
        ping_ms = round((time.perf_counter() - t0) * 1000.0, 1)
        return {
            "worker_group": worker_group,
            "worker_url": base_url,
            "online": False,
            "status": "error",
            "ping_ms": ping_ms,
            "mode": None,
            "device_available": None,
            "vram_allocated_mb": 0.0,
            "loaded_models": [],
            "version": None,
            "error": str(exc)[:160],
            "models": models,
        }


async def collect_backend_status(
    *,
    db: Any,
    registry: Any,
    arbiter: Any | None,
    http_client: httpx.AsyncClient | None,
    registry_manager: Any | None,
    started_at: datetime | None,
) -> dict[str, Any]:
    """Aggregate gateway runtime, worker health, VRAM status, DuckDB storage, and audit diagnostics."""
    grouped_workers: dict[tuple[str, str], list[dict[str, Any]]] = {}
    for m in registry.models:
        key = (m.worker_group, m.worker_url.rstrip("/"))
        grouped_workers.setdefault(key, []).append(
            {
                "model_id": m.model_id,
                "tier": m.tier,
                "role": m.role,
                "device_preference": m.device_preference,
                "estimated_vram_mb": m.estimated_vram_mb,
            }
        )

    probe_tasks = [
        probe_worker_health(http_client, grp, url, models)
        for (grp, url), models in grouped_workers.items()
    ]

    workers_task = asyncio.gather(*probe_tasks) if probe_tasks else asyncio.sleep(0, result=[])
    storage_task = asyncio.to_thread(db.get_storage_diagnostics)
    cached_task = asyncio.to_thread(db.count_ohlcv_summary)
    forecasts_task = asyncio.to_thread(db.query_recent_forecasts, 20)
    audit_task = (
        asyncio.to_thread(registry_manager.query_audit, 15)
        if registry_manager is not None
        else asyncio.sleep(0, result=[])
    )
    host_mem_task = asyncio.to_thread(read_host_memory_mb)

    workers, storage, cached_series, recent_forecasts, recent_audit, host_memory = await asyncio.gather(
        workers_task,
        storage_task,
        cached_task,
        forecasts_task,
        audit_task,
        host_mem_task,
    )

    vram_status = arbiter.status() if arbiter is not None else default_vram_status()
    now = datetime.now(timezone.utc)
    resolved_started_at = started_at or now
    uptime_sec = max(0.0, round((now - resolved_started_at).total_seconds(), 1))

    workers_online = sum(1 for w in workers if w.get("online"))
    worker_mode = os.getenv("QUANTGLASS_WORKER_MODE", "mock").strip().lower() or "mock"

    return {
        "timestamp": now.isoformat(),
        "gateway": {
            "status": "ok",
            "pid": os.getpid(),
            "python_version": platform.python_version(),
            "worker_mode": worker_mode,
            "started_at": resolved_started_at.isoformat(),
            "uptime_sec": uptime_sec,
            "host_memory": host_memory,
        },
        "summary": {
            "workers_online": workers_online,
            "workers_total": len(workers),
            "models_registered": len(registry.models),
            "gpu_resident_count": len(vram_status.get("resident_models", [])),
            "active_gpu_lease": bool(vram_status.get("lease_locked", False)),
        },
        "vram": vram_status,
        "workers": workers,
        "database": {
            "ready": True,
            "db_path": storage["db_path"],
            "file_size_mb": storage["file_size_mb"],
            "table_counts": storage["table_counts"],
            "cached_series": cached_series,
        },
        "recent_forecasts": recent_forecasts,
        "recent_audit": recent_audit,
    }
