"""Keep what compaction throws away, so a cut loses nothing.

When the context fills, `agent.compact()` replaces the old history with a
short summary and keeps only the recent tail:

    self.messages = replacement + tail

The summary is enough to carry on, but the real exchange it stood in for is
gone from memory and never written anywhere -- one line in agent.py, and the
first two hours of a session cannot be got back. That is the "cut ke baad sab
khatam" the tool has had all along.

This is the other half of that line. Just before the drop, the messages that
are about to disappear are appended here, to a file that only grows. Nothing
is ever rewritten, so a crash mid-compaction cannot corrupt what was already
saved. Reconstruction then puts every archived message back in front of the
still-live ones, and the result is the original conversation, in order, whole.

The one subtlety is not double-counting. After the first compaction the live
history begins with the summary this module was built to make unnecessary, so
every later drop starts with that summary -- whose real messages are already
archived. The agent therefore hands over the head with that leading summary
removed, and each archived segment is real originals only.
"""

import json
import os

from .config import HOME_DIR

RECALL_DIR = os.path.join(HOME_DIR, "recall")

# How compaction marks the message it leaves in place of the dropped history.
# Reconstruction drops anything that starts with one of these, because the
# real content behind it lives in an archived segment instead.
SUMMARY_MARKS = (
    "[Summary of earlier work in this session]",
    "[Earlier conversation was dropped to free context.]",
)


def path_for(recall_id):
    return os.path.join(RECALL_DIR, recall_id + ".jsonl")


def is_summary(message):
    content = (message.get("content") or "") if isinstance(message, dict) else ""
    return any(content.startswith(mark) for mark in SUMMARY_MARKS)


def append(recall_id, messages):
    """Add one compaction's worth of dropped history. Append-only.

    Failures are swallowed the way session.save swallows them: losing the
    archive is bad, but taking down the run the user is in the middle of to
    report it is worse. One JSON array per line -- a partial final line from
    a crash is skipped on read rather than poisoning the rest.
    """
    if not recall_id or not messages:
        return False
    try:
        os.makedirs(RECALL_DIR, exist_ok=True)
        with open(path_for(recall_id), "a", encoding="utf-8") as fh:
            fh.write(json.dumps(list(messages)) + "\n")
        return True
    except OSError:
        return False


def segments(recall_id):
    """Every archived drop, oldest first. A torn last line is ignored."""
    try:
        with open(path_for(recall_id), encoding="utf-8") as fh:
            lines = fh.read().splitlines()
    except OSError:
        return []
    out = []
    for line in lines:
        line = line.strip()
        if not line:
            continue
        try:
            out.append(json.loads(line))
        except ValueError:
            # A crash between write() and newline leaves one bad line, and it
            # can only be the last. Everything before it is intact.
            break
    return out


def archived(recall_id):
    """All dropped messages, flattened, oldest first."""
    flat = []
    for segment in segments(recall_id):
        flat.extend(segment)
    return flat


def reconstruct(recall_id, live_messages):
    """The whole conversation: archived history, then what is still live.

    The live tail keeps whatever summary compaction left at its front; that
    summary is dropped here because the messages it summarises are already in
    the archive. What comes back is the original exchange, in order, with no
    message represented twice and none missing.
    """
    return archived(recall_id) + [m for m in live_messages
                                  if not is_summary(m)]


def to_drop(head, compactions):
    """The slice of a compaction's head that is real, unarchived history.

    The first drop is all real. Every later head begins with the summary
    from the previous compaction, whose originals are already saved, so it is
    left out -- this is what keeps the archive from double-counting.
    """
    if compactions == 0:
        return list(head)
    if head and is_summary(head[0]):
        return list(head[1:])
    return list(head)
