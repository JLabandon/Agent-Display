package com.android.server.display;

import java.util.List;

public final class JournalCheck {
    private static void require(boolean passed) {
        if (!passed) throw new AssertionError("unexpected journal state");
    }

    public static void main(String[] args) {
        var journal = new AgentDisplayJournal(3);
        journal.record("WIDGET", 10, 20);
        long pullRevision = journal.revision();
        journal.record("WINDOW", 30, 40);
        journal.record("DISPLAY", 50, 60);
        // Both changes occurred before subscribe READY. A late resubscribe sees the same history.
        require(journal.after(pullRevision).stream().map(AgentDisplayJournal.Event::kind)
                .toList().equals(List.of("WINDOW", "DISPLAY")));
        require(journal.after(pullRevision).get(0).sourceNs() == 30);
        journal.record("WIDGET", 70, 80);
        require(journal.after(pullRevision).size() == 3);
        try {
            journal.after(0);
            throw new AssertionError("overflow hidden");
        } catch (IllegalStateException expected) {
            require("EVENT_HISTORY_OVERFLOW".equals(expected.getMessage()));
        }
        try {
            journal.after(5);
            throw new AssertionError("future cursor accepted");
        } catch (IllegalArgumentException expected) {
            require("REVISION_IN_FUTURE".equals(expected.getMessage()));
        }
        require(journal.after(4).isEmpty());
        System.out.println("Journal replay, reconnect, overflow and invalid cursor checks passed");
    }
}
