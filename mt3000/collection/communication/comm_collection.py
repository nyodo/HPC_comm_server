"""MT3000 通信采集任务（提交/状态/归档/下载）。

目标：把超算上 INTERCEPT_LOG_PATH 目录在任务完成后打包拉回后端永久保存，并在数据库中维护任务列表。
"""

from __future__ import annotations

import hashlib
import json
import os
import posixpath
import re
import shlex
import tarfile
import uuid
import csv
import io
from datetime import datetime

from flask import Blueprint, jsonify, request, send_file
from sqlalchemy.exc import OperationalError

from api.mt3000_connect import Mt3000Client
from models import Mt3000CommCollection, db
from mt3000.config_loader import get_mt3000_client_config, get_remote_paths_config
from mt3000.collection.communication.slurm_script_builder import (
    ALLOWED_MPI_LIBS,
    build_tianjin_comm_collection_script,
    normalize_tianjin_comm_collection_config,
)


comm_collection_bp = Blueprint("mt3000_comm_collection", __name__)


_STATUS_MAP = {
    "PENDING": "submitted",
    "CONFIGURING": "submitted",
    "RUNNING": "running",
    "COMPLETED": "completed",
    "FAILED": "failed",
    "CANCELLED": "failed",
    "TIMEOUT": "failed",
    "OUT_OF_MEMORY": "failed",
}

_COMM_TYPE_NAME = {
    0: "MPI_Bcast",
    1: "MPI_Allreduce",
    2: "MPI_Alltoall",
    3: "MPI_Reduce",
    4: "MPI_Allgather",
    5: "MPI_Scatter",
    6: "MPI_Gather",
    7: "MPI_Barrier",
    50: "MPI_Sendrecv",
    51: "MPI_Send",
    52: "MPI_Recv",
    53: "MPI_Isendrecv",
    54: "MPI_Isend",
    55: "MPI_Irecv",
    56: "MPI_Probe",
    57: "MPI_Iprobe",
    100: "MPI_Wait",
    101: "MPI_Waitall",
    102: "MPI_Waitsome",
    103: "MPI_Waitany",
    104: "MPI_Test",
    105: "MPI_Testall",
    106: "MPI_Testsome",
    107: "MPI_Testany",
    150: "MPI_Ibcast",
    151: "MPI_Iallreduce",
    152: "MPI_Ialltoall",
    153: "MPI_Ireduce",
    154: "MPI_Iallgather",
    155: "MPI_Iscatter",
    156: "MPI_Igather",
    157: "MPI_Ibarrier",
}


def _now() -> datetime:
    return datetime.now()


def _archive_root() -> str:
    root = os.path.join(os.getcwd(), "archives", "mt3000", "comm_collection")
    os.makedirs(root, exist_ok=True)
    return root


def _collection_archive_dir(collection_id: str) -> str:
    path = os.path.join(_archive_root(), collection_id)
    os.makedirs(path, exist_ok=True)
    return path


def _timeline_cache_path(collection_id: str, max_points: int) -> str:
    cache_dir = os.path.join(_collection_archive_dir(collection_id), "timeline_cache")
    os.makedirs(cache_dir, exist_ok=True)
    return os.path.join(cache_dir, f"timeline_{max_points}.json")


