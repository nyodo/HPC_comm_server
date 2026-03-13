from __future__ import annotations

import posixpath


ALLOWED_MPI_LIBS = {"mpich", "ompi"}
DEFAULT_PROFILE_LIB_DIR = "/thfs3/home/xjtu_cx/hzq/lib"
DEFAULT_PROFILE_SOURCE_PATH = posixpath.join(DEFAULT_PROFILE_LIB_DIR, "profile.c")


def _to_int(value, default=0):
    try:
        return int(float(str(value).strip()))
    except Exception:
        return default


def _to_bool(value, default=False):
    if value is None:
        return default
    if isinstance(value, bool):
        return value
    text = str(value).strip().lower()
    if text in {"1", "true", "yes", "y", "on"}:
        return True
    if text in {"0", "false", "no", "n", "off"}:
        return False
    return default


def _clean_text(value, default=""):
    text = str(value or "").strip()
    return text if text else default


def _normalize_string_list(items):
    values = []
    for item in items or []:
        text = _clean_text(item)
        if text and text not in values:
            values.append(text)
    return values


def _normalize_key_value_list(items):
    values = []
    for item in items or []:
        if not isinstance(item, dict):
            continue
        key = _clean_text(item.get("key"))
        value = _clean_text(item.get("value"))
        if key and key != "THRESHOLD":
            values.append({"key": key, "value": value})
    return values


def _normalize_module_loads(payload):
    if payload.get("extra_module_loads") is not None:
        return _normalize_string_list(payload.get("extra_module_loads"))

    if payload.get("moduleStrategy") == "custom":
        source = [item.get("moduleText") for item in payload.get("customModules") or [] if isinstance(item, dict)]
    else:
        source = payload.get("presetModules") or []
    return _normalize_string_list(source)


def _resolve_input_file(work_home: str, input_file: str) -> str:
    path = _clean_text(input_file)
    if not path:
        return ""
    if posixpath.isabs(path):
        return path
    base_dir = _clean_text(work_home)
    return posixpath.join(base_dir, path) if base_dir else path


def _is_lammps_app(app_bin: str, app_home: str) -> bool:
    text = f"{_clean_text(app_bin)} {_clean_text(app_home)}".lower()
    return "lammps" in text or text.endswith("lmp_mpi") or "/lmp_mpi" in text


def _ensure_default_app_args(app_args, app_bin: str, app_home: str):
    values = _normalize_string_list(app_args)
    if _is_lammps_app(app_bin, app_home) and "-log" not in values:
        values.extend(["-log", "${INTERCEPT_LOG_PATH}/log.lammps"])
    return values


