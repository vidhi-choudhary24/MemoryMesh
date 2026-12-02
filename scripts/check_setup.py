"""Check that everything is installed and configured.

Usage (from the project folder, with the virtual environment active):
    python scripts\\check_setup.py          # packages, database, settings
    python scripts\\check_setup.py --api    # also sends one tiny test request to Gemini
"""
import importlib
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))


def main():
    ok = True
    print(f"Python {sys.version.split()[0]}")
    if sys.version_info < (3, 10):
        print("  !! Python 3.10 or newer is required (3.12 recommended).")
        ok = False

    for package in ["streamlit", "dotenv", "requests", "networkx", "pandas", "pytest"]:
        try:
            module = importlib.import_module(package)
            print(f"  OK  {package} {getattr(module, '__version__', '')}")
        except ImportError:
            print(f"  !!  {package} is missing -> run: pip install -r requirements.txt")
            ok = False
    if not ok:
        return

    from memorymesh import config, db, llm

    conn = db.connect()
    tables = [r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table' "
                                         "AND name != 'sqlite_sequence' ORDER BY name")]
    print(f"Database: {config.DB_PATH}")
    print(f"  tables: {', '.join(tables)}")
    print(f"Extraction mode: {config.EXTRACTION_MODE}")
    print(f"Gemini model: {config.GEMINI_MODEL}")
    print(f"Gemini key set: {'yes' if llm.is_configured() else 'NO (rules mode will be used)'}")

    if "--api" in sys.argv:
        try:
            answer = llm.call_gemini('Reply with this JSON exactly: {"status": "ok"}', conn=None, as_json=True)
            print(f"Gemini test call: OK -> {answer}")
        except llm.LLMError as exc:
            print(f"Gemini test call FAILED: {exc}")
            print("  Check the key in .env, your internet connection, and the model name.")


if __name__ == "__main__":
    main()
