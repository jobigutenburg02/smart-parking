-- Tables of a database from before the billing history (PRAGMA user_version 0).
CREATE TABLE parking_sessions (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                ticket_token TEXT NOT NULL UNIQUE,
                plate_text TEXT NOT NULL,
                entry_time_utc TEXT NOT NULL,
                exit_time_utc TEXT,
                status TEXT NOT NULL DEFAULT 'active'
                    CHECK (
                        status IN (
                            'active',
                            'payment_pending',
                            'paid',
                            'exited',
                            'review_required'
                        )
                    ),
                fee_cents INTEGER
                    CHECK (fee_cents IS NULL OR fee_cents >= 0),
                created_at_utc TEXT NOT NULL
            );

CREATE TABLE payments (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                session_id INTEGER NOT NULL,
                provider_reference TEXT NOT NULL UNIQUE,
                amount_cents INTEGER NOT NULL CHECK (amount_cents >= 0),
                status TEXT NOT NULL
                    CHECK (status IN ('pending', 'confirmed', 'failed', 'refunded')),
                created_at_utc TEXT NOT NULL,
                FOREIGN KEY (session_id) REFERENCES parking_sessions(id)
            );

CREATE TABLE anpr_events (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                lane TEXT NOT NULL
                    CHECK (lane IN ('Entry', 'Exit')),
                source TEXT NOT NULL
                    CHECK (source IN ('video', 'images')),
                result TEXT NOT NULL
                    CHECK (result IN ('read', 'no_read')),
                plate_text TEXT,
                confidence REAL
                    CHECK (
                        confidence IS NULL
                        OR (confidence >= 0 AND confidence <= 1)
                    ),
                created_at_utc TEXT NOT NULL
            );

CREATE TABLE exit_events (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                session_id INTEGER NOT NULL REFERENCES parking_sessions(id),
                event_type TEXT NOT NULL CHECK (
                    event_type IN ('payment_confirmed', 'barrier_opened', 'vehicle_passed')
                ),
                created_at_utc TEXT NOT NULL,
                UNIQUE (session_id, event_type)
            );

CREATE TABLE exit_passage_evidence (
                session_id INTEGER PRIMARY KEY REFERENCES parking_sessions(id),
                video_sha256 TEXT NOT NULL,
                plate_text TEXT NOT NULL,
                line_y REAL NOT NULL,
                direction TEXT NOT NULL,
                opened_at_seconds REAL NOT NULL,
                confirmed_at_seconds REAL NOT NULL,
                observations_json TEXT NOT NULL,
                recorded_at_utc TEXT NOT NULL
            );