def normalize_tianjin_comm_collection_config(payload: dict) -> dict:
    name = _clean_text(payload.get("name"), "comm_collect")
    nodes = max(1, _to_int(payload.get("nodes"), 1))
    ntasks_per_node = max(1, _to_int(payload.get("ntasks_per_node", payload.get("ntasksPerNode")), 1))
    ntasks = max(1, _to_int(payload.get("ntasks"), nodes * ntasks_per_node))
    work_home = _clean_text(payload.get("work_home", payload.get("workHome")))
    app_home = _clean_text(payload.get("app_home", payload.get("appHome")))
    app_bin = _clean_text(payload.get("app_bin", payload.get("appEntry")))
    input_file = _clean_text(payload.get("input_file", payload.get("inputFile")))
    resolved_input_file = _resolve_input_file(work_home, input_file)
    mpi_lib = _clean_text(payload.get("mpi_lib", payload.get("mpiLib")), "mpich").lower()
    intercept_log_base = _clean_text(payload.get("intercept_log_base"))
    if not intercept_log_base and work_home:
        intercept_log_base = posixpath.join(work_home, "logs")

    stdout_path = _clean_text(payload.get("stdout_path"))
    if not stdout_path and work_home:
        stdout_path = posixpath.join(work_home, "slurm.logs", f"{name}-%j.out")

    stderr_path = _clean_text(payload.get("stderr_path"))
    if not stderr_path and work_home:
        stderr_path = posixpath.join(work_home, "slurm.logs", f"{name}-%j.err")

    profile_lib_dir = _clean_text(payload.get("profile_lib_dir"), DEFAULT_PROFILE_LIB_DIR)
    profile_source_path = _clean_text(
        payload.get("profile_source_path"),
        posixpath.join(profile_lib_dir, "profile.c") if profile_lib_dir else DEFAULT_PROFILE_SOURCE_PATH,
    )

    threshold = _to_int(payload.get("threshold"), 100000)
    script_mode = _clean_text(payload.get("script_mode"), "template").lower()
    if script_mode not in {"template", "override"}:
        script_mode = "template"

    ld_preload_mode = _clean_text(payload.get("ld_preload_mode"), "auto").lower()
    if ld_preload_mode not in {"auto", "manual"}:
        ld_preload_mode = "auto"

    config = {
        "name": name,
        "partition": _clean_text(payload.get("partition"), "normal"),
        "nodes": nodes,
        "ntasks": ntasks,
        "ntasks_per_node": ntasks_per_node,
        "time_limit": _clean_text(payload.get("time_limit", payload.get("timeLimit"))),
        "stdout_path": stdout_path,
        "stderr_path": stderr_path,
        "work_home": work_home,
        "app_home": app_home,
        "app_bin": app_bin,
        "input_file": resolved_input_file,
        "profile_source_path": profile_source_path,
        "profile_lib_dir": profile_lib_dir,
        "intercept_log_base": intercept_log_base,
        "mpi_lib": mpi_lib,
        "gcc_module": _clean_text(payload.get("gcc_module"), "GCC/9.3.0"),
        "mpi_module_mpich": _clean_text(payload.get("mpi_module_mpich"), "mpich/mpi-x-gcc9.3.0"),
        "mpi_module_ompi": _clean_text(payload.get("mpi_module_ompi"), "openmpi/mpi-x-gcc9.3.0"),
        "app_module": _clean_text(payload.get("app_module")),
        "module_purge": _to_bool(payload.get("module_purge"), True),
        "extra_module_loads": _normalize_module_loads(payload),
        "extra_module_unloads": _normalize_string_list(payload.get("extra_module_unloads", payload.get("moduleRemoves"))),
        "threshold": threshold,
        "ld_preload_mode": ld_preload_mode,
        "ld_preload_value": _clean_text(payload.get("ld_preload_value")),
        "extra_env_exports": _normalize_key_value_list(payload.get("extra_env_exports", payload.get("envExports"))),
        "launcher": _clean_text(payload.get("launcher"), "srun"),
        "srun_mpi_type": _clean_text(payload.get("srun_mpi_type"), "pmix_v3"),
        "launcher_args": _normalize_key_value_list(payload.get("launcher_args")),
        "app_args": _ensure_default_app_args(payload.get("app_args"), app_bin, app_home),
        "script_mode": script_mode,
        "generated_script": _clean_text(payload.get("generated_script")),
        "final_script": str(payload.get("final_script") or ""),
        "cleanup_on_fail": _to_bool(payload.get("cleanup_on_fail", payload.get("cleanupOnFail")), False),
        "ignore_precheck_failure": _to_bool(payload.get("ignore_precheck_failure"), False),
    }

    return config


