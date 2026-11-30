"""SQLite persistence layer for sessions, DPDP consent, turns, MCP traces, and demo apps."""

from __future__ import annotations

from contextlib import contextmanager
from datetime import datetime, timezone
import json
from pathlib import Path
import sqlite3
from typing import Iterator
import uuid

from backend.config import get_settings
from backend.core.models import (
    CitizenProfile,
    ConversationTurn,
    EligibilityReport,
    FSMState,
    McpCallTrace,
    NormalizationEvent,
    SessionSnapshot,
    SewaSetuApplication,
)


def utc_now_iso() -> str:
    """Return ISO-8601 UTC timestamp string."""
    return datetime.now(timezone.utc).isoformat()


_SEED_APPLICATIONS: tuple[dict[str, str], ...] = (
    {
        "application_id": "SS-AS-2026-001402",
        "mobile": "9864012345",
        "scheme_id": "as_widow_pension",
        "scheme_name_en": "Assam Chief Minister's Widow Pension Scheme",
        "applicant_name": "Kamala Devi",
        "dob": "15/06/1960",
        "gender": "FEMALE",
        "marital_status": "WIDOW",
        "husband_name": "Late Mohan Das",
        "state": "Assam",
        "block": "Sonari",
        "village": "Borhat",
        "bank_account_masked": "XXXX-XXXX-4321",
        "ifsc": "SBIN0005123",
        "ekyc_reference": "[Aadhaar Redacted]",
        "status": "UNDER_VERIFICATION",
        "status_note_hi": "आपका आवेदन सोनारी ब्लॉक अधिकारी द्वारा सत्यापन के अधीन है।",
        "submitted_at": "2026-11-12T09:30:00+00:00",
        "updated_at": "2026-11-20T14:15:00+00:00",
    },
    {
        "application_id": "SS-AS-2026-001899",
        "mobile": "9435098765",
        "scheme_id": "as_old_age_pension",
        "scheme_name_en": "Assam Sarbajanin Briddha Pension Yojana",
        "applicant_name": "Ramesh Kalita",
        "dob": "04/03/1958",
        "gender": "MALE",
        "marital_status": "MARRIED",
        "husband_name": "",
        "state": "Assam",
        "block": "Namti",
        "village": "Namti Chariali",
        "bank_account_masked": "XXXX-XXXX-7788",
        "ifsc": "SBIN0007412",
        "ekyc_reference": "[Aadhaar Redacted]",
        "status": "APPROVED",
        "status_note_hi": "बधाई हो! आपकी वृद्धावस्था पेंशन स्वीकृत हो चुकी है और किस्त खाते में भेजी जा रही है।",
        "submitted_at": "2026-10-05T11:00:00+00:00",
        "updated_at": "2026-11-18T10:00:00+00:00",
    },
)


