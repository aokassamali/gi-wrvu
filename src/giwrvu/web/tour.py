"""One local practice session. Only step numbers and practice progress survive a restart."""

import json
from dataclasses import asdict, dataclass

from giwrvu.demo import practice
from giwrvu.desktop.storage import atomic
from giwrvu.intake import connect


@dataclass
class Progress:
    comparison: int
    added: int
    step: int = 1
    phase: str = ""


class Tour:
    def __init__(self, store):
        self.store = store
        self.folder = store.home / "demo"
        self.database = self.folder / "demo.sqlite3"
        self.progress = self.folder / "tour.json"
        self.dismissed = self.folder / "tour-dismissed"
        self.active = False
        self.return_to = "/help"
        self.state = None
        self.history = None
        self.restore = None

    @property
    def saved(self):
        # Older progress points at cards in the retired practice log.
        try:
            state = Progress(**json.loads(self.progress.read_text()))
            if 1 <= state.step <= 8 and all(
                type(key) is int for key in (state.added, state.comparison)
            ):
                return state
        except (OSError, ValueError, TypeError):
            pass
        return None

    @property
    def step(self):
        return self.state.step

    @property
    def phase(self):
        return self.state.phase

    @property
    def target(self):
        return self.state.added if self.step in (4, 5) else self.state.comparison

    @property
    def destination(self):
        if self.step == 1:
            return "/add"
        if self.step == 8:
            return {"help": "/help", "feedback": "/feedback"}.get(
                self.phase, "/summary"
            )
        return f"/review?case_id={self.target}&move=open"

    def dismiss(self):
        if self.folder.is_symlink():
            raise ValueError("Use a separate demo folder.")
        self.folder.mkdir(mode=0o700, parents=True, exist_ok=True)
        atomic(self.dismissed, "yes")

    def begin(self, mode, origin):
        self.dismiss()
        self.return_to = origin
        if mode == "resume" and (saved := self.saved):
            self.state = saved
            self.active = True
            return
        if self.restore:
            self.restore()
        else:
            practice(self.store, reset=True)
        if self.history:
            self.history.clear()
        with connect(self.database, read_only=True) as db:
            # The Ready card doubles as the edit example if Add is skipped.
            cards = dict(
                db.execute(
                    """SELECT action_id,case_id FROM cases JOIN case_lines USING(case_id)
                       WHERE status='draft' AND NOT dropped
                       AND action_id IN ('colon_emr','upper_variceal_banding')"""
                )
            )
        self.state = Progress(cards["colon_emr"], cards["upper_variceal_banding"])
        self.active = True
        self.move(1)

    def entry(self):
        with connect(self.database, read_only=True) as db:
            return dict(
                db.execute(
                    """SELECT raw_text AS text, family AS context, site_id, service_date
                       FROM cases WHERE case_id=?""",
                    (self.state.added,),
                ).fetchone()
            )

    def move(self, step, phase=""):
        self.state.step = step
        self.state.phase = phase
        atomic(self.progress, json.dumps(asdict(self.state)))

    def added(self, key):
        if self.step == 1:
            self.state.added = key
            self.move(2)

    def reviewed(self, key, operation, units):
        """Called after the normal Review transaction succeeds."""
        if self.step == 6 and operation == "confirm_clear":
            self.move(7)
        elif key == self.target:
            if self.step == 3 and operation == "inclusion":
                self.move(3, "second")
            elif self.step == 4 and operation == "units" and units == "2":
                self.move(4, "reset")
            elif self.step == 4 and operation == "reset" and self.phase == "reset":
                self.move(5)
            elif self.step == 5 and operation == "confirm":
                self.move(5, "undo")
            elif self.step == 5 and operation == "reopen":
                self.move(5)
            elif self.step == 5 and operation == "undo" and self.phase == "undo":
                self.move(6)

    def opened(self, path, values):
        if self.step == 3 and path == "/review":
            card = values["practice_card"]
            if card and not card["questions"] and self.phase != "changed":
                self.move(3, "changed")
        if self.step == 7 and path in ("/summary", "/month"):
            self.move(8)
        if self.step == 8:
            if path == "/help" and not self.phase:
                self.move(8, "help")
            elif path == "/feedback" and self.phase == "help":
                self.move(8, "feedback")

    def end(self, *, skip):
        if self.step == 8 and (
            self.phase == "feedback" or skip or (self.restore and self.phase == "help")
        ):
            self.progress.unlink(missing_ok=True)
        self.active = False
