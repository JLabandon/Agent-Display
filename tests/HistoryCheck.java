package com.android.server.display;

final class HistoryCheck {
    private static void require(boolean condition) {
        if (!condition) throw new AssertionError("unexpected delivery accounting");
    }

    private static void reject(String expected, Runnable action) {
        try {
            action.run();
        } catch (IllegalStateException | IllegalArgumentException error) {
            require(expected.equals(error.getMessage()));
            return;
        }
        throw new AssertionError("expected " + expected);
    }

    private static void record(AgentDisplayJournal journal, AgentDisplayHistory history,
            String phase, int count) {
        for (int i = 0; i < count; i++) {
            history.evicted(journal.record("WIDGET", i, i, phase, 2));
        }
    }

    private static void overflowAtEachBoundary() {
        for (String closure : new String[] {"EVENT_HISTORY_OVERFLOW", "OBSERVE_REQUESTED",
                "SESSION_STOPPED", "DISPLAY_CLOSED"}) {
            var journal = new AgentDisplayJournal(32);
            var history = new AgentDisplayHistory();
            history.open(2, 0, 0, 0, true);
            final var round = history.active();
            record(journal, history, "THINK", 36);
            if (closure.equals("EVENT_HISTORY_OVERFLOW")) {
                reject("EVENT_HISTORY_OVERFLOW", () -> history.resume(2, 0, journal.expiredThrough()));
            }
            history.close(closure, journal.revision());
            require(history.lost() && round.lostFrom == 1 && round.lostThrough == 4
                    && closure.equals(round.closure));
            record(journal, history, "ACT", 40);
            reject("THINK_HISTORY_LOST", () -> history.validateCoverage(0, journal.revision(), journal.expiredThrough()));
            require(round.lostThrough == 4);
        }
    }

    private static void writeStartedIsNotDelivery() {
        var journal = new AgentDisplayJournal(2);
        var history = new AgentDisplayHistory();
        history.open(2, 0, 0, 0, true);
        record(journal, history, "THINK", 1);
        var round = history.startWrite(1, 0);
        require(round.writesStarted == 1 && round.writesCompleted == 0
                && round.completeThrough == 0 && round.reportedConsumed == 0);
        reject("INVALID_PHASE_CURSOR", () -> history.resume(2, 1, 0));
        record(journal, history, "THINK", 2);
        require(!round.lost()); // The evicted first event is pinned by the writer.
        history.close("ACT_ADMITTED", journal.revision());
        history.endWrite(round, 1, false);
        require(history.lost() && round.lostFrom == 1 && round.lostThrough == 1
                && round.transportFailures == 1 && round.completeThrough == 0);
    }

    private static void lateCompletionAndActRotation() {
        var journal = new AgentDisplayJournal(32);
        var history = new AgentDisplayHistory();
        history.open(2, 20, 20, 20, true);
        record(journal, history, "OBSERVE", 20);
        record(journal, history, "THINK", 1);
        var old = history.startWrite(21, 0);
        history.close("ACT_ADMITTED", journal.revision());
        record(journal, history, "ACT", 40);
        history.validateCoverage(20, 61, journal.expiredThrough());
        history.open(5, 61, 61, 20, true);
        history.endWrite(old, 21, true);
        require(old.completeThrough == 21 && old.reportedConsumed == 20);
        require(!history.lost() && (long) history.fields().get("nonThinkEvictedCount") == 28);
        require(history.resume(2, 20, journal.expiredThrough()) == 61);
        record(journal, history, "THINK", 1);
        expectFirst(journal, 61, 62);
        final var current = history.startWrite(62, journal.expiredThrough());
        require(current != old && current.completeThrough == 61);
        history.endWrite(current, 62, true);
        require(history.resume(5, 62, journal.expiredThrough()) == 62 && current.reportedConsumed == 62);
        reject("INVALID_PHASE_CURSOR", () -> history.resume(5, 63, 0));
        reject("INVALID_PHASE_CURSOR", () -> history.resume(5, 60, 0));
    }

    private static void completedButClientCursorLost() {
        var journal = new AgentDisplayJournal(2);
        var history = new AgentDisplayHistory();
        history.open(2, 0, 0, 0, true);
        for (int revision = 1; revision <= 4; revision++) {
            record(journal, history, "THINK", 1);
            history.endWrite(history.startWrite(revision, journal.expiredThrough()), revision, true);
        }
        final var round = history.active();
        require(!history.lost() && round.completeThrough == 4 && round.reportedConsumed == 0);
        reject("EVENT_HISTORY_OVERFLOW", () -> history.resume(2, 0, journal.expiredThrough()));
        history.close("EVENT_HISTORY_OVERFLOW", journal.revision());
        require(round.lostFrom == 0 && round.hostLostFrom == 1 && round.hostLostThrough == 2);
        reject("THINK_HISTORY_LOST", () -> history.validateCoverage(4, 4, journal.expiredThrough()));
    }

    private static void newPullCannotEraseUnconsumedThinkPackets() {
        var journal = new AgentDisplayJournal(2);
        var history = new AgentDisplayHistory();
        history.open(2, 0, 0, 0, true);
        record(journal, history, "THINK", 2);
        history.endWrite(history.startWrite(1, 0), 1, true);
        history.endWrite(history.startWrite(2, 0), 2, true);
        final var previous = history.active();
        history.close("ACT_ADMITTED", 2);
        record(journal, history, "ACT", 4);
        reject("THINK_HISTORY_LOST", () -> history.validateCoverage(1, 6, journal.expiredThrough()));
        require(previous.completeThrough == 2 && previous.reportedConsumed == 1
                && previous.hostLostFrom == 2 && previous.hostLostThrough == 2);
    }

    private static void expectFirst(AgentDisplayJournal journal, long cursor, long expected) {
        require(journal.after(cursor).get(0).revision() == expected);
    }

    public static void main(String[] args) {
        overflowAtEachBoundary();
        writeStartedIsNotDelivery();
        lateCompletionAndActRotation();
        completedButClientCursorLost();
        newPullCannotEraseUnconsumedThinkPackets();
        System.out.println("5 history integration scenarios passed (including 4 closure boundaries)");
    }
}
