"""Turn confirmed video events into parking sessions, payments and exits."""

from dataclasses import dataclass, field
import sqlite3
from uuid import uuid4

from billing import rupees
from config import DB_PATH, TARIFF
from database import create_entry_session, find_open_session, record_anpr_event
from exit_workflow import record_vehicle_passage, start_simulated_exit
from passage_detection import normalize_text
from sessions import prepare_exit


@dataclass(frozen=True)
class Notice:
    level: str          # success, info, warning or error
    text: str           # full sentence for the lane log
    alert: str = ""     # short text shown over the video, if it matters right now
    at_utc: str | None = None   # when the record says it happened, if there is one


def _evidence_for(plate_text, evidence):
    """Attach a track's evidence to the ticket it was matched with."""
    plate = normalize_text(plate_text)
    return {**evidence, "plate_text": plate,
            "observations": [{**point, "plate_text": plate} for point in evidence["observations"]]}


@dataclass
class LaneController:
    """Apply each event of one inference run at most once."""

    lane: str
    video_digest: str
    approve_payments: bool = True
    tariff: object = TARIFF
    db_path: object = DB_PATH
    tickets: dict = field(default_factory=dict)      # vehicle id -> exit quote
    applied: set = field(default_factory=set)        # event ids already handled
    logged: set = field(default_factory=set)         # event ids whose read is in the scan log
    current_token: str | None = None                 # ticket shown on the receipt
    run_key: str = field(default_factory=lambda: uuid4().hex)       # event ids repeat between runs

    def apply(self, event):
        """Handle one event and return a notice for the operator, if any.

        If the database cannot be used, the event stays open and the error is
        raised, so that the same event can be handled again later.
        """
        if event["id"] in self.applied:
            return None
        self.applied.add(event["id"])
        handler = {
            "no_read": self._no_read,
            "plate_locked": self._entry if self.lane == "Entry" else self._exit,
            "payment_due": self._payment,
            "vehicle_passed": self._passage,
            "passage_missed": self._missed,
        }[event["type"]]
        try:
            return handler(event)
        except sqlite3.Error:
            self.applied.discard(event["id"])
            raise
        except ValueError as error:
            plate, text = event.get("plate") or "Vehicle", str(error)
            return Notice("warning", text if text.startswith(plate) else f"{plate} {text}")

    def _log_read(self, event):
        if event["id"] in self.logged:
            return
        record_anpr_event(self.lane, "video", "read", event["plate"],
                          min(1.0, event["confidence"]), db_path=self.db_path)
        self.logged.add(event["id"])

    def clock_warning(self, ticket_token):
        """Return the clock warning that belongs to a ticket, if there is one."""
        return next((quote["clock_warning"] for quote in self.tickets.values()
                     if quote["ticket_token"] == ticket_token and quote["clock_warning"]), None)

    def _no_read(self, event):
        record_anpr_event(self.lane, "video", "no_read", db_path=self.db_path)
        return Notice("warning", "A vehicle passed through the zone without a readable plate.", "NO READ")

    def _entry(self, event):
        self._log_read(event)
        plate, known = event["plate"], find_open_session(event["plate"], self.db_path)
        if known and known["plate_text"] != plate:
            # One look-alike character apart, so this is the same vehicle misread.
            if known["status"] != "paid":
                raise ValueError(f"looks like {known['plate_text']}, which is already inside.")
            plate = known["plate_text"]
        session = create_entry_session(plate, self.db_path)
        self.current_token = session["ticket_token"]
        return Notice("success", f"{session['plate_text']} entered (PK-{session['id']:05d}).",
                      f"ENTRY   {session['plate_text']}", session["entry_time_utc"])

    def _exit(self, event):
        self._log_read(event)
        quote = prepare_exit(event["plate"], self.tariff, self.db_path, source="exit lane",
                             event_key=f"{self.run_key}:{event['id']}")
        if quote is None:
            return Notice("warning", f"{event['plate']} has no open parking session.",
                          f"NO SESSION   {event['plate']}")
        self.tickets[event["vehicle"]] = quote
        self.current_token = quote["ticket_token"]
        matched = ""
        if quote["plate_text"] != event["plate"]:
            matched = f" (read as {event['plate']})"
        fee = f"Fee: {rupees(quote['fee_cents'])}."
        if quote["replaced_fee_cents"] is not None:
            fee = f"Fee updated from {rupees(quote['replaced_fee_cents'])} to {rupees(quote['fee_cents'])}."
        text = f"{quote['plate_text']}{matched} (PK-{quote['id']:05d}) is at the exit. {fee}"
        if quote["clock_warning"]:
            return Notice("warning", f"{text} {quote['clock_warning']}", f"CHECK FEE   {quote['plate_text']}",
                          quote["quoted_at_utc"])
        return Notice("info", text, at_utc=quote["quoted_at_utc"])

    def _payment(self, event):
        quote = self.tickets.get(event["vehicle"])
        if quote is None or self.lane != "Exit":
            return None
        return self.pay(quote)

    def pay(self, quote):
        """Run the simulated payment. Also used by the retry button."""
        result = start_simulated_exit(quote["ticket_token"], self.approve_payments, self.db_path)
        if result["status"] == "payment_failed":
            return Notice("warning", f"Payment declined for {quote['plate_text']}. The barrier stays closed.",
                          f"DECLINED {rupees(result['amount_cents'])}   {quote['plate_text']}",
                          result["recorded_at_utc"])
        amount = rupees(result["amount_cents"])
        warning = self.clock_warning(quote["ticket_token"])
        if warning:         # must not be hidden by the message that the payment worked
            return Notice("warning", f"{quote['plate_text']} paid {amount}. Barrier open. {warning}",
                          f"PAID {amount}   {quote['plate_text']}   CHECK FEE", result["recorded_at_utc"])
        return Notice("success", f"{quote['plate_text']} paid {amount}. Barrier open.",
                      f"PAID {amount}   {quote['plate_text']}", result["recorded_at_utc"])

    def _passage(self, event):
        quote = self.tickets.get(event["vehicle"])
        if quote is None or self.lane != "Exit":
            return None
        result = record_vehicle_passage(
            quote["ticket_token"], _evidence_for(quote["plate_text"], event["evidence"]),
            self.video_digest, self.db_path,
        )
        if result["status"] == "review_required":
            return Notice("error", f"{quote['plate_text']} left without paying. Sent to review.",
                          f"LEFT UNPAID   {quote['plate_text']}", result.get("exit_time_utc"))
        return Notice("success", f"{quote['plate_text']} exited.", at_utc=result.get("exit_time_utc"))

    def _missed(self, event):
        quote = self.tickets.get(event["vehicle"])
        if quote is None or self.lane != "Exit":
            return None
        advice = "Check the passage line and travel direction, then run inference again."
        if event["suggested_line"] is not None:
            advice = (f"For this camera, try a passage line height of about {event['suggested_line']:.0%}, "
                      "then run inference again.")
        return Notice("warning", f"{quote['plate_text']} did not cross the passage line, so its exit "
                                 f"was not recorded. {advice}")