def _sha256_file(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def _parse_outline_max_rank_time_s_from_text(text: str):
    """返回 (max_s, rank_of_max)；若解析失败返回 (None, None)。"""

    max_v = None
    max_rank = None

    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        parts = [p.strip() for p in line.split(",")]
        if len(parts) < 3:
            continue

        # 元信息行：node_num,16 这种，首列不是数字
        if not re.fullmatch(r"-?\d+", parts[0] or ""):
            continue

        try:
            rank = int(parts[0])
        except Exception:
            continue

        try:
            last = float(parts[-1])
        except Exception:
            continue

        if max_v is None or last > max_v:
            max_v = last
            max_rank = rank

    return max_v, max_rank


def _parse_outline_from_tar(archive_path: str):
    try:
        with tarfile.open(archive_path, "r:gz") as tf:
            outline_member = None
            for m in tf.getmembers():
                if m.isfile() and m.name.lower().endswith("outline.csv"):
                    outline_member = m
                    break
            if not outline_member:
                return None, None
            f = tf.extractfile(outline_member)
            if not f:
                return None, None
            content = f.read().decode("utf-8", errors="ignore")
            return _parse_outline_max_rank_time_s_from_text(content)
    except Exception:
        return None, None


def _fmt_dt(dt: datetime | None):
    return dt.strftime("%Y-%m-%d %H:%M:%S") if dt else None


def _to_int(v, default=0):
    try:
        return int(float(str(v).strip()))
    except Exception:
        return default


def _to_float(v, default=0.0):
    try:
        return float(str(v).strip())
    except Exception:
        return default


def _safe_json_loads(text: str | None):
    if not text:
        return None
    try:
        return json.loads(text)
    except Exception:
        return None


def _extract_rank_from_name(name: str):
    # 兼容 .../log-0.csv
    base = os.path.basename(name)
    m = re.match(r"log-(\d+)\.csv$", base, flags=re.IGNORECASE)
    if not m:
        return None
    return int(m.group(1))


def _sample_rank_events(events: list[dict], limit: int):
    total = len(events)
    if limit <= 0 or total <= limit:
        return list(events)

    if limit == 1:
        return [events[0]]

    step = (total - 1) / (limit - 1)
    sampled = []
    used = set()
    for idx in range(limit):
        pos = int(round(idx * step))
        pos = min(max(pos, 0), total - 1)
        if pos in used:
            continue
        used.add(pos)
        sampled.append(events[pos])

    if len(sampled) < limit:
        for pos, item in enumerate(events):
            if pos in used:
                continue
            sampled.append(item)
            if len(sampled) >= limit:
                break

    return sampled


def _sample_timeline_events_by_rank(events: list[dict], max_points: int):
    total = len(events)
    if total <= max_points:
        return sorted(events, key=lambda item: (item["start_s"], item["rank"], item.get("comm_id", -1)))

    grouped = {}
    for event in events:
        grouped.setdefault(event["rank"], []).append(event)

    for rank_events in grouped.values():
        rank_events.sort(key=lambda item: (item["start_s"], item.get("comm_id", -1)))

    quotas = {}
    remainders = []
    allocated = 0
    for rank, rank_events in grouped.items():
        raw_quota = len(rank_events) * max_points / total
        quota = int(raw_quota)
        if quota <= 0:
            quota = 1
        quota = min(quota, len(rank_events))
        quotas[rank] = quota
        allocated += quota
        remainders.append((raw_quota - int(raw_quota), rank))

    if allocated > max_points:
        adjustable = sorted(
            [(quotas[rank] - 1, rank) for rank in quotas if quotas[rank] > 1],
            reverse=True,
        )
        overflow = allocated - max_points
        idx = 0
        while overflow > 0 and adjustable:
            room, rank = adjustable[idx % len(adjustable)]
            if quotas[rank] > 1:
                quotas[rank] -= 1
                overflow -= 1
            idx += 1
            adjustable = [(quotas[r] - 1, r) for _, r in adjustable if quotas[r] > 1]
            adjustable.sort(reverse=True)
    elif allocated < max_points:
        spare = max_points - allocated
        for _, rank in sorted(remainders, reverse=True):
            if spare <= 0:
                break
            capacity = len(grouped[rank]) - quotas[rank]
            if capacity <= 0:
                continue
            extra = min(capacity, spare)
            quotas[rank] += extra
            spare -= extra

    sampled = []
    for rank, rank_events in grouped.items():
        sampled.extend(_sample_rank_events(rank_events, quotas[rank]))

    sampled.sort(key=lambda item: (item["start_s"], item["rank"], item.get("comm_id", -1)))
    if len(sampled) > max_points:
        sampled = sampled[:max_points]
    return sampled


def _parse_timeline_from_tar(archive_path: str, max_points: int = 50000):
    if max_points <= 0:
        max_points = 50000

    events = []
    rank_set = set()
    t_min = None
    t_max = None

    with tarfile.open(archive_path, "r:gz") as tf:
        members = [m for m in tf.getmembers() if m.isfile() and re.search(r"(^|/)log-\d+\.csv$", m.name, re.IGNORECASE)]

        for m in members:
            rank_from_name = _extract_rank_from_name(m.name)
            f = tf.extractfile(m)
            if not f:
                continue
            raw = f.read().decode("utf-8-sig", errors="ignore")
            reader = csv.DictReader(io.StringIO(raw))
            for row in reader:
                rank = _to_int(row.get("rank"), rank_from_name if rank_from_name is not None else -1)
                comm_type = _to_int(row.get("comm_type"), -1)
                start_s = _to_float(row.get("time_stamp"), 0.0)
                comm_us = _to_float(row.get("comm_time(us)"), 0.0)
                if start_s <= 0 and comm_us <= 0:
                    continue

                end_s = start_s + (comm_us / 1e6)
                if t_min is None or start_s < t_min:
                    t_min = start_s
                if t_max is None or end_s > t_max:
                    t_max = end_s

                rank_set.add(rank)
                events.append({
                    "rank": rank,
                    "start_s": start_s,
                    "end_s": end_s,
                    "comm_time_us": comm_us,
                    "comm_type": comm_type,
                    "comm_type_name": _COMM_TYPE_NAME.get(comm_type, f"TYPE_{comm_type}"),
                    "sendsize": _to_int(row.get("sendsize"), 0),
                    "sendcount": _to_int(row.get("sendcount"), 0),
                    "recvsize": _to_int(row.get("recvsize"), 0),
                    "recvcount": _to_int(row.get("recvcount"), 0),
                    "src": _to_int(row.get("src"), -1),
                    "dst": _to_int(row.get("dst"), -1),
                    "comm_id": _to_int(row.get("comm_id"), -1),
                    "comm_size": _to_int(row.get("comm_size"), -1),
                    "root": _to_int(row.get("root"), -1),
                })

    time_offset_s = t_min or 0.0
    for event in events:
        event["start_s"] = max(0.0, event["start_s"] - time_offset_s)
        event["end_s"] = max(event["start_s"], event["end_s"] - time_offset_s)

    total = len(events)
    sampled = _sample_timeline_events_by_rank(events, max_points)

    rank_event_counts = [
        {
            "rank": rank,
            "count": sum(1 for item in events if item["rank"] == rank),
        }
        for rank in sorted(rank_set)
    ]

    return {
        "ranks": sorted(rank_set),
        "time_min_s": 0.0 if t_min is not None else None,
        "time_max_s": (t_max - time_offset_s) if t_max is not None else None,
        "time_offset_s": time_offset_s,
        "total_events": total,
        "returned_events": len(sampled),
        "rank_event_counts": rank_event_counts,
        "events": sampled,
    }


def _load_timeline_cache(collection_id: str, max_points: int):
    path = _timeline_cache_path(collection_id, max_points)
    if not os.path.exists(path):
        return None
    try:
        with open(path, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return None


def _save_timeline_cache(collection_id: str, max_points: int, timeline: dict):
    path = _timeline_cache_path(collection_id, max_points)
    try:
        with open(path, "w", encoding="utf-8") as f:
            json.dump(timeline, f, ensure_ascii=False)
    except Exception:
        pass


def _to_item(row: Mt3000CommCollection, include_scripts: bool = False):
    data = {
        "collection_id": row.collection_id,
        "user_id": row.user_id,
        "name": row.name,
        "status": row.status,
        "error_message": row.error_message,
        "script_mode": row.script_mode,
        "partition": row.partition,
        "node_num": row.node_num,
        "proc_num": row.proc_num,
        "ntasks_per_node": row.ntasks_per_node,
        "work_home": row.work_home,
        "app_home": row.app_home,
        "app_bin": row.app_bin,
        "input_file": row.input_file,
        "mpi_lib": row.mpi_lib,
        "threshold": row.threshold,
        "profile_source_path": row.profile_source_path,
        "profile_lib_path": row.profile_lib_path,
        "stdout_path": row.stdout_path,
        "stderr_path": row.stderr_path,
        "slurm_job_id": row.slurm_job_id,
        "remote_work_dir": row.remote_work_dir,
        "remote_stdout_path": row.remote_stdout_path,
        "remote_stderr_path": row.remote_stderr_path,
        "remote_intercept_log_path": row.remote_intercept_log_path,
        "archive_name": row.archive_name,
        "local_archive_path": row.local_archive_path,
        "archive_size_bytes": row.archive_size_bytes,
        "archive_sha256": row.archive_sha256,
        "max_of_rank_max_comm_time_s": row.max_of_rank_max_comm_time_s,
        "rank_of_max": row.rank_of_max,
        "validation_report": _safe_json_loads(row.validation_report_json),
        "created_at": _fmt_dt(row.created_time),
        "start_at": _fmt_dt(row.start_time),
        "end_at": _fmt_dt(row.end_time),
    }

    if include_scripts:
        data["generated_script"] = row.generated_script
        data["final_script"] = row.final_script
        data["config"] = _safe_json_loads(row.config_json)

    return data


def _resolve_profile_lib_path(cfg: dict) -> str:
    if cfg.get("ld_preload_mode") == "manual":
        return str(cfg.get("ld_preload_value") or "").strip()
    profile_lib_dir = str(cfg.get("profile_lib_dir") or "").strip()
    mpi_lib = str(cfg.get("mpi_lib") or "").strip()
    if not profile_lib_dir or not mpi_lib:
        return ""
    return posixpath.join(profile_lib_dir, f"libprofile_{mpi_lib}.so")


def _resolve_input_file_path(cfg: dict) -> str:
    input_file = str(cfg.get("input_file") or "").strip()
    if not input_file:
        return ""
    if posixpath.isabs(input_file):
        return input_file
    work_home = str(cfg.get("work_home") or "").strip()
    return posixpath.join(work_home, input_file) if work_home else input_file


def _structured_config_json(cfg: dict) -> str:
    payload = dict(cfg)
    payload.pop("generated_script", None)
    payload.pop("final_script", None)
    payload.pop("ignore_precheck_failure", None)
    return json.dumps(payload, ensure_ascii=False)


def _static_validate_tianjin_config(cfg: dict):
    errors = []
    warnings = []

    required_fields = {
        "name": "作业名称",
        "partition": "分区",
        "work_home": "work_home",
        "app_home": "app_home",
        "app_bin": "app_bin",
        "input_file": "input_file",
        "profile_source_path": "profile_source_path",
        "profile_lib_dir": "profile_lib_dir",
        "intercept_log_base": "intercept_log_base",
        "stdout_path": "stdout_path",
        "stderr_path": "stderr_path",
        "srun_mpi_type": "srun_mpi_type",
    }

    for field, label in required_fields.items():
        if not str(cfg.get(field) or "").strip():
            errors.append(f"{label} 不能为空")

    if int(cfg.get("nodes") or 0) <= 0:
        errors.append("nodes 必须是正整数")
    if int(cfg.get("ntasks") or 0) <= 0:
        errors.append("ntasks 必须是正整数")
    if int(cfg.get("ntasks_per_node") or 0) <= 0:
        errors.append("ntasks_per_node 必须是正整数")

    mpi_lib = str(cfg.get("mpi_lib") or "").strip().lower()
    if mpi_lib not in ALLOWED_MPI_LIBS:
        errors.append("mpi_lib 仅支持 mpich 或 ompi")

    launcher = str(cfg.get("launcher") or "").strip().lower()
    if launcher != "srun":
        errors.append("launcher 当前仅支持 srun")

    expected_ntasks = int(cfg.get("nodes") or 0) * int(cfg.get("ntasks_per_node") or 0)
    if expected_ntasks > 0 and int(cfg.get("ntasks") or 0) != expected_ntasks:
        warnings.append("ntasks 与 nodes * ntasks_per_node 不一致")

    if not str(_resolve_profile_lib_path(cfg)).strip():
        errors.append("无法解析 LD_PRELOAD 指向的 profile 库路径")

    script_mode = str(cfg.get("script_mode") or "template").strip().lower()
    if script_mode == "override" and not str(cfg.get("final_script") or "").strip():
        errors.append("override 模式下 final_script 不能为空")

    for field in ("stdout_path", "stderr_path", "work_home", "app_home", "app_bin", "profile_source_path", "intercept_log_base"):
        value = str(cfg.get(field) or "").strip()
        if value and not value.startswith("/"):
            errors.append(f"{field} 需要使用绝对路径")

    return errors, warnings


def _run_remote_precheck(cfg: dict):
    report = {"ran": False, "checks": [], "errors": [], "warnings": []}

    def add_check(name: str, ok: bool, message: str):
        report["checks"].append({"name": name, "ok": ok, "message": message})
        if not ok:
            report["errors"].append(message)

    input_path = _resolve_input_file_path(cfg)

    checks = [
        ("work_home", f"test -d {shlex.quote(cfg['work_home'])}", f"远端目录存在: {cfg['work_home']}", f"远端目录不存在: {cfg['work_home']}"),
        ("app_home", f"test -d {shlex.quote(cfg['app_home'])}", f"应用目录存在: {cfg['app_home']}", f"应用目录不存在: {cfg['app_home']}"),
        ("app_bin", f"test -f {shlex.quote(cfg['app_bin'])}", f"应用程序存在: {cfg['app_bin']}", f"应用程序不存在: {cfg['app_bin']}"),
        ("input_file", f"test -f {shlex.quote(input_path)}", f"输入文件存在: {input_path}", f"输入文件不存在: {input_path}"),
        ("profile_source_path", f"test -f {shlex.quote(cfg['profile_source_path'])}", f"profile.c 存在: {cfg['profile_source_path']}", f"profile.c 不存在: {cfg['profile_source_path']}"),
        ("profile_lib", f"test -f {shlex.quote(_resolve_profile_lib_path(cfg))}", f"profile 库存在: {_resolve_profile_lib_path(cfg)}", f"profile 库不存在: {_resolve_profile_lib_path(cfg)}"),
        ("srun", "command -v srun >/dev/null 2>&1", "srun 可用", "srun 不可用"),
        ("module", "bash -lc 'type module >/dev/null 2>&1'", "module 命令可用", "module 命令不可用"),
    ]

    client = _get_client()
    try:
        report["ran"] = True
        for name, command, success_message, failure_message in checks:
            out, err = client.run_command(f"{command} && echo __OK__ || echo __FAIL__", timeout=15)
            text = f"{out or ''}\n{err or ''}"
            ok = "__OK__" in text and "__FAIL__" not in text
            add_check(name, ok, success_message if ok else failure_message)
    except Exception as exc:
        report["errors"].append(f"远端预检查执行失败: {exc}")
    finally:
        client.close()

    return report


def _build_tianjin_validation(cfg: dict, run_remote: bool):
    static_errors, static_warnings = _static_validate_tianjin_config(cfg)
    generated_script = ""
    if not static_errors:
        try:
            generated_script = build_tianjin_comm_collection_script(cfg)
        except Exception as exc:
            static_errors.append(f"脚本生成失败: {exc}")

    final_script = str(cfg.get("final_script") or "") if cfg.get("script_mode") == "override" else generated_script
    if not final_script.strip():
        static_errors.append("最终脚本为空")

    remote_report = {"ran": False, "checks": [], "errors": [], "warnings": []}
    if run_remote and not static_errors:
        remote_report = _run_remote_precheck(cfg)

    validation_report = {
        "ok": not static_errors and not remote_report["errors"],
        "static": {
            "errors": static_errors,
            "warnings": static_warnings,
        },
        "remote": remote_report,
    }
    return validation_report, generated_script, final_script


def _is_tianjin_request(cfg: dict) -> bool:
    keys = {
        "script_mode",
        "work_home",
        "app_home",
        "app_bin",
        "input_file",
        "mpi_lib",
        "profile_source_path",
        "profile_lib_dir",
        "intercept_log_base",
        "srun_mpi_type",
    }
    return any(key in cfg for key in keys)


def _build_slurm_script(cfg: dict, remote_task_dir: str) -> str:
    def esc(s: str) -> str:
        return str(s).replace("\\", "\\\\").replace('"', '\\"')

    name = str(cfg.get("name") or "comm_collect").strip() or "comm_collect"
    partition = str(cfg.get("partition") or "normal").strip() or "normal"
    nodes = int(cfg.get("nodes") or 1)
    ppn = int(cfg.get("ntasksPerNode") or 1)
    mem = str(cfg.get("mem") or "100G")
    gres = str(cfg.get("gres") or "")


def _create_collection_legacy(cfg: dict):
    name = str(cfg.get("name") or "").strip()
    if not name:
        return jsonify({"status": "error", "message": "name required"}), 400

    collection_id = str(uuid.uuid4())
    node_num = int(cfg.get("nodes") or 1)
    ntasks_per_node = int(cfg.get("ntasksPerNode") or 1)
    proc_num = node_num * ntasks_per_node

    remote_paths = get_remote_paths_config("communication")
    client_cfg = get_mt3000_client_config()
    username = client_cfg.get("username", "")
    work_dir = (remote_paths.get("work_dir") or "/thfs3/home/{username}").format(username=username)
    remote_task_dir = posixpath.join(work_dir, "comm_collections", collection_id)

    row = Mt3000CommCollection(
        collection_id=collection_id,
        user_id=cfg.get("user_id"),
        name=name,
        status="submitted",
        config_json=json.dumps(cfg, ensure_ascii=False),
        node_num=node_num,
        ntasks_per_node=ntasks_per_node,
        proc_num=proc_num,
        partition=str(cfg.get("partition") or "normal"),
        remote_work_dir=remote_task_dir,
        created_time=_now(),
        start_time=_now(),
    )
    db.session.add(row)
    db.session.commit()

    script = _build_slurm_script(cfg, remote_task_dir)

    client = _get_client()
    try:
        client.run_command(f"mkdir -p {shlex.quote(remote_task_dir)}", timeout=10)
        remote_script = posixpath.join(remote_task_dir, "submit.sbatch")
        cmd = (
            f"cat > {shlex.quote(remote_script)} <<'EOF'\n"
            f"{script}"
            f"EOF\n"
            f"cd {shlex.quote(remote_task_dir)} && sbatch {shlex.quote(remote_script)}"
        )
        out, err = client.run_command(cmd, timeout=30)

        m = re.search(r"Submitted\s+batch\s+job\s+(\d+)", out or "")
        if not m:
            row.status = "failed"
            row.error_message = (err or out or "").strip()[:2000]
            db.session.commit()
            return jsonify({"status": "error", "message": "sbatch failed", "detail": row.error_message}), 500

        job_id = m.group(1)
        row.slurm_job_id = job_id
        row.archive_name = f"{name}_{node_num}node_{proc_num}proc_{job_id}"
        row.remote_intercept_log_path = posixpath.join(remote_task_dir, "logs", row.archive_name)
        row.remote_stdout_path = posixpath.join(remote_task_dir, "slurm.logs", f"{job_id}.out")
        row.remote_stderr_path = posixpath.join(remote_task_dir, "slurm.logs", f"{job_id}.err")
        db.session.commit()

        return jsonify({"status": "success", "data": _to_item(row)}), 200
    finally:
        client.close()


def _create_collection_tianjin(raw_cfg: dict):
    cfg = normalize_tianjin_comm_collection_config(raw_cfg)
    validation_report, generated_script, final_script = _build_tianjin_validation(cfg, run_remote=True)
    if validation_report["static"]["errors"]:
        return jsonify({"status": "error", "message": "static validation failed", "data": validation_report}), 400
    if validation_report["remote"]["errors"] and not cfg.get("ignore_precheck_failure"):
        return jsonify({"status": "error", "message": "remote precheck failed", "data": validation_report}), 400

    collection_id = str(uuid.uuid4())
    remote_paths = get_remote_paths_config("communication")
    client_cfg = get_mt3000_client_config()
    username = client_cfg.get("username", "")
    work_dir = (remote_paths.get("work_dir") or "/thfs3/home/{username}").format(username=username)
    remote_task_dir = posixpath.join(work_dir, "comm_collections", collection_id)
    profile_lib_path = _resolve_profile_lib_path(cfg)

    row = Mt3000CommCollection(
        collection_id=collection_id,
        user_id=raw_cfg.get("user_id"),
        name=cfg["name"],
        status="submitted",
        config_json=_structured_config_json(cfg),
        validation_report_json=json.dumps(validation_report, ensure_ascii=False),
        script_mode=cfg["script_mode"],
        generated_script=generated_script,
        final_script=final_script,
        node_num=cfg["nodes"],
        ntasks_per_node=cfg["ntasks_per_node"],
        proc_num=cfg["ntasks"],
        partition=cfg["partition"],
        work_home=cfg["work_home"],
        app_home=cfg["app_home"],
        app_bin=cfg["app_bin"],
        input_file=cfg["input_file"],
        mpi_lib=cfg["mpi_lib"],
        threshold=cfg["threshold"],
        profile_source_path=cfg["profile_source_path"],
        profile_lib_path=profile_lib_path,
        stdout_path=cfg["stdout_path"],
        stderr_path=cfg["stderr_path"],
        remote_work_dir=remote_task_dir,
        created_time=_now(),
        start_time=_now(),
    )
    db.session.add(row)
    try:
        db.session.commit()
    except OperationalError as exc:
        db.session.rollback()
        message = str(exc)
        if "validation_report_json" in message or "Unknown column" in message:
            return jsonify({
                "status": "error",
                "message": "database schema out of date",
                "detail": "数据库缺少天津超算通信采集新字段，请先执行迁移 a7f9d3c1e2b4_mt3000_comm_collection_tianjin_fields.py 或运行 flask db upgrade。",
            }), 500
        raise

    client = _get_client()
    try:
        stdout_dir = posixpath.dirname(cfg["stdout_path"])
        stderr_dir = posixpath.dirname(cfg["stderr_path"])
        remote_dirs = [remote_task_dir]
        for directory in (stdout_dir, stderr_dir, cfg["intercept_log_base"]):
            if directory and directory not in remote_dirs:
                remote_dirs.append(directory)
        mkdir_cmd = "mkdir -p " + " ".join(shlex.quote(path) for path in remote_dirs)
        client.run_command(mkdir_cmd, timeout=15)

        remote_script = posixpath.join(remote_task_dir, "submit.sbatch")
        cmd = (
            f"cat > {shlex.quote(remote_script)} <<'EOF'\n"
            f"{final_script}"
            f"EOF\n"
            f"cd {shlex.quote(remote_task_dir)} && sbatch {shlex.quote(remote_script)}"
        )
        out, err = client.run_command(cmd, timeout=30)

        m = re.search(r"Submitted\s+batch\s+job\s+(\d+)", out or "")
        if not m:
            row.status = "failed"
            row.error_message = (err or out or "").strip()[:2000]
            db.session.commit()
            return jsonify({"status": "error", "message": "sbatch failed", "detail": row.error_message}), 500

        job_id = m.group(1)
        row.slurm_job_id = job_id
        row.archive_name = f"{cfg['name']}_{cfg['nodes']}node_{cfg['ntasks']}proc_{job_id}"
        row.remote_intercept_log_path = posixpath.join(cfg["intercept_log_base"], row.archive_name)
        row.remote_stdout_path = cfg["stdout_path"].replace("%j", job_id)
        row.remote_stderr_path = cfg["stderr_path"].replace("%j", job_id)
        db.session.commit()

        return jsonify({"status": "success", "data": _to_item(row)}), 200
    finally:
        client.close()


@comm_collection_bp.route("/mt3000/comm/collections/precheck", methods=["POST"])
def precheck_collection():
    raw_cfg = request.get_json(silent=True) or {}
    cfg = normalize_tianjin_comm_collection_config(raw_cfg)
    validation_report, generated_script, final_script = _build_tianjin_validation(cfg, run_remote=True)
    return jsonify({
        "status": "success" if validation_report["ok"] else "error",
        "data": {
            "validation_report": validation_report,
            "generated_script": generated_script,
            "final_script": final_script,
            "normalized_config": json.loads(_structured_config_json(cfg)),
        },
    }), (200 if validation_report["ok"] else 400)


def _get_client() -> Mt3000Client:
    client_cfg = get_mt3000_client_config()
    return Mt3000Client(
        hostname=client_cfg.get("hostname"),
        username=client_cfg.get("username"),
        password=client_cfg.get("password"),
        proxy_host=client_cfg.get("proxy_host", "127.0.0.1"),
        proxy_port=client_cfg.get("proxy_port", 1080),
        ssh_port=client_cfg.get("ssh_port", 22),
        connect_timeout=client_cfg.get("connect_timeout", 10),
    )


def _refresh_status_from_remote(row: Mt3000CommCollection) -> None:
    if not row.slurm_job_id or row.status in {"archived", "failed", "deleted"}:
        return

    client = _get_client()
    try:
        # 先用 squeue（未结束）
        out, _ = client.run_command(f"squeue -j {row.slurm_job_id} -h -o %T 2>/dev/null || echo ''", timeout=10)
        state = (out or "").strip().splitlines()[0].strip() if (out or "").strip() else ""

        # 结束后的 job：squeue 无输出，改用 sacct
        if not state:
            out2, _ = client.run_command(
                f"sacct -j {row.slurm_job_id} --format=State --noheader 2>/dev/null | head -n 1 || echo ''",
                timeout=10,
            )
            state = (out2 or "").strip().split()[0] if (out2 or "").strip() else ""

        # 例如 COMPLETED+ / FAILED / CANCELLED
        state = state.split("+")[0].upper() if state else ""
        mapped = _STATUS_MAP.get(state)
        if mapped and mapped != row.status:
            row.status = mapped
            if mapped in {"completed", "failed"}:
                row.end_time = _now()
            db.session.commit()
    finally:
        client.close()


@comm_collection_bp.route("/mt3000/comm/collections", methods=["POST"])
def create_collection():
    raw_cfg = request.get_json(silent=True) or {}
    if _is_tianjin_request(raw_cfg):
        return _create_collection_tianjin(raw_cfg)
    return _create_collection_legacy(raw_cfg)


@comm_collection_bp.route("/mt3000/comm/collections", methods=["GET"])
def list_collections():
    page = int(request.args.get("page", 1))
    page_size = int(request.args.get("page_size", 10))
    query = (request.args.get("query") or "").strip()
    status = (request.args.get("status") or "").strip()

    q = Mt3000CommCollection.query
    if query:
        q = q.filter(Mt3000CommCollection.name.ilike(f"%{query}%"))
    if status:
        q = q.filter(Mt3000CommCollection.status == status)

    total = q.count()
    items = (
        q.order_by(Mt3000CommCollection.created_time.desc())
        .offset((page - 1) * page_size)
        .limit(page_size)
        .all()
    )

    return jsonify({"status": "success", "data": {"items": [_to_item(x) for x in items], "total": total}})


@comm_collection_bp.route("/mt3000/comm/collections/<collection_id>", methods=["GET"])
def get_collection(collection_id: str):
    row = Mt3000CommCollection.query.get(collection_id)
    if not row:
        return jsonify({"status": "error", "message": "not found"}), 404

    _refresh_status_from_remote(row)

    # 日志 tail（尽量返回，不影响主流程）
    log_tail = ""
    if row.remote_stdout_path:
        client = _get_client()
        try:
            out, _ = client.run_command(
                f"tail -n 200 {shlex.quote(row.remote_stdout_path)} 2>/dev/null || echo ''",
                timeout=10,
            )
            log_tail = (out or "").strip()
        finally:
            client.close()

    data = _to_item(row, include_scripts=True)
    data["log_tail"] = log_tail
    return jsonify({"status": "success", "data": data})


@comm_collection_bp.route("/mt3000/comm/collections/<collection_id>/sync-archive", methods=["POST"])
def sync_archive(collection_id: str):
    row = Mt3000CommCollection.query.get(collection_id)
    if not row:
        return jsonify({"status": "error", "message": "not found"}), 404

    _refresh_status_from_remote(row)
    local_archive_ready = bool(row.local_archive_path and os.path.exists(row.local_archive_path))
    if row.status == "archived" and local_archive_ready:
        return jsonify({"status": "success", "data": _to_item(row)})
    if row.status not in {"completed", "failed", "archived"}:
        return jsonify({"status": "error", "message": f"task not in archivable state (status={row.status})"}), 400

    if row.status == "archived" and not local_archive_ready:
        row.status = "completed"
        db.session.commit()

    if not row.remote_work_dir or not row.archive_name or not row.remote_intercept_log_path:
        return jsonify({"status": "error", "message": "remote paths not ready"}), 400

    row.status = "archiving"
    db.session.commit()

    remote_archive = posixpath.join(row.remote_work_dir, f"{row.archive_name}.tar.gz")
    archive_parent = posixpath.dirname(row.remote_intercept_log_path)
    archive_leaf = posixpath.basename(row.remote_intercept_log_path)
    tar_cmd = (
        f"mkdir -p {shlex.quote(row.remote_work_dir)} && "
        f"tar -czf {shlex.quote(remote_archive)} -C {shlex.quote(archive_parent)} {shlex.quote(archive_leaf)}"
    )

    client = _get_client()
    try:
        out, err = client.run_command(tar_cmd, timeout=60)
        if err and "tar" in err.lower() and "error" in err.lower():
            row.status = "failed"
            row.error_message = (err or out or "").strip()[:2000]
            db.session.commit()
            return jsonify({"status": "error", "message": "remote tar failed", "detail": row.error_message}), 500

        local_dir = os.path.join(_collection_archive_dir(collection_id), "raw")
        os.makedirs(local_dir, exist_ok=True)
        local_archive = os.path.join(local_dir, f"{row.archive_name}.tar.gz")

        # 由 mt3000_connect 提供 download_file
        client.download_file(remote_archive, local_archive)

        row.local_archive_path = local_archive
        row.archive_size_bytes = os.path.getsize(local_archive)
        row.archive_sha256 = _sha256_file(local_archive)

        max_s, rank = _parse_outline_from_tar(local_archive)
        row.max_of_rank_max_comm_time_s = max_s
        row.rank_of_max = rank

        row.status = "archived"
        db.session.commit()

        # 写 summary.json / manifest.json（用于前端详情/调优输入）
        summary = {
            "collection_id": row.collection_id,
            "name": row.name,
            "max_of_rank_max_comm_time_s": row.max_of_rank_max_comm_time_s,
            "rank_of_max": row.rank_of_max,
            "archive_sha256": row.archive_sha256,
            "archive_size_bytes": row.archive_size_bytes,
        }
        base_dir = _collection_archive_dir(collection_id)
        with open(os.path.join(base_dir, "summary.json"), "w", encoding="utf-8") as f:
            json.dump(summary, f, ensure_ascii=False, indent=2)

        manifest = {"files": []}
        try:
            with tarfile.open(local_archive, "r:gz") as tf:
                for m in tf.getmembers():
                    if m.isfile():
                        manifest["files"].append({"path": m.name, "size": m.size})
        except Exception:
            pass
        with open(os.path.join(base_dir, "manifest.json"), "w", encoding="utf-8") as f:
            json.dump(manifest, f, ensure_ascii=False, indent=2)

        default_timeline = _parse_timeline_from_tar(local_archive, max_points=12000)
        _save_timeline_cache(collection_id, 12000, default_timeline)

        return jsonify({"status": "success", "data": _to_item(row)})
    except Exception as e:
        row.status = "failed"
        row.error_message = str(e)[:2000]
        db.session.commit()
        return jsonify({"status": "error", "message": str(e)}), 500
    finally:
        client.close()


@comm_collection_bp.route("/mt3000/comm/collections/<collection_id>/download", methods=["GET"])
def download_archive(collection_id: str):
    row = Mt3000CommCollection.query.get(collection_id)
    if not row:
        return jsonify({"status": "error", "message": "not found"}), 404
    if row.status != "archived" or not row.local_archive_path or not os.path.exists(row.local_archive_path):
        return jsonify({"status": "error", "message": "archive not ready"}), 400

    filename = os.path.basename(row.local_archive_path)
    return send_file(row.local_archive_path, as_attachment=True, download_name=filename)


@comm_collection_bp.route("/mt3000/comm/collections/<collection_id>/timeline", methods=["GET"])
def get_collection_timeline(collection_id: str):
    row = Mt3000CommCollection.query.get(collection_id)
    if not row:
        return jsonify({"status": "error", "message": "not found"}), 404

    if not row.local_archive_path or not os.path.exists(row.local_archive_path):
        return jsonify({"status": "error", "message": "archive not ready"}), 400

    max_points = _to_int(request.args.get("max_points"), 12000)
    max_points = max(1000, min(max_points, 200000))

    try:
        cached = _load_timeline_cache(collection_id, max_points)
        if cached is not None:
            return jsonify({"status": "success", "data": cached})

        timeline = _parse_timeline_from_tar(row.local_archive_path, max_points=max_points)
        _save_timeline_cache(collection_id, max_points, timeline)
        return jsonify({"status": "success", "data": timeline})
    except Exception as e:
        return jsonify({"status": "error", "message": f"parse timeline failed: {e}"}), 500


@comm_collection_bp.route("/mt3000/comm/collections/<collection_id>", methods=["DELETE"])
def delete_collection(collection_id: str):
    row = Mt3000CommCollection.query.get(collection_id)
    if not row:
        return jsonify({"status": "error", "message": "not found"}), 404

    # 删除本地归档目录
    base_dir = os.path.join(_archive_root(), collection_id)
    try:
        if os.path.isdir(base_dir):
            for root, dirs, files in os.walk(base_dir, topdown=False):
                for fn in files:
                    try:
                        os.remove(os.path.join(root, fn))
                    except Exception:
                        pass
                for d in dirs:
                    try:
                        os.rmdir(os.path.join(root, d))
                    except Exception:
                        pass
            try:
                os.rmdir(base_dir)
            except Exception:
                pass
    except Exception:
        pass

    db.session.delete(row)
    db.session.commit()

    return jsonify({"status": "success"})
