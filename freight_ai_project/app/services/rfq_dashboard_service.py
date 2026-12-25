"""SQL-aggregated RFQ dashboard metrics. Unsupported domains remain unavailable."""
from collections import defaultdict
from datetime import date, datetime, timedelta

from sqlalchemy import case, func
from sqlalchemy.orm import Session

from app.models.rfq import RFQRecord
from email_extractor.models import EmailRecord


def _periods(start: date, end: date, period: str) -> list[str]:
    if period == "day":
        cursor = start
        values = []
        while cursor <= end:
            values.append(cursor.isoformat())
            cursor += timedelta(days=1)
        return values
    if period == "month":
        cursor = date(start.year, start.month, 1)
        values = []
        while cursor <= end:
            values.append(f"{cursor.year:04d}-{cursor.month:02d}")
            cursor = date(cursor.year + (cursor.month == 12), cursor.month % 12 + 1, 1)
        return values
    cursor = date(start.year, 1, 1)
    values = []
    while cursor <= end:
        values.append(f"{cursor.year:04d}")
        cursor = date(cursor.year + 1, 1, 1)
    return values


def _bucket_expression(db: Session, period: str):
    if db.get_bind().dialect.name == "postgresql":
        return func.date_trunc(period, RFQRecord.created_at)
    fmt = {"day": "%Y-%m-%d", "month": "%Y-%m", "year": "%Y"}[period]
    return func.strftime(fmt, RFQRecord.created_at)


def _bucket_label(value, period: str) -> str:
    if isinstance(value, datetime):
        if period == "year":
            return value.strftime("%Y")
        if period == "month":
            return value.strftime("%Y-%m")
        return value.strftime("%Y-%m-%d")
    return str(value)


def _equipment_expression():
    value = func.lower(func.trim(func.coalesce(RFQRecord.equipment_type, "")))
    return case(
        (value.contains("reefer") | value.contains("53r") | value.contains("refrigerat") | value.contains("temp controlled"), "Reefer"),
        (value.contains("step deck") | value.contains("stepdeck") | value.contains("drop deck"), "Step Deck"),
        (value.contains("flatbed") | value.contains("flat bed"), "Flatbed"),
        (value.contains("power only"), "Power Only"),
        (value.contains("box truck"), "Box Truck"),
        (value.contains("conestoga"), "Conestoga"),
        (value.contains("van") | value.contains("53v") | value.contains("53 dv") | (value == "dv"), "Dry Van"),
        (value == "", "Unspecified"),
        else_=value,
    )


