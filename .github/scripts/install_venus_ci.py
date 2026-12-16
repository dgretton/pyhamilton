"""Install VENUS 4.5 on a clean Windows CI runner.

Supports two modes:
1. Silent mode (when a recorded InstallShield response file exists):
   Runs `setup.exe /s /f1"<iss>" /f2"<log>"` and waits for completion.
2. Record / UI-automation mode (when no `.iss` exists yet):
   Runs `setup.exe /r /f1"<out_iss>"` and uses Win32 automation to drive every
   dialog owned by setup.exe (and its child processes) while recording
   `venus45_setup.iss` and saving dialog transcripts + screenshots.
"""

from __future__ import annotations

import argparse
import pathlib
import subprocess
import sys
import time


INSTALLER_PROC_NAMES = {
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
    "xlviewer.exe",
    "dotnetfx35.exe",
    "ndp452-kb2901907-x86-x64-allos-enu.exe",
    "ndp462-kb3151800-x86-x64-allos-enu.exe",
}

DIALOG_TITLE_KEYWORDS = (
    "venus",
    "microlab",
    "hamilton",
    "installshield",
    "setup",
    "question",
    "information",
    "warning",
    "error",
    "confirm",
    "sql server",
    "directx",
    "visual c++",
    "excel viewer",
    "windows security",
    "device driver",
    "driver software",
    "vector database",
    "database connection",
)


def _take_screenshot(out_dir: pathlib.Path, label: str) -> None:
    try:
        from PIL import ImageGrab

        out_dir.mkdir(parents=True, exist_ok=True)
        safe = "".join(c if c.isalnum() or c in "-_" else "_" for c in label)[:60]
        path = out_dir / f"{int(time.time())}_{safe}.png"
        ImageGrab.grab().save(path)
    except Exception as exc:
        print(f"[screenshot] skipped ({exc})", flush=True)


def _get_installer_pids(root_pid: int | None = None) -> set[int]:
    """Return PIDs of setup.exe, its descendants, and known installer helpers."""
    import psutil

    pids: set[int] = set()
    if root_pid is not None:
        try:
            root = psutil.Process(root_pid)
            pids.add(root.pid)
            for child in root.children(recursive=True):
                pids.add(child.pid)
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            pass

    for p in psutil.process_iter(["pid", "name"]):
        try:
            if (p.info["name"] or "").lower() in INSTALLER_PROC_NAMES:
                pids.add(p.info["pid"])
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            pass
    return pids


def _dismiss_known_popups() -> None:
    """Dismiss any out-of-band dialogs (like Vector Database Connection Settings) during silent install."""
    try:
        from pywinauto import Desktop

        desktop = Desktop(backend="win32")
        for w in desktop.windows(visible_only=True):
            try:
                title = (w.window_text() or "").strip()
                if "vector database" in title.lower():
                    _, buttons = _inspect_window(w)
                    for ch, bt, en in buttons:
                        if en and bt.replace("&", "").strip().lower() == "cancel":
                            print(f"[venus-ci] Dismissing popup {title!r} -> Cancel", flush=True)
                            ch.click()
                            return
            except Exception:
                continue
    except Exception:
        pass


def _run_silent(setup_exe: pathlib.Path, iss_path: pathlib.Path, log_path: pathlib.Path, timeout_s: int) -> int:
    cmd_str = f'"{setup_exe}" /s /f1"{iss_path}" /f2"{log_path}"'
    print(f"[venus-ci] Running silent InstallShield: {cmd_str}", flush=True)
    proc = subprocess.Popen(cmd_str, cwd=str(setup_exe.parent))
    start = time.time()
    while time.time() - start < timeout_s:
        _dismiss_known_popups()
        rc = proc.poll()
        if rc is not None:
            time.sleep(5)
            _dismiss_known_popups()
            remaining = _get_installer_pids() - {proc.pid}
            if not remaining:
                break
            print(f"[venus-ci] Waiting for child installer processes: {remaining}", flush=True)
        time.sleep(3)
    else:
        print("[venus-ci] ERROR: Silent VENUS install timed out!", flush=True)
        return 124

    if log_path.exists():
        print(f"[venus-ci] --- {log_path} ---", flush=True)
        print(log_path.read_text(errors="replace"), flush=True)
    else:
        print(f"[venus-ci] WARNING: Log file {log_path} was not created.", flush=True)
    return proc.returncode if proc.returncode is not None else 0


def _inspect_window(win):
    """Return (statics, buttons) for visible children of a Win32 window."""
    statics = []
    buttons = []
    for ch in win.children():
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
    return statics, buttons


