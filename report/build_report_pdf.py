# report/build_report_pdf.py
import os
import shutil
import subprocess
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent
HTML_PATH = BASE_DIR / "report.html"
PDF_PATH = BASE_DIR / "AutonLabs_Shield_Technical_Report.pdf"

CHROME_CANDIDATES = [
    "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
    "/Applications/Brave Browser.app/Contents/MacOS/Brave Browser",
    "/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge",
    shutil.which("google-chrome"),
    shutil.which("chromium"),
]


def find_browser() -> str:
    for path in CHROME_CANDIDATES:
        if path and os.path.exists(path):
            return path
    raise FileNotFoundError(
        "Chrome/Chromium not found. Install Google Chrome or open report.html and Print -> Save as PDF."
    )


def build_pdf():
    browser = find_browser()
    cmd = [
        browser,
        "--headless",
        "--disable-gpu",
        "--no-pdf-header-footer",
        f"--print-to-pdf={PDF_PATH}",
        HTML_PATH.as_uri(),
    ]
    print(f"Rendering {HTML_PATH.name} -> {PDF_PATH.name}...")
    subprocess.run(cmd, check=True)
    print(f"Done! Saved PDF at: {PDF_PATH}")


if __name__ == "__main__":
    build_pdf()