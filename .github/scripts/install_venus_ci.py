"""Install VENUS 4.5 on a clean Windows CI runner.

Supports two modes:
1. Silent mode (when a recorded InstallShield response file exists):
   Runs `setup.exe /s /f1"<iss>" /f2"<log>"` and waits for completion.
2. Record / UI-automation mode (when no `.iss` exists yet):
   Runs `setup.exe /r /f1"<out_iss>"` and uses Win32/UIA automation to click
   through the wizard while recording `venus45_setup.iss` and saving dialog
   transcripts + screenshots as CI artifacts.
"""

from __future__ import annotations

import argparse
import ctypes
import os
import pathlib
import subprocess
import sys
import time


def _take_screenshot(out_dir: pathlib.Path, label: str) -> None:
    try:
        from PIL import ImageGrab

        out_dir.mkdir(parents=True, exist_ok=True)
        safe = "".join(c if c.isalnum() or c in "-_" else "_" for c in label)[:60]
        path = out_dir / f"{int(time.time())}_{safe}.png"
        ImageGrab.grab().save(path)
    except Exception as exc:
        print(f"[screenshot] skipped ({exc})")


def _find_running_setup_pids() -> set[int]:
    """Return PIDs of setup/InstallShield/msiexec processes we care about."""
    import psutil

    names = {
        "setup.exe",
        "ikernel.exe",
        "issetup.exe",
        "msiexec.exe",
        "sqlsetup.exe",
        "setup100.exe",
        "landingpage.exe",
        "dpinstx64.exe",
        "dpinstx86.exe",
        "vcredist_x64.exe",
        "vcredist_x86.exe",
        "vcredist_x64_2012.exe",
        "vcredist_x86_2012.exe",
        "dxsetup.exe",
    }
    pids = set()
    for p in psutil.process_iter(["pid", "name"]):
        try:
            if (p.info["name"] or "").lower() in names:
                pids.add(p.info["pid"])
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            pass
    return pids


def _run_silent(setup_exe: pathlib.Path, iss_path: pathlib.Path, log_path: pathlib.Path, timeout_s: int) -> int:
    cmd = [
        str(setup_exe),
        "/s",
        f'/f1"{iss_path}"',
        f'/f2"{log_path}"',
    ]
    cmd_str = f'"{setup_exe}" /s /f1"{iss_path}" /f2"{log_path}"'
    print(f"[venus-ci] Running silent InstallShield: {cmd_str}", flush=True)
    proc = subprocess.Popen(cmd_str, cwd=str(setup_exe.parent))
    start = time.time()
    while time.time() - start < timeout_s:
        rc = proc.poll()
        if rc is not None:
            # InstallShield setup.exe sometimes spawns child setup processes and exits early
            time.sleep(5)
            remaining = _find_running_setup_pids() - {proc.pid}
            if not remaining:
                break
            print(f"[venus-ci] Waiting for child installer processes: {remaining}", flush=True)
        time.sleep(5)
    else:
        print("[venus-ci] ERROR: Silent VENUS install timed out!", flush=True)
        return 124

    if log_path.exists():
        print(f"[venus-ci] --- {log_path} ---", flush=True)
        print(log_path.read_text(errors="replace"), flush=True)
    else:
        print(f"[venus-ci] WARNING: Log file {log_path} was not created.", flush=True)
    return proc.returncode if proc.returncode is not None else 0


