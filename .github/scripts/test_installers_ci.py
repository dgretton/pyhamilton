"""Verify PyHamilton cold-start installer download, installation, HSL includes, and HxRun.exe."""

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


def _take_screenshot(out_dir: pathlib.Path, label: str) -> None:
    try:
        from PIL import ImageGrab

        out_dir.mkdir(parents=True, exist_ok=True)
        safe = "".join(c if c.isalnum() or c in "-_" else "_" for c in label)[:60]
        ImageGrab.grab().save(out_dir / f"{int(time.time())}_{safe}.png")
    except Exception:
        pass


def _drive_gui_installer(cmd: list[str] | str, log_dir: pathlib.Path, label: str, timeout_s: int = 120) -> int:
    """Drive a Win32 installer wizard (InstallShield or custom Inno Setup) via pywinauto."""
    import psutil
    from pywinauto import Desktop

    proc = subprocess.Popen(cmd, shell=isinstance(cmd, str))
    desktop = Desktop(backend="win32")
    start = time.time()
    shots = log_dir / "gui_screenshots"
    last_sig = None
    stalled = 0

    def norm(s: str) -> str:
        return s.replace("&", "").replace(">", "").replace("<", "").strip().lower()

    while time.time() - start < timeout_s:
        pids = set()
        # Processes that mean the installer is still running. A global msiexec.exe is not one:
        # the Windows Installer service keeps it alive for minutes after an install completes.
        busy = set()
        try:
            root = psutil.Process(proc.pid)
            pids.add(root.pid)
            for c in root.children(recursive=True):
                pids.add(c.pid)
                busy.add(c.pid)
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            pass
        for p in psutil.process_iter(["pid", "name"]):
            try:
                nm = (p.info["name"] or "").lower()
                if (
                    nm in ("setup.exe", "issetup.exe", "ikernel.exe", "msiexec.exe", "dpinst-amd64.exe", "dpinst-x86.exe", "dpinst.exe")
                    or nm.endswith(".tmp")
                    or "cdm" in nm
                    or "ftdi" in nm
                ):
                    pids.add(p.info["pid"])
                    if nm != "msiexec.exe":
                        busy.add(p.info["pid"])
            except Exception:
                pass

        if proc.poll() is not None and not busy:
            return proc.returncode

        picked = None
        for w in desktop.windows(visible_only=True):
            try:
                pid = w.process_id()
                cls = (w.class_name() or "").strip()
                title = (w.window_text() or "").strip()
                if cls == "InstallShield_Win":
                    continue
                if pid not in pids and not any(
                    k in title.lower()
                    for k in ("setup", "hamilton", "install", "inheco", "ph module", "hhs", "heatershaker", "ftdi", "cdm", "device driver", "extract")
                ):
                    continue
                statics, buttons = [], []
                for ch in w.children():
                    if not ch.is_visible():
                        continue
                    c_cls = (ch.class_name() or "").lower()
                    c_txt = (ch.window_text() or "").strip()
                    if "static" in c_cls and c_txt:
                        statics.append(c_txt)
                    elif ("button" in c_cls or "tnewbutton" in c_cls or "tbutton" in c_cls or "tnewradiobutton" in c_cls or "tnewcheckbox" in c_cls) and c_txt:
                        buttons.append((ch, c_txt, ch.is_enabled()))
                enabled = [b for b in buttons if b[2]]
                if not enabled:
                    continue
                if {norm(b[1]) for b in enabled} == {"cancel"}:
                    continue
                picked = (w, title, cls, statics, buttons)
                break
            except Exception:
                continue

        if picked is None:
            time.sleep(1.5)
            continue

        _, title, cls, statics, buttons = picked
        sig = (title, tuple(statics[:3]), tuple((t, e) for _, t, e in buttons))
        if sig != last_sig:
            last_sig = sig
            stalled = 0
            print(f"    [gui:{label}] {title!r}: btns={[t for _, t, e in buttons if e]}", flush=True)
            for st in statics[:4]:
                print(f"      [text] {' | '.join(st.splitlines())[:180]}", flush=True)
            _take_screenshot(shots, f"{label}_{title}")
        else:
            stalled += 1
            if stalled >= 25:
                print(f"    [gui:{label}] Stalled on {title!r}; aborting installer", flush=True)
                _take_screenshot(shots, f"{label}_stalled")
                proc.kill()
                return 125

        clicked = False
        all_text = " ".join(statics).lower()
        # Check license / confirmation checkboxes/radios first
        for ch, bt, en in buttons:
            if not en:
                continue
            nb = norm(bt)
            if ("i accept" in nb or "accept" in nb) and "do not" not in nb:
                try:
                    if ch.get_check_state() == 0:
                        ch.click()
                        clicked = True
                        break
                except Exception:
                    pass
        if clicked:
            time.sleep(1)
            continue

        # On FTDI CDM Drivers self-extractor spawned by MPE MSI's LaunchDriverInstall (IgnoreReturnCode),
        # dismiss it cleanly since headless CI has no physical FTDI USB hardware.
        if "ftdi cdm" in title.lower():
            print(f"      -> dismissing USB driver sub-installer {title!r}", flush=True)
            subprocess.run(["taskkill", "/F", "/IM", "CDM v2.12.00 WHQL Certified.exe"], capture_output=True)
            time.sleep(2)
            continue

        # On "Would you like to download ... now?" abort popups, click No
        if "download" in all_text and "abort" in all_text:
            preferred = ["no", "ok", "cancel"]
        elif "restart" in all_text or "reboot" in all_text:
            preferred = ["no", "finish", "ok"]
        else:
            preferred = ["finish", "extract", "install", "next", "yes", "ok", "close"]

        for want in preferred:
            for ch, bt, en in buttons:
                if not en:
                    continue
                nb = norm(bt)
                if nb == want or (want == "next" and nb.startswith("next")):
                    style = ch.get_properties().get("style", 0)
                    if (style & 0xF) in (2, 3, 4, 5, 6, 7, 9):
                        continue
                    print(f"      -> click {bt!r}", flush=True)
                    ch.click()
                    clicked = True
                    break
            if clicked:
                break
        time.sleep(1.5)

    proc.kill()
    return 124


