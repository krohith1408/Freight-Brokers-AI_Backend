#!/usr/bin/env python3
"""Seed Shared Truck Freight simulator data into the database."""
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.database import SessionLocal, init_db
from app.routers.shared_truck import seed_shared_truck_simulator_route


def main():
    init_db()
    with SessionLocal() as db:
        res = seed_shared_truck_simulator_route(db)
        print("Shared Truck Simulator Seed:", res)


if __name__ == "__main__":
    main()
