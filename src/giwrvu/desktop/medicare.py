"""One background CMS check per local day. Consent belongs to this installation."""

import json
import os
from contextlib import nullcontext
from datetime import UTC, datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event, Lock, Thread
from time import monotonic

from giwrvu.contract import read_contract, releases
from giwrvu.desktop.reference import load_local, quarter
from giwrvu.desktop.storage import WORK_PREFIX, atomic
from giwrvu.engine.pay import shift
from giwrvu.intake import connect
from giwrvu.refdata import cms
from giwrvu.refdata.ncci import (
    LoadedEdits,
    practitioner_checks_loaded,
    quarter_for_release,
)


def today():
    return datetime.now(UTC).astimezone().date()


def period_name(period):
    start = LoadedEdits(period).first_day
    return f"{start:%B} to {shift(start, 2):%B %Y}"


class Medicare:
    def __init__(self, desktop, reviewer):
        self.desktop = desktop
        self.store = desktop.store
        self.reviewer = reviewer
        self.path = self.store.home / "medicare.json"
        self.pending = self.store.home / "pending.json"
        self.state = json.loads(self.path.read_text()) if self.path.exists() else {}
        self.lock = Lock()
        self.stopping = Event()
        self.thread = None

    def _save(self, **changes):
        updated = self.state | changes
        atomic(self.path, json.dumps(updated))
        self.state = updated

    def _cancelled(self):
        return self.stopping.is_set() or self.desktop.quitting

    def _can_start(self):
        d = self.desktop
        return not (d.demo or d.preview or d.available or self._cancelled())

    def _eligible(self):
        return self._can_start() and not self.pending.exists()

    def _run(self, task):
        if self.lock.locked():
            return
        self.thread = Thread(target=task, daemon=True)
        self.thread.start()

    def start(self):
        if not os.environ.get("GI_LOG_FIXTURES") and self._can_start():
            self._run(self._check_on_start)

    def _check_on_start(self):
        # The launcher clears pending.json only after the home page loads.
        deadline = monotonic() + 120
        while self._can_start() and monotonic() < deadline:
            if not self.pending.exists():
                self.check()
                return
            self.stopping.wait(0.1)

    def wait(self):
        if self.thread:
            self.thread.join()

    def decide(self, choice, digest):
        with self.lock:
            if (
                choice not in ("accept", "decline")
                or not digest
                or digest != self.state.get("digest")
                or self.state.get("decision") == choice
            ):
                raise ValueError("Review the current licence.")
            self._save(
                decision=choice, decided=today().isoformat(), decision_hash=digest
            )
        if choice == "accept" and self._eligible():
            self._run(lambda: self.check(resume=True))

    def remind_later(self, digest):
        with self.lock:
            if (
                not digest
                or digest != self.state.get("digest")
                or self.state.get("decision")
            ):
                raise ValueError("Review the current licence.")
            self._save(remind_on=(today() + timedelta(days=7)).isoformat())

    def _accepted(self):
        text, digest = cms.licence()
        if self.state.get("decision_hash") != digest:
            self._save(
                decision="",
                decided="",
                decision_hash="",
                text=text,
                digest=digest,
                remind_on=self.state.get("remind_on", "")
                if self.state.get("digest") == digest
                else "",
            )
        else:
            self._save(text=text, digest=digest)
        return (
            self.state.get("decision") == "accept"
            and self.state.get("decision_hash") == digest
        )

    def check(self, day=None, *, resume=False):
        day = day or today()
        with self.lock:
            if not self._eligible() or (
                not resume and self.state.get("day", "") >= day.isoformat()
            ):
                return
            try:
                if not resume:
                    self._save(day=day.isoformat(), replaced="", failed=True)
                accepted = self._accepted()
                self._look(day, accepted)
            except Exception as exc:  # noqa: BLE001 - leave a manual recovery route on any failure
                # Keep private errors and downloaded text out of desktop logs.
                if not self._cancelled():
                    self.desktop.usage.error("Medicare files", exc)
                self._save(failed=True)

    def _look(self, day, accepted):
        current = quarter(day)
        following = shift(LoadedEdits(current).first_day, 3)
        days = (following - day).days
        with connect(self.store.db, read_only=True) as db:
            loaded = {
                quarter_for_release(r) for r in releases(db) if r.startswith("RVU")
            }
            # An older quarter can have practitioner checks without its own fee release.
            practitioner = {
                r[0] for r in db.execute("SELECT DISTINCT quarter FROM unit_limits")
            }
            complete = {
                q
                for q in loaded
                if practitioner_checks_loaded(db, LoadedEdits(q).first_day.isoformat())
            }
        wanted = loaded | practitioner | {current}
        if days <= 30:
            wanted.add(quarter(following))
        listings = {
            page: cms.page_links(page)
            for page in (cms.LISTING, cms.PTP_PAGE, cms.MUE_PAGE)
        }
        failed = False
        replaced = ""
        links = {}
        for period in sorted(wanted):
            if self._cancelled():
                return
            if period == current and cms.unit_table_replaced(
                current, quarter(following), listings[cms.MUE_PAGE]
            ):
                replaced = current
                continue
            try:
                files = cms.discover(period, listings)
            except ValueError as exc:
                # Archived quarters may have rolled off the current listings.
                if isinstance(exc, cms.NotListed) and period in complete:
                    continue
                if period >= current and (period == current or days <= 7):
                    self.desktop.usage.error("Medicare files", exc)
                    failed = True
                continue
            links[period] = [file.manual for file in files]
            if not accepted:
                continue
            try:
                if self._download(period, files):
                    self._save(updated=period, notice_pending=True)
                complete.add(period)
            except Exception as exc:  # noqa: BLE001 - leave a manual recovery route on any failure
                if not self._cancelled():
                    self.desktop.usage.error("Medicare files", exc)
                failed = True
        due = {current}
        if days <= 7:
            due.add(quarter(following))
        self._save(
            failed=failed,
            missing=sorted(due - complete - {replaced}),
            replaced=replaced,
            links=links,
        )

    def _attempt(self, load, *args):
        try:
            result = load(*args)
        except Exception as exc:
            self.desktop.usage.outcome("medicare_load", exc, report=False)
            raise
        # Changed headers can still lead to byte-for-byte identical files.
        if result:
            self.desktop.usage.outcome("medicare_load")
        return result

    def _download(self, period, files):
        name = "medicare.files." + period
        with connect(self.store.db, read_only=True) as db:
            row = db.execute(
                "SELECT value FROM app_settings WHERE name=?", (name,)
            ).fetchone()
            old = json.loads(row[0]) if row else []
        info = [cms.metadata(f.url) for f in files]
        changed = [
            i
            for i, item in enumerate(info)
            if len(old) != len(info)
            or any(old[i].get(k) != v for k, v in item.items())
            or not item["modified"]
        ]
        if not changed:
            return False
        return self._attempt(self._fetch, period, files, name, old, info, changed)

    def _fetch(self, period, files, name, old, info, changed):
        with TemporaryDirectory(dir=self.store.home, prefix=WORK_PREFIX) as tmp:
            root = Path(tmp)

            def fetch(i):
                if self._cancelled():
                    raise InterruptedError
                file = files[i]
                info[i]["hash"] = cms.save_zip(
                    root / file.name, file.url, info[i]["size"]
                )

            for i in changed:
                fetch(i)
            if len(old) == len(info) and all(
                info[i]["hash"] == old[i]["hash"] for i in changed
            ):
                for i in range(len(info)):
                    info[i].setdefault("hash", old[i]["hash"])
                with connect(self.store.db) as db:
                    db.execute(
                        "UPDATE app_settings SET value=? WHERE name=?",
                        (json.dumps(info), name),
                    )
                return False
            for i in range(len(info)):
                if i not in changed:
                    fetch(i)
            load_local(
                self.store,
                self.reviewer,
                root=root,
                expected=period,
                published_fee=root / files[0].name,
                metadata=info,
                cancelled=self._cancelled,
            )
            return True

    def manual(self, root=None, *, selected=None):
        def load():
            with selected or nullcontext(root) as folder:
                return load_local(
                    self.store, self.reviewer, root=folder, cancelled=self._cancelled
                )

        with self.lock:
            periods = self._attempt(load)
            self._save(
                updated=periods[-1],
                notice_pending=True,
                failed=False,
                missing=sorted(set(self.state.get("missing", [])) - set(periods)),
            )

    def status(self, *, opened=False):
        snapshot = self.state
        state = snapshot.copy()
        state["ask_licence"] = (
            state.get("digest")
            and not state.get("decision")
            and state.get("remind_on", "") <= today().isoformat()
        )
        state["checking"] = self.lock.locked()
        if (
            opened
            and not state["checking"]
            and state.get("notice_pending")
            and self.lock.acquire(blocking=False)
        ):
            try:
                # A simultaneous page or a newer load may have changed the notice.
                if self.state is snapshot:
                    self._save(notice_pending=False)
                    state["notice"] = True
            except OSError:
                # A failed acknowledgement should never block the page.
                pass
            finally:
                self.lock.release()
        updated = state.get("updated")
        state["unavailable"] = ""
        with connect(self.store.db, read_only=True) as db:
            db.execute("BEGIN")
            if replaced := state.get("replaced"):
                start = LoadedEdits(replaced).first_day
                if (
                    not practitioner_checks_loaded(db, start.isoformat())
                    and db.execute(
                        """SELECT 1 FROM cases WHERE length(service_date)>=7
                       AND service_date>=? AND service_date<? LIMIT 1""",
                        (start.strftime("%Y-%m"), shift(start, 3).strftime("%Y-%m")),
                    ).fetchone()
                ):
                    state["unavailable"] = period_name(replaced)
            state["changed"] = db.execute(
                "SELECT 1 FROM medicare_changes JOIN cases USING(case_id,revision) WHERE status='confirmed' LIMIT 1"
            ).fetchone()
            if updated:
                state["selected"] = read_contract(
                    db, self.reviewer.settings
                ).fee_schedule_release
                state["period"] = period_name(updated)
                fee = cms.release_for(updated)
                if fee in releases(db):
                    state["release"] = fee
        return state
