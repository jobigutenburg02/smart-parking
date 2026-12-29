"""Saved quotes and clock warnings. Read from the database, so they survive a
page refresh and a restart of the app."""

import streamlit as st

import audit
from billing import rupees
from ui.clock import local

SHOWN = 200
STATUS = {"active": "Inside", "payment_pending": "Not paid", "paid": "Paid", "exited": "Exited",
          "review_required": "In review"}


def _row(entry):
    when = local(entry["occurred_at_utc"])
    if entry["event_type"] == "clock_warning":
        event, jump = "Clock warning", f"{entry['clock_jump_seconds'] / 60:+,.1f} min"
    else:
        event, jump = "First quote" if entry["previous_fee_cents"] is None else "New quote", ""
    fee = {name: "" if entry[column] is None else rupees(entry[column])
           for name, column in (("Fee before", "previous_fee_cents"), ("Fee", "fee_cents"))}
    return {"Time": when.strftime("%d %b %Y %H:%M:%S") if when else "Unknown time",
            "Ticket": f"PK-{entry['session_id']:05d}", "Plate": entry["plate_text"], "Event": event, **fee,
            "Clock jump": jump, "Session now": STATUS.get(entry["status"], entry["status"]),
            "Source": entry["source"].capitalize(), "Details (UTC)": entry["details"]}


def _warn_about_open_sessions():
    """Keep vehicles whose fee must be checked in sight until they have paid or left."""
    warnings = audit.open_warnings()
    if warnings:
        vehicles = ", ".join(f"{row['plate_text']} (PK-{row['session_id']:05d})" for row in warnings)
        largest = max(row["seconds"] for row in warnings) / 60
        st.warning(f"The computer's clock changed by up to {largest:,.0f} min while these vehicles were inside. "
                   f"Check their fees: {vehicles}.")


def billing_history():
    audit.catch_up()
    entries = audit.history(limit=SHOWN)
    _warn_about_open_sessions()
    with st.expander("Billing history"):
        unsaved = audit.waiting()
        if unsaved:
            st.info(f"{unsaved} history entries are waiting to be saved. They are tried again automatically, also after a restart. "
                    "Fees and payments are not affected.")
        if entries is None:
            st.info("The billing history cannot be read at the moment. Parking and payments are not affected.")
        elif not entries:
            st.caption("Quotes and clock warnings appear here. Quotes made before this history was added are not listed.")
        else:
            st.dataframe([_row(entry) for entry in entries], hide_index=True, use_container_width=True)
            st.caption(f"The latest {SHOWN} entries at most. Reports has the complete history. "
                       "Entries cannot be changed or deleted.")
