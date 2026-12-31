"""Builds the standalone Windows desktop package (PyInstaller --onedir + zip)."""
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
APP_NAME = "BOMCostOptimizer"
DIST_DIR = ROOT / "dist"
BUILD_DIR = ROOT / "build"
ZIP_OUT = DIST_DIR / "BOM_Cost_Optimizer_Windows"


def main() -> None:
    try:
        import PyInstaller  # noqa: F401
    except ImportError:
        print("PyInstaller is not installed. Run: pip install pyinstaller playwright")
        sys.exit(1)

    for path in (DIST_DIR, BUILD_DIR):
        if path.exists():
            shutil.rmtree(path)

    # Data files needed at runtime inside the bundle
    datas = [
        (ROOT / "app.py", "."),
        (ROOT / "config.py", "."),
        (ROOT / "models.py", "."),
        (ROOT / "optimizer.py", "."),
        (ROOT / "diagnostics.py", "."),
        (ROOT / "scrapers", "scrapers"),
        (ROOT / "assets", "assets"),
        (ROOT / ".streamlit", ".streamlit"),
    ]

    ico_path = ROOT / "assets" / "app.ico"
    cmd = [
        sys.executable,
        "-m",
        "PyInstaller",
        "--noconfirm",
        "--clean",
        "--onedir",
        "--console",
        "--name", APP_NAME,
        *(["--icon", str(ico_path)] if ico_path.exists() else []),
        "--collect-all", "streamlit",
        "--collect-all", "pulp",
        "--collect-data", "playwright",
        "--collect-submodules", "scipy.optimize",
        "--collect-submodules", "scipy.sparse",
        "--hidden-import", "openpyxl",
        "--hidden-import", "httpx",
        "--hidden-import", "bs4",
        "--hidden-import", "playwright.sync_api",
    ]
    # Exclude heavy unrelated packages that may exist in a global Python environment
    for mod in (
        "torch",
        "torchvision",
        "torchaudio",
        "tensorflow",
        "llvmlite",
        "numba",
        "matplotlib",
        "sympy",
        "sklearn",
        "cv2",
        "IPython",
        "jupyter",
        "notebook",
        "pytest",
        "tkinter",
    ):
        cmd += ["--exclude-module", mod]
    for src, dest in datas:
        cmd += ["--add-data", f"{src};{dest}"]
    cmd.append(str(ROOT / "desktop_launcher.py"))

    print("Running:", " ".join(cmd))
    subprocess.run(cmd, check=True, cwd=ROOT)

    app_folder = DIST_DIR / APP_NAME
    # Add a quick user-facing README inside the zip
    (app_folder / "README_FIRST.txt").write_text(
        "Electronic Component BOM Optimizer - Silicon Pen\n"
        "=================================================\n\n"
        "1. Double-click BOMCostOptimizer.exe to launch.\n"
        "2. If Windows shows 'Windows protected your PC' (unsigned app),\n"
        "   click 'More info' -> 'Run anyway'.\n"
        "3. Your browser opens automatically. Keep the console window open\n"
        "   while using the app, and close it when you are done.\n"
        "4. Uses your installed Microsoft Edge or Google Chrome for\n"
        "   JS-rendered stores like Robu.in (no extra download needed).\n"
        "5. Always cross-check every part, value, pack size, stock, and\n"
        "   price on each store before placing an order.\n",
        encoding="utf-8",
    )

    zip_file = shutil.make_archive(str(ZIP_OUT), "zip", root_dir=DIST_DIR, base_dir=APP_NAME)
    print(f"\nBuild complete! Upload this file to GitHub Releases:\n  {zip_file}")


if __name__ == "__main__":
    main()
