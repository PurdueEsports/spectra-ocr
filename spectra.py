#!/usr/bin/env python3
"""Spectra OCR launcher.

    python spectra.py setup     install dependencies and build the VAL26 overlay
    python spectra.py start     open the operator panel (reader, relay, vMix server)
    python spectra.py doctor    check this PC's setup without starting anything
    python spectra.py demo      preview the overlay with a scripted mock match
    python spectra.py replay    run the reader on a recording and save its events
    python spectra.py test      run the automated tests

Uses only the standard library, so it runs with any Python 3.10+ before the
virtual environment exists. Commands that need OpenCV run under `.venv`.
"""
import argparse
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys

REPO = Path(__file__).resolve().parent
sys.path.insert(0, str(REPO / "reader"))
import project  # noqa: E402  (stdlib only)

WINDOWS = os.name == "nt"
VENV = REPO / ".venv"
VENV_PYTHON = VENV / ("Scripts/python.exe" if WINDOWS else "bin/python")
DEMO = REPO / "demo"
READER_FLAGS = ["--round-wins", "--health-bars", "--kill-names"]


class SetupError(Exception):
    pass


def say(message=""):
    print(message, flush=True)


def run(command, **options):
    say("  > " + " ".join(str(part) for part in command))
    result = subprocess.run([str(part) for part in command], **options)
    if result.returncode:
        raise SetupError(f"Command failed with exit code {result.returncode}")
    return result


def call(command, **options):
    """Run a long-lived child that handles Ctrl+C itself, as the panel does."""
    process = subprocess.Popen([str(part) for part in command], **options)
    interrupted = False
    while True:
        try:
            return process.wait()
        except KeyboardInterrupt:
            # The console sent the same Ctrl+C to the child. Give it time to
            # stop the reader cleanly; a second Ctrl+C ends it.
            if interrupted:
                process.terminate()
            interrupted = True


def runtime_python(args):
    """The interpreter with the reader's dependencies."""
    if args.python:
        return Path(args.python)
    if VENV_PYTHON.is_file():
        return VENV_PYTHON
    raise SetupError("No .venv found. Run `python spectra.py setup` first, or pass --python.")


def git(*arguments, check=True, quiet=False, binary=False):
    git_path = shutil.which("git")
    if not git_path:
        raise SetupError("Git is not on PATH. Install Git for Windows"
                         + (f" (`{winget_command('Git')}`)" if WINDOWS else "") + ", then open a new terminal.")
    command = [git_path, *map(str, arguments)]
    if not quiet:
        say("  > git " + " ".join(map(str, arguments)))
    # Git writes UTF-8; Windows would otherwise decode it with the ANSI code page.
    text = {} if binary else {"encoding": "utf-8", "errors": "replace"}
    result = subprocess.run(command, capture_output=quiet, **text)
    if check and result.returncode:
        raise SetupError(f"git {arguments[0]} failed with exit code {result.returncode}")
    return result


def find_npm(args):
    # On Windows, subprocess only finds npm.cmd through a full path.
    npm = shutil.which(args.npm or "npm") or args.npm
    if not npm:
        hint = (" If you use fnm, run `fnm env --use-on-cd | Out-String | Invoke-Expression` "
                "in this PowerShell first." if WINDOWS else "")
        install = f" (`{winget_command('Node.js LTS')}`)" if WINDOWS else ""
        raise SetupError(f"npm is not on PATH. Install Node.js LTS{install}, or pass --npm." + hint)
    return npm


# ---------------------------------------------------------------- prerequisites

# What setup can install with winget on Windows: the package and the folder
# its installer uses. Tesseract's installer doesn't add itself to PATH.
WINGET_PACKAGES = {
    "Git": ("Git.Git", Path(r"C:\Program Files\Git\cmd")),
    "Node.js LTS": ("OpenJS.NodeJS.LTS", Path(r"C:\Program Files\nodejs")),
    "Tesseract OCR": ("UB-Mannheim.TesseractOCR", project.WINDOWS_TESSERACT),
}


def winget_command(name):
    return f"winget install -e --id {WINGET_PACKAGES[name][0]} --source winget"