def _drive_record_mode(
    setup_exe: pathlib.Path,
    out_iss: pathlib.Path,
    log_dir: pathlib.Path,
    timeout_s: int,
) -> int:
    from pywinauto import Desktop

    out_iss.parent.mkdir(parents=True, exist_ok=True)
    screenshots_dir = log_dir / "screenshots"
    screenshots_dir.mkdir(parents=True, exist_ok=True)

    cmd_str = f'"{setup_exe}" /r /f1"{out_iss}"'
    print(f"[venus-ci] Launching InstallShield record mode: {cmd_str}", flush=True)
    proc = subprocess.Popen(cmd_str, cwd=str(setup_exe.parent))

    desktop = Desktop(backend="win32")
    start = time.time()
    step_idx = 0
    last_sig = None
    same_sig_count = 0

    def norm(s: str) -> str:
        return s.replace("&", "").strip().lower()

    while time.time() - start < timeout_s:
        if proc.poll() is not None:
            # Give InstallShield children a moment to finish
            time.sleep(5)
            if not _find_running_setup_pids():
                print(f"[venus-ci] setup.exe exited with code {proc.returncode}", flush=True)
                break

        try:
            windows = desktop.windows(visible_only=True)
        except Exception as exc:
            print(f"[venus-ci] window enum error: {exc}", flush=True)
            time.sleep(2)
            continue

        target_win = None
        for w in windows:
            try:
                title = (w.window_text() or "").strip()
                cls = (w.class_name() or "").strip()
                if not title:
                    continue
                tl = title.lower()
                if any(
                    k in tl
                    for k in (
                        "venus",
                        "microlab",
                        "hamilton",
                        "installshield",
                        "setup",
                        "sql server",
                        "directx",
                        "visual c++",
                        "excel viewer",
                        "windows security",
                        "device driver",
                    )
                ):
                    target_win = w
                    break
            except Exception:
                continue

        if target_win is None:
            time.sleep(2)
            continue

        try:
            title = target_win.window_text()
            children = target_win.children()
            statics = []
            buttons = []
            for ch in children:
                try:
                    if not ch.is_visible():
                        continue
                    c_cls = (ch.class_name() or "").lower()
                    c_txt = (ch.window_text() or "").strip()
                    if "static" in c_cls and c_txt:
                        statics.append(c_txt)
                    elif "button" in c_cls and c_txt:
                        buttons.append((ch, c_txt, ch.is_enabled()))
                except Exception:
                    pass

            sig = (title, tuple(statics[:4]), tuple((t, e) for _, t, e in buttons))
            if sig != last_sig:
                step_idx += 1
                last_sig = sig
                same_sig_count = 0
                print(f"\n[venus-ci] === Dialog #{step_idx}: {title!r} ===", flush=True)
                for st in statics[:8]:
                    print(f"  [text] {st[:160]}", flush=True)
                for _, bt, en in buttons:
                    print(f"  [btn]  {bt!r} (enabled={en})", flush=True)
                _take_screenshot(screenshots_dir, f"{step_idx:02d}_{title}")
            else:
                same_sig_count += 1
                if same_sig_count % 15 == 0:
                    print(f"[venus-ci] Still on dialog {title!r} ({same_sig_count * 2}s)...", flush=True)
                    _take_screenshot(screenshots_dir, f"{step_idx:02d}_wait_{same_sig_count}")

            # 1. If there is a license "I accept" radio/checkbox, select it first
            clicked = False
            for ch, bt, en in buttons:
                if not en:
                    continue
                nb = norm(bt)
                if ("i accept" in nb or "accept the terms" in nb) and "do not" not in nb:
                    try:
                        if ch.get_check_state() == 0:
                            print(f"  -> checking/selecting {bt!r}", flush=True)
                            ch.click()
                            clicked = True
                            break
                    except Exception:
                        pass

            if clicked:
                time.sleep(1)
                continue

            # 2. On reboot dialog, explicitly pick "No, I will restart my computer later"
            for ch, bt, en in buttons:
                if not en:
                    continue
                nb = norm(bt)
                if "no, i will restart" in nb or "restart my computer later" in nb:
                    try:
                        if ch.get_check_state() == 0:
                            print(f"  -> selecting no-reboot option {bt!r}", flush=True)
                            ch.click()
                            clicked = True
                            break
                    except Exception:
                        pass

            if clicked:
                time.sleep(1)
                continue

            # 3. Click progression buttons in priority order
            preferred = [
                "finish",
                "install",
                "next >",
                "next",
                "yes",
                "ok",
                "continue",
                "close",
            ]
            # Avoid clicking "Yes" on a standalone reboot prompt
            all_text = " ".join(statics).lower()
            is_reboot_prompt = "restart" in all_text or "reboot" in all_text

            if is_reboot_prompt:
                preferred = ["no", "finish", "ok", "later"]

            for want in preferred:
                for ch, bt, en in buttons:
                    if not en:
                        continue
                    nb = norm(bt)
                    if nb == want or (want == "next" and nb.startswith("next")):
                        # Don't click radio buttons here
                        style = ch.get_properties().get("style", 0)
                        btn_type = style & 0xF
                        if btn_type in (2, 3, 4, 5, 6, 7, 9):  # checkbox/radio/groupbox
                            continue
                        print(f"  -> clicking {bt!r}", flush=True)
                        ch.click()
                        clicked = True
                        break
                if clicked:
                    break

        except Exception as exc:
            print(f"[venus-ci] dialog handling exception: {exc}", flush=True)

        time.sleep(2)
    else:
        print("[venus-ci] ERROR: Record-mode VENUS install timed out!", flush=True)
        _take_screenshot(screenshots_dir, "timeout")
        return 124

    if not out_iss.exists():
        win_iss = pathlib.Path(r"C:\Windows\setup.iss")
        if win_iss.exists():
            out_iss.write_bytes(win_iss.read_bytes())
            print(f"[venus-ci] Copied fallback {win_iss} -> {out_iss}", flush=True)

    if out_iss.exists():
        print(f"[venus-ci] Recorded response file at {out_iss} ({out_iss.stat().st_size} bytes):", flush=True)
        print(out_iss.read_text(errors="replace"), flush=True)
    else:
        print(f"[venus-ci] WARNING: No setup.iss recorded at {out_iss}", flush=True)
    return proc.returncode if proc.returncode is not None else 0


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--setup-exe", required=True, type=pathlib.Path)
    parser.add_argument("--iss", type=pathlib.Path, default=None)
    parser.add_argument("--log-dir", required=True, type=pathlib.Path)
    parser.add_argument("--timeout", type=int, default=1800)
    args = parser.parse_args()

    args.log_dir.mkdir(parents=True, exist_ok=True)
    if args.iss and args.iss.is_file():
        return _run_silent(args.setup_exe, args.iss, args.log_dir / "venus45_setup.log", args.timeout)
    return _drive_record_mode(args.setup_exe, args.log_dir / "venus45_setup.iss", args.log_dir, args.timeout)


if __name__ == "__main__":
    sys.exit(main())
