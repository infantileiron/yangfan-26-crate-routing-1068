import os
import tempfile

os.environ.setdefault("DATABASE_URL", "sqlite+pysqlite:///" + tempfile.mktemp(suffix=".db"))
os.environ.setdefault("REDIS_URL", "redis://127.0.0.1:6399/0")
os.environ.setdefault("JWT_SECRET", "test-secret-of-at-least-32-characters-long")
os.environ.setdefault("JWT_ISSUER", "test-issuer")
os.environ["ARTIFACTS_DIR"] = tempfile.mkdtemp()
os.environ["SEED_DEMO"] = "false"
