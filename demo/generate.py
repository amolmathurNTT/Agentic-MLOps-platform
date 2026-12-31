"""Creates the synthetic demo data. Same output every time: python -m demo.generate

cancel_date is a deliberate trap: it is only filled in once a customer has left.
"""
import csv
import io
import math
import random
from datetime import date, timedelta
from pathlib import Path

FOLDER = Path(__file__).parent
COLUMNS = ["customer_id", "signup_date", "plan", "monthly_usage", "support_tickets", "cancel_date", "churned"]
TODAY = date(2026, 12, 1)
PLANS = ["basic", "standard", "premium"]
FILES = {
    "churn.csv": dict(seed=42, rows=5000, first_id=1, usage=50, plan_mix=(50, 35, 15)),
    "drifted.csv": dict(seed=43, rows=1000, first_id=100_001, usage=32, plan_mix=(75, 20, 5)),
}


def make_csv(seed: int, rows: int, first_id: int, usage: float, plan_mix: tuple) -> str:
    rng, out = random.Random(seed), io.StringIO()
    writer = csv.writer(out, lineterminator="\n")
    writer.writerow(COLUMNS)
    for customer_id in range(first_id, first_id + rows):
        plan = rng.choices(PLANS, plan_mix)[0]
        days = rng.randint(60, 1500)
        used = max(0.0, rng.gauss(usage + 10 * PLANS.index(plan), 15))
        tickets = min(12, int(rng.expovariate(0.6)))
        score = -0.9 + 0.6 * tickets - 0.05 * (used - 50) - 0.5 * PLANS.index(plan) - 0.0008 * days
        churned = rng.random() < 1 / (1 + math.exp(-score))
        cancelled = TODAY - timedelta(days=rng.randint(1, 45)) if churned else ""
        writer.writerow([
            customer_id, TODAY - timedelta(days=days), plan,
            "" if rng.random() < 0.05 else f"{used:.1f}",
            "" if rng.random() < 0.02 else tickets,
            cancelled, int(churned)])
    return out.getvalue()


if __name__ == "__main__":
    for name, options in FILES.items():
        (FOLDER / name).write_text(make_csv(**options), encoding="utf-8", newline="\n")
        print(f"wrote demo/{name}")