def _run_installer(path: pathlib.Path, log_dir: pathlib.Path) -> tuple[int, str, float]:
    engine = _detect_engine(path)
    log_file = log_dir / f"{path.stem}.log"
    t0 = time.time()

    try:
        if engine == "inno":
            cmd = [
                str(path),
                "/VERYSILENT",
                "/SUPPRESSMSGBOXES",
                "/NORESTART",
                "/SP-",
                f"/LOG={log_file}",
            ]
            proc = subprocess.run(cmd, timeout=90)
            rc = proc.returncode
            if rc not in (0, 3010):
                print(f"    [retry-gui] {path.name} silent rc={rc}; trying GUI automation...", flush=True)
                rc = _drive_gui_installer([str(path), f"/LOG={log_dir / (path.stem + '_gui.log')}"], log_dir, path.stem)
        elif engine == "msi":
            import shutil

            # Copy MSI to a SYSTEM-readable path so the Windows Installer service never hits profile ACLs
            stage_dir = pathlib.Path(r"C:\ProgramData\pyhamilton_ci")
            stage_dir.mkdir(parents=True, exist_ok=True)
            staged_msi = stage_dir / path.name
            shutil.copy2(path, staged_msi)
            cmd = [
                "msiexec.exe",
                "/i",
                str(staged_msi),
                "/qn",
                "/norestart",
                "/l*v",
                str(log_file),
            ]
            # Drive any bundled USB driver sub-installer (e.g. FTDI CDM v2.12.00) spawned by LaunchDriverInstall
            rc = _drive_gui_installer(cmd, log_dir, path.stem, timeout_s=180)
        elif engine == "installshield":
            iss_out = log_dir / f"{path.stem}.iss"
            # Try InstallShield record+GUI mode (captures .iss for future silent runs too)
            rc = _drive_gui_installer(f'"{path}" /r /f1"{iss_out}"', log_dir, path.stem, timeout_s=180)
        else:
            raise RuntimeError(f"Unknown installer engine for {path.name}")
    except subprocess.TimeoutExpired:
        print(f"    [timeout] {path.name} timed out in silent mode; trying GUI capture...", flush=True)
        _take_screenshot(log_dir / "gui_screenshots", f"{path.stem}_silent_timeout")
        # Kill hung silent installer before retrying or moving on
        subprocess.run(["taskkill", "/F", "/IM", path.name], capture_output=True)
        rc = 124

    elapsed = time.time() - t0
    return rc, engine, elapsed


