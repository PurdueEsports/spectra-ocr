"""Default locations shared by the reader, relay, operator panel and launcher.

Every path here is relative to the repository root unless a setting or
command-line flag overrides it.
"""
import hashlib
import json
import os
from pathlib import Path
import shutil


REPO = Path(__file__).resolve().parent.parent
TEMPLATES = REPO / "reader/templates"
# Third-party checkouts that `spectra.py setup` clones. Ignored by Git.
VENDOR = REPO / "vendor"

# VAL26 frontend fork, pinned to the commit the patch was prepared against.
VAL26_REPOSITORY = "https://github.com/nobiiVAL/Spectra-Frontend-VAL26.git"
VAL26_COMMIT = "3f82fd7b013f04ed84c2d20fece83f52ffd2560e"
VAL26_PATCH = REPO / "integrations/val26/observer-reader.patch"
FRONTEND_CHECKOUT = VENDOR / "Spectra-Frontend-VAL26"
FRONTEND_DIST = FRONTEND_CHECKOUT / "dist/spectra-frontend/browser"
ASSETS = FRONTEND_CHECKOUT / "public/assets"

# Spike icon from Live-Valorant-Overlay (MIT, see templates/spike.LICENSE).
SPIKE_TEMPLATE = TEMPLATES / "spike.png"

ROSTER = REPO / "roster.local.json"
OPERATOR_WORKSPACE = REPO / "captures/operator"
POSTGAME_OUTPUT = REPO / "captures/postgame"
POSTGAME_PAGE = REPO / "deploy/windows/postgame.html"
# Post-game renderer, artwork and colors.json (`spectra.py setup --postgame`).
POSTGAME_REPOSITORY = "https://github.com/ranamerp/val-image-generator.git"
POSTGAME_GENERATOR = VENDOR / "val-image-generator"

RELAY_PORT = 8765
PANEL_PORT = 8766
OVERLAY_PORT = 8080

# Default UB Mannheim install. Its installer doesn't add Tesseract to PATH.
WINDOWS_TESSERACT = Path(r"C:\Program Files\Tesseract-OCR")


def tesseract_executable(name="tesseract", library=None):
    """Find the Tesseract CLI on PATH, or on Windows beside its DLL.

    Returns ``name`` unchanged when neither has it, so the caller's error
    names what was asked for.
    """
    found = shutil.which(name)
    if found:
        return found
    if os.name == "nt" and name == "tesseract":
        beside = (Path(library).parent if library else WINDOWS_TESSERACT) / "tesseract.exe"
        if beside.is_file():
            return str(beside)
    return name


def patch_digest():
    """Hash the VAL26 patch, ignoring line-ending conversion by Git on Windows."""
    return hashlib.sha256(VAL26_PATCH.read_bytes().replace(b"\r\n", b"\n")).hexdigest()


def build_stamp(dist=FRONTEND_DIST):
    """The launcher records the patch it built next to the browser folder."""
    return Path(dist).parent / "spectra-ocr-build.json"


def frontend_build_status(dist=FRONTEND_DIST):
    """Return (ok, detail) for the overlay build that the panel serves."""
    dist = Path(dist)
    if not (dist / "index.html").is_file():
        return False, f"No overlay build at {dist}. Run `python spectra.py setup`."
    try:
        stamp = json.loads(build_stamp(dist).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return True, f"{dist} (built outside the launcher, so its patch version is unknown)"
    if stamp.get("patch") != patch_digest():
        return False, "The overlay was built from an older patch. Run `python spectra.py setup` to rebuild."
    return True, f"{dist} (built {stamp.get('built', 'at an unknown time')})"
