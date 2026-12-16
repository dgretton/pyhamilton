"""Verify PyHamilton cold-start installer download, silent installation, and VENUS integration."""

from __future__ import annotations

import argparse
import os
import pathlib
import re
import subprocess
import sys
import time


HAMILTON_ROOT = pathlib.Path(r"C:\Program Files (x86)\HAMILTON")
HAMILTON_LIB = HAMILTON_ROOT / "Library"
HXRUN_EXE = HAMILTON_ROOT / "Bin" / "HxRun.exe"


def _snapshot_tree(root: pathlib.Path) -> set[str]:
    if not root.exists():
        return set()
    return {str(p.relative_to(root)) for p in root.rglob("*") if p.is_file()}


def _detect_engine(path: pathlib.Path) -> str:
    if path.suffix.lower() == ".msi":
        return "msi"
    data = path.read_bytes()
    if b"Inno Setup" in data:
        return "inno"
    if b"InstallShield" in data or b"ISSetup" in data:
        return "installshield"
    return "unknown"


def _run_installer(path: pathlib.Path, log_dir: pathlib.Path) -> tuple[int, str, float]:
    engine = _detect_engine(path)
    log_file = log_dir / f"{path.stem}.log"
    t0 = time.time()

    if engine == "inno":
        cmd = [
            str(path),
            "/VERYSILENT",
            "/SUPPRESSMSGBOXES",
            "/NORESTART",
            "/SP-",
            f"/LOG={log_file}",
        ]
        proc = subprocess.run(cmd, timeout=300)
    elif engine == "msi":
        cmd = [
            "msiexec.exe",
            "/i",
            str(path),
            "/qn",
            "/norestart",
            "/l*v",
            str(log_file),
        ]
        proc = subprocess.run(cmd, timeout=300)
    elif engine == "installshield":
        # InstallShield MSI wrapper (InstallHHSLibrary_V4.4.exe)
        cmd_str = f'"{path}" /s /v"/qn /norestart /l*v \\"{log_file}\\""'
        proc = subprocess.run(cmd_str, shell=True, timeout=300)
    else:
        raise RuntimeError(f"Unknown installer engine for {path.name}")

    elapsed = time.time() - t0
    return proc.returncode, engine, elapsed