def build_rfq_dashboard(db: Session, period: str, start: date, end: date, source_type: str | None):
    start_dt = datetime.combine(start, datetime.min.time())
    end_dt = datetime.combine(end + timedelta(days=1), datetime.min.time())
    filters = [
        RFQRecord.is_rfq.is_(True),
        RFQRecord.created_at >= start_dt,
        RFQRecord.created_at < end_dt,
    ]
    if source_type:
        filters.append(RFQRecord.source_type == source_type.upper())
    normalized_status = func.upper(func.coalesce(RFQRecord.status, "UNKNOWN"))
    status_counts = {
        "PENDING_REVIEW": 0,
        "APPROVED": 0,
        "REJECTED": 0,
        "QUOTED": 0,
    }
    status_counts.update({
        str(status or "UNKNOWN"): int(count)
        for status, count in db.query(normalized_status, func.count(RFQRecord.id))
        .filter(*filters).group_by(normalized_status).all()
    })
    total_rfqs = int(sum(status_counts.values()))
    quotes_sent = int(status_counts.get("QUOTED", 0))
    pending_quotes = int(status_counts.get("PENDING_REVIEW", 0) + status_counts.get("APPROVED", 0))

    response_status_expr = func.upper(func.coalesce(RFQRecord.customer_response_status, "NOT_SENT"))
    customer_response_counts = {
        "NOT_SENT": 0,
        "AWAITING_REPLY": 0,
        "REPLY_RECEIVED": 0,
        "ACCEPTED": 0,
        "DECLINED": 0,
    }
    customer_response_counts.update({
        str(value or "NOT_SENT"): int(count)
        for value, count in db.query(response_status_expr, func.count(RFQRecord.id))
        .filter(*filters).group_by(response_status_expr).all()
    })

    # Keep the existing dashboard amount total in a single known currency.
    is_usd = func.upper(func.coalesce(RFQRecord.quote_currency, "USD")) == "USD"
    quote_metrics = db.query(
        func.count(RFQRecord.id),
        func.coalesce(func.sum(RFQRecord.draft_quote_amount), 0.0),
        func.avg(RFQRecord.draft_quote_amount),
    ).filter(*filters, RFQRecord.draft_quote_amount.is_not(None), is_usd).one()
    priced_count = int(quote_metrics[0] or 0)
    quote_amount_total = round(float(quote_metrics[1] or 0), 2)
    quote_amount_average = round(float(quote_metrics[2]), 2) if quote_metrics[2] is not None else None

    bucket = _bucket_expression(db, period)
    series_rows = (
        db.query(bucket.label("period"), normalized_status, func.count(RFQRecord.id),
                 func.coalesce(func.sum(RFQRecord.draft_quote_amount), 0.0))
        .filter(*filters, is_usd)
        .group_by(bucket, normalized_status)
        .all()
    )
    # Count/status buckets must include RFQs without a USD price as well.
    all_series_rows = (
        db.query(bucket.label("period"), normalized_status, func.count(RFQRecord.id))
        .filter(*filters).group_by(bucket, normalized_status).all()
    )
    series_statuses = defaultdict(dict)
    series_totals = defaultdict(int)
    for period_value, status, count in all_series_rows:
        label = _bucket_label(period_value, period)
        series_statuses[label][str(status)] = int(count)
        series_totals[label] += int(count)
    series_quote_totals = defaultdict(float)
    for period_value, _status, _count, amount in series_rows:
        series_quote_totals[_bucket_label(period_value, period)] += float(amount or 0)

    # Quote margin is actual customer price less persisted carrier cost.
    sent_filter = [*filters, normalized_status == "QUOTED", is_usd,
                   RFQRecord.customer_price_amount.is_not(None),
                   RFQRecord.carrier_cost_amount.is_not(None),
                   RFQRecord.carrier_cost_amount > 0]
    margin_amount_expr = RFQRecord.customer_price_amount - RFQRecord.carrier_cost_amount
    margin_pct_expr = margin_amount_expr / RFQRecord.carrier_cost_amount * 100.0
    margin_metrics = db.query(
        func.count(RFQRecord.id), func.avg(margin_amount_expr), func.avg(margin_pct_expr)
    ).filter(*sent_filter).one()
    margin_sample_count = int(margin_metrics[0] or 0)
    average_margin_amount = round(float(margin_metrics[1]), 2) if margin_metrics[1] is not None else None
    average_margin_percent = round(float(margin_metrics[2]), 2) if margin_metrics[2] is not None else None

    origin_city = func.coalesce(func.nullif(func.trim(RFQRecord.origin_city), ""), "Unknown origin")
    origin_state = func.coalesce(func.nullif(func.trim(RFQRecord.origin_state), ""), "")
    destination_city = func.coalesce(func.nullif(func.trim(RFQRecord.destination_city), ""), "Unknown destination")
    destination_state = func.coalesce(func.nullif(func.trim(RFQRecord.destination_state), ""), "")
    lane_groups = (origin_city, origin_state, destination_city, destination_state)
    top_lane_rows = (
        db.query(*lane_groups, func.count(RFQRecord.id).label("loads_count"))
        .filter(*filters).group_by(*lane_groups)
        .order_by(func.count(RFQRecord.id).desc()).limit(10).all()
    )
    top_lanes = [
        {"lane": f"{oc}{', ' + os if os else ''} → {dc}{', ' + ds if ds else ''}", "count": int(count)}
        for oc, os, dc, ds, count in top_lane_rows
    ]

    profitable_rows = (
        db.query(*lane_groups, func.count(RFQRecord.id), func.avg(margin_amount_expr), func.sum(margin_amount_expr))
        .filter(*sent_filter).group_by(*lane_groups)
        .order_by(func.sum(margin_amount_expr).desc()).limit(10).all()
    )
    profitable_lanes = [
        {
            "lane": f"{oc}{', ' + os if os else ''} → {dc}{', ' + ds if ds else ''}",
            "loads_count": int(count),
            "average_margin_amount": round(float(avg_margin), 2),
            "total_margin_amount": round(float(total_margin), 2),
        }
        for oc, os, dc, ds, count, avg_margin, total_margin in profitable_rows
    ]

    equipment_expr = _equipment_expression()
    equipment_rows = (
        db.query(equipment_expr.label("name"), func.count(RFQRecord.id))
        .filter(*filters).group_by(equipment_expr).order_by(func.count(RFQRecord.id).desc()).all()
    )
    equipment_demand = [{"name": str(name), "count": int(count)} for name, count in equipment_rows]
    commodity_expr = func.coalesce(
        func.nullif(func.trim(RFQRecord.commodity), ""),
        func.nullif(func.trim(RFQRecord.item_transport), ""),
        "Unspecified",
    )
    commodity_rows = (
        db.query(commodity_expr.label("name"), func.count(RFQRecord.id))
        .filter(*filters).group_by(commodity_expr).order_by(func.count(RFQRecord.id).desc()).all()
    )
    commodities = [{"name": str(name), "count": int(count)} for name, count in commodity_rows]

    # Response time exists only when both original email receipt and successful
    # quote send timestamps are persisted. Manual uploads without receipt time do not qualify.
    if db.get_bind().dialect.name == "postgresql":
        response_minutes = func.extract("epoch", RFQRecord.quote_sent_at - EmailRecord.received_at) / 60.0
    else:
        response_minutes = (func.julianday(RFQRecord.quote_sent_at) - func.julianday(EmailRecord.received_at)) * 1440.0
    response_filters = [
        *filters, normalized_status == "QUOTED",
        RFQRecord.source_email_id == EmailRecord.id,
        RFQRecord.quote_sent_at.is_not(None), EmailRecord.received_at.is_not(None),
        RFQRecord.quote_sent_at >= EmailRecord.received_at,
    ]
    response_count, response_avg = (
        db.query(func.count(RFQRecord.id), func.avg(response_minutes))
        .join(EmailRecord, RFQRecord.source_email_id == EmailRecord.id)
        .filter(*[criterion for criterion in response_filters if criterion is not None])
        .one()
    )
    response_count = int(response_count or 0)
    average_response = round(float(response_avg), 2) if response_avg is not None else None
    response_series_rows = (
        db.query(bucket.label("period"), func.avg(response_minutes))
        .join(EmailRecord, RFQRecord.source_email_id == EmailRecord.id)
        .filter(*[criterion for criterion in response_filters if criterion is not None])
        .group_by(bucket).all()
    )
    response_by_period = {
        _bucket_label(period_value, period): round(float(avg), 2)
        for period_value, avg in response_series_rows if avg is not None
    }

    time_series = []
    for label in _periods(start, end, period):
        time_series.append({
            "period": label,
            "total": series_totals[label],
            "statuses": series_statuses[label],
            "quote_amount_total": round(series_quote_totals[label], 2),
            "rfqs_received": series_totals[label],
            "quotes_sent": int(series_statuses[label].get("QUOTED", 0)),
            "average_response_time_minutes": response_by_period.get(label),
            "ai_accuracy_percent": None,
        })

    return {
        "filters": {
            "period": period,
            "date_from": start.isoformat(),
            "date_to": end.isoformat(),
            "source_type": source_type.upper() if source_type else None,
        },
        "summary": {
            "total_rfqs": total_rfqs,
            "quotes_sent": quotes_sent,
            "win_rate_percent": None,
            "average_margin_amount": average_margin_amount,
            "average_margin_percent": average_margin_percent,
            "pending_quotes": pending_quotes,
            "ai_accuracy_percent": None,
            "average_response_time_minutes": average_response,
            "active_loads": None,
        },
        "status_counts": status_counts,
        "customer_response_counts": customer_response_counts,
        "quotes": {
            "priced_count": priced_count,
            "quote_amount_total": quote_amount_total,
            "quote_amount_average": quote_amount_average,
            "currency": "USD",
        },
        "time_series": time_series,
        "quote_outcomes": [],
        "profitable_lanes": profitable_lanes,
        "equipment_demand": equipment_demand,
        "load_status_counts": {},
        "data_availability": {
            "margin": margin_sample_count > 0,
            "outcomes": False,
            "ai_accuracy": False,
            "response_time": response_count > 0,
            "loads": False,
        },
        # Backwards-compatible response fields.
        "total_rfqs": total_rfqs,
        "top_lanes": top_lanes,
        "commodities": commodities,
        "transport_types": equipment_demand,
    }