def _pick_active_dialog(desktop, installer_pids: set[int]):
    """Pick the best actionable installer dialog (preferring dialogs with buttons)."""
    candidates = []
    for w in desktop.windows(visible_only=True):
        try:
            title = (w.window_text() or "").strip()
            cls = (w.class_name() or "").strip()
            pid = w.process_id()
            tl = title.lower()
            owned = pid in installer_pids
            title_match = any(k in tl for k in DIALOG_TITLE_KEYWORDS)
            if not owned and not title_match:
                continue
            # Skip InstallShield full-screen blue backdrop window
            if cls == "InstallShield_Win":
                continue
            statics, buttons = _inspect_window(w)
            enabled_btns = [b for b in buttons if b[2]]
            if not enabled_btns:
                continue
            # Skip progress-bar windows whose only enabled button is Cancel
            btn_names = {b[1].replace("&", "").strip().lower() for b in enabled_btns}
            if btn_names == {"cancel"}:
                continue
            # Prefer non-progress actionable dialogs (and owned processes)
            score = (
                2 if owned else 1,
                2 if cls == "#32770" else 1,
                len(enabled_btns),
            )
            candidates.append((score, w, title, cls, pid, statics, buttons))
        except Exception:
            continue

    if not candidates:
        return None
    candidates.sort(key=lambda item: item[0], reverse=True)
    return candidates[0][1:]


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
    no_dialog_ticks = 0

    def norm(s: str) -> str:
        return s.replace("&", "").replace(">", "").replace("<", "").strip().lower()

    while time.time() - start < timeout_s:
        inst_pids = _get_installer_pids(proc.pid)
        if proc.poll() is not None:
            time.sleep(5)
            inst_pids = _get_installer_pids(None)
            if not inst_pids:
                print(f"[venus-ci] setup.exe exited with code {proc.returncode}", flush=True)
                break

        try:
            picked = _pick_active_dialog(desktop, inst_pids)
        except Exception as exc:
            print(f"[venus-ci] window enum error: {exc}", flush=True)
            time.sleep(2)
            continue

        if picked is None:
            no_dialog_ticks += 1
            if no_dialog_ticks % 15 == 0:
                elapsed = int(time.time() - start)
                print(f"[venus-ci] Waiting for dialog ({elapsed}s elapsed, active_pids={sorted(inst_pids)})...", flush=True)
                _take_screenshot(screenshots_dir, f"nodlg_{elapsed}s")
            time.sleep(2)
            continue

        no_dialog_ticks = 0
        target_win, title, cls, pid, statics, buttons = picked

        try:
            sig = (title, cls, tuple(statics[:4]), tuple((t, e) for _, t, e in buttons))
            if sig != last_sig:
                step_idx += 1
                last_sig = sig
                same_sig_count = 0
                print(f"\n[venus-ci] === Dialog #{step_idx}: {title!r} (cls={cls}, pid={pid}) ===", flush=True)
                for st in statics[:10]:
                    print(f"  [text] {' | '.join(st.splitlines())[:220]}", flush=True)
                for _, bt, en in buttons:
                    print(f"  [btn]  {bt!r} (enabled={en})", flush=True)
                _take_screenshot(screenshots_dir, f"{step_idx:02d}_{title}")
            else:
                same_sig_count += 1
                if same_sig_count % 15 == 0:
                    print(f"[venus-ci] Still on dialog {title!r} ({same_sig_count * 2}s)...", flush=True)
                    _take_screenshot(screenshots_dir, f"{step_idx:02d}_wait_{same_sig_count}")
                # If a dialog with enabled buttons hasn't changed after 45 iterations (~90s) and isn't a progress bar, fail fast
                if same_sig_count >= 45 and not any("cancel" == norm(bt) and len(buttons) == 1 for _, bt, _ in buttons):
                    print(f"[venus-ci] ERROR: Unhandled dialog {title!r} stalled for 90s!", flush=True)
                    _take_screenshot(screenshots_dir, f"{step_idx:02d}_stalled")
                    return 125

            clicked = False
            all_text = " ".join(statics).lower()

            # 1. License acceptance radio/checkbox
            for ch, bt, en in buttons:
                if not en:
                    continue
                nb = norm(bt)
                if ("i accept" in nb or "accept the terms" in nb) and "do not" not in nb:
                    try:
                        if ch.get_check_state() == 0:
                            print(f"  -> selecting license acceptance {bt!r}", flush=True)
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

            # 2b. On Prerequisite Installation Error dialog, select "Continue Setup" radio before OK
            if "prerequisite installation error" in title.lower():
                for ch, bt, en in buttons:
                    if not en:
                        continue
                    nb = norm(bt)
                    if "continue setup" in nb:
                        try:
                            if ch.get_check_state() == 0:
                                print(f"  -> selecting {bt!r}", flush=True)
                                ch.click()
                                clicked = True
                                break
                        except Exception:
                            pass
                if clicked:
                    time.sleep(1)
                    continue

            # 3. Handle special prompts safely (never reboot the CI VM, skip bundled SQL Server 2014 Express)
            is_reboot_prompt = any(k in all_text for k in ("restart your computer", "reboot", "restart now"))
            is_cancel_prompt = "cancel" in all_text and "exit setup" in all_text
            is_sql_prompt = ("sql server" in all_text or "for hamilton" in all_text) and "would you like to install" in all_text
            is_vector_db_dlg = "vector database" in title.lower()

            if is_vector_db_dlg:
                preferred = ["cancel", "ok", "close"]
            elif is_reboot_prompt or is_cancel_prompt or is_sql_prompt:
                preferred = ["no", "finish", "ok", "later"]
            else:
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

            for want in preferred:
                for ch, bt, en in buttons:
                    if not en:
                        continue
                    nb = norm(bt)
                    if nb == want or (want == "next" and nb.startswith("next")):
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
    parser.add_argument("--timeout", type=int, default=600)
    args = parser.parse_args()

    args.log_dir.mkdir(parents=True, exist_ok=True)
    if args.iss and args.iss.is_file():
        return _run_silent(args.setup_exe, args.iss, args.log_dir / "venus45_setup.log", args.timeout)
    return _drive_record_mode(args.setup_exe, args.log_dir / "venus45_setup.iss", args.log_dir, args.timeout)


if __name__ == "__main__":
    sys.exit(main())
