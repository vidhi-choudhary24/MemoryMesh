"""Settings for MemoryMesh, read from the .env file in the project folder.

Nothing secret is written in this file. Your API key lives only in .env,
which is listed in .gitignore so it never reaches GitHub.
"""
import os
from pathlib import Path

from dotenv import load_dotenv

# The project folder (the one that contains app.py)
ROOT = Path(__file__).resolve().parent.parent

load_dotenv(ROOT / ".env")

# Google Gemini API key from https://aistudio.google.com/apikey
GEMINI_API_KEY = os.getenv("GEMINI_API_KEY", "").strip()

# Model name. Change it in .env if Google renames or retires it.
GEMINI_MODEL = os.getenv("GEMINI_MODEL", "gemini-3.5-flash-lite").strip()

# Where the SQLite database file is stored
DB_PATH = Path(os.getenv("MEMORYMESH_DB", str(ROOT / "data" / "memorymesh.db")))

# How facts are pulled out of text:
#   auto  = try the AI first, fall back to simple rules if the AI is unavailable
#   llm   = AI only (show an error if the AI is unavailable)
#   rules = simple rules only (no internet needed, only understands simple sentences)
EXTRACTION_MODE = os.getenv("EXTRACTION_MODE", "auto").strip().lower()
