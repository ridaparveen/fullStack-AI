import os
import tempfile

# Tests run against a throwaway SQLite file with the offline mock LLM - no Postgres/API key needed.
_tmp = tempfile.mkdtemp()
os.environ["DATABASE_URL"] = f"sqlite:///{_tmp}/test.db"
os.environ["LLM_PROVIDER"] = "mock"
os.environ["CAMPAIGNS_FILE"] = os.path.join(os.path.dirname(__file__), "..", "data", "campaigns_raw.json")