def build_tianjin_comm_collection_script(cfg: dict) -> str:
    mpi_module = cfg["mpi_module_mpich"] if cfg["mpi_lib"] == "mpich" else cfg["mpi_module_ompi"]
    ld_preload = cfg["ld_preload_value"]
    if cfg["ld_preload_mode"] == "auto":
        ld_preload = posixpath.join(cfg["profile_lib_dir"], f"libprofile_{cfg['mpi_lib']}.so")

    lines = [
        "#!/bin/bash",
        f"#SBATCH --job-name={cfg['name']}",
        f"#SBATCH --partition={cfg['partition']}",
        f"#SBATCH --nodes={cfg['nodes']}",
        f"#SBATCH --ntasks={cfg['ntasks']}",
        f"#SBATCH --ntasks-per-node={cfg['ntasks_per_node']}",
        f"#SBATCH --output={cfg['stdout_path']}",
        f"#SBATCH --error={cfg['stderr_path']}",
    ]

    if cfg["time_limit"]:
        lines.append(f"#SBATCH --time={cfg['time_limit']}")

    lines.extend([
        "set -u",
        "job_id=${SLURM_JOB_ID}",
        f"archive_name=\"{cfg['name']}_{cfg['nodes']}node_{cfg['ntasks']}proc_${{job_id}}\"",
        "node_list=$(scontrol show hostnames \"${SLURM_JOB_NODELIST}\" | paste -sd, -)",
        f"work_home=\"{cfg['work_home']}\"",
        f"app_home=\"{cfg['app_home']}\"",
        f"app_bin=\"{cfg['app_bin']}\"",
        f"input_file=\"{cfg['input_file']}\"",
        'input_dir=$(dirname "${input_file}")',
        f"profile_source_path=\"{cfg['profile_source_path']}\"",
        f"export THRESHOLD=\"{cfg['threshold']}\"",
        f"export LD_PRELOAD=\"{ld_preload}\"",
        f"export INTERCEPT_LOG_PATH=\"{cfg['intercept_log_base']}/${{archive_name}}\"",
        "mkdir -p \"${INTERCEPT_LOG_PATH}\"",
        "if ! command -v module >/dev/null 2>&1; then",
        "  set +u",
        "  if [ -f /etc/profile.d/modules.sh ]; then",
        "    . /etc/profile.d/modules.sh",
        "  elif [ -f /usr/share/Modules/init/bash ]; then",
        "    . /usr/share/Modules/init/bash",
        "  elif [ -f /etc/profile ]; then",
        "    . /etc/profile",
        "  fi",
        "  set -u",
        "fi",
        "cd \"${input_dir}\"",
    ])

    if cfg["module_purge"]:
        lines.append("module purge")
    if cfg["gcc_module"]:
        lines.append(f"module load {cfg['gcc_module']}")
    if mpi_module:
        lines.append(f"module load {mpi_module}")
    if cfg["app_module"]:
        lines.append(f"module load {cfg['app_module']}")
    for module_name in cfg["extra_module_loads"]:
        lines.append(f"module load {module_name}")
    for module_name in cfg["extra_module_unloads"]:
        lines.append(f"module rm {module_name}")

    for item in cfg["extra_env_exports"]:
        lines.append(f"export {item['key']}=\"{item['value']}\"")

    lines.extend([
        "label_csv=$(grep -E \"^[[:space:]]*#define[[:space:]]+TYPE_[A-Za-z0-9_]+\" \"${profile_source_path}\" | awk '{print $2}' | paste -sd, -)",
        'outline_path="${INTERCEPT_LOG_PATH}/outline.csv"',
        '{',
        '  echo "node_list,${node_list}"',
        '  echo "node_num,${SLURM_JOB_NUM_NODES:-' + str(cfg["nodes"]) + '}"',
        '  echo "ntasks,${SLURM_NTASKS:-' + str(cfg["ntasks"]) + '}"',
        '  echo "ntasks_per_node,${SLURM_NTASKS_PER_NODE:-' + str(cfg["ntasks_per_node"]) + '}"',
        '  if [ -n "${label_csv}" ]; then',
        '    printf "rank,%s,rank_max_comm_time_s\\n" "${label_csv}"',
        '  else',
        '    echo "rank,rank_max_comm_time_s"',
        '  fi',
        '} > "${outline_path}"',
        "exec_cmd=(",
        '  "srun"',
        f'  "--mpi={cfg["srun_mpi_type"]}"',
    ])

    for item in cfg["launcher_args"]:
        if item["key"]:
            lines.append(f'  "{item["key"]}"')
        if item["value"]:
            lines.append(f'  "{item["value"]}"')

    lines.extend([
        '  "${app_bin}"',
    ])
    if cfg["input_file"]:
        lines.extend([
            '  "-in"',
            '  "${input_file}"',
        ])
    for item in cfg["app_args"]:
        lines.append(f'  "{item}"')
    lines.extend([
        ")",
        'echo "submit host: $(hostname)"',
        'echo "node list: ${node_list}"',
        'echo "archive path: ${INTERCEPT_LOG_PATH}"',
        'set +e',
        '"${exec_cmd[@]}"',
        'cmd_status=$?',
        'set -e',
        'if [ "${cmd_status}" -ne 0 ]; then',
        '  echo "collection command failed: ${cmd_status}"',
    ])
    if cfg["cleanup_on_fail"]:
        lines.append('  rm -rf "${INTERCEPT_LOG_PATH}"')
    lines.extend([
        '  exit "${cmd_status}"',
        'fi',
        'exit 0',
    ])

    return "\n".join(lines) + "\n"