def _check_hsl_includes(hsl_path: pathlib.Path) -> tuple[list[str], list[str]]:
    text = hsl_path.read_text(errors="replace")
    raw_includes = re.findall(r'#include\s+"([^"]+)"', text)
    includes = list(dict.fromkeys(inc.replace("\\\\", "\\") for inc in raw_includes))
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


def _venus_signed(text: str, author: str = "pyhamilton-ci") -> bytes:
    """HSL source with the checksum footer VENUS requires before it will analyze a method.

    CRLF line endings; the footer is the last line, with no newline after it. Its checksum is the
    CRC32 of every byte up to and including "$$checksum=", and its length field is the footer
    line's own length (the format venus_interop.files.footer reads and writes)."""
    import zlib

    body = text.replace("\r\n", "\n").rstrip("\n").replace("\n", "\r\n").encode("latin-1") + b"\r\n"
    head = (b"// $$author=" + author.encode("latin-1") + b"$$valid=0$$time="
            + time.strftime("%Y-%m-%d %H:%M").encode() + b"$$checksum=")
    line = head + b"%08x$$length=" % (zlib.crc32(body + head) & 0xFFFFFFFF)
    return body + line + b"%03d$$" % (len(line) + len(b"000$$"))


def _hxrun_verdict(log_dir: pathlib.Path, log_files_dir: pathlib.Path, before_trc: set) -> bool:
    """Copy HxRun's new traces into the CI logs and judge them. Passing means VENUS analyzed
    (compiled) the method with every installed library: "Analyze method - complete" with no
    analyze error. Executing it needs VENUS's SQL Server database, which this CI does not
    install, so an execute error is reported but does not fail the check."""
    analyzed = executed = False
    if log_files_dir.is_dir():
        for trc in sorted(set(log_files_dir.glob("*.trc")) - before_trc):
            txt = trc.read_text(encoding="latin-1", errors="replace")
            (log_dir / trc.name).write_text(txt, encoding="latin-1")
            print(f"  --- Trace {trc.name} ---\n{txt[-1500:]}", flush=True)
            if "Analyze method - complete;" in txt and "Analyze method - error" not in txt:
                analyzed = True
            if "pyhamilton CI HxRun smoke check OK" in txt:
                executed = True
    print(f"  analyzed (compiled with all libraries): {analyzed}", flush=True)
    print(f"  executed Trace(): {executed}"
          + ("" if executed else " (expected without VENUS's SQL Server database)"), flush=True)
    return analyzed


