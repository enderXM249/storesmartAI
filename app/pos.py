"""POS ingestion + visitor<->purchase correlation.

There is no customer_id in POS data, so a purchase is correlated to a visitor by
*time window + store*: a non-staff visitor seen in the billing zone within the
BILLING_WINDOW before a transaction timestamp is counted as converted for that
session. This is the North-Star conversion rate's denominator/numerator basis.
"""
from __future__ import annotations

import json
from datetime import datetime, timedelta
from pathlib import Path

import pandas as pd
from sqlalchemy import select
from sqlalchemy.orm import Session

from .models import EventRow, PosRow

ROOT = Path(__file__).resolve().parent.parent
BILLING_WINDOW = timedelta(minutes=5)
BILLING_EVENTS = ("BILLING_QUEUE_JOIN", "BILLING_QUEUE_ABANDON")


def _pos_store_map() -> dict[str, str]:
    """pos_store_id -> our store_id (from config/stores.json)."""
    cfg = json.loads((ROOT / "config" / "stores.json").read_text(encoding="utf-8"))
    out = {}
    for sid, s in cfg["stores"].items():
        if s.get("pos_store_id"):
            out[s["pos_store_id"]] = sid
    return out


def load_pos_csv(db: Session, csv_path: str | Path) -> int:
    """Load + upsert POS rows, grouped per order. Returns rows inserted."""
    csv_path = Path(csv_path)
    if not csv_path.exists():
        return 0
    df = pd.read_csv(csv_path)
    store_map = _pos_store_map()

    df["ts"] = pd.to_datetime(
        df["order_date"] + " " + df["order_time"], format="%d-%m-%Y %H:%M:%S", errors="coerce"
    )
    df = df.dropna(subset=["ts"])

    inserted = 0
    grouped = df.groupby(["store_id", "order_id"], as_index=False).agg(
        ts=("ts", "min"), amount=("total_amount", "sum"), brand_name=("brand_name", "first")
    )
    for _, r in grouped.iterrows():
        our_store = store_map.get(r["store_id"], r["store_id"])
        txn_id = f"{r['store_id']}_{int(r['order_id'])}"
        if db.get(PosRow, txn_id) is not None:
            continue
        db.add(PosRow(
            transaction_id=txn_id, store_id=our_store,
            ts=r["ts"].to_pydatetime(), amount=float(r["amount"]),
            brand_name=str(r["brand_name"]),
        ))
        inserted += 1
    db.commit()
    return inserted


def converted_visitors(db: Session, store_id: str, day: datetime.date) -> set[str]:
    """Set of non-staff visitor_ids correlated to a purchase on `day`."""
    txns = db.scalars(
        select(PosRow.ts).where(PosRow.store_id == store_id)
    ).all()
    txns = [t for t in txns if t.date() == day]
    if not txns:
        return set()

    billing = db.execute(
        select(EventRow.visitor_id, EventRow.ts)
        .where(EventRow.store_id == store_id)
        .where(EventRow.is_staff.is_(False))
        .where(EventRow.event_type.in_(BILLING_EVENTS))
    ).all()

    converted: set[str] = set()
    for vid, ets in billing:
        for tt in txns:
            if tt - BILLING_WINDOW <= ets <= tt:
                converted.add(vid)
                break
    return converted


def purchase_count(db: Session, store_id: str, day: datetime.date) -> int:
    txns = db.scalars(select(PosRow.ts).where(PosRow.store_id == store_id)).all()
    return sum(1 for t in txns if t.date() == day)
