"""Atomic scene auto-updater with pre-publish verify_lst.py verification gate."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import threading
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from pipeline.config import (
    LATEST_POINTER_PATH,
    PROJECT_ROOT,
    PUNE_BOUNDARY_PATH,
    SCENES_DIR,
    UPDATE_STATUS_PATH,
    ensure_directories,
)
from pipeline.scene_pipeline import evaluate_and_process_scene, query_candidate_scenes

IST_OFFSET = timezone(timedelta(hours=5, minutes=30))
_UPDATE_LOCK = threading.Lock()


def _now_pair() -> tuple[str, str]:
    now_utc = datetime.now(timezone.utc)
    now_ist = now_utc.astimezone(IST_OFFSET)
    return now_utc.isoformat(), now_ist.strftime("%Y-%m-%d %H:%M:%S IST")


def _atomic_write_json(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = path.with_suffix(path.suffix + ".tmp")
    tmp_path.write_text(json.dumps(payload, indent=2), encoding="utf-8")
    os.replace(tmp_path, path)


def get_update_status() -> dict[str, Any]:
    if UPDATE_STATUS_PATH.exists():
        return json.loads(UPDATE_STATUS_PATH.read_text(encoding="utf-8"))
    return {
        "last_checked_utc": None,
        "last_checked_ist": None,
        "last_result": "never_checked",
        "update_failed": False,
        "update_error": None,
        "active_scene_id": None,
    }


def get_latest_pointer() -> dict[str, Any] | None:
    if LATEST_POINTER_PATH.exists():
        return json.loads(LATEST_POINTER_PATH.read_text(encoding="utf-8"))
    return None


def _run_independent_verification(staging_dir: Path) -> tuple[bool, str]:
    verify_script = PROJECT_ROOT / "verify_lst.py"
    proc = subprocess.run(
        [
            sys.executable,
            str(verify_script),
            "--scene-dir",
            str(staging_dir),
            "--boundary",
            str(PUNE_BOUNDARY_PATH),
        ],
        capture_output=True,
        text=True,
        cwd=str(PROJECT_ROOT),
        timeout=300,
    )
    output = (proc.stdout or "") + ("\n" + proc.stderr if proc.stderr else "")
    report_path = staging_dir / "verification_report.json"
    if proc.returncode == 0 and report_path.exists():
        report = json.loads(report_path.read_text(encoding="utf-8"))
        if report.get("verdict") == "MATCHES SOURCE":
            return True, output.strip()
    return False, output.strip()


def check_and_update(force_reprocess: bool = False) -> dict[str, Any]:
    """Check STAC for a newer usable Landsat 8/9 scene, verify it, and atomically publish."""
    with _UPDATE_LOCK:
        ensure_directories()
        checked_utc, checked_ist = _now_pair()
        prev_status = get_update_status()
        latest = get_latest_pointer()
        current_latest_id = latest.get("scene_id") if latest else None

        try:
            candidates = query_candidate_scenes(limit=15)
            if not candidates:
                raise RuntimeError("No Landsat 8/9 C2 L2 scenes (<20% cloud) returned by STAC.")

            for item in candidates:
                if (
                    not force_reprocess
                    and current_latest_id == item.id
                    and (SCENES_DIR / item.id / "verification_report.json").exists()
                ):
                    status_payload = {
                        **prev_status,
                        "last_checked_utc": checked_utc,
                        "last_checked_ist": checked_ist,
                        "last_result": "up_to_date",
                        "update_failed": False,
                        "update_error": None,
                        "active_scene_id": current_latest_id,
                    }
                    _atomic_write_json(UPDATE_STATUS_PATH, status_payload)
                    return {
                        "status": "up_to_date",
                        "scene_id": current_latest_id,
                        "update_status": status_payload,
                    }

                # Process into isolated staging directory first
                staging_dir = SCENES_DIR / f".staging_{item.id}"
                if staging_dir.exists():
                    shutil.rmtree(staging_dir)

                meta = evaluate_and_process_scene(item, staging_dir)
                if meta is None:
                    if staging_dir.exists():
                        shutil.rmtree(staging_dir)
                    continue

                # Automatic independent verification before publishing
                passed, verify_output = _run_independent_verification(staging_dir)
                if not passed:
                    shutil.rmtree(staging_dir, ignore_errors=True)
                    err_msg = f"Verification MISMATCH or error for {item.id}:\n{verify_output}"
                    status_payload = {
                        **prev_status,
                        "last_checked_utc": checked_utc,
                        "last_checked_ist": checked_ist,
                        "last_result": "verification_failed",
                        "update_failed": True,
                        "update_error": err_msg,
                        "active_scene_id": current_latest_id,
                    }
                    _atomic_write_json(UPDATE_STATUS_PATH, status_payload)
                    return {
                        "status": "update_failed",
                        "scene_id": current_latest_id,
                        "error": err_msg,
                        "update_status": status_payload,
                    }

                # Atomic publish: move staged dir into data/scenes/<scene_id> and keep older scenes
                final_dir = SCENES_DIR / item.id
                if final_dir.exists():
                    backup_dir = SCENES_DIR / f".backup_{item.id}"
                    if backup_dir.exists():
                        shutil.rmtree(backup_dir)
                    os.replace(final_dir, backup_dir)
                    try:
                        os.replace(staging_dir, final_dir)
                        shutil.rmtree(backup_dir, ignore_errors=True)
                    except Exception:
                        os.replace(backup_dir, final_dir)
                        raise
                else:
                    os.replace(staging_dir, final_dir)

                # Copy verification report to repo root for latest scene
                shutil.copy2(
                    final_dir / "verification_report.json",
                    PROJECT_ROOT / "verification_report.json",
                )

                latest_payload = {
                    "scene_id": meta["scene_id"],
                    "platform": meta["platform"],
                    "acquisition_datetime_utc": meta["acquisition_datetime_utc"],
                    "acquisition_datetime_ist": meta["acquisition_datetime_ist"],
                    "published_at_utc": checked_utc,
                    "sha256": meta["sha256"],
                }
                _atomic_write_json(LATEST_POINTER_PATH, latest_payload)

                status_payload = {
                    "last_checked_utc": checked_utc,
                    "last_checked_ist": checked_ist,
                    "last_updated_utc": checked_utc,
                    "last_updated_ist": checked_ist,
                    "last_result": "updated",
                    "update_failed": False,
                    "update_error": None,
                    "active_scene_id": meta["scene_id"],
                }
                _atomic_write_json(UPDATE_STATUS_PATH, status_payload)
                return {
                    "status": "updated",
                    "scene_id": meta["scene_id"],
                    "verification_output": verify_output,
                    "update_status": status_payload,
                }

            raise RuntimeError("No candidate Landsat 8/9 scenes met >=80% unmasked PMC pixel coverage.")

        except Exception as exc:
            err_msg = str(exc)
            status_payload = {
                **prev_status,
                "last_checked_utc": checked_utc,
                "last_checked_ist": checked_ist,
                "last_result": "update_failed",
                "update_failed": True,
                "update_error": err_msg,
                "active_scene_id": current_latest_id,
            }
            _atomic_write_json(UPDATE_STATUS_PATH, status_payload)
            return {
                "status": "update_failed",
                "scene_id": current_latest_id,
                "error": err_msg,
                "update_status": status_payload,
            }


def backfill_scene(scene_id: str) -> dict[str, Any]:
    """Process and verify a specific historical scene without altering latest.json."""
    import planetary_computer
    import pystac_client
    from pystac_client.stac_api_io import StacApiIO
    from urllib3 import Retry
    from pipeline.config import STAC_COLLECTION, STAC_URL

    ensure_directories()
    stac_io = StacApiIO(
        max_retries=Retry(total=4, backoff_factor=1.5, status_forcelist=[429, 500, 502, 503, 504])
    )
    catalog = pystac_client.Client.open(
        STAC_URL, modifier=planetary_computer.sign_inplace, stac_io=stac_io
    )
    item = catalog.get_collection(STAC_COLLECTION).get_item(scene_id)
    staging_dir = SCENES_DIR / f".staging_{scene_id}"
    if staging_dir.exists():
        shutil.rmtree(staging_dir)

    meta = evaluate_and_process_scene(item, staging_dir)
    if meta is None:
        shutil.rmtree(staging_dir, ignore_errors=True)
        return {"status": "rejected", "scene_id": scene_id}

    passed, verify_output = _run_independent_verification(staging_dir)
    if not passed:
        shutil.rmtree(staging_dir, ignore_errors=True)
        return {"status": "verification_failed", "scene_id": scene_id, "output": verify_output}

    final_dir = SCENES_DIR / scene_id
    if final_dir.exists():
        shutil.rmtree(final_dir)
    os.replace(staging_dir, final_dir)
    return {"status": "archived", "scene_id": scene_id, "verification_output": verify_output}


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser(description="Run HeatEquity scene check & update.")
    parser.add_argument("--force", action="store_true")
    parser.add_argument("--backfill", type=str, default=None, help="Archive & verify an older scene ID without changing latest.")
    args = parser.parse_args()
    if args.backfill:
        res = backfill_scene(args.backfill)
    else:
        res = check_and_update(force_reprocess=args.force)
    print(json.dumps(res, indent=2))
