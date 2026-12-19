import os, sys
sys.path.insert(0, os.getcwd())
from backend.storage.db import database
with database() as conn:
    conn.execute("UPDATE app_session SET memory_markdown_path=? WHERE id=1", (os.path.join(os.path.dirname(os.environ["FRAMEDIRECTOR_DB"]), "memory-mirror.md"),))
