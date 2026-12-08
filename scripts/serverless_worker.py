import os
import inspect
from pathlib import Path

# Persistent SQLite database location.
data_dir = Path(".ng-crawler-data")
data_dir.mkdir(exist_ok=True)

os.environ.setdefault(
    "DATABASE_URL",
    f"sqlite:///{(data_dir / 'ng-crawler.db').resolve()}"
)

from nicegram_crawler.orchestration import AutomaticReleasePipeline

def main():
    pipeline = AutomaticReleasePipeline()
    result = pipeline.run_once(force=False, max_jobs=10)

    if inspect.isawaitable(result):
        import asyncio
        result = asyncio.run(result)

    print("NG Crawler completed.")
    print(result)

if __name__ == "__main__":
    main()
