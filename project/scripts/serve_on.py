"""Serve the CURA-X inference app on a chosen port with a chosen Groq key.

Usage: python serve_on.py <key-file> <port>
Same app as inference_server.py (imported, not modified); only key and port differ,
so two evaluations can run in parallel on separate keys without sharing rate limits.
"""
import os
import sys
from pathlib import Path

PROJECT = Path(r"C:\Users\sohan\Documents\CURA-main\project")
key = Path(sys.argv[1]).read_text(encoding="utf-8").strip()
port = int(sys.argv[2])

os.chdir(PROJECT)
sys.path.insert(0, str(PROJECT))
import cura.config  # noqa: E402,F401  (load_dotenv(override=True))

os.environ["GROQ_API_KEY"] = key

import uvicorn  # noqa: E402
import inference_server  # noqa: E402

uvicorn.run(inference_server.app, host="127.0.0.1", port=port)