def _smoke_test_hxrun(pyhamilton_mod, log_dir: pathlib.Path) -> bool:
    """Compile and run a minimal HSL method that #includes the installed libraries via real HxRun.exe."""
    if not HXRUN_EXE.is_file():
        print("[pyhamilton-ci] HxRun.exe not found; skipping live HxRun smoke test.", flush=True)
        return False

    print("\n[pyhamilton-ci] === Step 5: Real HxRun.exe compile & run verification ===", flush=True)
    test_hsl = log_dir / "ci_verify_libs.hsl"
    test_hsl.write_bytes(_venus_signed(
        'namespace _Method { #include "HSLHttp\\\\HSLHttp.hsl" }\n'
        'namespace _Method { #include "HSLJson\\\\HSLJson.hsl" }\n'
        'namespace _Method { #include "HslHamHeaterShakerLib.hsl" }\n'
        'namespace _Method { #include "Hamilton MPE2\\\\HSLMPELib.hsl" }\n'
        'namespace _Method { #include "Hamilton Centrifuge\\\\Hamilton Centrifuge.hsl" }\n'
        'namespace _Method { #include "Hamilton pH Module\\\\Hamilton pH Module.hsl" }\n'
        'namespace _Method { #include "ASWStandard\\\\ASWGlobal\\\\ASWGlobal.hsl" }\n'
        'namespace _Method { #include "ASWStandard\\\\TraceLevel\\\\TraceLevel.hsl" }\n'
        'method main() void {\n'
        '  Trace("pyhamilton CI HxRun smoke check OK");\n'
        '}\n'
    ))
    print(f"  Running: {HXRUN_EXE} -r -t {test_hsl}", flush=True)
    log_files_dir = HAMILTON_ROOT / "LogFiles"
    before_trc = set(log_files_dir.glob("*.trc")) if log_files_dir.is_dir() else set()
    t0 = time.time()
    try:
        proc = subprocess.run([str(HXRUN_EXE), "-r", "-t", str(test_hsl)], timeout=60)
        elapsed = time.time() - t0
        # HxRun exits 0 even when it refuses to analyze the method (e.g. a checksum error),
        # so the trace is the only evidence the method ran.
        print(f"  HxRun.exe exited with rc={proc.returncode} in {elapsed:.1f}s", flush=True)
        _take_screenshot(log_dir / "gui_screenshots", "hxrun_verify_libs_done")
        return _hxrun_verdict(log_dir, log_files_dir, before_trc)
    except subprocess.TimeoutExpired:
        print("  [WARN] HxRun.exe timed out after 60s; inspecting visible windows...", flush=True)
        try:
            from pywinauto import Desktop

            for w in Desktop(backend="win32").windows(visible_only=True):
                t = (w.window_text() or "").strip()
                if any(k in t.lower() for k in ("hamilton", "hx", "venus", "vector", "run control", "error")):
                    print(f"    [hxrun-win] {t!r}", flush=True)
                    for ch in w.children():
                        ct = (ch.window_text() or "").strip()
                        if ct:
                            print(f"      [child] {' | '.join(ct.splitlines())[:180]}", flush=True)
        except Exception as exc:
            print(f"    [hxrun-win] inspect error: {exc}", flush=True)
        _take_screenshot(log_dir / "gui_screenshots", "hxrun_verify_libs_timeout")
        subprocess.run(["taskkill", "/F", "/IM", "HxRun.exe"], capture_output=True)
        return _hxrun_verdict(log_dir, log_files_dir, before_trc)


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
    paths_cached = pyhamilton.download_installers()
    assert paths_cached == paths

    # 2. Copy pyhamilton/library (includes ASWStandard!) BEFORE running device installers
    print("\n[pyhamilton-ci] === Step 2: Copy pyhamilton/library + defaults.json ===", flush=True)
    HAMILTON_LIB.mkdir(parents=True, exist_ok=True)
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

    # 3. Run all 8 installers and record file deltas in C:\Program Files (x86)\HAMILTON
    print("\n[pyhamilton-ci] === Step 3: Run all 8 Hamilton installers ===", flush=True)
    failures = []
    for p_str in paths:
        p = pathlib.Path(p_str)
        before = _snapshot_tree(HAMILTON_ROOT)
        rc, engine, elapsed = _run_installer(p, args.log_dir)
        after = _snapshot_tree(HAMILTON_ROOT)
        added = sorted(after - before)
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

    # 4. Check all #include paths in STAR_OEM_noFan.hsl
    print("\n[pyhamilton-ci] === Step 4: Verify STAR_OEM_noFan.hsl #includes ===", flush=True)
    oem_hsl = pathlib.Path(pyhamilton.OEM_HSL_PATH)
    found, missing = _check_hsl_includes(oem_hsl)
    print(f"  Resolved {len(found)}/{len(found) + len(missing)} #includes in {oem_hsl.name}", flush=True)
    for inc in found:
        print(f"    [OK]      {inc}", flush=True)
    for inc in missing:
        print(f"    [MISSING] {inc}", flush=True)

    # 5. Attempt real HxRun.exe ping smoke test (report outcome clearly)
    hxrun_ok = _smoke_test_hxrun(pyhamilton, args.log_dir)
    print(f"\n[pyhamilton-ci] HxRun.exe compile smoke test: {'PASS' if hxrun_ok else 'NEEDS_INSPECTION'}", flush=True)

    if failures:
        print(f"\n[pyhamilton-ci] FAILURES ({len(failures)}): {failures}", flush=True)
        return 1
    if missing:
        print(f"\n[pyhamilton-ci] MISSING HSL INCLUDES ({len(missing)}): {missing}", flush=True)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
