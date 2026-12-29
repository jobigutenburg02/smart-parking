"""CSV downloads."""

import streamlit as st

from reports import get_anpr_events_csv, get_billing_audit_csv, get_exit_events_csv, get_sessions_csv
from ui.clock import now


def reports():
    stamp = now().strftime("%Y%m%d_%H%M%S")
    with st.expander("Reports"):
        for column, label, data, name in zip(
            st.columns(4),
            ("Parking sessions (CSV)", "Plate reads (CSV)", "Exit events (CSV)", "Billing history (CSV)"),
            (get_sessions_csv, get_anpr_events_csv, get_exit_events_csv, get_billing_audit_csv),
            ("parking_report", "anpr_scan_log", "exit_events", "billing_history"),
        ):
            content = data()
            column.download_button(label, content or "", f"{name}_{stamp}.csv", "text/csv", key=f"download_{name}",
                                   disabled=content is None, use_container_width=True)