def _check_hsl_includes(hsl_path: pathlib.Path) -> tuple[list[str], list[str]]:
    text = hsl_path.read_text(errors="replace")
    includes = re.findall(r'^\s*#include\s+"([^"]+)"', text, flags=re.MULTILINE)
    search_dirs = [hsl_path.parent, HAMILTON_LIB, HAMILTON_ROOT / "Methods"]
    found, missing = [], []
    for inc in includes:
        rel = pathlib.Path(inc.replace("\\", os.sep))
        candidates = []
        for base in search_dirs:
            candidates.append(base / rel)
            if not rel.suffix:
                candidates.append(base / f"{rel}.hsl")
                candidates.append(base / f"{rel}.hs_")
        if any(c.is_file() for c in candidates):
            found.append(inc)
        else:
            missing.append(inc)
    return found, missing


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--log-dir", required=True, type=pathlib.Path)
    args = parser.parse_args()
    args.log_dir.mkdir(parents=True, exist_ok=True)

    import pyhamilton

    print(f"[pyhamilton-ci] pyhamilton imported from: {pyhamilton.__file__}", flush=True)
    print(f"[pyhamilton-ci] HAMILTON root exists: {HAMILTON_ROOT.exists()}", flush=True)
    print(f"[pyhamilton-ci] HxRun.exe exists: {HXRUN_EXE.exists()}", flush=True)

    # 1. Verify download_installers() live download + SHA-256 + cache hit
    print("\n[pyhamilton-ci] === Step 1: download_installers() ===", flush=True)
    paths = pyhamilton.download_installers()
    assert len(paths) == 8, f"Expected 8 installers, got {len(paths)}"
    # Second call should hit cache cleanly
    paths_cached = pyhamilton.download_installers()
    assert paths_cached == paths

    # 2. Run each installer silently and record delta in C:\Program Files (x86)\HAMILTON
    print("\n[pyhamilton-ci] === Step 2: Run all 8 installers silently ===", flush=True)
    HAMILTON_LIB.mkdir(parents=True, exist_ok=True)
    failures = []
    for p_str in paths:
        p = pathlib.Path(p_str)
        before = _snapshot_tree(HAMILTON_ROOT)
        rc, engine, elapsed = _run_installer(p, args.log_dir)
        after = _snapshot_tree(HAMILTON_ROOT)
        added = sorted(after - before)
        # Exit code 3010 is MSI ERROR_SUCCESS_REBOOT_REQUIRED (install succeeded)
        ok = rc in (0, 3010)
        status = "OK" if ok else "FAIL"
        print(
            f"  [{status}] {p.name:52s} engine={engine:13s} rc={rc:<4d} "
            f"time={elapsed:5.1f}s added_files={len(added)}",
            flush=True,
        )
        if added:
            sample = ", ".join(added[:5])
            extra = f" (+{len(added) - 5} more)" if len(added) > 5 else ""
            print(f"         added: {sample}{extra}", flush=True)
        if not ok:
            failures.append((p.name, engine, rc))

    # 3. Copy pyhamilton/library and defaults.json (same logic as autoconfig())
    print("\n[pyhamilton-ci] === Step 3: Copy pyhamilton/library + defaults.json ===", flush=True)
    before_copy = _snapshot_tree(HAMILTON_LIB)
    pyhamilton.recursive_copy(pyhamilton.LIBRARY_DIR, str(HAMILTON_LIB))
    after_copy = _snapshot_tree(HAMILTON_LIB)
    print(f"  Copied {len(after_copy - before_copy)} new files into {HAMILTON_LIB}", flush=True)

    config_dir = pathlib.Path.home() / ".pyhamilton"
    config_dir.mkdir(parents=True, exist_ok=True)
    src_defaults = pathlib.Path(pyhamilton.PACKAGE_DIR) / "defaults" / "defaults.json"
    dst_defaults = config_dir / "defaults.json"
    if src_defaults.is_file():
        dst_defaults.write_bytes(src_defaults.read_bytes())
        print(f"  Copied {dst_defaults}", flush=True)

    # 4. Check all #include paths in STAR_OEM_noFan.hsl
    print("\n[pyhamilton-ci] === Step 4: Verify STAR_OEM_noFan.hsl #includes ===", flush=True)
    oem_hsl = pathlib.Path(pyhamilton.OEM_HSL_PATH)
    found, missing = _check_hsl_includes(oem_hsl)
    print(f"  Resolved {len(found)}/{len(found) + len(missing)} #includes in {oem_hsl.name}", flush=True)
    for inc in found:
        print(f"    [OK]      {inc}", flush=True)
    for inc in missing:
        print(f"    [MISSING] {inc}", flush=True)

    # 5. Inspect VENUS config + HxRun.exe presence
    print("\n[pyhamilton-ci] === Step 5: VENUS installation summary ===", flush=True)
    if HAMILTON_ROOT.exists():
        for sub in sorted(HAMILTON_ROOT.iterdir()):
            print(f"  {sub}", flush=True)
    cfg_dir = HAMILTON_ROOT / "Config"
    if cfg_dir.exists():
        for f in sorted(cfg_dir.iterdir())[:25]:
            print(f"    Config/{f.name}", flush=True)

    if failures:
        print(f"\n[pyhamilton-ci] FAILURES ({len(failures)}): {failures}", flush=True)
        return 1
    if missing:
        print(f"\n[pyhamilton-ci] MISSING HSL INCLUDES ({len(missing)}): {missing}", flush=True)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
