"""Build the dashboard panel's HTML from the parking records."""

from html import escape

from billing import rupees
from ui.clock import local, now

SESSION_LABELS = {      # status -> (label, tone)
    "active": ("INSIDE", "blue"),
    "payment_pending": ("UNPAID", "red"),
    "paid": ("PAID", "green"),
    "exited": ("EXITED", "green"),
    "review_required": ("REVIEW", "amber"),
}


def _amount(cents):
    return "Rs --" if cents is None else rupees(cents)


def _label(session):
    label, tone = SESSION_LABELS[session["status"]]
    if session["status"] == "review_required" and session["exit_time_utc"]:
        return "LEFT UNPAID", "red"
    return label, tone


def _shown(moment, pattern):
    return moment.strftime(pattern) if moment else "Unknown time"


def _duration(start, end):
    if start is None or end is None:
        return "--"
    seconds = max(0, int((end - start).total_seconds()))
    if seconds < 3600:      # show seconds, because a started minute counts for the fee
        return f"{seconds // 60}m {seconds % 60:02d}s"
    return f"{seconds // 3600}h {seconds // 60 % 60}m"


def receipt_html(session, warning=None):
    if not session:
        return '<section><div class="receipt empty">No ticket yet</div></section>'
    entry, left = local(session["entry_time_utc"]), local(session["exit_time_utc"])
    paid = session["payment_status"] == "confirmed"
    if session["status"] == "active":
        state, tone, leaving = "INSIDE", "blue", "In parking"
    else:
        state, tone = ("PAID", "green") if paid else ("UNPAID", "red")
        leaving = _shown(left, "%Y-%m-%d %H:%M:%S") if session["exit_time_utc"] else "At the exit"
    plate = escape(session["plate_text"])
    until = left if session["exit_time_utc"] else now()     # an unreadable exit time gives no duration
    return f"""
    <section><div class="receipt t-{tone}">
      <div><span>PARKING RECEIPT</span><b class="state">{state}</b></div>
      <div class="body">
        <div class="token"><div><dt>TOKEN</dt><dd>PK-{session['id']:05d}</dd></div><div class="plate">{plate}</div></div>
        <dl>
          <div><dt>ENTRY</dt><dd>{_shown(entry, "%Y-%m-%d %H:%M:%S")}</dd></div><div><dt>EXIT</dt><dd>{leaving}</dd></div>
          <div><dt>DURATION</dt><dd>{_duration(entry, until)}</dd></div>
          <div><dt>AMOUNT</dt><dd class="amount">{_amount(session['fee_cents'])}</dd></div>
        </dl>
        {f'<p class="check">{escape(warning)}</p>' if warning else ""}
        <div class="barcode" aria-hidden="true"></div>
      </div>
    </div></section>"""


def activity_html(sessions, flagged=()):
    if not sessions:
        return '<p class="none">No vehicles yet.</p>'
    rows = []
    for session in sessions:
        label, tone = _label(session)
        when = local(session["exit_time_utc"] or session["entry_time_utc"])
        amount = f"<em>{_amount(session['fee_cents'])}</em>" if session["fee_cents"] is not None else ""
        if session["id"] in flagged:
            amount += "<em class='check'>CHECK FEE</em>"
        rows.append(f"""
        <div class="activity t-{tone}"><strong>{escape(session['plate_text'])}</strong>
          <span>PK-{session['id']:05d}<br>{_shown(when, "%d %b %H:%M:%S")}</span><em><b>{label}</b>{amount}</em></div>""")
    return "".join(rows)


def panel_html(data, ticket, lane, automatic, warning=None, flagged=()):
    """Render the panel. `ticket` is the session handled by this lane, if any, and
    `flagged` holds the ids of sessions with a clock warning."""
    revenue_text = rupees(data["revenue_minor_units"]).removeprefix("Rs ")
    return f"""
    <header>
      <div><h1>SMART PARKING<span id="live">OFF</span></h1>
        <p>ANPR &nbsp;|&nbsp; {escape(lane.upper())} LANE &nbsp;|&nbsp; MODE: {'AUTO' if automatic else 'MANUAL'}</p></div>
      <time><span id="clock"></span><small id="date"></small></time>
    </header>
    <div class="stats">
      <div class="t-blue"><strong>{data['inside_count']}</strong><span>INSIDE</span></div>
      <div class="t-green"><strong>{data['exited_count']}</strong><span>EXITED</span></div>
      <div class="t-red"><strong>{data['no_read_count']}</strong><span>NO READ</span></div>
      <div class="t-amber"><strong>{revenue_text}</strong><span>REVENUE Rs</span></div>
    </div>
    <section class="plate-box"><h2>LIVE PLATE <span class="pill idle" id="live-status">IDLE</span></h2>
      <div id="live-plate"></div></section>
    {receipt_html(ticket, warning)}
    <section><h2>RECENT ACTIVITY</h2>{activity_html(data['recent_activity'], flagged)}</section>"""
