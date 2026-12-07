#!/usr/bin/env python3
"""Build a synthetic Antigravity CLI (agy) conversation database for tests.

Everything here is made up: no prompts, no keys, no real ids. Only the parts of
agy 1.5.x's SQLite layout that ccusage's `antigravity` source reads are written
(tables gen_metadata, steps and trajectory_metadata_blob; the layout is
ccusage's adapter at tag v20.1.2, rust/adapters/antigravity, checked against a
real database's field numbers on 7 Dec 2026):

* gen_metadata.data: protobuf, field 1 is the chat-model record:
  3 = numeric model id, 4 = usage, 9.4 = timestamp, 19 = model name.
* usage message: 1 model id, 2 input, 3 total output, 5 cache read, 6 provider
  (24 = Gemini API), 7 message id, 9 reasoning, 10 visible output, 11 response id.
* steps.metadata: field 8 = timestamp, field 9 = the same usage message.
"""
import os
import sqlite3


def varint(v):
    out = bytearray()
    while v >= 0x80:
        out.append((v & 0x7F) | 0x80)
        v >>= 7
    out.append(v)
    return bytes(out)


def field_varint(number, value):
    return varint(number << 3) + varint(value)


def field_bytes(number, value):
    if isinstance(value, str):
        value = value.encode()
    return varint((number << 3) | 2) + varint(len(value)) + value


def usage(model_id, inp, out, cache_read, reasoning, visible, provider=24, message_id="msg-0001", response_id="resp-0001"):
    return (field_varint(1, model_id) + field_varint(2, inp) + field_varint(3, out) + field_varint(5, cache_read)
            + field_varint(6, provider) + field_bytes(7, message_id) + field_varint(9, reasoning)
            + field_varint(10, visible) + field_bytes(11, response_id))


def timestamp(seconds):
    return field_varint(1, seconds) + field_varint(2, 321000000)


def build(path, model, model_id, ts=1796642542, inp=3420, out=26, cache=5840, reasoning=24):
    """Write one conversation database holding a single model call at ``ts``
    (Unix seconds; the default is 7 Dec 2026, 11:22 UTC)."""
    if os.path.exists(path):
        os.remove(path)
    con = sqlite3.connect(path)
    con.executescript(
        "CREATE TABLE gen_metadata (idx INTEGER PRIMARY KEY, data BLOB NOT NULL, size INTEGER);"
        "CREATE TABLE steps (idx INTEGER PRIMARY KEY, step_type INTEGER, status INTEGER, metadata BLOB);"
        "CREATE TABLE trajectory_metadata_blob (id TEXT, data BLOB);")
    u = usage(model_id, inp, out, cache, reasoning, out - reasoning)
    chat_model = (field_varint(3, model_id) + field_bytes(4, u) + field_bytes(9, field_bytes(4, timestamp(ts)))
                  + field_bytes(19, model))
    generation = field_bytes(1, chat_model)
    con.execute("INSERT INTO gen_metadata VALUES (0, ?, ?)", (generation, len(generation)))
    con.execute("INSERT INTO steps VALUES (0, 14, 3, ?)", (field_bytes(8, timestamp(ts - 10)),))
    con.execute("INSERT INTO steps VALUES (1, 15, 3, ?)", (field_bytes(8, timestamp(ts)) + field_bytes(9, u),))
    con.commit()
    con.close()