def refresh_path():
    """Add the saved PATH and the installers' folders to this process's PATH.

    A terminal keeps the PATH it started with, so a program installed since
    then (by winget here, or by hand) would otherwise need a new terminal.
    """
    if not WINDOWS:
        return
    import winreg
    entries = os.environ.get("PATH", "").split(os.pathsep)
    for root, key in ((winreg.HKEY_LOCAL_MACHINE, r"SYSTEM\CurrentControlSet\Control\Session Manager\Environment"),
                      (winreg.HKEY_CURRENT_USER, "Environment")):
        try:
            with winreg.OpenKey(root, key) as handle:
                entries += os.path.expandvars(winreg.QueryValueEx(handle, "Path")[0]).split(os.pathsep)
        except OSError:
            pass
    entries += [str(folder) for _, folder in WINGET_PACKAGES.values() if folder.is_dir()]
    os.environ["PATH"] = os.pathsep.join(dict.fromkeys(entry for entry in entries if entry))


def saved_tesseract_paths():
    """The Tesseract paths saved in the operator panel, or the installer's defaults."""
    settings = project.OPERATOR_WORKSPACE / "settings.json"
    saved = json.loads(settings.read_text(encoding="utf-8")) if settings.is_file() else {}
    return {"tesseract_library": saved.get("tesseract_library",
                                            str(project.WINDOWS_TESSERACT / "libtesseract-5.dll")),
            "tessdata": saved.get("tessdata", str(project.WINDOWS_TESSERACT / "tessdata"))}


def installed(name, args):
    if name == "Git":
        return bool(shutil.which("git"))
    if name == "Node.js LTS":
        return bool(shutil.which(args.npm or "npm"))
    library = saved_tesseract_paths()["tesseract_library"]
    return bool(library and Path(library).is_file() or shutil.which("tesseract"))


def confirm(question, assume_yes):
    if assume_yes:
        return True
    if not sys.stdin.isatty():
        return False
    try:
        answer = input(f"  {question} [Y/n] ").strip().lower()
    except EOFError:
        return False
    return answer in ("", "y", "yes")


def install_missing(args, needed):
    """Offer to install missing programs with winget. Windows only."""
    missing = [name for name in needed if not installed(name, args)]
    if not WINDOWS or not missing:
        return
    say("Prerequisites")
    winget = shutil.which("winget")
    for name in missing:
        command = winget_command(name)
        if not winget:
            say(f"  missing: {name}. Install it by hand, or install App Installer from the "
                f"Microsoft Store and run `{command}`.")
            continue
        if not confirm(f"{name} is missing. Install it with winget?", args.yes):
            say(f"  skipped: {name}. To install it later, run `{command}`.")
            continue
        try:
            run([winget, *command.split()[1:], "--accept-package-agreements", "--accept-source-agreements"])
        except SetupError as error:
            # winget also exits nonzero when the package is already installed.
            say(f"  winget: {error}")
        refresh_path()
        if installed(name, args):
            say(f"  ok: {name}")
        else:
            say(f"  {name} still isn't found. Open a new terminal and rerun setup.")


# ---------------------------------------------------------------- setup


def setup_python(args):
    say("Python environment")
    if not VENV_PYTHON.is_file():
        run([sys.executable, "-m", "venv", VENV])
    run([VENV_PYTHON, "-m", "pip", "install", "--disable-pip-version-check", "-q", "-r",
         REPO / "requirements.txt"])
    if args.postgame:
        run([VENV_PYTHON, "-m", "pip", "install", "--disable-pip-version-check", "-q", "-r",
             REPO / "requirements-postgame.txt"])
    say(f"  ok: {VENV_PYTHON}")


def patch_files():
    lines = project.VAL26_PATCH.read_text(encoding="utf-8").splitlines()
    return {line.split(" b/", 1)[1] for line in lines if line.startswith("diff --git ")}


def changed_files(checkout):
    """Tracked changes and untracked files in the checkout, relative to HEAD."""
    result = git("-C", checkout, "status", "--porcelain", "-uall", check=False, quiet=True)
    return {line[3:].strip('"') for line in result.stdout.splitlines() if line.strip()}


