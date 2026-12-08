import asyncio
import inspect
import os
from pathlib import Path

from alembic import command
from alembic.config import Config

ROOT = Path(__file__).resolve().parent.parent
os.chdir(ROOT)

# Dedicated persistent database directory for GitHub Actions.
DATA_DIR = ROOT / ".ng-crawler-data"
DATA_DIR.mkdir(parents=True, exist_ok=True)

DATABASE_PATH = DATA_DIR / "ng-crawler.db"

os.environ["DATABASE_URL"] = f"sqlite:///{DATABASE_PATH}"

def initialize_database():
    print("Initializing crawler database...")
    config = Config(str(ROOT / "alembic.ini"))
    command.upgrade(config, "head")
    print("Database migrations completed.")

def main():
    initialize_database()

    from nicegram_crawler.orchestration import AutomaticReleasePipeline

    pipeline = AutomaticReleasePipeline()
    # Keep within Groq free-tier limits; process backlog gradually.
    result = pipeline.run_once(force=False, max_jobs=3)

    if inspect.isawaitable(result):
        result = asyncio.run(result)

    print("NG Crawler completed.")
    print(result)

if __name__ == "__main__":
    main()
