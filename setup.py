"""
One-time setup script — run this after installing requirements.
Sets up the database and copies .env.example to .env if not present.
"""
import shutil
from pathlib import Path

from database.db import init_db

BASE = Path(__file__).parent

def main():
    # Copy .env if not exists
    env_file = BASE / ".env"
    env_example = BASE / ".env.example"
    if not env_file.exists() and env_example.exists():
        shutil.copy(env_example, env_file)
        print(f"Created .env from .env.example — please fill in your API keys.")
    elif env_file.exists():
        print(".env already exists.")

    # Create output dirs
    for d in ["output/resumes", "output/cover_letters", "reports", "logs"]:
        (BASE / d).mkdir(parents=True, exist_ok=True)
    print("Output directories ready.")

    # Initialize database
    init_db()
    print("Database initialized: jobs.db")

    print("\nSetup complete! Next steps:")
    print("  1. Edit .env and add your ANTHROPIC_API_KEY and email credentials")
    print("  2. Run once:  python main.py --discover-only")
    print("  3. Run full:  python main.py")
    print("  4. Schedule:  python scheduler.py  (runs daily at 8am)")

if __name__ == "__main__":
    main()
