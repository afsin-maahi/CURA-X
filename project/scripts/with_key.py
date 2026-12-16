"""Run a project script with the Groq key from a key file, without touching .env.

cura.config calls load_dotenv(override=True), so .env always beats real
environment variables. This wrapper imports cura.config first (which loads
.env), then replaces GROQ_API_KEY in os.environ, then runs the target script.

Usage: python with_key.py <key-file> <script.py> [args...]
"""
import os
import runpy
import sys
from pathlib import Path

PROJECT = Path(r"C:\Users\sohan\Documents\CURA-main\project")

key_file, script, *rest = sys.argv[1:]
key = Path(key_file).read_text(encoding="utf-8").strip()

os.chdir(PROJECT)
sys.path.insert(0, str(PROJECT))
import cura.config  # noqa: E402,F401  (runs load_dotenv(override=True))

os.environ["GROQ_API_KEY"] = key

script_path = Path(script)
if not script_path.is_absolute():
    script_path = PROJECT / script_path
sys.argv = [str(script_path), *rest]
sys.path.insert(0, str(script_path.parent))
runpy.run_path(str(script_path), run_name="__main__")
