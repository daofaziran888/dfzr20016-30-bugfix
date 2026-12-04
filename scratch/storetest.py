import os, tempfile
os.environ["WORKBENCH_DB"] = tempfile.mktemp(suffix=".sqlite3")
import sys
sys.path.insert(0, "/workspace/backend")
from app.store import store
with store.edit("category"):
    rows = store.rows("category")
    print("in txn rows:", len(rows))
    rows.append({"id": 99, "x": 1})
print("after:", store.rows("category"))
import sqlite3
db = sqlite3.connect(os.environ["WORKBENCH_DB"])
print(db.execute("SELECT name, length(records) FROM modules").fetchall())