class Database:
    """Thread-safe SQLite store with WAL mode and strict PII isolation."""

    def __init__(self, db_path: Path | str | None = None) -> None:
        self.db_path = Path(db_path) if db_path else get_settings().resolved_db_path
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.init_db()

    @contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        conn = sqlite3.connect(str(self.db_path), timeout=15.0)
        conn.row_factory = sqlite3.Row
        try:
            conn.execute("PRAGMA journal_mode=WAL;")
            conn.execute("PRAGMA foreign_keys=ON;")
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    def init_db(self) -> None:
        """Create schema tables, indexes, and seed returning-citizen demo applications."""
        with self._connect() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS sessions (
                    id TEXT PRIMARY KEY,
                    language TEXT NOT NULL DEFAULT 'Hindi',
                    fsm_state TEXT NOT NULL DEFAULT 'CONSENT',
                    intent TEXT,
                    consent_granted INTEGER NOT NULL DEFAULT 0,
                    consent_timestamp TEXT,
                    consent_utterance TEXT,
                    profile_json TEXT NOT NULL,
                    raw_bank_account TEXT,
                    normalizations_json TEXT NOT NULL DEFAULT '[]',
                    eligibility_json TEXT NOT NULL DEFAULT '{}',
                    selected_scheme_id TEXT,
                    secondary_pdf_scheme_id TEXT,
                    ekyc_verified INTEGER NOT NULL DEFAULT 0,
                    verbal_confirmed INTEGER NOT NULL DEFAULT 0,
                    submitted_application_id TEXT,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS conversation_turns (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    session_id TEXT NOT NULL REFERENCES sessions(id) ON DELETE CASCADE,
                    turn_index INTEGER NOT NULL,
                    speaker TEXT NOT NULL,
                    source_type TEXT NOT NULL,
                    fsm_state_before TEXT NOT NULL,
                    fsm_state_after TEXT NOT NULL,
                    text_original TEXT NOT NULL,
                    text_hi TEXT,
                    text_en TEXT,
                    created_at TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_turns_session
                    ON conversation_turns(session_id, turn_index);

                CREATE TABLE IF NOT EXISTS mcp_traces (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    session_id TEXT NOT NULL REFERENCES sessions(id) ON DELETE CASCADE,
                    tool_name TEXT NOT NULL,
                    mode TEXT NOT NULL,
                    request_json TEXT NOT NULL,
                    response_json TEXT NOT NULL,
                    success INTEGER NOT NULL DEFAULT 1,
                    latency_ms INTEGER NOT NULL DEFAULT 0,
                    created_at TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_mcp_session
                    ON mcp_traces(session_id, id);

                CREATE TABLE IF NOT EXISTS sewasetu_applications (
                    application_id TEXT PRIMARY KEY,
                    session_id TEXT,
                    mobile TEXT NOT NULL,
                    scheme_id TEXT NOT NULL,
                    scheme_name_en TEXT NOT NULL,
                    applicant_name TEXT NOT NULL,
                    dob TEXT NOT NULL,
                    gender TEXT NOT NULL,
                    marital_status TEXT NOT NULL,
                    husband_name TEXT NOT NULL DEFAULT '',
                    state TEXT NOT NULL,
                    block TEXT NOT NULL,
                    village TEXT NOT NULL,
                    bank_account_masked TEXT NOT NULL,
                    ifsc TEXT NOT NULL,
                    ekyc_reference TEXT NOT NULL DEFAULT '[Aadhaar Redacted]',
                    status TEXT NOT NULL,
                    status_note_hi TEXT NOT NULL,
                    submitted_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_apps_mobile
                    ON sewasetu_applications(mobile);
                """
            )

            for seed in _SEED_APPLICATIONS:
                conn.execute(
                    """
                    INSERT OR IGNORE INTO sewasetu_applications (
                        application_id, session_id, mobile, scheme_id, scheme_name_en,
                        applicant_name, dob, gender, marital_status, husband_name,
                        state, block, village, bank_account_masked, ifsc,
                        ekyc_reference, status, status_note_hi, submitted_at, updated_at
                    ) VALUES (
                        :application_id, NULL, :mobile, :scheme_id, :scheme_name_en,
                        :applicant_name, :dob, :gender, :marital_status, :husband_name,
                        :state, :block, :village, :bank_account_masked, :ifsc,
                        :ekyc_reference, :status, :status_note_hi, :submitted_at, :updated_at
                    )
                    """,
                    seed,
                )

    def create_session(
        self,
        language: str = "Hindi",
        session_id: str | None = None,
        profile: CitizenProfile | None = None,
    ) -> SessionSnapshot:
        """Create and persist a new session starting in CONSENT state."""
        sid = session_id or str(uuid.uuid4())
        now = utc_now_iso()
        prof = profile or CitizenProfile()
        eligibility = EligibilityReport()

        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO sessions (
                    id, language, fsm_state, intent, consent_granted,
                    consent_timestamp, consent_utterance, profile_json,
                    raw_bank_account, normalizations_json, eligibility_json,
                    selected_scheme_id, secondary_pdf_scheme_id,
                    ekyc_verified, verbal_confirmed, submitted_application_id,
                    created_at, updated_at
                ) VALUES (?, ?, ?, NULL, 0, NULL, NULL, ?, NULL, '[]', ?, NULL, NULL, 0, 0, NULL, ?, ?)
                """,
                (
                    sid,
                    language,
                    FSMState.CONSENT.value,
                    prof.model_dump_json(),
                    eligibility.model_dump_json(),
                    now,
                    now,
                ),
            )

        return SessionSnapshot(
            session_id=sid,
            language=language,
            fsm_state=FSMState.CONSENT,
            profile=prof,
            eligibility=eligibility,
            created_at=now,
            updated_at=now,
        )

    def get_session(self, session_id: str) -> SessionSnapshot | None:
        """Hydrate full SessionSnapshot (excluding raw_bank_account) by ID."""
        with self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM sessions WHERE id = ?", (session_id,)
            ).fetchone()
            if row is None:
                return None

            turn_rows = conn.execute(
                "SELECT * FROM conversation_turns WHERE session_id = ? ORDER BY turn_index ASC, id ASC",
                (session_id,),
            ).fetchall()

            trace_rows = conn.execute(
                "SELECT * FROM mcp_traces WHERE session_id = ? ORDER BY id ASC",
                (session_id,),
            ).fetchall()

        turns = [
            ConversationTurn(
                id=tr["id"],
                session_id=tr["session_id"],
                turn_index=tr["turn_index"],
                speaker=tr["speaker"],
                source_type=tr["source_type"],
                fsm_state_before=FSMState(tr["fsm_state_before"]),
                fsm_state_after=FSMState(tr["fsm_state_after"]),
                text_original=tr["text_original"],
                text_hi=tr["text_hi"],
                text_en=tr["text_en"],
                created_at=tr["created_at"],
            )
            for tr in turn_rows
        ]

        traces = [
            McpCallTrace(
                id=mc["id"],
                session_id=mc["session_id"],
                tool_name=mc["tool_name"],
                mode=mc["mode"],
                request_payload=json.loads(mc["request_json"]),
                response_payload=json.loads(mc["response_json"]),
                success=bool(mc["success"]),
                latency_ms=mc["latency_ms"],
                created_at=mc["created_at"],
            )
            for mc in trace_rows
        ]

        normalizations = [
            NormalizationEvent.model_validate(item)
            for item in json.loads(row["normalizations_json"])
        ]
        eligibility = EligibilityReport.model_validate_json(row["eligibility_json"])

        return SessionSnapshot(
            session_id=row["id"],
            language=row["language"],
            fsm_state=FSMState(row["fsm_state"]),
            intent=row["intent"],
            consent_granted=bool(row["consent_granted"]),
            consent_timestamp=row["consent_timestamp"],
            consent_utterance=row["consent_utterance"],
            profile=CitizenProfile.model_validate_json(row["profile_json"]),
            normalizations=normalizations,
            eligibility=eligibility,
            selected_scheme_id=row["selected_scheme_id"],
            secondary_pdf_scheme_id=row["secondary_pdf_scheme_id"],
            ekyc_verified=bool(row["ekyc_verified"]),
            verbal_confirmed=bool(row["verbal_confirmed"]),
            submitted_application_id=row["submitted_application_id"],
            turns=turns,
            mcp_traces=traces,
            created_at=row["created_at"],
            updated_at=row["updated_at"],
        )

    def save_session_state(
        self,
        snapshot: SessionSnapshot,
        raw_bank_account: str | None = None,
    ) -> SessionSnapshot:
        """Persist updated session fields and optionally store backend-only raw bank account."""
        now = utc_now_iso()
        normalizations_json = json.dumps(
            [item.model_dump() for item in snapshot.normalizations], ensure_ascii=False
        )
        with self._connect() as conn:
            conn.execute(
                """
                UPDATE sessions
                SET language = ?,
                    fsm_state = ?,
                    intent = ?,
                    consent_granted = ?,
                    consent_timestamp = ?,
                    consent_utterance = ?,
                    profile_json = ?,
                    normalizations_json = ?,
                    eligibility_json = ?,
                    selected_scheme_id = ?,
                    secondary_pdf_scheme_id = ?,
                    ekyc_verified = ?,
                    verbal_confirmed = ?,
                    submitted_application_id = ?,
                    updated_at = ?
                WHERE id = ?
                """,
                (
                    snapshot.language,
                    snapshot.fsm_state.value,
                    snapshot.intent,
                    int(snapshot.consent_granted),
                    snapshot.consent_timestamp,
                    snapshot.consent_utterance,
                    snapshot.profile.model_dump_json(),
                    normalizations_json,
                    snapshot.eligibility.model_dump_json(),
                    snapshot.selected_scheme_id,
                    snapshot.secondary_pdf_scheme_id,
                    int(snapshot.ekyc_verified),
                    int(snapshot.verbal_confirmed),
                    snapshot.submitted_application_id,
                    now,
                    snapshot.session_id,
                ),
            )
            if raw_bank_account is not None:
                conn.execute(
                    "UPDATE sessions SET raw_bank_account = ?, updated_at = ? WHERE id = ?",
                    (raw_bank_account, now, snapshot.session_id),
                )

        updated = self.get_session(snapshot.session_id)
        if updated is None:
            raise KeyError(f"Session {snapshot.session_id!r} not found after update")
        return updated

    def get_raw_bank_account(self, session_id: str) -> str | None:
        """Return backend-only raw bank account solely for validated MCP submission."""
        with self._connect() as conn:
            row = conn.execute(
                "SELECT raw_bank_account FROM sessions WHERE id = ?", (session_id,)
            ).fetchone()
        return row["raw_bank_account"] if row else None

    def append_turn(self, turn: ConversationTurn) -> ConversationTurn:
        """Append a conversation turn to SQLite and return the stored record with ID."""
        with self._connect() as conn:
            cursor = conn.execute(
                """
                INSERT INTO conversation_turns (
                    session_id, turn_index, speaker, source_type,
                    fsm_state_before, fsm_state_after, text_original,
                    text_hi, text_en, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    turn.session_id,
                    turn.turn_index,
                    turn.speaker,
                    turn.source_type,
                    turn.fsm_state_before.value,
                    turn.fsm_state_after.value,
                    turn.text_original,
                    turn.text_hi,
                    turn.text_en,
                    turn.created_at,
                ),
            )
            turn_id = cursor.lastrowid
        return turn.model_copy(update={"id": turn_id})

    def append_mcp_trace(self, trace: McpCallTrace) -> McpCallTrace:
        """Persist a PII-masked SewaSetu MCP trace record for the Judge Inspector."""
        with self._connect() as conn:
            cursor = conn.execute(
                """
                INSERT INTO mcp_traces (
                    session_id, tool_name, mode, request_json,
                    response_json, success, latency_ms, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    trace.session_id,
                    trace.tool_name,
                    trace.mode,
                    json.dumps(trace.request_payload, ensure_ascii=False),
                    json.dumps(trace.response_payload, ensure_ascii=False),
                    int(trace.success),
                    trace.latency_ms,
                    trace.created_at,
                ),
            )
            trace_id = cursor.lastrowid
        return trace.model_copy(update={"id": trace_id})

    def create_sewasetu_application(
        self, app: SewaSetuApplication
    ) -> SewaSetuApplication:
        """Insert a submitted application into the SQLite SewaSetu simulator store."""
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO sewasetu_applications (
                    application_id, session_id, mobile, scheme_id, scheme_name_en,
                    applicant_name, dob, gender, marital_status, husband_name,
                    state, block, village, bank_account_masked, ifsc,
                    ekyc_reference, status, status_note_hi, submitted_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    app.application_id,
                    app.session_id,
                    app.mobile,
                    app.scheme_id,
                    app.scheme_name_en,
                    app.applicant_name,
                    app.dob,
                    app.gender,
                    app.marital_status,
                    app.husband_name,
                    app.state,
                    app.block,
                    app.village,
                    app.bank_account_masked,
                    app.ifsc,
                    app.ekyc_reference,
                    app.status,
                    app.status_note_hi,
                    app.submitted_at,
                    app.updated_at,
                ),
            )
        return app

    def get_sewasetu_application(
        self, application_id: str
    ) -> SewaSetuApplication | None:
        """Fetch a single simulated SewaSetu application by ID."""
        with self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM sewasetu_applications WHERE application_id = ?",
                (application_id,),
            ).fetchone()
        return self._row_to_application(row) if row else None

    def list_sewasetu_applications(
        self,
        mobile: str | None = None,
        password: str | None = None,
    ) -> list[SewaSetuApplication]:
        """List simulated SewaSetu applications, optionally authenticated by mobile + DDMMYYYY password."""
        with self._connect() as conn:
            if mobile:
                rows = conn.execute(
                    "SELECT * FROM sewasetu_applications WHERE mobile = ? ORDER BY submitted_at DESC",
                    (mobile.strip(),),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT * FROM sewasetu_applications ORDER BY submitted_at DESC"
                ).fetchall()

        apps = [self._row_to_application(row) for row in rows]
        if password:
            clean_pwd = password.strip().replace("/", "")
            apps = [a for a in apps if a.dob.replace("/", "") == clean_pwd]
        return apps

    @staticmethod
    def _row_to_application(row: sqlite3.Row) -> SewaSetuApplication:
        return SewaSetuApplication(
            application_id=row["application_id"],
            session_id=row["session_id"],
            mobile=row["mobile"],
            scheme_id=row["scheme_id"],
            scheme_name_en=row["scheme_name_en"],
            applicant_name=row["applicant_name"],
            dob=row["dob"],
            gender=row["gender"],
            marital_status=row["marital_status"],
            husband_name=row["husband_name"],
            state=row["state"],
            block=row["block"],
            village=row["village"],
            bank_account_masked=row["bank_account_masked"],
            ifsc=row["ifsc"],
            ekyc_reference=row["ekyc_reference"],
            status=row["status"],
            status_note_hi=row["status_note_hi"],
            submitted_at=row["submitted_at"],
            updated_at=row["updated_at"],
        )
