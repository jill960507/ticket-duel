-- Tables shared by both backends (docs/spec.md, 資料表). Safe to run again: existing tables and rows are kept.
-- Each server runs this file before it starts taking requests.

CREATE TABLE IF NOT EXISTS events (
    id    bigint  PRIMARY KEY,
    name  text    NOT NULL,
    total integer NOT NULL CHECK (total >= 0)
);

CREATE TABLE IF NOT EXISTS orders (
    id         bigint      GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    event_id   bigint      NOT NULL REFERENCES events (id),
    user_id    varchar(64) NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now(),
    -- Last line of defence: one ticket per person even if Redis lost its records.
    CONSTRAINT orders_event_user_key UNIQUE (event_id, user_id)
);

-- The waiting room: how many people may buy at the same time, and for how many seconds each. Both empty = no waiting room.
-- Added separately, so that a database made before the waiting room existed gets them too.
ALTER TABLE events
    ADD COLUMN IF NOT EXISTS queue_slots   integer CHECK (queue_slots > 0),
    ADD COLUMN IF NOT EXISTS queue_seconds integer CHECK (queue_seconds > 0)
        CONSTRAINT events_queue_both_or_neither CHECK ((queue_slots IS NULL) = (queue_seconds IS NULL));

INSERT INTO events (id, name, total, queue_slots, queue_seconds) VALUES
    (1, 'Ticket Duel Live', 100, NULL, NULL),
    (3, 'Ticket Duel Live with a waiting room', 100, 10, 30)
ON CONFLICT (id) DO NOTHING;