def patch_state(checkout):
    """Return the observer-reader patch state in the checkout.

    'applied' or 'clean' (ready to apply); 'outdated' when only the patch's
    files differ from the pinned commit, as after pulling a newer patch;
    'conflict' when other files are edited too; 'broken' when the checkout
    is unmodified and the patch still doesn't apply.
    """
    patch = project.VAL26_PATCH
    if git("-C", checkout, "apply", "--reverse", "--check", patch, check=False, quiet=True).returncode == 0:
        return "applied"
    if git("-C", checkout, "apply", "--check", patch, check=False, quiet=True).returncode == 0:
        return "clean"
    changed = changed_files(checkout)
    if not changed:
        return "broken"
    return "outdated" if changed and changed <= patch_files() else "conflict"


def reset_patch_files(checkout):
    """Return the patch's files to the pinned commit, keeping a backup diff."""
    files = sorted(changed_files(checkout) & patch_files())
    backup = checkout.with_name(checkout.name + ".before-reset.patch")
    git("-C", checkout, "add", "--intent-to-add", "--", *files, quiet=True)
    diff = git("-C", checkout, "diff", "HEAD", "--", *files, quiet=True, binary=True).stdout
    backup.write_bytes(diff)
    say(f"  saved the previous changes to {backup}")
    git("-C", checkout, "reset", "-q", "--", *files)
    for name in files:
        if git("-C", checkout, "cat-file", "-e", f"HEAD:{name}", check=False, quiet=True).returncode == 0:
            git("-C", checkout, "checkout", "HEAD", "--", name, quiet=True)
        else:
            (checkout / name).unlink(missing_ok=True)


def checkout_commit(checkout):
    result = git("-C", checkout, "rev-parse", "HEAD", check=False, quiet=True)
    return result.stdout.strip() if result.returncode == 0 else None


def overlay_current(args):
    dist = project.FRONTEND_DIST
    built, _ = project.frontend_build_status(dist)
    return built and project.build_stamp(dist).is_file() and not args.rebuild


def setup_frontend(args):
    checkout, dist = project.FRONTEND_CHECKOUT, project.FRONTEND_DIST
    say("VAL26 overlay")
    if not (checkout / ".git").exists():
        checkout.parent.mkdir(parents=True, exist_ok=True)
        git("clone", project.VAL26_REPOSITORY, checkout)
        git("-C", checkout, "-c", "advice.detachedHead=false", "checkout", project.VAL26_COMMIT)
    commit = checkout_commit(checkout)
    if commit != project.VAL26_COMMIT:
        raise SetupError(f"{checkout} is at {commit}, not the pinned {project.VAL26_COMMIT[:12]}. "
                         "Check out the pinned commit, or move that checkout aside and rerun setup.")
    state = patch_state(checkout)
    if state == "outdated" and args.update_patch:
        reset_patch_files(checkout)
        state = patch_state(checkout)
    if state == "clean":
        git("-C", checkout, "apply", project.VAL26_PATCH)
    elif state == "outdated":
        raise SetupError(f"{checkout} has a different version of {project.VAL26_PATCH.name} applied. "
                         "Rerun with --update-patch to replace it. That resets the patched files, after "
                         "saving their current diff next to the checkout.")
    elif state == "conflict":
        raise SetupError(f"{project.VAL26_PATCH.name} doesn't apply to {checkout}, which has edits outside "
                         "the patch's files. If you're developing the overlay there, regenerate the patch "
                         "(see AGENTS.md). Otherwise save any work, run `git checkout -- .` and "
                         "`git clean -fd` in it, and rerun setup.")
    elif state == "broken":
        raise SetupError(f"{project.VAL26_PATCH} doesn't apply to the unmodified pinned commit. If Git "
                         "converted its line endings to CRLF, delete it and run `git checkout -- "
                         "integrations/val26/observer-reader.patch`. Otherwise regenerate it (see AGENTS.md).")
    say("  ok: patch applied")

    if overlay_current(args):
        say(f"  ok: overlay already built from this patch ({dist})")
        return
    npm = find_npm(args)
    if args.reinstall or not (checkout / "node_modules").is_dir():
        # This revision's lockfile is out of sync with package.json.
        run([npm, "install", "--package-lock=false", "--no-audit", "--no-fund"], cwd=checkout)
    config = dist / "assets/config/config.json"
    custom = None
    if config.is_file():
        source = checkout / "public/assets/config/config.json"
        text = config.read_bytes()
        if not source.is_file() or source.read_bytes() != text:
            custom = text
    run([npm, "run", "build"], cwd=checkout)
    if custom is not None:
        # The build replaces dist; keep the Spectra endpoints set there for this show.
        config.write_bytes(custom)
        say(f"  kept your edited {config.relative_to(REPO)}")
    project.build_stamp(dist).write_text(json.dumps({
        "patch": project.patch_digest(),
        "commit": project.VAL26_COMMIT,
        "built": datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds"),
    }, indent=2) + "\n", encoding="utf-8")
    say(f"  ok: built {dist}")


def setup_roster():
    if project.ROSTER.exists():
        return
    shutil.copyfile(REPO / "examples/roster.json", project.ROSTER)
    say(f"Created {project.ROSTER.name} from the example. Enter the match roster in HUD order, "
        "or fill it from an agent-select screenshot in the panel.")


def setup_postgame():
    """Clone val-image-generator, whose renderer and artwork draw the graphic."""
    generator = project.POSTGAME_GENERATOR
    say("Post-game generator")
    if not (generator / ".git").exists():
        generator.parent.mkdir(parents=True, exist_ok=True)
        git("clone", "--depth", "1", project.POSTGAME_REPOSITORY, generator)
    say(f"  ok: {generator}")


def command_setup(args):
    if sys.version_info < (3, 10):
        raise SetupError("Use Python 3.10 or newer (3.12 is recommended on Windows).")
    needed = ["Tesseract OCR"]
    if not args.skip_frontend or args.postgame:
        needed.insert(0, "Git")
    if not args.skip_frontend and not overlay_current(args):
        needed.insert(1, "Node.js LTS")
    install_missing(args, needed)
    if not args.skip_python:
        setup_python(args)
    if not args.skip_frontend:
        setup_frontend(args)
    if args.postgame:
        setup_postgame()
    setup_roster()
    say()
    say("Setup complete. Next: python spectra.py start")


# ---------------------------------------------------------------- other commands


def command_start(args):
    command = [runtime_python(args), REPO / "reader/operator_panel.py", "--port", args.port]
    if args.workspace:
        command += ["--workspace", args.workspace]
    if not args.no_browser:
        command.append("--open")
    return call(command)


def command_doctor(args):
    failures = 0

    def report(label, ok, detail):
        nonlocal failures
        failures += not ok
        say(f"  [{'ok' if ok else 'FAIL'}] {label}: {detail}")

    say("Launcher")
    report("Python environment", VENV_PYTHON.is_file() or bool(args.python),
           args.python or (VENV_PYTHON if VENV_PYTHON.is_file() else "missing; run `python spectra.py setup`"))
    git_path = shutil.which("git")
    offer = "; `python spectra.py setup` can install it with winget" if WINDOWS else ""
    report("Git", bool(git_path), git_path or "not on PATH" + offer)
    npm = shutil.which(args.npm or "npm")
    report("npm", bool(npm), npm or f"{args.npm or 'npm'} not found (only needed to build the overlay){offer}")
    checkout = project.FRONTEND_CHECKOUT
    if not (checkout / ".git").exists():
        report("VAL26 checkout", False, f"missing {checkout}; run `python spectra.py setup`")
    elif git_path:
        commit = checkout_commit(checkout)
        report("VAL26 checkout", commit == project.VAL26_COMMIT, f"{checkout} at {(commit or '?')[:12]}")
        state = patch_state(checkout)
        report("Observer-reader patch", state == "applied",
               {"applied": "applied", "clean": "not applied; run setup",
                "outdated": "an older version is applied; run `python spectra.py setup --update-patch`",
                "conflict": "conflicts with other edits in the checkout",
                "broken": "doesn't apply to the pinned commit; check its line endings"}[state])
    say()
    say("Operator panel checks")
    try:
        python = runtime_python(args)
    except SetupError as error:
        report("Panel checks", False, error)
        return 1
    command = [python, REPO / "reader/operator_panel.py", "--check"]
    if args.workspace:
        command += ["--workspace", args.workspace]
    code = call(command)
    return 1 if failures or code else 0


def command_demo(args):
    node = shutil.which("node")
    if not node:
        raise SetupError("Node.js is not on PATH.")
    if not (project.FRONTEND_DIST / "index.html").is_file():
        raise SetupError("Build the overlay first with `python spectra.py setup`.")
    if not (DEMO / "node_modules").is_dir():
        run([find_npm(args), "ci", "--no-audit", "--no-fund"], cwd=DEMO)
    env = dict(os.environ)
    if args.relay_port:
        env["SPECTRA_RELAY_PORT"] = str(args.relay_port)
    return call([node, DEMO / "server.cjs", project.FRONTEND_CHECKOUT, args.port], env=env)


def tesseract_flags(reader_args):
    """On Windows, use the Tesseract paths saved in the operator panel."""
    if not WINDOWS:
        return []
    flags = []
    for key, value in saved_tesseract_paths().items():
        flag = "--" + key.replace("_", "-")
        if value and flag not in reader_args:
            flags += [flag, value]
    return flags


def command_replay(args):
    command = [runtime_python(args), REPO / "reader/live_broadcast_reader.py", Path(args.video).resolve(),
               *READER_FLAGS, *tesseract_flags(args.reader_args), *args.reader_args]
    if not Path(args.video).is_file():
        raise SetupError(f"No such recording: {args.video}")
    output = open(args.out, "w", encoding="utf-8", newline="\n") if args.out else None
    try:
        env = dict(os.environ, PYTHONUTF8="1")
        return call(command, stdout=output, env=env)
    finally:
        if output:
            output.close()
            say(f"Saved events to {args.out}. Serve them with "
                f"`python reader/reader_relay.py --replay {args.out}`.")


def command_test(args):
    return call([runtime_python(args), "-m", "unittest", "discover", "-s", "tests", "-t", ".",
                 *(["-v"] if args.verbose else [])], cwd=REPO)


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--python", help="interpreter with the reader dependencies (default: .venv)")
    parser.add_argument("--npm", help="npm executable (default: from PATH)")
    commands = parser.add_subparsers(dest="command", required=True, metavar="COMMAND")

    setup = commands.add_parser("setup", help="install dependencies and build the VAL26 overlay")
    setup.add_argument("--postgame", action="store_true", help="also set up post-game graphics (Pillow, requests and val-image-generator)")
    setup.add_argument("--skip-python", action="store_true", help="leave .venv alone")
    setup.add_argument("--skip-frontend", action="store_true", help="leave the VAL26 checkout alone")
    setup.add_argument("--rebuild", action="store_true", help="rebuild the overlay even if it is current")
    setup.add_argument("--reinstall", action="store_true", help="rerun npm install before building")
    setup.add_argument("--update-patch", action="store_true",
                       help="replace an older observer-reader patch in the VAL26 checkout")
    setup.add_argument("-y", "--yes", action="store_true",
                       help="install missing Git, Node.js or Tesseract with winget without asking (Windows)")
    setup.set_defaults(handler=command_setup)

    start = commands.add_parser("start", help="open the operator panel")
    start.add_argument("--port", type=int, default=project.PANEL_PORT)
    start.add_argument("--workspace", help="settings folder (default: captures/operator)")
    start.add_argument("--no-browser", action="store_true", help="don't open the panel in a browser")
    start.set_defaults(handler=command_start)

    doctor = commands.add_parser("doctor", help="check this PC's setup")
    doctor.add_argument("--workspace", help="settings folder (default: captures/operator)")
    doctor.set_defaults(handler=command_doctor)

    demo = commands.add_parser("demo", help="preview the overlay with a mock Spectra match")
    demo.add_argument("--port", type=int, default=48765)
    demo.add_argument("--relay-port", type=int, help="stream a running relay instead of the scripted events")
    demo.set_defaults(handler=command_demo)

    replay = commands.add_parser("replay", help="run the reader on a recording",
                                 description="Run the reader with the panel's detectors on a recording. "
                                 "Other flags pass through to reader/live_broadcast_reader.py.")
    replay.add_argument("video")
    replay.add_argument("--out", help="write the JSONL events here instead of stdout")
    replay.set_defaults(handler=command_replay)

    test = commands.add_parser("test", help="run the automated tests")
    test.add_argument("-v", "--verbose", action="store_true")
    test.set_defaults(handler=command_test)

    args, extra = parser.parse_known_args()
    if extra and args.command != "replay":
        parser.error("unrecognized arguments: " + " ".join(extra))
    args.reader_args = [part for part in extra if part != "--"]
    refresh_path()
    try:
        sys.exit(args.handler(args) or 0)
    except SetupError as error:
        sys.exit(f"error: {error}")
    except KeyboardInterrupt:
        sys.exit(130)


if __name__ == "__main__":
    main()
